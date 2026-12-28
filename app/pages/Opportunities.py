from html import escape
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

import streamlit as st
import ui

from tenderpilot import portal
from tenderpilot.domain import models as m

BLUE = "#1166ed"
SEARCH = "M19 10a8.5 8.5 0 1 1-17 0 8.5 8.5 0 1 1 17 0M16 16l6 6"
BUILDING = "M2 21h20M5 21V4h10v17M15 9h5v12M9 8h2M9 12h2M9 16h2"
CALENDAR = "M4 5h16v16H4zM4 10h16M8 3v4M16 3v4M8 14h1M12 14h1M16 14h1M8 17h1"
CLOCK = "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M12 7v5l4 2"
TICK = "M4 12l5 5 11-11"
LAYERS = "M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5"
SIZE = 5
SAST = ZoneInfo("Africa/Johannesburg")


def header(items: list[portal.Opportunity], data: portal.Summary) -> None:
    with st.container(horizontal=True, vertical_alignment="center", key="op-head"):
        st.html(f"""<div class="op-title">{ui.icon(SEARCH, "#0952b9")}<div><h1>Opportunities</h1>
            Discovered tenders, eligibility assessments and recommendations for your business.
            </div></div>""")
        if st.button(
            "Discover New Tenders",
            icon=":material/sync:",
            type="primary",
            disabled=not data.profile,
        ):
            ui.launch("Find tenders suitable for my business.")
    cards = [
        ("Discovered", len(items), LAYERS, BLUE),
        ("Eligible", sum(i.eligibility == "Eligible" for i in items), TICK, "#008539"),
        (
            "Potentially Eligible",
            sum(i.eligibility == "Needs review" for i in items),
            CLOCK,
            "#bc6b00",
        ),
    ]
    ui.readiness_cards(
        cards, round(100 * data.ready / len(data.documents)) if data.documents else 0
    )


def filters(items: list[portal.Opportunity], saved: set[UUID]) -> list[portal.Opportunity]:
    groups = {
        "All": len(items),
        "Eligible": sum(i.eligibility == "Eligible" for i in items),
        "Potential": sum(i.eligibility == "Needs review" for i in items),
    }
    for status in ("Closed", "Ineligible", "Insufficient information"):
        count = sum(i.eligibility == status for i in items)
        if count:
            groups[status] = count
    group = st.segmented_control(
        "Eligibility",
        list(groups),
        default="Eligible" if st.query_params.get("view") == "eligible" else "All",
        format_func=lambda name: f"{name} ({groups[name]})",
        required=True,
        wrap=True,
        label_visibility="collapsed",
    )
    with st.container(horizontal=True, key="op-filters"):
        query = (
            st.text_input(
                "Search opportunities",
                placeholder="Search title, reference or issuer…",
                label_visibility="collapsed",
                icon=":material/search:",
            )
            .strip()
            .casefold()
        )
        issuer = st.selectbox(
            "Issuer",
            sorted({i.tender.issuer for i in items}),
            index=None,
            placeholder="Issuer: All",
            label_visibility="collapsed",
            width=126,
        )
        province = st.selectbox(
            "Province",
            sorted({i.tender.province for i in items if i.tender.province}),
            index=None,
            placeholder="Province: All",
            label_visibility="collapsed",
            width=137,
        )
        with st.popover("More Filters", icon=":material/filter_alt:"):
            industry = st.selectbox(
                "Industry",
                sorted({i.tender.industry for i in items if i.tender.industry}),
                index=None,
                placeholder="All industries",
            )
            order = st.selectbox("Sort by", ["Relevance", "Closing date", "Tender title"])
            saved_only = st.checkbox("Saved only")
            open_only = st.checkbox("Open tenders only")
    result = []
    for item in items:
        t = item.tender
        if group != "All" and item.eligibility != (
            "Needs review" if group == "Potential" else group
        ):
            continue
        if (
            (issuer and issuer != t.issuer)
            or (province and province != t.province)
            or (industry and industry != t.industry)
        ):
            continue
        if (saved_only and t.id not in saved) or (open_only and item.eligibility == "Closed"):
            continue
        if query in f"{t.title} {t.reference} {t.issuer}".casefold():
            result.append(item)
    if order == "Closing date":
        result.sort(key=lambda item: item.tender.closes_at)
    elif order == "Tender title":
        result.sort(key=lambda item: item.tender.title.casefold())
    return result


