import asyncio
from dataclasses import replace
from uuid import uuid4

import pytest

from hub.domain.resources.specification import (
    DatabaseSpecification,
)
from ownlayer_contracts.resources import VirtualMachineExecutionSpecification
from shared.database_credentials import DatabaseCredentials
from worker.jobs.resources.contracts import ComputeExecutionClaim, ProviderFailure
from worker.providers.aws.ec2_vm import AwsEc2VirtualMachineProvider

GIB = 1024**3
TARGET_ID = "aws-vm"
INSTALLATION_ID = uuid4()
RESOURCE_ID = uuid4()


def machine_job(action: str = "provision") -> ComputeExecutionClaim:
    return ComputeExecutionClaim(
        operation_id=uuid4(),
        resource_id=RESOURCE_ID,
        installation_id=INSTALLATION_ID,
        generation=1,
        claim_token=uuid4(),
        action=action,
        target_id=TARGET_ID,
        specification=VirtualMachineExecutionSpecification(
            kind="virtual_machine",
            template_id="virtual-machine",
            version="al2023",
            target_id=TARGET_ID,
            size_id="t3.small",
            cpu_millis=2000,
            memory_bytes=2 * GIB,
            storage_bytes=32 * GIB,
            image_id="ami-0123456789abcdef0",
            image_owner_id="123456789012",
            network_profile_id="private",
        ),
        credentials=None,
    )


def tags(job: ComputeExecutionClaim) -> list[dict[str, str]]:
    return [
        {"Key": "devhub:managed-by", "Value": "developers-hub"},
        {"Key": "devhub:installation-id", "Value": str(job.installation_id)},
        {"Key": "devhub:resource-id", "Value": str(job.resource_id)},
        {"Key": "devhub:target-id", "Value": job.target_id},
        {"Key": "devhub:generation", "Value": str(job.generation)},
    ]


def instance(job: ComputeExecutionClaim, state: str = "running") -> dict:
    return {
        "InstanceId": "i-0123456789abcdef0",
        "State": {"Name": state},
        "Tags": tags(job),
        "PrivateIpAddress": "10.20.1.15",
        "ImageId": "ami-0123456789abcdef0",
        "OwnerId": "123456789012",
        "InstanceType": "t3.small",
        "SubnetId": "subnet-0123456789abcdef0",
        "PublicIpAddress": None,
        "MetadataOptions": {
            "HttpTokens": "required",
            "HttpPutResponseHopLimit": 1,
            "InstanceMetadataTags": "disabled",
        },
        "IamInstanceProfile": {"Arn": "arn:aws:iam::123456789012:instance-profile/devhub-vm"},
        "SecurityGroups": [{"GroupId": "sg-0123456789abcdef0"}],
        "BlockDeviceMappings": [
            {
                "DeviceName": "/dev/xvda",
                "Ebs": {
                    "VolumeId": "vol-0123456789abcdef0",
                    "DeleteOnTermination": True,
                },
            }
        ],
    }


class Waiter:
    def __init__(self, client, name):
        self.client = client
        self.name = name

    def wait(self, *, InstanceIds, WaiterConfig):
        self.client.wait_calls.append((self.name, InstanceIds, WaiterConfig))


class Paginator:
    def __init__(self, client, operation_name):
        self.client = client
        self.operation_name = operation_name

    def paginate(self, *, Filters):
        self.client.paginate_calls.append((self.operation_name, Filters))
        if self.operation_name == "describe_volumes":
            if self.client.volume_pages is not None:
                return self.client.volume_pages
            return [self.client.describe_volumes(Filters=Filters)]
        if self.client.instance_pages is not None:
            return self.client.instance_pages
        instances = []
        if self.client.existing is not None:
            instances = [self.client.existing, *self.client.extra_instances]
        return [{"Reservations": [{"Instances": instances}] if instances else []}]


