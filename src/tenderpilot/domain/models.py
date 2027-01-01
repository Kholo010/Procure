from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID, uuid4

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    HttpUrl,
    NonNegativeInt,
    PositiveInt,
    model_validator,
)

MIN_DIGITS, MAX_DIGITS = 7, 15
Text = Annotated[str, Field(min_length=1)]
Rand = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=2)]


def now() -> datetime:
    return datetime.now(UTC)


class Value(BaseModel):
    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True, frozen=True, hide_input_in_errors=True
    )


class Record(Value):
    id: UUID = Field(default_factory=uuid4)
    created_at: AwareDatetime = Field(default_factory=now)
    updated_at: AwareDatetime = Field(default_factory=now)
    version: PositiveInt = 1

    @model_validator(mode="after")
    def check_dates(self) -> Self:
        if self.updated_at < self.created_at:
            msg = "Updated time precedes creation"
            raise ValueError(msg)
        return self


class Province(StrEnum):
    EC = "Eastern Cape"
    FS = "Free State"
    GP = "Gauteng"
    KZN = "KwaZulu-Natal"
    LP = "Limpopo"
    MP = "Mpumalanga"
    NC = "Northern Cape"
    NW = "North West"
    WC = "Western Cape"


class Registration(StrEnum):
    UNKNOWN = "Unknown"
    REGISTERED = "Registered"
    UNREGISTERED = "Unregistered"
    NA = "Not applicable"


class Compliance(StrEnum):
    UNKNOWN = "Unknown"
    COMPLIANT = "Compliant"
    NONCOMPLIANT = "Non-compliant"
    PENDING = "Pending"
    NA = "Not applicable"


class BusinessCapability(Record):
    industry: Text
    services: tuple[Text, ...] = ()
    products: tuple[Text, ...] = ()
    years_in_operation: NonNegativeInt | None = None
    areas_serviced: tuple[Text, ...] = ()
    previous_projects: tuple[Text, ...] = ()
    resources_and_capacity: Text | None = None
    certifications: tuple[Text, ...] = ()
    industry_fields: dict[Text, Text] = Field(default_factory=dict)


class TenderPreferences(Value):
    industries: tuple[Text, ...] = ()
    provinces: tuple[Province, ...] = ()
    minimum_value: Rand | None = None
    maximum_value: Rand | None = None
    issuers: tuple[Text, ...] = ()
    minimum_days_to_close: NonNegativeInt | None = None
    excluded_categories: tuple[Text, ...] = ()

    @model_validator(mode="after")
    def check_range(self) -> Self:
        if (
            self.minimum_value is not None
            and self.maximum_value is not None
            and self.minimum_value > self.maximum_value
        ):
            msg = "Minimum contract value exceeds maximum"
            raise ValueError(msg)
        return self


class BusinessProfile(Record):
    unverified_fields: tuple[Text, ...] = ()
    registered_name: Text
    trading_name: Text | None = None
    registration_number: Text
    address: Text
    province: Province
    contact_person: Text
    email: EmailStr
    telephone: str = Field(pattern=r"^\+?[0-9 ()-]+$")
    website: HttpUrl | None = None
    capability: BusinessCapability
    csd_number: Text | None = None
    vat_status: Registration = Registration.UNKNOWN
    bbbee_status: Compliance = Compliance.UNKNOWN
    bbbee_level: int | None = Field(default=None, ge=1, le=8)
    tax_status: Compliance = Compliance.UNKNOWN
    insurance: tuple[Text, ...] = ()
    licences: tuple[Text, ...] = ()
    cidb_number: Text | None = None
    cidb_grading: Text | None = None
    preferences: TenderPreferences = Field(default_factory=TenderPreferences)

    @model_validator(mode="after")
    def check_profile(self) -> Self:
        if not MIN_DIGITS <= sum(c.isdigit() for c in self.telephone) <= MAX_DIGITS:
            msg = "Provide a telephone number with 7 to 15 digits"
            raise ValueError(msg)
        if self.cidb_grading and not self.cidb_number:
            msg = "Provide a CIDB number with the grading"
            raise ValueError(msg)
        if self.bbbee_level and self.bbbee_status in {Compliance.NA, Compliance.NONCOMPLIANT}:
            msg = "B-BBEE level conflicts with status"
            raise ValueError(msg)
        return self


class CompanyRecord(Record):
    business_id: UUID


class DocumentStatus(StrEnum):
    UPLOADED = "uploaded"
    VERIFIED = "verified"
    REJECTED = "rejected"
    EXPIRED = "expired"


