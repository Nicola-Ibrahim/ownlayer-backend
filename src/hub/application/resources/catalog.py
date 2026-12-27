"""Approved PostgreSQL options and availability policy."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from hub.application.shared.errors import HubApplicationError
from hub.domain.projects.environment import MAX_ENVIRONMENT_LIFETIME_SECONDS
from hub.domain.resources.target import (
    InfrastructureProvider,
    InfrastructureTarget,
    InfrastructureTargetUnavailable,
    TargetCapability,
)

_CATALOG_ID = re.compile(r"[a-z0-9][a-z0-9_.-]{0,99}\Z")
_DATABASE_VERSION = re.compile(r"[0-9]{1,3}(?:\.[0-9]{1,3})?\Z")
_IMAGE_VERSION = re.compile(r"[a-z0-9][a-z0-9._-]{0,49}\Z")


@dataclass(frozen=True)
class ResourceSize:
    id: str
    cpu_millis: int
    memory_bytes: int
    storage_bytes: int
    storage_enforcement: str = "reservation_only"

    def __post_init__(self) -> None:
        if (
            not isinstance(self.id, str)
            or _CATALOG_ID.fullmatch(self.id) is None
            or any(
                isinstance(value, bool) or not isinstance(value, int) or value < 1
                for value in (self.cpu_millis, self.memory_bytes, self.storage_bytes)
            )
            or not isinstance(self.storage_enforcement, str)
            or self.storage_enforcement != "reservation_only"
        ):
            raise ValueError("Approved resource size is invalid.")


@dataclass(frozen=True)
class PostgresOption:
    template_id: str = "postgres"
    version: str = "16"
    target_id: str = "local"
    size: ResourceSize = ResourceSize("small", 500, 536870912, 1073741824)
    max_lifetime_seconds: int = 86400
    requestable: bool = False
    unavailable_reason: str | None = "provider_not_enabled"

    def __post_init__(self) -> None:
        if (
            self.template_id != "postgres"
            or not isinstance(self.version, str)
            or _DATABASE_VERSION.fullmatch(self.version) is None
            or not isinstance(self.target_id, str)
            or _CATALOG_ID.fullmatch(self.target_id) is None
            or not isinstance(self.size, ResourceSize)
            or isinstance(self.max_lifetime_seconds, bool)
            or not isinstance(self.max_lifetime_seconds, int)
            or not 1 <= self.max_lifetime_seconds <= MAX_ENVIRONMENT_LIFETIME_SECONDS
            or not isinstance(self.requestable, bool)
            or (self.requestable and self.unavailable_reason is not None)
            or (
                not self.requestable
                and (
                    not isinstance(self.unavailable_reason, str)
                    or re.fullmatch(r"[a-z][a-z0-9_]{0,79}", self.unavailable_reason) is None
                )
            )
        ):
            raise ValueError("Approved PostgreSQL option is invalid.")


@dataclass(frozen=True)
class VirtualMachineOption:
    template_id: str = "virtual-machine"
    version: str = "al2023"
    target_id: str = "aws-ec2"
    size: ResourceSize = ResourceSize("t3.small", 2000, 2 * 1024**3, 32 * 1024**3)
    max_lifetime_seconds: int = 86400
    requestable: bool = False
    unavailable_reason: str | None = "provider_not_enabled"
    image_id: str | None = None
    image_owner_id: str | None = None
    network_profile_id: str | None = None

    def __post_init__(self) -> None:
        if (
            self.template_id != "virtual-machine"
            or not isinstance(self.version, str)
            or _IMAGE_VERSION.fullmatch(self.version) is None
            or not isinstance(self.target_id, str)
            or _CATALOG_ID.fullmatch(self.target_id) is None
            or not isinstance(self.size, ResourceSize)
            or isinstance(self.max_lifetime_seconds, bool)
            or not isinstance(self.max_lifetime_seconds, int)
            or not 1 <= self.max_lifetime_seconds <= MAX_ENVIRONMENT_LIFETIME_SECONDS
            or not isinstance(self.requestable, bool)
            or (self.requestable and self.unavailable_reason is not None)
            or (
                not self.requestable
                and (
                    not isinstance(self.unavailable_reason, str)
                    or re.fullmatch(r"[a-z][a-z0-9_]{0,79}", self.unavailable_reason) is None
                )
            )
            or (
                self.image_id is not None
                and (
                    not isinstance(self.image_id, str)
                    or re.fullmatch(r"ami-[0-9a-f]{8,17}", self.image_id) is None
                )
            )
            or (
                self.image_owner_id is not None
                and (
                    not isinstance(self.image_owner_id, str)
                    or re.fullmatch(r"[0-9]{12}", self.image_owner_id) is None
                )
            )
            or (
                self.network_profile_id is not None
                and (
                    not isinstance(self.network_profile_id, str)
                    or _CATALOG_ID.fullmatch(self.network_profile_id) is None
                )
            )
            or (
                self.requestable
                and (
                    self.image_id is None
                    or self.image_owner_id is None
                    or self.network_profile_id is None
                )
            )
        ):
            raise ValueError("Approved virtual-machine option is invalid.")


class CatalogResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")

    project_id: UUID
    templates: tuple[PostgresOption, ...] = ()
    virtual_machines: tuple[VirtualMachineOption, ...] = ()
    message: str = "No verified provisioning provider is enabled; requests are disabled"


@dataclass(frozen=True, slots=True, init=False)
class ApprovedResourceCatalog:
    options: tuple[PostgresOption, ...]
    targets: Mapping[str, InfrastructureTarget]
    virtual_machines: tuple[VirtualMachineOption, ...]

    def __init__(
        self,
        options: tuple[PostgresOption, ...] = (PostgresOption(),),
        targets: tuple[InfrastructureTarget, ...] = (),
        virtual_machines: tuple[VirtualMachineOption, ...] = (),
    ) -> None:
        if (
            not isinstance(options, tuple)
            or not isinstance(targets, tuple)
            or not isinstance(virtual_machines, tuple)
        ):
            raise ValueError("Approved resource catalog configuration must be immutable.")
        all_options: tuple[PostgresOption | VirtualMachineOption, ...] = (
            *options,
            *virtual_machines,
        )
        if any(
            not isinstance(option, PostgresOption | VirtualMachineOption) for option in all_options
        ):
            raise ValueError("Approved resource catalog options are invalid.")
        selectors = tuple(
            (option.template_id, option.version, option.target_id, option.size.id)
            for option in all_options
        )
        if len(set(selectors)) != len(selectors):
            raise ValueError("Approved resource option identities must be unique.")
        if any(not isinstance(target, InfrastructureTarget) for target in targets):
            raise ValueError("Approved infrastructure targets are invalid.")
        target_by_id = {target.id: target for target in targets}
        if len(target_by_id) != len(targets):
            raise ValueError("Infrastructure target identities must be unique.")
        for option in all_options:
            if not option.requestable:
                continue
            target = target_by_id.get(option.target_id)
            capability = (
                TargetCapability.POSTGRES_DATABASE
                if isinstance(option, PostgresOption)
                else TargetCapability.VIRTUAL_MACHINE
            )
            if (
                target is None
                or not target.available
                or capability not in target.capabilities
                or (
                    isinstance(option, PostgresOption)
                    and target.provider
                    not in {InfrastructureProvider.DOCKER, InfrastructureProvider.AWS_RDS}
                )
                or (
                    isinstance(option, VirtualMachineOption)
                    and target.provider is not InfrastructureProvider.AWS_EC2
                )
                or target.capacity.resources < 1
                or option.size.cpu_millis > target.capacity.cpu_millis
                or option.size.memory_bytes > target.capacity.memory_bytes
                or option.size.storage_bytes > target.capacity.storage_bytes
            ):
                raise ValueError("Requestable resource options require a matching capable target.")
        object.__setattr__(self, "options", options)
        object.__setattr__(self, "targets", MappingProxyType(target_by_id))
        object.__setattr__(self, "virtual_machines", virtual_machines)

    def require_preview_option(self, *, version: str) -> PostgresOption:
        matches = tuple(
            option
            for option in self.options
            if option.template_id == "postgres" and option.version == version
        )
        if len(matches) != 1:
            raise HubApplicationError(
                "unsupported_option", "Unsupported preview database option", kind="invalid"
            )
        return matches[0]

    def require_option(
        self, *, template_id: str, version: str, target_id: str, size_id: str
    ) -> PostgresOption | VirtualMachineOption:
        options: tuple[PostgresOption | VirtualMachineOption, ...] = (
            *self.options,
            *self.virtual_machines,
        )
        for option in options:
            if (option.template_id, option.version, option.target_id, option.size.id) == (
                template_id,
                version,
                target_id,
                size_id,
            ):
                if not option.requestable:
                    raise HubApplicationError(
                        "provider_unavailable",
                        "Provisioning is not enabled for this option",
                        kind="unavailable",
                    )
                target = self.targets.get(target_id)
                if target is None:
                    raise HubApplicationError(
                        "target_unavailable",
                        "The selected infrastructure target is not configured",
                        kind="unavailable",
                    )
                capability = (
                    TargetCapability.POSTGRES_DATABASE
                    if option.template_id == "postgres"
                    else TargetCapability.VIRTUAL_MACHINE
                )
                try:
                    target.require(capability)
                except InfrastructureTargetUnavailable as error:
                    raise HubApplicationError(
                        "target_unavailable",
                        "The selected infrastructure target cannot provision this resource",
                        kind="unavailable",
                    ) from error
                return option
        raise HubApplicationError(
            "unsupported_option", "Unsupported catalog option", kind="invalid"
        )

    def require_target(self, target_id: str) -> InfrastructureTarget:
        target = self.targets.get(target_id)
        if target is None:
            raise HubApplicationError(
                "target_unavailable",
                "The selected infrastructure target is not configured",
                kind="unavailable",
            )
        return target
