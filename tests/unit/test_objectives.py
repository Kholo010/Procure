from contextlib import nullcontext
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from agent_support import Records
from langgraph.checkpoint.memory import InMemorySaver

from tenderpilot.agents.contracts import Evaluation, Goal, Limits, State
from tenderpilot.agents.policy import options
from tenderpilot.agents.workflows import Workflows
from tenderpilot.application.objectives import interpret
from tenderpilot.demo import DemoReasoning
from tenderpilot.domain import models as m


@pytest.mark.parametrize(
    ("province", "title", "expected"),
    [
        (m.Province.LP, "Staff shuttle", True),
        (m.Province.GP, "Learner transport", True),
        (m.Province.GP, "Freight transport", False),
        (m.Province.MP, "Passenger transport", False),
        (None, "Passenger transport", False),
    ],
)
def test_scope(
    tender: m.TenderOpportunity, province: m.Province | None, title: str, *, expected: bool
) -> None:
    query = interpret(
        "Find passenger transport tenders in Limpopo or Gauteng closing in the next 30 days."
    )
    row = tender.model_copy(update={"province": province, "title": title})
    assert query.matches(row, m.now()) == expected
    assert not query.matches(
        row.model_copy(update={"closes_at": m.now() + timedelta(days=35)}), m.now()
    )


def test_intent() -> None:
    assert options(State(completed=[], target=""), Goal.RANKED_DRAFT) == {"stop"}
    assert not interpret("Find draft tenders in Gauteng").ranked_draft
    assert interpret("Prepare an application for my highest-ranked opportunity.").ranked_draft
    assert not interpret("Find suitable tenders but do not prepare a draft").ranked_draft
    assert not interpret("Find and prepare the best tender", targeted=True).ranked_draft


class Scored(DemoReasoning):
    def evaluate(self, context: dict[str, Any]) -> Evaluation:
        return Evaluation(fit="suitable", relevance=int(context["title"].split()[-1]))


def test_rank_all_batches(
    transport: m.BusinessProfile, tender: m.TenderOpportunity, evidence_rows: list[m.CompanyRecord]
) -> None:
    repo = Records()
    repo.add(transport)
    req, doc, assessment = evidence_rows
    repo.add(doc)
    targets = []
    for score in (65, 100, 93, 85):
        row = tender.model_copy(
            update={
                "id": uuid4(),
                "title": f"Passenger transport {score}",
                "reference": f"TP-{score}",
                "province": m.Province.LP,
            }
        )
        targets.append(str(row.id))
        repo.add(row)
        criterion = req.model_copy(update={"id": uuid4(), "opportunity_id": row.id})
        repo.add(criterion)
        if score != 100:
            repo.add(assessment.model_copy(update={"id": uuid4(), "requirement_id": criterion.id}))
    api = Workflows(
        transport.id,
        lambda: nullcontext(repo),
        Scored(),
        InMemorySaver(),
        lock=lambda _: nullcontext(),
        authorize=lambda _b, _a: False,
    )
    state = api.start(
        "Find eligible transport tenders in Limpopo and draft the best application",
        limits=Limits(parallelism=2),
        allow_simulation=True,
    )
    assert len(state["assessments"]) == 4
    assert state["completed"].count("evaluate") == 2
    assert state["selected"] == [targets[2]]
    assert state["target"] == targets[2]
    assert not state["missing"]
    assert len(state["drafts"]) == 1
    assert not state["simulate"]
    assert state["task"] == "review"
