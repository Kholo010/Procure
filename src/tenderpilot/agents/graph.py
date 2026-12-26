from collections.abc import Callable
from contextlib import AbstractContextManager
from time import perf_counter
from typing import Any, Literal, cast
from uuid import UUID

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, RetryPolicy, Send, interrupt
from openai import APIConnectionError, RateLimitError
from psycopg import OperationalError
from pydantic import ValidationError

from tenderpilot.agents import operations as ops
from tenderpilot.agents import optimizer
from tenderpilot.agents.contracts import Action, Reasoning, Results, Route, State
from tenderpilot.agents.policy import failure, permitted, route
from tenderpilot.application.repositories import WorkflowRecords, WriteConflictError
from tenderpilot.domain import models as m

type Authorize = Callable[[UUID, UUID], bool]
type Sessions = Callable[[], AbstractContextManager[WorkflowRecords]]
TRANSIENT = (TimeoutError, ConnectionError, OperationalError, APIConnectionError, RateLimitError)
POLICY = RetryPolicy(max_attempts=5, initial_interval=0.05, retry_on=TRANSIENT)
TOOLS = {
    "discover": "open_opportunities",
    "documents": "missing_categories",
    "evaluate": "assess_opportunity",
    "prepare": "prepare_and_validate_package",
    "submit": "simulate_receipt",
    "monitor": "read_responses",
}


def audit(  # noqa: PLR0913, PLR0917
    repo: WorkflowRecords,
    state: State,
    action: str,
    summary: str,
    status: str,
    start: float,
    attempt: int = 1,
    tool: str | None = None,
) -> None:
    target = state.get("candidate", "")
    key = ops.identifier(state, f"{state['steps']}:{action}:{target}:{attempt}:{tool}")
    if not repo.get(m.AgentEvent, key):
        workflow = UUID(state["workflow_id"])
        repo.add(
            m.AgentEvent(
                id=key,
                business_id=UUID(state["business_id"]),
                execution_id=workflow,
                workflow_id=workflow,
                kind=m.EventType.TOOL_CALLED
                if tool
                else m.EventType.INTERRUPTED
                if status == "waiting"
                else m.EventType.RESUMED
                if action == "resume"
                else m.EventType.FAILED
                if status in {"failed", "blocked"}
                else m.EventType.COMPLETED,
                action=action,
                summary=summary,
                result_status=status,
                tool_name=tool,
                duration_ms=int((perf_counter() - start) * 1000),
                step=state["steps"],
                attempt=attempt,
                opportunity_id=UUID(target) if target else None,
            )
        )


def classify(exc: Exception) -> str:
    if isinstance(exc, TRANSIENT):
        return "transient"
    if isinstance(exc, (ops.PolicyError, PermissionError, WriteConflictError)):
        return "policy"
    if isinstance(exc, (ValidationError, ValueError, KeyError)):
        return "invalid_output"
    return "internal"


def attempt_number(runtime: Runtime) -> int:
    return runtime.execution_info.node_attempt if runtime.execution_info else 1


def diagnostics(action: str, key: str, attempt: int) -> dict[str, Any]:
    return {
        "retries": {key: attempt - 1},
        "errors": [
            {"kind": "transient", "action": action, "attempt": i} for i in range(1, attempt)
        ],
    }


