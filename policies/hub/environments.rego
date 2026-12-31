package devops.environments

import data.devops.common

default allow := false

default target_not_found := false

allow if {
	input.action in {"environments.instances.get", "environments.instances.list"}
	common.project_member
	common.project_matches
}

allow if {
	input.action == "environments.instances.delete"
	common.project_member
	common.project_matches
	input.resource.exists == true
	input.subject.project_role == "admin"
}

allow if {
	input.action == "environments.instances.delete"
	common.project_member
	common.project_matches
	input.resource.exists == true
	input.resource.owner_id == input.subject.id
}

allow if {
	input.action == "environments.previews.request"
	common.authenticated_user
	input.subject.project_role == "admin"
	common.project_matches
	input.resource.exists == true
}

allow if {
	input.action == "environments.previews.request"
	common.authenticated_user
	input.subject.project_role == "developer"
	input.resource.repository_role == "editor"
	common.project_matches
	input.resource.exists == true
}

target_not_found if {
	input.action in {"environments.instances.delete", "environments.previews.request"}
	common.project_member
	common.project_matches
	input.resource.exists == false
}

allow if {
	input.action == "environments.preview.pull_request.closed"
	input.subject.type == "system"
	input.subject.id == "00000000-0000-0000-0000-000000000000"
	input.resource.kind == "system"
}
