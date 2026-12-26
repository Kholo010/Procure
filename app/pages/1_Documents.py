import streamlit as st
from pydantic import ValidationError

from tenderpilot.application.documents import IndexUnavailableError, expiry
from tenderpilot.application.repositories import WriteConflictError
from tenderpilot.bootstrap import StorageUnavailableError, document_library
from tenderpilot.infrastructure.document_store import ReferencedError
from tenderpilot.infrastructure.extraction import InvalidFileError


def documents() -> bool:
    st.title("Supporting documents")
    st.caption("Use synthetic files only. Extracted dates and categories do not verify compliance.")
    with document_library() as library:
        if library.embeddings is None:
            st.info("Indexing is off. Enable embeddings and re-index saved files to search.")
        else:
            st.warning("Extracted text and search queries are sent to OpenAI for embedding.")
        upload = st.file_uploader(
            "Upload a business document",
            type=["pdf", "docx", "txt", "jpg", "jpeg", "png", "webp", "bmp", "tif", "tiff"],
        )
        st.caption(
            f"Limit {library.options.max_bytes:,} bytes. Reuse a filename to add a revision."
        )
        if st.button("Process upload", disabled=upload is None) and upload:
            doc, created = library.upload(upload.name, upload.getvalue())
            st.success("Saved" if created else "Duplicate content. Existing document retained.")
            st.text(f"{doc.name} · revision {doc.revision} · {doc.processing.value}")
        st.subheader("Library")
        for doc in library.store.list_documents():
            with st.expander(
                f"{doc.name} · v{doc.revision} "
                f"{'Archived' if doc.superseded else doc.processing.value}"
            ):
                st.text(f"{doc.category.value} · {doc.id}")
                st.text(
                    f"Issued {doc.issued_on or 'unknown'} "
                    f"Expires {doc.expires_on or 'unknown'} · {expiry(doc)}"
                )
                if doc.review_reason:
                    st.warning(doc.review_reason)
                if (
                    not doc.superseded
                    and doc.sha256
                    and st.button("Re-index", key=f"index-{doc.id}")
                ):
                    library.reindex(doc.id)
                    return True
                confirmed = st.checkbox("Permanently delete this revision", key=f"confirm-{doc.id}")
                if (
                    st.button("Delete", key=f"delete-{doc.id}", disabled=not confirmed)
                    and confirmed
                ):
                    library.store.delete(doc.id)
                    return True
        st.subheader("Search evidence")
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
    return False


try:
    if documents():
        st.rerun()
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
