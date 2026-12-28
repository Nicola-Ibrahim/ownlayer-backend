"""Temporary and preview environment execution messages."""

from dataclasses import dataclass
from uuid import NAMESPACE_URL, UUID, uuid5

PREVIEW_DEPLOYMENT = "developers_hub.environments.deploy_preview"
PULL_REQUEST_PREVIEW_CLEANUP = "developers_hub.environments.cleanup_pull_request_preview"
ENVIRONMENT_INSTANCE_EXPIRY = "developers_hub.environments.expire_instances"
CLOSED_PULL_REQUEST_PREVIEW_SWEEP = "developers_hub.environments.cleanup_closed_pull_requests"


@dataclass(frozen=True, slots=True)
class PreviewDeploymentRequested:
    project_id: UUID
    environment_id: UUID
    build_id: UUID

    @property
    def topic(self) -> str:
        return PREVIEW_DEPLOYMENT

    @property
    def message_id(self) -> UUID:
        return uuid5(
            NAMESPACE_URL,
            f"developers-hub:preview-deployment:{self.environment_id}:{self.build_id}",
        )

    def payload(self) -> dict[str, str]:
        return {
            "project_id": str(self.project_id),
            "environment_id": str(self.environment_id),
            "build_id": str(self.build_id),
        }


@dataclass(frozen=True, slots=True)
class PullRequestPreviewCleanupRequested:
    provider_repository_id: str
    pull_request_number: int
    delivery_id: UUID

    @property
    def topic(self) -> str:
        return PULL_REQUEST_PREVIEW_CLEANUP

    @property
    def message_id(self) -> UUID:
        return self.delivery_id

    def payload(self) -> dict[str, object]:
        return {
            "provider_repository_id": self.provider_repository_id,
            "pull_request_number": self.pull_request_number,
        }
