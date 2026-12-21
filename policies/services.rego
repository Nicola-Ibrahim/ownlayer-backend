package devops.services

import data.devops.common

default allow := false

default target_not_found := false

default service_visibility := null

service_visibility := "all" if {
	input.action == "services.list"
	input.subject.project_role == "admin"
}

service_visibility := "assigned" if {
	input.action == "services.list"
	input.subject.project_role == "developer"
}

allow if {
	input.action == "services.list"
	common.project_member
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
