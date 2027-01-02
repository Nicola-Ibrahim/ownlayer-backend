"""Transfer an organization's owner role to an active member."""

from typing import ClassVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from backend_core.mediator import AuthorizationMetadata, Command, command_handler
from hub.application.interfaces.organizations import OrganizationRepository
from hub.application.shared.errors import HubApplicationError
from hub.domain.errors import DomainError
from identity.application.authentication.session_validation import AuthenticatedPrincipal
from identity.application.users.account_facts import GetActiveUserIdsQuery, LockUserIdsCommand
from identity.infra.facade import IdentityFacade


class TransferOrganizationOwnershipResult(BaseModel):
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    organization_id: UUID
    previous_owner_user_id: UUID
    owner_user_id: UUID


class TransferOrganizationOwnershipCommand(BaseModel, Command[TransferOrganizationOwnershipResult]):
    authorization: ClassVar[AuthorizationMetadata] = AuthorizationMetadata(
        action="organizations.ownership.transfer", resource="organization"
    )
    model_config = ConfigDict(frozen=True, strict=True, extra="forbid")
    organization_id: UUID
    new_owner_user_id: UUID


@command_handler(TransferOrganizationOwnershipCommand)
class TransferOrganizationOwnershipHandler:
    def __init__(
        self,
        organizations: OrganizationRepository,
        identity: IdentityFacade,
        principal: AuthenticatedPrincipal,
    ) -> None:
        self._organizations = organizations
        self._identity = identity
        self._principal = principal

    async def execute(
        self, command: TransferOrganizationOwnershipCommand
    ) -> TransferOrganizationOwnershipResult:
        locked = await self._identity.execute(
            LockUserIdsCommand(user_ids=(command.new_owner_user_id,))
        )
        if locked.is_fail:
            raise locked.failure.error
        if command.new_owner_user_id not in locked.value.user_ids:
            raise HubApplicationError(
                "organization_member_not_found", "Organization member not found", kind="not_found"
            )
        organization = await self._organizations.get_for_update(command.organization_id)
        current_owner = await self._organizations.get_membership_for_update(
            command.organization_id, self._principal.user_id
        )
        successor = await self._organizations.get_membership_for_update(
            command.organization_id, command.new_owner_user_id
        )
        if organization is None or current_owner is None or successor is None:
            raise HubApplicationError(
                "organization_member_not_found", "Organization member not found", kind="not_found"
            )
        active = await self._identity.query(
            GetActiveUserIdsQuery(user_ids=(command.new_owner_user_id,))
        )
        if active.is_fail:
            raise active.failure.error
        if command.new_owner_user_id not in active.value.user_ids:
            raise HubApplicationError(
                "organization_member_not_found", "Organization member not found", kind="not_found"
            )
        try:
            demoted_owner, promoted_owner = organization.transfer_ownership(
                current_owner=current_owner,
                successor=successor,
            )
        except DomainError as error:
            raise HubApplicationError(
                "ownership_transfer_rejected", error.message, kind="conflict"
            ) from error
        if not await self._organizations.save_membership(demoted_owner):
            raise HubApplicationError(
                "ownership_transfer_conflict",
                "Organization changed during transfer",
                kind="conflict",
            )
        if not await self._organizations.save_membership(promoted_owner):
            raise HubApplicationError(
                "ownership_transfer_conflict",
                "Organization changed during transfer",
                kind="conflict",
            )
        return TransferOrganizationOwnershipResult(
            organization_id=organization.id,
            previous_owner_user_id=demoted_owner.user_id,
            owner_user_id=promoted_owner.user_id,
        )
