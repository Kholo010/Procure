import os
from collections.abc import Generator
from functools import partial
from pathlib import Path
from uuid import uuid4

import pytest
from langchain_core.embeddings import Embeddings
from psycopg import Connection
from psycopg.errors import ForeignKeyViolation
from streamlit.testing.v1 import AppTest

from tenderpilot.application.documents import Library, PipelineOptions
from tenderpilot.application.repositories import WriteConflictError
from tenderpilot.bootstrap import document_library
from tenderpilot.domain import models as m
from tenderpilot.infrastructure.database import DatabaseSettings, connect
from tenderpilot.infrastructure.document_store import PgDocuments
from tenderpilot.infrastructure.extraction import extract, validate
from tenderpilot.infrastructure.migrate import migrate
from tenderpilot.infrastructure.repositories import PostgresRepository

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("RUN_DB_TESTS") != "1", reason="Requires disposable Compose database"
    ),
]


@pytest.fixture
def db() -> Generator[Connection]:
    with connect(DatabaseSettings()) as connection:
        migrate(connection)
        migrate(connection)
        with connection.transaction(force_rollback=True):
            yield connection


def test_scope_and_conflicts(
    db: Connection, transport: m.BusinessProfile, stationery: m.BusinessProfile
) -> None:
    repo = PostgresRepository(db, transport.id)
    other = PostgresRepository(db, stationery.id)
    repo.add(transport)
    other.add(stationery)
    assert repo.get(m.BusinessProfile, transport.id) == transport
    assert other.get(m.BusinessProfile, transport.id) is None
    with pytest.raises(PermissionError):
        other.add(transport)
    updated = repo.update(transport.model_copy(update={"trading_name": "New name"}))
    assert updated.version == 2
    assert updated.updated_at > transport.updated_at
    with pytest.raises(WriteConflictError):
        repo.update(transport)
    tender = example_opportunity(transport)
    repo.add(tender)
    assert other.get(m.TenderOpportunity, tender.id) is None
    with pytest.raises(ForeignKeyViolation), db.transaction():
        other.add(m.TenderApplication(business_id=stationery.id, opportunity_id=tender.id))


def example_opportunity(profile: m.BusinessProfile) -> m.TenderOpportunity:
    return m.TenderOpportunity.model_validate(
        {
            "business_id": profile.id,
            "title": "Staff shuttle",
            "issuer": "Example District",
            "reference": "TEST-01",
            "source_url": "https://example.org",
            "closes_at": "2028-04-15T12:00:00+02:00",
        }
    )


def test_related_records(db: Connection, transport: m.BusinessProfile) -> None:
    owner = transport.id
    repo = PostgresRepository(db, owner)
    repo.add(transport)
    tender = example_opportunity(transport)
    doc = m.SupportingDocument(business_id=owner, name="Fleet", storage_key="synthetic/fleet")
    requirement = m.TenderRequirement(
        business_id=owner, opportunity_id=tender.id, description="Two buses", source_locator="p.1"
    )
    assessment = m.EligibilityAssessment(
        business_id=owner,
        requirement_id=requirement.id,
        document_id=doc.id,
        evidence_locator="p.3",
        rationale="Fleet size",
        status=m.Eligibility.ELIGIBLE,
    )
    app = m.TenderApplication(business_id=owner, opportunity_id=tender.id)
    run = m.AgentExecution(
        business_id=owner, agent="reviewer", application_id=app.id, thread_id=uuid4()
    )
    event = m.AgentEvent(business_id=owner, execution_id=run.id, kind=m.EventType.STARTED)
    pending = m.ApprovalRequest(
        business_id=owner, application_id=app.id, package_version=1, package_digest="fixture"
    )
    approved = pending.model_copy(
        update={
            "id": uuid4(),
            "decided_at": m.now(),
            "decided_by": uuid4(),
            "status": m.Decision.APPROVED,
        }
    )
    receipt = m.SubmissionRecord(
        business_id=owner,
        approval_id=approved.id,
        application_id=app.id,
        package_version=1,
        package_digest="fixture",
        simulated_receipt="SIM-1",
    )
    response = m.TenderResponse(
        business_id=owner, submission_id=receipt.id, status=m.ResponseStatus.RECEIVED
    )
    for record in (tender, doc, requirement, assessment, app, run, event, pending, approved):
        repo.add(record)
        assert repo.get(type(record), record.id) == record
    for change in (
        {"approval_id": pending.id},
        {"package_digest": "altered"},
        {"package_version": 2},
    ):
        with pytest.raises(ForeignKeyViolation), db.transaction():
            repo.add(receipt.model_copy(update=change))
    repo.add(receipt)
    repo.add(response)
    assert repo.get(m.SubmissionRecord, receipt.id) == receipt
    assert repo.get(m.TenderResponse, response.id) == response
    with pytest.raises(WriteConflictError):
        repo.add(receipt.model_copy(update={"id": uuid4()}))


def test_profile_form(
    db: Connection, monkeypatch: pytest.MonkeyPatch, transport: m.BusinessProfile
) -> None:
    monkeypatch.setenv("BUSINESS_ID", str(transport.id))
    path = str(Path(__file__).resolve().parents[2] / "app/pages/Profile.py")
    page = AppTest.from_file(path).run(timeout=15)
    assert not page.exception
    for widget, value in zip(
        page.text_input,
        [
            transport.registered_name,
            "",
            transport.registration_number,
            transport.address,
            transport.contact_person,
            transport.email,
            transport.telephone,
            "",
            "Passenger transport",
        ],
        strict=False,
    ):
        widget.input(value)
    page.selectbox[0].select("Gauteng")
    page.button[0].click().run()
    assert page.success
    assert not page.exception
    page = AppTest.from_file(path).run(timeout=15)
    assert page.text_input[0].value == transport.registered_name
    page.text_input[1].input("Updated trading name")
    page.button[0].click().run()
    assert page.success
    assert not page.exception
    saved = PostgresRepository(db, transport.id).get(m.BusinessProfile, transport.id)
    assert saved
    assert saved.version == 2
    assert saved.trading_name == "Updated trading name"


