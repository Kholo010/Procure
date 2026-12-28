from uuid import uuid4
from zoneinfo import ZoneInfo

import streamlit as st
import ui
from pydantic import ValidationError

from tenderpilot.application.repositories import WriteConflictError
from tenderpilot.application.responses import SAMPLES
from tenderpilot.bootstrap import StorageUnavailableError, inject_response, response_centre
from tenderpilot.domain.models import SubmissionRecord

ZONE = ZoneInfo("Africa/Johannesburg")


def demo(receipts: list[SubmissionRecord]) -> None:
    with st.expander("Inject a simulated response"):
        st.caption("Use fictional data only. Custom notices may be sent to OpenAI if configured.")
        receipt = st.selectbox(
            "Simulated receipt", receipts, format_func=lambda row: row.simulated_receipt
        )
        stamp = receipt.submitted_at.astimezone(ZONE)
        st.text(f"Application {receipt.application_id} · v{receipt.package_version}")
        st.caption(f"Simulated on {stamp:%d %b %Y at %H:%M SAST}")
        examples = {item.category.value: item.summary for item in SAMPLES}
        kind = st.selectbox("Notice", [*examples, "custom"])
        message = (
            examples[kind] if kind in examples else st.text_area("Fictional notice", max_chars=4000)
        )
        if kind in examples:
            st.text(message)
        if st.button("Add to simulated inbox", disabled=not message.strip()):
            key = inject_response(receipt.id, message, uuid4())
            st.success(f"Queued event {key}. Refresh after the worker processes it.")


def notifications() -> None:
    ui.heading(
        "Notifications",
        "Review simulated responses in Agent Activity. No external replies are sent.",
        "Simulation only",
    )
    if st.button("Refresh notifications"):
        st.rerun()
    receipts, rows = response_centre()
    if not receipts:
        st.info("No simulated submissions yet.")
        return
    demo(receipts)
    refs = {row.id: row.simulated_receipt for row in receipts}
    count = sum(
        bool(response.review_required and not note.reviewed_at) for note, response, _ in rows
    )
    st.subheader(f"{count} awaiting review")
    for note, response, event in rows:
        with st.container(border=True, key=f"card-{note.id}"):
            stamp = event.created_at.astimezone(ZONE)
            st.caption(f"{stamp:%d %b %Y at %H:%M SAST} · {refs[response.submission_id]}")
            st.subheader(response.status.value.replace("_", " ").capitalize())
            if response.review_required:
                if note.reviewed_at:
                    st.success("Reviewed locally")
                else:
                    st.warning("An authorised reviewer must check the original notice.")
            st.text(response.summary)
            for label, values in [
                ("Dates", response.dates),
                ("Deadlines", response.deadlines),
                ("Requested actions", response.requested_actions),
                ("Recommended next steps", response.next_steps),
            ]:
                if values:
                    st.caption(label)
                    st.text("\n".join(values))
            with st.expander("Original simulated notice and references"):
                st.text(event.message)
                st.text(
                    f"Event {event.id}\nApplication {response.application_id}"
                    f"\nWorkflow {response.workflow_id}\nFollow-up {response.follow_up_id}"
                )


try:
    notifications()
except (StorageUnavailableError, ValidationError, PermissionError, WriteConflictError):
    st.error("Check the workspace, migration and inbox configuration.")
