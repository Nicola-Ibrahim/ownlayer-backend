"""Execute a fenced server configuration using a short lived Backend context."""

from datetime import timedelta

from pydantic import BaseModel, ConfigDict

from ownlayer_contracts.infrastructure import (
    ServerConfigurationCommand,
    ServerConfigurationContext,
)
from worker.jobs.servers.contracts import (
    ConfigurableServer,
    ConfigurationContextReader,
    ServerConfigurationError,
    ServerConfigurationExecution,
    ServerConfigurator,
    WorkerPrivateKey,
)
from worker.persistence.execution_contexts import (
    SQLAlchemyWorkerExecutionContexts,
    WorkerExecutionContextUnavailable,
)

_CLAIM_DURATION = timedelta(minutes=35)


class ConfigureServerResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    accepted: bool
    outcome: str
    attempt: int


class ServerConfigurationContextReader(ConfigurationContextReader):
    def __init__(self, contexts: SQLAlchemyWorkerExecutionContexts) -> None:
        self._contexts = contexts

    async def get(self, command: ServerConfigurationCommand) -> ServerConfigurationContext:
        return await self._contexts.server_configuration(command)


class ConfigureServerJob:
    def __init__(
        self,
        execution: ServerConfigurationExecution,
        context_reader: ConfigurationContextReader,
        configurator: ServerConfigurator,
    ) -> None:
        self._execution = execution
        self._context = context_reader
        self._configurator = configurator

    async def execute(self, command: ServerConfigurationCommand) -> ConfigureServerResult:
        accepted = await self._execution.accept(command)
        if accepted is None:
            return ConfigureServerResult(accepted=False, outcome="conflict", attempt=0)
        claim = await self._execution.claim(command)
        if claim is None:
            return ConfigureServerResult(accepted=accepted, outcome="ignored", attempt=0)

        try:
            context = await self._context.get(command)
            self._validate_context(command, context)
            await self._configurator.configure(
                ConfigurableServer(
                    id=context.server_id,
                    hostname=context.hostname,
                    port=context.port,
                    username=context.username,
                    host_key_fingerprint=context.host_key_fingerprint,
                ),
                WorkerPrivateKey(context.management_private_key.get_secret_value()),
                deployment_public_key=context.deployment_public_key,
            )
        except WorkerExecutionContextUnavailable:
            outcome = "failed"
            error_code = "configuration_context_rejected"
        except ServerConfigurationError:
            outcome = "retry_scheduled"
            error_code = "configuration_failed"
        except Exception:
            outcome = "retry_scheduled"
            error_code = "configuration_error"
        else:
            persisted = await self._execution.finish(claim, outcome="succeeded")
            return ConfigureServerResult(
                accepted=accepted,
                outcome="succeeded" if persisted else "ignored",
                attempt=claim.attempt,
            )

        persisted = await self._execution.finish(claim, outcome=outcome, error_code=error_code)
        return ConfigureServerResult(
            accepted=accepted,
            outcome=outcome if persisted else "ignored",
            attempt=claim.attempt,
        )

    async def recover_due(self, *, limit: int = 100) -> int:
        return await self._execution.recover_due(limit=limit)

    @staticmethod
    def _validate_context(
        command: ServerConfigurationCommand, context: ServerConfigurationContext
    ) -> None:
        if (
            context.operation_id != command.operation_id
            or context.generation != command.generation
            or context.expected_server_version != command.expected_server_version
        ):
            raise ServerConfigurationError("Backend returned a stale configuration context.")
