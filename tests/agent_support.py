from io import BytesIO
from typing import Any
from uuid import UUID
from zipfile import ZipFile

from docx import Document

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


def respond(
    service: Workflows,
    state: dict[str, Any],
    decision: m.HumanDecision = "approve",
    ids: tuple[UUID, ...] = (),
) -> dict[str, Any]:
    prompt = state["__interrupt__"][0]
    return service.recover(
        UUID(state["workflow_id"]),
        actor=service.owner,
        reply=Reply(
            interrupt_id=prompt.id,
            decision=decision,
            request_id=UUID(prompt.value["request_id"]),
            digest=prompt.value["digest"],
            information_ids=ids,
        ),
    )


def read_word(content: bytes, name: str = "03-responses.docx") -> str:
    with ZipFile(BytesIO(content)) as archive:
        return "\n".join(p.text for p in Document(BytesIO(archive.read(name))).paragraphs)
