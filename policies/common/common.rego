package devops.common

authenticated_user if {
	input.subject.type == "user"
	is_string(input.subject.id)
}

project_matches if {
	is_string(input.resource.project_id)
	input.requested_project_id == null
}

project_matches if {
	is_string(input.resource.project_id)
	is_string(input.requested_project_id)
	input.resource.project_id == input.requested_project_id
}

project_member if {
	authenticated_user
	input.subject.project_role in {"admin", "developer"}
}

organization_matches if {
	is_string(input.organization_id)
	is_string(input.resource.organization_id)
	input.resource.organization_id == input.organization_id
}

organization_admin if {
	authenticated_user
	input.subject.organization_role in {"owner", "admin"}
}
