import asyncio
import hashlib
from uuid import uuid4

import pytest
from botocore.exceptions import ClientError

from ownlayer_contracts.resources import DatabaseExecutionSpecification
from shared.database_credentials import DatabaseCredentials
from worker.jobs.resources.contracts import DatabaseExecutionClaim, ProviderFailure
from worker.providers.aws import rds_postgres as aws_rds_postgres
from worker.providers.aws.rds_postgres import AwsRdsPostgresProvider

GIB = 1024**3
TARGET_ID = "aws-rds-test"
INSTALLATION_ID = uuid4()
RESOURCE_ID = uuid4()
CA_CERTIFICATE = "-----BEGIN CERTIFICATE-----\ntest\n-----END CERTIFICATE-----\n"
CREDENTIALS = DatabaseCredentials(
    user="u_0123456789abcdefabcd",
    database="db_0123456789abcdefabcd",
    password="application-password",
    administrator_password="administrator-password",
)


def database_job(action: str = "provision") -> DatabaseExecutionClaim:
    return DatabaseExecutionClaim(
        operation_id=uuid4(),
        resource_id=RESOURCE_ID,
        installation_id=INSTALLATION_ID,
        generation=1,
        claim_token=uuid4(),
        action=action,
        target_id=TARGET_ID,
        specification=DatabaseExecutionSpecification(
            kind="database",
            template_id="postgres",
            version="16.4",
            target_id=TARGET_ID,
            size_id="db.t4g.micro",
            cpu_millis=1000,
            memory_bytes=GIB,
            storage_bytes=20 * GIB,
        ),
        credentials=None if action == "delete" else CREDENTIALS,
    )


def owned_instance(job: DatabaseExecutionClaim, status: str = "available") -> dict:
    return {
        "DBInstanceIdentifier": rds_identifier(job),
        "DBInstanceArn": "arn:aws:rds:eu-central-1:123456789012:db/example",
        "DBInstanceStatus": status,
        "Engine": "postgres",
        "EngineVersion": job.specification.version,
        "DBInstanceClass": "db.t4g.micro",
        "AllocatedStorage": 20,
        "StorageType": "gp3",
        "DBPortNumber": 5432,
        "StorageEncrypted": True,
        "PubliclyAccessible": False,
        "DeletionProtection": False,
        "DBSubnetGroup": {"DBSubnetGroupName": "private-databases"},
        "VpcSecurityGroups": [{"VpcSecurityGroupId": "sg-0123456789abcdef0"}],
        "Endpoint": {"Address": "database.example.eu-central-1.rds.amazonaws.com", "Port": 5432},
    }


def rds_identifier(job: DatabaseExecutionClaim) -> str:
    ownership_key = f"{job.installation_id}:{job.target_id}:{job.resource_id}".encode("ascii")
    return f"dh-{hashlib.sha256(ownership_key).hexdigest()[:60]}"


class FakeWaiter:
    def __init__(self, client, name):
        self.client = client
        self.name = name

    def wait(self, **kwargs):
        self.client.wait_calls.append((self.name, kwargs))
        if self.name == "db_instance_deleted":
            self.client.instance = None


class FakePaginator:
    def __init__(self, client):
        self.client = client

    def paginate(self):
        return [{"DBInstances": [] if self.client.instance is None else [self.client.instance]}]


class FakeRdsClient:
    def __init__(self, job, *, instance=None):
        self.job = job
        self.instance = instance
        self.create_calls = []
        self.delete_calls = []
        self.wait_calls = []
        self.closed = False

    def close(self):
        self.closed = True

    def describe_db_instances(self, **kwargs):
        if self.instance is None:
            raise ClientError(
                {"Error": {"Code": "DBInstanceNotFound", "Message": "not found"}},
                "DescribeDBInstances",
            )
        return {"DBInstances": [self.instance]}

    def create_db_instance(self, **kwargs):
        self.create_calls.append(kwargs)
        self.instance = owned_instance(self.job)
        return {"DBInstance": self.instance}

    def delete_db_instance(self, **kwargs):
        self.delete_calls.append(kwargs)

    def get_waiter(self, name):
        return FakeWaiter(self, name)

    def list_tags_for_resource(self, **kwargs):
        return {
            "TagList": [
                {"Key": "devhub:managed-by", "Value": "developers-hub"},
                {"Key": "devhub:installation-id", "Value": str(self.job.installation_id)},
                {"Key": "devhub:resource-id", "Value": str(self.job.resource_id)},
                {"Key": "devhub:target-id", "Value": self.job.target_id},
                {"Key": "devhub:generation", "Value": str(self.job.generation)},
            ]
        }

    def get_paginator(self, operation_name):
        assert operation_name == "describe_db_instances"
        return FakePaginator(self)


class FakeCursor:
    def __init__(self):
        self.executed = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def execute(self, query, parameters=None):
        self.executed.append((query, parameters))

    def fetchone(self):
        return None


class FakeConnection:
    def __init__(self):
        self.cursor_instance = FakeCursor()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def cursor(self):
        return self.cursor_instance


