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
	common.authenticated_user
	input.subject.project_role in {"developer", "admin"}
	common.project_matches
}

allow if {
	input.action in {"environments.instances.get", "environments.instances.list"}
	common.authenticated_user
	input.subject.project_role in {"developer", "admin"}
	common.project_matches
}

allow if {
	input.action == "environments.instances.delete"
	common.authenticated_user
	input.subject.project_role in {"developer", "admin"}
	common.project_matches
	input.resource.exists == true
	input.subject.project_role == "admin"
}

allow if {
	input.action == "environments.instances.delete"
	common.authenticated_user
	input.subject.project_role == "developer"
	common.project_matches
	input.resource.exists == true
	input.resource.owner_id == input.subject.id
}

target_not_found if {
	input.action == "environments.instances.delete"
	common.authenticated_user
	input.subject.project_role in {"developer", "admin"}
	common.project_matches
	input.resource.exists == false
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
