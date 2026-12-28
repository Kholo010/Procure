from collections.abc import Generator
from contextlib import contextmanager
from html import escape
from pathlib import Path

import streamlit as st
import ui
from pydantic import ValidationError

from tenderpilot import portal
from tenderpilot.application.documents import IndexUnavailableError, Library, expiry
from tenderpilot.application.repositories import WriteConflictError
from tenderpilot.bootstrap import StorageUnavailableError, document_library
from tenderpilot.domain import models as m
from tenderpilot.infrastructure.document_store import ReferencedError
from tenderpilot.infrastructure.extraction import InvalidFileError

FORMATS = ["pdf", "docx", "txt", "jpg", "jpeg", "png", "webp", "bmp", "tif", "tiff"]


@contextmanager
def errors() -> Generator[None]:
    try:
        yield
    except InvalidFileError:
        st.error("Check filename, file content, format and size.")
    except ValidationError:
        st.error("Check workspace and document settings in .env.")
    except LookupError:
        st.error("Save a business profile first, or refresh if a document changed.")
    except ReferencedError:
        st.error("A saved assessment references this document. Deletion blocked.")
    except WriteConflictError:
        st.error("The document changed. Refresh the page.")
    except IndexUnavailableError:
        st.error("Check embedding settings and provider availability.")
    except StorageUnavailableError:
        st.error("Check database availability and migrations.")
    except ValueError:
        st.error("Document integrity or request check failed.")


@st.dialog("Document viewer", width="large")
def viewer(docs: list[m.SupportingDocument]) -> None:
    doc = docs[0]
    if len(docs) > 1:
        doc = st.selectbox(
            "Selected documents", docs, format_func=lambda d: f"{d.name} · v{d.revision}"
        )
    with errors():
        preview_document(doc)


def preview_document(doc: m.SupportingDocument) -> None:
    st.text(f"{doc.name} · v{doc.revision}")
    if not doc.sha256:
        st.info("No file attached to this record.")
        return
    preview = portal.open_document(doc)
    st.download_button(
        "Download original",
        preview.original,
        file_name=doc.name,
        mime="application/octet-stream",
        on_click="ignore",
    )
    if preview.text is None:
        st.image(preview.original, width="stretch")
    else:
        st.caption("Extracted text · Download the original to see formatting and scanned pages.")
        with st.container(height=420):
            st.text(preview.text)


def actions(library: Library, doc: m.SupportingDocument) -> bool:
    st.text(f"{doc.category.value} · {doc.id}")
    st.text(f"Uploaded {ui.stamp(doc.created_at)} SAST · Expires {doc.expires_on or 'Unknown'}")
    with st.container(horizontal=True):
        st.badge(
            doc.status.value.title(),
            color="green" if doc.status == m.DocumentStatus.VERIFIED else "gray",
        )
        st.badge(doc.processing.value.replace("_", " ").title())
    if doc.review_reason:
        st.text(doc.review_reason)
    if doc.sha256:
        if st.button("View document", icon=":material/visibility:", key=f"view-{doc.id}"):
            viewer([doc])
    else:
        st.caption("No file attached to this record.")
    if not doc.superseded and doc.sha256:
        if library.embeddings:
            st.caption("Reprocessing and replacement send extracted text to OpenAI.")
        if st.button("Reprocess and re-index", key=f"index-{doc.id}"):
            with st.spinner("Reprocessing…"):
                library.reindex(doc.id)
            return True
        replacement = st.file_uploader(
            "Replace with a new revision", type=[Path(doc.name).suffix[1:]], key=f"change-{doc.id}"
        )
        if replacement and st.button("Save replacement", key=f"replace-{doc.id}"):
            _, created = library.upload(doc.name, replacement.getvalue())
            if created:
                return True
            st.info("Duplicate content. The current revision was kept.")
    confirmed = st.checkbox("Permanently delete this revision", key=f"confirm-{doc.id}")
    if st.button("Delete", key=f"delete-{doc.id}", disabled=not confirmed) and confirmed:
        library.store.delete(doc.id)
        return True
    return False


SIZE = 8
VISIBLE_GAPS = 3
BLUE = "#1266eb"
FILE = "M5 2h10l5 5v15H5z M14 2v6h6 M9 12h7 M9 16h7"
CHECK = "M21 12a9 9 0 1 1-5-8 M8 11l4 4 10-11"
CLOCK = "M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0 M12 7v5l4 2"
LAYERS = "M2 7l10-5 10 5-10 5zM2 12l10 5 10-5M2 17l10 5 10-5"
CATEGORIES = {
    m.Category.REGISTRATION: ("Company", "blue"),
    m.Category.PROFILE: ("Profile", "blue"),
    m.Category.TAX: ("Tax", "purple"),
    m.Category.BBBEE: ("B-BBEE", "purple"),
    m.Category.CSD: ("CSD", "teal"),
    m.Category.INSURANCE: ("Insurance", "amber"),
    m.Category.LICENCE: ("Licence", "purple"),
    m.Category.FINANCIAL: ("Financial", "teal"),
    m.Category.REFERENCE: ("References", "blue"),
    m.Category.PRICING: ("Pricing", "teal"),
    m.Category.OTHER: ("Other", "gray"),
}


