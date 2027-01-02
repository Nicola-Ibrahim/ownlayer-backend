"""Build the approved resource catalog from backend provider settings."""

from datetime import timedelta

from backend_settings import BackendSettings
from hub.application.resources.catalog import (
    ApprovedResourceCatalog,
    PostgresOption,
    ResourceSize,
    VirtualMachineOption,
)
from hub.domain.resources.capacity import Capacity
from hub.domain.resources.target import (
    InfrastructureProvider,
    InfrastructureTarget,
    TargetCapability,
)


def create_approved_resource_catalog(settings: BackendSettings) -> ApprovedResourceCatalog:
    """Construct the configured catalog without initializing provider clients."""
    local_enabled = (
        settings.local_provider_enabled
        and settings.platform_installation_id is not None
        and settings.resource_key is not None
    )
    local_target = InfrastructureTarget(
        id=settings.docker_target_id,
        name=settings.docker_target_name,
        provider=InfrastructureProvider.DOCKER,
        capabilities=frozenset({TargetCapability.POSTGRES_DATABASE}),
        available=local_enabled,
        configuration_reference="WORKER_DOCKER_URL",
        capacity=Capacity(
            settings.local_target_max_resources,
            settings.local_target_max_cpu_millis,
            settings.local_target_max_memory_bytes,
            settings.local_target_max_storage_bytes,
        ),
    )

    build_targets: tuple[InfrastructureTarget, ...] = ()
    if settings.build_provider_enabled:
        assert settings.build_target_max_resources is not None
        assert settings.build_target_max_cpu_millis is not None
        assert settings.build_target_max_memory_bytes is not None
        assert settings.build_target_max_storage_bytes is not None
        build_targets = (
            InfrastructureTarget(
                id=settings.build_target_id,
                name=settings.build_target_name,
                provider=InfrastructureProvider.DOCKER,
                capabilities=frozenset({TargetCapability.IMAGE_BUILD}),
                available=True,
                configuration_reference="WORKER_BUILD_DOCKER_URL",
                capacity=Capacity(
                    settings.build_target_max_resources,
                    settings.build_target_max_cpu_millis,
                    settings.build_target_max_memory_bytes,
                    settings.build_target_max_storage_bytes,
                ),
            ),
        )

    deployment_targets: tuple[InfrastructureTarget, ...] = ()
    if settings.deployment_provider_enabled:
        assert settings.deployment_target_max_resources is not None
        assert settings.deployment_target_max_cpu_millis is not None
        assert settings.deployment_target_max_memory_bytes is not None
        deployment_targets = (
            InfrastructureTarget(
                id=settings.deployment_target_id,
                name=settings.deployment_target_name,
                provider=InfrastructureProvider.DOCKER,
                capabilities=frozenset({TargetCapability.CONTAINER_DEPLOYMENT}),
                available=True,
                configuration_reference="WORKER_DEPLOYMENT_DOCKER_URL",
                capacity=Capacity(
                    settings.deployment_target_max_resources,
                    settings.deployment_target_max_cpu_millis,
                    settings.deployment_target_max_memory_bytes,
                    0,
                ),
            ),
        )

    vm_targets: tuple[InfrastructureTarget, ...] = ()
    vm_options: tuple[VirtualMachineOption, ...] = ()
    if settings.ec2_vm_provider_enabled:
        assert settings.ec2_vm_target_max_resources is not None
        assert settings.ec2_vm_target_max_cpu_millis is not None
        assert settings.ec2_vm_target_max_memory_bytes is not None
        assert settings.ec2_vm_target_max_storage_bytes is not None
        assert settings.ec2_vm_cpu_millis is not None
        assert settings.ec2_vm_memory_bytes is not None
        assert settings.ec2_vm_root_volume_gib is not None
        assert settings.ec2_vm_image_version is not None
        assert settings.ec2_vm_image_id is not None
        assert settings.ec2_vm_image_owner_id is not None
        assert settings.ec2_vm_instance_type is not None
        vm_target = InfrastructureTarget(
            id=settings.ec2_vm_target_id,
            name=settings.ec2_vm_target_name,
            provider=InfrastructureProvider.AWS_EC2,
            capabilities=frozenset({TargetCapability.VIRTUAL_MACHINE}),
            available=True,
            configuration_reference="BACKEND_EC2_VM_*",
            capacity=Capacity(
                settings.ec2_vm_target_max_resources,
                settings.ec2_vm_target_max_cpu_millis,
                settings.ec2_vm_target_max_memory_bytes,
                settings.ec2_vm_target_max_storage_bytes,
            ),
        )
        vm_targets = (vm_target,)
        vm_options = (
            VirtualMachineOption(
                version=settings.ec2_vm_image_version,
                target_id=vm_target.id,
                size=ResourceSize(
                    settings.ec2_vm_instance_type,
                    settings.ec2_vm_cpu_millis,
                    settings.ec2_vm_memory_bytes,
                    settings.ec2_vm_root_volume_gib * 1024**3,
                ),
                requestable=True,
                unavailable_reason=None,
                image_id=settings.ec2_vm_image_id,
                image_owner_id=settings.ec2_vm_image_owner_id,
                network_profile_id=settings.ec2_vm_network_profile_id,
            ),
        )

    rds_targets: tuple[InfrastructureTarget, ...] = ()
    rds_options: tuple[PostgresOption, ...] = ()
    if settings.rds_provider_enabled:
        assert settings.rds_storage_gib is not None
        assert settings.rds_cpu_millis is not None
        assert settings.rds_memory_bytes is not None
        assert settings.rds_target_max_resources is not None
        assert settings.rds_target_max_cpu_millis is not None
        assert settings.rds_target_max_memory_bytes is not None
        assert settings.rds_target_max_storage_bytes is not None
        assert settings.rds_postgres_version is not None
        assert settings.rds_instance_class is not None
        rds_target = InfrastructureTarget(
            id=settings.rds_target_id,
            name=settings.rds_target_name,
            provider=InfrastructureProvider.AWS_RDS,
            capabilities=frozenset({TargetCapability.POSTGRES_DATABASE}),
            available=(
                settings.platform_installation_id is not None and settings.resource_key is not None
            ),
            configuration_reference="BACKEND_RDS_*",
            capacity=Capacity(
                settings.rds_target_max_resources,
                settings.rds_target_max_cpu_millis,
                settings.rds_target_max_memory_bytes,
                settings.rds_target_max_storage_bytes,
            ),
            provisioning_timeout=timedelta(hours=2),
        )
        rds_targets = (rds_target,)
        rds_options = (
            PostgresOption(
                version=settings.rds_postgres_version,
                target_id=rds_target.id,
                size=ResourceSize(
                    settings.rds_instance_class,
                    settings.rds_cpu_millis,
                    settings.rds_memory_bytes,
                    settings.rds_storage_gib * 1024**3,
                ),
                requestable=rds_target.available,
                unavailable_reason=None if rds_target.available else "provider_not_enabled",
            ),
        )

    if deployment_targets and deployment_targets[0].id == local_target.id:
        deployment_target = deployment_targets[0]
        local_target = InfrastructureTarget(
            id=local_target.id,
            name=local_target.name,
            provider=local_target.provider,
            capabilities=local_target.capabilities | deployment_target.capabilities,
            available=local_target.available and deployment_target.available,
            configuration_reference=local_target.configuration_reference,
            capacity=Capacity(
                local_target.capacity.resources + deployment_target.capacity.resources,
                local_target.capacity.cpu_millis + deployment_target.capacity.cpu_millis,
                local_target.capacity.memory_bytes + deployment_target.capacity.memory_bytes,
                local_target.capacity.storage_bytes + deployment_target.capacity.storage_bytes,
            ),
        )
        deployment_targets = ()

    return ApprovedResourceCatalog(
        (
            PostgresOption(
                version=settings.postgres_version,
                target_id=local_target.id,
                requestable=local_enabled,
                unavailable_reason=None if local_enabled else "provider_not_enabled",
            ),
            *rds_options,
        ),
        targets=(local_target, *build_targets, *deployment_targets, *vm_targets, *rds_targets),
        virtual_machines=vm_options,
    )