def badge(status: str) -> str:
    if status == "Eligible":
        return f'<span class="op-pill good">{ui.icon(TICK, "#087936")}Eligible</span>'
    if status == "Needs review":
        return f'<span class="op-pill potential">{ui.icon(CLOCK, "#ac6200")}Potential</span>'
    return f'<span class="op-pill">{escape(status)}</span>'


def amount(t: m.TenderOpportunity) -> str:
    if t.estimated_value is None:
        return "Not specified"
    return f"R{t.estimated_value:,.2f}".removesuffix(".00")


def entry(item: portal.Opportunity, *, active: bool) -> None:
    t = item.tender
    close = t.closes_at.astimezone(SAST)
    days = (close.date() - m.now().astimezone(SAST).date()).days
    left = (
        "Closed"
        if item.eligibility == "Closed"
        else {0: "Today", 1: "1 day left"}.get(days, f"{days} days left")
    )
    with st.container(key=f"op-row-{t.id}"):
        st.html(f"""<div class="op-row {"selected" if active else ""}">
          <div class="op-issuer">{ui.icon(BUILDING, BLUE)}
          <div><b>{escape(t.title)}</b><small>{escape(t.issuer)}</small></div></div>
          <div class="op-date">{ui.icon(CALENDAR, "#173765")}
          <div>{close:%d %b %Y}<small>{left}</small></div></div>
          <span>{amount(t)}</span><div>{badge(item.eligibility)}</div><b>&rsaquo;</b></div>""")
        st.button(
            f"Select {t.reference}",
            key=f"pick-{t.id}",
            on_click=st.session_state.update,
            args=({"op_id": t.id},),
        )


def listing(items: list[portal.Opportunity], saved: set[UUID]) -> portal.Opportunity | None:
    matches = filters(items, saved)
    if not matches:
        st.info(
            "No opportunities match these filters." if items else "No new opportunities available."
        )
        st.page_link(
            "pages/2_Applications.py", label="Open Applications", icon=":material/assignment:"
        )
        return None
    pages = (len(matches) + SIZE - 1) // SIZE
    page = min(st.session_state.get("op_page", 0), pages - 1)
    start = page * SIZE
    visible = matches[start : start + SIZE]
    current = next((i for i in visible if i.tender.id == st.session_state.get("op_id")), visible[0])
    st.html("""<div class="op-row labels"><b>Tender / Issuing Organisation</b>
            <b>Closing Date</b><b>Estimated Value</b><b>Eligibility</b></div>""")
    for item in visible:
        entry(item, active=item == current)
    with st.container(horizontal=True, vertical_alignment="center", key="op-pages"):
        st.caption(f"Showing {start + 1}-{start + len(visible)} of {len(matches)} opportunities")
        st.button(
            "",
            icon=":material/chevron_left:",
            help="Previous page",
            disabled=page == 0,
            on_click=st.session_state.update,
            args=({"op_page": page - 1},),
        )
        first = max(0, min(page - 2, pages - 5))
        for n in range(first, min(first + 5, pages)):
            st.button(
                str(n + 1),
                key=f"op-page-{n}",
                type="primary" if n == page else "secondary",
                on_click=st.session_state.update,
                args=({"op_page": n},),
            )
        st.button(
            "",
            icon=":material/chevron_right:",
            help="Next page",
            disabled=page >= pages - 1,
            on_click=st.session_state.update,
            args=({"op_page": page + 1},),
        )
    return current


def overview(item: portal.Opportunity) -> None:
    t = item.tender
    facts = [
        ("Closing Date", ui.stamp(t.closes_at).split(" · ")[0], CALENDAR),
        (
            "Estimated Value",
            amount(t),
            "M4 6a8 3 0 1 1 16 0 8 3 0 1 1-16 0M4 6v12a8 3 0 0 0 16 0V6M4 12a8 3 0 0 0 16 0",
        ),
        (
            "Location",
            t.location or t.province or "Not specified",
            "M12 22Q4 14 4 9a8 8 0 1 1 16 0Q20 14 12 22M15 9a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
        ),
        (
            "Category",
            t.industry or "Not specified",
            "M3 7h18v13H3z M8 7V4h8v3 M3 12h18 M11 12v2h2v-2",
        ),
    ]
    html = "".join(
        f"<div>{ui.icon(icon, '#18345d')}<span>{label}<b>{escape(value)}</b></span></div>"
        for label, value, icon in facts
    )
    st.html(f'<div class="op-facts">{html}</div>')
    st.subheader("Description")
    if t.description:
        st.text(t.description)
    if t.published_at:
        st.caption(f"Published {ui.stamp(t.published_at)} SAST")
    if t.ocid:
        st.caption("Treasury OCDS notice · Confirm bid status and amendments with the issuer.")
    documents = sorted(
        {
            category.value
            for req, _, _ in item.requirements
            if req.mandatory
            for category in req.required_attachments
        }
    )
    st.text(
        "Required documents · " + ", ".join(documents)
        if documents
        else "See the source notice for the full scope and specifications."
    )
    sparkle = ui.icon("M12 2Q12 12 22 12Q12 12 12 22Q12 12 2 12Q12 12 12 2", "#007a44")
    tone = "positive" if item.eligibility == "Eligible" else "caution"
    st.html(f"""<div class="op-advice {tone}">{sparkle}<div><b>Agent Recommendation</b>
        {escape(portal.recommendation(item))}</div></div>""")


