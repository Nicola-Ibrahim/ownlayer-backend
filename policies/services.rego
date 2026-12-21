package devops.services

import data.devops.common

default allow := false

default target_not_found := false

allow if {
	input.action == "services.list"
	common.authenticated_user
	input.subject.project_role in {"admin", "developer"}
	common.project_matches
}

allow if {
	input.action == "services.get"
	common.authenticated_user
	input.subject.project_role == "admin"
	common.project_matches
	input.resource.exists == true
}

allow if {
	input.action == "services.get"
	common.authenticated_user
	input.subject.project_role == "developer"
	input.resource.repository_role in {"editor", "viewer"}
	common.project_matches
	input.resource.exists == true
}

allow if {
	input.action in {"services.create", "services.update"}
	common.authenticated_user
	input.subject.project_role == "admin"
	common.project_matches
	input.resource.exists == true
}

allow if {
	input.action in {"services.create", "services.update"}
	common.authenticated_user
	input.subject.project_role == "developer"
	input.resource.repository_role == "editor"
	common.project_matches
	input.resource.exists == true
}

target_not_found if {
	input.action in {"services.get", "services.update"}
	common.authenticated_user
	input.subject.project_role in {"admin", "developer"}
	common.project_matches
	input.resource.exists == false
}

target_not_found if {
	input.action in {"services.get", "services.update"}
	common.authenticated_user
	input.subject.project_role in {"admin", "developer"}
	common.project_matches
	input.resource.exists == false
}
