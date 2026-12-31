"""Stable internal environment cleanup request and result data."""

from abc import ABC, abstractmethod
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.result import Result
from hub.domain.environments.instance import EnvironmentInstanceStatus


class EnvironmentCleanupRequested(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    environment_id: UUID
    status: EnvironmentInstanceStatus
    generation: int


class ExpireEnvironmentInstancesResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    requested: int


class EnvironmentExecution(ABC):
    @abstractmethod
    async def request_environment_cleanup(
        self, *, project_id: UUID, instance_id: UUID
    ) -> Result[EnvironmentCleanupRequested]: ...

    @abstractmethod
    async def expire_environment_instances(
        self, *, limit: int = 100
    ) -> Result[ExpireEnvironmentInstancesResult]: ...
