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
