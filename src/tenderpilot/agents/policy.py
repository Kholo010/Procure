from typing import Any

from tenderpilot.agents.contracts import Action, Goal, Route, State
from tenderpilot.agents.operations import require
from tenderpilot.domain.models import Category

MAX_REPEATS = 2


def selection_step(s: State) -> Action:
    if Action.DISCOVER not in s["completed"]:
        return Action.DISCOVER
    if set(s["discovered"]) - s["assessments"].keys():
        return Action.EVALUATE
    return Action.FINISH if Action.RANK in s["completed"] else Action.RANK


def options(s: State, goal: Goal) -> set[Action]:  # noqa: PLR0911
    allowed = {Action.STOP}
    done = s["completed"]
    if goal == Goal.UNSUPPORTED or (
        goal == Goal.RANKED_DRAFT and not s.get("constraints", {}).get("ranked_draft")
    ):
        return allowed
    if goal == Goal.GAPS:
        return allowed | ({Action.FINISH} if Action.DOCUMENTS in done else {Action.DOCUMENTS})
    if goal == Goal.RANKED_DRAFT and not s["target"]:
        return allowed | {selection_step(s)}
    if goal == Goal.FIND:
        if Action.DISCOVER not in done and not s["discovered"]:
            return allowed | {Action.DISCOVER}
        remaining = set(s["discovered"]) - s["assessments"].keys()
        if remaining:
            allowed.add(Action.EVALUATE)
        if not remaining or (s["selected"] and not s.get("constraints", {}).get("eligible_only")):
            allowed.add(Action.FINISH)
        return allowed
    if not s["target"] or (goal == Goal.SIMULATE and not s["simulate"]):
        return allowed
    if goal == Goal.EVALUATE:
        return allowed | (
            {Action.FINISH}
            if Action.EVALUATE in done and not s.get("recheck")
            else {Action.EVALUATE}
        )
    return application_options(s, goal) | allowed


def application_options(s: State, goal: Goal) -> set[Action]:  # noqa: PLR0911
    if s["submissions"]:
        return {Action.FINISH} if Action.MONITOR in s["completed"] else {Action.MONITOR}
    if s["approved"]:
        return {Action.SUBMIT}
    if s.get("reviewed") and goal == Goal.SIMULATE:
        return {Action.APPROVAL}
    if s["drafts"] and not s.get("ready"):
        return {Action.INPUT}
    if s["drafts"]:
        return {Action.FINISH} if goal in {Goal.PREPARE, Goal.RANKED_DRAFT} else set()
    allowed = set()
    if Action.DOCUMENTS not in s["completed"]:
        allowed.add(Action.DOCUMENTS)
    if s.get("recheck") or Action.EVALUATE not in s["completed"]:
        return allowed | {Action.EVALUATE}
    result = s["assessments"][s["target"]]
    if result["fit"] == "unsuitable" or result["eligibility"] in {"closed", "ineligible"}:
        return set()
    if (
        (goal == Goal.RANKED_DRAFT and result["eligibility"] != "eligible")
        or result["fit"] == "uncertain"
        or "requirements_unknown" in result["missing"]
        or any(key.startswith("review/") for key in result["missing"])
    ):
        return allowed | {Action.INPUT}
    return allowed | {Action.PREPARE}


def permitted(s: State) -> dict[str, list[str]]:
    goals = [Goal(s["goal"])] if s["goal"] else list(Goal)
    return {g.value: sorted(options(s, g)) for g in goals}


def route(s: State, decision: Route) -> dict[str, Any]:
    goal, action = decision.goal, decision.action
    require(not s["goal"] or s["goal"] == goal)
    require(action in options(s, goal) and decision.plan[0] == action)
    allowed_plan = {
        Goal.FIND: {Action.DISCOVER, Action.EVALUATE},
        Goal.RANKED_DRAFT: {
            Action.DISCOVER,
            Action.EVALUATE,
            Action.RANK,
            Action.INPUT,
            Action.PREPARE,
            Action.DOCUMENTS,
        },
        Goal.GAPS: {Action.DOCUMENTS},
        Goal.EVALUATE: {Action.EVALUATE},
        Goal.PREPARE: {Action.DOCUMENTS, Action.EVALUATE, Action.INPUT, Action.PREPARE},
        Goal.SIMULATE: set(Action) - {Action.DISCOVER, Action.RANK},
        Goal.UNSUPPORTED: set(),
    }
    require(set(decision.plan) <= allowed_plan[goal] | {Action.STOP, Action.FINISH})
    batch = []
    categories = s["categories"]
    if action == Action.EVALUATE:
        remaining = [
            item for item in s["discovered"] if item not in s["assessments"] or item == s["target"]
        ]
        batch = decision.candidates or remaining[: s["limits"]["parallelism"]]
        require(batch and len(batch) == len(set(batch)) and set(batch) <= set(remaining))
        require(len(batch) <= s["limits"]["parallelism"])
    if action == Action.DOCUMENTS:
        categories = [c.value for c in decision.categories] or [
            c.value for c in Category if c != Category.OTHER
        ]
        require(goal == Goal.GAPS or decision.categories)
    cost = (
        0
        if action in {Action.FINISH, Action.STOP, Action.INPUT, Action.APPROVAL}
        else max(len(batch), 1)
    )
    if s["calls"] + cost > s["limits"]["tools"]:
        return failure(s, "tool_budget")
    signature = f"{action}:{batch}:{s['missing']}:{s['selected']}"
    if s["signatures"].count(signature) >= MAX_REPEATS:
        return failure(s, "loop")
    retries = s["limits"]["retries"]
    if cost:
        retries = min(retries, (s["limits"]["tools"] - s["calls"]) // cost - 1)
    return {
        "goal": goal.value,
        "task": action.value,
        "plan": [item.value for item in decision.plan],
        "categories": categories,
        "batch": batch,
        "retry_limit": retries,
        "signatures": [*s["signatures"], signature],
        "status": "waiting"
        if action in {Action.INPUT, Action.APPROVAL}
        else "completed"
        if action == Action.FINISH
        else "blocked"
        if action == Action.STOP
        else "running",
    }


def failure(s: State, kind: str, attempt: int = 1) -> dict[str, Any]:
    return {
        "task": "stop",
        "status": "blocked"
        if kind in {"permission", "loop", "step_budget", "tool_budget"}
        else "failed",
        "errors": [{"kind": kind, "action": s["task"], "attempt": attempt}],
    }
