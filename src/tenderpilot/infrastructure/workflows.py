from collections.abc import Callable, Generator
from contextlib import contextmanager
from uuid import UUID

from langchain_core.embeddings import Embeddings
from langgraph.checkpoint.postgres import PostgresSaver
from psycopg.conninfo import make_conninfo

from tenderpilot.agents.contracts import Reasoning
from tenderpilot.agents.operations import require
from tenderpilot.agents.workflows import Workflows
from tenderpilot.application.discovery import Refresh
from tenderpilot.application.documents import Citation
from tenderpilot.application.repositories import WorkflowRecords
from tenderpilot.infrastructure.database import DatabaseSettings, connect
from tenderpilot.infrastructure.document_store import PgDocuments
from tenderpilot.infrastructure.repositories import PostgresRepository
from tenderpilot.telemetry import span


@contextmanager
def checkpointer(settings: DatabaseSettings) -> Generator[PostgresSaver]:
    conninfo = make_conninfo(
        host=settings.host,
        port=settings.port,
        dbname="tenderpilot",
        user="tenderpilot",
        password=settings.password.get_secret_value(),
        connect_timeout=5,
    )
    with PostgresSaver.from_conn_string(conninfo) as saver:
        yield saver


class PreparationRepository(PostgresRepository):
    embeddings: Embeddings | None = None

    @span("retrieval", "retriever")
    def retrieve(self, query: str, document_ids: set[UUID]) -> list[Citation]:
        if self.embeddings is None or not document_ids:
            return []
        vector = self.embeddings.embed_query(query[:2000])
        return PgDocuments(self.connection, self.business_id).search(
            vector, 5, document_ids=document_ids
        )

    def original(self, document_id: UUID) -> bytes:
        return PgDocuments(self.connection, self.business_id).original(document_id)


@contextmanager
def postgres_workflows(  # noqa: PLR0913
    settings: DatabaseSettings,
    business_id: UUID,
    brain: Reasoning,
    *,
    authorize: Callable[[UUID, UUID], bool],
    embeddings: Embeddings | None = None,
    source: Refresh | None = None,
) -> Generator[Workflows]:
    @contextmanager
    def session() -> Generator[WorkflowRecords]:
        with connect(settings) as connection:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            repo = PreparationRepository(connection, business_id, lock_reads=True)
            repo.embeddings = embeddings
            yield repo

    with checkpointer(settings) as saver:
        yield Workflows(
            business_id,
            session,
            brain,
            saver,
            lock=lambda key: thread_lock(settings, business_id, key),
            authorize=authorize,
            source=source,
        )


@contextmanager
def thread_lock(settings: DatabaseSettings, business_id: UUID, key: UUID) -> Generator[None]:
    with connect(settings) as connection:
        connection.autocommit = True
        row = connection.execute(
            "SELECT pg_try_advisory_lock(hashtextextended(%s,0))", (f"{business_id}:{key}",)
        ).fetchone()
        require(row and row[0])
        yield
