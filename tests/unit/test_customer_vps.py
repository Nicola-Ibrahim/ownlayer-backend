import asyncio
import base64
import hashlib
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError

from hub.application.infrastructure.servers.get_server_verification import (
    GetServerVerificationHandler,
    GetServerVerificationQuery,
)
from hub.application.infrastructure.servers.register_server import (
    RegisterServerCommand,
    RegisterServerHandler,
)
from hub.application.infrastructure.servers.request_server_verification import (
    RequestServerVerificationCommand,
    RequestServerVerificationHandler,
    ServerVerificationResult,
)
from hub.application.interfaces.infrastructure import (
    CustomerVpsRepository,
    ServerCredentialCipherError,
    ServerVerificationRepository,
    SshPrivateKey,
)
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import DomainError
from hub.domain.infrastructure.server import (
    CustomerServerStatus,
    CustomerVps,
    VpsInspection,
)
from hub.domain.infrastructure.server_verification import (
    ServerVerificationOperation,
    ServerVerificationStatus,
)
from hub.infra.security.server_credentials import FernetServerCredentialCipher
from worker.jobs.servers.contracts import (
    VerificationServer,
    VpsVerificationError,
    WorkerPrivateKey,
)
from worker.providers.ansible.configurator import AnsibleCustomerVpsConfigurator
from worker.providers.ansible.openssh import OpenSshVpsVerifier, _process, _ProcessResult

NOW = datetime(2026, 12, 13, tzinfo=UTC)
_HOST_KEY = base64.b64encode(b"mock ed25519 SSH host public key").decode("ascii")
FINGERPRINT = "SHA256:" + base64.b64encode(
    hashlib.sha256(base64.b64decode(_HOST_KEY)).digest()
).decode("ascii").rstrip("=")


def registered_server(*, host: str = "vps.example.com", fingerprint: str = FINGERPRINT):
    return CustomerVps.register(
        server_id=uuid4(),
        organization_id=uuid4(),
        name="Development VPS",
        hostname=host,
        port=2222,
        username="devops",
        host_key_fingerprint=fingerprint,
        now=NOW,
    )


def verification_server(server: CustomerVps) -> VerificationServer:
    return VerificationServer(
        hostname=server.hostname,
        port=server.port,
        username=server.username,
        host_key_fingerprint=server.host_key_fingerprint,
        server_id=server.id,
    )


async def resolve_public_host(_host: str, _port: int) -> tuple[str, ...]:
    return ("1.1.1.1",)


class FakeCustomerVpsRepository(CustomerVpsRepository):
    def __init__(self) -> None:
        self.server = None
        self.ciphertext = None
        self.key_id = None
        self.deployment_ciphertext = None
        self.deployment_key_id = None
        self.now = NOW

    async def current_time(self):
        return self.now

    async def add(self, server, *, credential_ciphertext, credential_key_id):
        self.server = server
        self.ciphertext = credential_ciphertext
        self.key_id = credential_key_id
        return True

    async def get(self, *, organization_id, server_id):
        if (
            self.server is not None
            and self.server.organization_id == organization_id
            and self.server.id == server_id
        ):
            return self.server
        return None

    async def get_for_update(self, *, organization_id, server_id):
        server = await self.get(organization_id=organization_id, server_id=server_id)
        if server is None:
            return None
        return server, self.ciphertext, self.key_id

    async def list(self, *, organization_id, after, limit):
        return () if self.server is None else (self.server,)

    async def save(self, server, *, expected_version):
        if self.server is None or self.server.version != expected_version:
            return False
        self.server = server
        return True

    async def disconnect(self, server, *, expected_version):
        if self.server is None or self.server.version != expected_version:
            return False
        self.server = server
        self.ciphertext = None
        self.key_id = None
        self.deployment_ciphertext = None
        self.deployment_key_id = None
        return True

    async def save_deployment_credential(self, server, *, ciphertext, key_id, expected_version):
        if self.server is None or self.server.version != expected_version:
            return False
        self.server = server
        self.deployment_ciphertext = ciphertext
        self.deployment_key_id = key_id
        return True

    async def get_deployment_credential(self, *, organization_id, server_id):
        if (
            self.server is None
            or self.server.organization_id != organization_id
            or self.server.id != server_id
            or self.server.status is not CustomerServerStatus.VERIFIED
        ):
            return None, None
        return self.deployment_ciphertext, self.deployment_key_id


