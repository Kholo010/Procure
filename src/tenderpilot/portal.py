"""Company-scoped read models and explicit UI commands. No UI framework imports."""

import hmac
import re
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from io import BytesIO
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from langchain_core.runnables import RunnableConfig
from uuid import UUID, uuid5
from zipfile import ZipFile

from docx import Document
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from tenderpilot import bootstrap as b
from tenderpilot import corrections
from tenderpilot.agents import operations as ops
from tenderpilot.agents.contracts import Limits
from tenderpilot.agents.workflows import Reply, Workflows
from tenderpilot.application.documents import expiry
from tenderpilot.demo import DemoReasoning
from tenderpilot.domain import models as m
from tenderpilot.infrastructure.database import DatabaseSettings, connect
from tenderpilot.infrastructure.workflows import (
    PreparationRepository,
    postgres_workflows,
    thread_lock,
)
from tenderpilot.monitor import follow_ups

MIN_TOKEN_LENGTH = 24
MAX_CORRECTIONS = 30


class Reviewer(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)
    reviewer_token: SecretStr | None = None

    def authenticate(self, owner: UUID, token: str) -> UUID:
        expected = self.reviewer_token.get_secret_value() if self.reviewer_token else ""
        if len(expected) < MIN_TOKEN_LENGTH or not hmac.compare_digest(
            expected.encode(), token.encode()
        ):
            raise PermissionError
        return uuid5(owner, "local-reviewer")


def completion(profile: m.BusinessProfile | None) -> int:
    if not profile:
        return 0
    values = [
        profile.registered_name,
        profile.registration_number,
        profile.province,
        profile.address,
        profile.contact_person,
        profile.email,
        profile.telephone,
        profile.capability.industry,
        profile.capability.services or profile.capability.products,
        profile.capability.areas_serviced,
        profile.capability.resources_and_capacity,
        profile.csd_number,
        profile.tax_status != m.Compliance.UNKNOWN,
        profile.vat_status != m.Registration.UNKNOWN,
        profile.bbbee_status != m.Compliance.UNKNOWN,
        profile.preferences.industries or profile.preferences.provinces,
    ]
    return round(100 * sum(map(bool, values)) / len(values))


@dataclass
class Opportunity:
    tender: m.TenderOpportunity
    score: int | None
    eligibility: str
    mandatory: str
    requirements: list[tuple[m.TenderRequirement, str, str]]


def relevance(profile: m.BusinessProfile | None, tender: m.TenderOpportunity) -> int | None:
    if not profile or not tender.industry:
        return None
    industries = [profile.capability.industry, *profile.preferences.industries]
    industry = any(name.casefold() == tender.industry.casefold() for name in industries)
    province = (
        tender.province in profile.preferences.provinces or tender.province == profile.province
    )
    terms = set(re.findall(r"\w+", " ".join(profile.capability.services).lower()))
    return (
        60 * industry
        + 25 * province
        + 15 * bool(terms.intersection(re.findall(r"\w+", tender.title.lower())))
    )


def catalogue() -> list[Opportunity]:
    """Available opportunities for discovery, ranking and new requests."""
    return _catalogue()


def _catalogue(*, include_applied: bool = False) -> list[Opportunity]:
    owner = b.Workspace().business_id
    results = []
    with connect(DatabaseSettings()) as db:
        repo = PreparationRepository(db, owner)
        company = repo.get(m.BusinessProfile, owner)
        occupied = set() if include_applied else ops.occupied_tenders(repo)
        for tender in repo.find(m.TenderOpportunity):
            if tender.id in occupied:
                continue
            facts = ops.evidence(repo, str(tender.id))
            checks = []
            for req in facts.requirements:
                key = str(req.id)
                rows = ops.active(repo, key)
                latest = max(rows, key=lambda a: a.updated_at, default=None)
                doc = (
                    repo.get(m.SupportingDocument, latest.document_id)
                    if latest and latest.document_id
                    else None
                )
                citation = (
                    f"{doc.name} · v{doc.revision} · {latest.evidence_locator} · {doc.id}"
                    if doc and latest
                    else "No cited document"
                )
                status = (
                    "Supported"
                    if key in facts.verified
                    else "Conflicting"
                    if ops.conflict(rows)
                    else "Ineligible"
                    if latest and latest.status == m.Eligibility.INELIGIBLE
                    else "Needs review"
                )
                checks.append((req, status, citation))
            required = [r for r in facts.requirements if r.mandatory]
            passed = sum(str(r.id) in facts.verified for r in required)
            eligibility = (
                "Closed"
                if tender.status != m.OpportunityStatus.OPEN or tender.closes_at <= m.now()
                else "Ineligible"
                if facts.disqualified
                else "Needs review"
                if facts.missing
                else "Eligible"
            )
            results.append(
                Opportunity(
                    tender,
                    relevance(company, tender),
                    eligibility,
                    f"{passed}/{len(required)} supported" if facts.requirements else "Unknown",
                    checks,
                )
            )
    return sorted(results, key=lambda item: (-(item.score or 0), item.tender.closes_at))


