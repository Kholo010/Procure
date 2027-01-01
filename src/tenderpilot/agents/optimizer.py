from hashlib import sha256
from io import BytesIO
from typing import Any, TypedDict, cast
from uuid import UUID
from zipfile import ZipFile

from docx import Document
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from tenderpilot.agents.contracts import Preparation, Reasoning, Review, State
from tenderpilot.agents.drafting import Material, collect
from tenderpilot.agents.operations import (
    evidence,
    identifier,
    profile,
    require,
    require_available,
    source_digest,
)
from tenderpilot.application.repositories import WorkflowRecords
from tenderpilot.application.word import Contents, render
from tenderpilot.domain import models as m
from tenderpilot.telemetry import span


class Cycle(TypedDict):
    iteration: int
    revise: bool


REMEDIES = {
    "irrelevant": "Choose evidence directly relevant to this requirement",
    "inadequate": "Supply evidence covering the entire requirement",
    "unclear": "Clarify the response using a more specific citation",
    "unsupported": "Remove unsupported claims and provide a verified source",
    "missing_attachment": "Confirm and supply the required attachment from the document library",
}


def check_files(content: bytes) -> None:
    with ZipFile(BytesIO(content)) as archive:
        require(archive.testzip() is None)
        for name in ("01-cover-letter", "02-capabilities", "03-responses", "04-checklist"):
            require(
                any(
                    p.text.strip()
                    for p in Document(BytesIO(archive.read(name + ".docx"))).paragraphs
                )
            )
        require(archive.read("validation.json"))


def response(item: Material, selected: list[str]) -> tuple[str, list[str], list[str]]:
    gaps = item.gaps.copy()
    if not selected:
        selected = list(item.sources)
    if not set(selected) <= item.sources.keys():
        gaps.append(REMEDIES["unsupported"])
        selected = []
    if not selected and not gaps:
        gaps.append("Supply evidence from the business document library")
    keys = list(
        dict.fromkeys(
            [
                *selected,
                *(name for name in item.requirement.required_fields if name in item.sources),
            ]
        )
    )
    text = "\n".join(item.sources[key] for key in keys)
    sources = [item.citations[key] for key in keys]
    return text, sources, gaps


