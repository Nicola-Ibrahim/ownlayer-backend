"""Resource credential encryption binding shared by API and worker runtimes."""

from dishka import Provider, Scope, provide

from backend_settings import BackendSettings
from hub.application.interfaces.provisioning import (
    ResourceCredentialCipher,
)
from hub.infra.security.credentials import FernetResourceCredentialCipher


class ResourceCredentialProvider(Provider):
    def __init__(self) -> None:
        super().__init__(scope=Scope.APP)

    @provide
    def resource_credential_cipher(
        self, settings: BackendSettings
    ) -> ResourceCredentialCipher | None:
        if settings.resource_key is None:
            return None
        return FernetResourceCredentialCipher(
            settings.resource_key.get_secret_value(), settings.resource_key_id
        )
