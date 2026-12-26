from zoneinfo import ZoneInfo

import streamlit as st
from pydantic import ValidationError

from tenderpilot.bootstrap import (
    StorageUnavailableError,
    download_package,
    draft_catalogue,
    prepare_draft,
)


def applications() -> None:
    st.title("Draft applications")
    tenders, versions = draft_catalogue()
    if not tenders:
        st.info("No tenders in this business catalogue.")
        return
    by_id = {item.id: item for item in tenders}
    selected = st.selectbox(
        "Tender",
        list(by_id),
        format_func=lambda key: f"{by_id[key].reference} · {by_id[key].title}",
    )
    st.caption(
        "Preparation sends profile details, requirements and selected evidence to OpenAI. "
        "Use synthetic data only. This page cannot approve or submit."
    )
    if st.button("Prepare new draft", type="primary"):
        with st.spinner("Preparing and checking the application…"):
            status = prepare_draft(selected)
        st.text(f"Workflow status: {status}")
        _, versions = draft_catalogue()
    history = [v for v in versions if v.opportunity_id == selected]
    if not history:
        st.info("No saved drafts. Check the profile, requirements and eligibility records.")
        return

    def label(index: int) -> str:
        item = history[index]
        stamp = item.created_at.astimezone(ZoneInfo("Africa/Johannesburg"))
        return f"{stamp:%d %b %Y, %H:%M} · {str(item.application_id)[:8]} · v{item.revision}"

    version = history[
        st.selectbox("Validation history (SAST)", list(range(len(history))), format_func=label)
    ]
    st.text(f"Application {version.application_id}")
    if version.ready:
        st.info("Mandatory checks passed at generation. This is an unsigned draft.")
    else:
        st.warning(
            "Unresolved mandatory checks. Review the outstanding information before approval."
        )
    st.download_button(
        "Download editable package",
        download_package(version.id),
        file_name=f"draft-{version.application_id}-v{version.revision}.zip",
        mime="application/zip",
    )
    st.subheader("Validation report")
    for row in version.report:
        with st.expander(
            f"{row.classification.title()} · {row.status}", expanded=row.status == "unresolved"
        ):
            st.text(row.requirement)
            st.text(row.citation)
            for item in row.supporting_evidence:
                st.text(item)
            if row.deficiency:
                st.text(row.deficiency)
                st.text(row.corrective_action)


try:
    applications()
except (StorageUnavailableError, ValidationError, LookupError):
    st.error("Check the workspace, migrations, chat model and API key settings.")
