"""Explicit, read-only public search and local catalogue import without an LLM."""

import json
import sys

from tenderpilot.application.discovery import persist
from tenderpilot.bootstrap import Workspace, repository
from tenderpilot.domain.models import BusinessProfile


def main() -> None:
    workspace = Workspace()
    owner = workspace.business_id
    if workspace.tenderpilot_demo or workspace.tender_source == "catalogue":
        msg = "Choose a public TENDER_SOURCE and disable demo mode before importing."
        raise SystemExit(msg)
    with repository(owner) as repo:
        if not repo.get(BusinessProfile, owner):
            msg = "Save a business profile before importing."
            raise SystemExit(msg)
    result = workspace.refresh(owner)
    with repository(owner) as repo:
        persist(repo, result)
    sys.stdout.write(
        json.dumps(
            {
                "source": workspace.tender_source,
                "distinct_notices": len(result.items),
                "errors": result.errors,
                "page_limit_reached": result.truncated,
            }
        )
        + "\n"
    )
    if result.errors and not result.items:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
