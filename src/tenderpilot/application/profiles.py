from typing import Any
from uuid import UUID

from tenderpilot.application.repositories import Repository
from tenderpilot.domain.models import BusinessProfile, now


def save_profile(
    repository: Repository,
    business_id: UUID,
    previous: BusinessProfile | None,
    fields: dict[str, Any],
) -> BusinessProfile:
    capability = fields["capability"]
    if previous is None:
        profile = BusinessProfile.model_validate({**fields, "id": business_id})
        repository.add(profile)
        return profile
    if previous.id != business_id:
        raise PermissionError
    old = previous.capability
    merged = {**old.model_dump(), **capability}
    if merged != old.model_dump():
        merged.update(version=old.version + 1, updated_at=now())
    profile = BusinessProfile.model_validate(
        {**previous.model_dump(), **fields, "id": business_id, "capability": merged}
    )
    return repository.update(profile)
