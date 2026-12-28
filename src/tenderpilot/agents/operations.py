import json
from collections.abc import Callable
from hashlib import sha256
from typing import Any, NamedTuple
from uuid import UUID, uuid5

from langchain_core.tools import tool

from tenderpilot.agents.contracts import Assessment, Reasoning, State
from tenderpilot.application.documents import expiry
from tenderpilot.application.repositories import WorkflowRecords
from tenderpilot.domain import models as m


class PolicyError(Exception):
    """A requested transition has no valid authority or evidence."""


def require(condition: object) -> None:
    if not condition:
        raise PolicyError


def identifier(state: State, key: str) -> UUID:
    return uuid5(UUID(state["workflow_id"]), key)


def profile(repo: WorkflowRecords, state: State) -> m.BusinessProfile:
    company = repo.get(m.BusinessProfile, UUID(state["business_id"]))
    if not company:
        raise PolicyError
    return company


class ExistingApplicationError(PolicyError):
    """Continue the existing application instead of creating another one."""


def occupied_tenders(repo: WorkflowRecords) -> set[UUID]:
    return {
        a.opportunity_id
        for a in repo.find(m.TenderApplication)
        if a.status != m.ApplicationStatus.WITHDRAWN
    }


def require_available(repo: WorkflowRecords, tender_id: UUID) -> None:
    applications = repo.find(m.TenderApplication, opportunity_id=str(tender_id))
    if any(app.status != m.ApplicationStatus.WITHDRAWN for app in applications):
        raise ExistingApplicationError


def discover(repo: WorkflowRecords) -> list[str]:
    @tool
    def open_opportunities() -> list[str]:
        """List open opportunities in the current business catalogue."""
        tenders = repo.find(m.TenderOpportunity, status=m.OpportunityStatus.OPEN)
        occupied = occupied_tenders(repo)
        return [str(t.id) for t in tenders if t.id not in occupied and t.closes_at > m.now()]

    return open_opportunities.invoke({})


def inventory(repo: WorkflowRecords, categories: list[str]) -> list[str]:
    @tool
    def missing_categories(required: list[m.Category]) -> list[str]:
        """Compare the requested inventory against current, readable evidence."""
        available = {
            d.category
            for d in repo.find(m.SupportingDocument)
            if not d.superseded
            and d.processing != m.Processing.REVIEW
            and d.status not in {m.DocumentStatus.REJECTED, m.DocumentStatus.EXPIRED}
            and expiry(d) != "expired"
        }
        return [c.value for c in required if c not in available]

    return missing_categories.invoke({"required": categories})


class Evidence(NamedTuple):
    tender: m.TenderOpportunity
    requirements: list[m.TenderRequirement]
    verified: dict[str, list[str]]
    missing: list[str]
    disqualified: bool


def active(repo: WorkflowRecords, key: str) -> list[m.EligibilityAssessment]:
    return [
        row for row in repo.find(m.EligibilityAssessment, requirement_id=key) if not row.superseded
    ]


def conflict(rows: list[m.EligibilityAssessment]) -> bool:
    return {m.Eligibility.ELIGIBLE, m.Eligibility.INELIGIBLE} <= {r.status for r in rows}


def evidence(repo: WorkflowRecords, target: str) -> Evidence:
    rows = repo.find(m.TenderOpportunity, id=target)
    require(rows)
    tender = rows[0]
    requirements = repo.find(m.TenderRequirement, opportunity_id=target)
    missing = []
    verified = {}
    disqualified = False
    if not requirements:
        missing.append("requirements_unknown")
    for requirement in requirements:
        key = str(requirement.id)

        assessments = active(repo, key)
        if conflict(assessments):
            if requirement.mandatory is not False:
                missing.append(key)
            continue
        latest = max(assessments, key=lambda item: item.updated_at, default=None)
        if latest and latest.status == m.Eligibility.INELIGIBLE and requirement.mandatory is True:
            disqualified = True
        if (
            not latest
            or latest.status != m.Eligibility.ELIGIBLE
            or not latest.document_id
            or requirement.mandatory is None
        ):
            if requirement.mandatory is not False:
                missing.append(key)
            continue
        docs = repo.find(m.SupportingDocument, id=str(latest.document_id))
        if (
            not docs
            or docs[0].status != m.DocumentStatus.VERIFIED
            or docs[0].superseded
            or expiry(docs[0]) == "expired"
            or docs[0].processing == m.Processing.REVIEW
            or latest.updated_at < max(requirement.updated_at, docs[0].updated_at)
        ):
            if requirement.mandatory is not False:
                missing.append(key)
            continue
        doc = docs[0]
        verified[key] = [
            str(latest.id),
            str(latest.version),
            str(doc.id),
            str(doc.version),
            doc.sha256 or "",
        ]
    return Evidence(tender, requirements, verified, missing, disqualified)


def evaluate(repo: WorkflowRecords, state: State, brain: Reasoning) -> Assessment:
    tender, requirements, verified, missing, disqualified = evidence(repo, state["candidate"])
    company = profile(repo, state)
    fit = brain.evaluate(
        {
            "objective": state["objective"],
            "industry": company.capability.industry,
            "services": company.capability.services,
            "products": company.capability.products,
            "title": tender.title,
            "province": tender.province,
            "requirements": [r.description for r in requirements],
        }
    )
    closed = tender.status != m.OpportunityStatus.OPEN or tender.closes_at <= m.now()
    return Assessment(
        fit=fit.fit,
        eligibility="closed"
        if closed
        else "ineligible"
        if disqualified
        else "review"
        if missing
        else "eligible",
        shortlisted=False,
        references=[row[0] for row in verified.values()],
        missing=missing,
    )