class FakeEc2Client:
    def __init__(self, job, *, existing=None):
        self.job = job
        self.existing = existing
        self.extra_instances = []
        self.volume_pages = None
        self.instance_pages = None
        self.run_calls = []
        self.describe_calls = []
        self.paginate_calls = []
        self.terminate_calls = []
        self.wait_calls = []
        self.delete_volume_calls = []
        self.volume_state = "deleted"
        self.closed = False

    def run_instances(self, **kwargs):
        self.run_calls.append(kwargs)
        launched = instance(self.job, "pending")
        self.existing = instance(self.job, "running")
        return {"Instances": [launched]}

    def get_waiter(self, name):
        return Waiter(self, name)

    def get_paginator(self, operation_name):
        assert operation_name in {"describe_instances", "describe_volumes"}
        return Paginator(self, operation_name)

    def describe_instances(self, **kwargs):
        self.describe_calls.append(kwargs)
        if "InstanceIds" in kwargs:
            if self.existing is None:
                return {"Reservations": []}
            instances = [self.existing, *self.extra_instances]
            return {"Reservations": [{"Instances": instances}]}
        if self.existing is None:
            return {"Reservations": []}
        instances = [self.existing, *self.extra_instances]
        return {"Reservations": [{"Instances": instances}]}

    def describe_subnets(self, **kwargs):
        return {
            "Subnets": [
                {
                    "SubnetId": "subnet-0123456789abcdef0",
                    "VpcId": "vpc-1",
                    "State": "available",
                    "MapPublicIpOnLaunch": False,
                }
            ]
        }

    def describe_security_groups(self, **kwargs):
        return {
            "SecurityGroups": [
                {
                    "GroupId": "sg-0123456789abcdef0",
                    "VpcId": "vpc-1",
                    "IpPermissions": [],
                    "IpPermissionsEgress": [],
                }
            ]
        }

    def describe_images(self, **kwargs):
        return {
            "Images": [
                {
                    "ImageId": "ami-0123456789abcdef0",
                    "OwnerId": "123456789012",
                    "State": "available",
                }
            ]
        }

    def describe_volumes(self, **kwargs):
        return {
            "Volumes": [
                {
                    "VolumeId": "vol-0123456789abcdef0",
                    "Encrypted": True,
                    "VolumeType": "gp3",
                    "Size": 32,
                    "Tags": tags(self.job),
                    "State": self.volume_state,
                }
            ]
        }

    def delete_volume(self, *, VolumeId):
        self.delete_volume_calls.append(VolumeId)
        self.volume_state = "deleting"

    def terminate_instances(self, *, InstanceIds):
        self.terminate_calls.append(InstanceIds)
        for item in [self.existing, *self.extra_instances]:
            if item is not None and item.get("InstanceId") in InstanceIds:
                item["State"] = {"Name": "terminated"}

    def close(self):
        self.closed = True


def provider(client, **overrides):
    configuration = {
        "client": client,
        "target_id": TARGET_ID,
        "image_id": "ami-0123456789abcdef0",
        "image_owner_id": "123456789012",
        "network_profile_id": "private",
        "image_version": "al2023",
        "instance_type": "t3.small",
        "subnet_id": "subnet-0123456789abcdef0",
        "security_group_ids": ("sg-0123456789abcdef0",),
        "instance_profile_arn": "arn:aws:iam::123456789012:instance-profile/devhub-vm",
        "root_device_name": "/dev/xvda",
        "root_volume_gib": 32,
    }
    return AwsEc2VirtualMachineProvider(**configuration | overrides)


def test_vm_launch_uses_private_network_imdsv2_encrypted_root_and_idempotent_tags():
    job = machine_job()
    client = FakeEc2Client(job)
    adapter = provider(client)

    endpoint = asyncio.run(adapter.provision(job))

    assert endpoint.host == "10.20.1.15"
    assert endpoint.port == 22
    assert endpoint.provider_id == "i-0123456789abcdef0"
    launch = client.run_calls[0]
    assert launch["ImageId"] == "ami-0123456789abcdef0"
    assert launch["InstanceType"] == "t3.small"
    assert launch["MinCount"] == launch["MaxCount"] == 1
    assert len(launch["ClientToken"]) == 64
    assert launch["IamInstanceProfile"]["Arn"].endswith("instance-profile/devhub-vm")
    network = launch["NetworkInterfaces"][0]
    assert network["AssociatePublicIpAddress"] is False
    assert network["SubnetId"] == "subnet-0123456789abcdef0"
    assert network["Groups"] == ["sg-0123456789abcdef0"]
    assert launch["MetadataOptions"] == {
        "HttpEndpoint": "enabled",
        "HttpTokens": "required",
        "HttpPutResponseHopLimit": 1,
        "InstanceMetadataTags": "disabled",
    }
    assert launch["BlockDeviceMappings"][0]["Ebs"] == {
        "DeleteOnTermination": True,
        "Encrypted": True,
        "VolumeSize": 32,
        "VolumeType": "gp3",
    }
    assert all(item["Tags"] == tags(job) for item in launch["TagSpecifications"])
    assert client.wait_calls[0][0] == "instance_running"


