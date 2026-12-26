"""Editable, in-memory draft documents. All paths inside the archive are generated."""

import json
from dataclasses import dataclass
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile
from zoneinfo import ZoneInfo

from docx import Document
from docx.document import Document as WordDocument
from docx.shared import Cm, Pt, RGBColor

from tenderpilot.domain import models as m


@dataclass
class Contents:
    company: m.BusinessProfile
    tender: m.TenderOpportunity
    revision: int
    responses: dict[str, str]
    attachments: dict[str, bytes]


def page(data: Contents, title: str) -> WordDocument:
    doc = Document()
    section = doc.sections[0]
    section.page_width = Cm(21)
    section.page_height = Cm(29.7)
    section.left_margin = section.right_margin = Cm(2.3)
    section.header.paragraphs[0].text = f"TENDERPILOT AI     /     DRAFT   {data.revision:02d}"
    section.footer.paragraphs[0].text = f"{data.tender.reference}     •     For review only"
    doc.core_properties.title = title
    doc.core_properties.author = "TenderPilot AI"
    heading = doc.add_heading(title, 0)
    heading.runs[0].font.color.rgb = RGBColor.from_string("15565B")
    heading.runs[0].font.size = Pt(24)
    doc.add_paragraph(f"{data.tender.reference}   |   {data.tender.title}", style="Subtitle")
    return doc


def cover(data: Contents) -> WordDocument:
    doc = page(data, "Cover letter")
    company = data.company
    doc.add_paragraph(
        f"{company.registered_name}\n{company.address}\n{company.registration_number}"
    )
    doc.add_paragraph(f"To the procurement team at {data.tender.issuer}")
    doc.add_paragraph(
        f"Please consider {company.registered_name} for {data.tender.title}. "
        f"Our business operates in {company.capability.industry}. The accompanying capability "
        "statement and responses describe our experience and cite the supporting records."
    )
    doc.add_paragraph(
        f"For clarification, please contact {company.contact_person} at "
        f"{company.email} or {company.telephone}."
    )
    doc.add_paragraph("Yours faithfully,")
    doc.add_paragraph(company.registered_name)
    doc.add_paragraph(
        "Unsigned draft. Only an authorised representative may sign.", style="Caption"
    )
    return doc


def capability(data: Contents) -> WordDocument:
    doc = page(data, "Capability statement")
    company = data.company
    cap = company.capability
    doc.add_heading(company.registered_name, 1)
    doc.add_paragraph(cap.industry)
    for label, values in [
        ("Services", cap.services),
        ("Products", cap.products),
        ("Areas served", cap.areas_serviced),
        (
            "Resources and capacity",
            [cap.resources_and_capacity] if cap.resources_and_capacity else [],
        ),
        ("Previous projects", cap.previous_projects),
        ("Reported certifications", cap.certifications),
    ]:
        if values:
            doc.add_heading(label, 2)
            for value in values:
                doc.add_paragraph(value, style="List Bullet")
    doc.add_paragraph(
        f"Source: self-reported business profile {company.id}, version {company.version}.",
        style="Caption",
    )
    return doc


def response_document(data: Contents, report: list[m.ValidationItem]) -> WordDocument:
    doc = page(data, "Requirement responses")
    for item in report:
        if not item.requirement_id:
            continue
        doc.add_heading(item.requirement, 2)
        doc.add_paragraph(data.responses[str(item.requirement_id)])
        doc.add_paragraph(item.citation, style="Caption")
    return doc


def checklist(data: Contents, report: list[m.ValidationItem]) -> WordDocument:
    doc = page(data, "Preparation checklist")
    deadline = data.tender.closes_at.astimezone(ZoneInfo("Africa/Johannesburg"))
    doc.add_paragraph(f"Closing date   {deadline:%d %B %Y, %H:%M SAST}")
    for name in [
        "Cover letter",
        "Capability statement",
        "Requirement responses",
        "Validation report",
        *data.attachments,
    ]:
        doc.add_paragraph(f"☑  {name}")
    for item in report:
        doc.add_heading(f"{item.classification.title()}  /  {item.requirement}", 2)
        doc.add_paragraph(f"{'☑' if item.status == 'supported' else '☐'}  {item.status.title()}")
        for source in item.supporting_evidence:
            doc.add_paragraph(source, style="List Bullet")
        if item.deficiency:
            doc.add_paragraph(item.deficiency)
            doc.add_paragraph(item.corrective_action)
        doc.add_paragraph(item.citation, style="Caption")
    return doc


def render(data: Contents, report: list[m.ValidationItem]) -> bytes:
    documents = {
        "01-cover-letter.docx": cover(data),
        "02-capabilities.docx": capability(data),
        "03-responses.docx": response_document(data, report),
        "04-checklist.docx": checklist(data, report),
    }
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        for name, doc in documents.items():
            stream = BytesIO()
            doc.save(stream)
            archive.writestr(name, stream.getvalue())
        for path, content in data.attachments.items():
            archive.writestr(path, content)
        archive.writestr(
            "validation.json",
            json.dumps(
                [item.model_dump(mode="json") for item in report], indent=2, ensure_ascii=False
            ),
        )
    return buffer.getvalue()