def source_digest(repo: WorkflowRecords, company: m.BusinessProfile, facts: Evidence) -> str:
    docs = {doc_id for req in facts.requirements for doc_id in req.supporting_document_ids}
    docs.update(req.signed_form_id for req in facts.requirements if req.signed_form_id)
    revisions = []
    for key in sorted(docs):
        doc = repo.get(m.SupportingDocument, key)
        revisions.append((str(key), doc.version if doc else None, expiry(doc) if doc else None))
    content = [
        str(company.id),
        company.version,
        str(facts.tender.id),
        facts.tender.version,
        [(str(r.id), r.version) for r in facts.requirements],
        facts.verified,
        revisions,
    ]
    return sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


def validate_submission(repo: WorkflowRecords, state: State, app: m.TenderApplication) -> None:
    require(
        app.version == state["application_revision"]
        and str(app.latest_version_id) == state["version_id"]
        and app.package_version == state["application_version"]
        and app.package_digest == state["digest"]
    )
    if not app.latest_version_id:
        raise PolicyError
    version = repo.get(m.ApplicationVersion, app.latest_version_id)
    if not version or not version.ready:
        raise PolicyError
    require(version.application_id == app.id and version.revision == app.package_version)
    require(
        version.archive_digest == app.package_digest == sha256(repo.archive(version.id)).hexdigest()
    )
    facts = evidence(repo, state["target"])
    require(not facts.missing and not facts.disqualified and facts.tender.id == app.opportunity_id)
    required = {r.id for r in facts.requirements if r.mandatory}
    supported = {
        item.requirement_id
        for item in version.report
        if item.classification == "mandatory" and item.status == "supported"
    }
    require(
        required <= supported
        and required <= set(app.manifest)
        and all(
            item.classification == "optional" or item.status == "supported"
            for item in version.report
        )
    )
    require(facts.tender.status == m.OpportunityStatus.OPEN and facts.tender.closes_at > m.now())
    company = profile(repo, state)
    require(
        not company.unverified_fields
        and source_digest(repo, company, facts) == version.source_digest
    )


def decision(repo: WorkflowRecords, state: State, reply: dict[str, str]) -> dict[str, Any]:
    request = repo.get(m.ApprovalRequest, UUID(state["pending_approvals"][0]))
    if not request or request.status != m.Decision.PENDING:
        raise PolicyError
    require(
        str(request.id) == reply["request_id"]
        and request.package_digest == reply["digest"] == state["digest"]
    )
    accepted = reply["decision"] == "approve"
    key = identifier(state, f"decision:{state['version_id']}")
    previous = repo.get(m.ApprovalRequest, key)
    if not previous:
        repo.add(
            request.model_copy(
                update={
                    "id": key,
                    "decided_by": UUID(reply["actor"]),
                    "decided_at": m.now(),
                    "updated_at": m.now(),
                    "status": m.Decision.APPROVED if accepted else m.Decision.REJECTED,
                }
            )
        )
    else:
        require(
            (previous.status == m.Decision.APPROVED) == accepted
            and str(previous.decided_by) == reply["actor"]
        )
    if not accepted:
        app = repo.get(m.TenderApplication, request.application_id)
        if app and app.status == m.ApplicationStatus.AWAITING_APPROVAL:
            repo.update(app.model_copy(update={"status": m.ApplicationStatus.WITHDRAWN}))
    return {
        "pending_approvals": [],
        "approved": str(key) if accepted else "",
        "status": "running" if accepted else "cancelled",
    }


def receipt_key(state: State) -> UUID:
    return identifier(state, f"simulation:{state['version_id']}:{state['digest']}")


def simulate(
    repo: WorkflowRecords, state: State, authorize: Callable[[UUID, UUID], bool]
) -> dict[str, Any]:
    require(state["simulate"] and state["goal"] == "simulate")
    approval = repo.get(m.ApprovalRequest, identifier(state, f"decision:{state['version_id']}"))
    app = repo.get(m.TenderApplication, identifier(state, "application"))
    if not approval or not app:
        raise PolicyError
    require(
        approval.context
        and approval.context.reason == "submission_approval"
        and approval.context.workflow_id == UUID(state["workflow_id"])
        and approval.context.version_id == app.latest_version_id
        and approval.context.application_revision == app.version
        and state["reviewed"] == state["version_id"]
        and approval.status == m.Decision.APPROVED
        and approval.decided_by
        and authorize(app.business_id, approval.decided_by)
        and str(approval.id) == state["approved"]
    )
    require(approval.application_id == app.id and app.package_version == approval.package_version)
    require(app.package_digest == approval.package_digest == state["digest"])
    receipt_id = receipt_key(state)
    if not repo.get(m.SubmissionRecord, receipt_id):
        require(app.status == m.ApplicationStatus.AWAITING_APPROVAL)
        validate_submission(repo, state, app)
        repo.add(
            m.SubmissionRecord(
                id=receipt_id,
                business_id=app.business_id,
                approval_id=approval.id,
                application_id=app.id,
                package_version=app.package_version,
                package_digest=approval.package_digest,
                simulated_receipt=f"SIM-{receipt_id}",
            )
        )
        repo.update(app.model_copy(update={"status": m.ApplicationStatus.SIMULATED}))
    return {"submissions": [str(receipt_id)]}


def monitor(repo: WorkflowRecords, state: State) -> dict[str, Any]:
    rows = repo.find(m.TenderResponse, submission_id=state["submissions"][0])
    latest = max(rows, key=lambda r: r.created_at, default=None)
    return {
        "responses": [str(row.id) for row in rows],
        "next_steps": list(latest.next_steps)
        if latest and latest.next_steps
        else ["Check simulated response notifications"],
    }