class FakeServerVerificationRepository(ServerVerificationRepository):
    def __init__(self) -> None:
        self.operations = {}

    async def add(self, operation):
        if await self.get_active(
            organization_id=operation.organization_id, server_id=operation.server_id
        ):
            return False
        self.operations[operation.id] = operation
        return True

    async def get_active(self, *, organization_id, server_id):
        return next(
            (
                operation
                for operation in self.operations.values()
                if operation.organization_id == organization_id
                and operation.server_id == server_id
                and operation.status
                in {ServerVerificationStatus.PENDING, ServerVerificationStatus.RUNNING}
            ),
            None,
        )

    async def get_active_for_update(self, *, organization_id, server_id):
        return await self.get_active(organization_id=organization_id, server_id=server_id)

    async def get_latest(self, *, organization_id, server_id):
        matching = [
            operation
            for operation in self.operations.values()
            if operation.organization_id == organization_id and operation.server_id == server_id
        ]
        return max(matching, key=lambda operation: operation.created_at) if matching else None

    async def get_by_id(self, *, organization_id, server_id, operation_id):
        operation = self.operations.get(operation_id)
        if (
            operation is None
            or operation.organization_id != organization_id
            or operation.server_id != server_id
        ):
            return None
        return operation

    async def get_for_update(self, operation_id):
        return self.operations.get(operation_id)

    async def save(self, operation):
        self.operations[operation.id] = operation


class FakeServerVerificationScheduler:
    def __init__(self) -> None:
        self.scheduled = []

    async def schedule(self, message, *, available_at=None):
        self.scheduled.append((UUID(message.payload["operation_id"]), available_at))


def test_server_private_key_is_encrypted_and_bound_to_server_and_organization():
    cipher = FernetServerCredentialCipher(Fernet.generate_key().decode(), "key-1")
    server = registered_server()
    key = SshPrivateKey("-----BEGIN OPENSSH PRIVATE KEY-----\nsecret-material\n")

    ciphertext = cipher.encrypt(
        server_id=server.id,
        organization_id=server.organization_id,
        private_key=key,
    )

    assert key.value.encode() not in ciphertext
    assert (
        cipher.decrypt(
            server_id=server.id,
            organization_id=server.organization_id,
            ciphertext=ciphertext,
            key_id="key-1",
        )
        == key
    )
    with pytest.raises(ServerCredentialCipherError, match="binding"):
        cipher.decrypt(
            server_id=server.id,
            organization_id=uuid4(),
            ciphertext=ciphertext,
            key_id="key-1",
        )


def test_server_registration_stores_only_ciphertext_and_does_not_return_credentials():
    key_material = "-----BEGIN OPENSSH PRIVATE KEY-----\nsecret-material\n"
    repository = FakeCustomerVpsRepository()
    cipher = FernetServerCredentialCipher(Fernet.generate_key().decode(), "key-1")
    command = RegisterServerCommand(
        organization_id=uuid4(),
        name="Development",
        hostname="vps.example.com",
        port=22,
        username="devops",
        host_key_fingerprint=FINGERPRINT,
        private_key=key_material,
    )

    result = asyncio.run(RegisterServerHandler(repository, cipher).execute(command))

    assert repository.ciphertext is not None
    assert key_material.encode() not in repository.ciphertext
    assert "secret-material" not in result.model_dump_json()
    assert result.status == CustomerServerStatus.PENDING_VERIFICATION


def test_ssh_private_key_size_is_bounded_at_command_and_value_object_boundaries():
    oversized_key = "-----BEGIN OPENSSH PRIVATE KEY-----\n" + "x" * 16_384

    with pytest.raises(ValidationError):
        RegisterServerCommand(
            organization_id=uuid4(),
            name="Development",
            hostname="vps.example.com",
            port=22,
            username="devops",
            host_key_fingerprint=FINGERPRINT,
            private_key=oversized_key,
        )
    with pytest.raises(DomainError, match="private key"):
        SshPrivateKey(oversized_key)


