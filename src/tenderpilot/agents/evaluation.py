"""Structured opportunity analysis. Only identifiers and offsets enter checkpoints."""

from typing import Any
from uuid import UUID

from tenderpilot.agents import operations as ops
from tenderpilot.agents.contracts import Assessment, Evaluation, Reasoning, State
from tenderpilot.application.documents import INJECTION, expiry
from tenderpilot.application.objectives import SearchConstraints, relevance
from tenderpilot.application.repositories import WorkflowRecords
from tenderpilot.domain import models as m


def capability_fields(company: m.BusinessProfile) -> dict[str, Any]:
    data = company.model_dump(
        mode="json",
        include={
            "insurance",
            "licences",
            "cidb_grading",
            "bbbee_level",
            "tax_status",
            "province",
            "vat_status",
            "unverified_fields",
        },
    )
    data.update(
        company.capability.model_dump(
            mode="json", exclude={"created_at", "updated_at", "version", "id"}
        )
    )
    return {k: v for k, v in data.items() if v}


def documents(repo: WorkflowRecords, facts: ops.Evidence) -> dict[str, Any]:
    docs = {
        doc.id: doc
        for doc in repo.find(m.SupportingDocument)
        if doc.business_id == facts.tender.business_id
        and doc.status == m.DocumentStatus.VERIFIED
        and not doc.superseded
        and doc.processing != m.Processing.REVIEW
        and expiry(doc) != "expired"
    }
    data: dict[str, Any] = {
        str(k): {"category": doc.category.value, "revision": doc.revision}
        for k, doc in docs.items()
    }
    if docs:
        for hit in repo.retrieve(facts.tender.title, set(docs))[:5]:
            if (
                hit.document_id in docs
                and hit.revision == docs[hit.document_id].revision
                and not INJECTION.search(" ".join(hit.untrusted_excerpt.split()))
            ):
                key = f"{hit.document_id}/v{hit.revision}/page/{hit.page}/chunk/{hit.chunk}"
                data[key] = hit.untrusted_excerpt[:900]
    return data


def notice(facts: ops.Evidence) -> dict[str, str]:
    t = facts.tender
    fields = {
        "title": t.title,
        "description": t.description,
        "eligibility_criteria": t.eligibility_criteria,
        "submission_instructions": t.submission_instructions,
    }
    fields.update({str(r.id): r.description for r in facts.requirements})
    for level, items in (
        ("mandatory", t.mandatory_requirements),
        ("optional", t.optional_requirements),
    ):
        fields.update({f"{level}/{i}": v for i, v in enumerate(items)})
    return {key: value[:6000] for key, value in fields.items() if value}


def analyse(  # noqa: PLR0913
    repo: WorkflowRecords,
    company: m.BusinessProfile,
    facts: ops.Evidence,
    brain: Reasoning,
    objective: str,
    *,
    extra: dict[str, str] | None = None,
) -> Evaluation:
    fields = capability_fields(company)
    sources = notice(facts) | (extra or {})
    evidence = documents(repo, facts)
    result = brain.evaluate(
        {
            "objective": objective,
            "profile": fields,
            "documents": evidence,
            "title": facts.tender.title,
            "industry": facts.tender.industry,
            "province": facts.tender.province,
            "notice": sources,
            "verified_requirements": {k: v[2] for k, v in facts.verified.items()},
        }
    )
    ops.require(
        set(result.capabilities) <= fields.keys() and set(result.citations) <= evidence.keys()
    )
    for row in result.criteria:
        ops.require(row.quote in sources.get(row.source, ""))
    return result


def outstanding(
    repo: WorkflowRecords, company: m.BusinessProfile, facts: ops.Evidence
) -> list[str]:
    missing = list(facts.missing)
    for req in facts.requirements:
        if req.mandatory is not True:
            continue
        for field in req.required_fields:
            value = getattr(company, field, getattr(company.capability, field, None))
            if not value or field in company.unverified_fields:
                missing.append(f"profile/{field}")
        ids = set(req.supporting_document_ids)
        if reference := facts.verified.get(str(req.id)):
            ids.add(UUID(reference[2]))
        available = {
            doc.category
            for key in ids
            if (doc := repo.get(m.SupportingDocument, key))
            and doc.status == m.DocumentStatus.VERIFIED
            and expiry(doc) != "expired"
            and doc.processing != m.Processing.REVIEW
            and not doc.superseded
        }
        missing.extend(
            f"attachment/{c.value}" for c in req.required_attachments if c not in available
        )
        if req.requires_signed_form and not req.signed_form_id:
            missing.append(f"signed_form/{req.id}")
    return list(dict.fromkeys(missing))


