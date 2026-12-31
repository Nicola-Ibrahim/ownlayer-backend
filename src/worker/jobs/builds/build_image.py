"""Execute one immutable build using Worker-owned leases and Backend context."""

import asyncio
import re
from uuid import UUID

from ownlayer_contracts.delivery import (
    ImageBuildExecutionContext,
    ImageBuildExecutionContextRequest,
)
from worker.jobs.builds.contracts import (
    ImageBuildCancellation,
    ImageBuilder,
    ImageBuildExecutionContextReader,
    ImageBuildExecutionOutput,
    ImageBuildFailure,
    ImageBuildProviderInput,
    ImageBuildSourceFailure,
    ImageBuildSourceProvider,
)
from worker.jobs.builds.execution_contracts import (
    ImageBuildExecutionLease,
    WorkerImageBuildExecutionRepository,
)

_SAFE_FAILURE_CODE = re.compile(r"[a-z][a-z0-9_]{0,79}")


class BuildImageJob:
    def __init__(
        self,
        repository: WorkerImageBuildExecutionRepository,
        source: ImageBuildSourceProvider,
        builder: ImageBuilder | None,
        context_reader: ImageBuildExecutionContextReader | None,
        *,
        execution_timeout_seconds: int = 1800,
    ) -> None:
        if (
            isinstance(execution_timeout_seconds, bool)
            or not isinstance(execution_timeout_seconds, int)
            or execution_timeout_seconds < 1
        ):
            raise ValueError("Build execution timeout must be a positive number of seconds.")
        self._repository = repository
        self._source = source
        self._builder = builder
        self._context_reader = context_reader
        self._execution_timeout_seconds = execution_timeout_seconds

    async def execute(self, *, build_id: UUID, generation: int, attempt: int = 1) -> bool:
        if self._context_reader is None:
            return False
        context = await self._context_reader.load(
            ImageBuildExecutionContextRequest(build_id=build_id, generation=generation)
        )
        if context.execution_strategy != "hub_managed":
            return False
        if await self._repository.accept(context) is not True:
            return False
        lease = await self._repository.claim(
            build_id=build_id,
            generation=generation,
            attempt=attempt,
            execution_strategy="hub_managed",
        )
        if lease is None:
            return False
        if self._builder is None:
            return await self._finish_failure(lease, "builder_unavailable")

        claim_lost = asyncio.Event()
        cancellation = ImageBuildCancellation()
        heartbeat = asyncio.create_task(self._heartbeat(lease, claim_lost, cancellation))
        try:
            async with asyncio.timeout(self._execution_timeout_seconds):
                archive = await self._source.source_archive(context)
                if archive.source_revision != context.source_commit_sha:
                    return await self._finish_failure(lease, "source_revision_mismatch")
                if cancellation.cancelled:
                    return False
                output = await self._builder.build_and_publish(
                    self._provider_input(context), archive.content, cancellation
                )
                if claim_lost.is_set():
                    return False
                return await self._finish_success(lease, output)
        except TimeoutError:
            cancellation.cancel()
            if claim_lost.is_set():
                return False
            return await self._finish_failure(lease, "build_execution_timeout", retryable=True)
        except ImageBuildSourceFailure as error:
            if cancellation.cancelled:
                return False
            return await self._finish_failure(lease, error.code, retryable=error.retryable)
        except ImageBuildFailure as error:
            if cancellation.cancelled:
                return False
            safe_code = (
                error.code
                if _SAFE_FAILURE_CODE.fullmatch(error.code)
                else "build_provider_unavailable"
            )
            return await self._finish_failure(
                lease,
                safe_code,
                retryable=error.retryable,
                build_log=error.log_content,
            )
        except Exception:
            if cancellation.cancelled:
                return False
            return await self._finish_failure(lease, "build_provider_unavailable", retryable=True)
        finally:
            heartbeat.cancel()
            await asyncio.gather(heartbeat, return_exceptions=True)

    async def _heartbeat(
        self,
        lease: ImageBuildExecutionLease,
        claim_lost: asyncio.Event,
        cancellation: ImageBuildCancellation,
    ) -> None:
        while True:
            await asyncio.sleep(10)
            if not await self._repository.heartbeat(lease):
                claim_lost.set()
                cancellation.cancel()
                return

    async def _finish_success(
        self, lease: ImageBuildExecutionLease, output: ImageBuildExecutionOutput
    ) -> bool:
        image = output.image
        return await self._repository.finish(
            lease,
            outcome="succeeded",
            image_registry=image.registry,
            image_repository=image.image_repository,
            image_digest=image.digest,
            build_log=output.log_content,
        )

    async def _finish_failure(
        self,
        lease: ImageBuildExecutionLease,
        failure_code: str,
        *,
        retryable: bool = False,
        build_log: str | None = None,
    ) -> bool:
        safe_code = (
            failure_code
            if _SAFE_FAILURE_CODE.fullmatch(failure_code)
            else "build_provider_unavailable"
        )
        return await self._repository.finish(
            lease,
            outcome="failed",
            failure_code=safe_code,
            retryable=retryable,
            build_log=build_log,
        )

    @staticmethod
    def _provider_input(context: ImageBuildExecutionContext) -> ImageBuildProviderInput:
        return ImageBuildProviderInput.from_context(context)