def test_server_verification_is_persisted_and_scheduled_durably():
    repository = FakeCustomerVpsRepository()
    server = registered_server()
    key_material = "-----BEGIN OPENSSH PRIVATE KEY-----\nsecret-material\n"
    cipher = FernetServerCredentialCipher(Fernet.generate_key().decode(), "key-1")
    repository.server = server
    repository.ciphertext = cipher.encrypt(
        server_id=server.id,
        organization_id=server.organization_id,
        private_key=SshPrivateKey(key_material),
    )
    repository.key_id = cipher.key_id
    verifications = FakeServerVerificationRepository()
    scheduler = FakeServerVerificationScheduler()
    handler = RequestServerVerificationHandler(
        repository,
        verifications,
        scheduler,
        cipher,
        True,
    )
    command = RequestServerVerificationCommand(
        organization_id=server.organization_id, server_id=server.id
    )

    result = asyncio.run(handler.execute(command))

    assert isinstance(result, ServerVerificationResult)
    assert result.status is ServerVerificationStatus.PENDING
    assert len(verifications.operations) == 1
    assert scheduler.scheduled == [(result.operation_id, result.created_at)]
    assert repository.server is not None
    assert repository.server.status is CustomerServerStatus.PENDING_VERIFICATION

    repeated = asyncio.run(handler.execute(command))
    assert repeated.operation_id == result.operation_id
    assert len(verifications.operations) == 1
    assert len(scheduler.scheduled) == 1


def test_server_verification_rejects_disabled_capability_before_persisting_work():
    repository = FakeCustomerVpsRepository()
    verifications = FakeServerVerificationRepository()
    scheduler = FakeServerVerificationScheduler()
    cipher = FernetServerCredentialCipher(Fernet.generate_key().decode(), "key-1")
    handler = RequestServerVerificationHandler(
        repository,
        verifications,
        scheduler,
        cipher,
        False,
    )

    with pytest.raises(HubApplicationError, match="not enabled"):
        asyncio.run(
            handler.execute(
                RequestServerVerificationCommand(organization_id=uuid4(), server_id=uuid4())
            )
        )

    assert verifications.operations == {}
    assert scheduler.scheduled == []


def test_server_verification_status_query_keeps_the_requested_execution_identity():
    server = registered_server()
    verifications = FakeServerVerificationRepository()
    earlier = ServerVerificationOperation.request(
        operation_id=uuid4(),
        organization_id=server.organization_id,
        server_id=server.id,
        expected_server_version=1,
        now=NOW,
    )
    later = ServerVerificationOperation.request(
        operation_id=uuid4(),
        organization_id=server.organization_id,
        server_id=server.id,
        expected_server_version=1,
        now=NOW + timedelta(seconds=1),
    )
    claim = uuid4()
    completed = earlier.claim(token=claim, now=NOW, duration=timedelta(seconds=30)).succeed(
        token=claim, now=NOW + timedelta(seconds=1)
    )
    verifications.operations[earlier.id] = completed
    verifications.operations[later.id] = later

    result = asyncio.run(
        GetServerVerificationHandler(verifications).execute(
            GetServerVerificationQuery(
                organization_id=server.organization_id,
                server_id=server.id,
                operation_id=earlier.id,
            )
        )
    )

    assert result.operation_id == earlier.id


def test_server_verification_domain_fences_claims_and_retries_with_a_bound():
    operation = ServerVerificationOperation.request(
        operation_id=uuid4(),
        organization_id=uuid4(),
        server_id=uuid4(),
        expected_server_version=1,
        now=NOW,
    )
    token = uuid4()
    claimed = operation.claim(token=token, now=NOW, duration=timedelta(seconds=30))
    retry = claimed.fail(
        token=token,
        now=NOW,
        error_code="connectivity_failed",
        retryable=True,
    )

    assert retry.status is ServerVerificationStatus.PENDING
    assert retry.attempts == 1
    assert retry.dispatch_generation == 1
    assert retry.next_attempt_at > NOW
    with pytest.raises(DomainError, match="claim"):
        claimed.succeed(token=uuid4(), now=NOW)
    recovered = claimed.rearm(now=NOW + timedelta(seconds=31))
    assert recovered.status is ServerVerificationStatus.PENDING
    assert recovered.dispatch_generation == 1


