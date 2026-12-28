from datetime import date
from typing import Any
from uuid import uuid4

import httpx
import pytest
from pydantic import HttpUrl

from tenderpilot.application.discovery import FixtureSource, SearchLimits, SourceError, search
from tenderpilot.domain import models as m
from tenderpilot.infrastructure.tender_sources import (
    EskomSource,
    TransnetSource,
    TreasuryDocuments,
    TreasurySource,
)

DAY = date(2026, 12, 12)
BLOB = "https://www.etenders.gov.za/home/Download?blobName=00000000-0000-0000-0000-000000000001.txt"


def release(buyer: str, day: int = 1) -> dict[str, Any]:
    return {
        "ocid": "ocds-test-1",
        "date": f"2026-12-{day:02d}T00:00:00Z",
        "buyer": {"name": buyer},
        "tender": {
            "title": "TEST-01",
            "description": "Transport staff",
            "status": "active",
            "tenderPeriod": {
                "startDate": "2026-11-10T00:00:00Z",
                "endDate": "2027-01-10T12:00:00+02:00",
            },
            "documents": [{"url": BLOB}],
            "value": {"amount": 123, "currency": "ZAR"},
            "eligibilityCriteria": "Evidence required",
            "submissionMethodDetails": "See notice",
            "items": [{"deliveryAddresses": [{"region": "Gauteng", "locality": "Midrand"}]}],
        },
    }


def test_overlapping_pages_and_buyers() -> None:
    def feed(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "ocds-api.etenders.gov.za"
        assert request.url.params["PageSize"] == "2"
        if request.url.params["PageNumber"] == "1":
            return httpx.Response(
                200,
                json={
                    "releases": [release("Eskom"), release("Transnet SOC Ltd")],
                    "links": {"next": "https://example.invalid/ignored"},
                },
            )
        return httpx.Response(200, json={"releases": [release(" ESKOM ", 2), {}]})

    transport = httpx.MockTransport(feed)
    owner = uuid4()
    sources = [cls(DAY, DAY, transport) for cls in [TreasurySource, EskomSource, TransnetSource]]
    result = search(owner, sources, SearchLimits(size=2))
    assert len(result.items) == 2
    assert result.errors["treasury"] == "invalid_records"
    eskom, transnet = result.items
    assert eskom.release_date
    assert eskom.release_date.day == 2
    assert eskom.reference == "TEST-01"
    assert eskom.title == "Transport staff"
    assert eskom.estimated_value == 123
    assert eskom.province == m.Province.GP
    assert eskom.document_urls == (HttpUrl(BLOB),)
    assert eskom.submission_instructions == "See notice"
    assert eskom.eligibility_criteria == "Evidence required"
    assert transnet.issuer == "Transnet SOC Ltd"
    for provider, expected in zip(sources[1:], (eskom, transnet), strict=True):
        subset = search(owner, [provider], SearchLimits(size=2))
        assert [i.id for i in subset.items] == [expected.id]


def test_outage_and_bounded_fixture() -> None:
    def timeout(_request: httpx.Request) -> httpx.Response:
        msg = "private"
        raise httpx.ReadTimeout(msg)

    sources = [
        EskomSource(DAY, DAY, httpx.MockTransport(timeout)),
        TransnetSource(DAY, DAY, httpx.MockTransport(lambda _: httpx.Response(403))),
        TreasurySource(DAY, DAY, httpx.MockTransport(lambda _: httpx.Response(200, json={}))),
        FixtureSource(DAY),
    ]
    owner = uuid4()
    result = search(owner, sources, SearchLimits(size=1, pages=2))
    assert result.errors == {
        "eskom": "timeout",
        "transnet": "access_denied",
        "treasury": "unavailable",
    }
    assert result.truncated == ("fixture",)
    assert len(result.items) == 2
    assert result == search(owner, sources, SearchLimits(size=1, pages=2))
    assert result.items[0].id != FixtureSource(DAY).page(uuid4(), 1, 1).items[0].id


def test_public_download_constraints() -> None:
    download = TreasuryDocuments(
        httpx.MockTransport(lambda _: httpx.Response(200, content=b"Test notice"))
    )
    assert download(HttpUrl(BLOB)) == ["Test notice"]
    for bad in [
        BLOB.replace("www.etenders.gov.za", "localhost"),
        BLOB.replace("https", "http"),
        BLOB.replace("home", "private"),
        BLOB.replace(".txt", ".bat"),
        BLOB.replace("www", "user@www"),
    ]:
        with pytest.raises(SourceError):
            download(HttpUrl(bad))
    redirects = TreasuryDocuments(
        httpx.MockTransport(
            lambda _: httpx.Response(302, headers={"Location": "https://example.invalid"})
        )
    )
    with pytest.raises(SourceError):
        redirects(HttpUrl(BLOB))
