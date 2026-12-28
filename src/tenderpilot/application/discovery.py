"""Tenant-scoped, bounded procurement catalogue imports."""

from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from typing import Protocol
from uuid import UUID, uuid5

from pydantic import Field, HttpUrl

from tenderpilot.application.repositories import Repository, WriteConflictError
from tenderpilot.domain import models as m


class Page(m.Value):
    items: tuple[m.TenderOpportunity, ...]
    more: bool = False
    rejected: int = 0


class TenderSource(Protocol):
    @property
    def name(self) -> str: ...
    def page(self, business_id: UUID, number: int, size: int) -> Page: ...


class SourceError(Exception):
    """Only public failure codes may cross the adapter boundary."""


class SearchResult(m.Value):
    items: tuple[m.TenderOpportunity, ...]
    errors: dict[str, str]
    truncated: tuple[str, ...]


type Refresh = Callable[[UUID], SearchResult | list[UUID]]


class SearchLimits(m.Value):
    pages: int = Field(default=3, ge=1, le=20)
    size: int = Field(default=50, ge=1, le=100)


def identity(owner: UUID, issuer: str, reference: str) -> UUID:
    key = [" ".join(v.casefold().split()) for v in (issuer, reference)]
    return uuid5(owner, "notice/" + "\n".join(key))


def newer(item: m.TenderOpportunity, old: m.TenderOpportunity) -> bool:
    if not item.release_date:
        return False
    if item.release_date == old.release_date:
        return old.status == m.OpportunityStatus.OPEN and item.status != m.OpportunityStatus.OPEN
    return not old.release_date or item.release_date > old.release_date


def search(owner: UUID, sources: Iterable[TenderSource], limits: SearchLimits) -> SearchResult:
    items: dict[UUID, m.TenderOpportunity] = {}
    errors = {}
    truncated = []
    for source in sources:
        for number in range(1, limits.pages + 1):
            try:
                page = source.page(owner, number, limits.size)
            except PermissionError:
                errors[source.name] = "access_denied"
                break
            except (SourceError, TimeoutError) as exc:
                errors[source.name] = "timeout" if isinstance(exc, TimeoutError) else "unavailable"
                break
            if page.rejected:
                errors[source.name] = "invalid_records"
            for item in page.items:
                if item.business_id != owner:
                    raise PermissionError
                key = identity(owner, item.issuer, item.reference)
                if key not in items or newer(item, items[key]):
                    items[key] = item.model_copy(update={"id": key})
            if not page.more:
                break
        else:
            truncated.append(source.name)
    return SearchResult(items=tuple(items.values()), errors=errors, truncated=tuple(truncated))


def persist(repo: Repository, result: SearchResult) -> None:
    for item in result.items:
        old = repo.get(m.TenderOpportunity, item.id)
        if not old:
            try:
                repo.add(item)
                continue
            except WriteConflictError:
                old = repo.get(m.TenderOpportunity, item.id)
                if not old:
                    raise
        if newer(item, old):
            fields = item.model_dump(
                exclude={"id", "business_id", "version", "created_at", "updated_at"}
            )
            repo.update(old.model_copy(update=fields))


class FixtureSource:
    """Fictional notices only. No implicit fallback from live providers."""

    name = "fixture"

    def __init__(self, as_of: date) -> None:
        self.as_of = as_of

    def page(self, business_id: UUID, number: int, size: int) -> Page:
        cases = [
            ("TP-101", "Staff shuttle", "Provide passenger insurance."),
            ("TP-102", "Learner transport", "Provide an accessible fleet."),
            ("TP-103", "Passenger transport", "Local presence may be required."),
            ("TP-104", "Transport services", None),
        ]
        start = (number - 1) * size
        items = []
        for ref, title, criteria in cases[start : start + size]:
            issuer = "Fictional Valley Transit Board"
            published = datetime.combine(self.as_of, datetime.min.time(), tzinfo=UTC)
            items.append(
                m.TenderOpportunity(
                    id=identity(business_id, issuer, ref),
                    business_id=business_id,
                    issuer=issuer,
                    title=title,
                    reference=ref,
                    created_at=published,
                    updated_at=published,
                    description=f"{title} in Gauteng.",
                    industry="Passenger transport",
                    province=m.Province.GP,
                    location="Gauteng",
                    published_at=published,
                    closes_at=published + timedelta(days=30),
                    eligibility_criteria=criteria,
                    mandatory_requirements=(criteria,)
                    if criteria and ref in {"TP-101", "TP-102"}
                    else (),
                    optional_requirements=("Include a route map.",) if ref == "TP-101" else (),
                    source_url=HttpUrl(f"https://example.invalid/{ref}"),
                )
            )
        return Page(items=tuple(items), more=start + size < len(cases))
