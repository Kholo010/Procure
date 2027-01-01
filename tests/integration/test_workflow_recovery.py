import json
import os
from typing import Any
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from psycopg import Connection

from tenderpilot import discover, metrics
from tenderpilot.agents.contracts import Route
from tenderpilot.agents.operations import PolicyError
from tenderpilot.agents.workflows import DemoRestartError, Reply, Scenario
from tenderpilot.application.discovery import FixtureSource, SearchLimits, persist, search
from tenderpilot.bootstrap import Workspace
from tenderpilot.domain import models as m
from tenderpilot.infrastructure.database import DatabaseSettings, connect
from tenderpilot.infrastructure.migrate import migrate
from tenderpilot.infrastructure.repositories import PostgresRepository
from tenderpilot.infrastructure.workflows import (
    PreparationRepository,
    checkpointer,
    postgres_workflows,
)

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("RUN_DB_TESTS") != "1", reason="Requires disposable Compose database"
    ),
]


def setup_database(
    transport: m.BusinessProfile, tender: m.TenderOpportunity, evidence_rows: list[m.CompanyRecord]
) -> DatabaseSettings:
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
    return settings


@pytest.mark.parametrize("fault", ["lost_ack", "crash"])
def test_postgres_resume(  # noqa: PLR0913, PLR0917, PLR0915
    fault: str,
    monkeypatch: pytest.MonkeyPatch,
    transport: m.BusinessProfile,
    tender: m.TenderOpportunity,
    evidence_rows: list[m.CompanyRecord],
    reasoner: Mock,
) -> None:
    settings = setup_database(transport, tender, evidence_rows)
    reviewer = uuid4()

    def authorize(owner: UUID, actor: UUID) -> bool:
        return owner == transport.id and actor == reviewer

    with postgres_workflows(settings, transport.id, reasoner, authorize=authorize) as service:
        thread = uuid4()
        with pytest.raises(DemoRestartError) as stopped:
            service.start(
                "Simulate an application",
                tender_id=tender.id,
                allow_simulation=True,
                workflow_id=thread,
                scenarios=(
                    Scenario.RESTART,
                    Scenario.SUBMISSION_TIMEOUT,
                    Scenario.DUPLICATE_SUBMISSION,
                ),
            )
        assert stopped.value.args == (thread,)
    with (
        postgres_workflows(settings, uuid4(), reasoner, authorize=authorize) as wrong,
        pytest.raises(PolicyError),
    ):
        wrong.recover(thread)
    with postgres_workflows(settings, transport.id, reasoner, authorize=authorize) as restored:
        draft = UUID(restored.recover(thread)["drafts"][0])
        assert restored.application_thread(draft) == thread
        snapshot = restored.resume_application(draft)
        assert snapshot["task"] == "review"
        reply = Reply(
            interrupt_id=snapshot["__interrupt__"][0].id,
            decision="approve",
            digest=snapshot["digest"],
            request_id=UUID(snapshot["pending_approvals"][0]),
        )
        approval = restored.recover(thread, actor=reviewer, reply=reply)
        assert approval["task"] == "approval"
        assert approval["completed"] == snapshot["completed"]
    with postgres_workflows(settings, transport.id, reasoner, authorize=authorize) as restored:
        pending = restored.recover(thread)
        assert pending["prompt"] == approval["prompt"]
        approval_reply = Reply(
            interrupt_id=pending["__interrupt__"][0].id,
            decision="approve",
            digest=pending["digest"],
            request_id=UUID(pending["pending_approvals"][0]),
        )
        if fault == "crash":
            monkeypatch.setattr(
                "tenderpilot.agents.submission.acknowledge", Mock(side_effect=ProcessStopped)
            )
            with pytest.raises(ProcessStopped):
                restored.recover(thread, actor=reviewer, reply=approval_reply)
            with connect(settings) as db:
                repo = PostgresRepository(db, transport.id)
                assert len(repo.find(m.SubmissionRecord)) == 1
                assert [op.status for op in repo.find(m.SubmissionOperation)] == ["started"]
        else:
            completed = restored.recover(thread, actor=reviewer, reply=approval_reply)
            assert completed["errors"][-1]["kind"] == "transient"
    simulator = Mock(side_effect=AssertionError)
    monkeypatch.setattr("tenderpilot.agents.operations.simulate", simulator)
    with postgres_workflows(settings, transport.id, reasoner, authorize=authorize) as restored:
        finished = restored.recover(thread)
        simulator.assert_not_called()
        assert finished["status"] == "completed"
        assert restored.recover(thread)["submissions"] == finished["submissions"]
    with connect(settings) as db:
        repo = PostgresRepository(db, transport.id)
        assert len(repo.find(m.SubmissionRecord)) == 1
        assert [o.status for o in repo.find(m.SubmissionOperation)] == ["confirmed"]
        assert len(repo.find(m.HumanRequest)) == 2
        assert len(repo.find(m.ApplicationVersion)) == 1
        events = repo.find(m.AgentEvent, execution_id=str(thread))
        assert {"evaluate", "prepare", "approval", "resume", "submit", "monitor", "finish"} <= {
            row.action for row in events
        }
        assert all(row.workflow_id == thread for row in events)
        check_metrics(db, transport.id, fault)


