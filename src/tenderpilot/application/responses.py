"""Simulated response vocabulary and extractive classification policy."""

from typing import Protocol
from uuid import UUID

from pydantic import Field

from tenderpilot.application.documents import INJECTION
from tenderpilot.domain import models as m
from tenderpilot.domain.models import ResponseStatus as Status


class ResponseProvider(Protocol):
    def pending(self) -> list[UUID]: ...
    def acknowledge(self, event_id: UUID) -> None: ...


class Interpretation(m.Value):
    category: Status
    summary: str = Field(min_length=1, max_length=500)
    dates: tuple[m.Text, ...] = ()
    deadlines: tuple[m.Text, ...] = ()
    requested_actions: tuple[m.Text, ...] = ()
    ambiguous: bool = False


class ResponseClassifier(Protocol):
    def classify(self, message: str) -> Interpretation: ...


ADVICE = {
    Status.RECEIVED: "Keep the receipt and watch for further notices.",
    Status.ADDITIONAL_INFORMATION: "Check the deadline and gather the requested evidence.",
    Status.SHORTLISTED: "Review the shortlist notice and prepare for the next evaluation stage.",
    Status.CLARIFICATION: "Check the meeting details and nominate an authorised attendee.",
    Status.AWARDED: "Verify the award. Refer terms for legal and commercial review.",
    Status.UNSUCCESSFUL: "Review the outcome and consider requesting feedback.",
    Status.AMBIGUOUS: "Check dates and actions against the original with a reviewer.",
}
SAMPLES = (
    Interpretation(category=Status.RECEIVED, summary="Your application has been received."),
    Interpretation(
        category=Status.ADDITIONAL_INFORMATION,
        summary="Please supply proof of insurance by 2030-05-18.",
        deadlines=("2030-05-18",),
        requested_actions=("supply proof of insurance",),
    ),
    Interpretation(category=Status.SHORTLISTED, summary="Your tender has been shortlisted."),
    Interpretation(
        category=Status.CLARIFICATION,
        summary="Please attend a clarification meeting on 2030-05-20 at 10:00 SAST.",
        dates=("2030-05-20 at 10:00 SAST",),
        requested_actions=("attend a clarification meeting",),
    ),
    Interpretation(
        category=Status.AWARDED,
        summary="Your tender has been awarded. Please review the proposed contract.",
        requested_actions=("review the proposed contract",),
    ),
    Interpretation(category=Status.UNSUCCESSFUL, summary="Your application was unsuccessful."),
)
TEMPLATES = {item.summary: item for item in SAMPLES}


def interpret(message: str, classifier: ResponseClassifier | None) -> Interpretation:
    if message in TEMPLATES:
        return TEMPLATES[message]
    fallback = Interpretation(category=Status.AMBIGUOUS, summary=message[:500], ambiguous=True)
    if not classifier or INJECTION.search(" ".join(message.split())):
        return fallback
    try:
        result = Interpretation.model_validate(classifier.classify(message))
    except Exception:  # noqa: BLE001 - provider failures require review
        # Never persist raw provider failures or infer a successful outcome.
        return fallback
    quotes = (result.summary, *result.dates, *result.deadlines, *result.requested_actions)
    if not all(quote in message for quote in quotes):
        return fallback
    if result.ambiguous:
        return result.model_copy(update={"category": Status.AMBIGUOUS})
    return result