def notice_actions(t: m.TenderOpportunity) -> None:
    if t.submission_instructions:
        st.text(t.submission_instructions)
    for index, url in enumerate(t.document_urls, 1):
        st.text(f"Source attachment {index} · {url}")
    if st.button("Evaluate opportunity", key=f"evaluate-{t.id}"):
        ui.launch("Evaluate this tender", t.id)


def detail(item: portal.Opportunity, *, saved: bool) -> None:
    t = item.tender
    blocked = item.eligibility in {"Closed", "Ineligible"}
    with st.container(horizontal=True, key="op-detail"):
        st.html(f"""<div class="op-heading">{ui.icon(BUILDING, BLUE)}<div>
            <b>{escape(t.title)}</b>{escape(t.issuer)} · REF: {escape(t.reference)}<br>
            {badge(item.eligibility)}</div></div>""")
        st.link_button(
            "", str(t.source_url), icon=":material/open_in_new:", help="Open source notice"
        )
    info, requirements, assessment, actions = st.tabs(
        ["Overview", "Requirements", "Assessment", "Actions"]
    )
    with info:
        overview(item)
    with requirements:
        if t.eligibility_criteria:
            st.text(f"Published criteria · {t.eligibility_criteria}")
        for description in t.mandatory_requirements:
            st.text(f"Published mandatory · {description}")
        for description in t.optional_requirements:
            st.text(f"Published optional · {description}")
        if not item.requirements:
            st.info("No requirements recorded.")
        for req, status, citation in item.requirements:
            level = {True: "Mandatory", False: "Optional", None: "Unconfirmed"}[req.mandatory]
            st.text(f"{level} · {req.description}")
            st.text(f"{req.source_locator} · {status} · {req.id}")
            st.text(citation)
    with assessment:
        st.text(f"Eligibility · {item.eligibility}")
        st.text(f"Mandatory requirements · {item.mandatory}")
        st.text(f"Relevance · {item.score}%" if item.score is not None else "Unscored")
        st.caption(
            "Industry 60 points, province 25, shared terms 15. Potential requires further review."
        )
        for req, status, citation in item.requirements:
            st.text(f"{req.description} · {status}")
            st.text(citation)
    with actions:
        notice_actions(t)
        st.text(f"Closes {ui.stamp(t.closes_at)} SAST")
        st.caption("Simulation requires separate draft and submission approvals. Simulation only.")
        if st.button(
            "Prepare for simulated submission", key=f"simulation-{t.id}", disabled=blocked
        ):
            ui.launch(
                "Simulate submission after separate human review and approval", t.id, simulate=True
            )
    with st.container(horizontal=True, key="op-actions"):
        if st.button(
            "Prepare Application",
            key=f"prepare-{t.id}",
            icon=":material/description:",
            type="primary",
            disabled=blocked,
            width="stretch",
        ):
            ui.launch("Prepare an application", t.id)
        if st.button(
            "Unsave" if saved else "Save Opportunity",
            key=f"save-{t.id}",
            icon=":material/bookmark:" if saved else ":material/bookmark_border:",
            width="stretch",
        ):
            portal.set_saved(t.id, saved=not saved)
            st.rerun()


def opportunities() -> None:
    st.html(Path(__file__).parents[1] / "opportunities.css")
    items = portal.catalogue()
    data = portal.overview()
    saved = portal.saved_opportunities()
    header(items, data)
    left, right = st.columns([1.53, 1])
    with left, st.container(key="op-list"):
        current = listing(items, saved)
    with right, st.container(key="op-panel"):
        if current:
            detail(current, saved=current.tender.id in saved)
        else:
            st.subheader("Opportunity overview")
            st.caption("Select a tender to inspect its requirements and assessment.")


with ui.guard():
    opportunities()
