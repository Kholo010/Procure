"""Company-scoped evidence review for an interrupted application."""

from dataclasses import dataclass, field
from uuid import UUID, uuid5

from tenderpilot import bootstrap as b
from tenderpilot.agents import operations as ops
from tenderpilot.agents.drafting import Material, usable
from tenderpilot.application.profiles import save_profile
from tenderpilot.domain import models as m
from tenderpilot.infrastructure.workflows import PreparationRepository

PROFILE_FIELDS = {
    "csd_number",
    "cidb_number",
    "cidb_grading",
    "website",
    "trading_name",
    "services",
    "products",
    "resources_and_capacity",
    "previous_projects",
    "certifications",
    "licences",
    "insurance",
    "registration_number",
    "registered_name",
    "address",
    "email",
    "telephone",
    "contact_person",
}


@dataclass
class Evidence:
    requirement: m.TenderRequirement
    linked: list[m.SupportingDocument]
    candidates: dict[UUID, m.SupportingDocument]
    assessments: list[m.EligibilityAssessment]
    needs_assessment: bool


@dataclass
class Review:
    profile: m.BusinessProfile
    fields: dict[str, str]
    evidence: list[Evidence]
    report: tuple[m.ValidationItem, ...]


@dataclass
class Citation:
    document_id: UUID
    locator: str
    explanation: str


@dataclass
class Changes:
    profile_version: int | None = None
    fields: dict[str, str] = field(default_factory=dict)
    citations: dict[UUID, Citation] = field(default_factory=dict)
    uploads: list[tuple[str, bytes]] = field(default_factory=list, repr=False)
    confirmed: bool = False
    incomplete: bool = False


def evidence_for(
    repo: PreparationRepository,
    req: m.TenderRequirement,
    docs: dict[UUID, m.SupportingDocument],
    missing: list[str],
) -> Evidence:
    assessments = ops.active(repo, str(req.id))
    linked = {
        *req.supporting_document_ids,
        req.signed_form_id,
        *(a.document_id for a in assessments),
    }
    categories = Material(req).categories
    needs = str(req.id) in missing
    allowed = (
        needs
        and req.mandatory is not None
        and not any(a.status == m.Eligibility.INELIGIBLE for a in assessments)
    )
    candidates = {
        d.id: d
        for d in docs.values()
        if allowed and usable(d) and d.sha256 and (not categories or d.category in categories)
    }
    return Evidence(
        req, [d for d in docs.values() if d.id in linked], candidates, assessments, needs
    )


def review(repo: PreparationRepository, request: m.HumanRequest) -> Review:
    ctx = request.context
    company = repo.get(m.BusinessProfile, repo.business_id)
    if not company or not ctx.tender_id:
        raise LookupError
    facts = ops.evidence(repo, str(ctx.tender_id))
    docs = {d.id: d for d in repo.find(m.SupportingDocument)}
    version = repo.get(m.ApplicationVersion, ctx.version_id) if ctx.version_id else None
    fields = {}
    for name in sorted(PROFILE_FIELDS):
        value = getattr(company, name, getattr(company.capability, name, None))
        if name in company.unverified_fields or (
            not value and any(name in r.required_fields for r in facts.requirements)
        ):
            fields[name] = "\n".join(value) if isinstance(value, tuple) else str(value or "")
    return Review(
        company,
        fields,
        [evidence_for(repo, r, docs, facts.missing) for r in facts.requirements],
        version.report if version else (),
    )


def update_profile(repo: PreparationRepository, current: Review, changes: Changes) -> UUID:
    company = current.profile
    ops.require(
        changes.profile_version == company.version
        and changes.fields.keys() <= current.fields.keys()
    )
    profile = {}
    capability = {}
    for name, text in changes.fields.items():
        ops.require(text.strip())
        dest = profile if name in m.BusinessProfile.model_fields else capability
        old = getattr(company, name, getattr(company.capability, name, None))
        dest[name] = (
            tuple(x.strip() for x in text.splitlines() if x.strip())
            if isinstance(old, tuple)
            else text.strip()
        )
    profile["unverified_fields"] = tuple(
        k for k in company.unverified_fields if k not in changes.fields
    )
    profile["capability"] = capability
    return save_profile(repo, repo.business_id, company, profile).id


def save(repo: PreparationRepository, request: m.HumanRequest, changes: Changes) -> list[UUID]:
    ops.require(not changes.incomplete)
    current = review(repo, request)
    ids = []
    ops.require(changes.confirmed or not (changes.fields or changes.citations))
    if changes.fields:
        ids.append(update_profile(repo, current, changes))
    requirements = {e.requirement.id: e for e in current.evidence}
    for key, citation in changes.citations.items():
        item = requirements.get(key)
        if not item or citation.document_id not in item.candidates:
            raise ops.PolicyError
        assessment = m.EligibilityAssessment(
            id=uuid5(request.id, str(key)),
            business_id=repo.business_id,
            requirement_id=key,
            document_id=citation.document_id,
            evidence_locator=citation.locator,
            rationale=citation.explanation,
            status=m.Eligibility.ELIGIBLE,
        )
        repo.add(assessment)
        ids.append(assessment.id)
    if changes.uploads:
        with b.document_library(repo.connection) as library:
            ops.require(library.store.business_id == repo.business_id)
            existing = {
                d.name.casefold(): d for d in library.store.list_documents() if not d.superseded
            }
            for name, raw in changes.uploads:
                if name.strip().casefold() in existing:
                    raise ValueError
                doc, _ = library.upload(name, raw)
                ops.require(not doc.superseded)
                existing[doc.name.casefold()] = doc
                ids.append(doc.id)
    return ids
