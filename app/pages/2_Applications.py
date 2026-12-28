from html import escape
from pathlib import Path

import review_inputs
import streamlit as st
import ui

from tenderpilot import corrections, portal
from tenderpilot.bootstrap import download_package, draft_catalogue
from tenderpilot.domain import models as m

FILE = "M5 2h10l5 5v15H5z M14 2v6h6 M9 12h7 M9 16h7"
BUILDING = "M2 21h20M5 21V4h10v17M15 9h5v12M9 8h2M9 12h2M9 16h2"
CLOCK = "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M12 7v5l4 2"
TICK = "M4 12l5 5 11-11"
BLUE = "#176ae7"
GROUPS = ["All applications", "Draft", "Awaiting approval", "Submitted", "Completed"]
VIEWS = {
    "progress": "In progress",
    "pending": "Pending approvals",
    "submitted": "Submitted · simulated",
}
SIZE = 5


def header(rows: list[portal.ApplicationRow]) -> None:
    left, right = st.columns([2.6, 1], vertical_alignment="center")
    with left:
        st.html(f"""<div class="ap-title">{ui.icon(FILE, BLUE)}<div><h1>Applications</h1>
            Manage tender applications from draft to simulated submission.</div></div>""")
    with right, st.container(key="ap-new"):
        st.page_link(
            "pages/Opportunities.py",
            label="Prepare New Application",
            icon=":material/add:",
            width="stretch",
        )
    cards = [
        ("Total applications", len(rows), FILE, BLUE),
        (
            "Draft",
            sum(r.group == "Draft" for r in rows),
            "M4 20l1-5L17 3l4 4L9 19zM14 6l4 4",
            "#bd7300",
        ),
        ("Awaiting approval", sum(r.group == "Awaiting approval" for r in rows), CLOCK, "#bd7300"),
        (
            "Submitted",
            sum(r.group == "Submitted" for r in rows),
            "M2 10 22 2 14 22 10 14 2 10 M10 14 22 2",
            "#008fa8",
        ),
        ("Awarded", sum(r.status == "Awarded" for r in rows), TICK, "#00904a"),
    ]
    html = "".join(
        f'<div><i style="background:{color}19">{ui.icon(path, color)}</i>'
        f"<span><b>{count}</b>{label}</span></div>"
        for label, count, path, color in cards
    )
    st.html(f'<div class="ap-stats">{html}</div>')


def pill(status: str) -> str:
    tone = {
        "Draft": "blue",
        "Awaiting approval": "purple",
        "Submitted": "green",
        "Awarded": "green",
        "Eligible": "green",
        "Needs input": "amber",
    }.get(status, "neutral")
    return f'<span class="ap-pill {tone}">{escape(status)}</span>'


def filtered(rows: list[portal.ApplicationRow]) -> list[portal.ApplicationRow]:
    labels = {g: f"{g} ({sum(r.group == g for r in rows)})" for g in GROUPS}
    labels[GROUPS[0]] = GROUPS[0]
    group = st.segmented_control(
        "Application status",
        GROUPS,
        default=GROUPS[0],
        required=True,
        format_func=labels.__getitem__,
        label_visibility="collapsed",
        width="stretch",
        wrap=True,
    )
    with st.container(horizontal=True, key="ap-search"):
        query = (
            st.text_input(
                "Search applications",
                placeholder="Title, reference or issuer",
                icon=":material/search:",
                label_visibility="collapsed",
            )
            .casefold()
            .strip()
        )
        with st.popover("Filter", icon=":material/filter_alt:"):
            issuer = st.selectbox(
                "Issuer",
                sorted({r.opportunity.tender.issuer for r in rows}),
                index=None,
                placeholder="All issuers",
            )
            province = st.selectbox(
                "Province",
                sorted(
                    {r.opportunity.tender.province for r in rows if r.opportunity.tender.province}
                ),
                index=None,
                placeholder="All provinces",
            )
        order = st.selectbox(
            "Sort by",
            ["Last updated", "Closing date", "Tender title"],
            width=145,
            label_visibility="collapsed",
        )
    result = []
    for row in rows:
        tender = row.opportunity.tender
        if group != GROUPS[0] and row.group != group:
            continue
        if (issuer and tender.issuer != issuer) or (province and tender.province != province):
            continue
        if query in f"{tender.title} {tender.reference} {tender.issuer}".casefold():
            result.append(row)
    if order == "Closing date":
        result.sort(key=lambda r: r.opportunity.tender.closes_at)
    elif order == "Tender title":
        result.sort(key=lambda r: r.opportunity.tender.title.casefold())
    return result


