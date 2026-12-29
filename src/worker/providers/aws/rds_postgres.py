"""Private, installation-scoped PostgreSQL instances on Amazon RDS."""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import tempfile
from collections.abc import Callable
from typing import Any, TypeVar, cast
from uuid import UUID

import psycopg
from botocore.config import Config  # type: ignore[import-untyped]
from botocore.exceptions import (  # type: ignore[import-untyped]
    BotoCoreError,
    ClientError,
    NoCredentialsError,
    NoRegionError,
)
from psycopg import sql

from hub.domain.resources.specification import DatabaseSpecification
from worker.jobs.resources.contracts import (
    DatabaseCredentials,
    DatabaseExecutionClaim,
    DatabaseProvider,
    DeletionObservation,
    ProviderFailure,
    ResourceProviderEndpoint,
)

_TAG_MANAGED = "devhub:managed-by"
_TAG_INSTALLATION = "devhub:installation-id"
_TAG_RESOURCE = "devhub:resource-id"
_TAG_TARGET = "devhub:target-id"
_TAG_GENERATION = "devhub:generation"
_GIB = 1024**3
_ADMIN_USER = "devhub_admin"
_IDENTIFIER = re.compile(r"dh-[a-f0-9]{60}\Z")
_TARGET_ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,99}\Z")
_DB_CLASS = re.compile(r"db\.[a-z0-9.]+\Z")
_SG_ID = re.compile(r"sg-[0-9a-f]{8,17}\Z")
_T = TypeVar("_T")


