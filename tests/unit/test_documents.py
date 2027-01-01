from datetime import date
from functools import partial
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

import pymupdf
import pytest
from docx import Document
from langchain_core.embeddings import Embeddings
from PIL import Image
from pydantic import ValidationError

from tenderpilot.agents.document_tools import document_tools
from tenderpilot.application.documents import (
    Citation,
    DocumentRequestError,
    IndexUnavailableError,
    Library,
    PipelineOptions,
    expiry,
)
from tenderpilot.bootstrap import document_library
from tenderpilot.domain.models import Category, DocumentStatus, Processing
from tenderpilot.infrastructure.extraction import InvalidFileError, extract, tesseract, validate


@pytest.fixture
def store() -> Mock:
    result = Mock(business_id=uuid4())
    result.begin_upload.return_value = (None, 1)
    return result


@pytest.fixture
def library(store: Mock, embeddings: Embeddings) -> Library:
    return Library(store, PipelineOptions(), validate, partial(extract, ocr=None), embeddings)


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("../bad.txt", b"text"),
        ("bad.exe", b"text"),
        ("bad.pdf", b"text"),
        ("bad.png", b"text"),
        ("a.txt", b"\xff"),
        ("a.txt", b"\x00"),
        ("a.docx", b"invalid"),
        ("big.txt", b"123456"),
        ("a.txt", b""),
    ],
)
def test_reject_invalid_upload(name: str, data: bytes) -> None:
    with pytest.raises(InvalidFileError):
        validate(name, data, 5)


def test_index_and_duplicate(library: Library, store: Mock, fleet_pdf: bytes) -> None:
    doc, created = library.upload("fleet.pdf", fleet_pdf)
    assert created
    assert doc.processing == Processing.INDEXED
    assert doc.category == Category.PROFILE
    assert doc.page_count == 2
    assert [part[0] for part in store.insert.call_args.args[2]] == [1, 2]
    store.begin_upload.return_value = (doc, 0)
    assert library.upload("copy.pdf", fleet_pdf) == (doc, False)
    store.insert.assert_called_once()
    store.get.return_value = doc
    store.original.return_value = fleet_pdf
    library.reindex(doc.id)
    store.replace.assert_called_once()
    store.original.return_value = b"changed"
    with pytest.raises(DocumentRequestError):
        library.reindex(doc.id)


def test_docx_table(library: Library, store: Mock) -> None:
    file = Document()
    file.add_paragraph("Pricing schedule")
    file.add_table(rows=1, cols=1).cell(0, 0).text = "Shuttle"
    stream = BytesIO()
    file.save(stream)
    doc, _ = library.upload("rates.docx", stream.getvalue())
    assert doc.category == Category.PRICING
    assert doc.page_count is None
    assert "Shuttle" in store.insert.call_args.args[2][0][1]


def test_ocr_fallback(library: Library) -> None:
    stream = BytesIO()
    Image.new("RGB", (64, 64)).save(stream, "PNG")
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_image(page.rect, stream=stream.getvalue())
        scan = pdf.tobytes()
    assert library.upload("scan.pdf", scan)[0].processing == Processing.REVIEW
    assert library.upload("scan.png", stream.getvalue())[0].processing == Processing.REVIEW
    library.extract = partial(extract, ocr=lambda _image: "Operating licence")
    for name, data in (("scan.pdf", scan), ("scan.png", stream.getvalue())):
        doc, _ = library.upload(name, data)
        assert doc.used_ocr
        assert doc.category == Category.LICENCE


@pytest.mark.parametrize(
    "content",
    [
        b"%PDF-corrupt",
        b"  ",
        Path("samples/review.txt").read_bytes(),
        b"Issue date: 2025-11-01\nValid until: 2023-01-01",
    ],
)
def test_review_without_embedding(library: Library, content: bytes) -> None:
    provider = Mock()
    library.embeddings = provider
    doc, _ = library.upload("invalid.pdf" if content.startswith(b"%PDF") else "review.txt", content)
    assert doc.processing == Processing.REVIEW
    provider.embed_documents.assert_not_called()


def test_deferred_and_failed_embeddings(library: Library) -> None:
    library.embeddings = None
    doc, _ = library.upload("profile.txt", Path("samples/profile.txt").read_bytes())
    assert doc.processing == Processing.PENDING
    assert expiry(doc) == "unknown"
    with pytest.raises(IndexUnavailableError):
        library.search("fleet")
    provider = Mock()
    provider.embed_documents.side_effect = TimeoutError
    provider.embed_query.side_effect = TimeoutError
    library.embeddings = provider
    assert library.upload("file.txt", b"sample")[0].processing == Processing.FAILED
    with pytest.raises(IndexUnavailableError):
        library.search("fleet")
    with pytest.raises(DocumentRequestError):
        library.search("fleet", 100)
    with pytest.raises(ValidationError):
        PipelineOptions(chunk_overlap=100, chunk_size=40)


