package devops.authorization

test_default_deny if {
	decision.allow == false
}

test_unknown_operation_denied_for_privileged_subject if {
	verified := {
		"action": "hub.unregistered.ManageEverything",
		"subject": {"id": "user", "type": "user", "project_role": "admin"},
		"resource": {"kind": "resources", "project_id": "project", "owner_id": "user"},
	}
	result := decision with input as verified
	result.allow == false
}

test_policy_revision if {
	decision.policy_revision == "authorization-v1"
}

test_target_not_found_reason if {
	result := decision with input as {
		"subject": {"id": "u1", "type": "user", "project_role": "developer"},
		"action": "resources.get",
		"requested_project_id": "p1",
		"resource": {"kind": "resources", "project_id": "p1", "exists": false},
	}
	result.allow == false
	result.reason == "not_found"
}

test_owner_denial_reason if {
	result := decision with input as {
		"subject": {"id": "u1", "type": "user", "project_role": "developer"},
		"action": "resources.lease.renew",
		"requested_project_id": "p1",
		"resource": {"kind": "resources", "project_id": "p1", "owner_id": "u2", "exists": true},
	}
	result.allow == false
	result.reason == "ownership"
}

test_not_found_reason_precedes_ownership_reason if {
	request := {
		"subject": {"id": "u1", "type": "user", "project_role": "developer"},
		"action": "resources.lease.renew",
		"requested_project_id": "p1",
		"resource": {"kind": "resources", "project_id": "p1", "owner_id": "u2", "exists": false},
	}
	result := decision with input as request
		with data.devops.resources.target_not_found as true
		with data.devops.resources.ownership_denied as true
	result.reason == "not_found"
}

test_malformed_package_decision_is_undefined if {
	not decision with data.devops.identity.allow as null
}