class Nodes:
    def __init__(self, sessions: Sessions, brain: Reasoning, authorize: Authorize) -> None:
        self.sessions = sessions
        self.brain = brain
        self.authorize = authorize

    def supervisor(self, state: State, runtime: Runtime) -> dict[str, Any]:
        start = perf_counter()
        attempt = attempt_number(runtime)
        summary = "Execution bound reached"
        if state["steps"] >= state["limits"]["steps"]:
            result = failure(state, "step_budget")
        else:
            try:
                context = {
                    key: state.get(key)
                    for key in (
                        "objective",
                        "steps",
                        "task",
                        "pending_approvals",
                        "tool_results",
                        "errors",
                        "goal",
                        "plan",
                        "completed",
                        "discovered",
                        "assessments",
                        "selected",
                        "missing",
                        "drafts",
                        "ready",
                        "submissions",
                        "responses",
                        "categories",
                        "target",
                        "simulate",
                        "calls",
                        "limits",
                    )
                }
                context["allowed"] = permitted(state)
                decision = Route.model_validate(self.brain.decide(context))
                result = route(state, decision)
                summary = (
                    decision.summary if not result.get("errors") else "Execution bound reached"
                )
            except Exception as exc:
                if isinstance(exc, TRANSIENT) and attempt <= state["limits"]["retries"]:
                    raise
                result = failure(state, classify(exc), attempt)
                summary = "Supervisor decision rejected"
        meta = diagnostics("supervisor", f"{state['steps']}:supervisor", attempt)
        result["errors"] = meta["errors"] + result.get("errors", [])
        result["retries"] = meta["retries"]
        result["steps"] = min(state["steps"] + 1, state["limits"]["steps"])
        with self.sessions() as repo:
            if result["status"] == "waiting":
                execution_status(repo, state, m.ExecutionStatus.INTERRUPTED)
            audit(repo, state, result["task"], summary, result["status"], start, attempt)
        return result

    def execute(self, repo: WorkflowRecords, state: State) -> dict[str, Any]:
        match state["task"]:
            case Action.DISCOVER:
                return {"discovered": ops.discover(repo)}
            case Action.DOCUMENTS:
                return {"missing": ops.inventory(repo, state["categories"])}
            case Action.EVALUATE:
                return {"assessments": {state["candidate"]: ops.evaluate(repo, state, self.brain)}}
            case Action.PREPARE:
                return optimizer.prepare(repo, state, self.brain)
            case Action.SUBMIT:
                return ops.simulate(repo, state, self.authorize)
            case Action.MONITOR:
                return ops.monitor(repo, state)
            case _:
                raise ops.PolicyError

    def work(self, state: State, runtime: Runtime) -> dict[str, Any]:
        action = state["task"]
        key = f"{state['steps']}:{action}:{state.get('candidate', '')}"
        attempt = attempt_number(runtime)
        meta = diagnostics(action, key, attempt)
        start = perf_counter()
        try:
            with self.sessions() as repo:
                update = self.execute(repo, state)
                if action == Action.PREPARE and not update["ready"]:
                    execution_status(repo, state, m.ExecutionStatus.INTERRUPTED)
                    audit(repo, state, "input", "Unresolved mandatory checks", "waiting", start)
                audit(
                    repo, state, action, "Operation completed", "ok", start, attempt, TOOLS[action]
                )
        except Exception as exc:
            if isinstance(exc, TRANSIENT) and attempt <= state["retry_limit"]:
                raise
            kind = classify(exc)
            with self.sessions() as repo:
                audit(
                    repo, state, action, "Operation rejected", kind, start, attempt, TOOLS[action]
                )
            meta["errors"].append({"kind": kind, "action": action, "attempt": attempt})
            return {**meta, "calls": attempt, "tool_results": {key: kind}}
        return {**update, **meta, "calls": attempt, "tool_results": {key: "ok"}}

    def pause(self, state: State) -> Command[Literal["supervisor", "terminal"]]:
        result: dict[str, Any]
        reply = interrupt(
            {
                "workflow_id": state["workflow_id"],
                "task": state["task"],
                "missing": state["missing"],
                "drafts": state["drafts"],
                "version_id": state.get("version_id"),
                "requests": state["pending_approvals"],
                "digest": state["digest"],
            }
        )
        start = perf_counter()
        with self.sessions() as repo:
            if state["task"] == Action.APPROVAL:
                result = ops.decision(repo, state, reply)
            elif reply["decision"] == "cancel":
                result = {"status": "cancelled"}
            else:
                result = {
                    "status": "running",
                    "completed": [
                        item
                        for item in state["completed"]
                        if item not in {Action.EVALUATE, Action.DOCUMENTS}
                    ],
                    "missing": [],
                    "selected": [],
                    "drafts": [],
                    "ready": False,
                }
            execution_status(repo, state, m.ExecutionStatus.RUNNING)
            audit(repo, state, "resume", "Human response recorded", result["status"], start)
        return Command[Literal["supervisor", "terminal"]](
            update=result, goto="supervisor" if result["status"] == "running" else "terminal"
        )

    def terminal(self, state: State) -> dict[str, Any]:
        with self.sessions() as repo:
            execution_status(repo, state, m.ExecutionStatus(state["status"]))
        if state["next_steps"]:
            return {}
        if state["status"] != "completed":
            return {"next_steps": ["Review the recorded stop or cancellation before restarting"]}
        if state["drafts"]:
            return {
                "next_steps": ["Review the editable draft, validation report and cited evidence"]
            }
        if state["missing"]:
            return {"next_steps": ["Review missing requirements and obtain verified evidence"]}
        return {}


