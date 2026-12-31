"""Private beta invitation persistence contract."""

from abc import ABC, abstractmethod

from identity.domain.user.beta_invitation import BetaInvitation


class BetaInvitationRepository(ABC):
    @abstractmethod
    async def add(self, invitation: BetaInvitation) -> None: ...

    @abstractmethod
    async def get_by_digest_for_update(self, token_digest: str) -> BetaInvitation | None: ...

    @abstractmethod
    async def save(self, invitation: BetaInvitation) -> None: ...