def test_vps_registration_requires_public_destination_pinned_key_and_non_root_user():
    with pytest.raises(DomainError, match="globally routable"):
        registered_server(host="127.0.0.1")
    with pytest.raises(DomainError, match="non-root"):
        CustomerVps.register(
            server_id=uuid4(),
            organization_id=uuid4(),
            name="production",
            hostname="vps.example.com",
            port=22,
            username="root",
            host_key_fingerprint=FINGERPRINT,
            now=NOW,
        )
    with pytest.raises(DomainError, match="fingerprint"):
        registered_server(fingerprint="SHA256:untrusted")


def test_vps_verification_records_inspection_and_disconnect_is_terminal():
    server = registered_server()
    inspection = VpsInspection(
        address="1.1.1.1",
        operating_system="Linux",
        distribution="ubuntu",
        os_version="24.04",
        architecture="x86_64",
        cpu_count=4,
        memory_bytes=8 * 1024**3,
        available_storage_bytes=40 * 1024**3,
        docker_version="Docker version 27.1.0",
    )

    verified = server.confirm_verification(inspection=inspection, now=NOW)
    disconnected = verified.disconnect()

    assert verified.status is CustomerServerStatus.VERIFIED
    assert verified.version == 1
    assert verified.inspection == inspection
    assert disconnected.status is CustomerServerStatus.DISCONNECTED
    assert disconnected.version == 2
    assert disconnected.inspection is None
    with pytest.raises(DomainError, match="cannot be verified"):
        disconnected.confirm_verification(inspection=inspection, now=NOW)


def test_openssh_verifier_pins_the_expected_host_key_and_runs_only_fixed_probe():
    calls: list[tuple[str, ...]] = []

    def run(arguments, _timeout, _input_text):
        calls.append(tuple(arguments))
        if arguments[0] == "ssh-keygen":
            return _ProcessResult(0, "ssh-ed25519 public-key", "")
        if arguments[0] == "ssh-keyscan":
            return _ProcessResult(0, f"vps.example.com ssh-ed25519 {_HOST_KEY}\n", "")
        assert arguments[0] == "ssh"
        return _ProcessResult(
            0,
            "Linux\tubuntu\t24.04\tx86_64\t4\t8589934592\t42949672960\tDocker version 27.1.0\n",
            "",
        )

    server = registered_server()
    inspection = asyncio.run(
        OpenSshVpsVerifier(
            runner=run,
            resolver=resolve_public_host,
        ).verify(
            verification_server(server),
            WorkerPrivateKey("-----BEGIN OPENSSH PRIVATE KEY-----\nredacted\n"),
        )
    )

    assert inspection.address == "1.1.1.1"
    assert inspection.operating_system == "Linux"
    assert inspection.cpu_count == 4
    assert inspection.docker_version == "Docker version 27.1.0"
    ssh_call = calls[-1]
    assert ssh_call[0] == "ssh"
    assert "devops@1.1.1.1" in ssh_call
    assert server.hostname not in ssh_call
    assert "-----BEGIN OPENSSH PRIVATE KEY-----" not in " ".join(ssh_call)
    assert "-F" in ssh_call and "/dev/null" in ssh_call
    assert ssh_call[-1].startswith("printf '%s\\t%s")


def test_openssh_verifier_stops_when_host_key_does_not_match():
    calls = []

    def run(arguments, _timeout, _input_text):
        calls.append(tuple(arguments))
        if arguments[0] == "ssh-keygen":
            return _ProcessResult(0, "ssh-ed25519 public-key", "")
        return _ProcessResult(0, "vps.example.com ssh-ed25519 YW5vdGhlci1rZXk=\n", "")

    with pytest.raises(VpsVerificationError, match="does not match"):
        asyncio.run(
            OpenSshVpsVerifier(
                runner=run,
                resolver=resolve_public_host,
            ).verify(
                verification_server(registered_server()),
                WorkerPrivateKey("-----BEGIN OPENSSH PRIVATE KEY-----\nredacted\n"),
            )
        )
    assert all(call[0] != "ssh" for call in calls)


