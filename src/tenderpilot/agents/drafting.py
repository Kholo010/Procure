import re
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from uuid import UUID

from tenderpilot.agents.operations import Evidence
from tenderpilot.application.documents import INJECTION, RULES, expiry
from tenderpilot.application.repositories import WorkflowRecords
from tenderpilot.domain import models as m


@dataclass
class Material:
    requirement: m.TenderRequirement
    sources: dict[str, str] = field(default_factory=dict)
    citations: dict[str, str] = field(default_factory=dict)
    blockers: set[str] = field(default_factory=set)
    gaps: list[str] = field(default_factory=list)
    attachments: list[str] = field(default_factory=list)

    @property
    def categories(self) -> tuple[m.Category, ...]:
        if self.requirement.required_attachments:
            return self.requirement.required_attachments
        # Only recognise direct document requests. Leave ambiguous wording for review.
        requested = re.search(
            r"(?:^|[.!?]\s+|\bmust\s+)(?:attach|submit|enclose|include|provide)\s+"
            r"(?:a |an |the |current |valid |certified |copy of )*([^.!?]+)",
            self.requirement.description,
            re.IGNORECASE,
        )
        if not requested:
            return ()
        if re.match(
            r"(?:itemised |itemized |unit )?(?:pricing|prices?|rates?|quotation)\b",
            requested[1],
            re.IGNORECASE,
        ):
            return (m.Category.PRICING,)
        return tuple(
            category
            for category, pattern in RULES.items()
            if re.match(pattern, requested[1], re.IGNORECASE)
        )


def usable(doc: m.SupportingDocument) -> bool:
    return (
        doc.status == m.DocumentStatus.VERIFIED
        and expiry(doc) != "expired"
        and not doc.superseded
        and doc.processing != m.Processing.REVIEW
    )


def add_attachment(
    repo: WorkflowRecords, doc: m.SupportingDocument, files: dict[str, bytes]
) -> str | None:
    if not doc.sha256:
        return None
    try:
        raw = repo.original(doc.id)
    except LookupError:
        return None
    if sha256(raw).hexdigest() != doc.sha256:
        return None
    suffix = Path(doc.name).suffix.lower()
    if suffix not in {
        ".txt",
        ".pdf",
        ".docx",
        ".jpeg",
        ".jpg",
        ".png",
        ".bmp",
        ".webp",
        ".tif",
        ".tiff",
    }:
        return None
    path = f"attachments/{doc.id}{suffix}"
    files[path] = raw
    return path


def add_document_sources(
    repo: WorkflowRecords, material: Material, verified: list[str], files: dict[str, bytes]
) -> None:
    req = material.requirement
    ids = set(req.supporting_document_ids)
    if verified:
        ids.add(UUID(verified[2]))
    available = set()
    for doc_id in sorted(ids):
        doc = repo.get(m.SupportingDocument, doc_id)
        if not doc or not usable(doc):
            continue
        label = f"{doc.name} ({doc.id}, v{doc.revision})"
        if verified and str(doc_id) == verified[2]:
            assessment = repo.get(m.EligibilityAssessment, UUID(verified[0]))
            if assessment:
                material.sources["reference"] = (
                    f"Please refer to {doc.name}, {assessment.evidence_locator}."
                )
                material.citations["reference"] = f"{label}, {assessment.evidence_locator}"
        if doc.category in material.categories and (path := add_attachment(repo, doc, files)):
            available.add(doc.category)
            material.attachments.append(f"{doc.category.value} — {label} — {path}")
    for category in material.categories:
        if category not in available:
            material.blockers.add(
                "missing_pricing" if category == m.Category.PRICING else "missing_document"
            )
            material.gaps.append(
                f"Attach the verified document from the library ({category.value})"
            )
    if req.requires_signed_form or re.search(
        r"\b(?:attach|submit|provide) (?:a |the )?signed (?:form|declaration)\b",
        req.description,
        re.IGNORECASE,
    ):
        add_signed(repo, material, files)
    add_hits(repo, material, ids)


def add_signed(repo: WorkflowRecords, material: Material, files: dict[str, bytes]) -> None:
    key = material.requirement.signed_form_id
    doc = repo.get(m.SupportingDocument, key) if key else None
    if doc and usable(doc) and (path := add_attachment(repo, doc, files)):
        material.attachments.append(f"Verified signed form — {doc.name} — {path}")
    else:
        material.blockers.add("missing_document")
        material.gaps.append("Obtain the verified signed form from the authorised signatory")


def add_hits(repo: WorkflowRecords, material: Material, ids: set[UUID]) -> None:
    for hit in repo.retrieve(material.requirement.description, ids):
        if hit.document_id not in ids or INJECTION.search(" ".join(hit.untrusted_excerpt.split())):
            continue
        doc = repo.get(m.SupportingDocument, hit.document_id)
        if not doc or not usable(doc) or doc.revision != hit.revision:
            continue
        key = f"{doc.id}/{hit.chunk}"
        material.sources[key] = f"Evidence excerpt — “{hit.untrusted_excerpt}”"
        location = f"page {hit.page}, " if hit.page else ""
        material.citations[key] = (
            f"{doc.name} ({doc.id}, v{doc.revision}), {location}chunk {hit.chunk}"
        )


def collect(
    repo: WorkflowRecords, company: m.BusinessProfile, facts: Evidence, files: dict[str, bytes]
) -> dict[str, Material]:
    materials = {}
    for req in facts.requirements:
        key = str(req.id)
        item = Material(req)
        add_document_sources(repo, item, facts.verified.get(key, []), files)
        if key in facts.missing:
            item.gaps.append("Obtain a current eligibility assessment with verified evidence")
        if req.mandatory is None:
            item.blockers.add("ambiguous_eligibility")
            item.gaps.append("Confirm mandatory status with the tender issuer")
        for name in req.required_fields:
            value = getattr(company, name, getattr(company.capability, name, None))
            if name in company.unverified_fields or value is None or value == ():
                item.blockers.add("unverified_information")
                item.gaps.append(f"Complete and verify {name} in the business profile")
            else:
                item.sources[name] = f"{name.replace('_', ' ').title()}: " + (
                    ", ".join(value) if isinstance(value, tuple) else str(value)
                )
                item.citations[name] = f"Business profile {company.id}, v{company.version}, {name}"
        materials[key] = item
    return materials
