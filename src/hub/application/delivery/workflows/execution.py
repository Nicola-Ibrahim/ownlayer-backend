"""Trigger and manage external GitHub Actions executions."""

from __future__ import annotations

import hashlib
import json
from typing import ClassVar, Literal, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.application.interfaces.source_control import (
    GitHubDeliveryProvider,
    SourceControlQueries,
    WorkflowActionRequestAttempt,
    WorkflowActionRequestRepository,
)
from hub.application.shared.errors import HubApplicationError, ledger_unavailable
from hub.application.shared.external_execution import ExternalCall
from hub.application.source_control.repositories.queries import (
    get_repository_provider_access,
)
from identity.contracts import AuthenticatedPrincipal
from shared.mediator import AuthorizationMetadata, Command, external_command_handler


def _request_fingerprint(command: BaseModel) -> str:
    payload = command.model_dump(mode="json", exclude={"idempotency_key"})
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def _require_matching_fingerprint(actual: str, expected: str) -> None:
    if actual != expected:
        raise HubApplicationError(
            "idempotency_conflict",
            "Idempotency key was already used for a different workflow action",
            kind="conflict",
        )


class WorkflowActionExecution(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    request_id: UUID
    repository_id: UUID
    run_id: str | None
    replayed: bool = False


class TriggerWorkflowCommand(BaseModel, Command[WorkflowActionExecution]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.workflows.trigger", resource="workflow"
    )

    project_id: UUID
    repository_id: UUID
    workflow_id: str = Field(pattern=r"^[0-9]{1,20}$")
    branch: str = Field(min_length=1, max_length=255, pattern=r"^[A-Za-z0-9._/-]+$")
    inputs: dict[str, str] = Field(default_factory=dict, max_length=20)
    idempotency_key: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")


class WorkflowActionHandler:
    def __init__(
        self,
        integrations: SourceControlQueries,
        requests: WorkflowActionRequestRepository,
        github: GitHubDeliveryProvider,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self.integrations, self.requests, self.github, self.principal = (
            integrations,
            requests,
            github,
            principal,
        )

    async def _reserve(
        self,
        command: TriggerWorkflowCommand | RetryWorkflowCommand | CancelWorkflowCommand,
        *,
        action: str,
    ) -> WorkflowActionRequestAttempt:
        fingerprint = _request_fingerprint(command)
        attempt = await self.requests.reserve_workflow_action(
            project_id=command.project_id,
            repository_id=command.repository_id,
            actor_id=self.principal.user_id,
            action=action,
            idempotency_key=command.idempotency_key,
            fingerprint=fingerprint,
        )
        _require_matching_fingerprint(attempt.fingerprint, fingerprint)
        if attempt.state == "rejected":
            if attempt.failure_code is None or attempt.failure_kind is None:
                raise ledger_unavailable()
            raise HubApplicationError(
                attempt.failure_code,
                "GitHub rejected the previous workflow action request",
                kind=attempt.failure_kind,
            )
        if attempt.state == "uncertain":
            raise HubApplicationError(
                "workflow_action_outcome_unknown",
                "GitHub may have accepted the previous workflow action; verify its status "
                "before trying again",
                kind="conflict",
            )
        if attempt.state == "pending" and not attempt.created:
            raise HubApplicationError(
                "workflow_action_in_progress",
                "A matching workflow action is already in progress",
                kind="conflict",
            )
        return attempt

    async def fail_external(
        self,
        command: TriggerWorkflowCommand | RetryWorkflowCommand | CancelWorkflowCommand,
        error: Exception,
    ) -> None:
        definite_rejection = isinstance(error, HubApplicationError) and error.kind in {
            "not_found",
            "conflict",
            "invalid",
            "forbidden",
        }
        action = (
            "trigger"
            if isinstance(command, TriggerWorkflowCommand)
            else "retry"
            if isinstance(command, RetryWorkflowCommand)
            else "cancel"
        )
        attempt = await self.requests.reserve_workflow_action(
            project_id=command.project_id,
            repository_id=command.repository_id,
            actor_id=self.principal.user_id,
            action=action,
            idempotency_key=command.idempotency_key,
            fingerprint=_request_fingerprint(command),
        )
        if attempt.state in {"pending", "uncertain"}:
            if definite_rejection:
                if not isinstance(error, HubApplicationError):
                    raise ledger_unavailable()
                persisted = await self.requests.reject_workflow_action(
                    request_id=attempt.id,
                    failure_code=error.code,
                    failure_kind=cast(
                        Literal["not_found", "conflict", "invalid", "forbidden"], error.kind
                    ),
                )
            else:
                persisted = await self.requests.mark_workflow_action_uncertain(
                    request_id=attempt.id
                )
            if not persisted:
                raise ledger_unavailable()

    @staticmethod
    def _completed_replay(
        command: TriggerWorkflowCommand | RetryWorkflowCommand | CancelWorkflowCommand,
        attempt: WorkflowActionRequestAttempt,
    ) -> ExternalCall[WorkflowActionExecution]:
        async def replay() -> WorkflowActionExecution:
            return WorkflowActionExecution(
                request_id=attempt.id,
                repository_id=command.repository_id,
                run_id=attempt.run_id,
                replayed=True,
            )

        return ExternalCall(replay)

    async def _persist(self, provider_result: WorkflowActionExecution) -> WorkflowActionExecution:
        if not await self.requests.complete_workflow_action(
            request_id=provider_result.request_id,
            run_id=provider_result.run_id,
        ):
            raise ledger_unavailable()
        return provider_result


@external_command_handler(TriggerWorkflowCommand, persists_result=True)
class TriggerWorkflowHandler(WorkflowActionHandler):
    async def prepare_external(
        self, command: TriggerWorkflowCommand
    ) -> ExternalCall[WorkflowActionExecution]:
        if any(len(key) > 100 or len(value) > 1000 for key, value in command.inputs.items()):
            raise HubApplicationError(
                "workflow_input_invalid", "Workflow inputs are invalid", kind="invalid"
            )
        access = await get_repository_provider_access(
            self.integrations,
            project_id=command.project_id,
            repository_id=command.repository_id,
        )
        attempt = await self._reserve(command, action="trigger")
        if attempt.state == "completed":
            return self._completed_replay(command, attempt)
        github = self.github

        async def invoke() -> WorkflowActionExecution:
            run_id = await github.trigger_workflow(
                access.installation,
                access.slug,
                command.workflow_id,
                command.branch,
                command.inputs,
            )
            return WorkflowActionExecution(
                request_id=attempt.id,
                repository_id=command.repository_id,
                run_id=run_id,
            )

        return ExternalCall(invoke)

    async def persist_external(
        self, _command: TriggerWorkflowCommand, provider_result: WorkflowActionExecution
    ) -> WorkflowActionExecution:
        return await self._persist(provider_result)


class RetryWorkflowCommand(BaseModel, Command[WorkflowActionExecution]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.workflow_runs.retry", resource="workflow"
    )

    project_id: UUID
    repository_id: UUID
    run_id: str = Field(pattern=r"^[0-9]{1,20}$")
    idempotency_key: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")


@external_command_handler(RetryWorkflowCommand, persists_result=True)
class RetryWorkflowHandler(WorkflowActionHandler):
    async def prepare_external(
        self, command: RetryWorkflowCommand
    ) -> ExternalCall[WorkflowActionExecution]:
        access = await get_repository_provider_access(
            self.integrations,
            project_id=command.project_id,
            repository_id=command.repository_id,
        )
        attempt = await self._reserve(command, action="retry")
        if attempt.state == "completed":
            return self._completed_replay(command, attempt)
        github = self.github

        async def invoke() -> WorkflowActionExecution:
            await github.retry_workflow(access.installation, access.slug, command.run_id)
            return WorkflowActionExecution(
                request_id=attempt.id,
                repository_id=command.repository_id,
                run_id=command.run_id,
            )

        return ExternalCall(invoke)

    async def persist_external(
        self, _command: RetryWorkflowCommand, provider_result: WorkflowActionExecution
    ) -> WorkflowActionExecution:
        return await self._persist(provider_result)


class CancelWorkflowCommand(BaseModel, Command[WorkflowActionExecution]):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="delivery.workflow_runs.cancel", resource="workflow"
    )

    project_id: UUID
    repository_id: UUID
    run_id: str = Field(pattern=r"^[0-9]{1,20}$")
    idempotency_key: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._:-]+$")


@external_command_handler(CancelWorkflowCommand, persists_result=True)
class CancelWorkflowHandler(WorkflowActionHandler):
    async def prepare_external(
        self, command: CancelWorkflowCommand
    ) -> ExternalCall[WorkflowActionExecution]:
        access = await get_repository_provider_access(
            self.integrations,
            project_id=command.project_id,
            repository_id=command.repository_id,
        )
        attempt = await self._reserve(command, action="cancel")
        if attempt.state == "completed":
            return self._completed_replay(command, attempt)
        github = self.github

        async def invoke() -> WorkflowActionExecution:
            await github.cancel_workflow(access.installation, access.slug, command.run_id)
            return WorkflowActionExecution(
                request_id=attempt.id,
                repository_id=command.repository_id,
                run_id=command.run_id,
            )

        return ExternalCall(invoke)

    async def persist_external(
        self, _command: CancelWorkflowCommand, provider_result: WorkflowActionExecution
    ) -> WorkflowActionExecution:
        return await self._persist(provider_result)
