"""Run the approved customer VPS configuration playbook."""

import asyncio
import ipaddress
import json
import os
import subprocess
import tempfile
from collections.abc import Sequence
from pathlib import Path

from hub.domain.infrastructure.server import CustomerVps
from worker.jobs.servers.contracts import VerificationServer
from worker.jobs.servers.legacy_contracts import (
    ServerConfigurationError,
    ServerConfigurator,
    SshPrivateKey,
    VpsVerificationError,
)
from worker.providers.ansible.openssh import (
    AddressResolver,
    AnsibleProcessRunner,
    OpenSshVpsVerifier,
    ProcessRunner,
    _bounded_process,
    _process,
    _ProcessResult,
    _resolve_public_addresses,
)


class AnsibleCustomerVpsConfigurator(ServerConfigurator):
    """Apply the fixed runtime playbook over fingerprint-verified SSH only."""

    def __init__(
        self,
        playbook_path: Path,
        runner: ProcessRunner = _process,
        resolver: AddressResolver = _resolve_public_addresses,
        timeout_seconds: float = 1800,
        ansible_runner: AnsibleProcessRunner = _bounded_process,
    ) -> None:
        self._runner = runner
        self._playbook_path = playbook_path
        self._resolver = resolver
        self._timeout_seconds = timeout_seconds
        self._ansible_runner = ansible_runner
        self._verifier = OpenSshVpsVerifier(runner=runner, resolver=resolver)

    async def configure(
        self,
        server: CustomerVps,
        private_key: SshPrivateKey,
        *,
        deployment_public_key: str | None,
    ) -> None:
        if (
            server.status.value != "verified"
            or server.inspection is None
            or not self._playbook_path.is_file()
        ):
            raise ServerConfigurationError("Verified customer server configuration is unavailable.")
        try:
            addresses = await self._resolver(server.hostname, server.port)
            parsed = tuple(ipaddress.ip_address(address) for address in addresses)
            if not parsed or any(not address.is_global for address in parsed):
                raise ServerConfigurationError("Customer VPS resolved outside permitted networks.")
            address = str(sorted(parsed, key=lambda value: (value.version, int(value)))[0])
            await asyncio.wait_for(
                asyncio.to_thread(
                    self._configure_sync,
                    server,
                    private_key.value,
                    address,
                    deployment_public_key,
                ),
                timeout=self._timeout_seconds + 20,
            )
        except (OSError, ValueError, TimeoutError, VpsVerificationError) as error:
            raise ServerConfigurationError("Approved VPS runtime configuration failed.") from error

    def _configure_sync(
        self,
        server: CustomerVps,
        private_key: str,
        address: str,
        deployment_public_key: str | None = None,
    ) -> None:
        alias = f"devhub-{server.id.hex}"
        with tempfile.TemporaryDirectory(prefix="devhub-ansible-") as temporary_directory:
            directory = Path(temporary_directory)
            key_file = directory / "management-key"
            known_hosts_file = directory / "known_hosts"
            inventory_file = directory / "inventory.ini"
            config_file = directory / "ansible.cfg"
            variables_file = directory / "configuration.json"
            key_file.write_text(private_key, encoding="utf-8")
            key_file.chmod(0o600)
            self._verifier._require_private_key(key_file)
            known_hosts_file.write_text(
                self._verifier._pinned_host_keys(
                    VerificationServer(
                        hostname=server.hostname,
                        port=server.port,
                        username=server.username,
                        host_key_fingerprint=server.host_key_fingerprint,
                        server_id=server.id,
                    ),
                    address,
                    alias,
                ),
                encoding="ascii",
            )
            known_hosts_file.chmod(0o600)
            ssh_args = (
                f"-o HostKeyAlias={alias} -o UserKnownHostsFile={known_hosts_file} "
                "-o GlobalKnownHostsFile=/dev/null -o StrictHostKeyChecking=yes "
                "-o BatchMode=yes -o IdentitiesOnly=yes -o ClearAllForwardings=yes "
                "-o ForwardAgent=no -o ProxyCommand=none -o ProxyJump=none"
            )
            inventory_file.write_text(
                "[customer_vps]\n"
                f"{alias} ansible_host={address} ansible_port={server.port} "
                f"ansible_user={server.username} ansible_ssh_private_key_file={key_file} "
                f"ansible_ssh_common_args='{ssh_args}'\n",
                encoding="utf-8",
            )
            inventory_file.chmod(0o600)
            variables_file.write_text(
                json.dumps({"devhub_deployment_public_key": deployment_public_key}),
                encoding="utf-8",
            )
            variables_file.chmod(0o600)
            config_file.write_text(
                "[defaults]\n"
                "host_key_checking = True\n"
                "retry_files_enabled = False\n"
                "interpreter_python = auto_silent\n"
                "stdout_callback = minimal\n"
                "display_args_to_stdout = False\n",
                encoding="utf-8",
            )
            config_file.chmod(0o600)
            (directory / "ansible" / "local").mkdir(parents=True, mode=0o700)
            command = [
                "ansible-playbook",
                "--inventory",
                str(inventory_file),
                "--limit",
                alias,
                str(self._playbook_path),
                "--extra-vars",
                f"@{variables_file}",
            ]
            environment = {
                "PATH": os.environ.get("PATH", os.defpath),
                "HOME": str(directory),
                "ANSIBLE_HOME": str(directory / "ansible"),
                "ANSIBLE_LOCAL_TEMP": str(directory / "ansible" / "local"),
                "ANSIBLE_CONFIG": str(config_file),
                "ANSIBLE_NOCOLOR": "1",
                "ANSIBLE_HOST_KEY_CHECKING": "True",
            }
            try:
                result = self._runner_with_environment(
                    command,
                    self._timeout_seconds,
                    environment,
                )
            except (OSError, subprocess.TimeoutExpired) as error:
                raise ServerConfigurationError(
                    "Approved VPS runtime configuration failed."
                ) from error
            if result.returncode != 0:
                raise ServerConfigurationError("Approved VPS runtime configuration failed.")

    def _runner_with_environment(
        self, arguments: Sequence[str], timeout: float, environment: dict[str, str]
    ) -> _ProcessResult:
        return self._ansible_runner(arguments, timeout, environment)
