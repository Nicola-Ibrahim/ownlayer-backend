"""Adapter for the legacy domain model over the shared pinned OpenSSH verifier."""

from hub.domain.errors import DomainError
from hub.domain.infrastructure.server import CustomerVps, SshPrivateKey, VpsInspection
from worker.jobs.servers.contracts import (
    VerificationServer,
    WorkerPrivateKey,
)
from worker.jobs.servers.contracts import (
    VpsVerificationError as OpenSshVerificationError,
)
from worker.jobs.servers.legacy_contracts import (
    VpsVerificationError,
    VpsVerificationProvider,
)
from worker.providers.ansible.openssh import OpenSshVpsVerifier as PinnedOpenSshVerifier


class OpenSshVpsVerifier(VpsVerificationProvider):
    """Preserve the legacy provider port while sharing its SSH security implementation."""

    def __init__(self) -> None:
        self._verifier = PinnedOpenSshVerifier()

    async def verify(self, server: CustomerVps, private_key: SshPrivateKey) -> VpsInspection:
        if not isinstance(server, CustomerVps) or not isinstance(private_key, SshPrivateKey):
            raise VpsVerificationError("VPS verification request is invalid.")
        try:
            observation = await self._verifier.verify(
                VerificationServer(
                    hostname=server.hostname,
                    port=server.port,
                    username=server.username,
                    host_key_fingerprint=server.host_key_fingerprint,
                    server_id=server.id,
                ),
                WorkerPrivateKey(private_key.value),
            )
            return VpsInspection(
                address=observation.address,
                operating_system=observation.operating_system,
                distribution=observation.distribution,
                os_version=observation.os_version,
                architecture=observation.architecture,
                cpu_count=observation.cpu_count,
                memory_bytes=observation.memory_bytes,
                available_storage_bytes=observation.available_storage_bytes,
                docker_version=observation.docker_version,
            )
        except (OpenSshVerificationError, DomainError, ValueError, TypeError) as error:
            raise VpsVerificationError("VPS verification failed.") from error
