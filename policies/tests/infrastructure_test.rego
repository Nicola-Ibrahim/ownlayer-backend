package devops.infrastructure_test

import data.devops.authorization.decision

test_registration_requires_an_organization_admin if {
	result := decision with input as {
		"subject": {"id": "owner-id", "type": "user", "organization_role": "owner"},
		"action": "infrastructure.servers.register",
		"organization_id": "org-id",
		"resource": {"kind": "customer_vps", "organization_id": "org-id", "exists": true},
	}
	result.allow == true
}

test_missing_organization_role_denies_registration if {
	result := decision with input as {
		"subject": {"id": "user-id", "type": "user"},
		"action": "infrastructure.servers.register",
		"organization_id": "org-id",
		"resource": {"kind": "customer_vps", "organization_id": "org-id", "exists": true},
	}
	result.allow == false
}

test_missing_organization_facts_deny_registration if {
	result := decision with input as {
		"subject": {"id": "owner-id", "type": "user", "organization_role": "owner"},
		"action": "infrastructure.servers.register",
		"resource": {"kind": "customer_vps"},
	}
	result.allow == false
}

test_server_operations_require_matching_organization_and_existing_server if {
	base := {
		"subject": {"id": "owner-id", "type": "user", "organization_role": "owner"},
		"action": "infrastructure.servers.verify",
		"organization_id": "org-id",
		"resource": {
			"kind": "customer_vps",
			"id": "server-id",
			"organization_id": "org-id",
			"exists": true,
		},
	}
	allowed := decision with input as base
	allowed.allow == true
	missing_target := decision with input as object.union(base, {"resource": object.union(base.resource, {"exists": false})})
	missing_target.allow == false
	missing_target.reason == "not_found"
	mismatched_organization := decision with input as object.union(base, {"resource": object.union(base.resource, {"organization_id": "other-org"})})
	mismatched_organization.allow == false
}

test_runtime_configuration_is_admin_only_and_requires_server_existence if {
	base := {
		"subject": {"id": "owner-id", "type": "user", "organization_role": "owner"},
		"action": "infrastructure.servers.configure",
		"organization_id": "org-id",
		"resource": {"kind": "customer_vps", "id": "server-id", "organization_id": "org-id", "exists": true},
	}
	allowed := decision with input as base
	allowed.allow == true
	missing_server := decision with input as object.union(base, {"resource": object.union(base.resource, {"exists": false})})
	missing_server.allow == false
	missing_server.reason == "not_found"
	organization_member := decision with input as object.union(base, {"subject": {"id": "member-id", "type": "user", "organization_role": "member"}})
	organization_member.allow == false
}

test_customer_terraform_requires_org_admin_verified_targets_and_matching_tenant if {
	base := {
		"subject": {"id": "owner-id", "type": "user", "organization_role": "owner"},
		"action": "infrastructure.terraform.plan",
		"organization_id": "org-id",
		"resource": {"kind": "terraform_stack", "id": "stack-id", "organization_id": "org-id", "exists": true},
	}
	allowed := decision with input as base
	allowed.allow == true
	missing_target := decision with input as object.union(base, {"resource": object.union(base.resource, {"exists": false})})
	missing_target.allow == false
	missing_target.reason == "not_found"
	mismatched_tenant := decision with input as object.union(base, {"resource": object.union(base.resource, {"organization_id": "other-org"})})
	mismatched_tenant.allow == false
	member := decision with input as object.union(base, {"subject": {"id": "member-id", "type": "user", "organization_role": "member"}})
	member.allow == false
	missing_facts := decision with input as {"action": "infrastructure.terraform.plan", "resource": {"kind": "terraform_stack", "exists": true}}
	missing_facts.allow == false
}

test_customer_terraform_connection_requires_an_organization_admin if {
	base := {
		"subject": {"id": "admin-id", "type": "user", "organization_role": "admin"},
		"action": "infrastructure.aws.connect",
		"organization_id": "org-id",
		"resource": {"kind": "terraform_stack", "organization_id": "org-id", "exists": true},
	}
	allowed := decision with input as base
	allowed.allow == true
	member := decision with input as object.union(base, {"subject": {"id": "member-id", "type": "user", "organization_role": "member"}})
	member.allow == false
	missing_org := decision with input as object.union(base, {"resource": {"kind": "terraform_stack", "exists": false}})
	missing_org.allow == false
}

test_customer_terraform_stack_disconnect_is_admin_only_and_target_scoped if {
	base := {
		"subject": {"id": "owner-id", "type": "user", "organization_role": "owner"},
		"action": "infrastructure.terraform.disconnect",
		"organization_id": "org-id",
		"resource": {"kind": "terraform_stack", "id": "stack-id", "organization_id": "org-id", "exists": true},
	}
	allowed := decision with input as base
	allowed.allow == true
	missing_stack := decision with input as object.union(base, {"resource": object.union(base.resource, {"exists": false})})
	missing_stack.allow == false
	missing_stack.reason == "not_found"
	mismatched_tenant := decision with input as object.union(base, {"resource": object.union(base.resource, {"organization_id": "other-org"})})
	mismatched_tenant.allow == false
	member := decision with input as object.union(base, {"subject": {"id": "member-id", "type": "user", "organization_role": "member"}})
	member.allow == false
}

test_internal_server_verification_context_allows_only_trusted_system if {
	trusted := decision with input as {
		"subject": {"id": "00000000-0000-0000-0000-000000000000", "type": "system"},
		"action": "infrastructure.servers.verify.context",
		"resource": {"kind": "system"},
	}
	trusted.allow == true
	wrong_system := decision with input as {
		"subject": {"id": "other-system", "type": "system"},
		"action": "infrastructure.servers.verify.context",
		"resource": {"kind": "system"},
	}
	wrong_system.allow == false
	browser_user := decision with input as {
		"subject": {"id": "user-id", "type": "user", "organization_role": "owner"},
		"action": "infrastructure.servers.verify.context",
		"organization_id": "org-id",
		"resource": {"kind": "system", "organization_id": "org-id", "exists": true},
	}
	browser_user.allow == false
}

test_internal_server_verification_result_allows_only_trusted_system if {
	trusted := decision with input as {
		"subject": {"id": "00000000-0000-0000-0000-000000000000", "type": "system"},
		"action": "infrastructure.servers.verify.result",
		"resource": {"kind": "system"},
	}
	trusted.allow == true
	wrong_system := decision with input as {
		"subject": {"id": "other-system", "type": "system"},
		"action": "infrastructure.servers.verify.result",
		"resource": {"kind": "system"},
	}
	wrong_system.allow == false
	browser_user := decision with input as {
		"subject": {"id": "user-id", "type": "user", "organization_role": "owner"},
		"action": "infrastructure.servers.verify.result",
		"organization_id": "org-id",
		"resource": {"kind": "system", "organization_id": "org-id", "exists": true},
	}
	browser_user.allow == false
}
