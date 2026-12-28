from typing import Any
from uuid import UUID

import streamlit as st
import ui
from pydantic import ValidationError

from tenderpilot.application.profiles import save_profile
from tenderpilot.application.repositories import WriteConflictError
from tenderpilot.bootstrap import StorageUnavailableError, Workspace, repository
from tenderpilot.domain.models import BusinessProfile, Compliance, Province, Registration
from tenderpilot.portal import completion


def lines(label: str, values: tuple[str, ...]) -> tuple[str, ...]:
    raw = st.text_area(label, "\n".join(values))
    return tuple(item.strip() for item in raw.splitlines() if item.strip())


def company(data: dict[str, Any]) -> dict[str, Any]:
    st.subheader("Company information")
    labels = {
        "registered_name": "Registered company name",
        "trading_name": "Trading name (optional)",
        "registration_number": "Company registration number",
        "address": "Business address",
        "contact_person": "Contact person",
        "email": "Email address",
        "telephone": "Telephone number",
        "website": "Website (optional, include https://)",
    }
    values = {}
    pairs = list(labels.items())
    for start in range(0, len(pairs), 2):
        for col, (key, label) in zip(st.columns(2), pairs[start : start + 2], strict=True):
            values[key] = col.text_input(label, data.get(key) or "") or None
    provinces = list(Province)
    province = st.selectbox(
        "Province", provinces, index=provinces.index(data["province"]) if data else None
    )
    return {**values, "province": province}


def capabilities(data: dict[str, Any]) -> dict[str, Any]:
    st.subheader("Business capabilities")
    industry = st.text_input("Industry", data.get("industry", ""))
    years = st.number_input(
        "Years of operation", min_value=0, value=data.get("years_in_operation"), step=1
    )
    capacity = st.text_area(
        "Available resources and operational capacity", data.get("resources_and_capacity") or ""
    )
    values = {
        key: lines(label, data.get(key, ()))
        for key, label in {
            "services": "Services offered",
            "products": "Products offered",
            "areas_serviced": "Geographic areas serviced",
            "previous_projects": "Relevant previous projects",
            "certifications": "Industry certifications",
        }.items()
    }
    custom = st.text_area(
        "Industry-specific fields (one name=value per line)",
        "\n".join(f"{k}={v}" for k, v in data.get("industry_fields", {}).items()),
    )
    return {
        **values,
        "industry": industry,
        "years_in_operation": years,
        "resources_and_capacity": capacity or None,
        "industry_fields": custom,
    }


def compliance(data: dict[str, Any]) -> dict[str, Any]:
    st.subheader("Procurement and compliance")
    values = {
        key: st.text_input(label, data.get(key) or "") or None
        for key, label in {
            "csd_number": "CSD supplier number",
            "cidb_number": "CIDB registration number",
            "cidb_grading": "CIDB grading",
        }.items()
    }
    statuses = {
        key: st.selectbox(label, list(options), index=list(options).index(data[key]) if data else 0)
        for key, label, options in [
            ("vat_status", "VAT registration", Registration),
            ("bbbee_status", "B-BBEE status", Compliance),
            ("tax_status", "Tax compliance", Compliance),
        ]
    }
    return {
        **values,
        **statuses,
        "bbbee_level": st.number_input(
            "B-BBEE level", min_value=1, max_value=8, value=data.get("bbbee_level"), step=1
        ),
        "insurance": lines("Insurance coverage", data.get("insurance", ())),
        "licences": lines("Operating licences", data.get("licences", ())),
    }


def preferences(data: dict[str, Any]) -> dict[str, Any]:
    st.subheader("Tender preferences")
    values = {
        key: lines(label, data.get(key, ()))
        for key, label in {
            "industries": "Preferred industries",
            "issuers": "Preferred tender issuers",
            "excluded_categories": "Excluded opportunity categories",
        }.items()
    }
    amounts = {
        key: st.text_input(label, "" if data.get(key) is None else str(data[key])) or None
        for key, label in [
            ("minimum_value", "Minimum contract value (ZAR)"),
            ("maximum_value", "Maximum contract value (ZAR)"),
        ]
    }
    return {
        **values,
        **amounts,
        "provinces": st.multiselect(
            "Preferred provinces", list(Province), default=data.get("provinces", ())
        ),
        "minimum_days_to_close": st.number_input(
            "Minimum days before closing",
            min_value=0,
            value=data.get("minimum_days_to_close"),
            step=1,
        ),
    }


def editor(business_id: UUID) -> None:
    key = str(business_id)
    if key not in st.session_state:
        with repository(business_id) as repo:
            st.session_state[key] = repo.get(BusinessProfile, business_id)
    previous = st.session_state[key]
    data = previous.model_dump(mode="json") if previous else {}
    st.caption("Enter one item per line for lists. Leave unknown optional fields blank.")
    bar = st.progress(
        completion(previous), text=f"Saved profile · {completion(previous)}% complete"
    )
    st.caption(f"Business record · {business_id}")
    with st.form(f"edit-{key}"):
        sections = st.tabs(["Company", "Capabilities", "Compliance", "Preferences"])
        with sections[0]:
            fields = company(data)
        with sections[1]:
            fields["capability"] = capabilities(data.get("capability", {}))
        with sections[2]:
            fields.update(compliance(data))
        with sections[3]:
            fields["preferences"] = preferences(data.get("preferences", {}))
        if st.form_submit_button("Save profile", type="primary"):
            custom = {}
            for line in fields["capability"]["industry_fields"].splitlines():
                if not line.strip():
                    continue
                name, _, value = line.partition("=")
                if not name.strip() or name.strip() in custom or not value.strip():
                    st.error(
                        "Use a unique name and a value separated by = for each industry field."
                    )
                    return
                custom[name.strip()] = value.strip()
            fields["capability"]["industry_fields"] = custom
            try:
                with repository(business_id) as repo:
                    saved = save_profile(repo, business_id, previous, fields)
            except ValidationError as error:
                for issue in error.errors(include_input=False, include_context=False):
                    st.error(f"{'.'.join(map(str, issue['loc'])) or 'Profile'} — {issue['msg']}")
            else:
                st.session_state[key] = saved
                bar.progress(
                    completion(saved), text=f"Saved profile · {completion(saved)}% complete"
                )
                st.success(f"Profile saved (version {saved.version}).")


ui.heading("Business Profile", "Manage the details used for matching and application drafts.")
try:
    editor(Workspace().business_id)
except ValidationError:
    st.info("Configure BUSINESS_ID and database credentials in .env to edit a profile. See README.")
except StorageUnavailableError:
    st.error("Database unavailable. Check Compose, credentials and migrations.")
except WriteConflictError:
    st.error("Profile changed elsewhere. Copy your edits and refresh before saving again.")
