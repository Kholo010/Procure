"""Executable synthetic discovery, two human decisions, simulation and follow-up."""

import os
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from streamlit.testing.v1 import AppTest

from tenderpilot.agents.operations import PolicyError
from tenderpilot.agents.workflows import Reply, Workflows
from tenderpilot.application.repositories import WriteConflictError
from tenderpilot.application.responses import SAMPLES
from tenderpilot.bootstrap import response_centre
from tenderpilot.domain import models as m
from tenderpilot.infrastructure.database import DatabaseSettings, connect
from tenderpilot.infrastructure.inbox import SimulatedInbox
from tenderpilot.infrastructure.migrate import migrate
from tenderpilot.infrastructure.repositories import PostgresRepository
from tenderpilot.infrastructure.workflows import checkpointer, postgres_workflows
from tenderpilot.monitor import follow_ups, poll, run_once

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("RUN_DB_TESTS") != "1", reason="Requires disposable Compose database"
    ),
]


def approve(service: Workflows, state: dict[str, Any], actor: UUID) -> dict[str, Any]:
    return service.recover(
        UUID(state["workflow_id"]),
        actor=actor,
        reply=Reply(
            interrupt_id=state["__interrupt__"][0].id,
            decision="approve",
            digest=state["digest"],
            request_id=UUID(state["prompt"]["request_id"]),
        ),
    )


def submit(settings: DatabaseSettings, owner: UUID, brain: Mock) -> tuple[UUID, dict[str, Any]]:
    actor = uuid4()
    with postgres_workflows(
        settings, owner, brain, authorize=lambda business, user: business == owner and user == actor
    ) as api:
        found = api.start("Find suitable transport tenders")
        review = api.start(
            "Simulate an application", tender_id=UUID(found["selected"][0]), allow_simulation=True
        )
        assert review["task"] == "review"
        approval = approve(api, review, actor)
        assert approval["task"] == "approval"
        assert not approval["submissions"]
        finished = approve(api, approval, actor)
        assert finished["status"] == "completed"
        return UUID(finished["submissions"][0]), finished


def resume_review(
    settings: DatabaseSettings, owner: UUID, event: UUID, submitted: dict[str, Any]
) -> None:
    actor = uuid4()
    with follow_ups(settings, owner) as worker:
        pending = worker.process(event)
        assert pending["status"] == "waiting"
        assert pending["parent_id"] == submitted["workflow_id"]
        assert pending["application_id"] == submitted["drafts"][0]
        token = pending["__interrupt__"][0].id
        with pytest.raises(PolicyError):
            worker.process(event, actor=actor, interrupt_id=token)
    with follow_ups(settings, owner, authorize=lambda b, a: b == owner and a == actor) as worker:
        finished = worker.process(event, actor=actor, interrupt_id=token)
        assert finished["status"] == "completed"
        assert worker.process(event)["status"] == "completed"
        with pytest.raises(PolicyError):
            worker.process(event, actor=actor, interrupt_id=token)


def test_response_lifecycle(
    transport: m.BusinessProfile,
    tender: m.TenderOpportunity,
    evidence_rows: list[m.CompanyRecord],
    reasoner: Mock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = DatabaseSettings()
    owner = transport.id
    monkeypatch.setenv("BUSINESS_ID", str(owner))
    monkeypatch.setenv("RESPONSE_CHAT_MODEL", "")
    with connect(settings) as db:
        migrate(db)
        repo = PostgresRepository(db, owner)
        for row in [transport, tender, *evidence_rows]:
            repo.add(row)
    with checkpointer(settings) as saver:
        saver.setup()
    receipt, submitted = submit(settings, owner, reasoner)
    inbox = SimulatedInbox(settings, owner)
    keys = [inbox.inject(receipt, item.summary) for item in SAMPLES]
    assert inbox.inject(receipt, SAMPLES[0].summary, event_id=keys[0]) == keys[0]
    with pytest.raises(WriteConflictError):
        inbox.inject(receipt, "Other notice", event_id=keys[0])
    with pytest.raises(PermissionError):
        SimulatedInbox(settings, uuid4()).inject(receipt, "Other tenant")
    # Stop after the graph commits but before inbox acknowledgement.
    with follow_ups(settings, owner) as worker:
        assert worker.process(keys[0])["status"] == "completed"
    assert run_once() == len(keys)
    assert run_once() == 0
    receipts, items = response_centre()
    assert len(receipts) == 1
    assert receipts[0].simulated_receipt == f"SIM-{receipt}"
    assert receipts[0].submitted_at.tzinfo
    assert len(items) == len(keys)
    assert {response.status for _, response, _ in items} == {item.category for item in SAMPLES}
    assert len({row.follow_up_id for _, row, _ in items}) == len(keys)
    assert all(row.workflow_id == UUID(submitted["workflow_id"]) for _, row, _ in items)
    resume_review(settings, owner, keys[1], submitted)
    assert sum(bool(note.reviewed_at) for note, _, _ in response_centre()[1]) == 1
    page = AppTest.from_file(str(Path("app/pages/3_Notifications.py").resolve())).run(timeout=15)
    assert not page.exception
    page.button[1].click().run()
    assert not page.exception
    assert len(inbox.pending()) == 1
    with follow_ups(settings, owner) as worker:
        assert poll(inbox, worker) == 1
        assert worker.process(keys[-1])["status"] == "waiting"
    with connect(settings) as db:
        repo = PostgresRepository(db, owner)
        assert len(repo.find(m.SubmissionRecord)) == 1
        assert len(repo.find(m.Notification)) == len(keys) + 1
        counters = repo.find(m.InvocationMetrics)
        assert {row.follow_up_id for _, row, _ in items} <= {
            sample.execution_id for sample in counters
        }
        assert UUID(submitted["workflow_id"]) in {sample.execution_id for sample in counters}
