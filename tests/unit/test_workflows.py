from contextlib import nullcontext
from io import BytesIO
from threading import Barrier
from typing import Any
from unittest.mock import Mock
from uuid import UUID, uuid4
from zipfile import ZipFile

import pytest
from docx import Document
from langgraph.checkpoint.memory import InMemorySaver

from tenderpilot.agents.contracts import (
    ChatReasoning,
    Evaluation,
    Finding,
    Limits,
    Preparation,
    Review,
    Route,
    SourceChoice,
)
from tenderpilot.agents.operations import PolicyError
from tenderpilot.agents.workflows import Reply, Workflows
from tenderpilot.application.documents import Citation
from tenderpilot.domain import models as m


class Records:
    def __init__(self) -> None:
        self.rows: dict[UUID, m.Record] = {}
        self.files: dict[UUID, bytes] = {}
        self.hits: list[Citation] = []
        self.queries: list[str] = []

    def retrieve(self, query: str, document_ids: set[UUID]) -> list[Citation]:
        self.queries.append(query)
        return [hit for hit in self.hits if hit.document_id in document_ids]

    def original(self, document_id: UUID) -> bytes:
        return self.files[document_id]

    def save_archive(self, version_id: UUID, content: bytes) -> None:
        self.files[version_id] = content

    def archive(self, version_id: UUID) -> bytes:
        return self.files[version_id]

    def get[T: m.BusinessProfile | m.CompanyRecord](
        self, model: type[T], record_id: UUID
    ) -> T | None:
        row = self.rows.get(record_id)
        return row if isinstance(row, model) else None

    def add(self, record: m.BusinessProfile | m.CompanyRecord) -> None:
        assert record.id not in self.rows
        self.rows[record.id] = record

    def update[T: m.BusinessProfile | m.CompanyRecord](self, record: T) -> T:
        self.rows[record.id] = record
        return record

    def find[T: m.CompanyRecord](self, model: type[T], **match: str) -> list[T]:
        return [
            row
            for row in list(self.rows.values())
            if isinstance(row, model)
            and all(str(getattr(row, key)) == value for key, value in match.items())
        ]


@pytest.fixture
def records(transport: m.BusinessProfile, tender: m.TenderOpportunity) -> Records:
    repo = Records()
    repo.add(transport)
    repo.add(tender)
    return repo


@pytest.fixture
def service(records: Records, transport: m.BusinessProfile, reasoner: Mock) -> Workflows:
    return Workflows(
        transport.id,
        lambda: nullcontext(records),
        reasoner,
        InMemorySaver(),
        lock=lambda _key: nullcontext(),
        authorize=lambda owner, actor: owner == actor,
    )


def test_parallel_and_direct(
    service: Workflows, records: Records, tender: m.TenderOpportunity, reasoner: Mock
) -> None:
    records.add(tender.model_copy(update={"id": uuid4(), "title": "Office paper"}))
    barrier = Barrier(2, timeout=4)

    def evaluate(ctx: dict[str, Any]) -> Evaluation:
        barrier.wait()
        return Evaluation(fit="suitable" if ctx["title"] == tender.title else "unsuitable")

    reasoner.evaluate.side_effect = evaluate
    result = service.start("Find suitable transport tenders")
    assert result["completed"] == ["discover", "evaluate"]
    assert result["selected"] == [str(tender.id)]
    assert len(result["assessments"]) == 2
    assert result["calls"] == 3
    assert result["status"] == "completed"
    reasoner.evaluate.side_effect = None
    direct = service.start("Evaluate this tender", tender_id=tender.id)
    assert direct["completed"] == ["evaluate"]
    assert direct["workflow_id"] != result["workflow_id"]
    assert direct["missing"] == ["requirements_unknown"]
    gaps = service.start("Identify missing compliance documents")
    assert gaps["completed"] == ["documents"]
    assert gaps["missing"] == ["Insurance certificate"]
    assert all(row.summary and row.duration_ms is not None for row in records.find(m.AgentEvent))


def test_replan_after_input(
    service: Workflows,
    records: Records,
    tender: m.TenderOpportunity,
    evidence_rows: list[m.CompanyRecord],
) -> None:
    waiting = service.start("Prepare a draft", tender_id=tender.id)
    assert waiting["status"] == "waiting"
    assert waiting["task"] == "input"
    for row in evidence_rows:
        records.add(row)
    result = service.recover(
        UUID(waiting["workflow_id"]),
        reply=Reply(interrupt_id=waiting["__interrupt__"][0].id, decision="retry"),
        actor=service.owner,
    )
    assert result["status"] == "completed"
    assert result["drafts"]
    assert not result["submissions"]
    assert not result["missing"]