def listing(rows: list[portal.ApplicationRow]) -> portal.ApplicationRow | None:
    matches = filtered(rows)
    if not rows:
        st.info("No applications in this view.")
        return None
    if not matches:
        st.info("No matching applications. Change the status or clear the filters.")
        return None
    pages = (len(matches) + SIZE - 1) // SIZE

    def move(delta: int) -> None:
        st.session_state.ap_page = page + delta

    page = min(st.session_state.get("ap_page", 0), pages - 1)
    start = page * SIZE
    visible = matches[start : start + SIZE]
    selected = next((r for r in visible if r.app.id == st.session_state.get("ap_id")), visible[0])
    st.html(
        '<div class="ap-row ap-labels"><b>Tender</b><b>Reference</b><b>Status</b>'
        "<b>Last updated</b></div>"
    )
    for row in visible:
        tender = row.opportunity.tender
        date, time = ui.stamp(row.app.updated_at).split(" · ")
        active = "active" if row == selected else ""
        with st.container(key=f"ap-row-{row.app.id}"):
            st.html(f"""<div class="ap-row {active}"><div class="ap-tender">
                {ui.icon(BUILDING, BLUE)}<div><b>{escape(tender.title)}</b><br>
                {escape(tender.issuer)}</div></div>
                <span>{escape(tender.reference)}</span><div>{pill(row.status)}</div>
                <span>{date}<br>{time}</span></div>""")
            st.button(
                f"Select {tender.reference} · {row.app.id}",
                key=f"select-{row.app.id}",
                on_click=st.session_state.update,
                args=({"ap_id": row.app.id},),
            )
    with st.container(horizontal=True, vertical_alignment="center"):
        st.caption(f"Showing {start + 1}-{start + len(visible)} of {len(matches)} applications")
        if pages > 1:
            st.button("Previous", disabled=page == 0, on_click=move, args=(-1,))
            st.badge(f"{page + 1} / {pages}")
            st.button("Next", disabled=page + 1 == pages, on_click=move, args=(1,))
    return selected


def overview(row: portal.ApplicationRow, version: m.ApplicationVersion | None, action: str) -> None:
    tender = row.opportunity.tender
    amount = tender.estimated_value
    facts = [
        (
            "Closing date",
            ui.stamp(tender.closes_at).split(" · ")[0],
            "M4 5h16v16H4zM4 10h16M8 3v4M16 3v4",
        ),
        (
            "Estimated value",
            f"R{amount:,.2f}" if amount is not None else "Not specified",
            "M4 6a8 3 0 1 1 16 0 8 3 0 1 1-16 0M4 6v12a8 3 0 0 0 16 0V6M4 12a8 3 0 0 0 16 0",
        ),
        (
            "Location",
            escape(tender.province or "Not specified"),
            "M12 22Q4 14 4 9a8 8 0 1 1 16 0Q20 14 12 22M15 9a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
        ),
        ("Eligibility", pill(row.opportunity.eligibility), "M3 3h9l10 10-9 9L3 12zM8 8h.1"),
    ]
    info = "".join(
        f"<div>{ui.icon(icon, '#435d82')}<span>{label}<b>{value}</b></span></div>"
        for label, value, icon in facts
    )
    st.html(f'<div class="ap-facts">{info}</div>')
    steps = ["Discovered", "Evaluated", "Prepared", "Approval", "Submitted"]
    complete = [
        True,
        bool(row.app.assessment_ids or version),
        bool(version),
        bool(row.receipt),
        bool(row.receipt),
    ]
    track = ""
    for label, done in zip(steps, complete, strict=True):
        tone = (
            "done"
            if done
            else "current"
            if label == "Approval" and row.status == "Awaiting approval"
            else ""
        )
        track += f'<div class="{tone}"><i>{"✓" if done else ""}</i>{label}</div>'
    person = ui.icon(
        "M4 21v-3a4 4 0 0 1 4-4h8a4 4 0 0 1 4 4v3M16 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0", "#673de8"
    )
    st.html(f"""<div class="ap-progress"><b>Application progress</b><div>{track}</div></div>
        <div class="ap-action">{person}
        <div><b>Next action</b>{escape(action)}</div></div>""")


