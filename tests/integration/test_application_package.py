import os
from functools import partial
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock
from uuid import UUID, uuid4
from zipfile import ZipFile

import pytest
from docx import Document
from langchain_core.embeddings import Embeddings
from streamlit.testing.v1 import AppTest

from tenderpilot.application.documents import Library, PipelineOptions
from tenderpilot.bootstrap import download_package
from tenderpilot.domain import models as m
from tenderpilot.infrastructure.database import DatabaseSettings, connect
from tenderpilot.infrastructure.document_store import PgDocuments
from tenderpilot.infrastructure.extraction import extract, validate
from tenderpilot.infrastructure.migrate import migrate
from tenderpilot.infrastructure.repositories import PostgresRepository
from tenderpilot.infrastructure.workflows import checkpointer, postgres_workflows

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("RUN_DB_TESTS") != "1", reason="Requires disposable Compose database"
    ),
]


def test_postgres_package(
    transport: m.BusinessProfile,
    tender: m.TenderOpportunity,
    embeddings: Embeddings,
    reasoner: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = DatabaseSettings()
    owner = transport.id
    raw = Path("samples/profile.txt").read_bytes()
    with connect(settings) as db:
        migrate(db)
        repo = PostgresRepository(db, owner)
        repo.add(transport)
        repo.add(tender)
        store = PgDocuments(db, owner)
        library = Library(
            store, PipelineOptions(), validate, partial(extract, ocr=None), embeddings
        )
        doc, _ = library.upload("profile.txt", raw)
        repo.update(doc.model_copy(update={"status": m.DocumentStatus.VERIFIED}))
        req = m.TenderRequirement(
            business_id=owner,
            opportunity_id=tender.id,
            description="Attach a company profile describing buses",
            mandatory=True,
            source_locator="Part A",
            required_attachments=(m.Category.PROFILE,),
        )
        repo.add(req)
        repo.add(
            m.EligibilityAssessment(
                business_id=owner,
                requirement_id=req.id,
                document_id=doc.id,
                evidence_locator="fleet",
                rationale="Verified fixture",
                status=m.Eligibility.ELIGIBLE,
            )
        )
    with checkpointer(settings) as saver:
        saver.setup()
    with postgres_workflows(
        settings, owner, reasoner, authorize=Mock(return_value=False), embeddings=embeddings
    ) as api:
        result = api.start("Prepare an application", tender_id=tender.id)
    assert result["task"] == "review"
    assert result["status"] == "waiting"
    assert result["ready"]
    assert "wheelchair" not in str(result)
    key = UUID(result["version_id"])
    monkeypatch.setenv("BUSINESS_ID", str(owner))
    with ZipFile(BytesIO(download_package(key))) as archive:
        assert archive.read(f"attachments/{doc.id}.txt") == raw
        responses = Document(BytesIO(archive.read("03-responses.docx")))
        assert any("wheelchair" in p.text for p in responses.paragraphs)
        assert b"chunk 0" in archive.read("validation.json")
    page = AppTest.from_file(str(Path("app/Home.py").resolve()), default_timeout=15).run()
    page.switch_page("pages/2_Applications.py").run()
    assert not page.exception
    assert page.get("download_button")
    monkeypatch.setenv("BUSINESS_ID", str(uuid4()))
    with pytest.raises(LookupError):
        download_package(key)
