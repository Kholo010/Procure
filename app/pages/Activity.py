from datetime import datetime
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

import streamlit as st
import ui

from tenderpilot import portal
from tenderpilot.domain import models as m

PULSE = "M1 13h5L10 2l4 20 3-13 2 4h4"
LIST = "M3 5h1m4 0h13M3 12h1m4 0h13M3 19h1m4 0h13"
CLOCK = "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M12 7v5l4 2"
BULB = "M9 17c0-4-4-4-4-9a7 7 0 0 1 14 0c0 5-4 5-4 9z M10 20h4m-3 3h2 M9 9l3 3 3-3m-3 3v5"
BARS = "M4 21v-7h2v7zM11 21V8h2v13zM18 21V3h2v18z"
TREND = "M2 18l7-7 4 4 8-11m-7 0h7v7"
TICK = "M5 12l5 5 9-10"
TOOLS = {
    "discover": "Discovery tool",
    "rank": "Opportunity ranking",
    "documents": "Document inventory",
    "prepare": "Document agent",
    "evaluate": "Evaluation agent",
    "submit": "Submission simulator",
    "monitor": "Response monitor",
    "resume": "Recovery handler",
    "classify_response": "Response classifier",
    "review_response": "Human review",
}
STATUS = {
    "input": "Awaiting human input",
    "review": "Awaiting draft review",
    "approval": "Awaiting approval",
    "failure": "Awaiting recovery",
}


def title(label: str, path: str, color: str = "#102549") -> str:
    return f'<div class="ac-title">{ui.icon(path, color)}{escape(label)}</div>'


def metrics(counts: tuple[int, int, int]) -> None:
    definitions = [
        (
            "Tool calls",
            "#0869e7",
            (
                "M9 3h6l1 3 3 1 2 5-2 5-3 1-1 3H9l-1-3-3-1-2-5 2-5 3-1z "
                "M16 12a4 4 0 1 1-8 0 4 4 0 1 1 8 0"
            ),
        ),
        ("Recovered errors", "#00875f", "M12 2l9 4v6q0 6-9 10-9-4-9-10V6z M8 12l3 3 5-6"),
        (
            "Checkpoints",
            "#7431dc",
            "M4 6a8 4 0 1 1 16 0 8 4 0 1 1-16 0M4 6v12a8 4 0 0 0 16 0V6M4 12a8 4 0 0 0 16 0",
        ),
    ]
    cards = []
    for (label, color, path), count in zip(definitions, counts, strict=True):
        cards.append(f"""<div class="ac-stat"><span>{ui.icon(path, color)}</span>
            <div>{label}<b>{count}</b></div></div>""")
    st.html('<div class="ac-stats">' + "".join(cards) + "</div>")


def event_row(event: m.AgentEvent) -> str:
    status = event.result_status or event.kind.value
    action = event.action or ""
    name = (
        TOOLS.get(action, "Agent")
        if event.tool_name or action in {"resume", "review_response", "classify_response"}
        else "Supervisor"
    )
    tone, symbol = "ok", TICK
    if status in {"waiting", "interrupted"}:
        tone, symbol = "wait", "M9 6v12m6-12v12"
        name = "Human review" if action in STATUS else name
    elif status in {
        "blocked",
        "failed",
        "validation",
        "permission",
        "permanent",
        "transient",
        "human_action_required",
    }:
        tone, symbol = "error", "M6 6l12 12M6 18 18 6"
    elif action == "resume" or event.attempt > 1:
        tone, symbol = "retry", "M4 11a8 8 0 1 1 2 7M4 4v7h7"
    summary = event.summary or status
    if summary == "Operation completed":
        summary = f"{(event.tool_name or action).replace('_', ' ').capitalize()} completed."
    if summary == "Assess opportunity completed.":
        summary = "Completed the opportunity assessment."
    if summary == "Prepare and validate package completed.":
        summary = "Prepared and checked the application package."
    summary = summary[:1].upper() + summary[1:]
    time = event.created_at.astimezone(ZoneInfo("Africa/Johannesburg"))
    tag = '<span class="ac-error">Error</span>' if tone == "error" else ""
    return f"""<details class="ac-event {tone}"><summary>
        <i>{ui.icon(symbol)}</i><time>{time:%H:%M:%S}</time>
        <div><b>{escape(name)}</b><small>{escape(summary.replace("_", " "))}</small></div>
        {tag}</summary><div class="ac-extra">{time:%d %b %Y} SAST · Step {event.step}
        · Attempt {event.attempt} · {event.duration_ms} ms<br>
        {escape(event.tool_name or action)} · {escape(status)}</div></details>"""