class AwsRdsPostgresProvider(DatabaseProvider):
    """Idempotent RDS adapter; it never creates public databases or snapshots."""

    def __init__(
        self,
        *,
        client: Any,
        target_id: str,
        postgres_version: str,
        subnet_group: str,
        security_group_ids: tuple[str, ...],
        instance_class: str,
        storage_gib: int,
        ca_certificate_pem: str,
    ) -> None:
        if (
            not isinstance(target_id, str)
            or not _TARGET_ID.fullmatch(target_id)
            or not isinstance(postgres_version, str)
            or not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,3})?", postgres_version)
            or not isinstance(subnet_group, str)
            or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9-]{0,254}", subnet_group)
            or not isinstance(security_group_ids, tuple)
            or not security_group_ids
            or len(set(security_group_ids)) != len(security_group_ids)
            or any(
                not isinstance(item, str) or not _SG_ID.fullmatch(item)
                for item in security_group_ids
            )
            or not isinstance(instance_class, str)
            or not _DB_CLASS.fullmatch(instance_class)
            or isinstance(storage_gib, bool)
            or not isinstance(storage_gib, int)
            or storage_gib < 20
            or not isinstance(ca_certificate_pem, str)
            or "-----BEGIN CERTIFICATE-----" not in ca_certificate_pem
            or "-----END CERTIFICATE-----" not in ca_certificate_pem
        ):
            raise ValueError("AWS RDS PostgreSQL target configuration is invalid")
        self._client = client
        self._target_id = target_id
        self._postgres_version = postgres_version
        self._subnet_group = subnet_group
        self._security_group_ids = security_group_ids
        self._instance_class = instance_class
        self._storage_gib = storage_gib
        self._certificate_directory = tempfile.TemporaryDirectory(prefix="devhub-rds-ca-")
        self._certificate_path = os.path.join(self._certificate_directory.name, "rds-ca.pem")
        descriptor = os.open(self._certificate_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as certificate_file:
            certificate_file.write(ca_certificate_pem)

    @classmethod
    def from_aws_default_chain(
        cls,
        *,
        region: str,
        target_id: str,
        postgres_version: str,
        subnet_group: str,
        security_group_ids: tuple[str, ...],
        instance_class: str,
        storage_gib: int,
        ca_certificate_pem: str,
    ) -> AwsRdsPostgresProvider:
        import boto3  # type: ignore[import-untyped]

        client = boto3.Session(region_name=region).client(
            "rds",
            config=Config(
                connect_timeout=5,
                read_timeout=30,
                retries={"mode": "standard", "total_max_attempts": 3},
            ),
        )
        return cls(
            client=client,
            target_id=target_id,
            postgres_version=postgres_version,
            subnet_group=subnet_group,
            security_group_ids=security_group_ids,
            instance_class=instance_class,
            storage_gib=storage_gib,
            ca_certificate_pem=ca_certificate_pem,
        )

    def close(self) -> None:
        try:
            self._client.close()
        finally:
            self._certificate_directory.cleanup()

    async def provision(self, claim: DatabaseExecutionClaim) -> ResourceProviderEndpoint:
        return await self._threaded(self._provision, claim)

    async def delete(self, claim: DatabaseExecutionClaim) -> DeletionObservation:
        return await self._threaded(self._delete, claim)

    async def inspect(self, claim: DatabaseExecutionClaim) -> ResourceProviderEndpoint | None:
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
            uncertain = code not in {
                "AccessDenied",
                "AccessDeniedException",
                "DBInstanceNotFound",
                "DBSubnetGroupNotFoundFault",
                "InvalidParameterValue",
                "InvalidParameterCombination",
                "UnauthorizedOperation",
            }
            raise ProviderFailure("aws_rds_provider_unavailable", uncertain=uncertain) from None
        except BotoCoreError as error:
            uncertain = not error.__class__.__name__.startswith("ParamValidation")
            raise ProviderFailure(
                "aws_rds_provider_unavailable" if uncertain else "aws_request_invalid",
                uncertain=uncertain,
            ) from None
        except (psycopg.Error, OSError):
            raise ProviderFailure("aws_rds_database_unavailable", uncertain=True) from None
        except Exception:
            raise ProviderFailure("aws_rds_provider_unavailable", uncertain=True) from None

    @staticmethod
    def _identifier(claim: DatabaseExecutionClaim) -> str:
        ownership_key = f"{claim.installation_id}:{claim.target_id}:{claim.resource_id}".encode(
            "ascii"
        )
        return f"dh-{hashlib.sha256(ownership_key).hexdigest()[:60]}"

    @staticmethod
    def _tags(claim: DatabaseExecutionClaim) -> list[dict[str, str]]:
        return [
            {"Key": _TAG_MANAGED, "Value": "developers-hub"},
            {"Key": _TAG_INSTALLATION, "Value": str(claim.installation_id)},
            {"Key": _TAG_RESOURCE, "Value": str(claim.resource_id)},
            {"Key": _TAG_TARGET, "Value": claim.target_id},
            {"Key": _TAG_GENERATION, "Value": str(claim.generation)},
        ]

    @staticmethod
    def _not_found(error: ClientError) -> bool:
        return str(error.response.get("Error", {}).get("Code", "")) == "DBInstanceNotFound"

    def _describe(self, identifier: str) -> dict[str, Any] | None:
        try:
            response = self._client.describe_db_instances(DBInstanceIdentifier=identifier)
        except ClientError as error:
            if self._not_found(error):
                return None
            raise
        instances = response.get("DBInstances")
        if not isinstance(instances, list) or len(instances) != 1:
            raise ProviderFailure("aws_rds_observation_invalid", uncertain=True)
        instance = instances[0]
        if not isinstance(instance, dict) or instance.get("DBInstanceIdentifier") != identifier:
            raise ProviderFailure("aws_rds_observation_invalid", uncertain=True)
        return instance

    def _require_owned(
        self,
        instance: dict[str, Any],
        claim: DatabaseExecutionClaim,
        *,
        require_current_network: bool = True,
    ) -> None:
        if instance.get("DBInstanceArn") is None:
            raise ProviderFailure("aws_rds_ownership_unconfirmed", uncertain=True)
        response = self._client.list_tags_for_resource(ResourceName=instance["DBInstanceArn"])
        tag_list = response.get("TagList")
        tags = {
            item.get("Key"): item.get("Value") for item in tag_list or () if isinstance(item, dict)
        }
        expected = {item["Key"]: item["Value"] for item in self._tags(claim)}
        groups = {
            item.get("VpcSecurityGroupId")
            for item in instance.get("VpcSecurityGroups", ())
            if isinstance(item, dict)
        }
        ownership_mismatch = any(tags.get(key) != value for key, value in expected.items())
        configuration_mismatch = require_current_network and (
            instance.get("EngineVersion") != claim.specification.version
            or instance.get("DBInstanceClass") != claim.specification.size_id
            or instance.get("AllocatedStorage") != claim.specification.storage_bytes // _GIB
            or instance.get("StorageType") != "gp3"
            or instance.get("DBPortNumber") != 5432
            or instance.get("StorageEncrypted") is not True
            or instance.get("PubliclyAccessible") is not False
            or instance.get("DeletionProtection") is not False
            or instance.get("DBSubnetGroup", {}).get("DBSubnetGroupName") != self._subnet_group
            or groups != set(self._security_group_ids)
        )
        if ownership_mismatch or instance.get("Engine") != "postgres" or configuration_mismatch:
            raise ProviderFailure("aws_rds_ownership_unconfirmed", uncertain=False)

    def _validate_claim(self, claim: DatabaseExecutionClaim) -> DatabaseCredentials | None:
        if (
            claim.action not in {"provision", "delete", "reconcile"}
            or claim.target_id != self._target_id
            or not isinstance(claim.specification, DatabaseSpecification)
            or claim.specification.template_id != "postgres"
            or (
                claim.action != "delete"
                and (
                    claim.specification.version != self._postgres_version
                    or claim.specification.size_id != self._instance_class
                    or claim.specification.storage_bytes != self._storage_gib * _GIB
                )
            )
            or (
                claim.credentials is not None
                and not isinstance(claim.credentials, DatabaseCredentials)
            )
            or (claim.action in {"provision", "reconcile"} and claim.credentials is None)
        ):
            raise ProviderFailure("resource_specification_mismatch", uncertain=False)
        if claim.credentials is not None and (
            not re.fullmatch(r"u_[a-f0-9]{20}", claim.credentials.user)
            or not re.fullmatch(r"db_[a-f0-9]{20}", claim.credentials.database)
            or not claim.credentials.password
            or not claim.credentials.administrator_password
        ):
            raise ProviderFailure("database_credentials_invalid", uncertain=False)
        return claim.credentials

    def _provision(self, claim: DatabaseExecutionClaim) -> ResourceProviderEndpoint:
        credentials = self._validate_claim(claim)
        if credentials is None:
            raise ProviderFailure("database_credentials_unavailable", uncertain=False)
        identifier = self._identifier(claim)
        instance = self._describe(identifier)
        if instance is None:
            self._client.create_db_instance(
                DBInstanceIdentifier=identifier,
                DBInstanceClass=self._instance_class,
                Engine="postgres",
                EngineVersion=claim.specification.version,
                AllocatedStorage=self._storage_gib,
                StorageType="gp3",
                StorageEncrypted=True,
                MasterUsername=_ADMIN_USER,
                MasterUserPassword=credentials.administrator_password,
                DBName=credentials.database,
                DBSubnetGroupName=self._subnet_group,
                VpcSecurityGroupIds=list(self._security_group_ids),
                PubliclyAccessible=False,
                MultiAZ=False,
                BackupRetentionPeriod=0,
                DeletionProtection=False,
                AutoMinorVersionUpgrade=False,
                CopyTagsToSnapshot=False,
                Tags=self._tags(claim),
            )
            self._client.get_waiter("db_instance_available").wait(
                DBInstanceIdentifier=identifier,
                WaiterConfig={"Delay": 30, "MaxAttempts": 120},
            )
            instance = self._describe(identifier)
            if instance is None:
                raise ProviderFailure("aws_rds_instance_missing", uncertain=True)
        self._require_owned(instance, claim)
        if instance.get("DBInstanceStatus") != "available":
            self._client.get_waiter("db_instance_available").wait(
                DBInstanceIdentifier=identifier,
                WaiterConfig={"Delay": 30, "MaxAttempts": 120},
            )
            instance = self._describe(identifier)
            if instance is None:
                raise ProviderFailure("aws_rds_instance_missing", uncertain=True)
            self._require_owned(instance, claim)
        if instance.get("DBInstanceStatus") != "available":
            raise ProviderFailure("aws_rds_instance_not_ready", uncertain=True)
        endpoint = instance.get("Endpoint")
        if (
            not isinstance(endpoint, dict)
            or not isinstance(endpoint.get("Address"), str)
            or re.search(r"\.rds\.amazonaws\.com(?:\.cn)?\Z", endpoint["Address"]) is None
            or endpoint.get("Port") != 5432
        ):
            raise ProviderFailure("aws_rds_endpoint_invalid", uncertain=True)
        self._ensure_application_user(endpoint["Address"], credentials)
        return ResourceProviderEndpoint(endpoint["Address"], 5432, provider_id=identifier)

    def _ensure_application_user(self, host: str, credentials: DatabaseCredentials) -> None:
        connection_args = {
            "host": host,
            "port": 5432,
            "user": _ADMIN_USER,
            "password": credentials.administrator_password,
            "dbname": "postgres",
            "sslmode": "verify-full",
            "sslrootcert": self._certificate_path,
            "connect_timeout": 10,
        }
        connect = cast(Any, psycopg.connect)
        with connect(**connection_args) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (credentials.user,))
                if cursor.fetchone() is None:
                    cursor.execute(
                        sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                            sql.Identifier(credentials.user), sql.Literal(credentials.password)
                        )
                    )
                else:
                    cursor.execute(
                        sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {}").format(
                            sql.Identifier(credentials.user), sql.Literal(credentials.password)
                        )
                    )
                cursor.execute(
                    sql.SQL("GRANT CONNECT, TEMPORARY ON DATABASE {} TO {}").format(
                        sql.Identifier(credentials.database), sql.Identifier(credentials.user)
                    )
                )
        connection_args["dbname"] = credentials.database
        connection_args["user"] = credentials.user
        connection_args["password"] = credentials.password
        with connect(**connection_args) as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    sql.SQL("GRANT USAGE, CREATE ON SCHEMA public TO {}").format(
                        sql.Identifier(credentials.user)
                    )
                )

    def _inspect(self, claim: DatabaseExecutionClaim) -> ResourceProviderEndpoint | None:
        self._validate_claim(claim)
        instance = self._describe(self._identifier(claim))
        if instance is None:
            return None
        self._require_owned(instance, claim)
        if instance.get("DBInstanceStatus") != "available":
            raise ProviderFailure("aws_rds_instance_not_ready", uncertain=True)
        endpoint = instance.get("Endpoint")
        if (
            not isinstance(endpoint, dict)
            or not isinstance(endpoint.get("Address"), str)
            or re.search(r"\.rds\.amazonaws\.com(?:\.cn)?\Z", endpoint["Address"]) is None
            or endpoint.get("Port") != 5432
        ):
            raise ProviderFailure("aws_rds_endpoint_invalid", uncertain=True)
        return ResourceProviderEndpoint(
            endpoint["Address"], 5432, provider_id=self._identifier(claim)
        )

    def _delete(self, claim: DatabaseExecutionClaim) -> DeletionObservation:
        self._validate_claim(claim)
        identifier = self._identifier(claim)
        instance = self._describe(identifier)
        if instance is None:
            return DeletionObservation(absent=True, observed_owned_object=False)
        self._require_owned(instance, claim, require_current_network=False)
        if instance.get("DBInstanceStatus") != "deleting":
            self._client.delete_db_instance(
                DBInstanceIdentifier=identifier,
                SkipFinalSnapshot=True,
                DeleteAutomatedBackups=True,
            )
        self._client.get_waiter("db_instance_deleted").wait(
            DBInstanceIdentifier=identifier,
            WaiterConfig={"Delay": 30, "MaxAttempts": 120},
        )
        if self._describe(identifier) is not None:
            raise ProviderFailure("aws_rds_deletion_unconfirmed", uncertain=True)
        return DeletionObservation(absent=True, observed_owned_object=True)

    def _discover(self, installation_id: UUID) -> tuple[UUID, ...]:
        resource_ids: set[UUID] = set()
        paginator = self._client.get_paginator("describe_db_instances")
        for page in paginator.paginate():
            for instance in page.get("DBInstances", ()):
                if not isinstance(instance, dict) or not _IDENTIFIER.fullmatch(
                    str(instance.get("DBInstanceIdentifier", ""))
                ):
                    continue
                arn = instance.get("DBInstanceArn")
                if not isinstance(arn, str):
                    continue
                tag_response = self._client.list_tags_for_resource(ResourceName=arn)
                tags = {
                    item.get("Key"): item.get("Value")
                    for item in tag_response.get("TagList", ())
                    if isinstance(item, dict)
                }
                if (
                    tags.get(_TAG_MANAGED) == "developers-hub"
                    and tags.get(_TAG_INSTALLATION) == str(installation_id)
                    and tags.get(_TAG_TARGET) == self._target_id
                ):
                    try:
                        resource_ids.add(UUID(tags[_TAG_RESOURCE]))
                    except (KeyError, ValueError):
                        continue
        return tuple(sorted(resource_ids, key=str))
