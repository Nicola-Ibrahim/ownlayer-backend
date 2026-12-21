package devops.projects

import data.devops.common

default allow := false

allow if {
	input.action in {"projects.create", "projects.admin.bootstrap"}
	input.subject.type == "system"
	input.subject.id == "00000000-0000-0000-0000-000000000000"
	input.resource.kind == "system"
}

allow if {
	input.action == "projects.list"
	common.authenticated_user
	input.resource.project_id == null
}

allow if {
	input.action == "projects.get"
	common.project_member
	common.project_matches
}

allow if {
	input.action == "projects.members.list"
	common.authenticated_user
	input.subject.project_role == "admin"
	common.project_matches
}

allow if {
	input.action in {"projects.members.manage", "projects.update"}
	common.authenticated_user
	input.subject.project_role == "admin"
	common.project_matches
}