class Category(StrEnum):
    REGISTRATION = "Company registration"
    TAX = "Tax compliance"
    BBBEE = "B-BBEE certificate or affidavit"
    CSD = "CSD registration report"
    PROFILE = "Company profile"
    INSURANCE = "Insurance certificate"
    LICENCE = "Operating licence"
    FINANCIAL = "Financial statements"
    REFERENCE = "Previous project reference"
    PRICING = "Pricing schedule"
    OTHER = "Other"


class Processing(StrEnum):
    PENDING = "pending_index"
    INDEXED = "indexed"
    REVIEW = "manual_review"
    FAILED = "index_failed"


class SupportingDocument(CompanyRecord):
    category: Category = Category.OTHER
    processing: Processing = Processing.PENDING
    revision: PositiveInt = 1
    sha256: str | None = None
    media_type: Text | None = None
    byte_size: PositiveInt | None = None
    page_count: PositiveInt | None = None
    issued_on: date | None = None
    used_ocr: bool = False
    superseded: bool = False
    review_reason: Text | None = None
    name: Text
    storage_key: Text
    expires_on: date | None = None
    status: DocumentStatus = DocumentStatus.UPLOADED


class OpportunityStatus(StrEnum):
    OPEN = "open"
    CLOSED = "closed"
    CANCELLED = "cancelled"
    AWARDED = "awarded"


class TenderOpportunity(CompanyRecord):
    description: Text | None = None
    published_at: AwareDatetime | None = None
    location: Text | None = None
    document_urls: tuple[HttpUrl, ...] = ()
    submission_instructions: Text | None = None
    eligibility_criteria: Text | None = None
    mandatory_requirements: tuple[Text, ...] = ()
    optional_requirements: tuple[Text, ...] = ()
    release_date: AwareDatetime | None = None
    ocid: Text | None = None
    industry: Text | None = None
    reference: Text
    title: Text
    issuer: Text
    source_url: HttpUrl
    province: Province | None = None
    estimated_value: Rand | None = None
    closes_at: AwareDatetime
    status: OpportunityStatus = OpportunityStatus.OPEN


class TenderRequirement(CompanyRecord):
    required_attachments: tuple[Category, ...] = ()
    supporting_document_ids: tuple[UUID, ...] = ()
    required_fields: tuple[
        Literal[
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
        ],
        ...,
    ] = ()
    requires_signed_form: bool = False
    signed_form_id: UUID | None = None
    opportunity_id: UUID
    description: Text
    mandatory: bool | None = None
    source_locator: Text


class Eligibility(StrEnum):
    UNKNOWN = "unknown"
    ELIGIBLE = "eligible"
    INELIGIBLE = "ineligible"
    NEEDS_REVIEW = "needs_review"


class EligibilityAssessment(CompanyRecord):
    superseded: bool = False
    requirement_id: UUID
    document_id: UUID | None = None
    evidence_locator: Text | None = None
    rationale: Text
    status: Eligibility = Eligibility.UNKNOWN

    @model_validator(mode="after")
    def check_citation(self) -> Self:
        if bool(self.document_id) != bool(self.evidence_locator):
            msg = "Evidence requires both document and location"
            raise ValueError(msg)
        if self.status == Eligibility.ELIGIBLE and not self.document_id:
            msg = "Eligibility requires cited evidence"
            raise ValueError(msg)
        return self


class ApplicationStatus(StrEnum):
    DRAFT = "draft"
    WAITING_FOR_INPUT = "waiting_for_input"
    AWAITING_APPROVAL = "awaiting_approval"
    WITHDRAWN = "withdrawn"
    SIMULATED = "simulated"


class ValidationItem(Value):
    blockers: tuple[Text, ...] = ()
    requirement_id: UUID | None
    requirement: Text
    classification: Literal["mandatory", "optional", "unknown"]
    status: Literal["supported", "unresolved"]
    supporting_evidence: tuple[str, ...]
    citation: Text
    deficiency: str
    corrective_action: str


class ApplicationVersion(CompanyRecord):
    opportunity_id: UUID
    application_id: UUID
    revision: PositiveInt
    iteration: NonNegativeInt
    report: tuple[ValidationItem, ...]
    source_digest: Text
    archive_digest: Text
    ready: bool


class TenderApplication(CompanyRecord):
    latest_version_id: UUID | None = None
    preparation_step: int | None = None
    manifest: tuple[UUID, ...] = ()
    assessment_ids: tuple[UUID, ...] = ()
    focus: Text | None = None
    package_digest: Text | None = None
    opportunity_id: UUID
    package_version: PositiveInt = 1
    status: ApplicationStatus = ApplicationStatus.DRAFT


