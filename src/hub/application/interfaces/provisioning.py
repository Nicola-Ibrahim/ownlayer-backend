"""Durable resource execution and infrastructure provider contracts."""

from shared.contracts.credentials import DatabaseCredentials, ResourceCredentialCipher

__all__ = ["DatabaseCredentials", "ResourceCredentialCipher", "ProviderFailure"]


class ProviderFailure(Exception):
    def __init__(self, code: str = "provider_unavailable", uncertain: bool = True) -> None:
        super().__init__(code)
        self.code = code
        self.uncertain = uncertain
