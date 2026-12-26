import os
from typing import Any
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest

from tenderpilot.agents.contracts import Route
from tenderpilot.agents.operations import PolicyError
from tenderpilot.agents.workflows import Reply
from tenderpilot.domain import models as m
from tenderpilot.infrastructure.database import DatabaseSettings, connect
from tenderpilot.infrastructure.migrate import migrate
from tenderpilot.infrastructure.repositories import PostgresRepository
from tenderpilot.infrastructure.workflows import checkpointer, postgres_workflows

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("RUN_DB_TESTS") != "1", reason="Requires disposable Compose database"
    ),
]


def test_postgres_resume(
    transport: m.BusinessProfile,
    tender: m.TenderOpportunity,
    evidence_rows: list[m.CompanyRecord],
    reasoner: Mock,
) -> None:
    settings = DatabaseSettings()
    with connect(settings) as db:
        migrate(db)
        repo = PostgresRepository(db, transport.id)
        repo.add(transport)
        repo.add(tender)
        for row in evidence_rows:
            repo.add(row)
    with checkpointer(settings) as saver:
        saver.setup()
    reviewer = uuid4()

    def authorize(owner: UUID, actor: UUID) -> bool:
        return owner == transport.id and actor == reviewer

    with postgres_workflows(settings, transport.id, reasoner, authorize=authorize) as service:
        waiting = service.start(
            "Simulate an application", tender_id=tender.id, allow_simulation=True
        )
        assert waiting["status"] == "waiting"
        thread = UUID(waiting["workflow_id"])
        draft = UUID(waiting["drafts"][0])
    with (
        postgres_workflows(settings, uuid4(), reasoner, authorize=authorize) as wrong,
        pytest.raises(PolicyError),
    ):
        wrong.recover(thread)
    with postgres_workflows(settings, transport.id, reasoner, authorize=authorize) as restored:
        assert restored.application_thread(draft) == thread
        snapshot = restored.resume_application(draft)
        reply = Reply(
            interrupt_id=snapshot["__interrupt__"][0].id,
            decision="approve",
            digest=snapshot["digest"],
            request_id=UUID(snapshot["pending_approvals"][0]),
        )
        finished = restored.recover(thread, actor=reviewer, reply=reply)
        assert finished["status"] == "completed"
        assert restored.recover(thread)["submissions"] == finished["submissions"]
    with connect(settings) as db:
        repo = PostgresRepository(db, transport.id)
        assert len(repo.find(m.SubmissionRecord)) == 1
        events = repo.find(m.AgentEvent, execution_id=str(thread))
        assert {"evaluate", "prepare", "approval", "resume", "submit", "monitor", "finish"} <= {
            row.action for row in events
        }
        assert all(row.workflow_id == thread for row in events)


class ProcessStopped(BaseException):
    """Simulate termination outside ordinary exception handling."""


def test_crash_recovery(
    transport: m.BusinessProfile, tender: m.TenderOpportunity, reasoner: Mock
) -> None:
    settings = DatabaseSettings()
    with connect(settings) as db:
        migrate(db)
        repo = PostgresRepository(db, transport.id)
        repo.add(transport)
        repo.add(tender)
    with checkpointer(settings) as saver:
        saver.setup()
    key = uuid4()
    original = reasoner.decide.side_effect

    def crash(context: dict[str, Any]) -> Route:
        if context["completed"]:
            raise ProcessStopped
        return original(context)

    reasoner.decide.side_effect = crash
    with (
        postgres_workflows(
            settings, transport.id, reasoner, authorize=Mock(return_value=False)
        ) as service,
        pytest.raises(ProcessStopped),
    ):
        service.start("Find transport tenders", workflow_id=key)
    reasoner.decide.side_effect = original
    with postgres_workflows(
        settings, transport.id, reasoner, authorize=Mock(return_value=False)
    ) as service:
        final = service.recover(key)
        assert final["status"] == "completed"
        assert final["completed"] == ["discover", "evaluate"]
        assert final["calls"] == 2
    with connect(settings) as db:
        repo = PostgresRepository(db, transport.id)
        assert (
            len(repo.find(m.AgentEvent, execution_id=str(key), tool_name="open_opportunities")) == 1
        )
