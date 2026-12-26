from typing import Any
from uuid import UUID

from tenderpilot.agents import operations as ops
from tenderpilot.agents.contracts import State
from tenderpilot.application.repositories import WorkflowRecords
from tenderpilot.domain import models as m

ACTIONS = {
    "ambiguous_eligibility": "Clarify the requirement with the issuer and update the assessment.",
    "conflicting_sources": "Resolve conflicting assessments and mark obsolete records superseded.",
    "missing_document": "Attach the mandatory verified supporting document.",
    "missing_pricing": "Supply a verified pricing schedule.",
    "unverified_information": "Correct the business information and verify its evidence.",
    "extraction_failure": "Inspect the original and re-index or replace the unreadable document.",
    "application_review": "Review the draft, report and citations for this version.",
    "submission_approval": "Authorise one simulated submission of this exact archive.",
    "tool_failure": "Investigate the recorded failure before retrying the operation.",
    "deadline": "Check the closing deadline with the issuer.",
}


def requirement_context(
    repo: WorkflowRecords, req: m.TenderRequirement, *, missing: bool, verified: bool
) -> tuple[set[str], set[UUID]]:
    rows = ops.active(repo, str(req.id))
    docs = {row.document_id for row in rows if row.document_id}
    docs.update(req.supporting_document_ids)
    if req.signed_form_id:
        docs.add(req.signed_form_id)
    refs = {req.id, *docs, *(row.id for row in rows)}
    reasons: set[str] = set()
    if missing:
        if ops.conflict(rows):
            reasons.add("conflicting_sources")
        if req.mandatory is None:
            reasons.add("ambiguous_eligibility")
        if any(
            (doc := repo.get(m.SupportingDocument, key)) and doc.processing == m.Processing.REVIEW
            for key in docs
        ):
            reasons.add("extraction_failure")
        if not docs and req.mandatory:
            reasons.add("missing_document")
        if not reasons and not verified:
            reasons.add("unverified_information")
    return reasons, refs


def evidence_context(repo: WorkflowRecords, state: State) -> tuple[set[str], set[UUID]]:
    reasons = set(state.get("blockers", []))
    refs = {UUID(state["business_id"])}
    if state.get("version_id"):
        refs.add(UUID(state["version_id"]))
    if "deadline" in state["missing"]:
        reasons.add("deadline")
    if state["task"] == "failure":
        refs.add(UUID(state["workflow_id"]))
        return reasons, refs
    if state["target"]:
        refs.add(UUID(state["target"]))
        facts = ops.evidence(repo, state["target"])
        for req in facts.requirements:
            issues, links = requirement_context(
                repo,
                req,
                missing=str(req.id) in state["missing"],
                verified=str(req.id) in facts.verified,
            )
            reasons.update(issues)
            refs.update(links)
    return reasons, refs


def context(repo: WorkflowRecords, state: State) -> m.ReviewContext:
    reasons, refs = evidence_context(repo, state)
    choices: tuple[m.HumanDecision, ...] = ("retry", "provide_information", "revise", "cancel")
    if state["task"] in {"review", "approval"}:
        reasons = {"application_review" if state["task"] == "review" else "submission_approval"}
        choices = ("approve", "reject", "revise", "provide_information", "cancel")
    elif state["task"] == "failure":
        reasons = {"tool_failure"}
        choices = ("retry", "cancel")
    elif not reasons:
        reasons.add("unverified_information" if state.get("drafts") else "ambiguous_eligibility")
    return m.ReviewContext(
        workflow_id=UUID(state["workflow_id"]),
        tender_id=UUID(state["target"]) if state["target"] else None,
        reason=",".join(sorted(reasons)),
        required_action=" ".join(ACTIONS[k] for k in sorted(reasons)),
        supporting_evidence=tuple(sorted(refs)),
        available_decisions=choices,
        application_version=state.get("application_version", 0),
        application_revision=state.get("application_revision", 0),
        version_id=UUID(state["version_id"]) if state.get("version_id") else None,
        digest=state["digest"],
    )


