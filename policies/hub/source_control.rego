package devops.source_control

import data.devops.common

default allow := false

default target_not_found := false

default repository_visibility := null

repository_visibility := "all" if {
	input.action == "source_control.repositories.list"
	input.subject.project_role == "admin"
}

repository_visibility := "assigned" if {
	input.action == "source_control.repositories.list"
	input.subject.project_role == "developer"
}

project_admin_actions := {"source_control.connection.connect"}

connector_admin_actions := {
	"source_control.connection.disconnect",
	"source_control.repositories.available.list",
	"source_control.repositories.connect",
	"source_control.repositories.create",
	"source_control.source_import.review",
	"source_control.source_import.publish",
}

repository_admin_actions := {
	"source_control.repositories.disconnect",
	"source_control.repository_access.list",
	"source_control.repository_access.grant",
	"source_control.repository_access.revoke",
}

status_read_actions := {
	"source_control.repositories.create_status",
	"source_control.source_import.get",
}

targeted_actions := ((connector_admin_actions | repository_admin_actions) | status_read_actions) | {"source_control.repositories.get"}

allow if {
	input.action in {"source_control.connections.list", "source_control.repositories.list"}
	common.project_member
	common.project_matches
}

allow if {
	input.action == "source_control.repositories.get"
	common.authenticated_user
	input.subject.project_role == "admin"
	common.project_matches
	input.resource.exists == true
}

allow if {
	input.action == "source_control.repositories.get"
	common.authenticated_user
	input.subject.project_role == "developer"
	input.resource.repository_role in {"editor", "viewer"}
	common.project_matches
	input.resource.exists == true
}

allow if {
	input.action in project_admin_actions
	common.authenticated_user
	input.subject.project_role == "admin"
	common.project_matches
}

allow if {
	input.action in connector_admin_actions
	common.authenticated_user
	input.subject.project_role == "admin"
	common.project_matches
	input.resource.exists == true
}

allow if {
	input.action in repository_admin_actions
	common.authenticated_user
	input.subject.project_role == "admin"
	common.project_matches
	input.resource.exists == true
}

allow if {
	input.action in status_read_actions
	common.project_member
	common.project_matches
	input.resource.exists == true
	input.subject.project_role == "admin"
}

allow if {
	input.action in status_read_actions
	common.project_member
	common.project_matches
	input.resource.exists == true
	is_string(input.resource.owner_id)
	input.resource.owner_id == input.subject.id
}

target_not_found if {
	input.action in targeted_actions
	common.authenticated_user
	input.subject.project_role == "admin"
	common.project_matches
	input.resource.exists == false
}

target_not_found if {
	input.action == "source_control.repositories.get"
	common.authenticated_user
	input.subject.project_role == "developer"
	common.project_matches
	input.resource.exists == false
}

target_not_found if {
	input.action in status_read_actions
	common.project_member
	common.project_matches
	input.resource.exists == false
}
