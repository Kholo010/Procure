# ruff: noqa: N815  -- Preserve OCDS wire field names.
"""Public Treasury OCDS releases. No supplier sessions or submission requests."""

import re
from datetime import date
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import httpx
from pydantic import AwareDatetime, BaseModel, HttpUrl, ValidationError

from tenderpilot.application.discovery import Page, SourceError, identity
from tenderpilot.domain import models as m
from tenderpilot.infrastructure.extraction import extract, validate

API = "https://ocds-api.etenders.gov.za/api/OCDSReleases"
MAX_BYTES = 8_000_000


def fetch(
    url: str, transport: httpx.BaseTransport | None, params: dict[str, str] | None = None
) -> bytes:
    try:
        with (
            httpx.Client(
                transport=transport, timeout=10, trust_env=False, follow_redirects=False
            ) as client,
            client.stream(
                "GET", url, params=params, headers={"Accept-Encoding": "identity"}
            ) as response,
        ):
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_bytes():
                if len(data) + len(chunk) > MAX_BYTES:
                    raise SourceError
                data.extend(chunk)
            return bytes(data)
    except httpx.TimeoutException:
        raise TimeoutError from None
    except httpx.HTTPStatusError as exc:
        if exc.response.is_client_error:
            raise PermissionError from None
        raise SourceError from None
    except httpx.HTTPError:
        raise SourceError from None


class Envelope(BaseModel):
    releases: list[Any]
    links: dict[str, Any] | None = None


class Period(BaseModel):
    startDate: AwareDatetime | None = None
    endDate: AwareDatetime


class Notice(BaseModel):
    title: m.Text
    description: str | None = None
    status: str | None = None
    tenderPeriod: Period
    eligibilityCriteria: str | None = None
    submissionMethodDetails: str | None = None
    mainProcurementCategory: str | None = None
    classification: dict[str, Any] | None = None
    documents: list[dict[str, Any]] | None = None
    value: dict[str, Any] | None = None
    items: list[dict[str, Any]] | None = None
    procuringEntity: dict[str, Any] | None = None


class Release(BaseModel):
    ocid: str
    date: AwareDatetime
    buyer: dict[str, Any] | None = None
    tender: Notice


def clean(value: str | None) -> str | None:
    return (value or "").strip() or None


def address(items: list[dict[str, Any]] | None) -> tuple[str | None, m.Province | None]:
    places = []
    regions = set()
    for item in items or []:
        for place in item.get("deliveryAddresses") or []:
            region = place.get("region")
            if region:
                regions.add(region)
            parts = [place.get("locality"), region]
            places.extend(filter(None, parts))
    return ", ".join(dict.fromkeys(places)) or None, next(
        (p for p in m.Province if regions == {p.value}), None
    )


def normalize(owner: UUID, raw: object) -> m.TenderOpportunity:
    release = Release.model_validate(raw)
    t = release.tender
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", release.ocid):
        raise SourceError
    issuer = (release.buyer or {}).get("name") or (t.procuringEntity or {}).get("name")
    if not isinstance(issuer, str):
        raise SourceError
    value = t.value or {}
    amount = Decimal(str(value.get("amount") or 0)) if value.get("currency") == "ZAR" else None
    location, province = address(t.items)
    status = {
        "active": m.OpportunityStatus.OPEN,
        "": m.OpportunityStatus.OPEN,
        "cancelled": m.OpportunityStatus.CANCELLED,
        "unsuccessful": m.OpportunityStatus.CLOSED,
        "complete": m.OpportunityStatus.CLOSED,
    }.get(t.status or "", m.OpportunityStatus.CLOSED)
    description = clean(t.description)
    clauses = [line.strip() for line in (t.eligibilityCriteria or "").splitlines()]
    urls = [HttpUrl(d["url"]) for d in t.documents or [] if d.get("url")]
    return m.TenderOpportunity(
        id=identity(owner, issuer, t.title),
        business_id=owner,
        issuer=issuer,
        reference=t.title,
        title=(description or t.title).splitlines()[0][:200],
        description=description,
        published_at=t.tenderPeriod.startDate,
        closes_at=t.tenderPeriod.endDate,
        location=location,
        province=province,
        industry=clean((t.classification or {}).get("description"))
        or clean(t.mainProcurementCategory),
        estimated_value=amount if amount and amount > 0 else None,
        source_url=HttpUrl(f"{API}/release/{release.ocid}"),
        ocid=release.ocid,
        release_date=release.date,
        status=status,
        document_urls=tuple(dict.fromkeys(urls)),
        submission_instructions=clean(t.submissionMethodDetails),
        eligibility_criteria=clean(t.eligibilityCriteria),
        mandatory_requirements=tuple(
            line for line in clauses if line.lower().startswith("mandatory:")
        ),
        optional_requirements=tuple(
            line for line in clauses if line.lower().startswith("optional:")
        ),
    )


class TreasurySource:
    name = "treasury"
    buyer = ""

    def __init__(
        self, start: date, end: date, transport: httpx.BaseTransport | None = None
    ) -> None:
        if start > end:
            raise ValueError
        self.start, self.end, self.transport = start, end, transport

    def page(self, business_id: UUID, number: int, size: int) -> Page:
        params = {
            "PageNumber": str(number),
            "PageSize": str(size),
            "dateFrom": self.start.isoformat(),
            "dateTo": self.end.isoformat(),
        }
        try:
            data = Envelope.model_validate_json(fetch(API, self.transport, params))
        except ValidationError:
            raise SourceError from None
        items = []
        rejected = 0
        for raw in data.releases:
            try:
                item = normalize(business_id, raw)
            except (ValueError, TypeError, AttributeError, ArithmeticError, SourceError):
                rejected += 1
                continue
            if not self.buyer or re.match(rf"^{self.buyer}\b", item.issuer, re.IGNORECASE):
                items.append(item)
        return Page(
            items=tuple(items), more=bool((data.links or {}).get("next")), rejected=rejected
        )


class EskomSource(TreasurySource):
    name = "eskom"
    buyer = "eskom"


class TransnetSource(TreasurySource):
    name = "transnet"
    buyer = "transnet"


class TreasuryDocuments:
    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self.transport = transport

    def __call__(self, url: HttpUrl) -> list[str]:
        parts = urlsplit(str(url))
        query = parse_qs(parts.query)
        blobs = query.get("blobName", [])
        if (
            parts.scheme != "https"
            or parts.netloc != "www.etenders.gov.za"
            or parts.path.lower() != "/home/download"
            or len(blobs) != 1
            or not re.fullmatch(r"[\da-fA-F-]{36}\.(?:pdf|docx|txt)", blobs[0], re.IGNORECASE)
        ):
            raise SourceError
        blob = blobs[0]
        raw = fetch(
            "https://www.etenders.gov.za/home/Download",
            self.transport,
            {"blobName": blob, "downloadedFileName": blob},
        )
        pages, _ = extract(raw, validate(blob, raw, MAX_BYTES), ocr=None)
        if not any(p.strip() for p in pages):
            raise SourceError
        return pages
