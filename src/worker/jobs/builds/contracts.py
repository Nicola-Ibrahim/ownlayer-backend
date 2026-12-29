"""Persistence and provider ports plus validated GitHub delivery records."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from threading import Event, Lock
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from hub.domain.delivery.image_build import ImageBuild
from hub.domain.environments.instance import EnvironmentInstance
from worker.providers.github.contracts import GitHubSourceArchive

if TYPE_CHECKING:
    pass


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


class ImageBuilder(ABC):
    @abstractmethod
    async def build_and_publish(
        self, build: ImageBuild, source_archive: bytes, cancellation: ImageBuildCancellation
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


@dataclass(frozen=True, slots=True)
class ImageBuildClaim:
    build: ImageBuild
    claim_token: UUID

    def __post_init__(self) -> None:
        if self.build.claim_token != self.claim_token or self.build.claim_expires_at is None:
            raise ValueError("Build claim must match an active aggregate claim")


@dataclass(frozen=True, slots=True)
class ImageBuildTransitionCandidate:
    build: ImageBuild
    observed_at: datetime
    environment: EnvironmentInstance | None = None


@dataclass(frozen=True, slots=True)
class ImageBuildClaimCandidate:
    build: ImageBuild
    observed_at: datetime
    environment: EnvironmentInstance | None = None


class ImageBuildExecutionRepository(ABC):
    """Durable worker claims with database-backed fencing and short transactions."""

    @abstractmethod
    async def claim_candidate(
        self, *, build_id: UUID, generation: int
    ) -> ImageBuildClaimCandidate | None: ...

    @abstractmethod
    async def persist_claim(
        self,
        *,
        expected: ImageBuildClaimCandidate,
        build: ImageBuild,
        environment: EnvironmentInstance | None = None,
    ) -> ImageBuildClaim | None: ...

    @abstractmethod
    async def transition_candidate(
        self, claim: ImageBuildClaim
    ) -> ImageBuildTransitionCandidate | None: ...

    @abstractmethod
    async def persist_transition(
        self,
        *,
        claim: ImageBuildClaim,
        expected: ImageBuildTransitionCandidate,
        build: ImageBuild,
        retry_at: datetime | None,
        environment: EnvironmentInstance | None = None,
        build_log: str | None = None,
        preview_deployment_handoff: bool = False,
    ) -> bool: ...

    @abstractmethod
    async def recoverable_builds(self, limit: int = 100) -> tuple[tuple[UUID, int], ...]: ...

    @abstractmethod
    async def external_candidate(
        self, *, build_id: UUID, generation: int
    ) -> ImageBuildTransitionCandidate | None: ...

    @abstractmethod
    async def persist_external_transition(
        self,
        *,
        expected: ImageBuildTransitionCandidate,
        build: ImageBuild,
        next_observation_at: datetime | None,
    ) -> bool: ...

    @abstractmethod
    async def recoverable_external_builds(
        self, limit: int = 100
    ) -> tuple[tuple[UUID, int], ...]: ...

    @abstractmethod
    async def external_cancellation_candidate(
        self, *, build_id: UUID, generation: int
    ) -> ImageBuildTransitionCandidate | None: ...

    @abstractmethod
    async def persist_external_cancellation(
        self, *, expected: ImageBuildTransitionCandidate, build: ImageBuild
    ) -> bool: ...

    @abstractmethod
    async def recoverable_external_cancellations(
        self, limit: int = 100
    ) -> tuple[tuple[UUID, int], ...]: ...


class ImageBuildSourceProvider(ABC):
    @abstractmethod
    async def source_archive(self, build: ImageBuild) -> GitHubSourceArchive: ...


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
    async def dispatch(self, build: ImageBuild) -> str | None: ...

    @abstractmethod
    async def observe(self, build: ImageBuild) -> ExternalImageBuildObservation: ...

    @abstractmethod
    async def cancel(self, build: ImageBuild) -> bool:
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