def test_retries(service: Workflows, reasoner: Mock, tender: m.TenderOpportunity) -> None:
    reasoner.evaluate.side_effect = [TimeoutError("private"), Evaluation(fit="suitable")]
    result = service.start("Evaluate tender", tender_id=tender.id)
    assert result["status"] == "completed"
    assert result["calls"] == 2
    assert max(result["retries"].values()) == 1
    assert "private" not in str(result)
    reasoner.evaluate.side_effect = TimeoutError
    failed = service.start("Evaluate tender", tender_id=tender.id, limits=Limits(retries=1))
    assert failed["calls"] == 2
    assert failed["status"] == "failed"
    assert failed["errors"][-1]["kind"] == "transient"


@pytest.mark.parametrize(
    ("limits", "reason"), [(Limits(steps=1), "step_budget"), (Limits(tools=1), "tool_budget")]
)
def test_limits(service: Workflows, limits: Limits, reason: str) -> None:
    result = service.start("Find tenders", limits=limits)
    assert result["errors"][-1]["kind"] == reason
    assert result["status"] == "blocked"


def test_forbidden_action(service: Workflows, reasoner: Mock, records: Records) -> None:
    reasoner.decide.side_effect = None
    reasoner.decide.return_value = Route.model_validate(
        {
            "action": "submit",
            "goal": "simulate",
            "plan": ["submit"],
            "summary": "simulate approved package",
            "categories": [],
        }
    )
    assert service.start("Find tenders")["status"] == "blocked"
    assert not records.find(m.SubmissionRecord)
    with pytest.raises(PolicyError):
        service.start("Evaluate", tender_id=uuid4())


@pytest.mark.parametrize("outcome", ["approve", "reject", "stale"])
def test_simulation(
    outcome: str,
    service: Workflows,
    records: Records,
    tender: m.TenderOpportunity,
    evidence_rows: list[m.CompanyRecord],
) -> None:
    for row in evidence_rows:
        records.add(row)
    pending = service.start("Simulate an application", tender_id=tender.id, allow_simulation=True)
    assert pending["task"] == "approval"
    thread = service.application_thread(UUID(pending["drafts"][0]))
    assert service.recover(thread)["status"] == "waiting"
    reply = Reply(
        interrupt_id=pending["__interrupt__"][0].id,
        decision="reject" if outcome == "reject" else "approve",
        request_id=UUID(pending["pending_approvals"][0]),
        digest=pending["digest"],
    )
    with pytest.raises(PolicyError):
        service.recover(thread, reply=reply, actor=uuid4())
    with pytest.raises(PolicyError):
        service.recover(
            thread, reply=reply.model_copy(update={"digest": "wrong"}), actor=service.owner
        )
    if outcome == "stale":
        records.update(tender.model_copy(update={"version": 2}))
    result = service.recover(thread, reply=reply, actor=service.owner)
    assert (
        result["status"]
        == {"approve": "completed", "reject": "cancelled", "stale": "blocked"}[outcome]
    )
    assert len(records.find(m.SubmissionRecord)) == int(outcome == "approve")
    with pytest.raises(PolicyError):
        service.recover(thread, reply=reply, actor=service.owner)


def test_ineligible_blocks_application(
    service: Workflows,
    records: Records,
    tender: m.TenderOpportunity,
    evidence_rows: list[m.CompanyRecord],
) -> None:
    for row in evidence_rows:
        if isinstance(row, m.EligibilityAssessment):
            records.add(row.model_copy(update={"status": m.Eligibility.INELIGIBLE}))
        else:
            records.add(row)
    result = service.start("Prepare an application", tender_id=tender.id)
    assert result["status"] == "blocked"
    assert result["assessments"][str(tender.id)]["eligibility"] == "ineligible"
    assert not result["selected"]
    assert not result["drafts"]


def test_unchanged_retry_loop(service: Workflows, tender: m.TenderOpportunity) -> None:
    snapshot = service.start("Prepare a draft", tender_id=tender.id)
    for _ in range(2):
        snapshot = service.recover(
            UUID(snapshot["workflow_id"]),
            actor=service.owner,
            reply=Reply(interrupt_id=snapshot["__interrupt__"][0].id, decision="retry"),
        )
    assert snapshot["status"] == "blocked"
    assert snapshot["errors"][-1]["kind"] == "loop"


