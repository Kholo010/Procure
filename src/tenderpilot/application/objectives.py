"""Explicit constraints shared by the offline and model-backed supervisors."""

import re
from datetime import datetime, timedelta

from tenderpilot.domain import models as m


class SearchConstraints(m.Value):
    provinces: tuple[m.Province, ...] = ()
    industry: str | None = None
    within_days: int | None = None
    eligible_only: bool = False
    ranked_draft: bool = False
    search: bool = False

    def matches(self, tender: m.TenderOpportunity, now: datetime) -> bool:
        if self.provinces and tender.province not in self.provinces:
            return False
        if self.within_days is not None and tender.closes_at > now + timedelta(
            days=self.within_days
        ):
            return False
        if not self.industry:
            return True
        text = f"{tender.title} {tender.industry or ''} {tender.description or ''}".casefold()
        if self.industry == "passenger transport":
            return bool(
                re.search(
                    r"\b(passenger|staff|employee|learner|school|commuter|patient|shuttle)s?\b",
                    text,
                )
                and re.search(r"\b(transport(?:ation)?|shuttles?|bus(?:es)?|taxi)\b", text)
            )
        return self.industry in text


def interpret(objective: str, *, targeted: bool = False) -> SearchConstraints:
    text = " ".join(objective.casefold().replace("-", " ").split())
    search = bool(
        re.search(r"\b(find|search|discover|identify|locate|look for)\b", text)
        and re.search(r"\b(tenders?|opportunit(?:y|ies)|bids?)\b", text)
    )
    top = bool(re.search(r"\b(highest|best|top|most suitable|most relevant)\b", text))
    draft = bool(
        re.search(
            r"\b(prepare|draft|assemble|create)\b.{0,80}\b(applications?|bids?|proposals?)\b", text
        )
        or re.search(r"\b(prepare|draft) (the |my )?(highest|best|top|most suitable)\b", text)
    )
    ranked = (
        not targeted
        and (search or top)
        and draft
        and not re.search(
            r"\b(?:do not|don't|never|without|avoid|no)\s+(?:\w+\s+){0,2}"
            r"(?:prepar\w*|draft\w*|assembl\w*|creat\w*)\b",
            text,
        )
    )
    days = re.search(r"\b(?:within|next|in) (?:the )?(\d{1,4}) days?\b", text)
    industry = next(
        (
            v
            for v in (
                "passenger transport",
                "transport",
                "stationery",
                "construction",
                "security",
                "cleaning",
                "catering",
                "software",
            )
            if re.search(rf"\b{v}\b", text)
        ),
        None,
    )
    return SearchConstraints(
        provinces=tuple(
            p for p in m.Province if re.search(rf"\b{p.value.casefold().replace('-', ' ')}\b", text)
        ),
        industry=industry,
        within_days=int(days[1]) if days else None,
        eligible_only=ranked
        or bool(re.search(r"\b(qualify|qualifies|qualified|eligible)\b", text)),
        ranked_draft=ranked,
        search=search and not targeted,
    )


def relevance(profile: m.BusinessProfile | None, tender: m.TenderOpportunity) -> int | None:
    if not profile or not tender.industry:
        return None
    industries = [profile.capability.industry, *profile.preferences.industries]
    industry = any(name.casefold() == tender.industry.casefold() for name in industries)
    province = (
        tender.province in profile.preferences.provinces or tender.province == profile.province
    )
    terms = set(re.findall(r"\w+", " ".join(profile.capability.services).lower()))
    return (
        60 * industry
        + 25 * province
        + 15 * bool(terms.intersection(re.findall(r"\w+", tender.title.lower())))
    )
