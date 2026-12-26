from unittest.mock import Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from tenderpilot.application.profiles import save_profile
from tenderpilot.domain import models as m


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("registered_name", " "),
        ("email", "bad"),
        ("telephone", "012"),
        ("website", "file:///tmp"),
        ("province", "Unknown"),
        ("bbbee_level", 9),
        ("cidb_grading", "3CE"),
        ("capability", {"industry": "Transport", "years_in_operation": -1}),
        ("preferences", {"minimum_value": 30, "maximum_value": 10}),
        ("preferences", {"minimum_days_to_close": -1}),
        ("preferences", {"minimum_value": "1.001"}),
    ],
)
def test_invalid_profile(transport: m.BusinessProfile, field: str, value: object) -> None:
    with pytest.raises(ValidationError):
        m.BusinessProfile.model_validate({**transport.model_dump(), field: value})


def test_profile_edits(stationery: m.BusinessProfile) -> None:
    repo = Mock()
    fields = stationery.model_dump(exclude={"id", "created_at", "updated_at", "version"})
    created = save_profile(repo, stationery.id, None, fields)
    repo.add.assert_called_once_with(created)
    assert created.tax_status == m.Compliance.UNKNOWN
    assert created.cidb_number is None
    repo.update.side_effect = lambda profile: profile
    edited = save_profile(repo, created.id, created, {"capability": {"products": ("Ink",)}})
    assert edited.capability.id == created.capability.id
    assert edited.capability.version == 2
    assert edited.capability.products == ("Ink",)
    with pytest.raises(PermissionError):
        save_profile(repo, uuid4(), created, fields)


def test_decisions_need_evidence_and_reviewer() -> None:
    with pytest.raises(ValidationError):
        m.EligibilityAssessment(
            business_id=uuid4(),
            requirement_id=uuid4(),
            rationale="Unsupported",
            status=m.Eligibility.ELIGIBLE,
        )
    with pytest.raises(ValidationError):
        m.ApprovalRequest(
            business_id=uuid4(),
            application_id=uuid4(),
            package_version=1,
            package_digest="example",
            status=m.Decision.APPROVED,
        )
    with pytest.raises(ValidationError):
        m.TenderOpportunity.model_validate(
            {
                "business_id": uuid4(),
                "reference": "DEMO",
                "title": "Example",
                "issuer": "Example",
                "source_url": "https://example.org",
                "closes_at": "2027-01-01T12:00:00",
            }
        )


def test_invalid_metadata_and_inconsistent_evidence(transport: m.BusinessProfile) -> None:
    with pytest.raises(ValidationError):
        m.BusinessProfile.model_validate(
            {**transport.model_dump(), "bbbee_status": m.Compliance.NA}
        )
    with pytest.raises(ValidationError):
        m.BusinessProfile.model_validate({**transport.model_dump(), "created_at": m.now()})
    with pytest.raises(ValidationError):
        m.EligibilityAssessment(
            business_id=transport.id,
            requirement_id=uuid4(),
            document_id=uuid4(),
            rationale="Missing page",
        )
    with pytest.raises(ValidationError):
        m.ApprovalRequest(
            business_id=transport.id,
            application_id=uuid4(),
            package_version=1,
            package_digest="fixture",
            decided_by=uuid4(),
        )
