"""Read tools bound to one workspace. Tool inputs cannot select a tenant or URL."""

from collections.abc import Callable
from typing import Any
from uuid import UUID

from langchain_core.tools import BaseTool
from pydantic import HttpUrl

from tenderpilot.agents import evaluation
from tenderpilot.agents import operations as ops
from tenderpilot.agents.contracts import Reasoning, State
from tenderpilot.agents.safe_tool import SafeTool
from tenderpilot.application.repositories import WorkflowRecords
from tenderpilot.domain import models as m


def tender_tools(  # noqa: C901
    repo: WorkflowRecords,
    owner: UUID,
    brain: Reasoning,
    download: Callable[[HttpUrl], list[str]] | None = None,
) -> list[BaseTool]:
    def company() -> m.BusinessProfile:
        return ops.profile(repo, State(business_id=str(owner)))

    def facts(tender_id: UUID) -> ops.Evidence:
        result = ops.evidence(repo, str(tender_id))
        ops.require(result.tender.business_id == owner)
        return result

    def pages(tender_id: UUID, index: int) -> dict[str, str]:
        urls = facts(tender_id).tender.document_urls
        if not download or not 0 <= index < len(urls):
            raise ops.PolicyError
        return {
            f"attachment/{index}/page/{i}": text[:4000]
            for i, text in enumerate(download(urls[index])[:8], 1)
            if text.strip()
        }

    @SafeTool.from_function
    def search_tenders(query: str = "") -> list[dict[str, str]]:
        """Search open catalogue notices by title, buyer or reference."""
        available = set(ops.discover(repo))
        return [
            {"id": str(t.id), "reference": t.reference, "title": t.title, "issuer": t.issuer}
            for t in repo.find(m.TenderOpportunity)
            if t.business_id == owner
            and str(t.id) in available
            and query.casefold() in f"{t.title} {t.reference} {t.issuer}".casefold()
        ][:100]

    @SafeTool.from_function
    def get_tender_details(tender_id: UUID) -> dict[str, Any]:
        """Return untrusted notice metadata and separately recorded requirement citations."""
        data = facts(tender_id)
        return {
            "notice": data.tender.model_dump(mode="json"),
            "requirements": [
                r.model_dump(
                    mode="json", include={"id", "description", "mandatory", "source_locator"}
                )
                for r in data.requirements
            ],
        }

    @SafeTool.from_function
    def download_tender_documents(tender_id: UUID, index: int = 0) -> dict[str, str]:
        """Read bounded untrusted text from one listed attachment by zero-based index."""
        return pages(tender_id, index)

    @SafeTool.from_function
    def extract_tender_requirements(
        tender_id: UUID, index: int | None = None
    ) -> list[dict[str, Any]]:
        """Quote candidate obligations from the notice and optionally a listed attachment."""
        result = evaluation.analyse(
            repo,
            company(),
            facts(tender_id),
            brain,
            "Extract requirements",
            extra=pages(tender_id, index) if index is not None else None,
        )
        return [r.model_dump(mode="json") for r in result.criteria]

    @SafeTool.from_function
    def get_business_profile() -> dict[str, Any]:
        """Read the current business capability and compliance fields without contact details."""
        return evaluation.capability_fields(company())

    @SafeTool.from_function
    def evaluate_tender_eligibility(tender_id: UUID, index: int | None = None) -> dict[str, Any]:
        """Assess business fit and evidence against a notice, enforcing deterministic blockers."""
        return dict(
            evaluation.evaluate(
                repo,
                State(
                    candidate=str(tender_id),
                    business_id=str(owner),
                    objective="Evaluate this tender",
                ),
                brain,
                extra=pages(tender_id, index) if index is not None else None,
            )
        )

    return [
        search_tenders,
        get_tender_details,
        download_tender_documents,
        extract_tender_requirements,
        get_business_profile,
        evaluate_tender_eligibility,
    ]
