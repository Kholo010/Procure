from uuid import UUID

from pgvector import Vector
from psycopg import Connection
from psycopg.errors import ForeignKeyViolation

from tenderpilot.application.documents import Chunk, Citation
from tenderpilot.domain.models import SupportingDocument
from tenderpilot.infrastructure.repositories import PostgresRepository


class ReferencedError(Exception):
    pass


class PgDocuments:
    def __init__(self, connection: Connection, business_id: UUID) -> None:
        self.db = connection
        self.business_id = business_id
        self.records = PostgresRepository(connection, business_id)

    def begin_upload(self, name: str, digest: str) -> tuple[SupportingDocument | None, int]:
        if not self.db.execute(
            "SELECT id FROM business_profiles WHERE id=%s FOR UPDATE", (self.business_id,)
        ).fetchone():
            raise LookupError
        row = self.db.execute(
            "SELECT payload FROM supporting_documents WHERE business_id=%s "
            "AND payload->>'sha256'=%s",
            (self.business_id, digest),
        ).fetchone()
        if row:
            return SupportingDocument.model_validate(row[0]), 0
        previous = self.db.execute(
            """SELECT payload FROM supporting_documents
            WHERE business_id=%s AND lower(payload->>'name')=lower(%s)
              AND payload->>'sha256' IS NOT NULL
            ORDER BY (payload->>'revision')::int DESC LIMIT 1 FOR UPDATE""",
            (self.business_id, name),
        ).fetchone()
        if not previous:
            return None, 1
        old = SupportingDocument.model_validate(previous[0])
        if not old.superseded:
            self.records.update(old.model_copy(update={"superseded": True}))
        return None, old.revision + 1

    def get(self, document_id: UUID) -> SupportingDocument:
        doc = self.records.get(SupportingDocument, document_id)
        if not doc:
            raise LookupError
        return doc

    def list_documents(self) -> list[SupportingDocument]:
        rows = self.db.execute(
            "SELECT payload FROM supporting_documents WHERE business_id=%s "
            "ORDER BY payload->>'created_at' DESC",
            (self.business_id,),
        )
        return [SupportingDocument.model_validate(row[0]) for row in rows]

    def original(self, document_id: UUID) -> bytes:
        row = self.db.execute(
            "SELECT original FROM document_files WHERE business_id=%s AND document_id=%s",
            (self.business_id, document_id),
        ).fetchone()
        if not row:
            raise LookupError
        return bytes(row[0])

    def write_chunks(self, document_id: UUID, chunks: list[Chunk]) -> None:
        with self.db.cursor() as cursor:
            cursor.executemany(
                """INSERT INTO document_chunks
                (business_id,document_id,ordinal,page,content,embedding)
                VALUES (%s,%s,%s,%s,%s,%s::vector)""",
                [
                    (self.business_id, document_id, n, page, text, Vector(vector).to_text())
                    for n, (page, text, vector) in enumerate(chunks)
                ],
            )

    def insert(self, doc: SupportingDocument, raw: bytes, chunks: list[Chunk]) -> None:
        self.records.add(doc)
        self.db.execute(
            "INSERT INTO document_files VALUES (%s,%s,%s)", (self.business_id, doc.id, raw)
        )
        self.write_chunks(doc.id, chunks)

    def replace(self, doc: SupportingDocument, chunks: list[Chunk]) -> SupportingDocument:
        updated = self.records.update(doc)
        self.db.execute(
            "DELETE FROM document_chunks WHERE business_id=%s AND document_id=%s",
            (self.business_id, doc.id),
        )
        self.write_chunks(doc.id, chunks)
        return updated

    def delete(self, document_id: UUID) -> None:
        try:
            with self.db.transaction():
                if not self.db.execute(
                    "DELETE FROM supporting_documents WHERE business_id=%s AND id=%s",
                    (self.business_id, document_id),
                ).rowcount:
                    raise LookupError
        except ForeignKeyViolation:
            raise ReferencedError from None

    def search(
        self, vector: list[float], limit: int, *, document_ids: set[UUID] | None = None
    ) -> list[Citation]:
        rows = self.db.execute(
            """SELECT d.payload,c.ordinal,c.page,c.content,c.embedding <=> %s::vector AS distance
            FROM document_chunks c JOIN supporting_documents d
              ON (d.business_id,d.id)=(c.business_id,c.document_id)
            WHERE c.business_id=%s AND (%s OR c.document_id=ANY(%s::uuid[]))
              AND d.payload->>'processing'='indexed'
              AND d.payload->>'superseded'='false'
            ORDER BY distance,c.document_id,c.ordinal LIMIT %s""",
            (
                Vector(vector).to_text(),
                self.business_id,
                document_ids is None,
                list(document_ids or []),
                limit,
            ),
        )
        return [
            Citation(
                document_id=data["id"],
                filename=data["name"],
                revision=data["revision"],
                page=page,
                chunk=ordinal,
                untrusted_excerpt=text,
                similarity=1 - distance,
                extracted_expiry=data.get("expires_on"),
            )
            for data, ordinal, page, text, distance in rows
        ]
