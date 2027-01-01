import re
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from enum import StrEnum
from typing import Any, cast
from uuid import UUID, uuid4, uuid5

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command
from langsmith import tracing_context
from pydantic import Field

from tenderpilot.agents import human
from tenderpilot.agents.contracts import Limits, Reasoning, State
from tenderpilot.agents.graph import Sessions, build_graph
from tenderpilot.agents.operations import PolicyError, require, require_available
from tenderpilot.agents.submission import TenderSubmissionService
from tenderpilot.application.discovery import Refresh
from tenderpilot.application.objectives import interpret
from tenderpilot.domain import models as m
from tenderpilot.telemetry import event, invocation

MAX_OBJECTIVE = 2000


class Scenario(StrEnum):
    SOURCE_TIMEOUT = "source_timeout"
    EXTRACTION_FAILURE = "extraction_failure"
    MISSING_COMPLIANCE = "missing_compliance"
    INVALID_OUTPUT = "invalid_output"
    RESTART = "restart"
    SUBMISSION_TIMEOUT = "submission_timeout"
    DUPLICATE_SUBMISSION = "duplicate_submission"


class DemoRestartError(RuntimeError):
    """The workflow ID is available in args[0] for recovery."""


class Reply(m.Value):
    interrupt_id: m.Text
    decision: m.HumanDecision
    information_ids: tuple[UUID, ...] = Field(default=(), max_length=30)
    request_id: UUID | None = None
    digest: str | None = None


class Workflows:
    def __init__(  # noqa: PLR0913
        self,
        business_id: UUID,
        sessions: Sessions,
        brain: Reasoning,
        saver: BaseCheckpointSaver,
        *,
        lock: Callable[[UUID], AbstractContextManager[Any]],
        authorize: Callable[[UUID, UUID], bool],
        source: Refresh | None = None,
        submitter: TenderSubmissionService | None = None,
    ) -> None:
        self.owner = business_id
        self.sessions = sessions
        self.graph = build_graph(
            sessions,
            brain,
            saver,
            authorize,
            source,
            submitter=submitter,
            tender_lock=self.tender_lock,
        )
        self.lock = lock
        self.authorize = authorize

    def config(self, workflow_id: UUID) -> RunnableConfig:
        return {
            "configurable": {"thread_id": f"{self.owner}:{workflow_id}"},
            "recursion_limit": 250,
        }

    def tender_lock(self, target: str) -> AbstractContextManager[Any]:
        # Multiple workflow IDs can target the same tender, including after a restart.
        return self.lock(uuid5(self.owner, f"tender:{target}")) if target else nullcontext()

    def start(  # noqa: PLR0913
        self,
        objective: str,
        *,
        tender_id: UUID | None = None,
        allow_simulation: bool = False,
        limits: Limits | None = None,
        workflow_id: UUID | None = None,
        scenarios: tuple[Scenario, ...] = (),
    ) -> dict[str, Any]:
        demos = [Scenario(item).value for item in scenarios]
        key = workflow_id or uuid4()
        require(isinstance(allow_simulation, bool) and 0 < len(objective.strip()) <= MAX_OBJECTIVE)
        if not tender_id:
            with self.sessions() as repo:
                references = [
                    t.id
                    for t in repo.find(m.TenderOpportunity)
                    if re.search(
                        rf"(?<![\w-]){re.escape(t.reference)}(?![\w-])",
                        objective,
                        re.IGNORECASE,
                    )
                ]
            if len(references) > 1:
                raise LookupError
            tender_id = next(iter(references), None)
        target = str(tender_id) if tender_id else ""
        query = interpret(objective, targeted=bool(target))
        goal = "ranked_draft" if query.ranked_draft else "find" if query.search else ""
        with self.lock(key), self.tender_lock(target), tracing_context(enabled=False):
            with self.sessions() as repo:
                require(repo.get(m.BusinessProfile, self.owner))
                if tender_id:
                    require(repo.get(m.TenderOpportunity, tender_id))
                    require_available(repo, tender_id)
                require(not repo.get(m.AgentExecution, key))
                repo.add(
                    m.AgentExecution(
                        id=key,
                        business_id=self.owner,
                        thread_id=key,
                        agent="supervisor",
                        status=m.ExecutionStatus.RUNNING,
                    )
                )
            initial = State(
                workflow_id=str(key),
                business_id=str(self.owner),
                objective=objective,
                target=target,
                discovered=[target] if target else [],
                simulate=allow_simulation and not query.ranked_draft,
                limits=(limits or Limits()).model_dump(),
                scenarios=demos,
                reviewed="",
                recheck=False,
                blockers=[],
                task="start",
                goal=goal,
                constraints=query.model_dump(mode="json"),
                execution_plan=["discover", "evaluate", "rank", "prepare", "review"]
                if query.ranked_draft
                else [],
                selection_reason="",
                status="running",
                steps=0,
                plan=[],
                completed=[],
                selected=[],
                missing=[],
                drafts=[],
                pending_approvals=[],
                approved="",
                digest="",
                submissions=[],
                responses=[],
                next_steps=[],
                categories=[],
                signatures=[],
                calls=0,
                assessments={},
                tool_results={},
                errors=[],
                retries={},
            )
            with invocation(self.sessions, self.owner, key):
                result = self.graph.invoke(initial, self.config(key), durability="sync")
            if Scenario.RESTART in demos and result.get("__interrupt__"):
                raise DemoRestartError(key)
            return result

    def application_thread(self, application_id: UUID) -> UUID:
        with self.sessions() as repo:
            rows = repo.find(
                m.AgentExecution, application_id=str(application_id), agent="supervisor"
            )
            if len(rows) != 1:
                raise PolicyError
            return rows[0].thread_id

    def resume_application(
        self, application_id: UUID, *, reply: Reply | None = None, actor: UUID | None = None
    ) -> dict[str, Any]:
        return self.recover(self.application_thread(application_id), reply=reply, actor=actor)

    def recover(
        self, workflow_id: UUID, *, reply: Reply | None = None, actor: UUID | None = None
    ) -> dict[str, Any]:
        config = self.config(workflow_id)
        with self.lock(workflow_id), tracing_context(enabled=False):
            snapshot = self.graph.get_state(config)
            state = cast("State", snapshot.values)
            require(
                state
                and state["business_id"] == str(self.owner)
                and state["workflow_id"] == str(workflow_id)
            )
            # First ranked preparation acquires its lock inside the worker after selection.
            target = state["target"]
            if state["goal"] == "ranked_draft" and not state.get("application_version"):
                target = ""
            if reply is None:
                if snapshot.interrupts or not snapshot.next:
                    return {**state, "__interrupt__": snapshot.interrupts}
                with (
                    self.tender_lock(target),
                    invocation(self.sessions, self.owner, workflow_id),
                ):
                    event("resume")
                    return self.graph.invoke(None, config, durability="sync")
            require(state.get("prompt") and actor and self.authorize(self.owner, actor))
            require(
                len(snapshot.interrupts) == 1 and snapshot.interrupts[0].id == reply.interrupt_id
            )
            response = {**reply.model_dump(mode="json"), "actor": str(actor)}
            with self.sessions() as repo:
                human.validate_reply(repo, state, response)
            with (
                self.tender_lock(target),
                invocation(self.sessions, self.owner, workflow_id),
            ):
                event("resume")
                return self.graph.invoke(
                    Command(resume={reply.interrupt_id: response}), config, durability="sync"
                )