def test_vm_retry_adopts_owned_instance_instead_of_launching_another():
    job = machine_job()
    client = FakeEc2Client(job, existing=instance(job))

    endpoint = asyncio.run(provider(client).provision(job))

    assert endpoint.provider_id == "i-0123456789abcdef0"
    assert client.run_calls == []
    assert client.paginate_calls[0][0] == "describe_instances"
    assert client.paginate_calls[0][1]


def test_vm_cleanup_terminates_only_the_matching_owned_instance_and_confirms_absence():
    job = machine_job("delete")
    client = FakeEc2Client(job, existing=instance(job))

    result = asyncio.run(provider(client).delete(job))

    assert result.absent
    assert result.observed_owned_object
    assert client.terminate_calls == [["i-0123456789abcdef0"]]
    assert client.wait_calls[0][0] == "instance_terminated"


def test_vm_cleanup_finds_the_provisioned_generation_after_domain_delete_fences_it():
    provisioned = machine_job("provision")
    deletion = replace(provisioned, operation_id=uuid4(), action="delete", generation=2)
    client = FakeEc2Client(provisioned, existing=instance(provisioned))

    result = asyncio.run(provider(client).delete(deletion))

    assert result.absent
    assert result.observed_owned_object
    assert client.terminate_calls == [["i-0123456789abcdef0"]]
    assert client.paginate_calls[0] == (
        "describe_instances",
        [item for item in provider(client)._filters(deletion) if "generation" not in item["Name"]],
    )


def test_vm_cleanup_terminates_each_owned_prior_generation():
    provisioned = machine_job("provision")
    deletion = replace(provisioned, operation_id=uuid4(), action="delete", generation=3)
    client = FakeEc2Client(provisioned, existing=instance(provisioned))
    previous_generation = instance(replace(provisioned, generation=2))
    previous_generation["InstanceId"] = "i-fedcba9876543210a"
    client.extra_instances.append(previous_generation)

    result = asyncio.run(provider(client).delete(deletion))

    assert result.absent
    assert result.observed_owned_object
    assert client.terminate_calls == [
        ["i-0123456789abcdef0"],
        ["i-fedcba9876543210a"],
    ]


def test_vm_cleanup_finds_owned_instances_across_ec2_pages():
    provisioned = machine_job("provision")
    deletion = replace(provisioned, operation_id=uuid4(), action="delete", generation=3)
    current = instance(provisioned)
    earlier = instance(replace(provisioned, generation=2))
    earlier["InstanceId"] = "i-fedcba9876543210a"
    client = FakeEc2Client(provisioned)
    client.instance_pages = [
        {"Reservations": [{"Instances": [current]}]},
        {"Reservations": [{"Instances": [earlier]}]},
    ]

    result = asyncio.run(provider(client).delete(deletion))

    assert result.absent
    assert client.terminate_calls == [
        ["i-0123456789abcdef0"],
        ["i-fedcba9876543210a"],
    ]