def evaluate(
    repo: WorkflowRecords, state: State, brain: Reasoning, *, extra: dict[str, str] | None = None
) -> Assessment:
    facts = ops.evidence(repo, state["candidate"])
    company = ops.profile(repo, state)
    t = facts.tender
    ops.require(company.id == t.business_id)
    closed = t.status != m.OpportunityStatus.OPEN or t.closes_at <= m.now()
    blockers = ["notice_closed"] if closed else []
    if facts.disqualified:
        blockers.extend(
            str(r.id)
            for r in facts.requirements
            if r.mandatory
            and any(a.status == m.Eligibility.INELIGIBLE for a in ops.active(repo, str(r.id)))
        )
    analysis = (
        Evaluation(fit="unsuitable")
        if blockers
        else analyse(repo, company, facts, brain, state["objective"], extra=extra)
    )
    sources = notice(facts) | (extra or {})
    known = {r.description: r.mandatory for r in facts.requirements}
    missing = outstanding(repo, company, facts)
    criteria = []
    for row in analysis.criteria:
        start = sources[row.source].index(row.quote)
        mandatory = known.get(row.quote, row.mandatory)
        criteria.append(
            {
                "source": row.source,
                "start": start,
                "end": start + len(row.quote),
                "mandatory": mandatory,
                "concern": row.concern,
            }
        )
        if mandatory is not False and (row.quote not in known or row.concern != "none"):
            missing.append(f"review/{row.source}/{start}")
    if blockers:
        status = "ineligible"
        reason = "Notice closed or inactive." if closed else "Mandatory assessment failed."
    elif analysis.fit == "uncertain" or (
        "requirements_unknown" in missing
        and not (analysis.criteria or t.eligibility_criteria or t.mandatory_requirements)
    ):
        status = "insufficient_information"
        reason = "Confirm the requirements and business fit before proceeding."
    elif missing:
        status = "potentially_eligible"
        reason = f"Review {len(missing)} outstanding evidence or requirement checks."
    else:
        status = "eligible"
        reason = "Recorded mandatory checks are supported."
    citations = [f"notice/{t.id}/v{t.version}", *analysis.citations]
    citations.extend(
        f"profile/{company.id}/v{company.version}/{field}" for field in analysis.capabilities
    )
    citations.extend(f"requirement/{r.id}" for r in facts.requirements)
    citations.extend(f"{v[2]}/v{v[3]}/assessment/{v[0]}" for v in facts.verified.values())
    matched = ", ".join(field.replace("_", " ") for field in analysis.capabilities[:3])
    if matched:
        reason += f" Relevant profile fields: {matched}."
    return Assessment(
        fit=analysis.fit,
        eligibility=status,
        shortlisted=False,
        missing=missing,
        relevance=analysis.relevance,
        capabilities=analysis.capabilities,
        criteria=criteria,
        references=[row[0] for row in facts.verified.values()],
        citations=citations,
        blockers=blockers,
        summary=f"{reason} Capability fit: {analysis.fit}.",
    )


def still_eligible(repo: WorkflowRecords, state: State, key: str) -> bool:
    company = ops.profile(repo, state)
    facts = ops.evidence(repo, key)
    now = m.now()
    constraints = SearchConstraints.model_validate(state["constraints"])
    return (
        facts.tender.status == m.OpportunityStatus.OPEN
        and facts.tender.closes_at > now
        and constraints.matches(facts.tender, now)
        and not facts.disqualified
        and not outstanding(repo, company, facts)
        and not company.unverified_fields
        and f"notice/{key}/v{facts.tender.version}" in state["assessments"][key]["citations"]
    )


def rank(repo: WorkflowRecords, state: State) -> dict[str, Any]:
    company = ops.profile(repo, state)
    occupied = ops.occupied_tenders(repo)
    ranked = []
    for key in state["discovered"]:
        assessment = state["assessments"][key]
        if (
            assessment["eligibility"] != "eligible"
            or assessment["fit"] != "suitable"
            or UUID(key) in occupied
            or not still_eligible(repo, state, key)
        ):
            continue
        tender = repo.get(m.TenderOpportunity, UUID(key))
        if tender:
            score = assessment["relevance"]
            if score is None:
                score = relevance(company, tender)
            ranked.append(
                (-(score if score is not None else -1), tender.closes_at, tender.reference, key)
            )
    count = len(state["discovered"])
    scope = f"Evaluated {count} of {state['candidate_count']} matching opportunities."
    if not ranked:
        reason = f"{scope} No eligible, suitable tender was available. No draft created."
        return {"selected": [], "target": "", "selection_reason": reason, "next_steps": [reason]}
    negative, _, reference, key = min(ranked)
    score_label = f"{-negative}% relevance" if negative <= 0 else "unscored"
    reason = (
        f"{scope} Selected {reference} from {len(ranked)} eligible matches "
        f"({score_label}). Mandatory evidence supported. Ties favour earlier closing dates."
    )
    return {"selected": [key], "target": key, "missing": [], "selection_reason": reason}