def document_ready(doc: m.SupportingDocument) -> bool:
    return (
        not doc.superseded
        and doc.status == m.DocumentStatus.VERIFIED
        and expiry(doc) != "expired"
        and doc.processing != m.Processing.REVIEW
    )


@dataclass
class Summary:
    profile: m.BusinessProfile | None
    documents: list[m.SupportingDocument]
    applications: list[m.TenderApplication]
    runs: list[m.AgentExecution]
    events: list[m.AgentEvent]
    pending_threads: set[UUID]
    submitted_ids: set[UUID]

    @property
    def approvals(self) -> int:
        return len(self.pending_threads)

    @property
    def submitted(self) -> int:
        return len(self.submitted_ids)

    def application_group(self, view: str) -> list[m.TenderApplication]:
        if view == "pending":
            ids = {run.application_id for run in self.runs if run.thread_id in self.pending_threads}
            return [a for a in self.applications if a.id in ids]
        if view == "submitted":
            return [a for a in self.applications if a.id in self.submitted_ids]
        if view == "progress":
            finished = {m.ApplicationStatus.WITHDRAWN, m.ApplicationStatus.SIMULATED}
            return [a for a in self.applications if a.status not in finished]
        return self.applications

    @property
    def in_progress(self) -> int:
        return len(self.application_group("progress"))

    @property
    def ready(self) -> int:
        return sum(map(document_ready, self.documents))


def overview() -> Summary:
    with b.package_records() as repo:
        runs = sorted(repo.find(m.AgentExecution), key=lambda run: run.updated_at, reverse=True)
        waiting = {run.thread_id for run in runs if run.status == m.ExecutionStatus.INTERRUPTED}
        return Summary(
            repo.get(m.BusinessProfile, repo.business_id),
            [d for d in repo.find(m.SupportingDocument) if not d.superseded],
            sorted(repo.find(m.TenderApplication), key=lambda app: app.updated_at, reverse=True),
            runs,
            sorted(repo.find(m.AgentEvent), key=lambda e: e.created_at, reverse=True),
            {
                r.context.workflow_id
                for r in repo.find(m.HumanRequest)
                if r.context.workflow_id in waiting
                and not r.decision
                and "approve" in r.context.available_decisions
            },
            {r.application_id for r in repo.find(m.SubmissionRecord)},
        )


@dataclass
class Snapshot:
    state: dict[str, Any]
    checkpoint: str
    timestamp: str
    interrupt_id: str


def inspect(run: m.AgentExecution) -> Snapshot:
    owner = b.Workspace().business_id
    ops.require(run.business_id == owner)
    settings = DatabaseSettings()
    config: RunnableConfig = {"configurable": {"thread_id": f"{owner}:{run.thread_id}"}}
    if run.agent == "response_follow_up":
        with follow_ups(settings, owner) as worker:
            snap = worker.graph.get_state(config)
    else:
        with postgres_workflows(settings, owner, DemoReasoning(), authorize=deny) as api:
            snap = api.graph.get_state(api.config(run.thread_id))
    return Snapshot(
        dict(snap.values),
        str(snap.config["configurable"].get("checkpoint_id", "Unavailable")),
        snap.created_at or "",
        snap.interrupts[0].id if snap.interrupts else "",
    )


