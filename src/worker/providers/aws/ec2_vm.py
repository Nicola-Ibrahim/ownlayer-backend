"""Provision isolated, operator-approved EC2 virtual machines."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import re
from collections.abc import Callable, Iterable
from typing import Any, TypeVar
from uuid import UUID

from botocore.config import Config  # type: ignore[import-untyped]
from botocore.exceptions import (  # type: ignore[import-untyped]
    BotoCoreError,
    ClientError,
    NoCredentialsError,
    NoRegionError,
)

from hub.domain.resources.specification import VirtualMachineSpecification
from worker.jobs.resources.contracts import (
    ComputeExecutionClaim,
    ComputeProvider,
    DeletionObservation,
    ProviderFailure,
    ResourceProviderEndpoint,
)

_TAG_MANAGED = "devhub:managed-by"
_TAG_INSTALLATION = "devhub:installation-id"
_TAG_RESOURCE = "devhub:resource-id"
_TAG_TARGET = "devhub:target-id"
_TAG_GENERATION = "devhub:generation"
_TAG_NAMES = frozenset(
    {_TAG_MANAGED, _TAG_INSTALLATION, _TAG_RESOURCE, _TAG_TARGET, _TAG_GENERATION}
)
_PROVIDER_ID = re.compile(r"i-[0-9a-f]{8,17}\Z")
_VOLUME_ID = re.compile(r"vol-[0-9a-f]{8,17}\Z")
_AMI_ID = re.compile(r"ami-[0-9a-f]{8,17}\Z")
_SUBNET_ID = re.compile(r"subnet-[0-9a-f]{8,17}\Z")
_SECURITY_GROUP_ID = re.compile(r"sg-[0-9a-f]{8,17}\Z")
_INSTANCE_TYPE = re.compile(r"[a-z][0-9][a-z0-9.]{0,20}\Z")
_ROOT_DEVICE = re.compile(r"/dev/[a-zA-Z0-9._/-]{1,120}\Z")
_GIB = 1024**3
_T = TypeVar("_T")


class AwsEc2VirtualMachineProvider(ComputeProvider):
    """EC2 adapter for a single catalog-approved VM size and private subnet."""

    def __init__(
        self,
        *,
        client: Any,
        target_id: str,
        image_id: str,
        image_owner_id: str,
        network_profile_id: str,
        image_version: str,
        instance_type: str,
        subnet_id: str,
        security_group_ids: tuple[str, ...],
        instance_profile_arn: str,
        root_device_name: str,
        root_volume_gib: int,
        allowed_peer_security_group_ids: tuple[str, ...] = (),
    ) -> None:
        if (
            not isinstance(target_id, str)
            or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,99}", target_id)
            or not isinstance(image_id, str)
            or not _AMI_ID.fullmatch(image_id)
            or not re.fullmatch(r"[0-9]{12}", image_owner_id)
            or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,99}", network_profile_id)
            or not isinstance(image_version, str)
            or not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,49}", image_version)
            or not isinstance(instance_type, str)
            or not _INSTANCE_TYPE.fullmatch(instance_type)
            or not isinstance(subnet_id, str)
            or not _SUBNET_ID.fullmatch(subnet_id)
            or not isinstance(security_group_ids, tuple)
            or not security_group_ids
            or len(set(security_group_ids)) != len(security_group_ids)
            or any(
                not isinstance(item, str) or not _SECURITY_GROUP_ID.fullmatch(item)
                for item in security_group_ids
            )
            or not isinstance(allowed_peer_security_group_ids, tuple)
            or len(set(allowed_peer_security_group_ids)) != len(allowed_peer_security_group_ids)
            or set(security_group_ids) & set(allowed_peer_security_group_ids)
            or any(
                not isinstance(item, str) or not _SECURITY_GROUP_ID.fullmatch(item)
                for item in allowed_peer_security_group_ids
            )
            or not isinstance(instance_profile_arn, str)
            or not re.fullmatch(
                r"arn:aws(?:-[a-z]+){0,2}:iam::[0-9]{12}:instance-profile/[A-Za-z0-9+=,.@_/-]{1,128}",
                instance_profile_arn,
            )
            or not isinstance(root_device_name, str)
            or not _ROOT_DEVICE.fullmatch(root_device_name)
            or isinstance(root_volume_gib, bool)
            or not isinstance(root_volume_gib, int)
            or not 8 <= root_volume_gib <= 1024
        ):
            raise ValueError("EC2 virtual machine target configuration is invalid.")
        self._client = client
        self._target_id = target_id
        self._image_id = image_id
        self._image_owner_id = image_owner_id
        self._network_profile_id = network_profile_id
        self._image_version = image_version
        self._instance_type = instance_type
        self._subnet_id = subnet_id
        self._security_group_ids = security_group_ids
        self._allowed_peer_security_group_ids = allowed_peer_security_group_ids
        self._instance_profile_arn = instance_profile_arn
        self._root_device_name = root_device_name
        self._root_volume_gib = root_volume_gib

    @classmethod
    def from_aws_default_chain(
        cls,
        *,
        region: str,
        target_id: str,
        image_id: str,
        image_owner_id: str,
        network_profile_id: str,
        image_version: str,
        instance_type: str,
        subnet_id: str,
        security_group_ids: tuple[str, ...],
        instance_profile_arn: str,
        root_device_name: str,
        root_volume_gib: int,
        allowed_peer_security_group_ids: tuple[str, ...] = (),
    ) -> AwsEc2VirtualMachineProvider:
        import boto3  # type: ignore[import-untyped]

        session = boto3.Session(region_name=region)
        client = session.client(
            "ec2",
            config=Config(
                connect_timeout=5,
                read_timeout=30,
                retries={"mode": "standard", "total_max_attempts": 3},
            ),
        )
        return cls(
            client=client,
            target_id=target_id,
            image_id=image_id,
            image_owner_id=image_owner_id,
            network_profile_id=network_profile_id,
            image_version=image_version,
            instance_type=instance_type,
            subnet_id=subnet_id,
            security_group_ids=security_group_ids,
            allowed_peer_security_group_ids=allowed_peer_security_group_ids,
            instance_profile_arn=instance_profile_arn,
            root_device_name=root_device_name,
            root_volume_gib=root_volume_gib,
        )

    def close(self) -> None:
        self._client.close()

    async def provision(self, claim: ComputeExecutionClaim) -> ResourceProviderEndpoint:
        return await self._threaded(self._provision, claim)

    async def delete(self, claim: ComputeExecutionClaim) -> DeletionObservation:
        return await self._threaded(self._delete, claim)

    async def inspect(self, claim: ComputeExecutionClaim) -> ResourceProviderEndpoint | None:
        return await self._threaded(self._inspect, claim)

    async def discover(self, installation_id: UUID) -> tuple[UUID, ...]:
        return await self._threaded(self._discover, installation_id)

    async def _threaded(self, operation: Callable[..., _T], *args: object) -> _T:
        task = asyncio.create_task(asyncio.to_thread(operation, *args))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            while not task.done():
                try:
                    await asyncio.shield(task)
                except asyncio.CancelledError:
                    continue
            if task.cancelled():
                raise
            error = task.exception()
            if error is not None:
                raise error from None
            raise
        except ProviderFailure:
            raise
        except NoCredentialsError:
            raise ProviderFailure("aws_credentials_unavailable", uncertain=False) from None
        except NoRegionError:
            raise ProviderFailure("aws_region_unavailable", uncertain=False) from None
        except ClientError as error:
            code = str(error.response.get("Error", {}).get("Code", ""))
            uncertainty = code not in {
                "UnauthorizedOperation",
                "AuthFailure",
                "InvalidParameterValue",
                "InvalidAMIID.NotFound",
                "InvalidSubnetID.NotFound",
                "InvalidGroup.NotFound",
                "InvalidIamInstanceProfile.NotFound",
                "InvalidClientTokenId",
            }
            raise ProviderFailure("aws_provider_unavailable", uncertain=uncertainty) from None
        except BotoCoreError as error:
            uncertainty = not error.__class__.__name__.startswith("ParamValidation")
            code = "aws_request_invalid" if not uncertainty else "aws_provider_unavailable"
            raise ProviderFailure(code, uncertain=uncertainty) from None

    def _validate_claim(self, claim: ComputeExecutionClaim) -> None:
        if (
            claim.action not in {"provision", "delete", "reconcile"}
            or claim.target_id != self._target_id
            or not isinstance(claim.specification, VirtualMachineSpecification)
            or claim.specification.template_id != "virtual-machine"
            or claim.specification.target_id != self._target_id
            or claim.credentials is not None
        ):
            raise ProviderFailure("resource_specification_mismatch", uncertain=False)
        if claim.action != "delete" and (
            claim.specification.version != self._image_version
            or claim.specification.size_id != self._instance_type
            or claim.specification.storage_bytes != self._root_volume_gib * _GIB
            or claim.specification.image_id != self._image_id
            or claim.specification.image_owner_id != self._image_owner_id
            or claim.specification.network_profile_id != self._network_profile_id
        ):
            raise ProviderFailure("resource_specification_mismatch", uncertain=False)

    @staticmethod
    def _tags(claim: ComputeExecutionClaim) -> list[dict[str, str]]:
        return [
            {"Key": _TAG_MANAGED, "Value": "developers-hub"},
            {"Key": _TAG_INSTALLATION, "Value": str(claim.installation_id)},
            {"Key": _TAG_RESOURCE, "Value": str(claim.resource_id)},
            {"Key": _TAG_TARGET, "Value": claim.target_id},
            {"Key": _TAG_GENERATION, "Value": str(claim.generation)},
        ]

    @classmethod
    def _tag_map(cls, instance: dict[str, Any]) -> dict[str, str]:
        tags = instance.get("Tags")
        if not isinstance(tags, list):
            return {}
        return {
            item["Key"]: item["Value"]
            for item in tags
            if isinstance(item, dict)
            and isinstance(item.get("Key"), str)
            and isinstance(item.get("Value"), str)
        }

    def _filters(self, claim: ComputeExecutionClaim) -> list[dict[str, Any]]:
        return [
            {"Name": f"tag:{_TAG_MANAGED}", "Values": ["developers-hub"]},
            {"Name": f"tag:{_TAG_INSTALLATION}", "Values": [str(claim.installation_id)]},
            {"Name": f"tag:{_TAG_RESOURCE}", "Values": [str(claim.resource_id)]},
            {"Name": f"tag:{_TAG_TARGET}", "Values": [claim.target_id]},
            {"Name": f"tag:{_TAG_GENERATION}", "Values": [str(claim.generation)]},
        ]

    def _find_claim_instances(
        self, claim: ComputeExecutionClaim, *, include_older_generations: bool = False
    ) -> list[dict[str, Any]]:
        filters = self._filters(claim)
        if include_older_generations:
            filters = [item for item in filters if item["Name"] != f"tag:{_TAG_GENERATION}"]
        paginator = self._client.get_paginator("describe_instances")
        pages: Iterable[dict[str, Any]] = paginator.paginate(Filters=filters)
        instances: list[dict[str, Any]] = []
        for page in pages:
            reservations = page.get("Reservations", [])
            instances.extend(
                instance
                for reservation in reservations
                if isinstance(reservation, dict)
                for instance in reservation.get("Instances", [])
                if isinstance(instance, dict)
            )
        if len(instances) > 1 and not include_older_generations:
            raise ProviderFailure("ownership_conflict", uncertain=False)
        expected = {item["Key"]: item["Value"] for item in self._tags(claim)}
        if include_older_generations:
            expected_without_generation = {
                key: value for key, value in expected.items() if key != _TAG_GENERATION
            }
            for instance in instances:
                observed = self._tag_map(instance)
                generation_value = observed.get(_TAG_GENERATION, "")
                try:
                    generation = int(generation_value)
                except ValueError:
                    raise ProviderFailure("ownership_conflict", uncertain=False) from None
                if (
                    {key: value for key, value in observed.items() if key != _TAG_GENERATION}
                    != expected_without_generation
                    or str(generation) != generation_value
                    or not 1 <= generation <= claim.generation
                ):
                    raise ProviderFailure("ownership_conflict", uncertain=False)
            instances.sort(key=lambda instance: instance["InstanceId"])
        elif any(self._tag_map(instance) != expected for instance in instances):
            raise ProviderFailure("ownership_conflict", uncertain=False)
        return instances

    def _describe_instance(self, instance_id: str) -> dict[str, Any] | None:
        response = self._client.describe_instances(InstanceIds=[instance_id])
        for reservation in response.get("Reservations", []):
            if isinstance(reservation, dict):
                for instance in reservation.get("Instances", []):
                    if isinstance(instance, dict) and instance.get("InstanceId") == instance_id:
                        return instance
        return None

    def _endpoint(
        self, instance: dict[str, Any], claim: ComputeExecutionClaim
    ) -> ResourceProviderEndpoint:
        instance_id = instance.get("InstanceId")
        private_ip = instance.get("PrivateIpAddress")
        if not isinstance(private_ip, str):
            raise ProviderFailure("private_endpoint_unavailable", uncertain=True)
        try:
            address = ipaddress.ip_address(private_ip)
        except (ValueError, TypeError):
            raise ProviderFailure("private_endpoint_unavailable", uncertain=True) from None
        if (
            not isinstance(instance_id, str)
            or not _PROVIDER_ID.fullmatch(instance_id)
            or not isinstance(address, ipaddress.IPv4Address)
            or not address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_unspecified
            or instance.get("PublicIpAddress") is not None
            or instance.get("ImageId") != self._image_id
            or instance.get("InstanceType") != self._instance_type
            or instance.get("SubnetId") != self._subnet_id
        ):
            raise ProviderFailure("private_endpoint_invalid", uncertain=False)
        metadata = instance.get("MetadataOptions")
        profile = instance.get("IamInstanceProfile")
        security_groups = instance.get("SecurityGroups")
        root_devices = instance.get("BlockDeviceMappings")
        if (
            not isinstance(metadata, dict)
            or metadata.get("HttpTokens") != "required"
            or metadata.get("HttpPutResponseHopLimit") != 1
            or metadata.get("InstanceMetadataTags") != "disabled"
            or not isinstance(profile, dict)
            or profile.get("Arn") != self._instance_profile_arn
            or not isinstance(security_groups, list)
            or {group.get("GroupId") for group in security_groups if isinstance(group, dict)}
            != set(self._security_group_ids)
            or not isinstance(root_devices, list)
        ):
            raise ProviderFailure("instance_security_configuration_mismatch", uncertain=False)
        root = next(
            (
                device
                for device in root_devices
                if isinstance(device, dict) and device.get("DeviceName") == self._root_device_name
            ),
            None,
        )
        ebs = root.get("Ebs") if isinstance(root, dict) else None
        volume_id = ebs.get("VolumeId") if isinstance(ebs, dict) else None
        if (
            not isinstance(ebs, dict)
            or ebs.get("DeleteOnTermination") is not True
            or not isinstance(volume_id, str)
        ):
            raise ProviderFailure("root_volume_configuration_mismatch", uncertain=False)
        volume_response = self._client.describe_volumes(VolumeIds=[volume_id])
        volumes = volume_response.get("Volumes", [])
        if (
            not isinstance(volumes, list)
            or len(volumes) != 1
            or not isinstance(volumes[0], dict)
            or volumes[0].get("Encrypted") is not True
            or volumes[0].get("VolumeType") != "gp3"
            or volumes[0].get("Size") != self._root_volume_gib
        ):
            raise ProviderFailure("root_volume_security_mismatch", uncertain=False)
        return ResourceProviderEndpoint(str(address), 22, provider_id=instance_id)

    def _validate_target_configuration(self) -> None:
        subnet_response = self._client.describe_subnets(SubnetIds=[self._subnet_id])
        subnets = subnet_response.get("Subnets", [])
        if not isinstance(subnets, list) or len(subnets) != 1:
            raise ProviderFailure("subnet_not_available", uncertain=False)
        subnet = subnets[0]
        vpc_id = subnet.get("VpcId") if isinstance(subnet, dict) else None
        if (
            not isinstance(subnet, dict)
            or subnet.get("State") != "available"
            or subnet.get("MapPublicIpOnLaunch") is not False
            or not isinstance(vpc_id, str)
        ):
            raise ProviderFailure("subnet_not_private", uncertain=False)

        all_group_ids = (*self._security_group_ids, *self._allowed_peer_security_group_ids)
        groups_response = self._client.describe_security_groups(GroupIds=list(all_group_ids))
        groups = groups_response.get("SecurityGroups", [])
        if not isinstance(groups, list):
            raise ProviderFailure("security_group_not_available", uncertain=False)
        group_ids = {group.get("GroupId") for group in groups if isinstance(group, dict)}
        if group_ids != set(all_group_ids):
            raise ProviderFailure("security_group_not_available", uncertain=False)
        for group in groups:
            if not isinstance(group, dict) or group.get("VpcId") != vpc_id:
                raise ProviderFailure("security_group_vpc_mismatch", uncertain=False)
            if group.get("GroupId") not in self._security_group_ids:
                continue
            ingress = group.get("IpPermissions", [])
            egress = group.get("IpPermissionsEgress", [])
            if not isinstance(ingress, list) or not isinstance(egress, list):
                raise ProviderFailure("security_group_rule_invalid", uncertain=False)
            for permission in (*ingress, *egress):
                if not isinstance(permission, dict):
                    raise ProviderFailure("security_group_rule_invalid", uncertain=False)
                if (
                    permission.get("IpRanges")
                    or permission.get("Ipv6Ranges")
                    or permission.get("PrefixListIds")
                ):
                    raise ProviderFailure("security_group_cidr_rule_forbidden", uncertain=False)
                referenced_groups = permission.get("UserIdGroupPairs", [])
                if (
                    not isinstance(referenced_groups, list)
                    or not referenced_groups
                    or any(
                        not isinstance(reference, dict)
                        or not isinstance(reference.get("GroupId"), str)
                        or reference.get("GroupId") not in self._allowed_peer_security_group_ids
                        or reference.get("VpcId") != vpc_id
                        for reference in referenced_groups
                    )
                ):
                    raise ProviderFailure("security_group_reference_invalid", uncertain=False)

        image_response = self._client.describe_images(
            ImageIds=[self._image_id], Owners=[self._image_owner_id]
        )
        images = image_response.get("Images", [])
        if (
            not isinstance(images, list)
            or len(images) != 1
            or not isinstance(images[0], dict)
            or images[0].get("ImageId") != self._image_id
            or images[0].get("OwnerId") != self._image_owner_id
            or images[0].get("State") != "available"
        ):
            raise ProviderFailure("approved_image_unavailable", uncertain=False)

    def _wait_until_running(self, instance_id: str) -> dict[str, Any]:
        self._client.get_waiter("instance_running").wait(
            InstanceIds=[instance_id],
            WaiterConfig={"Delay": 5, "MaxAttempts": 24},
        )
        instance = self._describe_instance(instance_id)
        if instance is None or instance.get("State", {}).get("Name") != "running":
            raise ProviderFailure("instance_not_running", uncertain=True)
        return instance

    def _provision(self, claim: ComputeExecutionClaim) -> ResourceProviderEndpoint:
        self._validate_claim(claim)
        self._validate_target_configuration()
        instances = self._find_claim_instances(claim)
        if instances:
            instance = instances[0]
            state = instance.get("State", {}).get("Name")
            if state == "running":
                return self._endpoint(instance, claim)
            if state not in {"pending"}:
                raise ProviderFailure("instance_not_running", uncertain=True)
            instance_id = instance.get("InstanceId")
            if not isinstance(instance_id, str) or not _PROVIDER_ID.fullmatch(instance_id):
                raise ProviderFailure("instance_identity_invalid", uncertain=False)
            return self._endpoint(self._wait_until_running(instance_id), claim)

        token = hashlib.sha256(
            f"{claim.installation_id}:{claim.resource_id}:{claim.generation}".encode("ascii")
        ).hexdigest()
        response = self._client.run_instances(
            ImageId=self._image_id,
            InstanceType=self._instance_type,
            MinCount=1,
            MaxCount=1,
            ClientToken=token,
            IamInstanceProfile={"Arn": self._instance_profile_arn},
            NetworkInterfaces=[
                {
                    "DeviceIndex": 0,
                    "SubnetId": self._subnet_id,
                    "Groups": list(self._security_group_ids),
                    "AssociatePublicIpAddress": False,
                    "DeleteOnTermination": True,
                }
            ],
            MetadataOptions={
                "HttpEndpoint": "enabled",
                "HttpTokens": "required",
                "HttpPutResponseHopLimit": 1,
                "InstanceMetadataTags": "disabled",
            },
            BlockDeviceMappings=[
                {
                    "DeviceName": self._root_device_name,
                    "Ebs": {
                        "DeleteOnTermination": True,
                        "Encrypted": True,
                        "VolumeSize": self._root_volume_gib,
                        "VolumeType": "gp3",
                    },
                }
            ],
            EbsOptimized=True,
            Monitoring={"Enabled": False},
            InstanceInitiatedShutdownBehavior="terminate",
            TagSpecifications=[
                {"ResourceType": kind, "Tags": self._tags(claim)}
                for kind in ("instance", "volume", "network-interface")
            ],
        )
        instances = response.get("Instances")
        if not isinstance(instances, list) or len(instances) != 1:
            raise ProviderFailure("launch_response_invalid", uncertain=True)
        instance = instances[0]
        if not isinstance(instance, dict):
            raise ProviderFailure("launch_response_invalid", uncertain=True)
        expected_tags = {item["Key"]: item["Value"] for item in self._tags(claim)}
        if self._tag_map(instance) != expected_tags:
            raise ProviderFailure("launch_ownership_unconfirmed", uncertain=True)
        instance_id = instance.get("InstanceId")
        if not isinstance(instance_id, str) or not _PROVIDER_ID.fullmatch(instance_id):
            raise ProviderFailure("launch_response_invalid", uncertain=True)
        return self._endpoint(self._wait_until_running(instance_id), claim)

    def _inspect(self, claim: ComputeExecutionClaim) -> ResourceProviderEndpoint | None:
        self._validate_claim(claim)
        # An endpoint is only safe to publish while the operator-approved network
        # profile is still in effect. Security groups can be edited after launch.
        self._validate_target_configuration()
        instances = self._find_claim_instances(claim)
        if not instances:
            return None
        instance = instances[0]
        if instance.get("State", {}).get("Name") != "running":
            return None
        return self._endpoint(instance, claim)

    def _delete(self, claim: ComputeExecutionClaim) -> DeletionObservation:
        self._validate_claim(claim)
        # A delete request advances the domain generation to fence stale workers.
        # SourceControlProvider objects carry the generation on which they were provisioned,
        # so cleanup must find every older owned generation for this resource.
        instances = self._find_claim_instances(claim, include_older_generations=True)
        if not instances:
            observed_instance = False
        else:
            observed_instance = True
        instance_ids: list[str] = []
        for instance in instances:
            instance_id = instance.get("InstanceId")
            if not isinstance(instance_id, str) or not _PROVIDER_ID.fullmatch(instance_id):
                raise ProviderFailure("instance_identity_invalid", uncertain=False)
            if instance.get("State", {}).get("Name") != "terminated":
                instance_ids.append(instance_id)
        for instance_id in instance_ids:
            state = next(
                item.get("State", {}).get("Name")
                for item in instances
                if item.get("InstanceId") == instance_id
            )
            if state != "shutting-down":
                self._client.terminate_instances(InstanceIds=[instance_id])
            self._client.get_waiter("instance_terminated").wait(
                InstanceIds=[instance_id],
                WaiterConfig={"Delay": 5, "MaxAttempts": 24},
            )
            confirmed_instance = self._describe_instance(instance_id)
            if (
                confirmed_instance is not None
                and confirmed_instance.get("State", {}).get("Name") != "terminated"
            ):
                return DeletionObservation(absent=False, observed_owned_object=True)
        volumes = self._find_claim_volumes(claim)
        for volume in volumes:
            volume_id = volume["VolumeId"]
            state = volume.get("State")
            if state == "deleted":
                continue
            if state == "error":
                raise ProviderFailure("volume_cleanup_failed", uncertain=True)
            if state == "available":
                self._client.delete_volume(VolumeId=volume_id)
            # Deletion is confirmed only when EC2 no longer returns the owned
            # disk. The durable operation retries while deletion or detachment
            # remains in progress.
            return DeletionObservation(absent=False, observed_owned_object=True)
        return DeletionObservation(
            absent=True,
            observed_owned_object=observed_instance or bool(volumes),
        )

    def _find_claim_volumes(self, claim: ComputeExecutionClaim) -> list[dict[str, Any]]:
        filters = [
            item for item in self._filters(claim) if item["Name"] != f"tag:{_TAG_GENERATION}"
        ]
        response = self._client.describe_volumes(Filters=filters)
        volumes = response.get("Volumes", [])
        if not isinstance(volumes, list):
            raise ProviderFailure("volume_response_invalid", uncertain=True)
        expected = {item["Key"]: item["Value"] for item in self._tags(claim)}
        expected_without_generation = {
            key: value for key, value in expected.items() if key != _TAG_GENERATION
        }
        owned: list[dict[str, Any]] = []
        for volume in volumes:
            if not isinstance(volume, dict):
                raise ProviderFailure("volume_response_invalid", uncertain=True)
            volume_id = volume.get("VolumeId")
            observed_tags = self._tag_map(volume)
            generation_value = observed_tags.get(_TAG_GENERATION, "")
            try:
                generation = int(generation_value)
            except ValueError:
                raise ProviderFailure("volume_ownership_conflict", uncertain=False) from None
            if (
                not isinstance(volume_id, str)
                or not _VOLUME_ID.fullmatch(volume_id)
                or {key: value for key, value in observed_tags.items() if key != _TAG_GENERATION}
                != expected_without_generation
                or str(generation) != generation_value
                or not 1 <= generation <= claim.generation
                or volume.get("State")
                not in {"creating", "available", "in-use", "deleting", "deleted", "error"}
            ):
                raise ProviderFailure("volume_ownership_conflict", uncertain=False)
            owned.append(volume)
        return sorted(owned, key=lambda volume: volume["VolumeId"])

    def _discover(self, installation_id: UUID) -> tuple[UUID, ...]:
        paginator = self._client.get_paginator("describe_instances")
        pages: Iterable[dict[str, Any]] = paginator.paginate(
            Filters=[
                {"Name": f"tag:{_TAG_MANAGED}", "Values": ["developers-hub"]},
                {"Name": f"tag:{_TAG_INSTALLATION}", "Values": [str(installation_id)]},
                {"Name": f"tag:{_TAG_TARGET}", "Values": [self._target_id]},
            ]
        )
        resource_ids: set[UUID] = set()
        for page in pages:
            for reservation in page.get("Reservations", []):
                if not isinstance(reservation, dict):
                    continue
                for instance in reservation.get("Instances", []):
                    if not isinstance(instance, dict):
                        continue
                    tags = self._tag_map(instance)
                    if tags.get(_TAG_MANAGED) != "developers-hub":
                        continue
                    if tags.get(_TAG_INSTALLATION) != str(installation_id):
                        continue
                    if tags.get(_TAG_TARGET) != self._target_id:
                        continue
                    try:
                        resource_ids.add(UUID(tags[_TAG_RESOURCE]))
                    except (KeyError, ValueError):
                        continue
        volume_filters = [
            {"Name": f"tag:{_TAG_MANAGED}", "Values": ["developers-hub"]},
            {"Name": f"tag:{_TAG_INSTALLATION}", "Values": [str(installation_id)]},
            {"Name": f"tag:{_TAG_TARGET}", "Values": [self._target_id]},
        ]
        volume_pages = self._client.get_paginator("describe_volumes").paginate(
            Filters=volume_filters
        )
        for volume_page in volume_pages:
            volumes = volume_page.get("Volumes", [])
            if not isinstance(volumes, list):
                raise ProviderFailure("volume_response_invalid", uncertain=True)
            for volume in volumes:
                if not isinstance(volume, dict):
                    continue
                tags = self._tag_map(volume)
                if (
                    tags.get(_TAG_MANAGED) != "developers-hub"
                    or tags.get(_TAG_INSTALLATION) != str(installation_id)
                    or tags.get(_TAG_TARGET) != self._target_id
                ):
                    continue
                try:
                    resource_id = UUID(tags[_TAG_RESOURCE])
                    generation = int(tags[_TAG_GENERATION])
                except (KeyError, ValueError):
                    continue
                if generation >= 1 and str(generation) == tags[_TAG_GENERATION]:
                    resource_ids.add(resource_id)
        return tuple(sorted(resource_ids, key=str))
