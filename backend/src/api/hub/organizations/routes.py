"""Organization ownership and tenant-scoped project routes."""

from uuid import UUID

from dishka.integrations.fastapi import FromDishka, inject
from fastapi import APIRouter

from api.core.dependencies import Credentials
from api.core.errors import error_responses, raise_application_error
from api.core.pagination import PageCursor, PageLimit, decode_cursor, encode_cursor
from api.hub.organizations.schemas import (
    CreateOrganizationBody,
    InviteOrganizationMemberBody,
    OrganizationAdmissionLimitsBody,
    OrganizationInvitationPage,
    OrganizationMemberPage,
    OrganizationPage,
    OrganizationProjectBody,
    TransferOrganizationOwnershipBody,
)
from hub.application.organizations.accept_organization_invitation import (
    AcceptOrganizationInvitationCommand,
    AcceptOrganizationInvitationResult,
)
from hub.application.organizations.create_organization import (
    CreateOrganizationCommand,
    CreateOrganizationResult,
)
from hub.application.organizations.invite_organization_member import (
    InviteOrganizationMemberCommand,
    OrganizationInvitationResult,
)
from hub.application.organizations.list_my_organization_invitations import (
    ListMyOrganizationInvitationsQuery,
)
from hub.application.organizations.list_organization_members import (
    ListOrganizationMembersQuery,
)
from hub.application.organizations.list_organizations import ListOrganizationsQuery
from hub.application.organizations.transfer_organization_ownership import (
    TransferOrganizationOwnershipCommand,
    TransferOrganizationOwnershipResult,
)
from hub.application.organizations.update_admission_limits import (
    OrganizationAdmissionLimitsUpdated,
    UpdateOrganizationAdmissionLimitsCommand,
)
from hub.application.projects.create_project import (
    CreateProjectCommand,
    CreateProjectResult,
)
from hub.infra.facade import HubFacade

router = APIRouter()


