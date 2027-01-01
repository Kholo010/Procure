from uuid import UUID

from psycopg import Connection
from psycopg.sql import SQL, Identifier
from psycopg.types.json import Jsonb

from tenderpilot.application.repositories import WriteConflictError
from tenderpilot.domain import models as m

TABLES: dict[type[m.Record], str] = {
    m.BusinessProfile: "business_profiles",
    m.SupportingDocument: "supporting_documents",
    m.TenderOpportunity: "tender_opportunities",
    m.TenderRequirement: "tender_requirements",
    m.EligibilityAssessment: "eligibility_assessments",
    m.ApplicationVersion: "application_versions",
    m.TenderApplication: "tender_applications",
    m.HumanRequest: "human_requests",
    m.SubmissionOperation: "submission_operations",
    m.ApprovalRequest: "approval_requests",
    m.AgentExecution: "agent_executions",
    m.AgentEvent: "agent_events",
    m.InvocationMetrics: "invocation_metrics",
    m.SubmissionRecord: "submission_records",
    m.InboxEvent: "response_inbox",
    m.Notification: "notifications",
    m.TenderResponse: "tender_responses",
}


class PostgresRepository:
    def __init__(
        self, connection: Connection, business_id: UUID, *, lock_reads: bool = False
    ) -> None:
        self.lock_reads = lock_reads
        self.connection = connection
        self.business_id = business_id

    def get[T: m.BusinessProfile | m.CompanyRecord](
        self, model: type[T], record_id: UUID
    ) -> T | None:
        scope = "id" if model is m.BusinessProfile else "business_id"
        query = SQL("SELECT payload FROM {} WHERE {}=%s AND id=%s").format(
            Identifier(TABLES[model]), Identifier(scope)
        )
        if self.lock_reads:
            query += SQL(" FOR SHARE")
        row = self.connection.execute(query, (self.business_id, record_id)).fetchone()
        return model.model_validate(row[0]) if row else None

    def _check(self, record: m.BusinessProfile | m.CompanyRecord) -> None:
        owner = record.id if isinstance(record, m.BusinessProfile) else record.business_id
        if owner != self.business_id:
            raise PermissionError
        type(record).model_validate(record.model_dump())

    def add(self, record: m.BusinessProfile | m.CompanyRecord) -> None:
        self._check(record)
        query = SQL("INSERT INTO {} (payload) VALUES (%s) ON CONFLICT DO NOTHING").format(
            Identifier(TABLES[type(record)])
        )
        if (
            record.version != 1
            or not self.connection.execute(query, (Jsonb(record.model_dump(mode="json")),)).rowcount
        ):
            raise WriteConflictError

    def update[T: m.BusinessProfile | m.CompanyRecord](self, record: T) -> T:
        self._check(record)
        if isinstance(
            record,
            (
                m.ApplicationVersion,
                m.AgentEvent,
                m.InvocationMetrics,
                m.SubmissionRecord,
                m.TenderResponse,
                m.ApprovalRequest,
            ),
        ):
            raise PermissionError
        current = self.get(type(record), record.id)
        if (
            not current
            or current.version != record.version
            or current.created_at != record.created_at
        ):
            raise WriteConflictError
        if (
            isinstance(current, m.HumanRequest)
            and isinstance(record, m.HumanRequest)
            and (
                current.decision
                or current.context != record.context
                or not record.actor
                or record.decision not in current.context.available_decisions
            )
        ):
            raise PermissionError
        updated = record.model_copy(update={"updated_at": m.now(), "version": record.version + 1})
        query = SQL("UPDATE {} SET payload=%s WHERE id=%s AND payload=%s").format(
            Identifier(TABLES[type(record)])
        )
        if not self.connection.execute(
            query,
            (
                Jsonb(updated.model_dump(mode="json")),
                record.id,
                Jsonb(current.model_dump(mode="json")),
            ),
        ).rowcount:
            raise WriteConflictError
        return updated

    def find[T: m.CompanyRecord](self, model: type[T], **match: str) -> list[T]:
        query = SQL(
            "SELECT payload FROM {} WHERE business_id=%s AND payload @> %s ORDER BY id FOR SHARE"
        ).format(Identifier(TABLES[model]))
        rows = self.connection.execute(query, (self.business_id, Jsonb(match)))
        return [model.model_validate(row[0]) for row in rows]

    def save_archive(self, version_id: UUID, content: bytes) -> None:
        self.connection.execute(
            "INSERT INTO application_archives VALUES (%s,%s,%s)",
            (self.business_id, version_id, content),
        )

    def archive(self, version_id: UUID) -> bytes:
        row = self.connection.execute(
            "SELECT content FROM application_archives WHERE business_id=%s AND version_id=%s",
            (self.business_id, version_id),
        ).fetchone()
        if not row:
            raise LookupError
        return bytes(row[0])