def execution_status(repo: WorkflowRecords, state: State, status: m.ExecutionStatus) -> None:
    execution = repo.get(m.AgentExecution, UUID(state["workflow_id"]))
    if execution and execution.status != status:
        repo.update(execution.model_copy(update={"status": status}))


def shortlist(state: State) -> dict[str, Any]:
    key = state["candidate"]
    result = state["assessments"].get(key)
    if not result:
        return {}
    selected = result["fit"] == "suitable" and result["eligibility"] in {"eligible", "review"}
    return {"assessments": {key: {**result, "shortlisted": selected}}}


def dispatch(state: State) -> str | list[Send]:
    if state["status"] in {"failed", "blocked", "completed"}:
        return "terminal"
    if state["status"] == "waiting":
        return "human"
    if state["task"] == Action.EVALUATE:
        return [
            Send(
                "evaluation",
                {
                    **{k: v for k, v in state.items() if k not in Results.__annotations__},
                    "candidate": item,
                },
            )
            for item in state["batch"]
        ]
    return state["task"]


def join(state: State) -> dict[str, Any]:
    failed = [
        v
        for key, v in state["tool_results"].items()
        if key.startswith(f"{state['steps']}:") and v != "ok"
    ]
    if failed:
        return {"status": "blocked" if "policy" in failed else "failed"}
    result: dict[str, Any] = {"completed": [*state["completed"], state["task"]]}
    if state["task"] == Action.PREPARE and not state["ready"]:
        result.update(status="waiting", task="input")
    if state["task"] == Action.EVALUATE:
        result["selected"] = [
            key
            for key in state["discovered"]
            if (a := state["assessments"].get(key)) and a["shortlisted"]
        ]
        result["missing"] = sorted(
            {item for a in state["assessments"].values() for item in a["missing"]}
            | set(state["missing"])
        )
    return result


def build_graph(
    sessions: Sessions, brain: Reasoning, saver: BaseCheckpointSaver, authorize: Authorize
) -> CompiledStateGraph:
    nodes = Nodes(sessions, brain, authorize)
    # LangGraph's TypedDictLike protocol is not recognized by ty for total=False schemas.
    schema = cast("type[Any]", State)
    worker = StateGraph(schema, output_schema=cast("type[Any]", Results))
    worker.add_node("assess", nodes.work, retry_policy=POLICY)
    worker.add_edge(START, "assess")
    worker.add_node("shortlist", shortlist)
    worker.add_edge("assess", "shortlist")
    worker.add_edge("shortlist", END)
    graph = StateGraph(schema)
    graph.add_node("supervisor", nodes.supervisor, retry_policy=POLICY)
    graph.add_node("evaluation", worker.compile())
    graph.add_node("join", join)
    graph.add_node("human", nodes.pause)
    graph.add_node("terminal", nodes.terminal)
    graph.add_edge(START, "supervisor")
    graph.add_conditional_edges("supervisor", dispatch)
    graph.add_edge("evaluation", "join")
    for name in TOOLS:
        if name != "evaluate":
            graph.add_node(name, nodes.work, retry_policy=POLICY)
            graph.add_edge(name, "join")
    graph.add_conditional_edges(
        "join",
        lambda state: {"running": "supervisor", "waiting": "human"}.get(
            state["status"], "terminal"
        ),
    )
    graph.add_edge("terminal", END)
    return graph.compile(checkpointer=saver)
