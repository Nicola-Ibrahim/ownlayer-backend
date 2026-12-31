"""Persistence and provider ports plus validated GitHub delivery records."""

import re
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from threading import Event, Lock
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from ownlayer_contracts.delivery import (
    ImageBuildExecutionContext,
    ImageBuildExecutionContextRequest,
)
from worker.providers.github.contracts import GitHubSourceArchive


class ImageBuildFailure(Exception):
    """Safe provider failure data; never carries raw builder output or credentials."""

    def __init__(self, code: str, *, retryable: bool, log_content: str = "") -> None:
        self.code = code
        self.retryable = retryable
        self.log_content = log_content
        super().__init__(code)


class ImageBuildExecutionCancelled(Exception):
    """The durable worker claim was revoked while provider work was running."""


class ImageBuildCancellation:
    """Thread-safe cancellation signal with a callback for interrupting blocking I/O."""

    def __init__(self) -> None:
        self._event = Event()
        self._lock = Lock()
        self._callbacks: list[Callable[[], None]] = []

    @property
    def cancelled(self) -> bool:
        return self._event.is_set()

    def cancel(self) -> None:
        with self._lock:
            if self._event.is_set():
                return
            self._event.set()
            callbacks, self._callbacks = self._callbacks, []
        for callback in callbacks:
            try:
                callback()
            except Exception:
                continue

    def on_cancel(self, callback: Callable[[], None]) -> None:
        if not callable(callback):
            raise TypeError("Cancellation callback must be callable.")
        with self._lock:
            if not self._event.is_set():
                self._callbacks.append(callback)
                return
        callback()


class ImageBuildSourceFailure(Exception):
    """Safe source-provider failure without token, URL, or response-body details."""

    def __init__(self, code: str, *, retryable: bool) -> None:
        self.code = code
        self.retryable = retryable
        super().__init__(code)


class ImageBuildProviderInput(BaseModel):
    """Minimal validated build data required by provider adapters."""

    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    id: UUID
    project_id: UUID
    repository_id: UUID
    generation: int = Field(ge=1)
    source_commit_sha: str = Field(pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    configuration_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    architecture: Literal["linux_amd64", "linux_arm64"]
    dockerfile_path: str = Field(min_length=1, max_length=255)
    build_context: str = Field(min_length=1, max_length=255)
    service_name: str | None = Field(
        default=None, pattern=r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$"
    )
    external_workflow_run_id: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    started_at: datetime | None = None
    completed_at: datetime | None = None

    @classmethod
    def from_context(
        cls,
        context: ImageBuildExecutionContext,
    ) -> ImageBuildProviderInput:
        return cls(
            id=context.build_id,
            project_id=context.project_id,
            repository_id=context.repository_id,
            generation=context.generation,
            source_commit_sha=context.source_commit_sha,
            configuration_digest=context.configuration_digest,
            architecture=context.architecture,
            dockerfile_path=context.dockerfile_path,
            build_context=context.build_context,
            service_name=context.service_name,
            started_at=context.started_at,
            completed_at=context.completed_at,
        )


class ImageBuildExecutionContextReader(ABC):
    @abstractmethod
    async def load(
        self, request: ImageBuildExecutionContextRequest
    ) -> ImageBuildExecutionContext: ...


class ImageBuilder(ABC):
    @abstractmethod
    async def build_and_publish(
        self,
        build: ImageBuildProviderInput,
        source_archive: bytes,
        cancellation: ImageBuildCancellation,
    ) -> ImageBuildExecutionOutput: ...


@dataclass(frozen=True, slots=True)
class ImageBuildExecutionOutput:
    image: PublishedImage
    log_content: str = field(repr=False)

    def __post_init__(self) -> None:
        if (
            not isinstance(self.image, PublishedImage)
            or not isinstance(self.log_content, str)
            or len(self.log_content.encode("utf-8")) > 65_536
        ):
            raise ValueError("Build execution output is invalid.")


class ImageBuildSourceProvider(ABC):
    @abstractmethod
    async def source_archive(self, context: ImageBuildExecutionContext) -> GitHubSourceArchive: ...


class ExternalImageBuildObservation(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    run_id: str | None = Field(default=None, pattern=r"^[0-9]{1,20}$")
    status: Literal["not_found", "queued", "in_progress", "awaiting_result", "succeeded", "failed"]
    image_digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    image_repository: str | None = Field(default=None, min_length=1, max_length=512)
    observed_at: datetime

    @classmethod
    def from_provider(
        cls,
        *,
        run_id: str | None,
        status: Literal[
            "not_found", "queued", "in_progress", "awaiting_result", "succeeded", "failed"
        ],
        image_digest: str | None,
        observed_at: datetime,
        image_repository: str | None = None,
    ) -> ExternalImageBuildObservation:
        if observed_at.tzinfo is None or observed_at.utcoffset() is None:
            raise ValueError("An external build observation requires an aware timestamp")
        if status == "succeeded" and (
            run_id is None or image_digest is None or image_repository is None
        ):
            raise ValueError(
                "A successful external build requires a run, image repository, and immutable digest"
            )
        if status == "failed" and run_id is None:
            raise ValueError("A failed external build requires a confirmed workflow run")
        if status == "not_found" and run_id is not None:
            raise ValueError("A missing external build cannot report a workflow run")
        if status in {"queued", "in_progress", "awaiting_result"} and run_id is None:
            raise ValueError("An active external build requires a confirmed workflow run")
        if status != "succeeded" and (image_digest or image_repository):
            raise ValueError("A nonterminal external build cannot report an image digest")
        return cls(
            run_id=run_id,
            status=status,
            image_digest=image_digest,
            image_repository=image_repository,
            observed_at=observed_at,
        )


class CustomerWorkflowImageBuildProvider(ABC):
    """Dispatch and observe customer-owned build workflows outside transactions."""

    @abstractmethod
    async def dispatch(self, build: ImageBuildProviderInput) -> str | None: ...

    @abstractmethod
    async def observe(self, build: ImageBuildProviderInput) -> ExternalImageBuildObservation: ...

    @abstractmethod
    async def cancel(self, build: ImageBuildProviderInput) -> bool:
        """Cancel an active provider run; return true only after a terminal observation."""
        ...


class ExternalImageBuildProviderFailure(Exception):
    """Safe provider failure data for customer-owned build execution."""

    def __init__(
        self,
        code: str,
        *,
        retryable: bool,
        side_effect_may_have_started: bool = False,
    ) -> None:
        if not isinstance(code, str) or re.fullmatch(r"[a-z][a-z0-9_]{0,79}", code) is None:
            raise ValueError("External build failure code is invalid")
        self.code = code
        self.retryable = retryable
        self.side_effect_may_have_started = side_effect_may_have_started
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class PublishedImage:
    registry: str
    image_repository: str
    digest: str
