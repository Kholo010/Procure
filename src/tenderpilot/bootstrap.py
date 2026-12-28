from collections.abc import Callable, Generator
from contextlib import contextmanager, nullcontext
from datetime import timedelta
from functools import partial
from hashlib import sha256
from typing import Literal
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo

from langchain_openai import ChatOpenAI, OpenAIEmbeddings
from psycopg import Connection, Error
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from tenderpilot.agents.contracts import ChatReasoning, Limits
from tenderpilot.agents.workflows import Workflows
from tenderpilot.application.discovery import Refresh, SearchLimits, SearchResult, search
from tenderpilot.application.documents import IndexUnavailableError, Library, PipelineOptions
from tenderpilot.application.repositories import Repository
from tenderpilot.domain import models as m
from tenderpilot.domain.models import ApplicationVersion, TenderOpportunity
from tenderpilot.infrastructure.database import DatabaseSettings, connect
from tenderpilot.infrastructure.document_store import PgDocuments
from tenderpilot.infrastructure.extraction import extract, tesseract, validate
from tenderpilot.infrastructure.inbox import SimulatedInbox
from tenderpilot.infrastructure.repositories import PostgresRepository
from tenderpilot.infrastructure.tender_sources import EskomSource, TransnetSource, TreasurySource
from tenderpilot.infrastructure.workflows import postgres_workflows


class Workspace(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)
    tender_source: Literal["catalogue", "treasury", "eskom", "transnet"] = "catalogue"
    discovery_pages: int = Field(default=3, ge=1, le=20)
    discovery_days: int = Field(default=14, ge=1, le=90)

    def refresh(self, owner: UUID) -> SearchResult:
        if self.tenderpilot_demo or owner != self.business_id or self.tender_source == "catalogue":
            raise PermissionError
        end = m.now().astimezone(ZoneInfo("Africa/Johannesburg")).date()
        adapter = {"treasury": TreasurySource, "eskom": EskomSource, "transnet": TransnetSource}[
            self.tender_source
        ]
        source = adapter(end - timedelta(days=self.discovery_days), end)
        return search(owner, [source], SearchLimits(pages=self.discovery_pages))

    configured_id: UUID = Field(validation_alias="BUSINESS_ID")
    tenderpilot_demo: bool = False

    @property
    def business_id(self) -> UUID:
        return (
            uuid5(self.configured_id, "fictional-demo")
            if self.tenderpilot_demo
            else self.configured_id
        )


class StorageUnavailableError(Exception):
    pass


@contextmanager
def repository(business_id: UUID) -> Generator[Repository]:
    try:
        with connect(DatabaseSettings()) as connection:
            yield PostgresRepository(connection, business_id)
    except Error:
        raise StorageUnavailableError from None


class DocumentSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)
    openai_api_key: SecretStr | None = None
    enable_embeddings: bool = False
    enable_ocr: bool = False
    documents: PipelineOptions = PipelineOptions()


def embedding_provider(settings: DocumentSettings) -> OpenAIEmbeddings | None:
    embeddings = None
    if settings.enable_embeddings:
        if not settings.openai_api_key or not settings.openai_api_key.get_secret_value():
            raise IndexUnavailableError
        embeddings = OpenAIEmbeddings(
            model="text-embedding-3-small",
            api_key=settings.openai_api_key,
            check_embedding_ctx_length=False,
            max_retries=2,
            timeout=30,
            chunk_size=32,
        )
    return embeddings


@contextmanager
def document_library(connection: Connection | None = None) -> Generator[Library]:
    settings = DocumentSettings()
    workspace = Workspace()
    embeddings = None if workspace.tenderpilot_demo else embedding_provider(settings)
    try:
        with (
            nullcontext(connection) if connection is not None else connect(DatabaseSettings())
        ) as db:
            yield Library(
                PgDocuments(db, workspace.business_id),
                settings.documents,
                validate,
                partial(extract, ocr=tesseract if settings.enable_ocr else None),
                embeddings,
            )
    except Error:
        raise StorageUnavailableError from None


@contextmanager
def orchestration(
    model: str,
    authorize: Callable[[UUID, UUID], bool],
    *,
    source: Refresh | None = None,
) -> Generator[Workflows]:
    key = DocumentSettings().openai_api_key
    if not key or not key.get_secret_value():
        raise StorageUnavailableError
    workspace = Workspace()
    if source is None and not workspace.tenderpilot_demo and workspace.tender_source != "catalogue":
        source = workspace.refresh
    chat = ChatOpenAI(model=model, api_key=key, max_retries=0, timeout=45)
    with postgres_workflows(
        DatabaseSettings(),
        Workspace().business_id,
        ChatReasoning(chat),
        authorize=authorize,
        source=source,
        embeddings=embedding_provider(DocumentSettings()),
    ) as service:
        yield service


class DraftSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)
    tenderpilot_chat_model: str = ""
    max_draft_revisions: int = Field(default=2, ge=0, le=5)


@contextmanager
def package_records() -> Generator[PostgresRepository]:
    try:
        with connect(DatabaseSettings()) as connection:
            yield PostgresRepository(connection, Workspace().business_id)
    except Error:
        raise StorageUnavailableError from None


def draft_catalogue() -> tuple[list[TenderOpportunity], list[ApplicationVersion]]:
    with package_records() as repo:
        return repo.find(TenderOpportunity), sorted(
            repo.find(ApplicationVersion), key=lambda v: v.created_at, reverse=True
        )


def download_package(version_id: UUID) -> bytes:
    with package_records() as repo:
        version = repo.get(ApplicationVersion, version_id)
        if not version:
            raise LookupError
        content = repo.archive(version_id)
        if sha256(content).hexdigest() != version.archive_digest:
            raise StorageUnavailableError
        return content


def prepare_draft(tender_id: UUID) -> str:
    settings = DraftSettings()
    if not settings.tenderpilot_chat_model:
        raise StorageUnavailableError
    with orchestration(
        settings.tenderpilot_chat_model, authorize=lambda _owner, _actor: False
    ) as api:
        result = api.start(
            "Prepare an editable draft application for this tender. Do not simulate.",
            tender_id=tender_id,
            limits=Limits(revisions=settings.max_draft_revisions),
        )
        return result["status"]


def response_centre() -> tuple[
    list[m.SubmissionRecord], list[tuple[m.Notification, m.TenderResponse, m.InboxEvent]]
]:
    with package_records() as repo:
        receipts = sorted(
            repo.find(m.SubmissionRecord), key=lambda row: row.created_at, reverse=True
        )
        notices = []
        for notice in sorted(
            repo.find(m.Notification), key=lambda row: row.created_at, reverse=True
        ):
            response = repo.get(m.TenderResponse, notice.response_id)
            if response and response.event_id:
                original = repo.get(m.InboxEvent, response.event_id)
                if original:
                    notices.append((notice, response, original))
        return receipts, notices


def inject_response(submission_id: UUID, message: str, event_id: UUID) -> UUID:
    try:
        return SimulatedInbox(DatabaseSettings(), Workspace().business_id).inject(
            submission_id, message, event_id=event_id
        )
    except Error:
        raise StorageUnavailableError from None