class Optimizer:
    """Per-invocation working material stays outside durable graph state."""

    def __init__(
        self, repo: WorkflowRecords, state: State, brain: Reasoning, app: m.TenderApplication
    ) -> None:
        self.repo = repo
        self.state = state
        self.brain = brain
        self.app = app
        self.company = profile(repo, state)
        self.facts = evidence(repo, state["target"])
        require(self.facts.requirements and not self.facts.disqualified)
        self.files: dict[str, bytes] = {}
        self.items = collect(repo, self.company, self.facts, self.files)
        self.feedback: dict[str, str] = {}
        self.answers: dict[str, str] = {}
        self.gaps: dict[str, list[str]] = {}
        self.sources: dict[str, list[str]] = {}
        self.limit = state["limits"].get("revisions", 2)
        self.start = app.package_version + (1 if app.latest_version_id else 0)
        self.report: list[m.ValidationItem] = []
        self.ready = False

    @span("draft")
    def generate(self, state: Cycle) -> dict[str, Any]:
        context = {
            "title": self.facts.tender.title,
            "requirements": {
                key: {
                    "description": item.requirement.description,
                    "sources": item.sources,
                    "required_documents": [c.value for c in item.categories],
                    "missing_inputs": item.gaps,
                    "previous_response": self.answers.get(key, ""),
                    "correction": self.feedback.get(key, ""),
                }
                for key, item in self.items.items()
            },
        }
        proposal = Preparation.model_validate(self.brain.prepare(context))
        require(sorted(proposal.ordered_requirements) == sorted(self.items))
        choices = {row.requirement_id: row.sources for row in proposal.choices}
        require(len(choices) == len(proposal.choices) and choices.keys() <= self.items.keys())
        self.plan = proposal
        for key in proposal.ordered_requirements:
            if state["iteration"] >= 0 and key not in self.feedback:
                continue
            text, sources, gaps = response(self.items[key], choices.get(key, []))
            self.answers[key] = text
            self.sources[key] = sources
            self.gaps[key] = gaps
        return {"iteration": state["iteration"] + 1}

    @span("critique")
    def evaluate(self, state: Cycle) -> dict[str, Any]:
        review = Review.model_validate(
            self.brain.review(
                {
                    "title": self.facts.tender.title,
                    "responses": {
                        key: {
                            "requirement": item.requirement.description,
                            "response": self.answers[key],
                            "evidence": item.sources,
                            "attachments": item.attachments,
                        }
                        for key, item in self.items.items()
                    },
                }
            )
        )
        issues = {row.requirement_id: row.issue for row in review.findings}
        require(len(issues) == len(review.findings) and issues.keys() == self.items.keys())
        self.feedback = {}
        self.report = []
        self.rendered = self.answers.copy()
        for key in self.plan.ordered_requirements:
            self.inspect(key, issues[key])
        self.validate_package()
        self.ready = all(
            row.status == "supported" or row.classification == "optional" for row in self.report
        )
        self.save(state["iteration"])
        return {
            "revise": bool(self.feedback)
            and state["iteration"] < self.limit
            and self.facts.tender.closes_at > m.now()
        }

    def inspect(self, key: str, issue: str) -> None:
        item = self.items[key]
        req = item.requirement
        gaps = self.gaps[key].copy()
        deficiencies = []
        if gaps:
            deficiencies.append(
                "Unsupported source"
                if REMEDIES["unsupported"] in gaps
                else "Missing or unverified input"
            )
        if issue != "pass":
            if item.sources and not gaps and issue != "missing_attachment":
                self.feedback[key] = REMEDIES[issue]
            gaps.append(REMEDIES[issue])
            deficiencies.append(issue.replace("_", " "))
        if issue == "unsupported":
            self.rendered[key] = ""
        if gaps:
            self.rendered[key] += "\n" + "\n".join(
                f"[REQUIRED INPUT — {gap}. See {req.source_locator}.]" for gap in gaps
            )
        citation = f"{self.facts.tender.reference}, {req.source_locator}"
        if self.sources[key]:
            citation += " | " + " | ".join(self.sources[key])
        self.report.append(
            m.ValidationItem(
                blockers=tuple(sorted(item.blockers)),
                requirement_id=req.id,
                requirement=req.description,
                classification="unknown"
                if req.mandatory is None
                else "mandatory"
                if req.mandatory
                else "optional",
                status="unresolved" if gaps else "supported",
                supporting_evidence=(*self.sources[key], *item.attachments),
                citation=citation,
                deficiency=", ".join(deficiencies),
                corrective_action=". ".join(gaps),
            )
        )

    def validate_package(self) -> None:
        tender = self.facts.tender
        if tender.status != m.OpportunityStatus.OPEN or tender.closes_at <= m.now():
            self.report.append(
                m.ValidationItem(
                    requirement_id=None,
                    requirement="Closing deadline",
                    classification="mandatory",
                    status="unresolved",
                    supporting_evidence=(),
                    citation=f"{tender.reference}, {tender.closes_at.isoformat()}",
                    deficiency="The opportunity is closed",
                    corrective_action="Do not submit. Check the issuer's notice.",
                )
            )

    def save(self, iteration: int) -> None:
        revision = self.start + iteration
        content = render(
            Contents(self.company, self.facts.tender, revision, self.rendered, self.files),
            self.report,
        )
        check_files(content)
        version = m.ApplicationVersion(
            opportunity_id=self.facts.tender.id,
            id=identifier(self.state, f"version:{revision}"),
            business_id=self.company.id,
            application_id=self.app.id,
            revision=revision,
            iteration=iteration,
            report=tuple(self.report),
            source_digest=source_digest(self.repo, self.company, self.facts),
            archive_digest=sha256(content).hexdigest(),
            ready=self.ready,
        )
        self.repo.add(version)
        self.repo.save_archive(version.id, content)
        self.version = version

    def run(self) -> None:
        graph = StateGraph(cast("type[Any]", Cycle))
        graph.add_node("draft", self.generate)
        graph.add_node("evaluate", self.evaluate)
        graph.add_node("revise", self.generate)
        graph.add_edge(START, "draft")
        graph.add_edge("draft", "evaluate")
        graph.add_edge("revise", "evaluate")
        graph.add_conditional_edges("evaluate", lambda state: "revise" if state["revise"] else END)
        graph.compile(checkpointer=InMemorySaver()).invoke({"iteration": -1, "revise": False})

    def finish(self) -> m.TenderApplication:
        simulation = self.state["goal"] == "simulate"
        status = m.ApplicationStatus.WAITING_FOR_INPUT
        if self.ready:
            status = (
                m.ApplicationStatus.AWAITING_APPROVAL if simulation else m.ApplicationStatus.DRAFT
            )
        updated = self.app.model_copy(
            update={
                "focus": self.plan.focus,
                "manifest": tuple(map(UUID, self.plan.ordered_requirements)),
                "assessment_ids": tuple(UUID(row[0]) for row in self.facts.verified.values()),
                "latest_version_id": self.version.id,
                "package_version": self.version.revision,
                "preparation_step": self.state["steps"],
                "package_digest": self.version.archive_digest,
                "status": status,
            }
        )
        return self.repo.update(updated)


def prepare(repo: WorkflowRecords, state: State, brain: Reasoning) -> dict[str, Any]:
    if profile(repo, state).unverified_fields:
        return {
            "ready": False,
            "missing": ["business_profile"],
            "blockers": ["unverified_information"],
        }
    key = identifier(state, "application")
    app = repo.get(m.TenderApplication, key)
    if not app:
        require_available(repo, UUID(state["target"]))
        app = m.TenderApplication(
            id=key, business_id=UUID(state["business_id"]), opportunity_id=UUID(state["target"])
        )
        repo.add(app)
        execution = repo.get(m.AgentExecution, UUID(state["workflow_id"]))
        if not execution:
            raise LookupError
        repo.update(execution.model_copy(update={"application_id": key}))
    if app.preparation_step != state["steps"]:
        require(app.status in {m.ApplicationStatus.DRAFT, m.ApplicationStatus.WAITING_FOR_INPUT})
        run = Optimizer(repo, state, brain, app)
        run.run()
        app = run.finish()
    if not app.latest_version_id:
        raise LookupError
    version = repo.get(m.ApplicationVersion, app.latest_version_id)
    if not version:
        raise LookupError
    return {
        "blockers": sorted(
            {
                reason
                for row in version.report
                if row.classification != "optional"
                for reason in row.blockers
            }
        ),
        "drafts": [str(key)],
        "version_id": str(version.id),
        "ready": version.ready,
        "missing": [
            str(row.requirement_id or "deadline")
            for row in version.report
            if row.status == "unresolved" and row.classification != "optional"
        ],
        "digest": app.package_digest,
        "application_revision": app.version,
        "application_version": app.package_version,
        "pending_approvals": [],
    }
