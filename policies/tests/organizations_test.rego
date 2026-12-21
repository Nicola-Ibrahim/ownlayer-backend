package devops.organizations

test_organization_create_requires_authenticated_user if {
	allow with input as {"subject": {"id": "u1", "type": "user"}, "action": "organizations.create", "resource": {"kind": "organization"}}
}

test_organization_create_denies_missing_identity if {
	result := allow with input as {"subject": {"type": "user"}, "action": "organizations.create", "resource": {"kind": "organization"}}
	result == false
}

test_project_creation_requires_admin_of_existing_organization if {
	allow with input as {
		"subject": {"id": "u1", "type": "user", "organization_role": "owner"},
		"action": "projects.create_customer",
		"organization_id": "org1",
		"resource": {"kind": "organization", "organization_id": "org1", "exists": true},
	}
}

test_organization_member_cannot_create_project if {
	result := allow with input as {
		"subject": {"id": "u1", "type": "user", "organization_role": "member"},
		"action": "projects.create_customer",
		"organization_id": "org1",
		"resource": {"kind": "organization", "organization_id": "org1", "exists": true},
	}
	result == false
}

test_organization_admin_can_update_admission_limits if {
	allow with input as {
		"subject": {"id": "u1", "type": "user", "organization_role": "admin"},
		"action": "organizations.admission_limits.update",
		"organization_id": "org1",
		"resource": {"kind": "organization", "organization_id": "org1", "exists": true},
	}
}

test_organization_member_cannot_update_admission_limits if {
	result := allow with input as {
		"subject": {"id": "u1", "type": "user", "organization_role": "member"},
		"action": "organizations.admission_limits.update",
		"organization_id": "org1",
		"resource": {"kind": "organization", "organization_id": "org1", "exists": true},
	}
	result == false
}

test_organization_member_can_list_members if {
	allow with input as {
		"subject": {"id": "u1", "type": "user", "organization_role": "member"},
		"action": "organizations.members.list",
		"organization_id": "org1",
		"resource": {"kind": "organization", "organization_id": "org1", "exists": true},
	}
}

test_cross_organization_member_list_denied if {
	result := allow with input as {
		"subject": {"id": "u1", "type": "user", "organization_role": "member"},
		"action": "organizations.members.list",
		"organization_id": "org1",
		"resource": {"kind": "organization", "organization_id": "org2", "exists": true},
	}
	result == false
}

test_organization_member_list_denies_missing_membership_fact if {
	result := allow with input as {
		"subject": {"id": "u1", "type": "user"},
		"action": "organizations.members.list",
		"organization_id": "org1",
		"resource": {"kind": "organization", "organization_id": "org1", "exists": true},
	}
	result == false
}

test_only_owner_can_transfer_organization_ownership if {
	result := allow with input as {
		"subject": {"id": "u1", "type": "user", "organization_role": "admin"},
		"action": "organizations.ownership.transfer",
		"organization_id": "org1",
		"resource": {"kind": "organization", "organization_id": "org1", "exists": true},
	}
	result == false
}

test_owner_can_transfer_to_active_member if {
	allow with input as {
		"subject": {"id": "u1", "type": "user", "organization_role": "owner"},
		"action": "organizations.ownership.transfer",
		"organization_id": "org1",
		"resource": {"kind": "organization", "organization_id": "org1", "exists": true},
	}
}

test_ownership_transfer_denies_missing_target_membership if {
	result := allow with input as {
		"subject": {"id": "u1", "type": "user", "organization_role": "owner"},
		"action": "organizations.ownership.transfer",
		"organization_id": "org1",
		"resource": {"kind": "organization", "organization_id": "org1", "exists": false},
	}
	result == false
}

test_project_creation_denies_missing_organization_facts if {
	result := allow with input as {
		"subject": {"id": "u1", "type": "user", "organization_role": "owner"},
		"action": "projects.create_customer",
		"organization_id": "org1",
		"resource": {"kind": "organization", "exists": true},
	}
	result == false
}

test_only_invited_user_can_accept if {
	allow with input as {
		"subject": {"id": "u1", "type": "user"},
		"action": "organizations.invitations.accept",
		"resource": {"kind": "organization", "exists": true, "invited_user_id": "u1"},
	}
}

test_other_user_cannot_accept_invitation if {
	result := allow with input as {
		"subject": {"id": "u2", "type": "user"},
		"action": "organizations.invitations.accept",
		"resource": {"kind": "organization", "exists": true, "invited_user_id": "u1"},
	}
	result == false
}

test_invitation_accept_denies_missing_invitation if {
	result := allow with input as {
		"subject": {"id": "u1", "type": "user"},
		"action": "organizations.invitations.accept",
		"resource": {"kind": "organization", "invited_user_id": "u1"},
	}
	result == false
}