def timeline(events: list[m.AgentEvent], recommendation: str, view: portal.Snapshot) -> None:
    rows = "".join(event_row(e) for e in events) or "<p>No recorded events yet.</p>"
    if view.interrupt_id and view.timestamp:
        saved = datetime.fromisoformat(view.timestamp).astimezone(ZoneInfo("Africa/Johannesburg"))
        rows += f"""<details class="ac-event wait"><summary>
            <i>{ui.icon("M9 6v12m6-12v12")}</i><time>{saved:%H:%M:%S}</time>
            <div><b>Checkpoint manager</b><small>Workflow paused for human input.</small></div>
            </summary><div class="ac-extra">Checkpoint {escape(view.checkpoint)}</div></details>"""
    st.html(f"""<section class="ac-panel ac-history">{title("Execution Timeline", LIST)}
        <div class="ac-scroll"><div>{rows}</div></div></section>""")
    st.html(f"""<section class="ac-panel ac-advice">
        {title("Agent Recommendation", TREND, "#008581")}
        <div><i>{ui.icon(TICK)}</i><span>{escape(recommendation)}</span></div></section>""")


def show_plan(view: portal.Snapshot) -> None:
    state = view.state
    plan = state.get("execution_plan") or state.get("plan") or ["No active plan"]
    st.text("Plan  ·  " + " → ".join(plan))
    query = state.get("constraints", {})
    if query.get("provinces"):
        st.text("Provinces · " + ", ".join(query["provinces"]))
    if query.get("industry"):
        st.text("Industry · " + query["industry"])
    if state.get("selection_reason"):
        st.text(state["selection_reason"])


def details(view: portal.Snapshot, run: m.AgentExecution) -> None:
    state = view.state
    st.text(f"Workflow {run.thread_id}")
    if run.application_id:
        st.text(f"Application {run.application_id}")
    st.text(
        state.get(
            "objective",
            "Simulated response follow-up" if state.get("event_id") else "No saved objective",
        )
    )
    show_plan(view)
    st.text("Completed  ·  " + " → ".join(state.get("completed", []) or ["No recorded steps"]))
    st.text(f"Checkpoint {view.checkpoint}")
    if view.timestamp:
        st.caption(f"Saved {ui.stamp(datetime.fromisoformat(view.timestamp))} SAST")
    st.caption(f"Retry attempts · {sum(state.get('retries', {}).values())}")
    for failure in state.get("errors", []):
        st.text(f"{failure['action']} · {failure['kind']} · attempt {failure['attempt']}")
    for key, report in state.get("assessments", {}).items():
        st.text(f"Tender {key} · {report['eligibility'].replace('_', ' ')}")
        st.text(report.get("summary", report["fit"]))
        if report.get("relevance") is not None:
            st.text(f"Model relevance · {report['relevance']}%")
        for field in report.get("capabilities", []):
            st.text(f"Relevant capability · {field}")
        for citation in report.get("citations", []):
            st.text(f"Source · {citation}")
        for blocker in report.get("blockers", []):
            st.text(f"Blocker · {blocker}")
    for gap in state.get("missing", []):
        st.text(f"Outstanding · {gap}")


