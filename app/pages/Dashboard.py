from html import escape
from uuid import UUID

import streamlit as st
import ui

from tenderpilot import portal

PROMPTS = [
    ("Find suitable tenders", "Find tenders suitable for my business."),
    ("Transport · next 30 days", "Find transport tenders closing in the next 30 days."),
    ("Prepare top match", "Prepare an application for my highest-ranked opportunity."),
    ("Check compliance", "Identify missing compliance documents."),
]


def prompt(text: str) -> None:
    st.session_state["objective"] = text


def metrics(data: portal.Summary, items: list[portal.Opportunity]) -> None:
    tiles = [
        ("Profile completion", f"{portal.completion(data.profile)}%", "person", "Profile", ""),
        (
            "Documents ready",
            f"{data.ready} / {len(data.documents)}",
            "folder_open",
            "1_Documents",
            "",
        ),
        ("Discovered tenders", len(items), "work", "Opportunities", ""),
        (
            "Eligible opportunities",
            sum(i.eligibility == "Eligible" for i in items),
            "check_circle",
            "Opportunities",
            "eligible",
        ),
        ("In progress", data.in_progress, "edit_document", "2_Applications", "progress"),
        ("Pending approvals", data.approvals, "schedule", "2_Applications", "pending"),
        ("Submitted · simulated", data.submitted, "send", "2_Applications", "submitted"),
        ("Agent workflows", len(data.runs), "monitoring", "Activity", ""),
    ]
    with st.container(key="dashboard-tiles"):
        for label, value, icon, page, view in tiles:
            st.page_link(
                f"pages/{page}.py",
                label=f"{label} **{value}**",
                icon=f":material/{icon}:",
                icon_position="right",
                width="stretch",
                query_params={"view": view} if view else None,
            )


def recent_result(data: portal.Summary, items: list[portal.Opportunity]) -> None:
    if st.session_state.get("last_run"):
        run = next((r for r in data.runs if r.id == UUID(st.session_state.last_run)), None)
        if run and run.agent == "supervisor":
            state = portal.inspect(run).state
            with st.container(border=True):
                st.text(f"Latest request · {run.status.value}")
                if state.get("selection_reason") and state.get("target"):
                    st.text(state["selection_reason"])
                    if state.get("drafts"):
                        st.page_link(
                            "pages/2_Applications.py",
                            label="Review application",
                            icon=":material/description:",
                        )
                elif state.get("selected"):
                    for item in items:
                        if str(item.tender.id) in state["selected"]:
                            st.text(f"{item.tender.reference} · {item.tender.title}")
                elif state.get("goal") == "find":
                    st.info("No shortlisted opportunities in this search.")
                for line in [*state.get("missing", []), *state.get("next_steps", [])]:
                    st.text(line)
                st.page_link(
                    "pages/Activity.py", label="Inspect workflow", icon=":material/arrow_forward:"
                )


def dashboard() -> None:
    data = portal.overview()
    items = portal.catalogue()
    company = (
        data.profile.trading_name or data.profile.registered_name
        if data.profile
        else "Set up your business profile to get started."
    )
    ui.heading("Dashboard", company, "Procurement workspace")
    with st.container(key="pilot"):
        star = ui.icon("M10 3Q10 12 2 12Q10 12 10 21Q10 12 18 12Q10 12 10 3 M19 2v6 M16 5h6")
        st.html(f'<div class="tp-agent"><span class="tp-mark">{star}</span>Ask TenderPilot</div>')
        with st.container(horizontal=True):
            for label, text in PROMPTS:
                st.button(label, on_click=prompt, args=(text,))
        with st.form("ask"), st.container(horizontal=True, vertical_alignment="bottom"):
            query = st.text_input(
                "Agent objective",
                key="objective",
                label_visibility="collapsed",
                placeholder="What would you like to do with your tenders?",
                max_chars=2000,
            )
            if st.form_submit_button(
                "Run agent",
                icon=":material/arrow_forward:",
                type="primary",
                disabled=not data.profile,
            ):
                if query.strip():
                    ui.launch(query)
                else:
                    st.warning("Enter a request or choose a suggestion.")
    recent_result(data, items)
    metrics(data, items)
    left, right = st.columns([1.2, 1])
    with left, st.container(border=True, key="top"):
        st.subheader("Top opportunities")
        if not items:
            st.info("No new opportunities available.")
        for item in items[:4]:
            tender = item.tender
            score = f"{item.score}%" if item.score is not None else "Unscored"
            st.html(f"""<div class="tp-line tp-row"><div><strong>{escape(tender.title)}</strong>
            <small>{escape(tender.reference)} · Closes {ui.stamp(tender.closes_at)}</small></div>
            <span class="tp-pill blue">{score} match</span></div>""")
        st.page_link(
            "pages/Opportunities.py", label="All opportunities", icon=":material/arrow_forward:"
        )
    with right, st.container(border=True, key="recent"):
        st.subheader("Recent agent activity")
        if not data.events:
            st.caption("No activity yet. Run a request above to start your first workflow.")
        for event in data.events[:4]:
            st.html(f"""<div class="tp-line">
                <strong>{escape(event.summary or event.kind.value)}</strong>
            <small>{ui.stamp(event.created_at)} · {escape(event.result_status or "")}</small>
                </div>""")
        st.page_link("pages/Activity.py", label="View timeline", icon=":material/arrow_forward:")


with ui.guard():
    dashboard()
