from dataclasses import dataclass
from uuid import UUID, uuid4

from tenderpilot.application.repositories import WriteConflictError
from tenderpilot.domain import models as m
from tenderpilot.infrastructure.database import DatabaseSettings, connect
from tenderpilot.infrastructure.repositories import PostgresRepository


@dataclass(frozen=True)
class SimulatedInbox:
    settings: DatabaseSettings
    owner: UUID

    def inject(self, submission_id: UUID, message: str, *, event_id: UUID | None = None) -> UUID:
        event = m.InboxEvent(
            id=event_id or uuid4(),
            business_id=self.owner,
            submission_id=submission_id,
            message=message,
        )
        with connect(self.settings) as db:
            repo = PostgresRepository(db, self.owner)
            if not repo.get(m.SubmissionRecord, submission_id):
                raise PermissionError
            try:
                repo.add(event)
            except WriteConflictError:
                previous = repo.get(m.InboxEvent, event.id)
                if (
                    not previous
                    or previous.message != event.message
                    or previous.submission_id != submission_id
                ):
                    raise
        return event.id

    def pending(self) -> list[UUID]:
        with connect(self.settings) as db:
            rows = db.execute(
                """SELECT id FROM response_inbox WHERE business_id=%s
                AND payload->>'processed_at' IS NULL
                ORDER BY payload->>'created_at',id""",
                (self.owner,),
            )
            return [row[0] for row in rows]

    def acknowledge(self, event_id: UUID) -> None:
        with connect(self.settings) as db:
            repo = PostgresRepository(db, self.owner)
            event = repo.get(m.InboxEvent, event_id)
            if not event or not repo.find(m.TenderResponse, event_id=str(event_id)):
                raise LookupError
            if not event.processed_at:
                repo.update(event.model_copy(update={"processed_at": m.now()}))
