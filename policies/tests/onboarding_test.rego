package devops.onboarding

test_project_admin_can_select_blueprint if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "onboarding.blueprints.select", "requested_project_id": "p1", "resource": {"kind": "project_onboarding", "project_id": "p1"}}
}

test_project_admin_can_publish_configuration_for_review if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "onboarding.configuration.publish", "requested_project_id": "p1", "resource": {"kind": "project_onboarding", "project_id": "p1"}}
}

test_developer_cannot_publish_project_configuration if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "onboarding.configuration.publish", "requested_project_id": "p1", "resource": {"kind": "project_onboarding", "project_id": "p1"}}
	result == false
}

test_project_admin_can_accept_verified_merged_configuration if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "onboarding.configuration.accept", "requested_project_id": "p1", "resource": {"kind": "project_onboarding", "project_id": "p1"}}
}

test_developer_cannot_accept_project_configuration if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "onboarding.configuration.accept", "requested_project_id": "p1", "resource": {"kind": "project_onboarding", "project_id": "p1"}}
	result == false
}

test_project_admin_can_configure_deployment_environments if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "onboarding.delivery.configure", "requested_project_id": "p1", "resource": {"kind": "project_onboarding", "project_id": "p1"}}
}

test_developer_cannot_configure_deployment_environments if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "onboarding.delivery.configure", "requested_project_id": "p1", "resource": {"kind": "project_onboarding", "project_id": "p1"}}
	result == false
}

test_project_admin_can_disconnect_customer_delivery if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "onboarding.delivery.disconnect", "requested_project_id": "p1", "resource": {"kind": "project_onboarding", "project_id": "p1"}}
}

test_developer_cannot_disconnect_customer_delivery if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "onboarding.delivery.disconnect", "requested_project_id": "p1", "resource": {"kind": "project_onboarding", "project_id": "p1"}}
	result == false
}

test_developer_cannot_select_blueprint if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "onboarding.blueprints.select", "requested_project_id": "p1", "resource": {"kind": "project_onboarding", "project_id": "p1"}}
	result == false
}

test_project_member_can_read_onboarding_progress if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "onboarding.get", "requested_project_id": "p1", "resource": {"kind": "project_onboarding", "project_id": "p1"}}
}

test_project_member_can_read_configuration_review_status if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "onboarding.configuration.status", "requested_project_id": "p1", "resource": {"kind": "project_onboarding", "project_id": "p1"}}
}

test_onboarding_denies_missing_membership if {
	result := allow with input as {"subject": {"id": "u1", "type": "user"}, "action": "onboarding.get", "requested_project_id": "p1", "resource": {"kind": "project_onboarding", "project_id": "p1"}}
	result == false
}

test_onboarding_denies_cross_project_target if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "onboarding.blueprints.select", "requested_project_id": "p1", "resource": {"kind": "project_onboarding", "project_id": "p2"}}
	result == false
}
