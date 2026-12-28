"""Worker contracts for generating customer hosting configuration."""

from abc import ABC, abstractmethod
from dataclasses import dataclass

from hub.domain.hosting.blueprint import HostingBlueprint, HostingBlueprintParameters
from hub.domain.services.service import Service
from hub.domain.source_control.source_preparation import SourceInspection


@dataclass(frozen=True, slots=True)
class GeneratedConfigurationFile:
    path: str
    content: str


class HostingConfigurationRenderer(ABC):
    @abstractmethod
    def render(
        self,
        *,
        blueprint: HostingBlueprint,
        service: Service,
        parameters: HostingBlueprintParameters,
        source_inspection: SourceInspection,
    ) -> tuple[GeneratedConfigurationFile, ...]: ...
