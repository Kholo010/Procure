from base64 import b64encode
from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime
from html import escape
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import review_inputs
import streamlit as st
from psycopg import Error
from pydantic import ValidationError

from tenderpilot import portal
from tenderpilot.application.repositories import WriteConflictError
from tenderpilot.bootstrap import StorageUnavailableError

if TYPE_CHECKING:
    from tenderpilot.corrections import Review
    from tenderpilot.domain.models import HumanDecision


def stamp(value: datetime) -> str:
    return value.astimezone(ZoneInfo("Africa/Johannesburg")).strftime("%d %b %Y · %H:%M")


def icon(path: str, color: str = "white") -> str:
    svg = f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none"
        stroke="{color}" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round">
        <path d="{path}"/></svg>"""
    encoded = b64encode(svg.encode()).decode()
    return f'<img alt="" width="21" height="21" src="data:image/svg+xml;base64,{encoded}">'


def brand() -> None:
    mark = icon("M2 10 22 2 14 22 10 14 2 10 M10 14 22 2")
    st.html(
        f'<div class="tp-brand"><span class="tp-mark">{mark}</span>'
        "<span>TenderPilot <b>AI</b></span></div>"
    )


def heading(title: str, subtitle: str, badge: str = "") -> None:
    tag = f'<span class="tp-pill blue">{escape(badge)}</span>' if badge else ""
    st.html(
        f'<div class="tp-heading"><div><h1>{escape(title)}</h1>'
        f'<div class="tp-sub">{escape(subtitle)}</div></div>{tag}</div>'
    )


@contextmanager
def guard() -> Generator[None]:
    try:
        yield
    except (StorageUnavailableError, Error, ValidationError):
        st.error(
            "Check BUSINESS_ID, database migrations and provider settings in .env. See README."
        )
    except portal.ops.ExistingApplicationError:
        st.warning("An application already exists. Review or add documents in Applications.")
        st.page_link(
            "pages/2_Applications.py", label="Open Applications", icon=":material/assignment:"
        )
    except (WriteConflictError, portal.ops.PolicyError):
        st.warning("The request is stale or not permitted. Refresh and check the workflow status.")
    except PermissionError:
        st.error("Reviewer authentication failed. Check your private REVIEWER_TOKEN.")
    except LookupError:
        st.warning("No matching record. Choose a tender in Opportunities or check the workspace.")


def result(state: dict[str, Any]) -> None:
    st.session_state["last_run"] = state["workflow_id"]
    st.session_state["notice"] = f"Workflow {state['status']} · {state['workflow_id']}"
    st.rerun()


def launch(objective: str, target: UUID | None = None, *, simulate: bool = False) -> None:
    with st.spinner("Running the workflow and saving progress…"):
        key = st.session_state.setdefault("command", uuid4())
        try:
            outcome = portal.start(objective, key, target, simulate=simulate)
        finally:
            st.session_state.pop("command", None)
        result(outcome)


def intervention(view: portal.Snapshot) -> None:
    if not view.interrupt_id:
        return
    state = view.state
    prompt = state.get("prompt", {})
    if state.get("event_id"):
        st.warning("Read the original in Notifications. Recording review sends no response.")
        choices = ["approve"]
        approval = "Record local review"
    elif prompt:
        st.warning(prompt["required_action"])
        st.caption(f"Request {prompt['request_id']} · Version {prompt['application_version']}")
        if prompt["digest"] and state["task"] != "input":
            st.text(f"SHA-256  {prompt['digest']}")
        choices = prompt["available_decisions"]
        approval = (
            "Approve simulated submission"
            if state["task"] == "approval"
            else "Approve draft review"
        )
    else:
        st.info("This older checkpoint requires a new workflow.")
        return
    review = (
        portal.input_review(view)
        if state.get("task") == "input" and state.get("target") and "provide_information" in choices
        else None
    )
    if review:
        review_inputs.findings(review)
    decision_form(view, choices, approval, review)


def decision_form(
    view: portal.Snapshot, choices: list[str], approval: str, review: "Review | None"
) -> None:
    with st.form(
        f"decision-{view.interrupt_id}", clear_on_submit=not review, enter_to_submit=False
    ):
        changes = review_inputs.inputs(review, view.interrupt_id) if review else None
        corrected: list[UUID] = []
        if "provide_information" in choices:
            options = portal.correction_choices(view)
            corrected = st.multiselect(
                "Corrected records",
                list(options),
                format_func=options.__getitem__,
                help="Select saved corrections and choose Provide information.",
            )
        token = st.text_input("Reviewer token", type="password", autocomplete="off")
        with st.container(horizontal=True):
            primary = "provide_information" if review else "approve"
            for decision in sorted(choices, key=lambda choice: choice != primary):
                label = (
                    approval if decision == "approve" else decision.replace("_", " ").capitalize()
                )
                if st.form_submit_button(
                    label,
                    key=f"{view.interrupt_id}-{decision}",
                    type="primary" if decision == primary else "secondary",
                ):
                    refs = tuple(corrected) if decision == "provide_information" else ()
                    if decision == "provide_information" and changes:
                        with st.spinner("Saving evidence and checking the application…"):
                            updated = review_inputs.submit(view, token, refs, changes)
                            if updated:
                                result(updated)
                        return
                    if decision == "provide_information" and not refs:
                        st.warning("Select at least one corrected record.")
                        return
                    with st.spinner("Checking authority and restoring workflow…"):
                        result(portal.respond(view, cast("HumanDecision", decision), token, refs))


def readiness_cards(cards: list[tuple[str, int, str, str]], ratio: int) -> None:
    stats = "".join(
        f'<div><i style="background:{color}19">{icon(path, color)}</i>'
        f"<span><b>{count}</b>{name}</span></div>"
        for name, count, path, color in cards
    )
    st.html(f"""<div class="tp-stats">{stats}
        <div title="Current verified files without expiry or manual review issues">
        <i class="tp-ring" style="background:conic-gradient(#008942 {ratio}%, #e0e9ee 0)">
        <strong>{ratio}%</strong></i><span>Document Readiness</span></div></div>""")