def documents(version: m.ApplicationVersion) -> None:
    content = download_package(version.id)
    st.download_button(
        "Download editable package",
        content,
        file_name=f"draft-{version.application_id}-v{version.revision}.zip",
        mime="application/zip",
        icon=":material/download:",
        on_click="ignore",
    )
    parts = portal.archive_preview(content)
    if parts:
        path = st.selectbox("Draft preview", list(parts))
        with st.container(height=290):
            st.text(parts[path])
    with st.expander("Supporting evidence"):
        for row in version.report:
            st.text(row.requirement)
            for ref in row.supporting_evidence or ("No supporting documents recorded",):
                st.text(ref)


def next_action(
    row: portal.ApplicationRow, version: m.ApplicationVersion | None, view: portal.Snapshot | None
) -> str:
    action = (
        "Review the draft and its supporting documents."
        if version
        else "Inspect the workflow in Agent Activity."
    )
    if version and version.id != row.app.latest_version_id:
        return "Viewing a historical draft. Select the latest version to review decisions."
    if view:
        action = view.state.get("prompt", {}).get("required_action", action)
    elif row.responses:
        action = (
            " ".join(row.responses[0].next_steps)
            or "Review the latest simulated response in Notifications."
        )
    elif row.receipt:
        action = "Monitor Notifications for simulated responses."
    elif row.status == "Withdrawn":
        action = "This application was withdrawn. Review its activity history."
    return action


def report(version: m.ApplicationVersion | None) -> None:
    if version:
        st.badge(
            "Checks passed at generation" if version.ready else "Missing information",
            color="green" if version.ready else "orange",
        )
        for item in version.report:
            with st.expander(
                f"{item.classification.title()} · {item.status}",
                expanded=item.status == "unresolved",
            ):
                st.text(item.requirement)
                st.text(item.citation)
                if item.deficiency:
                    st.text(item.deficiency)
                    st.text(item.corrective_action)
    else:
        st.info("No saved validation report.")


def activity_log(
    row: portal.ApplicationRow, data: portal.Summary, runs: list[m.AgentExecution]
) -> None:
    app = row.app
    st.text(f"Application {app.id}")
    if row.receipt:
        st.success(f"Simulated receipt · {row.receipt.simulated_receipt}")
    for event in row.responses:
        st.text(f"Simulated response · {event.status.value} · {event.summary}")
    ids = {r.id for r in runs}
    for record in data.events:
        if record.execution_id in ids:
            st.text(f"{ui.stamp(record.created_at)} · {record.summary or record.kind.value}")
    st.page_link("pages/Activity.py", label="Agent Activity", icon=":material/monitoring:")


@st.dialog("Review requested information", width="large")
def review_dialog(view: portal.Snapshot) -> None:
    with ui.guard():
        ui.intervention(view)


def controls(
    row: portal.ApplicationRow, version: m.ApplicationVersion | None, view: portal.Snapshot | None
) -> None:
    app = row.app
    tender = row.opportunity.tender
    if version and version.id != app.latest_version_id:
        st.info("Historical version. Return to the latest version for decisions.")
    elif view and view.state.get("task") == "input":
        if st.button(
            "Review requested information",
            icon=":material/checklist:",
            type="primary",
            width="stretch",
        ):
            review_dialog(view)
    elif view:
        choices = view.state.get("prompt", {}).get("available_decisions", [])
        label = "Review & Approve" if "approve" in choices else "Review requested information"
        with st.popover(label, icon=":material/checklist:", type="primary", width="stretch"):
            ui.intervention(view)
    elif row.receipt:
        st.page_link(
            "pages/3_Notifications.py",
            label="View simulated responses",
            icon=":material/notifications:",
        )
    with st.container(horizontal=True):
        if version:
            st.caption(f"Version {version.revision} · Simulation only")
        st.link_button("Source notice", str(tender.source_url), icon=":material/open_in_new:")