@router.post(
    "/organizations",
    response_model=CreateOrganizationResult,
    status_code=201,
    responses=error_responses(400, 401, 403, 409, 422, 503),
    tags=["organizations"],
)
@inject
async def create_organization(
    body: CreateOrganizationBody,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> CreateOrganizationResult:
    command = CreateOrganizationCommand(name=body.name)
    result = await module.execute(command)
    return result.on_match(lambda value: value, raise_application_error)


@router.put(
    "/organizations/{organization_id}/admission-limits",
    response_model=OrganizationAdmissionLimitsUpdated,
    responses=error_responses(400, 401, 403, 404, 422, 503),
    tags=["organizations"],
)
@inject
async def update_organization_admission_limits(
    organization_id: UUID,
    body: OrganizationAdmissionLimitsBody,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> OrganizationAdmissionLimitsUpdated:
    command = UpdateOrganizationAdmissionLimitsCommand(
        organization_id=organization_id,
        max_projects=body.max_projects,
        max_members=body.max_members,
    )
    result = await module.execute(command)
    return result.on_match(lambda value: value, raise_application_error)


@router.get(
    "/organizations",
    response_model=OrganizationPage,
    responses=error_responses(400, 401, 403, 422, 503),
    tags=["organizations"],
)
@inject
async def list_organizations(
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    limit: PageLimit = 50,
    cursor: PageCursor = None,
) -> OrganizationPage:
    after = decode_cursor(cursor, UUID)
    result = await module.query(
        ListOrganizationsQuery(after=after[0] if after else None, limit=limit)
    )
    return result.on_match(
        lambda value: OrganizationPage(
            items=list(value.items),
            next_cursor=(
                encode_cursor(str(value.items[-1].organization_id))
                if value.has_more and value.items
                else None
            ),
        ),
        raise_application_error,
    )


@router.post(
    "/organizations/{organization_id}/projects",
    response_model=CreateProjectResult,
    status_code=201,
    responses=error_responses(400, 401, 403, 404, 409, 422, 503),
    tags=["projects"],
)
@inject
async def create_project(
    organization_id: UUID,
    body: OrganizationProjectBody,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> CreateProjectResult:
    command = CreateProjectCommand(
        organization_id=organization_id,
        name=body.name,
    )
    result = await module.execute(command)
    return result.on_match(lambda value: value, raise_application_error)


@router.post(
    "/organizations/{organization_id}/invitations",
    response_model=OrganizationInvitationResult,
    status_code=201,
    responses=error_responses(400, 401, 403, 404, 409, 422, 503),
    tags=["organizations"],
)
@inject
async def invite_organization_member(
    organization_id: UUID,
    body: InviteOrganizationMemberBody,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> OrganizationInvitationResult:
    command = InviteOrganizationMemberCommand(
        organization_id=organization_id,
        user_id=body.user_id,
        role=body.role,
    )
    result = await module.execute(command)
    return result.on_match(lambda value: value, raise_application_error)


@router.get(
    "/organizations/{organization_id}/members",
    response_model=OrganizationMemberPage,
    responses=error_responses(400, 401, 403, 404, 422, 503),
    tags=["organizations"],
)
@inject
async def list_organization_members(
    organization_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    limit: PageLimit = 50,
    cursor: PageCursor = None,
) -> OrganizationMemberPage:
    after = decode_cursor(cursor, UUID)
    result = await module.query(
        ListOrganizationMembersQuery(
            organization_id=organization_id,
            after=after[0] if after else None,
            limit=limit,
        )
    )
    return result.on_match(
        lambda value: OrganizationMemberPage(
            items=list(value.items),
            next_cursor=(
                encode_cursor(str(value.items[-1].user_id))
                if value.has_more and value.items
                else None
            ),
        ),
        raise_application_error,
    )


@router.post(
    "/organizations/{organization_id}/ownership/transfer",
    response_model=TransferOrganizationOwnershipResult,
    responses=error_responses(401, 403, 404, 409, 422, 503),
    tags=["organizations"],
)
@inject
async def transfer_organization_ownership(
    organization_id: UUID,
    body: TransferOrganizationOwnershipBody,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> TransferOrganizationOwnershipResult:
    command = TransferOrganizationOwnershipCommand(
        organization_id=organization_id,
        new_owner_user_id=body.new_owner_user_id,
    )
    result = await module.execute(command)
    return result.on_match(lambda value: value, raise_application_error)


@router.get(
    "/organization-invitations",
    operation_id="list_my_organization_invitations",
    response_model=OrganizationInvitationPage,
    responses=error_responses(400, 401, 403, 422, 503),
    tags=["organizations"],
)
@inject
async def list_my_organization_invitations(
    _credentials: Credentials,
    module: FromDishka[HubFacade],
    limit: PageLimit = 50,
    cursor: PageCursor = None,
) -> OrganizationInvitationPage:
    after = decode_cursor(cursor, UUID)
    result = await module.query(
        ListMyOrganizationInvitationsQuery(after=after[0] if after else None, limit=limit)
    )
    return result.on_match(
        lambda value: OrganizationInvitationPage(
            items=list(value.items),
            next_cursor=(
                encode_cursor(str(value.items[-1].invitation_id))
                if value.has_more and value.items
                else None
            ),
        ),
        raise_application_error,
    )


@router.post(
    "/organization-invitations/{invitation_id}/accept",
    response_model=AcceptOrganizationInvitationResult,
    responses=error_responses(400, 401, 403, 404, 409, 422, 503),
    tags=["organizations"],
)
@inject
async def accept_organization_invitation(
    invitation_id: UUID,
    _credentials: Credentials,
    module: FromDishka[HubFacade],
) -> AcceptOrganizationInvitationResult:
    result = await module.execute(AcceptOrganizationInvitationCommand(invitation_id=invitation_id))
    return result.on_match(lambda value: value, raise_application_error)
