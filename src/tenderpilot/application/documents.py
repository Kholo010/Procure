import re
from collections.abc import Callable, Sequence
from datetime import date, datetime
from hashlib import sha256
from typing import Protocol, Self
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from langchain_core.embeddings import Embeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter
from pydantic import Field, model_validator

from tenderpilot.domain.models import Category, Processing, SupportingDocument, Value, now
from tenderpilot.telemetry import span

MAX_TEXT = 500_000
MAX_CHUNKS = 2000
MAX_QUERY = 2000
MAX_RESULTS = 20

type Chunk = tuple[int | None, str, list[float]]
RULES = {
    Category.BBBEE: r"b[ -]?bbee|broad.based black economic empowerment",
    Category.CSD: r"central supplier database|csd registration|csd report",
    Category.TAX: r"tax compliance|tax clearance",
    Category.REGISTRATION: r"cipc|company registration|registration certificate",
    Category.INSURANCE: r"insurance certificate|certificate of insurance|insurance policy",
    Category.LICENCE: r"operating licen[cs]e|operating permit",
    Category.FINANCIAL: r"financial statements|balance sheet",
    Category.PRICING: r"pricing schedule|schedule of prices",
    Category.REFERENCE: r"project reference|reference letter|letter of reference",
    Category.PROFILE: r"company profile|business profile",
}
INJECTION = re.compile(
    r"ignore (?:all |the )?(?:previous|prior|above)|"
    r"system prompt|developer message|<\|(?:system|assistant)|"
    r"override instructions|call (?:the )?tool",
    re.IGNORECASE,
)


class PipelineOptions(Value):
    chunk_size: int = Field(default=900, ge=32, le=2000)
    chunk_overlap: int = Field(default=120, ge=0)
    max_bytes: int = Field(default=10_485_760, ge=1, le=50_000_000)

    @model_validator(mode="after")
    def check_overlap(self) -> Self:
        if self.chunk_overlap >= self.chunk_size:
            msg = "Overlap must be smaller than chunk size"
            raise ValueError(msg)
        return self


class Citation(Value):
    document_id: UUID
    filename: str
    revision: int
    page: int | None
    chunk: int
    untrusted_excerpt: str
    similarity: float
    extracted_expiry: date | None


class DocumentStore(Protocol):
    business_id: UUID

    def begin_upload(self, name: str, digest: str) -> tuple[SupportingDocument | None, int]: ...
    def insert(self, doc: SupportingDocument, raw: bytes, chunks: list[Chunk]) -> None: ...
    def get(self, document_id: UUID) -> SupportingDocument: ...
    def list_documents(self) -> list[SupportingDocument]: ...
    def original(self, document_id: UUID) -> bytes: ...
    def replace(self, doc: SupportingDocument, chunks: list[Chunk]) -> SupportingDocument: ...
    def delete(self, document_id: UUID) -> None: ...
    def search(self, vector: list[float], limit: int) -> list[Citation]: ...


def labelled_date(text: str, label: str) -> date | None:
    matches = re.findall(
        rf"\b(?:{label})\s*[:\-]?\s*(\d{{4}}[-/]\d{{2}}[-/]\d{{2}}|"
        rf"\d{{2}}[-/]\d{{2}}[-/]\d{{4}}|\d{{1,2}} [A-Za-z]+ \d{{4}})\b",
        text,
        re.IGNORECASE,
    )
    found = set()
    for match in matches:
        for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d %B %Y", "%d %b %Y"):
            try:
                found.add(
                    datetime.strptime(match.replace("/", "-"), fmt)
                    .replace(tzinfo=ZoneInfo("Africa/Johannesburg"))
                    .date()
                )
            except ValueError:
                continue
            break
    return found.pop() if len(found) == 1 else None


def expiry(doc: SupportingDocument, as_of: date | None = None) -> str:
    today = as_of or now().astimezone(ZoneInfo("Africa/Johannesburg")).date()
    if not doc.expires_on:
        return "unknown"
    return "expired" if doc.expires_on < today else "not_past_extracted_date"


def classify(text: str) -> Category:
    matches = [
        (match.start(), category)
        for category, pattern in RULES.items()
        if (match := re.search(pattern, text, re.IGNORECASE))
    ]
    return min(matches)[1] if matches else Category.OTHER


class DocumentRequestError(ValueError):
    pass


class IndexUnavailableError(Exception):
    pass


