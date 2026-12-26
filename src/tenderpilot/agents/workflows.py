from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Any, Literal
from uuid import UUID, uuid4

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.types import Command
from langsmith import tracing_context

from tenderpilot.agents.contracts import Limits, Reasoning, State
from tenderpilot.agents.graph import Sessions, build_graph
from tenderpilot.agents.operations import PolicyError, require
from tenderpilot.domain import models as m

MAX_OBJECTIVE = 2000


class Reply(m.Value):
    interrupt_id: m.Text
    decision: Literal["approve", "reject", "retry", "cancel"]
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
    ) -> None:
        self.owner = business_id
        self.sessions = sessions
        self.graph = build_graph(sessions, brain, saver, authorize)
        self.lock = lock
        self.authorize = authorize

    def config(self, workflow_id: UUID) -> RunnableConfig:
        return {
            "configurable": {"thread_id": f"{self.owner}:{workflow_id}"},
            "recursion_limit": 250,
        }

    def start(
        self,
        objective: str,
        *,
        tender_id: UUID | None = None,
        allow_simulation: bool = False,
        limits: Limits | None = None,
        workflow_id: UUID | None = None,
    ) -> dict[str, Any]:
        key = workflow_id or uuid4()
        target = str(tender_id) if tender_id else ""
        require(isinstance(allow_simulation, bool) and 0 < len(objective.strip()) <= MAX_OBJECTIVE)
        with self.lock(key), tracing_context(enabled=False):
            with self.sessions() as repo:
                require(repo.get(m.BusinessProfile, self.owner))
                if tender_id:
                    require(repo.get(m.TenderOpportunity, tender_id))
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
                simulate=allow_simulation,
                limits=(limits or Limits()).model_dump(),
                task="start",
                goal="",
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
            return self.graph.invoke(initial, self.config(key), durability="sync")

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
            state = snapshot.values
            require(
                state
                and state["business_id"] == str(self.owner)
                and state["workflow_id"] == str(workflow_id)
            )
            if reply is None:
                if snapshot.interrupts or not snapshot.next:
                    return {**state, "__interrupt__": snapshot.interrupts}
                return self.graph.invoke(None, config, durability="sync")
            require(actor and self.authorize(self.owner, actor))
            require(
                len(snapshot.interrupts) == 1 and snapshot.interrupts[0].id == reply.interrupt_id
            )
            if state["task"] == "approval":
                require(
                    reply.decision in {"approve", "reject"}
                    and reply.digest == state["digest"]
                    and [str(reply.request_id)] == state["pending_approvals"]
                )
            else:
                require(state["task"] == "input" and reply.decision in {"retry", "cancel"})
            response = {**reply.model_dump(mode="json"), "actor": str(actor)}
            return self.graph.invoke(
                Command(resume={reply.interrupt_id: response}), config, durability="sync"
            )
