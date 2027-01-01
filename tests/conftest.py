"""Fictional businesses for tests only."""

from datetime import timedelta
from typing import Any
from unittest.mock import Mock

import pymupdf
import pytest
from langchain_core.embeddings import Embeddings

from tenderpilot.agents.contracts import Evaluation, Finding, Preparation, Review, Route
from tenderpilot.domain import models as m


@pytest.fixture
def transport() -> m.BusinessProfile:
    return m.BusinessProfile(
        registered_name="Marula Moon Passenger Services (Pty) Ltd",
        trading_name="Marula Moon Shuttles",
        registration_number="2016/000000/07",
        address="14 Fictional Crescent, Midrand, 1685",
        province=m.Province.GP,
        contact_person="Naledi Molefe",
        email="naledi@example.org",
        telephone="+27 10 000 0000",
        website="https://marula.example.org",
        capability=m.BusinessCapability(
            industry="Passenger transport",
            services=("Staff shuttles", "School transport"),
            years_in_operation=9,
            areas_serviced=("Midrand", "Centurion"),
            previous_projects=("Orchid Park night shift shuttle",),
            resources_and_capacity="Six 22-seat buses and eight drivers",
            industry_fields={"Accessible buses": "2"},
        ),
        csd_number="MAAA0000000",
        vat_status=m.Registration.REGISTERED,
        bbbee_status=m.Compliance.COMPLIANT,
        bbbee_level=2,
        tax_status=m.Compliance.PENDING,
        insurance=("Passenger liability",),
        licences=("Gauteng passenger operating licence",),
        preferences=m.TenderPreferences.model_validate(
            {
                "minimum_value": "50000.50",
                "maximum_value": "3000000",
                "industries": ["Transport"],
                "provinces": ["Gauteng"],
                "issuers": ["Example District Municipality"],
                "minimum_days_to_close": 14,
                "excluded_categories": ["Freight"],
            }
        ),
    )


@pytest.fixture
def stationery() -> m.BusinessProfile:
    return m.BusinessProfile(
        registered_name="Papier Finch Supplies (Pty) Ltd",
        registration_number="2023/000000/07",
        address="8 Imaginary Lane, Gqeberha",
        province=m.Province.EC,
        contact_person="Zola James",
        email="zola@example.org",
        telephone="+27 41 000 0000",
        capability=m.BusinessCapability(
            industry="Office supplies", products=("Recycled paper", "Lever arch files")
        ),
    )


class ExampleEmbeddings(Embeddings):
    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_query(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return [float("bus" in text.lower()), 1.0] + [0.0] * 1534


@pytest.fixture
def embeddings() -> Embeddings:
    return ExampleEmbeddings()


@pytest.fixture
def fleet_pdf() -> bytes:
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((32, 48), "Company profile - Fictional Marula Moon")
        pdf.new_page().insert_text((32, 48), "Our fleet includes two accessible buses.")
        return pdf.tobytes()


@pytest.fixture
def reasoner() -> Mock:
    def decide(context: dict[str, Any]) -> Route:
        goal = (
            context["goal"]
            or {
                "Find": "find",
                "Evaluate": "evaluate",
                "Prepare": "prepare",
                "Simulate": "simulate",
                "Identify": "gaps",
            }[context["objective"].split()[0]]
        )
        allowed = context["allowed"][goal]
        action = next(
            (
                item
                for item in (
                    "discover",
                    "evaluate",
                    "prepare",
                    "input",
                    "approval",
                    "submit",
                    "monitor",
                    "finish",
                    "documents",
                )
                if item in allowed
            ),
            "stop",
        )
        return Route.model_validate(
            {
                "goal": goal,
                "plan": [action],
                "action": action,
                "categories": ["Insurance certificate"],
                "summary": "review opportunities",
            }
        )

    brain = Mock()
    brain.decide.side_effect = decide
    brain.evaluate.return_value = Evaluation(fit="suitable")
    brain.prepare.side_effect = lambda ctx: Preparation(
        ordered_requirements=list(ctx["requirements"]), focus="compliance"
    )
    brain.review.side_effect = lambda ctx: Review(
        findings=[Finding(requirement_id=k, issue="pass") for k in ctx["responses"]]
    )
    return brain


@pytest.fixture
def tender(transport: m.BusinessProfile) -> m.TenderOpportunity:
    return m.TenderOpportunity.model_validate(
        {
            "business_id": transport.id,
            "title": "Employee transport",
            "issuer": "Example District",
            "reference": "TEST-01",
            "source_url": "https://example.org",
            "closes_at": m.now() + timedelta(days=20),
        }
    )


@pytest.fixture
def evidence_rows(tender: m.TenderOpportunity) -> list[m.CompanyRecord]:
    owner = tender.business_id
    requirement = m.TenderRequirement(
        business_id=owner,
        opportunity_id=tender.id,
        description="Passenger cover",
        mandatory=True,
        source_locator="p.2",
    )
    doc = m.SupportingDocument(
        business_id=owner,
        name="Insurance",
        storage_key="example",
        category=m.Category.INSURANCE,
        status=m.DocumentStatus.VERIFIED,
    )
    assessment = m.EligibilityAssessment(
        business_id=owner,
        requirement_id=requirement.id,
        document_id=doc.id,
        evidence_locator="p.1",
        rationale="Verified fixture",
        status=m.Eligibility.ELIGIBLE,
    )
    return [requirement, doc, assessment]


@pytest.fixture(autouse=True)
def offline_telemetry(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
    monkeypatch.setenv("LANGSMITH_API_KEY", "")
    monkeypatch.setenv("LLM_PRICES", "{}")
