package devops.onboarding

import data.devops.common

default allow := false

allow if {
	input.action in {
		"onboarding.blueprints.list",
		"onboarding.get",
		"onboarding.configuration.status",
	}
	common.authenticated_user
	input.subject.project_role in {"admin", "developer"}
	common.project_matches
}

allow if {
	input.action in {
		"onboarding.create",
		"onboarding.blueprints.select",
		"onboarding.configuration.publish",
		"onboarding.configuration.accept",
		"onboarding.delivery.configure",
		"onboarding.delivery.disconnect",
	}
	common.authenticated_user
	input.subject.project_role == "admin"
	common.project_matches
}