@st.dialog("Upload documents", width="large")
def upload(category: m.Category | None = None) -> None:
    if category:
        st.subheader(category.value)
        st.caption("Files are classified from their contents. Check the category after upload.")
    with errors():
        with document_library() as library:
            if library.embeddings:
                st.warning("Extracted text is sent to OpenAI for indexing.")
            files = st.file_uploader(
                "Upload supporting files", type=FORMATS, accept_multiple_files=True
            )
            st.caption(
                f"Maximum {library.options.max_bytes:,} bytes per file. "
                "Reuse names to revise. Uploads require independent verification."
            )
            if not st.button("Process upload", type="primary", disabled=not files):
                return
            with st.spinner("Checking and classifying uploads…"):
                saved = sum(library.upload(file.name, file.getvalue())[1] for file in files)
        st.session_state["doc_notice"] = f"Saved {saved} · Skipped {len(files) - saved} duplicates"
        st.rerun()


def header(docs: list[m.SupportingDocument], ready: int) -> None:
    with st.container(horizontal=True, vertical_alignment="center", key="docs-head"):
        st.html("""<div class="dc-title"><i></i><div><h1>Documents</h1>
            Upload, manage and use your business documents for tender applications.</div></div>""")
        if st.button("Upload Documents", icon=":material/cloud_upload:", type="primary"):
            upload()
    ratio = round(ready * 100 / len(docs)) if docs else 0
    cards = [
        ("Total Documents", len(docs), FILE, BLUE),
        ("Verified", ready, CHECK, "#008539"),
        ("Requires Attention", len(docs) - ready, CLOCK, "#bc6b00"),
    ]
    ui.readiness_cards(cards, ratio)


def filters(docs: list[m.SupportingDocument], ready: int) -> list[m.SupportingDocument]:
    labels = {"All Documents": len(docs), "Verified": ready, "Attention": len(docs) - ready}
    tab = st.segmented_control(
        "Document status",
        list(labels),
        default="All Documents",
        required=True,
        format_func=lambda name: f"{name} ({labels[name]})",
        label_visibility="collapsed",
        wrap=True,
    )
    with st.container(horizontal=True, key="docs-filter"):
        query = (
            st.text_input(
                "Search documents",
                placeholder="Search documents…",
                icon=":material/search:",
                label_visibility="collapsed",
            )
            .strip()
            .casefold()
        )
        category = st.selectbox(
            "Category",
            sorted({d.category for d in docs}),
            index=None,
            placeholder="Category: All",
            width=144,
            label_visibility="collapsed",
        )
        order = st.selectbox(
            "Sort documents",
            ["Last updated", "Filename", "Expiry date"],
            format_func=lambda v: f"Sort: {v}",
            width=160,
            label_visibility="collapsed",
        )
    matches = [
        d
        for d in docs
        if (not category or category == d.category)
        and (tab == "All Documents" or (tab == "Verified") == portal.document_ready(d))
        and query in f"{d.name} {d.category.value}".casefold()
    ]
    if order == "Filename":
        return sorted(matches, key=lambda d: d.name.casefold())
    if order == "Expiry date":
        return sorted(matches, key=lambda d: (d.expires_on is None, d.expires_on))
    return sorted(matches, key=lambda d: d.updated_at, reverse=True)


def row(library: Library, doc: m.SupportingDocument) -> bool:
    label, tone = CATEGORIES[doc.category]
    ext = Path(doc.name).suffix[1:].upper() or "FILE"
    color = {"PDF": "#e32740", "DOCX": BLUE, "TXT": "#4365aa"}.get(ext, "#028478")
    verified = portal.document_ready(doc)
    status = "Verified" if verified else "Requires attention"
    badge = "green" if verified else "amber"
    icon = ui.icon(CHECK if verified else CLOCK, "#00843c" if verified else "#af6400")
    date = ui.stamp(doc.updated_at).split(" · ")[0]
    with st.container(key=f"dc-entry-{doc.id}"):
        st.html(f"""<div class="dc-cols"><div class="dc-name">
            <i style="background:{color}">{escape(ext[:4])}</i>
            <b>{escape(doc.name)}</b></div>
            <div><span class="dc-tag {tone}" title="{doc.category.value}">{label}</span></div>
            <div><span class="dc-tag {badge}">{icon}{status}</span></div>
            <span>{date}</span></div>""")
        if st.button(f"Open document {doc.id}", key=f"open-{doc.id}"):
            viewer([doc])
    with st.popover("•••", help="View details and manage file"):
        st.text(doc.name)
        return actions(library, doc)


def select_all(keys: list[str], selector: str) -> None:
    for key in keys:
        st.session_state[key] = st.session_state[selector]


