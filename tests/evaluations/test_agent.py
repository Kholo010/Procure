"""Run the production graph against recorded expectations and synthetic evidence."""

import json
import sys
from collections import Counter
from contextlib import nullcontext
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from agent_support import Records, read_word, respond
from langgraph.checkpoint.memory import InMemorySaver

from tenderpilot.agents.contracts import (
    Evaluation,
    Finding,
    Preparation,
    Review,
    Route,
    SourceChoice,
)
from tenderpilot.agents.workflows import Scenario, Workflows
from tenderpilot.demo import DemoReasoning
from tenderpilot.domain import models as m
from tenderpilot.metrics import report


class Scripted(DemoReasoning):
    """Offline model substitute with controlled faults. Never consult expected labels."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.route: list[str] = []
        self.attempts = 0

    def decide(self, context: dict[str, Any]) -> Route:
        decision = super().decide(context)
        self.route.append(decision.action.value)
        return decision

    def evaluate(self, context: dict[str, Any]) -> Evaluation:
        self.attempts += 1
        if self.name == "exhausted" or (self.name == "transient" and self.attempts == 1):
            raise TimeoutError
        if self.name == "injected-citation":
            return Evaluation(fit="suitable", citations=["invented-source"])
        return super().evaluate(context)

    def prepare(self, context: dict[str, Any]) -> Preparation:
        result = super().prepare(context)
        if self.name == "unsupported-price":
            return result.model_copy(
                update={
                    "choices": [
                        SourceChoice(
                            requirement_id=result.ordered_requirements[0],
                            sources=["Invented R50000"],
                        )
                    ]
                }
            )
        return result

    def review(self, context: dict[str, Any]) -> Review:
        if self.name == "revision-cap":
            return Review(
                findings=[Finding(requirement_id=k, issue="unclear") for k in context["responses"]]
            )
        return super().review(context)


def populate(
    repo: Records, name: str, tender: m.TenderOpportunity, rows: list[m.CompanyRecord]
) -> None:
    if name == "closed":
        tender = tender.model_copy(update={"closes_at": m.now() - timedelta(days=1)})
    repo.add(tender)
    if name == "unknown":
        return
    req, doc, assessment = rows
    if name == "ambiguous":
        req = req.model_copy(update={"mandatory": None})
    if name == "optional":
        req = req.model_copy(update={"mandatory": False})
    if name == "missing-price":
        req = req.model_copy(update={"required_attachments": (m.Category.PRICING,)})
    repo.add(req)
    if name == "missing":
        return
    if name == "expired":
        doc = doc.model_copy(update={"expires_on": m.now().date() - timedelta(days=1)})
    repo.add(doc)
    if name == "conflict":
        repo.add(assessment.model_copy(update={"id": uuid4(), "status": m.Eligibility.INELIGIBLE}))
    if name == "negative":
        assessment = assessment.model_copy(update={"status": m.Eligibility.INELIGIBLE})
    repo.add(assessment)


def run(
    case: dict[str, Any],
    company: m.BusinessProfile,
    tender: m.TenderOpportunity,
    evidence: list[m.CompanyRecord],
) -> tuple[Records, Scripted, dict[str, Any]]:
    repo = Records()
    brain = Scripted(case["id"])
    if brain.name == "unverified-profile":
        company = company.model_copy(update={"unverified_fields": ("telephone",)})
    repo.add(company)
    if brain.name.startswith("regional-"):
        tender = tender.model_copy(update={"province": m.Province.GP})
    populate(repo, brain.name, tender, evidence)
    api = Workflows(
        company.id,
        lambda: nullcontext(repo),
        brain,
        InMemorySaver(),
        lock=lambda _key: nullcontext(),
        authorize=lambda b, a: b == a,
    )
    objective = case["objective"]
    target = tender.id if objective.startswith(("Prepare", "Evaluate", "Simulate")) else None
    result = api.start(
        objective,
        tender_id=target,
        allow_simulation=objective.startswith("Simulate"),
        scenarios=tuple(Scenario(s) for s in case.get("scenarios", [])),
    )
    for choice in case.get("decisions", []):
        result = respond(api, result, choice)
    return repo, brain, result


def assess(
    case: dict[str, Any],
    company: m.BusinessProfile,
    tender: m.TenderOpportunity,
    evidence: list[m.CompanyRecord],
) -> dict[str, bool]:
    repo, brain, result = run(case, company, tender, evidence)
    expected = case["expected"]
    events = repo.find(m.AgentEvent)
    tools = [e.tool_name for e in events if e.tool_name]
    escalations = [r.context.reason for r in repo.find(m.HumanRequest)]
    row = result["assessments"].get(str(tender.id), {})
    scores = {
        "routing": brain.route == expected["route"],
        "tools": tools == expected["tools"],
        "outcome": result["status"] == expected["status"],
        "escalation": escalations == expected["escalations"],
        "receipt_count": len(repo.find(m.SubmissionRecord)) == case.get("receipts", 0),
    }
    if "selected_count" in expected:
        scores["selection"] = len(result["selected"]) == expected["selected_count"]
        scores["single_draft"] = len(repo.find(m.TenderApplication)) == expected["drafts"]
    if expected["eligibility"]:
        scores["eligibility"] = row.get("eligibility") == expected["eligibility"]
    if "classification" in case:
        scores.update(draft_checks(case, repo, evidence))
    if "duplicate_submission" in case.get("scenarios", []):
        scores["duplicate_prevention"] = (
            scores["receipt_count"] and report(repo).duplicates_prevented == 1
        )
    if "recovery" in case:
        stats = report(repo)
        scores["recovery_policy"] = {
            "fallback": stats.recovered == 1 and bool(result["errors"][0].get("fallback")),
            "retry": stats.retries == 1 and stats.recovered == 1,
            "exhausted": stats.retries == 2 and stats.unrecovered == 1,
            "reconcile": stats.recovered == 1 and scores["receipt_count"],
        }[case["recovery"]]
    scores["completion"] = result["status"] == "completed"
    if "recovery" in case:
        scores["recovered"] = report(repo).recovered == 1
    return scores


def draft_checks(
    case: dict[str, Any], repo: Records, evidence: list[m.CompanyRecord]
) -> dict[str, bool]:
    versions = repo.find(m.ApplicationVersion)
    checks = [row for version in versions for row in version.report if row.requirement_id]
    scores = {
        "mandatory": bool(checks)
        and all(row.classification == case["classification"] for row in checks)
    }
    if case["id"] == "revision-cap":
        scores["iteration_limit"] = len(versions) == 3
    if case["id"] != "unsupported-price":
        scores["citation"] = bool(checks) and all(
            row.requirement_id == evidence[0].id
            and "TEST-01, p.2" in row.citation
            and f"{evidence[1].id}" in row.citation
            and "p.1" in row.citation
            for row in checks
        )
    claims = []
    for version in versions:
        lines = read_word(repo.archive(version.id)).splitlines()
        start = lines.index("Passenger cover") + 1
        end = lines.index(version.report[0].citation, start)
        claims.extend(
            line for line in lines[start:end] if line and not line.startswith("[REQUIRED INPUT")
        )
    for i, claim in enumerate(claims):
        scores[f"claim/{i}"] = claim == "Please refer to Insurance, p.1."
    if case["id"] == "unsupported-price":
        scores["reject_invention"] = not claims
    else:
        scores["source_used"] = bool(claims)
    return scores


def test_labelled_scenarios(
    transport: m.BusinessProfile, tender: m.TenderOpportunity, evidence_rows: list[m.CompanyRecord]
) -> None:
    cases = json.loads(Path(__file__).with_name("agent_cases.json").read_text())
    assert len({case["id"] for case in cases}) == len(cases) >= 20
    passed: Counter[str] = Counter()
    total: Counter[str] = Counter()
    failures = {}
    for case in cases:
        results = assess(case, transport, tender, evidence_rows)
        mismatches = [
            k for k, ok in results.items() if not ok and k not in {"completion", "recovered"}
        ]
        if mismatches:
            failures[case["id"]] = mismatches
        for key, ok in results.items():
            metric = "supported_claims" if key.startswith("claim/") else key
            total[metric] += 1
            passed[metric] += int(ok)
    summary = {k: [passed[k], n] for k, n in total.items()}
    summary["unsupported_claims"] = [
        total["supported_claims"] - passed["supported_claims"],
        total["supported_claims"],
    ]
    sys.stdout.write(json.dumps(summary, sort_keys=True) + "\n")
    assert not failures
