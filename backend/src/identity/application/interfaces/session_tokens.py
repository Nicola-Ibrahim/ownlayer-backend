from abc import ABC, abstractmethod
from datetime import datetime
from uuid import UUID


class SessionTokenIssuer(ABC):
    @abstractmethod
    def issue(
        self, subject: str, session_id: UUID, issued_at: datetime, expires_at: datetime
    ) -> str: ...


class SessionTokenVerifier(ABC):
    @abstractmethod
    def principal(self, token: str) -> tuple[UUID, UUID | None] | None:
        """Return signed user/session identifiers after verifying the token."""