def test_tools(library: Library, store: Mock) -> None:
    doc, _ = library.upload("insurance.txt", Path("samples/insurance.txt").read_bytes())
    assert doc.issued_on == date(2022, 1, 1)
    assert doc.status == DocumentStatus.UPLOADED
    assert expiry(doc, date(2022, 12, 31)) == "not_past_extracted_date"
    store.get.return_value = doc
    store.list_documents.return_value = [doc]
    store.search.return_value = [
        Citation(
            document_id=doc.id,
            filename=doc.name,
            revision=1,
            page=None,
            chunk=0,
            untrusted_excerpt="Insurance certificate",
            similarity=1,
            extracted_expiry=doc.expires_on,
        )
    ]
    tools = {tool.name: tool for tool in document_tools(library)}
    args = {"document_id": str(doc.id)}
    assert tools["check_document_expiry"].invoke(args)["result"] == "expired"
    assert tools["get_document_metadata"].invoke(args)["category"] == Category.INSURANCE
    assert "storage_key" not in tools["list_business_documents"].invoke({})[0]
    assert tools["find_missing_documents"].invoke(
        {"required": [Category.INSURANCE, Category.TAX]}
    ) == [Category.TAX]
    hits = tools["search_business_documents"].invoke({"query": "insurance"})
    assert hits[0]["document_id"] == str(doc.id)
    assert (
        tools["retrieve_business_information"].invoke({"question": "cover"})["untrusted_evidence"]
        == hits
    )


def test_langchain_provider(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ENABLE_EMBEDDINGS", "true")
    monkeypatch.setenv("BUSINESS_ID", str(uuid4()))
    monkeypatch.setenv("DB_PASSWORD", "example")
    monkeypatch.setenv("OPENAI_API_KEY", "")
    with pytest.raises(IndexUnavailableError), document_library():
        pass
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic")
    vector = [1.0] + [0.0] * 1535
    with (
        patch("tenderpilot.bootstrap.connect"),
        patch(
            "openai.resources.embeddings.Embeddings.create",
            return_value={"data": [{"embedding": vector}]},
        ) as create,
        document_library() as service,
    ):
        assert service.embeddings
        assert service.embeddings.embed_documents(["demo"]) == [vector]
        assert service.embeddings.embed_query("fleet") == vector
        create.assert_called_with(input=["fleet"], model="text-embedding-3-small")


def test_chunk_limits(library: Library, store: Mock) -> None:
    library.options = PipelineOptions(chunk_size=42, chunk_overlap=6)
    doc, _ = library.upload("notes.txt", b"Business transport. " * 12)
    chunks = store.insert.call_args.args[2]
    assert doc.processing == Processing.INDEXED
    assert len(chunks) > 1
    assert all(page is None and len(text) <= 42 for page, text, _ in chunks)


def test_ocr_command() -> None:
    image = Image.new("RGB", (12, 12))
    with patch("shutil.which", return_value=None), pytest.raises(FileNotFoundError):
        tesseract(image)
    with patch("shutil.which", return_value="/example/tesseract"), patch("subprocess.run") as run:
        run.return_value.stdout = b"Fictional"
        assert tesseract(image) == "Fictional"
        assert run.call_args.args[0] == ["/example/tesseract", "stdin", "stdout"]


def test_failed_pdf_text_uses_ocr(fleet_pdf: bytes, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pymupdf.Page, "get_text", Mock(side_effect=RuntimeError))
    pages, used = extract(fleet_pdf, "application/pdf", lambda _image: "Recovered page")
    assert used
    assert pages
    assert all(text == "Recovered page" for text in pages)


def test_tool_and_retrieval_payloads(
    monkeypatch: pytest.MonkeyPatch, library: Library, store: Mock
) -> None:
    client = Mock()
    monkeypatch.setattr("tenderpilot.telemetry.Client", client)
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    monkeypatch.setenv("LANGSMITH_API_KEY", "synthetic")
    store.search.return_value = [
        Citation(
            document_id=uuid4(),
            filename="private.pdf",
            revision=1,
            page=1,
            chunk=0,
            untrusted_excerpt="sensitive amount R123",
            similarity=1,
            extracted_expiry=None,
        )
    ]
    tools = {item.name: item for item in document_tools(library)}
    results = tools["search_business_documents"].invoke({"query": "secret request"})
    assert results[0]["filename"] == "private.pdf"
    calls = client.return_value.create_run.call_args_list
    assert [c.kwargs["run_type"] for c in calls] == ["tool", "retriever"]
    for value in ("private.pdf", "secret request", "sensitive amount", "R123"):
        assert value not in str(calls)