class Decision(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


type HumanDecision = Literal[
    "approve", "reject", "revise", "provide_information", "retry", "cancel"
]


class ReviewContext(Value):
    workflow_id: UUID
    tender_id: UUID | None
    reason: Text
    required_action: Text
    supporting_evidence: tuple[UUID, ...]
    available_decisions: tuple[HumanDecision, ...]
    application_version: NonNegativeInt
    version_id: UUID | None
    application_revision: NonNegativeInt
    digest: str


class HumanRequest(CompanyRecord):
    context: ReviewContext
    decision: HumanDecision | None = None
    actor: UUID | None = None
    information_ids: tuple[UUID, ...] = ()


class SubmissionOperation(CompanyRecord):
    application_id: UUID
    version_id: UUID
    approval_id: UUID
    digest: Text
    status: Literal["started", "uncertain", "confirmed", "blocked"] = "started"


class ApprovalRequest(CompanyRecord):
    context: ReviewContext | None = None
    application_id: UUID
    package_version: PositiveInt
    package_digest: Text
    status: Decision = Decision.PENDING
    decided_by: UUID | None = None
    decided_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def check_decision(self) -> Self:
        if self.status == Decision.PENDING:
            if self.decided_by or self.decided_at:
                msg = "Pending approval cannot have a decision"
                raise ValueError(msg)
        elif not self.decided_by or not self.decided_at or self.decided_at < self.created_at:
            msg = "A decision requires a reviewer and valid time"
            raise ValueError(msg)
        return self


class ExecutionStatus(StrEnum):
    BLOCKED = "blocked"
    CANCELLED = "cancelled"
    QUEUED = "queued"
    RUNNING = "running"
    INTERRUPTED = "interrupted"
    COMPLETED = "completed"
    FAILED = "failed"


class AgentExecution(CompanyRecord):
    application_id: UUID | None = None
    agent: Text
    thread_id: UUID
    status: ExecutionStatus = ExecutionStatus.QUEUED


class EventType(StrEnum):
    STARTED = "started"
    TOOL_CALLED = "tool_called"
    INTERRUPTED = "interrupted"
    RESUMED = "resumed"
    COMPLETED = "completed"
    FAILED = "failed"


class AgentEvent(CompanyRecord):
    workflow_id: UUID | None = None
    action: Text | None = None
    summary: Text | None = None
    tool_name: Text | None = None
    result_status: Text | None = None
    duration_ms: NonNegativeInt = 0
    step: NonNegativeInt = 0
    attempt: PositiveInt = 1
    opportunity_id: UUID | None = None
    execution_id: UUID
    kind: EventType


class SubmissionRecord(CompanyRecord):
    approval_id: UUID
    application_id: UUID
    package_version: PositiveInt
    package_digest: Text
    simulated_receipt: Text
    status: Literal["simulated"] = "simulated"

    @property
    def submitted_at(self) -> AwareDatetime:
        return self.created_at


class ResponseStatus(StrEnum):
    ADDITIONAL_INFORMATION = "additional_information"
    SHORTLISTED = "shortlisted"
    AMBIGUOUS = "ambiguous"
    RECEIVED = "received"
    CLARIFICATION = "clarification"
    UNSUCCESSFUL = "unsuccessful"
    AWARDED = "awarded"


class TenderResponse(CompanyRecord):
    submission_id: UUID
    status: ResponseStatus
    next_steps: tuple[Text, ...] = ()

    event_id: UUID | None = None
    application_id: UUID | None = None
    workflow_id: UUID | None = None
    follow_up_id: UUID | None = None
    summary: str = ""
    dates: tuple[Text, ...] = ()
    deadlines: tuple[Text, ...] = ()
    requested_actions: tuple[Text, ...] = ()
    review_required: bool = False


class InboxEvent(CompanyRecord):
    submission_id: UUID
    message: str = Field(min_length=1, max_length=4000, repr=False)
    processed_at: AwareDatetime | None = None


class Notification(CompanyRecord):
    response_id: UUID
    reviewed_by: UUID | None = None
    reviewed_at: AwareDatetime | None = None


class InvocationMetrics(CompanyRecord):
    """One best-effort counter snapshot per graph invocation or continuation."""

    execution_id: UUID
    retries: NonNegativeInt = 0
    recovered: NonNegativeInt = 0
    unrecovered: NonNegativeInt = 0
    duplicates_prevented: NonNegativeInt = 0
    llm_calls: NonNegativeInt = 0
    missing_usage: NonNegativeInt = 0
    input_tokens: NonNegativeInt = 0
    output_tokens: NonNegativeInt = 0
    estimated_usd: Decimal | None = Field(default=None, ge=0)
