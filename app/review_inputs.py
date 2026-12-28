from uuid import UUID

import streamlit as st
from pydantic import ValidationError

from tenderpilot import corrections, portal
from tenderpilot.application.documents import IndexUnavailableError, expiry


def found(item: corrections.Evidence, review: corrections.Review) -> None:
    req = item.requirement
    with st.container(border=True):
        st.text(f"{req.description} · {req.source_locator}")
        for doc in item.linked:
            status = "Archived" if doc.superseded else doc.status.value.title()
            if expiry(doc) == "expired":
                status = "Expired"
            st.text(f"{doc.name} · v{doc.revision} · {status} · {doc.processing.value}")
            if doc.sha256 and st.toggle("View source", key=f"source-{req.id}-{doc.id}"):
                source = portal.open_document(doc)
                if source.text is None:
                    st.image(source.original, width="stretch")
                else:
                    with st.container(height=165):
                        st.text(source.text)
        for check in item.assessments:
            st.text(
                f"Assessment · {check.status.value} · {check.evidence_locator or 'No citation'}"
            )
        if not item.linked and not item.assessments:
            st.caption("No linked documents or assessments.")
        for field in req.required_fields:
            value = getattr(review.profile, field, getattr(review.profile.capability, field, None))
            if value and field not in review.fields:
                st.text(
                    f"{field.replace('_', ' ').title()} · "
                    f"{', '.join(value) if isinstance(value, tuple) else value}"
                )


def findings(review: corrections.Review) -> None:
    st.subheader("What the agent found")
    st.text(f"{review.profile.registered_name} · Business profile v{review.profile.version}")
    for item in review.evidence:
        found(item, review)
    with st.expander("Draft evidence and citations"):
        for line in review.report:
            st.text(f"{line.requirement} · {line.status}")
            st.text(line.citation)
            for ref in line.supporting_evidence:
                st.text(ref)
    st.subheader("What's missing")
    for line in review.report:
        if line.status == "unresolved":
            st.badge(line.classification.title(), color="orange")
            st.text(line.requirement)
            st.text(line.corrective_action or line.deficiency)
    if not review.report:
        for item in review.evidence:
            if item.needs_assessment:
                st.text(
                    f"{item.requirement.description} · Current eligibility assessment required."
                )
    for name in review.fields:
        st.text(f"{name.replace('_', ' ').title()} · Missing or unverified")


def assessment(item: corrections.Evidence, key: str, changes: corrections.Changes) -> None:
    st.text(item.requirement.description)
    if not item.candidates:
        st.caption("Resolve any conflicts or verify a suitable file before confirming eligibility.")
        return
    docs = item.candidates
    selected = st.selectbox(
        "Verified supporting document",
        list(docs),
        index=None,
        format_func=lambda i: f"{docs[i].name} · v{docs[i].revision}",
        placeholder="Select a verified file",
        key=f"doc-{key}",
    )
    locator = st.text_input(
        "Evidence location", placeholder="Page, section or line", key=f"loc-{key}", max_chars=180
    )
    explanation = st.text_area(
        "How does this evidence meet the requirement?", key=f"reason-{key}", max_chars=1500
    )
    if not selected and not locator.strip() and not explanation.strip():
        return
    if not selected or not locator.strip() or not explanation.strip():
        st.warning("Complete the file, evidence location and explanation together.")
        changes.incomplete = True
        return
    changes.citations[item.requirement.id] = corrections.Citation(selected, locator, explanation)


def inputs(review: corrections.Review, key: str) -> corrections.Changes:
    changes = corrections.Changes(review.profile.version)
    st.subheader("Add missing information")
    if review.fields:
        st.caption(
            "These corrections update the company profile. Enter list items on separate lines."
        )
    for name, old in review.fields.items():
        value = st.text_area(
            name.replace("_", " ").title(),
            placeholder=old or "Enter the missing value",
            key=f"{key}-{name}",
            max_chars=3000,
        )
        if value.strip():
            changes.fields[name] = value
    for item in review.evidence:
        if item.needs_assessment:
            with st.container(border=True):
                assessment(item, f"{key}-{item.requirement.id}", changes)
    changes.uploads = uploads(key)
    changes.confirmed = st.checkbox(
        "I verified these profile values and confirm each citation meets its requirement.",
        key=f"confirmed-{key}",
    )
    return changes


def submit(
    view: portal.Snapshot, token: str, refs: tuple[UUID, ...], changes: corrections.Changes
) -> dict[str, object] | None:
    if changes.incomplete:
        return None
    if (changes.fields or changes.citations) and not changes.confirmed:
        st.warning("Confirm the profile corrections and cited evidence before continuing.")
        return None
    if not (refs or changes.fields or changes.citations or changes.uploads):
        st.warning("Add information, upload a file or select an existing correction.")
        return None
    try:
        return portal.provide_information(view, token, refs, changes)
    except ValidationError:
        st.error("Check the supplied values and file details, then try again.")
    except (ValueError, IndexUnavailableError):
        st.error(
            "Check file names, sizes, formats and indexing settings. "
            "Use Documents to replace existing files."
        )
    return None


def uploads(key: str) -> list[tuple[str, bytes]]:
    files = st.file_uploader(
        "Add supporting files",
        accept_multiple_files=True,
        type=["pdf", "docx", "txt", "jpg", "jpeg", "png", "webp", "bmp", "tif", "tiff"],
        key=f"files-{key}",
    )
    st.caption(
        "Use new filenames. Uploads are stored in Documents and require independent verification. "
        "If indexing is enabled, extracted text is sent to OpenAI."
    )
    return [(file.name, file.getvalue()) for file in files]
