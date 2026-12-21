package devops.resources

import data.devops.common

default allow := false

default ownership_denied := false

default target_not_found := false

target_read_actions := {"resources.get", "resources.operations.get"}

owned_read_actions := {"resources.virtual_machines.endpoint.get"}

owned_write_actions := {"resources.lease.renew", "resources.delete"}

targeted_actions := target_read_actions | {
	"resources.database.connection.get",
	"resources.virtual_machines.endpoint.get",
	"resources.lease.renew",
	"resources.delete",
}

allow if {
	input.action == "resources.list"
	project_member
	common.project_matches
}

allow if {
	input.action in target_read_actions
	project_member
	common.project_matches
	input.resource.exists == true
}

allow if {
	input.action in {"resources.catalog.list", "resources.request"}
	project_member
	common.project_matches
}

allow if {
	input.action == "resources.database.connection.get"
	project_member
	common.project_matches
	input.resource.exists == true
	owner_allowed
}

allow if {
	input.action in owned_read_actions
	project_member
	common.project_matches
	input.resource.exists == true
	owner_allowed
}

allow if {
	input.action in owned_write_actions
	project_member
	common.project_matches
	input.resource.exists == true
	owner_allowed
}

project_member if {
	common.authenticated_user
	input.subject.project_role in {"developer", "admin"}
}

owner_allowed if input.resource.owner_id == input.subject.id

owner_allowed if input.subject.project_role == "admin"

target_not_found if {
	input.action in targeted_actions
	project_member
	common.project_matches
	input.resource.exists == false
}

ownership_denied if {
	input.action in (({"resources.database.connection.get"} | owned_read_actions) | owned_write_actions)
	project_member
	common.project_matches
	input.resource.exists == true
	is_string(input.resource.owner_id)
	is_string(input.subject.id)
	input.resource.owner_id != input.subject.id
	input.subject.project_role != "admin"
}