def test_vm_cleanup_deletes_owned_volume_left_after_instance_disappears():
    provisioned = machine_job("provision")
    deletion = replace(provisioned, operation_id=uuid4(), action="delete", generation=2)
    client = FakeEc2Client(provisioned)
    client.volume_state = "available"
    adapter = provider(client)

    first_observation = asyncio.run(adapter.delete(deletion))

    assert not first_observation.absent
    assert first_observation.observed_owned_object
    assert client.terminate_calls == []
    assert client.delete_volume_calls == ["vol-0123456789abcdef0"]

    client.volume_state = "deleted"
    confirmed = asyncio.run(adapter.delete(deletion))
    assert confirmed.absent
    assert confirmed.observed_owned_object


def test_vm_discovery_includes_owned_volume_after_instance_disappears():
    job = machine_job("provision")
    client = FakeEc2Client(job)

    discovered = asyncio.run(provider(client).discover(job.installation_id))

    assert discovered == (job.resource_id,)


def test_vm_discovery_paginates_owned_volumes():
    job = machine_job("provision")
    second_resource_id = uuid4()
    client = FakeEc2Client(job)
    client.volume_pages = [
        {"Volumes": []},
        {
            "Volumes": [
                {
                    "VolumeId": "vol-fedcba9876543210a",
                    "Tags": [
                        tags(job)[0],
                        tags(job)[1],
                        {"Key": "devhub:resource-id", "Value": str(second_resource_id)},
                        *tags(job)[3:],
                    ],
                }
            ]
        },
    ]

    discovered = asyncio.run(provider(client).discover(job.installation_id))

    assert discovered == (second_resource_id,)


def test_vm_cleanup_rejects_an_instance_with_mismatched_ownership_tags():
    job = machine_job("delete")
    unowned = instance(job)
    unowned["Tags"] = [{"Key": "devhub:managed-by", "Value": "something-else"}]
    client = FakeEc2Client(job, existing=unowned)

    with pytest.raises(ProviderFailure, match="ownership_conflict"):
        asyncio.run(provider(client).delete(job))

    assert client.terminate_calls == []


def test_vm_cleanup_still_works_after_operator_rotates_the_configured_image():
    job = machine_job("delete")
    client = FakeEc2Client(job, existing=instance(job))
    adapter = provider(
        client,
        image_id="ami-fedcba9876543210",
        image_version="al2023-next",
        network_profile_id="private-next",
    )

    result = asyncio.run(adapter.delete(job))

    assert result.absent
    assert client.terminate_calls == [["i-0123456789abcdef0"]]


def test_compute_job_rejects_a_database_specification_and_database_secrets():
    job = machine_job()
    with pytest.raises(ValueError, match="Compute execution claim is invalid"):
        replace(
            job,
            specification=DatabaseSpecification(
                "postgres", "16", TARGET_ID, "small", 500, 512 * 1024**2, 1024**3
            ),
            credentials=DatabaseCredentials("user", "db", "secret", "admin"),
        )


def test_vm_provider_rejects_changed_approved_image_or_network_profile():
    job = machine_job()
    wrong_image = job.specification.model_copy(update={"image_id": "ami-fedcba9876543210"})
    with pytest.raises(ProviderFailure, match="resource_specification_mismatch"):
        asyncio.run(provider(FakeEc2Client(job)).provision(replace(job, specification=wrong_image)))

    wrong_network = job.specification.model_copy(update={"network_profile_id": "public"})
    with pytest.raises(ProviderFailure, match="resource_specification_mismatch"):
        asyncio.run(
            provider(FakeEc2Client(job)).provision(replace(job, specification=wrong_network))
        )


def test_vm_provider_refuses_a_security_group_with_cidr_ingress():
    job = machine_job()
    client = FakeEc2Client(job)

    def describe_security_groups(**kwargs):
        return {
            "SecurityGroups": [
                {
                    "GroupId": "sg-0123456789abcdef0",
                    "VpcId": "vpc-1",
                    "IpPermissions": [{"IpRanges": [{"CidrIp": "0.0.0.0/0"}]}],
                    "IpPermissionsEgress": [],
                }
            ]
        }

    client.describe_security_groups = describe_security_groups
    with pytest.raises(ProviderFailure, match="security_group_cidr_rule_forbidden"):
        asyncio.run(provider(client).provision(job))
    assert client.run_calls == []


