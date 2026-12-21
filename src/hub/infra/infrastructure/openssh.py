"""Pinned-host-key SSH verification using only a fixed, read-only host probe."""

import asyncio
import base64
import hashlib
import ipaddress
import json
import os
import selectors
import socket
import subprocess
import tempfile
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO, cast

from hub.application.interfaces.infrastructure import (
    ServerConfigurationError,
    ServerConfigurator,
    SshPrivateKey,
    VpsVerificationError,
    VpsVerificationProvider,
)
from hub.domain.errors import DomainError
from hub.domain.infrastructure.server import CustomerVps, VpsInspection

_HOST_PROBE = (
    "printf '%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\t%s\\n' "
    '"$(uname -s)" '
    '"$(. /etc/os-release && printf \'%s\' "${ID:-unknown}")" '
    '"$(. /etc/os-release && printf \'%s\' "${VERSION_ID:-unknown}")" '
    '"$(uname -m)" '
    '"$(nproc)" '
    '"$(awk \'/MemTotal/ {printf "%.0f", $2 * 1024}\' /proc/meminfo)" '
    "\"$(df -B1 --output=avail / | tail -n 1 | tr -d ' ')\" "
    '"$(docker --version 2>/dev/null || true)"'
)


@dataclass(frozen=True, slots=True)
class _ProcessResult:
    returncode: int
    stdout: str
    stderr: str


ProcessRunner = Callable[[Sequence[str], float, str | None], _ProcessResult]
AnsibleProcessRunner = Callable[[Sequence[str], float, dict[str, str]], _ProcessResult]
AddressResolver = Callable[[str, int], Awaitable[tuple[str, ...]]]


def _process(arguments: Sequence[str], timeout: float, input_text: str | None) -> _ProcessResult:
    process = subprocess.Popen(
        list(arguments),
        stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env={"PATH": os.defpath, "HOME": tempfile.gettempdir()},
        bufsize=0,
    )
    assert process.stdout is not None and process.stderr is not None
    output = {process.stdout: bytearray(), process.stderr: bytearray()}
    output_limit = 65_536
    deadline = time.monotonic() + timeout
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        selector.register(process.stderr, selectors.EVENT_READ)
        try:
            if input_text is not None:
                assert process.stdin is not None
                process.stdin.write(input_text.encode())
                process.stdin.close()
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(arguments, timeout)
                for event, _ in selector.select(remaining):
                    stream = cast(IO[bytes], event.fileobj)
                    chunk = os.read(
                        stream.fileno(), min(8192, output_limit - len(output[stream]) + 1)
                    )
                    if not chunk:
                        selector.unregister(stream)
                        continue
                    output[stream].extend(chunk)
                    if len(output[stream]) > output_limit:
                        raise OSError("SSH subprocess output exceeded its limit")
            returncode = process.wait(timeout=max(0.0, deadline - time.monotonic()))
        except BaseException:
            process.kill()
            process.wait()
            raise
    return _ProcessResult(
        returncode,
        output[process.stdout].decode("utf-8", errors="replace"),
        output[process.stderr].decode("utf-8", errors="replace"),
    )


def _bounded_process(
    arguments: Sequence[str], timeout: float, environment: dict[str, str]
) -> _ProcessResult:
    process = subprocess.Popen(
        list(arguments),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=environment,
        bufsize=0,
        close_fds=True,
    )
    assert process.stdout is not None and process.stderr is not None
    output = {process.stdout: bytearray(), process.stderr: bytearray()}
    output_limit = 65_536
    deadline = time.monotonic() + timeout
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        selector.register(process.stderr, selectors.EVENT_READ)
        try:
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(arguments, timeout)
                for event, _ in selector.select(remaining):
                    stream = cast(IO[bytes], event.fileobj)
                    chunk = os.read(
                        stream.fileno(), min(8192, output_limit - len(output[stream]) + 1)
                    )
                    if not chunk:
                        selector.unregister(stream)
                        continue
                    output[stream].extend(chunk)
                    if len(output[stream]) > output_limit:
                        raise OSError("Ansible output exceeded its limit")
            returncode = process.wait(timeout=max(0.0, deadline - time.monotonic()))
        except BaseException:
            process.kill()
            process.wait()
            raise
    return _ProcessResult(
        returncode,
        output[process.stdout].decode("utf-8", errors="replace"),
        output[process.stderr].decode("utf-8", errors="replace"),
    )