def test_populated_form_preserves_optional_fields(
    monkeypatch: pytest.MonkeyPatch, transport: m.BusinessProfile
) -> None:
    monkeypatch.setenv("BUSINESS_ID", str(transport.id))
    with connect(DatabaseSettings()) as connection:
        migrate(connection)
        PostgresRepository(connection, transport.id).add(transport)
    path = str(Path(__file__).resolve().parents[2] / "app/pages/Profile.py")
    page = AppTest.from_file(path).run(timeout=15)
    assert not page.exception
    page.button[0].click().run()
    assert not page.exception
    assert page.success
    with connect(DatabaseSettings()) as connection:
        result = PostgresRepository(connection, transport.id).get(m.BusinessProfile, transport.id)
        assert result
        exclude = {"version", "updated_at"}
        assert result.model_dump(exclude=exclude) == transport.model_dump(exclude=exclude)


def test_changed_migration_rejected(db: Connection) -> None:
    db.execute("UPDATE schema_migrations SET checksum='modified' WHERE name='001_domain.sql'")
    with pytest.raises(RuntimeError, match="Applied migration changed"):
        migrate(db)


def test_document_lifecycle(
    db: Connection,
    transport: m.BusinessProfile,
    stationery: m.BusinessProfile,
    embeddings: Embeddings,
    fleet_pdf: bytes,
) -> None:
    def library(profile: m.BusinessProfile) -> Library:
        store = PgDocuments(db, profile.id)
        store.records.add(profile)
        return Library(store, PipelineOptions(), validate, partial(extract, ocr=None), embeddings)

    first = library(transport)
    other = library(stationery)
    doc, _ = first.upload("fleet.pdf", fleet_pdf)
    assert first.upload("copy.pdf", fleet_pdf) == (doc, False)
    assert first.store.original(doc.id) == fleet_pdf
    assert other.search("bus") == []
    with pytest.raises(LookupError):
        other.store.get(doc.id)
    with pytest.raises(LookupError):
        other.store.delete(doc.id)
    with pytest.raises(LookupError):
        other.store.original(doc.id)
    assert other.upload("fleet.pdf", fleet_pdf)[1]
    hits = first.search("bus")
    assert len(hits) == 2
    assert hits[0].page == 2
    assert hits[0].document_id == doc.id
    assert hits[0].filename == "fleet.pdf"
    assert "accessible buses" in hits[0].untrusted_excerpt
    assert first.reindex(doc.id).version == 2
    assert len(first.search("bus")) == 2
    first.store.delete(doc.id)
    assert first.search("bus") == []
    assert other.search("bus")
    with pytest.raises(LookupError):
        first.store.original(doc.id)


def test_revisions(db: Connection, transport: m.BusinessProfile, embeddings: Embeddings) -> None:
    store = PgDocuments(db, transport.id)
    store.records.add(transport)
    library = Library(store, PipelineOptions(), validate, partial(extract, ocr=None), embeddings)
    old, _ = library.upload("profile.txt", b"Old buses")
    new, _ = library.upload("PROFILE.txt", b"New fleet")
    assert new.revision == 2
    assert store.get(old.id).superseded
    assert len(store.list_documents()) == 2
    assert [hit.document_id for hit in library.search("bus")] == [new.id]
    store.delete(new.id)
    assert library.search("bus") == []


def test_documents_page(
    db: Connection, monkeypatch: pytest.MonkeyPatch, transport: m.BusinessProfile
) -> None:
    monkeypatch.setenv("BUSINESS_ID", str(transport.id))
    monkeypatch.setenv("ENABLE_EMBEDDINGS", "false")
    with connect(DatabaseSettings()) as connection:
        PostgresRepository(connection, transport.id).add(transport)
    with document_library() as library:
        doc, _ = library.upload("profile.txt", Path("samples/profile.txt").read_bytes())
    path = Path(__file__).resolve().parents[2] / "app/pages/1_Documents.py"
    page = AppTest.from_file(str(path)).run(timeout=15)
    assert not page.exception
    assert page.button(key=f"open-{doc.id}")
    page.checkbox(key=f"confirm-{doc.id}").check().run()
    page.button(key=f"delete-{doc.id}").click().run()
    assert not page.exception
    assert not PgDocuments(db, transport.id).list_documents()


def test_review_defaults_upgrade(
    db: Connection,
    transport: m.BusinessProfile,
    tender: m.TenderOpportunity,
    evidence_rows: list[m.CompanyRecord],
) -> None:
    repo = PostgresRepository(db, transport.id)
    repo.add(transport)
    repo.add(tender)
    for row in evidence_rows:
        repo.add(row)
    assessment = evidence_rows[-1]
    assert isinstance(assessment, m.EligibilityAssessment)
    db.execute(
        "UPDATE business_profiles SET payload=payload-'unverified_fields' WHERE id=%s",
        (transport.id,),
    )
    db.execute(
        "UPDATE eligibility_assessments SET payload=payload-'superseded' WHERE id=%s",
        (assessment.id,),
    )
    db.execute("DELETE FROM schema_migrations WHERE name='006_review_defaults.sql'")
    migrate(db)
    assert repo.update(transport).version == 2
    assert repo.update(assessment).version == 2
