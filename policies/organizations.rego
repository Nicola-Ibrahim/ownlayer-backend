package devops.organizations

import data.devops.common

default allow := false

allow if {
	input.action == "organizations.create"
	common.authenticated_user
}

allow if {
	input.action == "organizations.list"
	common.authenticated_user
}

allow if {
	input.action == "projects.create_customer"
	common.authenticated_user
	input.resource.organization_id == input.organization_id
	input.resource.exists == true
	input.subject.organization_role in {"owner", "admin"}
}

allow if {
	input.action == "organizations.members.invite"
	common.authenticated_user
	input.resource.organization_id == input.organization_id
	input.resource.exists == true
	input.subject.organization_role in {"owner", "admin"}
}

allow if {
	input.action == "organizations.members.list"
	common.authenticated_user
	input.resource.organization_id == input.organization_id
	input.resource.exists == true
	input.subject.organization_role in {"owner", "admin", "member"}
}

allow if {
	input.action == "organizations.ownership.transfer"
	common.authenticated_user
	input.resource.organization_id == input.organization_id
	input.resource.exists == true
	input.subject.organization_role == "owner"
}

allow if {
	input.action == "organizations.admission_limits.update"
	common.authenticated_user
	input.resource.organization_id == input.organization_id
	input.resource.exists == true
	input.subject.organization_role in {"owner", "admin"}
}

allow if {
	input.action == "organizations.invitations.list"
	common.authenticated_user
}

allow if {
	input.action == "organizations.invitations.accept"
	common.authenticated_user
	input.resource.exists == true
	input.resource.invited_user_id == input.subject.id
}