async def _resolve_public_addresses(hostname: str, port: int) -> tuple[str, ...]:
    try:
        raw_addresses = await asyncio.wait_for(
            asyncio.get_running_loop().getaddrinfo(
                hostname,
                port,
                type=socket.SOCK_STREAM,
            ),
            timeout=5,
        )
    except (OSError, TimeoutError) as error:
        raise VpsVerificationError("VPS hostname could not be resolved.") from error
    addresses = tuple(dict.fromkeys(item[4][0] for item in raw_addresses))
    if not addresses:
        raise VpsVerificationError("VPS hostname has no address records.")
    try:
        parsed = tuple(ipaddress.ip_address(address) for address in addresses)
    except ValueError as error:
        raise VpsVerificationError("VPS hostname resolved to an invalid address.") from error
    if any(not address.is_global for address in parsed):
        raise VpsVerificationError("VPS address is outside the permitted public network range.")
    return tuple(
        str(address) for address in sorted(parsed, key=lambda value: (value.version, int(value)))
    )


def _fingerprint(key_data: str) -> str:
    try:
        decoded = base64.b64decode(key_data, validate=True)
    except (ValueError, TypeError) as error:
        raise VpsVerificationError("SSH host returned an invalid host key.") from error
    digest = base64.b64encode(hashlib.sha256(decoded).digest()).decode("ascii").rstrip("=")
    return f"SHA256:{digest}"