def test_ansible_configuration_uses_ephemeral_key_and_pinned_nonstandard_port():
    calls = []

    def ssh_runner(arguments, _timeout, _input_text):
        calls.append(tuple(arguments))
        if arguments[0] == "ssh-keygen":
            return _ProcessResult(0, "ssh-ed25519 public-key", "")
        assert arguments[0] == "ssh-keyscan"
        return _ProcessResult(0, f"vps.example.com ssh-ed25519 {_HOST_KEY}\n", "")

    def ansible_runner(arguments, _timeout, environment):
        calls.append(tuple(arguments))
        inventory = Path(arguments[arguments.index("--inventory") + 1])
        assert inventory.stat().st_mode & 0o777 == 0o600
        content = inventory.read_text()
        assert "ansible_host=1.1.1.1" in content
        assert "StrictHostKeyChecking=yes" in content
        assert "ansible_user=devops" in content
        assert "-----BEGIN OPENSSH PRIVATE KEY-----" not in content
        key_path = Path(content.split("ansible_ssh_private_key_file=")[1].split()[0])
        assert key_path.stat().st_mode & 0o777 == 0o600
        assert key_path.read_text().startswith("-----BEGIN OPENSSH PRIVATE KEY-----")
        known_hosts_path = Path(content.split("UserKnownHostsFile=")[1].split()[0])
        assert known_hosts_path.read_text().startswith("[devhub-")
        assert known_hosts_path.read_text().split()[0].startswith("[devhub-")
        assert known_hosts_path.read_text().split()[0].endswith(":2222")
        assert environment["ANSIBLE_HOST_KEY_CHECKING"] == "True"
        extra_vars = Path(arguments[arguments.index("--extra-vars") + 1][1:])
        assert extra_vars.stat().st_mode & 0o777 == 0o600
        assert json.loads(extra_vars.read_text()) == {
            "devhub_deployment_public_key": "ssh-ed25519 YWJj deployment"
        }
        return _ProcessResult(0, "", "")

    server = registered_server().confirm_verification(
        inspection=VpsInspection(
            address="1.1.1.1",
            operating_system="Linux",
            distribution="ubuntu",
            os_version="24.04",
            architecture="x86_64",
            cpu_count=2,
            memory_bytes=1024,
            available_storage_bytes=2048,
            docker_version=None,
        ),
        now=NOW,
    )
    configurator = AnsibleCustomerVpsConfigurator(
        Path(__file__).parents[2]
        / "src/worker/templates/ansible/customer-vps/1.0.0/configure_docker.yml",
        runner=ssh_runner,
        resolver=resolve_public_host,
        ansible_runner=ansible_runner,
    )
    asyncio.run(
        configurator.configure(
            server,
            SshPrivateKey("-----BEGIN OPENSSH PRIVATE KEY-----\nredacted\n"),
            deployment_public_key="ssh-ed25519 YWJj deployment",
        )
    )

    assert calls[-1][0] == "ansible-playbook"


def test_openssh_verifier_rejects_non_public_dns_results_before_network_io():
    calls = []

    async def private_resolver(_host: str, _port: int) -> tuple[str, ...]:
        return ("169.254.169.254",)

    verifier = OpenSshVpsVerifier(
        runner=lambda arguments, _timeout, _input_text: (
            calls.append(tuple(arguments)) or _ProcessResult(0, "", "")
        ),
        resolver=private_resolver,
    )
    with pytest.raises(VpsVerificationError, match="public network"):
        asyncio.run(
            verifier.verify(
                verification_server(registered_server()),
                WorkerPrivateKey("-----BEGIN OPENSSH PRIVATE KEY-----\nredacted\n"),
            )
        )
    assert calls == []


def test_ssh_subprocess_output_is_bounded_while_the_process_runs():
    with pytest.raises(OSError, match="output exceeded its limit"):
        _process(
            [sys.executable, "-c", "print('x' * 70000)"],
            timeout=5,
            input_text=None,
        )