def test_flexible_order(
    service: Workflows,
    reasoner: Mock,
    tender: m.TenderOpportunity,
    records: Records,
    evidence_rows: list[m.CompanyRecord],
) -> None:
    for item in evidence_rows:
        records.add(item)
    initial = reasoner.decide.side_effect

    def alternate(ctx: dict[str, Any]) -> Route:
        if not ctx["goal"]:
            return Route.model_validate(
                {
                    "goal": "prepare",
                    "action": "documents",
                    "categories": ["Insurance certificate"],
                    "plan": ["documents", "evaluate", "prepare"],
                    "summary": "check evidence",
                }
            )
        return initial(ctx)

    reasoner.decide.side_effect = alternate
    first = service.start("Prepare an application", tender_id=tender.id)
    assert first["completed"] == ["documents", "evaluate", "prepare"]
    reasoner.decide.side_effect = initial
    second = service.start("Prepare an application", tender_id=tender.id)
    assert second["completed"] == ["evaluate", "prepare"]
    assert first["drafts"] != second["drafts"]


def test_structured_chat_adapter() -> None:
    model = Mock()
    model.with_structured_output.return_value.invoke.side_effect = [
        {
            "goal": "find",
            "action": "discover",
            "plan": ["discover", "evaluate"],
            "categories": [],
            "summary": "search catalogue",
        },
        {"fit": "uncertain"},
        {"focus": "delivery", "ordered_requirements": ["example"]},
    ]
    brain = ChatReasoning(model)
    assert brain.decide({"objective": "Find transport opportunities"}).action == "discover"
    assert brain.evaluate({}).fit == "uncertain"
    assert brain.prepare({}).focus == "delivery"
    assert model.with_structured_output.call_count == 3


def read_word(content: bytes, name: str = "03-responses.docx") -> str:
    with ZipFile(BytesIO(content)) as archive:
        return "\n".join(p.text for p in Document(BytesIO(archive.read(name))).paragraphs)


def test_revision_selects_cited_evidence(
    service: Workflows,
    records: Records,
    reasoner: Mock,
    tender: m.TenderOpportunity,
    evidence_rows: list[m.CompanyRecord],
) -> None:
    req, doc, _ = evidence_rows
    for row in evidence_rows:
        records.add(row)
    key = str(req.id)
    text = "Passenger cover includes accessible buses."
    hit = Citation(
        document_id=doc.id,
        filename="Insurance",
        revision=1,
        page=3,
        chunk=4,
        untrusted_excerpt=text,
        similarity=0.8,
        extracted_expiry=None,
    )
    records.hits = [
        hit,
        hit.model_copy(update={"document_id": uuid4(), "untrusted_excerpt": "Unrelated secret"}),
    ]
    reasoner.prepare.side_effect = [
        Preparation(
            ordered_requirements=[key],
            focus="delivery",
            choices=[SourceChoice(requirement_id=key, sources=[source])],
        )
        for source in ["reference", f"{doc.id}/4"]
    ]
    reasoner.review.side_effect = [
        Review(findings=[Finding(requirement_id=key, issue="unclear")]),
        Review(findings=[Finding(requirement_id=key, issue="pass")]),
    ]
    result = service.start("Prepare draft", tender_id=tender.id)
    assert result["ready"]
    assert text not in str(result)
    assert records.queries == ["Passenger cover"]
    first, second = records.find(m.ApplicationVersion)
    assert first.report[0].deficiency == "unclear"
    assert not first.ready
    assert second.revision == 2
    assert "page 3" in second.report[0].citation
    assert text not in read_word(records.archive(first.id))
    assert text in read_word(records.archive(second.id))
    assert "Unrelated secret" not in str(reasoner.prepare.call_args_list)
    assert "Clarify" in str(reasoner.prepare.call_args)
    for name in ["01-cover-letter.docx", "02-capabilities.docx", "04-checklist.docx"]:
        assert tender.reference in read_word(records.archive(second.id), name)


def test_missing_attachment_and_field(
    service: Workflows,
    records: Records,
    tender: m.TenderOpportunity,
    evidence_rows: list[m.CompanyRecord],
) -> None:
    req, doc, assessment = evidence_rows
    records.add(
        req.model_copy(
            update={
                "required_fields": ("cidb_number",),
                "required_attachments": (m.Category.INSURANCE,),
                "requires_signed_form": True,
            }
        )
    )
    records.add(doc)
    records.add(assessment)
    result = service.start("Simulate submission", tender_id=tender.id, allow_simulation=True)
    assert result["task"] == "input"
    assert not result["ready"]
    assert not records.find(m.ApprovalRequest)
    text = read_word(records.archive(UUID(result["version_id"])))
    assert "REQUIRED INPUT" in text
    assert "cidb_number" in text
    assert "Insurance certificate" in text
    assert "signed form" in text
    assert "p.2" in text