def deny(_business: UUID, _actor: UUID) -> bool:
    return False


@contextmanager
def engine(actor: UUID | None = None, source_ids: list[UUID] | None = None) -> Generator[Workflows]:
    workspace = b.Workspace()

    def authorize(company: UUID, user: UUID) -> bool:
        return company == workspace.business_id and user == actor

    def source(_owner: UUID) -> list[UUID]:
        return source_ids or []

    if workspace.tenderpilot_demo:
        with postgres_workflows(
            DatabaseSettings(),
            workspace.business_id,
            DemoReasoning(),
            authorize=authorize,
            source=source if source_ids is not None else None,
        ) as api:
            yield api
    else:
        model = b.DraftSettings().tenderpilot_chat_model
        if not model:
            raise b.StorageUnavailableError
        with b.orchestration(
            model, authorize, source=source if source_ids is not None else None
        ) as api:
            yield api


def start(
    objective: str, request_id: UUID, target: UUID | None = None, *, simulate: bool = False
) -> dict[str, Any]:
    text = objective.lower()
    ids = None
    if not target and any(word in text for word in ("prepare", "draft", "evaluate", "simulate")):
        options = _catalogue(include_applied="highest" not in text)
        selected = next((item for item in options if item.tender.reference.lower() in text), None)
        if "highest" in text:
            selected = next(
                (
                    item
                    for item in options
                    if item.eligibility == "Eligible" and item.score is not None
                ),
                None,
            )
        if not selected:
            raise LookupError
        target = selected.tender.id
    if not target and ("30 days" in text or "transport" in text):
        ids = [
            i.tender.id
            for i in catalogue()
            if ("30 days" not in text or i.tender.closes_at <= m.now() + timedelta(days=30))
            and (
                "transport" not in text
                or "transport" in f"{i.tender.title} {i.tender.industry}".lower()
            )
        ]
    with engine(source_ids=ids) as api:
        return api.start(
            objective,
            workflow_id=request_id,
            tender_id=target,
            allow_simulation=simulate,
            limits=Limits(revisions=b.DraftSettings().max_draft_revisions),
        )


def respond(
    view: Snapshot, choice: m.HumanDecision, token: str, information: tuple[UUID, ...] = ()
) -> dict[str, Any]:
    owner = b.Workspace().business_id
    actor = Reviewer().authenticate(owner, token)
    state = view.state
    if state.get("event_id"):
        ops.require(choice == "approve")
        with follow_ups(
            DatabaseSettings(),
            owner,
            authorize=lambda business, user: business == owner and user == actor,
        ) as worker:
            return worker.process(
                UUID(state["event_id"]), actor=actor, interrupt_id=view.interrupt_id
            )
    prompt = state["prompt"]
    reply = Reply(
        interrupt_id=view.interrupt_id,
        request_id=UUID(prompt["request_id"]),
        digest=prompt["digest"],
        decision=choice,
        information_ids=information,
    )
    with engine(actor) as api:
        return api.recover(UUID(state["workflow_id"]), reply=reply, actor=actor)


def recover(run: m.AgentExecution, token: str) -> dict[str, Any]:
    actor = Reviewer().authenticate(b.Workspace().business_id, token)
    with engine(actor) as api:
        return api.recover(run.thread_id)


def archive_preview(content: bytes) -> dict[str, str]:
    with ZipFile(BytesIO(content)) as archive:
        return {
            path: "\n".join(p.text for p in Document(BytesIO(archive.read(path))).paragraphs)
            for path in archive.namelist()
            if path.endswith(".docx") and "/" not in path
        }


@dataclass
class DocumentPreview:
    original: bytes
    text: str | None


def open_document(doc: m.SupportingDocument) -> DocumentPreview:
    with b.document_library() as library:
        raw = library.store.original(doc.id)
        if sha256(raw).hexdigest() != doc.sha256:
            raise ValueError
        if doc.media_type and doc.media_type.startswith("image/"):
            return DocumentPreview(raw, None)
        try:
            pages, _ = library.extract(raw, doc.media_type or "")
        except Exception:  # noqa: BLE001 - isolate untrusted parsers
            return DocumentPreview(raw, "No safe preview available. Review the original file.")
        return DocumentPreview(raw, "\n\n".join(pages).strip() or "No readable text found.")


