package devops.resources

test_default_deny if allow == false

test_project_member_can_read_resource if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "resources.get", "requested_project_id": "p1", "resource": {"kind": "resources", "project_id": "p1", "exists": true}}
}

test_owner_can_renew_lease if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "resources.lease.renew", "requested_project_id": "p1", "resource": {"kind": "resources", "project_id": "p1", "owner_id": "u1", "exists": true}}
}

test_other_owner_cannot_renew_lease if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "resources.lease.renew", "requested_project_id": "p1", "resource": {"kind": "resources", "project_id": "p1", "owner_id": "u2", "exists": true}}
	result == false
}

test_ownership_denial_is_detected if {
	ownership_denied with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "resources.lease.renew", "requested_project_id": "p1", "resource": {"kind": "resources", "project_id": "p1", "owner_id": "u2", "exists": true}}
}

test_missing_target_is_detected if {
	target_not_found with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "resources.get", "requested_project_id": "p1", "resource": {"kind": "resources", "project_id": "p1", "exists": false}}
}

test_admin_owner_override_is_same_project_only if {
	allow with input as {"subject": {"id": "admin", "type": "user", "project_role": "admin"}, "action": "resources.lease.renew", "requested_project_id": "p1", "resource": {"kind": "resources", "project_id": "p1", "owner_id": "u2", "exists": true}}
}

test_foreign_target_remains_hidden_from_admin if {
	result := allow with input as {"subject": {"id": "admin", "type": "user", "project_role": "admin"}, "action": "resources.lease.renew", "requested_project_id": "p1", "resource": {"kind": "resources", "project_id": "p2", "owner_id": "u2", "exists": false}}
	result == false
}

test_existing_target_without_owner_fact_is_denied if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "resources.lease.renew", "requested_project_id": "p1", "resource": {"kind": "resources", "project_id": "p1", "exists": true}}
	result == false
}

test_target_without_existence_fact_is_denied if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "resources.get", "requested_project_id": "p1", "resource": {"kind": "resources", "project_id": "p1"}}
	result == false
}

test_target_with_false_existence_fact_is_denied if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "resources.operations.get", "requested_project_id": "p1", "resource": {"kind": "resources", "project_id": "p1", "exists": false}}
	result == false
}

test_missing_project_role_denied_even_with_target_facts if {
	result := allow with input as {"subject": {"id": "u1", "type": "user"}, "action": "resources.get", "requested_project_id": "p1", "resource": {"kind": "resources", "project_id": "p1", "exists": true}}
	result == false
}

test_project_member_can_request_catalog_resource if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "resources.request", "requested_project_id": "p1", "resource": {"kind": "resources", "project_id": "p1"}}
}

test_resource_request_requires_matching_project_membership if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "resources.request", "requested_project_id": "p1", "resource": {"kind": "resources", "project_id": "p2"}}
	result == false
}

test_resource_request_without_membership_is_denied if {
	result := allow with input as {"subject": {"id": "u1", "type": "user"}, "action": "resources.request", "requested_project_id": "p1", "resource": {"kind": "resources", "project_id": "p1"}}
	result == false
}

test_vm_owner_can_read_private_endpoint if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "resources.virtual_machines.endpoint.get", "requested_project_id": "p1", "resource": {"kind": "resources", "project_id": "p1", "owner_id": "u1", "exists": true}}
}

test_other_project_member_cannot_read_vm_private_endpoint if {
	result := allow with input as {"subject": {"id": "u2", "type": "user", "project_role": "developer"}, "action": "resources.virtual_machines.endpoint.get", "requested_project_id": "p1", "resource": {"kind": "resources", "project_id": "p1", "owner_id": "u1", "exists": true}}
	result == false
}

test_vm_endpoint_requires_confirmed_resource_and_matching_project if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "resources.virtual_machines.endpoint.get", "requested_project_id": "p1", "resource": {"kind": "resources", "project_id": "p2", "owner_id": "u1", "exists": true}}
	result == false
}

test_vm_endpoint_without_existence_fact_is_denied if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "resources.virtual_machines.endpoint.get", "requested_project_id": "p1", "resource": {"kind": "resources", "project_id": "p1", "owner_id": "u1"}}
	result == false
}