class Library:
    def __init__(
        self,
        store: DocumentStore,
        options: PipelineOptions,
        validate: Callable[[str, bytes, int], str],
        extract: Callable[[bytes, str], tuple[list[str], bool]],
        embeddings: Embeddings | None = None,
    ) -> None:
        self.store = store
        self.options = options
        self.validate = validate
        self.extract = extract
        self.embeddings = embeddings

    def upload(self, name: str, raw: bytes) -> tuple[SupportingDocument, bool]:
        name = name.strip()
        media = self.validate(name, raw, self.options.max_bytes)
        digest = sha256(raw).hexdigest()
        duplicate, revision = self.store.begin_upload(name, digest)
        if duplicate:
            return duplicate, False
        doc = SupportingDocument(
            business_id=self.store.business_id,
            name=name,
            storage_key=str(uuid4()),
            sha256=digest,
            byte_size=len(raw),
            media_type=media,
            revision=revision,
        )
        result, chunks = self.process(doc, raw)
        self.store.insert(result, raw, chunks)
        return result, True

    def process(
        self, doc: SupportingDocument, raw: bytes
    ) -> tuple[SupportingDocument, list[Chunk]]:
        try:
            pages, used = self.extract(raw, doc.media_type or "")
        except Exception:  # noqa: BLE001
            return doc.model_copy(
                update={
                    "processing": Processing.REVIEW,
                    "review_reason": "Extraction failed or OCR unavailable",
                }
            ), []
        text = "\n".join(pages)
        if (
            not pages
            or any(not page.strip() for page in pages)
            or len(text) > MAX_TEXT
            or "\x00" in text
            or INJECTION.search(" ".join(text.split()))
        ):
            return doc.model_copy(
                update={
                    "processing": Processing.REVIEW,
                    "review_reason": "Unreadable, oversized or suspicious content",
                }
            ), []
        paged = doc.media_type == "application/pdf"
        issued = labelled_date(text, "date of issue|issue date|issued(?: on)?|date issued")
        expires = labelled_date(
            text,
            "expiry(?: date)?|date of expiry|expires(?: on)?|valid until|valid to|expiration date",
        )
        doc = doc.model_copy(
            update={
                "category": classify(text),
                "issued_on": issued,
                "expires_on": expires,
                "used_ocr": used,
                "page_count": len(pages) if paged else None,
                "review_reason": None,
                "processing": Processing.PENDING,
            }
        )
        if issued and expires and issued > expires:
            return doc.model_copy(
                update={"processing": Processing.REVIEW, "review_reason": "Inconsistent dates"}
            ), []
        return self._index(doc, pages, paged=paged)

    def _index(
        self, doc: SupportingDocument, pages: list[str], *, paged: bool
    ) -> tuple[SupportingDocument, list[Chunk]]:
        if self.embeddings is None:
            return doc, []
        step = self.options.chunk_size - self.options.chunk_overlap
        if sum(len(page) for page in pages) > step * MAX_CHUNKS + self.options.chunk_overlap:
            return doc.model_copy(
                update={
                    "processing": Processing.REVIEW,
                    "review_reason": "Reduce overlap or split document",
                }
            ), []
        splitter = RecursiveCharacterTextSplitter(
            chunk_size=self.options.chunk_size, chunk_overlap=self.options.chunk_overlap
        )
        parts = [
            (n if paged else None, piece)
            for n, page in enumerate(pages, 1)
            for piece in splitter.split_text(page)
        ]
        if not parts or len(parts) > MAX_CHUNKS:
            return doc.model_copy(
                update={"processing": Processing.REVIEW, "review_reason": "Too many chunks"}
            ), []
        try:
            vectors = self.embeddings.embed_documents([piece for _, piece in parts])
            chunks = [
                (page, piece, vector) for (page, piece), vector in zip(parts, vectors, strict=True)
            ]
        except Exception:  # noqa: BLE001
            return doc.model_copy(
                update={
                    "processing": Processing.FAILED,
                    "review_reason": "Embedding failed. Retry indexing.",
                }
            ), []
        return doc.model_copy(update={"processing": Processing.INDEXED}), chunks

    def reindex(self, document_id: UUID) -> SupportingDocument:
        doc = self.store.get(document_id)
        raw = self.store.original(document_id)
        if doc.superseded or sha256(raw).hexdigest() != doc.sha256:
            raise DocumentRequestError
        if doc.processing == Processing.INDEXED and self.embeddings is None:
            raise IndexUnavailableError
        updated, chunks = self.process(doc, raw)
        return self.store.replace(updated, chunks)

    @span("retrieval", "retriever")
    def search(self, query: str, limit: int = 5) -> list[Citation]:
        if not query.strip() or len(query) > MAX_QUERY or not 1 <= limit <= MAX_RESULTS:
            raise DocumentRequestError
        if not self.embeddings:
            raise IndexUnavailableError
        try:
            vector = self.embeddings.embed_query(query)
        except Exception:  # noqa: BLE001
            raise IndexUnavailableError from None
        return self.store.search(vector, limit)

    def missing(self, required: Sequence[Category]) -> list[Category]:
        present = {doc.category for doc in self.store.list_documents() if not doc.superseded}
        return [category for category in required if category not in present]