def correction_choices(view: Snapshot) -> dict[UUID, str]:
    """Only offer records accepted by this company's scoped intervention."""
    with b.package_records() as repo:
        records = {repo.business_id: "Business profile"}
        records.update(
            {
                d.id: f"Document · {d.name} · v{d.revision}"
                for d in repo.find(m.SupportingDocument)
                if not d.superseded
            }
        )
        for req in repo.find(m.TenderRequirement, opportunity_id=view.state["target"]):
            records[req.id] = f"Requirement · {req.source_locator} · {req.description[:80]}"
            for row in repo.find(m.EligibilityAssessment, requirement_id=str(req.id)):
                records[row.id] = (
                    f"Assessment · {req.source_locator} · {row.status.value} · {str(row.id)[:8]}"
                )
    return records


def activity_counts(
    run: m.AgentExecution, view: Snapshot, events: list[m.AgentEvent]
) -> tuple[int, int, int]:
    """Count root checkpoints and confirmed recoveries, excluding unresolved failures."""
    owner = b.Workspace().business_id
    ops.require(run.business_id == owner)
    with connect(DatabaseSettings()) as db:
        row = db.execute(
            "SELECT count(*) FROM checkpoints WHERE thread_id=%s AND checkpoint_ns=''",
            (f"{owner}:{run.thread_id}",),
        ).fetchone()
    state = view.state
    recovered = sum(
        e.attempt - 1
        for e in events
        if e.execution_id == run.id
        and (
            e.result_status == "ok"
            or (
                not e.tool_name
                and e.action not in {"stop", "failure"}
                and e.result_status in {"running", "completed", "waiting"}
            )
        )
    )
    recovered += sum(bool(error.get("fallback")) for error in state.get("errors", []))
    if state.get("submissions") and any(
        error["action"] == "submit" and error["kind"] == "transient"
        for error in state.get("errors", [])
    ):
        recovered += 1
    return state.get("calls", 0), recovered, row[0] if row else 0


@dataclass
class ApplicationRow:
    app: m.TenderApplication
    opportunity: Opportunity
    responses: list[m.TenderResponse]
    receipt: m.SubmissionRecord | None
    pending: bool
    review_files: list[m.SupportingDocument]

    @property
    def status(self) -> str:
        if self.receipt:
            for response in self.responses:
                if response.status in {m.ResponseStatus.AWARDED, m.ResponseStatus.UNSUCCESSFUL}:
                    return response.status.value.title()
            return "Submitted"
        if self.pending:
            return "Awaiting approval"
        return {
            m.ApplicationStatus.WAITING_FOR_INPUT: "Needs input",
            m.ApplicationStatus.AWAITING_APPROVAL: "Awaiting approval",
            m.ApplicationStatus.SIMULATED: "Submitted",
            m.ApplicationStatus.DRAFT: "Draft",
            m.ApplicationStatus.WITHDRAWN: "Withdrawn",
        }[self.app.status]

    @property
    def group(self) -> str:
        if self.status in {"Withdrawn", "Awarded", "Unsuccessful"}:
            return "Completed"
        return "Draft" if self.status == "Needs input" else self.status


def application_rows(data: Summary) -> list[ApplicationRow]:
    pending = {app.id for app in data.application_group("pending")}
    if not data.applications:
        return []
    opportunities = {item.tender.id: item for item in _catalogue(include_applied=True)}
    threads = {run.thread_id: run.application_id for run in data.runs if run.agent == "supervisor"}
    files: dict[UUID, set[UUID]] = {}
    with b.package_records() as repo:
        for request in repo.find(m.HumanRequest):
            app_id = threads.get(request.context.workflow_id)
            if app_id and request.decision == "provide_information":
                files.setdefault(app_id, set()).update(request.information_ids)
        receipts = {r.application_id: r for r in repo.find(m.SubmissionRecord)}
        responses: dict[UUID, list[m.TenderResponse]] = {}
        for event in sorted(repo.find(m.TenderResponse), key=lambda e: e.created_at, reverse=True):
            responses.setdefault(event.submission_id, []).append(event)
    rows = []
    for app in data.applications:
        receipt = receipts.get(app.id)
        rows.append(
            ApplicationRow(
                app,
                opportunities[app.opportunity_id],
                responses.get(receipt.id, []) if receipt else [],
                receipt,
                app.id in pending,
                [doc for doc in data.documents if doc.id in files.get(app.id, set())],
            )
        )
    return rows