def test_vm_provider_refuses_references_to_unconfigured_security_groups():
    job = machine_job()
    client = FakeEc2Client(job)

    def describe_security_groups(**kwargs):
        return {
            "SecurityGroups": [
                {
                    "GroupId": "sg-0123456789abcdef0",
                    "VpcId": "vpc-1",
                    "IpPermissions": [],
                    "IpPermissionsEgress": [
                        {"UserIdGroupPairs": [{"GroupId": "sg-fedcba9876543210", "VpcId": "vpc-1"}]}
                    ],
                }
            ]
        }

    client.describe_security_groups = describe_security_groups
    with pytest.raises(ProviderFailure, match="security_group_reference_invalid"):
        asyncio.run(provider(client).provision(job))
    assert client.run_calls == []


def test_vm_provider_allows_only_explicit_peer_groups_without_attaching_them():
    job = machine_job()
    client = FakeEc2Client(job)
    attached = "sg-0123456789abcdef0"
    peer = "sg-fedcba9876543210"

    def describe_security_groups(*, GroupIds):
        assert set(GroupIds) == {attached, peer}
        return {
            "SecurityGroups": [
                {
                    "GroupId": attached,
                    "VpcId": "vpc-1",
                    "IpPermissions": [{"UserIdGroupPairs": [{"GroupId": peer, "VpcId": "vpc-1"}]}],
                    "IpPermissionsEgress": [],
                },
                {
                    "GroupId": peer,
                    "VpcId": "vpc-1",
                    "IpPermissions": [],
                    "IpPermissionsEgress": [],
                },
            ]
        }

    client.describe_security_groups = describe_security_groups
    adapter = provider(client, allowed_peer_security_group_ids=(peer,))

    asyncio.run(adapter.provision(job))

    assert client.run_calls[0]["NetworkInterfaces"][0]["Groups"] == [attached]


def test_vm_provider_rejects_peer_group_outside_target_vpc():
    job = machine_job()
    client = FakeEc2Client(job)
    attached = "sg-0123456789abcdef0"
    peer = "sg-fedcba9876543210"

    def describe_security_groups(*, GroupIds):
        return {
            "SecurityGroups": [
                {
                    "GroupId": attached,
                    "VpcId": "vpc-1",
                    "IpPermissions": [],
                    "IpPermissionsEgress": [],
                },
                {
                    "GroupId": peer,
                    "VpcId": "vpc-2",
                    "IpPermissions": [],
                    "IpPermissionsEgress": [],
                },
            ]
        }

    client.describe_security_groups = describe_security_groups

    with pytest.raises(ProviderFailure, match="security_group_vpc_mismatch"):
        asyncio.run(provider(client, allowed_peer_security_group_ids=(peer,)).provision(job))
    assert client.run_calls == []


def test_vm_provider_rejects_lateral_reference_to_attached_security_group():
    job = machine_job()
    client = FakeEc2Client(job)
    attached = "sg-0123456789abcdef0"
    client.describe_security_groups = lambda **kwargs: {
        "SecurityGroups": [
            {
                "GroupId": attached,
                "VpcId": "vpc-1",
                "IpPermissions": [{"UserIdGroupPairs": [{"GroupId": attached, "VpcId": "vpc-1"}]}],
                "IpPermissionsEgress": [],
            }
        ]
    }

    with pytest.raises(ProviderFailure, match="security_group_reference_invalid"):
        asyncio.run(provider(client).provision(job))
    assert client.run_calls == []


def test_vm_inspection_hides_endpoint_when_security_group_becomes_public():
    job = machine_job("reconcile")
    client = FakeEc2Client(job, existing=instance(job))

    def describe_security_groups(**kwargs):
        return {
            "SecurityGroups": [
                {
                    "GroupId": "sg-0123456789abcdef0",
                    "VpcId": "vpc-1",
                    "IpPermissions": [{"IpRanges": [{"CidrIp": "0.0.0.0/0"}]}],
                    "IpPermissionsEgress": [],
                }
            ]
        }

    client.describe_security_groups = describe_security_groups
    with pytest.raises(ProviderFailure, match="security_group_cidr_rule_forbidden"):
        asyncio.run(provider(client).inspect(job))