def make_provider(client) -> AwsRdsPostgresProvider:
    return AwsRdsPostgresProvider(
        client=client,
        target_id=TARGET_ID,
        postgres_version="16.4",
        subnet_group="private-databases",
        security_group_ids=("sg-0123456789abcdef0",),
        instance_class="db.t4g.micro",
        storage_gib=20,
        ca_certificate_pem=CA_CERTIFICATE,
    )


def test_provision_creates_private_encrypted_instance_and_bootstraps_user(monkeypatch):
    job = database_job()
    client = FakeRdsClient(job)
    provider = make_provider(client)
    connections = []

    def connect(**kwargs):
        connection = FakeConnection()
        connections.append((kwargs, connection))
        return connection

    monkeypatch.setattr(aws_rds_postgres.psycopg, "connect", connect)
    endpoint = asyncio.run(provider.provision(job))

    assert endpoint.host == "database.example.eu-central-1.rds.amazonaws.com"
    assert endpoint.port == 5432
    assert endpoint.provider_id == rds_identifier(job)
    request = client.create_calls[0]
    assert request["PubliclyAccessible"] is False
    assert request["StorageEncrypted"] is True
    assert request["DeletionProtection"] is False
    assert request["DBSubnetGroupName"] == "private-databases"
    assert request["VpcSecurityGroupIds"] == ["sg-0123456789abcdef0"]
    assert "SkipFinalSnapshot" not in request
    assert all(call[0]["sslmode"] == "verify-full" for call in connections)
    assert len(connections) == 2
    assert client.wait_calls[0][1]["WaiterConfig"] == {"Delay": 30, "MaxAttempts": 120}
    provider.close()
    assert client.closed


def test_provision_reuses_owned_instance_without_duplicate_create(monkeypatch):
    job = database_job()
    client = FakeRdsClient(job, instance=owned_instance(job))
    provider = make_provider(client)
    monkeypatch.setattr(aws_rds_postgres.psycopg, "connect", lambda **kwargs: FakeConnection())

    endpoint = asyncio.run(provider.provision(job))

    assert endpoint.port == 5432
    assert client.create_calls == []


def test_delete_waits_for_confirmed_absence():
    job = database_job("delete")
    client = FakeRdsClient(job, instance=owned_instance(job))
    provider = make_provider(client)

    result = asyncio.run(provider.delete(job))

    assert result.absent is True
    assert result.observed_owned_object is True
    assert client.delete_calls == [
        {
            "DBInstanceIdentifier": rds_identifier(job),
            "SkipFinalSnapshot": True,
            "DeleteAutomatedBackups": True,
        }
    ]
    assert client.wait_calls[0][0] == "db_instance_deleted"


def test_delete_remains_possible_after_operator_updates_network_configuration():
    job = database_job("delete")
    client = FakeRdsClient(job, instance=owned_instance(job))
    provider = AwsRdsPostgresProvider(
        client=client,
        target_id=TARGET_ID,
        postgres_version="17.2",
        subnet_group="replacement-private-subnets",
        security_group_ids=("sg-abcdef01234567890",),
        instance_class="db.t4g.small",
        storage_gib=40,
        ca_certificate_pem=CA_CERTIFICATE,
    )

    result = asyncio.run(provider.delete(job))

    assert result.absent
    assert client.delete_calls


def test_delete_remains_possible_after_instance_configuration_changes():
    job = database_job("delete")
    instance = owned_instance(job)
    instance.update(
        {
            "EngineVersion": "17.2",
            "DBInstanceClass": "db.t4g.small",
            "AllocatedStorage": 40,
            "PubliclyAccessible": True,
            "StorageEncrypted": False,
            "DBSubnetGroup": {"DBSubnetGroupName": "replacement-private-subnets"},
            "VpcSecurityGroups": [{"VpcSecurityGroupId": "sg-abcdef01234567890"}],
        }
    )
    client = FakeRdsClient(job, instance=instance)
    provider = make_provider(client)

    result = asyncio.run(provider.delete(job))

    assert result.absent
    assert client.delete_calls


def test_delete_refuses_instance_without_matching_ownership():
    job = database_job("delete")
    client = FakeRdsClient(job, instance=owned_instance(job))
    client.list_tags_for_resource = lambda **kwargs: {"TagList": []}
    provider = make_provider(client)

    with pytest.raises(ProviderFailure, match="aws_rds_ownership_unconfirmed"):
        asyncio.run(provider.delete(job))

    assert client.delete_calls == []


def test_discovery_is_limited_to_this_installation_and_target():
    job = database_job()
    client = FakeRdsClient(job, instance=owned_instance(job))
    provider = make_provider(client)

    resource_ids = asyncio.run(provider.discover(job.installation_id))

    assert resource_ids == (job.resource_id,)


def test_ca_certificate_is_required_before_provider_start():
    job = database_job()
    client = FakeRdsClient(job)
    with pytest.raises(ValueError, match="configuration"):
        AwsRdsPostgresProvider(
            client=client,
            target_id=TARGET_ID,
            postgres_version="16.4",
            subnet_group="private-databases",
            security_group_ids=("sg-0123456789abcdef0",),
            instance_class="db.t4g.micro",
            storage_gib=20,
            ca_certificate_pem="not-a-certificate",
        )