class OpenSshVpsVerifier(VpsVerificationProvider):
    """Verify a registered VPS address and inspect fixed Linux system facts."""

    def __init__(
        self,
        runner: ProcessRunner = _process,
        resolver: AddressResolver = _resolve_public_addresses,
    ) -> None:
        self._runner = runner
        self._resolver = resolver

    async def verify(self, server: CustomerVps, private_key: SshPrivateKey) -> VpsInspection:
        if not isinstance(server, CustomerVps) or not isinstance(private_key, SshPrivateKey):
            raise VpsVerificationError("VPS verification request is invalid.")
        try:
            addresses = await self._resolver(server.hostname, server.port)
            parsed = tuple(ipaddress.ip_address(address) for address in addresses)
        except (ValueError, TypeError) as error:
            raise VpsVerificationError("VPS hostname resolved to an invalid address.") from error
        if not parsed or any(not address.is_global for address in parsed):
            raise VpsVerificationError("VPS address is outside the permitted public network range.")
        addresses = tuple(
            str(address)
            for address in sorted(set(parsed), key=lambda value: (value.version, int(value)))
        )
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(self._verify_sync, server, private_key.value, addresses),
                timeout=35,
            )
        except TimeoutError as error:
            raise VpsVerificationError("SSH verification timed out.") from error

    def _verify_sync(
        self, server: CustomerVps, private_key: str, addresses: tuple[str, ...]
    ) -> VpsInspection:
        if not addresses:
            raise VpsVerificationError("VPS address is unavailable.")
        address = addresses[0]
        alias = f"devhub-{server.id.hex}"
        with tempfile.TemporaryDirectory(prefix="devhub-ssh-") as temporary_directory:
            directory = Path(temporary_directory)
            key_file = directory / "management-key"
            known_hosts_file = directory / "known_hosts"
            key_file.write_text(private_key, encoding="utf-8")
            key_file.chmod(0o600)
            known_hosts_file.touch(mode=0o600)
            self._require_private_key(key_file)
            host_keys = self._pinned_host_keys(server, address, alias)
            known_hosts_file.write_text(host_keys, encoding="ascii")
            known_hosts_file.chmod(0o600)
            remote_address = ipaddress.ip_address(address)
            host = f"[{address}]" if remote_address.version == 6 else address
            command = [
                "ssh",
                "-F",
                "/dev/null",
                "-T",
                "-p",
                str(server.port),
                "-i",
                str(key_file),
                "-o",
                "BatchMode=yes",
                "-o",
                "IdentitiesOnly=yes",
                "-o",
                "PreferredAuthentications=publickey",
                "-o",
                "PasswordAuthentication=no",
                "-o",
                "KbdInteractiveAuthentication=no",
                "-o",
                "StrictHostKeyChecking=yes",
                "-o",
                "GlobalKnownHostsFile=/dev/null",
                "-o",
                f"UserKnownHostsFile={known_hosts_file}",
                "-o",
                f"HostKeyAlias={alias}",
                "-o",
                "ConnectTimeout=8",
                "-o",
                "ClearAllForwardings=yes",
                "-o",
                "ForwardAgent=no",
                "-o",
                "PermitLocalCommand=no",
                "-o",
                "ProxyCommand=none",
                "-o",
                "ProxyJump=none",
                "-o",
                "ControlMaster=no",
                f"{server.username}@{host}",
                _HOST_PROBE,
            ]
            try:
                result = self._runner(command, 15, None)
            except (OSError, subprocess.TimeoutExpired) as error:
                raise VpsVerificationError("SSH verification failed.") from error
            if result.returncode != 0 or len(result.stdout) > 2048:
                raise VpsVerificationError("SSH verification failed.")
            return self._inspection(result.stdout, address)

    def _require_private_key(self, key_file: Path) -> None:
        try:
            result = self._runner(
                ["ssh-keygen", "-y", "-P", "", "-f", str(key_file)],
                5,
                None,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise VpsVerificationError("SSH management key is invalid or encrypted.") from error
        if result.returncode != 0 or not result.stdout.startswith(("ssh-", "ecdsa-", "sk-")):
            raise VpsVerificationError("SSH management key is invalid or encrypted.")

    def _pinned_host_keys(self, server: CustomerVps, address: str, alias: str) -> str:
        try:
            result = self._runner(
                ["ssh-keyscan", "-T", "5", "-p", str(server.port), address],
                7,
                None,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise VpsVerificationError("VPS SSH host key could not be retrieved.") from error
        if result.returncode != 0 or len(result.stdout) > 65_536:
            raise VpsVerificationError("VPS SSH host key could not be retrieved.")
        known_hosts_alias = alias if server.port == 22 else f"[{alias}]:{server.port}"
        pinned: list[str] = []
        for line in result.stdout.splitlines():
            fields = line.split()
            if len(fields) != 3:
                continue
            _reported_host, key_type, key_data = fields
            if _fingerprint(key_data) == server.host_key_fingerprint:
                pinned.append(f"{known_hosts_alias} {key_type} {key_data}")
        if not pinned:
            raise VpsVerificationError(
                "VPS SSH host key does not match the registered fingerprint."
            )
        return "\n".join(pinned) + "\n"

    @staticmethod
    def _inspection(output: str, address: str) -> VpsInspection:
        lines = output.strip().splitlines()
        if len(lines) != 1:
            raise VpsVerificationError("VPS returned an invalid system inspection.")
        fields = lines[0].split("\t", 7)
        if len(fields) != 8:
            raise VpsVerificationError("VPS returned an invalid system inspection.")
        (
            operating_system,
            distribution,
            os_version,
            architecture,
            cpu_count,
            memory,
            storage,
            docker_version,
        ) = fields
        try:
            return VpsInspection(
                address=address,
                operating_system=operating_system,
                distribution=distribution,
                os_version=os_version,
                architecture=architecture,
                cpu_count=int(cpu_count),
                memory_bytes=int(memory),
                available_storage_bytes=int(storage),
                docker_version=docker_version.strip() or None,
            )
        except (DomainError, ValueError, TypeError) as error:
            raise VpsVerificationError("VPS returned unsupported system facts.") from error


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
                self._verifier._pinned_host_keys(server, address, alias), encoding="ascii"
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
