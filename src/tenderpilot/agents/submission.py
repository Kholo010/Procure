from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import UUID

from tenderpilot.agents import operations as ops
from tenderpilot.agents.contracts import State
from tenderpilot.application.repositories import WorkflowRecords
from tenderpilot.domain import models as m
from tenderpilot.telemetry import event

type Sessions = Callable[[], AbstractContextManager[WorkflowRecords]]


def reconcile(
    repo: WorkflowRecords, operation: m.SubmissionOperation, state: State
) -> dict[str, Any] | None:
    ops.require(operation.status != "blocked")
    receipt = repo.get(m.SubmissionRecord, ops.receipt_key(state))
    if not receipt:
        ops.require(operation.status != "confirmed")
        return None
    ops.require(
        receipt.application_id == operation.application_id
        and receipt.package_digest == operation.digest
        and receipt.approval_id == operation.approval_id
        and receipt.package_version == state["application_version"]
    )
    if operation.status != "confirmed":
        repo.update(operation.model_copy(update={"status": "confirmed"}))
    return {"submissions": [str(receipt.id)]}


def acknowledge(state: State) -> None:
    if "submission_timeout" in state["scenarios"]:
        raise TimeoutError


class TenderSubmissionService(Protocol):
    def submit(self, state: State) -> dict[str, Any]: ...


@dataclass(frozen=True)
class SimulatedTenderSubmissionService:
    sessions: Sessions
    authorize: Callable[[UUID, UUID], bool]

    def submit(self, state: State) -> dict[str, Any]:
        ops.require(
            state.get("approved")
            and state.get("reviewed")
            and state.get("simulate")
            and state.get("goal") == "simulate"
        )
        sessions, authorize = self.sessions, self.authorize
        key = ops.identifier(state, f"operation:{state['version_id']}:{state['digest']}")
        expected = m.SubmissionOperation(
            id=key,
            business_id=UUID(state["business_id"]),
            application_id=UUID(state["drafts"][0]),
            approval_id=UUID(state["approved"]),
            version_id=UUID(state["version_id"]),
            digest=state["digest"],
        )
        with sessions() as repo:
            operation = repo.get(m.SubmissionOperation, key)
            if operation:
                ops.require(
                    operation.application_id == expected.application_id
                    and operation.version_id == expected.version_id
                    and operation.approval_id == expected.approval_id
                    and operation.digest == expected.digest
                )
                if found := reconcile(repo, operation, state):
                    event("duplicate_prevented")
                    return found
            else:
                repo.add(expected)
        # Only the local transaction below can create a receipt. No remote submission exists.
        try:
            with sessions() as repo:
                result = ops.simulate(repo, state, authorize)
            acknowledge(state)
        except Exception as exc:
            with sessions() as repo:
                if found := reconcile(repo, operation or expected, state):
                    return {
                        **found,
                        "errors": [{"action": "submit", "kind": "transient", "attempt": 1}],
                    }
                status = "blocked" if isinstance(exc, ops.PolicyError) else "uncertain"
                repo.update((operation or expected).model_copy(update={"status": status}))
            raise
        with sessions() as repo:
            ops.require(reconcile(repo, operation or expected, state) == result)
        return result
