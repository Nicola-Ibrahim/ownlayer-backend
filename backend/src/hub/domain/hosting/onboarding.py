"""Project onboarding aggregate coordinating independently owned resources."""

import re
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from urllib.parse import urlsplit
from uuid import UUID

from hub.domain.errors import DomainError
from hub.domain.hosting.blueprint import HostingBlueprint, HostingBlueprintParameters


class ProjectOnboardingStage(StrEnum):
    DRAFT = "draft"
    BLUEPRINT_SELECTED = "blueprint_selected"
    CONFIGURATION_PUBLISHING = "configuration_publishing"
    CONFIGURATION_PUBLICATION_FAILED = "configuration_publication_failed"
    CONFIGURATION_PROPOSED = "configuration_proposed"
    CONFIGURATION_ACCEPTED = "configuration_accepted"
    DELIVERY_CONFIGURING = "delivery_configuring"
    DELIVERY_CONFIGURATION_FAILED = "delivery_configuration_failed"
    DELIVERY_CONFIGURED = "delivery_configured"
    DELIVERY_DISCONNECTING = "delivery_disconnecting"
    DELIVERY_DISCONNECTION_FAILED = "delivery_disconnection_failed"


@dataclass(frozen=True, slots=True)
class ProjectOnboarding:
    id: UUID
    project_id: UUID
    organization_id: UUID
    stage: ProjectOnboardingStage
    revision: int
    source_preparation_id: UUID | None = None
    source_commit_sha: str | None = None
    blueprint: HostingBlueprint | None = None
    parameters: HostingBlueprintParameters | None = None
    configuration_pull_request_number: int | None = None
    configuration_branch: str | None = None
    configuration_pull_request_url: str | None = None
    configuration_head_commit_sha: str | None = None
    production_reviewer_ids: tuple[int, ...] = ()
    failure_code: str | None = None
    completed_at: datetime | None = None
    completion_deployment_id: UUID | None = None

    def __post_init__(self) -> None:
        if any(
            not isinstance(value, UUID)
            for value in (self.id, self.project_id, self.organization_id)
        ):
            raise DomainError("Project onboarding identities are invalid.")
        if not isinstance(self.stage, ProjectOnboardingStage):
            raise DomainError("Project onboarding stage is invalid.")
        if (
            isinstance(self.revision, bool)
            or not isinstance(self.revision, int)
            or self.revision < 0
        ):
            raise DomainError("Project onboarding revision is invalid.")
        if (self.source_preparation_id is None) != (self.source_commit_sha is None) or (
            self.source_preparation_id is not None
            and (
                not isinstance(self.source_preparation_id, UUID)
                or not isinstance(self.source_commit_sha, str)
                or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", self.source_commit_sha)
            )
        ):
            raise DomainError("Selected source revision is incomplete.")
        if (self.completed_at is None) != (self.completion_deployment_id is None):
            raise DomainError("Project onboarding completion details are incomplete.")
        if self.completed_at is not None and (
            not isinstance(self.completed_at, datetime)
            or self.completed_at.tzinfo is None
            or self.completed_at.utcoffset() is None
            or not isinstance(self.completion_deployment_id, UUID)
            or self.stage
            not in {
                ProjectOnboardingStage.CONFIGURATION_ACCEPTED,
                ProjectOnboardingStage.DELIVERY_CONFIGURING,
                ProjectOnboardingStage.DELIVERY_CONFIGURATION_FAILED,
                ProjectOnboardingStage.DELIVERY_CONFIGURED,
                ProjectOnboardingStage.DELIVERY_DISCONNECTING,
                ProjectOnboardingStage.DELIVERY_DISCONNECTION_FAILED,
            }
            or self.revision < 5
        ):
            raise DomainError("Project onboarding completion details are invalid.")
        proposal = (
            self.configuration_pull_request_number,
            self.configuration_branch,
            self.configuration_pull_request_url,
            self.configuration_head_commit_sha,
        )
        if self.stage is ProjectOnboardingStage.DRAFT:
            if (
                self.blueprint is not None
                or self.parameters is not None
                or self.source_preparation_id is not None
                or self.source_commit_sha is not None
                or self.revision != 0
                or any(value is not None for value in proposal)
                or self.production_reviewer_ids
                or self.failure_code is not None
            ):
                raise DomainError("Draft onboarding cannot contain an accepted blueprint.")
        elif self.blueprint is None or self.parameters is None or self.revision < 1:
            raise DomainError("Selected onboarding blueprint data is incomplete.")
        elif self.stage is ProjectOnboardingStage.BLUEPRINT_SELECTED and (
            any(value is not None for value in proposal)
            or self.production_reviewer_ids
            or self.failure_code is not None
        ):
            raise DomainError("Selected onboarding cannot contain a configuration proposal.")
        elif self.stage in {
            ProjectOnboardingStage.CONFIGURATION_PUBLISHING,
            ProjectOnboardingStage.CONFIGURATION_PUBLICATION_FAILED,
        } and (
            any(value is not None for value in proposal)
            or self.production_reviewer_ids
            or (self.stage is ProjectOnboardingStage.CONFIGURATION_PUBLICATION_FAILED)
            != (self.failure_code is not None)
        ):
            raise DomainError("Configuration publication state is incomplete.")
        elif self.stage in {
            ProjectOnboardingStage.CONFIGURATION_PROPOSED,
            ProjectOnboardingStage.CONFIGURATION_ACCEPTED,
            ProjectOnboardingStage.DELIVERY_CONFIGURING,
            ProjectOnboardingStage.DELIVERY_CONFIGURATION_FAILED,
            ProjectOnboardingStage.DELIVERY_CONFIGURED,
            ProjectOnboardingStage.DELIVERY_DISCONNECTING,
            ProjectOnboardingStage.DELIVERY_DISCONNECTION_FAILED,
        } and (
            isinstance(self.configuration_pull_request_number, bool)
            or not isinstance(self.configuration_pull_request_number, int)
            or self.configuration_pull_request_number < 1
            or not isinstance(self.configuration_branch, str)
            or not self.configuration_branch
            or not _is_github_pull_request_url(self.configuration_pull_request_url)
            or not isinstance(self.configuration_head_commit_sha, str)
            or not re.fullmatch(r"[0-9a-f]{40,64}", self.configuration_head_commit_sha)
            or self.revision
            < (
                5
                if self.stage
                in {
                    ProjectOnboardingStage.DELIVERY_DISCONNECTING,
                    ProjectOnboardingStage.DELIVERY_DISCONNECTION_FAILED,
                }
                else 4
                if self.stage
                in {
                    ProjectOnboardingStage.DELIVERY_CONFIGURING,
                    ProjectOnboardingStage.DELIVERY_CONFIGURATION_FAILED,
                }
                else 4
                if self.stage is ProjectOnboardingStage.DELIVERY_CONFIGURED
                else 3
                if self.stage is ProjectOnboardingStage.CONFIGURATION_ACCEPTED
                else 2
            )
        ):
            raise DomainError("Configuration proposal data is incomplete.")
        if self.stage in {
            ProjectOnboardingStage.DELIVERY_CONFIGURING,
            ProjectOnboardingStage.DELIVERY_CONFIGURATION_FAILED,
            ProjectOnboardingStage.DELIVERY_CONFIGURED,
        }:
            requires_reviewers = self.stage in {
                ProjectOnboardingStage.DELIVERY_CONFIGURING,
                ProjectOnboardingStage.DELIVERY_CONFIGURED,
            } or (
                self.stage is ProjectOnboardingStage.DELIVERY_CONFIGURATION_FAILED
                and self.failure_code != "legacy_reviewer_input_unavailable"
            )
            if (
                (requires_reviewers and not self.production_reviewer_ids)
                or len(self.production_reviewer_ids) > 6
                or any(
                    type(value) is not int or value < 1 for value in self.production_reviewer_ids
                )
                or len(set(self.production_reviewer_ids)) != len(self.production_reviewer_ids)
                or (
                    self.stage is ProjectOnboardingStage.DELIVERY_CONFIGURATION_FAILED
                    and not self.production_reviewer_ids
                    and self.failure_code != "legacy_reviewer_input_unavailable"
                )
            ):
                raise DomainError("Production reviewer identities are invalid.")
            if (self.stage is ProjectOnboardingStage.DELIVERY_CONFIGURATION_FAILED) != (
                self.failure_code is not None
            ):
                raise DomainError("Delivery configuration failure state is incomplete.")
        elif self.stage in {
            ProjectOnboardingStage.DELIVERY_DISCONNECTING,
            ProjectOnboardingStage.DELIVERY_DISCONNECTION_FAILED,
        }:
            if (
                not self.production_reviewer_ids
                or len(self.production_reviewer_ids) > 6
                or any(
                    type(value) is not int or value < 1 for value in self.production_reviewer_ids
                )
                or len(set(self.production_reviewer_ids)) != len(self.production_reviewer_ids)
            ):
                raise DomainError("Production reviewer identities are invalid.")
        elif self.production_reviewer_ids:
            raise DomainError("Production reviewers are only valid for delivery configuration.")
        if self.stage is ProjectOnboardingStage.DELIVERY_DISCONNECTION_FAILED:
            if self.failure_code is None:
                raise DomainError("Delivery disconnection failure state is incomplete.")
        elif (
            self.stage
            not in {
                ProjectOnboardingStage.CONFIGURATION_PUBLICATION_FAILED,
                ProjectOnboardingStage.DELIVERY_CONFIGURATION_FAILED,
            }
            and self.failure_code is not None
        ):
            raise DomainError("Onboarding failure details do not match its lifecycle stage.")

    @classmethod
    def start(
        cls, *, onboarding_id: UUID, project_id: UUID, organization_id: UUID
    ) -> ProjectOnboarding:
        return cls(onboarding_id, project_id, organization_id, ProjectOnboardingStage.DRAFT, 0)

    def select_blueprint(
        self,
        *,
        blueprint: HostingBlueprint,
        parameters: HostingBlueprintParameters,
        source_preparation_id: UUID | None = None,
        source_commit_sha: str | None = None,
    ) -> ProjectOnboarding:
        if (
            not isinstance(blueprint, HostingBlueprint)
            or not isinstance(parameters, HostingBlueprintParameters)
            or (source_preparation_id is None) != (source_commit_sha is None)
            or (
                source_preparation_id is not None
                and (
                    not isinstance(source_preparation_id, UUID)
                    or not isinstance(source_commit_sha, str)
                    or not re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", source_commit_sha)
                )
            )
        ):
            raise DomainError("Hosting blueprint selection is invalid.")
        if (
            self.blueprint == blueprint
            and self.parameters == parameters
            and self.source_preparation_id == source_preparation_id
            and self.source_commit_sha == source_commit_sha
        ):
            return self
        if self.stage is ProjectOnboardingStage.CONFIGURATION_PROPOSED:
            raise DomainError("Resolve the pending configuration pull request before changing it.")
        if self.stage in {
            ProjectOnboardingStage.CONFIGURATION_PUBLISHING,
            ProjectOnboardingStage.CONFIGURATION_PUBLICATION_FAILED,
            ProjectOnboardingStage.CONFIGURATION_ACCEPTED,
            ProjectOnboardingStage.DELIVERY_CONFIGURING,
            ProjectOnboardingStage.DELIVERY_CONFIGURATION_FAILED,
            ProjectOnboardingStage.DELIVERY_CONFIGURED,
            ProjectOnboardingStage.DELIVERY_DISCONNECTING,
            ProjectOnboardingStage.DELIVERY_DISCONNECTION_FAILED,
        }:
            raise DomainError("Accepted configuration cannot be changed in place.")
        return replace(
            self,
            stage=ProjectOnboardingStage.BLUEPRINT_SELECTED,
            revision=self.revision + 1,
            blueprint=blueprint,
            parameters=parameters,
            source_preparation_id=source_preparation_id,
            source_commit_sha=source_commit_sha,
            configuration_pull_request_number=None,
            configuration_branch=None,
            configuration_pull_request_url=None,
            configuration_head_commit_sha=None,
        )

    def propose_configuration(
        self,
        *,
        pull_request_number: int,
        branch: str,
        pull_request_url: str,
        head_commit_sha: str,
    ) -> ProjectOnboarding:
        if self.blueprint is None or self.parameters is None:
            raise DomainError(
                "A hosting blueprint must be selected before configuration is proposed."
            )
        if (
            isinstance(pull_request_number, bool)
            or not isinstance(pull_request_number, int)
            or pull_request_number < 1
            or not isinstance(branch, str)
            or not branch
            or not _is_github_pull_request_url(pull_request_url)
            or not isinstance(head_commit_sha, str)
            or not re.fullmatch(r"[0-9a-f]{40,64}", head_commit_sha)
        ):
            raise DomainError("Configuration pull request details are invalid.")
        proposal = (
            pull_request_number,
            branch,
            pull_request_url,
            head_commit_sha,
        )
        current = (
            self.configuration_pull_request_number,
            self.configuration_branch,
            self.configuration_pull_request_url,
            self.configuration_head_commit_sha,
        )
        if self.stage is ProjectOnboardingStage.CONFIGURATION_PROPOSED:
            if current[:3] != proposal[:3]:
                raise DomainError("A different configuration proposal is already recorded.")
            if current == proposal:
                return self
            return replace(
                self,
                revision=self.revision + 1,
                configuration_head_commit_sha=head_commit_sha,
            )
        if self.stage not in {
            ProjectOnboardingStage.BLUEPRINT_SELECTED,
            ProjectOnboardingStage.CONFIGURATION_PUBLISHING,
        }:
            raise DomainError("Configuration cannot be proposed at this onboarding stage.")
        return replace(
            self,
            stage=ProjectOnboardingStage.CONFIGURATION_PROPOSED,
            revision=self.revision + 1,
            configuration_pull_request_number=pull_request_number,
            configuration_branch=branch,
            configuration_pull_request_url=pull_request_url,
            configuration_head_commit_sha=head_commit_sha,
            failure_code=None,
        )

    def begin_configuration_publication(self) -> ProjectOnboarding:
        if self.stage is ProjectOnboardingStage.CONFIGURATION_PUBLISHING:
            return self
        if self.stage not in {
            ProjectOnboardingStage.BLUEPRINT_SELECTED,
            ProjectOnboardingStage.CONFIGURATION_PUBLICATION_FAILED,
        }:
            raise DomainError("Configuration cannot be published at this onboarding stage.")
        return replace(
            self,
            stage=ProjectOnboardingStage.CONFIGURATION_PUBLISHING,
            revision=self.revision + 1,
            failure_code=None,
        )

    def fail_configuration_publication(self, *, error_code: str) -> ProjectOnboarding:
        _require_error_code(error_code)
        if self.stage is not ProjectOnboardingStage.CONFIGURATION_PUBLISHING:
            raise DomainError("Configuration publication is not in progress.")
        return replace(
            self,
            stage=ProjectOnboardingStage.CONFIGURATION_PUBLICATION_FAILED,
            revision=self.revision + 1,
            failure_code=error_code,
        )

    def accept_merged_configuration(
        self,
        *,
        pull_request_number: int,
        branch: str,
        head_commit_sha: str,
        merged: bool,
        approved_review_count: int,
    ) -> ProjectOnboarding:
        if (
            isinstance(pull_request_number, bool)
            or not isinstance(pull_request_number, int)
            or isinstance(approved_review_count, bool)
            or not isinstance(approved_review_count, int)
            or approved_review_count < 1
            or not isinstance(merged, bool)
            or not merged
            or not isinstance(branch, str)
            or not branch
            or not isinstance(head_commit_sha, str)
            or not re.fullmatch(r"[0-9a-f]{40,64}", head_commit_sha)
            or pull_request_number != self.configuration_pull_request_number
            or branch != self.configuration_branch
        ):
            raise DomainError("Configuration requires an approved and merged pull request.")
        if self.stage in {
            ProjectOnboardingStage.CONFIGURATION_ACCEPTED,
            ProjectOnboardingStage.DELIVERY_CONFIGURED,
        }:
            if self.configuration_head_commit_sha == head_commit_sha:
                return self
            raise DomainError("Accepted configuration revision cannot be changed.")
        if self.stage is not ProjectOnboardingStage.CONFIGURATION_PROPOSED:
            raise DomainError("Configuration cannot be accepted at this onboarding stage.")
        return replace(
            self,
            stage=ProjectOnboardingStage.CONFIGURATION_ACCEPTED,
            revision=self.revision + 1,
            configuration_head_commit_sha=head_commit_sha,
        )

    def begin_delivery_configuration(
        self, *, production_reviewer_ids: tuple[int, ...]
    ) -> ProjectOnboarding:
        if (
            not isinstance(production_reviewer_ids, tuple)
            or not production_reviewer_ids
            or len(production_reviewer_ids) > 6
            or any(type(value) is not int or value < 1 for value in production_reviewer_ids)
            or len(set(production_reviewer_ids)) != len(production_reviewer_ids)
        ):
            raise DomainError("Production reviewer identities are invalid.")
        if self.stage is ProjectOnboardingStage.DELIVERY_CONFIGURING:
            if self.production_reviewer_ids != production_reviewer_ids:
                raise DomainError("A different delivery configuration is already pending.")
            return self
        if self.stage not in {
            ProjectOnboardingStage.CONFIGURATION_ACCEPTED,
            ProjectOnboardingStage.DELIVERY_CONFIGURATION_FAILED,
        }:
            raise DomainError("Delivery cannot be configured before configuration is accepted.")
        return replace(
            self,
            stage=ProjectOnboardingStage.DELIVERY_CONFIGURING,
            revision=self.revision + 1,
            production_reviewer_ids=production_reviewer_ids,
            failure_code=None,
        )

    def complete_delivery_configuration(self) -> ProjectOnboarding:
        if self.stage is not ProjectOnboardingStage.DELIVERY_CONFIGURING:
            raise DomainError("Delivery configuration is not in progress.")
        return replace(
            self,
            stage=ProjectOnboardingStage.DELIVERY_CONFIGURED,
            revision=self.revision + 1,
            failure_code=None,
        )

    def fail_delivery_configuration(self, *, error_code: str) -> ProjectOnboarding:
        _require_error_code(error_code)
        if self.stage is not ProjectOnboardingStage.DELIVERY_CONFIGURING:
            raise DomainError("Delivery configuration is not in progress.")
        return replace(
            self,
            stage=ProjectOnboardingStage.DELIVERY_CONFIGURATION_FAILED,
            revision=self.revision + 1,
            failure_code=error_code,
        )

    def record_production_deployment(
        self,
        *,
        deployment_id: UUID,
        environment_id: UUID,
        completed_at: datetime,
    ) -> ProjectOnboarding:
        if (
            not isinstance(deployment_id, UUID)
            or not isinstance(environment_id, UUID)
            or not isinstance(completed_at, datetime)
            or completed_at.tzinfo is None
            or completed_at.utcoffset() is None
        ):
            raise DomainError("Production deployment completion details are invalid.")
        if self.completed_at is not None:
            return self
        if (
            self.stage
            not in {
                ProjectOnboardingStage.CONFIGURATION_ACCEPTED,
                ProjectOnboardingStage.DELIVERY_CONFIGURING,
                ProjectOnboardingStage.DELIVERY_CONFIGURATION_FAILED,
                ProjectOnboardingStage.DELIVERY_CONFIGURED,
                ProjectOnboardingStage.DELIVERY_DISCONNECTING,
                ProjectOnboardingStage.DELIVERY_DISCONNECTION_FAILED,
            }
            or self.parameters is None
            or environment_id != self.parameters.production_environment_id
        ):
            raise DomainError("Only an accepted production deployment completes onboarding.")
        return replace(
            self,
            revision=self.revision + 1,
            completed_at=completed_at,
            completion_deployment_id=deployment_id,
        )

    def begin_delivery_disconnect(self) -> ProjectOnboarding:
        if self.stage is ProjectOnboardingStage.DELIVERY_DISCONNECTING:
            return self
        if self.stage not in {
            ProjectOnboardingStage.DELIVERY_CONFIGURED,
            ProjectOnboardingStage.DELIVERY_DISCONNECTION_FAILED,
        }:
            raise DomainError("Configured delivery is required before management disconnection.")
        return replace(
            self,
            stage=ProjectOnboardingStage.DELIVERY_DISCONNECTING,
            revision=self.revision + 1,
            failure_code=None,
        )

    def complete_delivery_disconnect(self) -> ProjectOnboarding:
        if self.stage is not ProjectOnboardingStage.DELIVERY_DISCONNECTING:
            raise DomainError("Delivery management disconnection is not in progress.")
        return replace(
            self,
            stage=ProjectOnboardingStage.CONFIGURATION_ACCEPTED,
            revision=self.revision + 1,
            production_reviewer_ids=(),
            failure_code=None,
        )

    def fail_delivery_disconnect(self, *, error_code: str) -> ProjectOnboarding:
        _require_error_code(error_code)
        if self.stage is not ProjectOnboardingStage.DELIVERY_DISCONNECTING:
            raise DomainError("Delivery disconnection is not in progress.")
        return replace(
            self,
            stage=ProjectOnboardingStage.DELIVERY_DISCONNECTION_FAILED,
            revision=self.revision + 1,
            failure_code=error_code,
        )


def _is_github_pull_request_url(value: object) -> bool:
    if not isinstance(value, str) or len(value) > 500:
        return False
    try:
        url = urlsplit(value)
        port = url.port
    except ValueError:
        return False
    path = url.path.split("/")
    return (
        url.scheme == "https"
        and url.hostname == "github.com"
        and url.username is None
        and url.password is None
        and port is None
        and not url.query
        and not url.fragment
        and len(path) == 5
        and bool(path[1])
        and bool(path[2])
        and path[3] == "pull"
        and path[4].isdigit()
        and int(path[4]) > 0
    )


def _require_error_code(value: str) -> None:
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,79}", value):
        raise DomainError("Onboarding failure code is invalid.")
