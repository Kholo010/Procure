"""One checkpointed child per inbox event. No outbound actions are available."""

from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING, Any, TypedDict, cast
from uuid import UUID, uuid5

if TYPE_CHECKING:
    from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from langsmith import tracing_context

from tenderpilot.agents.operations import require
from tenderpilot.agents.submission import Sessions
from tenderpilot.application.responses import ADVICE, TEMPLATES, ResponseClassifier, interpret
from tenderpilot.domain import models as m
from tenderpilot.telemetry import event as trace_event
from tenderpilot.telemetry import invocation, span


class FollowUpState(TypedDict, total=False):
    event_id: str
    response_id: str
    notification_id: str
    workflow_id: str
    parent_id: str
    application_id: str
    status: str


class FollowUps:
    def __init__(  # noqa: PLR0913
        self,
        owner: UUID,
        sessions: Sessions,
        saver: BaseCheckpointSaver,
        lock: Callable[[UUID], AbstractContextManager[Any]],
        classifier: ResponseClassifier | None = None,
        *,
        authorize: Callable[[UUID, UUID], bool] | None = None,
    ) -> None:
        self.owner = owner
        self.sessions = sessions
        self.lock = lock
        self.classifier = classifier
        self.authorize = authorize
        graph = StateGraph(cast("type[Any]", FollowUpState))
        graph.add_node("classify", self.classify)
        graph.add_node("review", self.review)
        graph.add_edge(START, "classify")
        graph.add_conditional_edges(
            "classify", lambda state: "review" if state["status"] == "waiting" else END
        )
        graph.add_edge("review", END)
        self.graph = graph.compile(checkpointer=saver)

    @span("classify")
    def classify(self, state: FollowUpState) -> FollowUpState:
        event_id = UUID(state["event_id"])
        thread = UUID(state["workflow_id"])
        key = uuid5(thread, "response")
        notification = uuid5(thread, "notification")
        with self.sessions() as repo:
            existing = repo.get(m.TenderResponse, key)
            if not existing:
                event = repo.get(m.InboxEvent, event_id)
                if not event or event.business_id != self.owner:
                    raise PermissionError
                receipt = repo.get(m.SubmissionRecord, event.submission_id)
                if not receipt:
                    raise LookupError
                parents = repo.find(
                    m.AgentExecution, agent="supervisor", application_id=str(receipt.application_id)
                )
                require(len(parents) == 1)
                result = interpret(event.message, self.classifier)
                review = (
                    event.message not in TEMPLATES or result.category != m.ResponseStatus.RECEIVED
                )
                existing = m.TenderResponse(
                    id=key,
                    business_id=self.owner,
                    submission_id=receipt.id,
                    application_id=receipt.application_id,
                    event_id=event_id,
                    workflow_id=parents[0].thread_id,
                    follow_up_id=thread,
                    status=result.category,
                    summary=result.summary,
                    dates=result.dates,
                    deadlines=result.deadlines,
                    requested_actions=result.requested_actions,
                    review_required=review,
                    next_steps=(ADVICE[result.category],),
                )
                repo.add(
                    m.AgentExecution(
                        id=thread,
                        business_id=self.owner,
                        application_id=receipt.application_id,
                        agent="response_follow_up",
                        thread_id=thread,
                        status=m.ExecutionStatus.INTERRUPTED
                        if review
                        else m.ExecutionStatus.COMPLETED,
                    )
                )
                repo.add(existing)
                repo.add(m.Notification(id=notification, business_id=self.owner, response_id=key))
                repo.add(
                    m.AgentEvent(
                        id=uuid5(thread, "classified"),
                        business_id=self.owner,
                        execution_id=thread,
                        workflow_id=thread,
                        kind=m.EventType.INTERRUPTED if review else m.EventType.COMPLETED,
                        action="classify_response",
                        summary=result.category.value,
                        result_status="waiting" if review else "completed",
                    )
                )
            if existing.review_required:
                trace_event("interrupt")
            return FollowUpState(
                response_id=str(key),
                notification_id=str(notification),
                parent_id=str(existing.workflow_id),
                application_id=str(existing.application_id),
                status="waiting" if existing.review_required else "completed",
            )

    def review(self, state: FollowUpState) -> FollowUpState:
        actor = UUID(
            interrupt(
                {
                    **state,
                    "required_action": "Review locally. No response will be sent.",
                }
            )
        )
        require(self.authorize and self.authorize(self.owner, actor))
        thread = UUID(state["workflow_id"])
        with self.sessions() as repo:
            notice = repo.get(m.Notification, UUID(state["notification_id"]))
            run = repo.get(m.AgentExecution, thread)
            if not notice or not run:
                raise LookupError
            require(not notice.reviewed_by or notice.reviewed_by == actor)
            if not notice.reviewed_by:
                repo.update(
                    notice.model_copy(update={"reviewed_at": m.now(), "reviewed_by": actor})
                )
                repo.update(run.model_copy(update={"status": m.ExecutionStatus.COMPLETED}))
                repo.add(
                    m.AgentEvent(
                        id=uuid5(thread, "reviewed"),
                        business_id=self.owner,
                        execution_id=thread,
                        workflow_id=thread,
                        kind=m.EventType.RESUMED,
                        action="review_response",
                        summary="Reviewed locally",
                        result_status="completed",
                    )
                )
        return FollowUpState(status="completed")

    def process(
        self,
        event_id: UUID,
        *,
        actor: UUID | None = None,
        interrupt_id: str | None = None,
    ) -> dict[str, Any]:
        thread = uuid5(self.owner, f"response:{event_id}")
        config: RunnableConfig = {"configurable": {"thread_id": f"{self.owner}:{thread}"}}
        with self.lock(thread), tracing_context(enabled=False):
            snapshot = self.graph.get_state(config)
            if actor or interrupt_id:
                require(
                    actor
                    and self.authorize
                    and self.authorize(self.owner, actor)
                    and len(snapshot.interrupts) == 1
                    and interrupt_id
                    and snapshot.interrupts[0].id == interrupt_id
                )
                with invocation(self.sessions, self.owner, thread, follow_up=True):
                    trace_event("resume")
                    return self.graph.invoke(
                        Command(resume={str(interrupt_id): str(actor)}), config, durability="sync"
                    )
            if snapshot.values and (snapshot.interrupts or not snapshot.next):
                return {**snapshot.values, "__interrupt__": snapshot.interrupts}
            initial = (
                None if snapshot.values else {"event_id": str(event_id), "workflow_id": str(thread)}
            )
            with invocation(self.sessions, self.owner, thread, follow_up=True):
                return self.graph.invoke(initial, config, durability="sync")