def status_card(run: m.AgentExecution, view: portal.Snapshot, step: str) -> None:
    state = view.state
    task = state.get("task", "")
    heading = "Human intervention required" if view.interrupt_id else f"Workflow {run.status.value}"
    action = state.get("prompt", {}).get("required_action")
    if not action:
        action = (
            "Read the simulated response in Notifications before recording review."
            if state.get("event_id") and view.interrupt_id
            else "Inspect the timeline and saved details for this run."
        )
    with st.container(key="ac-status"):
        st.html(f"""{title("Current Status", BULB, "#f19a00")}
            <div class="ac-description"><b>{escape(heading)}</b><p>{escape(action)}</p></div>""")
        if view.interrupt_id and task in {"review", "approval"}:
            st.page_link(
                "pages/2_Applications.py", label="Review application", icon=":material/assignment:"
            )
        elif view.interrupt_id:
            label = "Provide Information" if task == "input" else "Review and resume"
            with st.popover(label, type="primary", icon=":material/folder_open:"):
                if state.get("event_id"):
                    st.text(f"Notification event {state['event_id']}")
                ui.intervention(view)
        elif run.status == m.ExecutionStatus.RUNNING and run.agent == "supervisor":
            with (
                st.popover("Resume Workflow", icon=":material/refresh:", type="primary"),
                st.form("recover", clear_on_submit=True),
            ):
                token = st.text_input("Reviewer token", type="password")
                if st.form_submit_button("Recover from checkpoint"):
                    ui.result(portal.recover(run, token))
    status = "Suspended" if view.interrupt_id else run.status.value.title()
    tone = "wait" if view.interrupt_id else "normal"
    st.html(f"""<section class="ac-panel ac-meta">{title("Workflow Details", BARS, "#277fed")}
        <dl><dt>Workflow ID</dt><dd title="{run.thread_id}">{str(run.thread_id)[:8].upper()}</dd>
        <dt>Current step</dt><dd>{escape(step)}</dd>
        <dt>Started</dt><dd>{ui.stamp(run.created_at)}</dd>
        <dt>Last update</dt><dd>{ui.stamp(run.updated_at)}</dd>
        <dt>Status</dt><dd><span class="ac-chip {tone}">{escape(status)}</span></dd>
        </dl></section>""")
    with st.container(horizontal=True):
        st.button("Refresh status", icon=":material/refresh:", width="stretch")
        with st.popover("View Details", icon=":material/description:", width="stretch"):
            details(view, run)


def activity() -> None:
    st.html(Path(__file__).parents[1] / "activity.css")
    data = portal.overview()
    left, right = st.columns([1.4, 1], vertical_alignment="center")
    with left:
        st.html(f'<h1 class="ac-name">{ui.icon(PULSE, "#2586ff")}Agent Activity</h1>')
        subtitle = st.empty()
    with right, st.container(key="ac-toolbar", horizontal=True, horizontal_alignment="right"):
        badge = st.empty()
        with st.popover("Workflows", icon=":material/tune:", disabled=not data.runs):
            waiting = [r for r in data.runs if r.status == m.ExecutionStatus.INTERRUPTED]
            pending = st.toggle(f"Awaiting input only ({len(waiting)})")
            runs = waiting if pending else data.runs
            run = st.selectbox(
                "Workflow",
                runs,
                format_func=lambda r: (
                    f"{ui.stamp(r.created_at)} · {r.status.value} · {str(r.id)[:8]}"
                ),
            )
    if not run:
        subtitle.caption("No matching workflows")
        metrics((0, 0, 0))
        st.info(
            "No pending interventions."
            if data.runs
            else "Start a request on Dashboard to see its execution timeline."
        )
        return
    view = portal.inspect(run)
    events = [e for e in reversed(data.events) if e.execution_id == run.id]
    step = (
        STATUS.get(view.state.get("task", ""), "Awaiting review")
        if view.interrupt_id
        else view.state.get("task", run.status.value).replace("_", " ").title()
    )
    tone = "wait" if view.interrupt_id else "normal"
    label = step if view.interrupt_id else run.status.value.title()
    clock = ui.icon(CLOCK, "#8a5000" if view.interrupt_id else "#1557bd")
    badge.html(f'<span class="ac-chip {tone}">{clock}{escape(label)}</span>')
    subtitle.html(
        f'<div class="ac-sub">Workflow {str(run.id)[:8].upper()} &nbsp; · &nbsp; '
        f"{ui.stamp(run.created_at)} SAST</div>"
    )
    metrics(portal.activity_counts(run, view, events))
    recommendation = view.state.get("selection_reason") or " ".join(
        view.state.get("next_steps", [])
    )
    if not recommendation:
        recommendation = (
            "Review the outstanding items in View Details before resuming."
            if view.interrupt_id
            else "Check the latest event and workflow details for next steps."
        )
    left, right = st.columns([1.4, 1])
    with left:
        timeline(events, recommendation, view)
    with right:
        status_card(run, view, step)


with ui.guard():
    activity()