def input_request(repo: PreparationRepository, view: Snapshot) -> m.HumanRequest:
    state = view.state
    ops.require(
        state.get("task") in {"input", "review", "approval"}
        and state["business_id"] == str(repo.business_id)
    )
    request = repo.get(m.HumanRequest, UUID(state["prompt"]["human_id"]))
    if not request or request.decision:
        raise ops.PolicyError
    ctx = request.context
    ops.require(
        str(ctx.workflow_id) == state["workflow_id"]
        and str(ctx.tender_id) == state["target"]
        and "provide_information" in ctx.available_decisions
    )
    if ctx.version_id:
        version = repo.get(m.ApplicationVersion, ctx.version_id)
        app = repo.get(m.TenderApplication, version.application_id) if version else None
        ops.require(
            app
            and app.latest_version_id == ctx.version_id
            and app.version == ctx.application_revision
            and app.package_digest == ctx.digest
            and app.opportunity_id == ctx.tender_id
        )
    return request


def input_review(view: Snapshot) -> corrections.Review:
    with connect(DatabaseSettings()) as db:
        repo = PreparationRepository(db, b.Workspace().business_id)
        return corrections.review(repo, input_request(repo, view))


def provide_information(
    view: Snapshot, token: str, selected: tuple[UUID, ...], changes: corrections.Changes
) -> dict[str, Any]:
    owner = b.Workspace().business_id
    Reviewer().authenticate(owner, token)
    settings = DatabaseSettings()
    workflow = UUID(view.state["workflow_id"])
    with thread_lock(settings, owner, workflow), connect(settings) as db:
        repo = PreparationRepository(db, owner, lock_reads=True)
        run = repo.get(m.AgentExecution, workflow)
        if not run or run.status != m.ExecutionStatus.INTERRUPTED:
            raise ops.PolicyError
        live = inspect(run)
        ops.require(
            live.interrupt_id
            and live.interrupt_id == view.interrupt_id
            and live.state["prompt"] == view.state["prompt"]
        )
        request = input_request(repo, live)
        ops.require(set(selected) <= correction_choices(live).keys())
        saved = corrections.save(repo, request, changes)
        ids = tuple(dict.fromkeys([*selected, *saved]))
        ops.require(ids and len(ids) <= MAX_CORRECTIONS)
    return respond(live, "provide_information", token, ids)


def saved_opportunities() -> set[UUID]:
    with b.package_records() as repo:
        rows = repo.connection.execute(
            "SELECT opportunity_id FROM saved_opportunities WHERE business_id=%s",
            (repo.business_id,),
        )
        return {row[0] for row in rows}


def set_saved(tender_id: UUID, *, saved: bool) -> None:
    with b.package_records() as repo:
        ops.require(repo.get(m.TenderOpportunity, tender_id))
        query = (
            "INSERT INTO saved_opportunities(business_id, opportunity_id) VALUES (%s,%s) "
            "ON CONFLICT DO NOTHING"
            if saved
            else "DELETE FROM saved_opportunities WHERE business_id=%s AND opportunity_id=%s"
        )
        repo.connection.execute(query, (repo.business_id, tender_id))


def recommendation(item: Opportunity) -> str:
    if item.eligibility == "Closed":
        return "This notice is closed. Check the issuer's notice for any changes."
    if item.eligibility == "Ineligible":
        return "A mandatory assessment is negative. Review the evidence before proceeding."
    if item.eligibility == "Needs review":
        return "Check unresolved requirements and supply current evidence before approval."
    return "Mandatory checks are supported. Confirm capacity and pricing before drafting."
