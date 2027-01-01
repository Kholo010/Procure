"""Aggregate locally recorded workflow outcomes for one configured workspace."""

import sys
from decimal import Decimal
from statistics import mean

from tenderpilot.application.repositories import WorkflowRecords
from tenderpilot.domain import models as m


class Report(m.Value):
    workflows: int
    completed: int
    workflow_completion_rate: float | None
    average_completed_seconds: float | None
    tool_calls: int
    tool_success_rate: float | None
    escalated_workflows: int
    human_escalation_rate: float | None
    recorded_invocations: int
    retries: int
    recovered: int
    unrecovered: int
    error_recovery_rate: float | None
    duplicates_prevented: int
    llm_calls: int
    missing_usage: int
    input_tokens: int
    output_tokens: int
    estimated_usd: Decimal | None


def rate(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def report(repo: WorkflowRecords) -> Report:
    runs = repo.find(m.AgentExecution)
    events = repo.find(m.AgentEvent)
    tools = [e for e in events if e.tool_name]
    escalations = {e.execution_id for e in events if e.kind == m.EventType.INTERRUPTED}
    durations = [
        (r.updated_at - r.created_at).total_seconds()
        for r in runs
        if r.status == m.ExecutionStatus.COMPLETED
    ]
    samples = repo.find(m.InvocationMetrics)
    recovered = sum(s.recovered for s in samples)
    failed = sum(s.unrecovered for s in samples)
    llm = [s for s in samples if s.llm_calls]
    prices = [s.estimated_usd for s in llm if s.estimated_usd is not None]
    return Report(
        workflows=len(runs),
        completed=len(durations),
        workflow_completion_rate=rate(len(durations), len(runs)),
        average_completed_seconds=mean(durations) if durations else None,
        tool_calls=len(tools),
        tool_success_rate=rate(sum(e.result_status == "ok" for e in tools), len(tools)),
        escalated_workflows=len(escalations),
        human_escalation_rate=rate(len(escalations), len(runs)),
        recorded_invocations=len(samples),
        retries=sum(s.retries for s in samples),
        recovered=recovered,
        unrecovered=failed,
        error_recovery_rate=rate(recovered, recovered + failed),
        duplicates_prevented=sum(s.duplicates_prevented for s in samples),
        llm_calls=sum(s.llm_calls for s in llm),
        missing_usage=sum(s.missing_usage for s in llm),
        input_tokens=sum(s.input_tokens for s in llm),
        output_tokens=sum(s.output_tokens for s in llm),
        estimated_usd=sum(prices, Decimal(0)) if prices and len(prices) == len(llm) else None,
    )


if __name__ == "__main__":
    from tenderpilot.bootstrap import DatabaseSettings, Workspace, connect
    from tenderpilot.infrastructure.workflows import PreparationRepository

    with connect(DatabaseSettings()) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        sys.stdout.write(
            report(PreparationRepository(db, Workspace().business_id)).model_dump_json(indent=2)
            + "\n"
        )