def check_metrics(db: Connection, owner: UUID, fault: str) -> None:
    counters = metrics.report(PreparationRepository(db, owner))
    assert counters.recorded_invocations >= 3
    assert counters.duplicates_prevented >= 1
    assert counters.human_escalation_rate == 1
    assert counters.workflow_completion_rate == 1
    assert counters.tool_success_rate == 1
    assert counters.average_completed_seconds
    assert metrics.report(PreparationRepository(db, uuid4())).workflows == 0
    if fault == "lost_ack":
        assert counters.recovered == 1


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
        assert len(repo.find(m.AgentEvent, execution_id=str(key), tool_name="search_tenders")) == 1


def test_discovery_replay_and_amendment(transport: m.BusinessProfile, reasoner: Mock) -> None:
    owner = transport.id
    settings = DatabaseSettings()
    with connect(settings) as db:
        migrate(db)
        PostgresRepository(db, owner).add(transport)
    batch = search(owner, [FixtureSource(m.now().date())], SearchLimits())
    with postgres_workflows(
        settings, owner, reasoner, authorize=lambda _a, _b: False, source=lambda _id: batch
    ) as api:
        state = api.start("Find tenders")
        assert len(state["assessments"]) == 4
        assert set(state["selected"]) == {
            str(item.id) for item in batch.items if item.eligibility_criteria
        }
        assert all(row["eligibility"] != "eligible" for row in state["assessments"].values())
        waiting = api.start("Prepare an application", tender_id=batch.items[0].id)
        assert waiting["task"] == "input"
        assert not waiting["drafts"]
    with connect(settings) as db:
        repo = PostgresRepository(db, owner)
        persist(repo, batch)
        assert len(repo.find(m.TenderOpportunity)) == 4
        original = batch.items[0]
        assert repo.get(m.TenderOpportunity, original.id) == original
        assert PostgresRepository(db, uuid4()).get(m.TenderOpportunity, original.id) is None
        changed = original.model_copy(
            update={"release_date": m.now(), "status": m.OpportunityStatus.CANCELLED}
        )
        amendment = batch.model_copy(update={"items": (changed,)})
        persist(repo, amendment)
        persist(repo, amendment)
        persist(repo, batch)
        current = repo.get(m.TenderOpportunity, original.id)
        assert current
        assert current.version == 2
        assert current.status == m.OpportunityStatus.CANCELLED


def test_import_without_model(
    transport: m.BusinessProfile,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("BUSINESS_ID", str(transport.id))
    monkeypatch.setenv("TENDER_SOURCE", "treasury")
    monkeypatch.setattr(
        Workspace,
        "refresh",
        lambda _self, owner: search(owner, [FixtureSource(m.now().date())], SearchLimits()),
    )
    with connect(DatabaseSettings()) as db:
        migrate(db)
        PostgresRepository(db, transport.id).add(transport)
    discover.main()
    assert json.loads(capsys.readouterr().out)["distinct_notices"] == 4
    with connect(DatabaseSettings()) as db:
        assert len(PostgresRepository(db, transport.id).find(m.TenderOpportunity)) == 4
    monkeypatch.setenv("TENDERPILOT_DEMO", "true")
    with pytest.raises(SystemExit, match="disable demo"):
        discover.main()