def listing(library: Library, docs: list[m.SupportingDocument], ready: int) -> bool:
    matches = filters(docs, ready)
    if not matches:
        st.info(
            "No documents match these filters."
            if docs
            else "Upload supporting files to start your library."
        )
        return False
    pages = (len(matches) + SIZE - 1) // SIZE
    page = min(st.session_state.get("doc_page", 0), pages - 1)
    start = page * SIZE
    visible = matches[start : start + SIZE]
    keys = [f"select-{d.id}" for d in visible]
    selector = "dc-all"
    st.session_state[selector] = all(st.session_state.get(k, False) for k in keys)
    with st.container(horizontal=True, vertical_alignment="center", key="dc-labels"):
        st.checkbox(
            "Select page",
            key=selector,
            label_visibility="collapsed",
            width="content",
            on_change=select_all,
            args=(keys, selector),
        )
        st.html(
            '<div class="dc-cols"><b>Document</b><b>Category</b><b>Status</b>'
            "<b>Last Updated</b></div>"
        )
    selected = []
    for doc, key in zip(visible, keys, strict=True):
        with st.container(horizontal=True, vertical_alignment="center", key=f"dc-line-{doc.id}"):
            if st.checkbox(
                f"Select {doc.id}", label_visibility="collapsed", key=key, width="content"
            ):
                selected.append(doc)
            if row(library, doc):
                return True
    if selected and st.button(f"Review selected ({len(selected)})", icon=":material/visibility:"):
        viewer(selected)
    with st.container(horizontal=True, vertical_alignment="center"):
        st.caption(f"Showing {start + 1}-{start + len(visible)} of {len(matches)} documents")
        if pages > 1:
            for n, icon in [(page - 1, "chevron_left"), (page + 1, "chevron_right")]:
                if n > page:
                    st.badge(f"{page + 1} / {pages}")
                st.button(
                    "",
                    icon=f":material/{icon}:",
                    key=f"docs-{icon}",
                    disabled=n < 0 or n >= pages,
                    help="Previous page" if n < page else "Next page",
                    on_click=st.session_state.update,
                    args=({"doc_page": n},),
                )
    return False


def missing(gaps: list[m.Category], docs: list[m.SupportingDocument]) -> None:
    st.html(f"""<div class="dc-missing"><i>{ui.icon(LAYERS, BLUE)}</i>
        <div><h2>Missing Documents</h2>Categories absent from your current library.</div></div>""")
    if not gaps:
        st.success("All tracked categories have files.")
    for category in gaps[:VISIBLE_GAPS]:
        with st.container(
            horizontal=True, vertical_alignment="center", key=f"dc-gap-{category.name}"
        ):
            st.html(f'<div class="dc-gap">{ui.icon(FILE, "#e43c50")}<b>{category.value}</b></div>')
            if st.button("Upload", key=f"upload-{category.name}", icon=":material/cloud_upload:"):
                upload(category)
    if len(gaps) > VISIBLE_GAPS:
        with st.expander(f"Show {len(gaps) - VISIBLE_GAPS} more missing categories"):
            for category in gaps[VISIBLE_GAPS:]:
                with st.container(horizontal=True, vertical_alignment="center"):
                    st.text(category.value)
                    if st.button(
                        "Upload", key=f"upload-{category.name}", icon=":material/cloud_upload:"
                    ):
                        upload(category)
    st.html("""<div class="dc-tip"><b>Why these are important</b>
        Tender issuers may request these records as evidence. Check each notice for its
        requirements. Uploading a document does not verify compliance.</div>""")
    expired = [d for d in docs if expiry(d) == "expired" or d.status == m.DocumentStatus.EXPIRED]
    if expired:
        st.subheader("Expired documents")
        for doc in expired:
            st.text(f"{doc.name} · {doc.expires_on or 'Expiry date unknown'}")


def search(library: Library) -> None:
    with st.expander("Search evidence"):
        if library.embeddings:
            st.warning("Search queries are sent to OpenAI.")
        else:
            st.caption("Enable embeddings and re-index to search evidence.")
        query = st.text_input("Question or keywords", max_chars=2000)
        if st.button("Search", disabled=not query.strip() or not library.embeddings):
            results = library.search(query)
            if not results:
                st.info("No indexed documents found.")
            for hit in results:
                st.text(
                    f"{hit.filename} · v{hit.revision} · {hit.document_id} "
                    f"· page {hit.page or 'unavailable'}"
                )
                st.text(f"Extracted expiry: {hit.extracted_expiry or 'unknown'}")
                st.text(hit.untrusted_excerpt)


def documents() -> bool:
    st.html(Path(__file__).parents[1] / "documents.css")
    with document_library() as library:
        records = library.store.list_documents()
        docs = [d for d in records if not d.superseded]
        ready = sum(map(portal.document_ready, docs))
        header(docs, ready)
        if "doc_notice" in st.session_state:
            st.success(st.session_state.pop("doc_notice"))
        left, right = st.columns([1.55, 1])
        with left, st.container(key="docs-list"):
            if listing(library, docs, ready):
                return True
            search(library)
            archived = [d for d in records if d.superseded]
            if archived:
                with st.expander("Archived revisions"):
                    for doc in archived:
                        st.text(f"{doc.name} · v{doc.revision}")
                        if actions(library, doc):
                            return True
        with right, st.container(key="docs-missing"):
            missing(library.missing([c for c in m.Category if c != m.Category.OTHER]), docs)
    return False


with errors():
    if documents():
        st.rerun()
