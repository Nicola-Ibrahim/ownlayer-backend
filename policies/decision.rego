package devops.authorization

decision := {"allow": allowed, "policy_revision": "authorization-v1", "reason": reason, "visibility": visibility} if {
	results := [
		data.devops.identity.allow,
		data.devops.organizations.allow,
		data.devops.services.allow,
		data.devops.projects.allow,
		data.devops.environments.allow,
		data.devops.resources.allow,
		data.devops.source_control.allow,
		data.devops.delivery.allow,
		data.devops.infrastructure.allow,
		data.devops.onboarding.allow,
	]
	every result in results {
		is_boolean(result)
	}
	allowed := true in results
}

default visibility := null

visibility := data.devops.source_control.repository_visibility if input.action == "source_control.repositories.list"

visibility := data.devops.services.service_visibility if input.action == "services.list"

default reason := null

reason := "not_found" if has_target_not_found

reason := "ownership" if {
	not has_target_not_found
	has_ownership_denial
}

default has_target_not_found := false

has_target_not_found if {
	data.devops.resources.target_not_found
}

has_target_not_found if {
	data.devops.source_control.target_not_found
}

has_target_not_found if {
	data.devops.delivery.target_not_found
}

has_target_not_found if {
	data.devops.environments.target_not_found
}

has_target_not_found if {
	data.devops.services.target_not_found
}

has_target_not_found if {
	data.devops.infrastructure.target_not_found
}

default has_ownership_denial := false

has_ownership_denial if {
	data.devops.resources.ownership_denied
}