def test_bad_source_never_becomes_claim(
    service: Workflows,
    records: Records,
    reasoner: Mock,
    tender: m.TenderOpportunity,
    evidence_rows: list[m.CompanyRecord],
) -> None:
    for row in evidence_rows:
        records.add(row)
    key = str(evidence_rows[0].id)
    reasoner.prepare.side_effect = None
    reasoner.prepare.return_value = Preparation(
        ordered_requirements=[key],
        focus="delivery",
        choices=[SourceChoice(requirement_id=key, sources=["Invented price R50000"])],
    )
    result = service.start("Prepare", tender_id=tender.id)
    assert result["status"] == "waiting"
    assert "R50000" not in read_word(records.archive(UUID(result["version_id"])))
    assert "unsupported" in records.find(m.ApplicationVersion)[0].report[0].corrective_action


@pytest.mark.parametrize("maximum", [0, 2])
def test_optimizer_limit(  # noqa: PLR0913, PLR0917
    maximum: int,
    service: Workflows,
    records: Records,
    reasoner: Mock,
    tender: m.TenderOpportunity,
    evidence_rows: list[m.CompanyRecord],
) -> None:
    for row in evidence_rows:
        records.add(row)
    reasoner.review.side_effect = None
    reasoner.review.return_value = Review(
        findings=[Finding(requirement_id=str(evidence_rows[0].id), issue="inadequate")]
    )
    result = service.start(
        "Simulate submission",
        tender_id=tender.id,
        allow_simulation=True,
        limits=Limits(revisions=maximum),
    )
    assert reasoner.review.call_count == maximum + 1
    assert len(records.find(m.ApplicationVersion)) == maximum + 1
    assert not records.find(m.ApprovalRequest)
    assert result["status"] == "waiting"


def test_correct_missing_evidence(
    service: Workflows,
    records: Records,
    tender: m.TenderOpportunity,
    evidence_rows: list[m.CompanyRecord],
) -> None:
    req, doc, assessment = evidence_rows
    records.add(req)
    result = service.start("Prepare", tender_id=tender.id)
    assert result["missing"] == [str(req.id)]
    records.add(doc)
    records.add(assessment)
    final = service.resume_application(
        UUID(result["drafts"][0]),
        actor=service.owner,
        reply=Reply(interrupt_id=result["__interrupt__"][0].id, decision="retry"),
    )
    assert final["ready"]
    assert final["drafts"] == result["drafts"]
    assert len(records.find(m.ApplicationVersion)) == 2


def test_deadline_during_generation(  # noqa: PLR0913, PLR0917
    service: Workflows,
    records: Records,
    tender: m.TenderOpportunity,
    reasoner: Mock,
    evidence_rows: list[m.CompanyRecord],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for row in evidence_rows:
        records.add(row)
    review = reasoner.review.side_effect

    def after_close(context: dict[str, Any]) -> Review:
        monkeypatch.setattr(m, "now", lambda: tender.closes_at)
        return review(context)

    reasoner.review.side_effect = after_close
    result = service.start("Simulate", tender_id=tender.id, allow_simulation=True)
    assert not result["ready"]
    assert "deadline" in result["missing"]
    assert not records.find(m.ApprovalRequest)


def test_implicit_attachment_and_optional_warning(
    service: Workflows,
    records: Records,
    tender: m.TenderOpportunity,
    evidence_rows: list[m.CompanyRecord],
) -> None:
    for row in evidence_rows:
        records.add(row)
    records.add(
        m.TenderRequirement(
            business_id=service.owner,
            opportunity_id=tender.id,
            mandatory=False,
            description="Provide a pricing schedule.",
            source_locator="Annexure 6",
        )
    )
    result = service.start("Prepare", tender_id=tender.id)
    assert result["ready"]
    report = records.find(m.ApplicationVersion)[0].report
    assert report[-1].classification == "optional"
    assert report[-1].status == "unresolved"
    assert "Pricing schedule" in report[-1].corrective_action


def test_archive_tamper_blocks_receipt(
    service: Workflows,
    records: Records,
    tender: m.TenderOpportunity,
    evidence_rows: list[m.CompanyRecord],
) -> None:
    for row in evidence_rows:
        records.add(row)
    draft = service.start("Simulate", tender_id=tender.id, allow_simulation=True)
    records.files[UUID(draft["version_id"])] = b"replacement"
    reply = Reply(
        interrupt_id=draft["__interrupt__"][0].id,
        decision="approve",
        request_id=UUID(draft["pending_approvals"][0]),
        digest=draft["digest"],
    )
    final = service.recover(UUID(draft["workflow_id"]), actor=service.owner, reply=reply)
    assert final["status"] == "blocked"
    assert not records.find(m.SubmissionRecord)