@st.dialog("Add supporting documents", width="large")
def add_documents(view: portal.Snapshot) -> None:
    with ui.guard():
        st.caption(
            "New files are saved to Documents for independent verification. "
            "Adding files restarts review on this application and clears previous approvals."
        )
        with st.form(f"add-files-{view.interrupt_id}", enter_to_submit=False):
            files = review_inputs.uploads(view.interrupt_id)
            token = st.text_input("Reviewer token", type="password", autocomplete="off")
            if st.form_submit_button("Save and recheck", type="primary"):
                changes = corrections.Changes(uploads=files)
                with st.spinner("Saving and rechecking this application…"):
                    state = review_inputs.submit(view, token, (), changes)
                    if state:
                        ui.result(state)


def file_panel(
    row: portal.ApplicationRow, version: m.ApplicationVersion | None, view: portal.Snapshot | None
) -> None:
    if (
        view
        and "provide_information" in view.state.get("prompt", {}).get("available_decisions", [])
        and st.button("Add supporting documents", icon=":material/upload_file:")
    ):
        add_documents(view)
    if row.review_files:
        st.subheader("Files added during review")
        st.caption("Check Supporting evidence for the files used in this draft.")
        for doc in row.review_files:
            st.text(f"{doc.name} · v{doc.revision} · {doc.status.value.title()}")
            if doc.sha256 and st.toggle("View file", key=f"review-{row.app.id}-{doc.id}"):
                preview = portal.open_document(doc)
                if preview.text is None:
                    st.image(preview.original, width="stretch")
                else:
                    with st.container(height=190):
                        st.text(preview.text)
    if version:
        documents(version)
    else:
        st.info("No saved package.")
    st.page_link(
        "pages/1_Documents.py", label="Open document library", icon=":material/folder_open:"
    )


def details(row: portal.ApplicationRow, data: portal.Summary) -> None:
    app = row.app
    tender = row.opportunity.tender
    st.html(f"""<div class="ap-detail">{ui.icon(FILE, BLUE)}<div><b>{escape(tender.title)}</b>
        {escape(tender.issuer)} · {escape(tender.reference)}<br>{pill(row.status)}</div></div>""")
    _, versions = draft_catalogue()
    history = sorted(
        [v for v in versions if v.application_id == app.id], key=lambda v: v.revision, reverse=True
    )
    version = history[0] if history else None
    if len(history) > 1:
        version = st.selectbox(
            "Validation history",
            history,
            key=f"history-{app.id}-{app.latest_version_id}",
            format_func=lambda v: f"Version {v.revision} · {ui.stamp(v.created_at)} SAST",
        )
    runs = [r for r in data.runs if r.application_id == app.id]
    run = next((r for r in runs if r.agent == "supervisor"), None)
    view = None
    if (
        run
        and run.status == m.ExecutionStatus.INTERRUPTED
        and version
        and version.id == app.latest_version_id
    ):
        snapshot = portal.inspect(run)
        if snapshot.state.get("version_id") == str(version.id) and snapshot.interrupt_id:
            view = snapshot
    summary, checklist, files, activity = st.tabs(
        ["Overview", "Checklist", "Documents", "Activity"]
    )
    with summary:
        overview(row, version, next_action(row, version, view))
    with checklist:
        report(version)
    with files:
        file_panel(row, version, view)
    with activity:
        activity_log(row, data, runs)
    controls(row, version, view)


def applications() -> None:
    st.html(Path(__file__).parents[1] / "applications.css")
    data = portal.overview()
    rows = portal.application_rows(data)
    header(rows)
    view = st.query_params.get("view", "")
    if view in VIEWS:
        with st.container(horizontal=True):
            st.badge(VIEWS[view])
            st.page_link("pages/2_Applications.py", label="Show all applications")
        ids = {a.id for a in data.application_group(view)}
        rows = [r for r in rows if r.app.id in ids]
    left, right = st.columns([1.5, 1])
    with left, st.container(key="ap-list"):
        selected = listing(rows)
    with right, st.container(key="ap-panel"):
        if selected:
            details(selected, data)
        else:
            st.subheader("Application overview")
            st.caption("Select a tender to see its progress, checklist, documents and activity.")
            if not data.applications:
                st.info("Choose Prepare New Application to start from an opportunity.")


with ui.guard():
    applications()