def issue(repo: WorkflowRecords, state: State) -> dict[str, Any]:
    key = ops.identifier(state, f"human:{state['steps']}:{state['task']}")
    row = repo.get(m.HumanRequest, key)
    if not row:
        row = m.HumanRequest(
            id=key, business_id=UUID(state["business_id"]), context=context(repo, state)
        )
        repo.add(row)
        if state["task"] == "approval":
            ops.require(state["reviewed"] == state["version_id"] and state["simulate"])
            repo.add(
                m.ApprovalRequest(
                    id=ops.identifier(state, f"approval:{key}"),
                    business_id=row.business_id,
                    application_id=UUID(state["drafts"][0]),
                    package_version=row.context.application_version,
                    package_digest=row.context.digest,
                    context=row.context,
                )
            )
    request = ops.identifier(state, f"approval:{key}") if state["task"] == "approval" else key
    prompt = {
        **row.context.model_dump(mode="json"),
        "request_id": str(request),
        "human_id": str(key),
        "task": state["task"],
        "missing": state["missing"],
        "drafts": state["drafts"],
    }
    return {"prompt": prompt, "pending_approvals": [str(request)]}


def validate_reply(repo: WorkflowRecords, state: State, reply: dict[str, Any]) -> m.HumanRequest:
    row = repo.get(m.HumanRequest, UUID(state["prompt"]["human_id"]))
    if not row:
        raise ops.PolicyError
    ops.require(
        row.context.workflow_id == UUID(state["workflow_id"])
        and reply["decision"] in row.context.available_decisions
    )
    if reply["decision"] == "approve":
        ops.require(
            state["task"] in {"review", "approval"}
            and str(row.context.version_id) == state["version_id"]
        )
    if state["task"] in {"review", "approval"} or reply.get("request_id"):
        ops.require(
            reply["request_id"] == state["prompt"]["request_id"]
            and reply["digest"] == row.context.digest
        )
    ids = tuple(UUID(key) for key in reply["information_ids"])
    ops.require(bool(ids) == (reply["decision"] == "provide_information"))
    if ids:
        requirements = repo.find(m.TenderRequirement, opportunity_id=state["target"])
        valid = {row.business_id, *(r.id for r in requirements)}
        valid.update(
            a.id
            for req in requirements
            for a in repo.find(m.EligibilityAssessment, requirement_id=str(req.id))
        )
        ops.require(all(key in valid or repo.get(m.SupportingDocument, key) for key in ids))
    if row.decision:
        ops.require(
            row.decision == reply["decision"]
            and str(row.actor) == reply["actor"]
            and row.information_ids == ids
        )
    return row


def record_reply(
    repo: WorkflowRecords, state: State, reply: dict[str, Any]
) -> m.TenderApplication | None:
    row = validate_reply(repo, state, reply)
    decision = reply["decision"]
    app = repo.get(m.TenderApplication, ops.identifier(state, "application"))
    if decision == "approve":
        if not app:
            raise ops.PolicyError
        ops.validate_submission(repo, state, app)
    if not row.decision:
        repo.update(
            row.model_copy(
                update={
                    "decision": decision,
                    "actor": UUID(reply["actor"]),
                    "information_ids": tuple(map(UUID, reply["information_ids"])),
                }
            )
        )
    return app


def respond(repo: WorkflowRecords, state: State, reply: dict[str, Any]) -> dict[str, Any]:
    app = record_reply(repo, state, reply)
    decision = reply["decision"]
    result: dict[str, Any] = {
        "pending_approvals": [],
        "prompt": {},
        "status": "running",
        "blockers": [],
    }
    if decision in {"cancel", "reject"}:
        if state["task"] == "approval" and decision == "reject":
            return {**result, **ops.decision(repo, state, reply)}
        if app and app.status not in {m.ApplicationStatus.WITHDRAWN, m.ApplicationStatus.SIMULATED}:
            repo.update(app.model_copy(update={"status": m.ApplicationStatus.WITHDRAWN}))
        return {**result, "status": "cancelled", "approved": "", "reviewed": ""}
    if decision == "approve":
        if state["task"] == "approval":
            return {**result, **ops.decision(repo, state, reply)}
        return {**result, "reviewed": state["version_id"]}
    if state["task"] == "failure":
        return result
    if app and app.status == m.ApplicationStatus.AWAITING_APPROVAL:
        repo.update(app.model_copy(update={"status": m.ApplicationStatus.DRAFT}))
    return {
        **result,
        "recheck": True,
        "missing": [],
        "selected": [],
        "drafts": [],
        "ready": False,
        "approved": "",
        "reviewed": "",
    }
