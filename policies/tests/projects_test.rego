package devops.projects

test_default_deny if allow == false

test_internal_project_creation_requires_system_subject if {
	allow with input as {"subject": {"id": "00000000-0000-0000-0000-000000000000", "type": "system"}, "action": "projects.create", "resource": {"kind": "system", "project_id": null}}
}

test_project_creation_denies_regular_subject if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "projects.create", "resource": {"kind": "projects", "project_id": null}}
	result == false
}

test_scoped_project_read if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "projects.get", "requested_project_id": "p1", "resource": {"kind": "projects", "project_id": "p1"}}
}

test_environment_instances_are_project_scoped_for_members if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "environments.instances.list", "requested_project_id": "p1", "resource": {"kind": "project", "project_id": "p1"}}
}

test_environment_owner_can_request_cleanup if {
	authorization_input := {
		"action": "environments.instances.delete",
		"subject": {"type": "user", "id": "user-1", "project_role": "developer"},
		"resource": {
			"kind": "environment_instance",
			"project_id": "project-1",
			"owner_id": "user-1",
			"exists": true,
		},
		"requested_project_id": "project-1",
	}
	data.devops.authorization.decision with input as authorization_input == {"allow": true}
}

test_environment_admin_can_request_cleanup_for_another_owner if {
	authorization_input := {
		"action": "environments.instances.delete",
		"subject": {"type": "user", "id": "admin-1", "project_role": "admin"},
		"resource": {
			"kind": "environment_instance",
			"project_id": "project-1",
			"owner_id": "user-1",
			"exists": true,
		},
		"requested_project_id": "project-1",
	}
	data.devops.authorization.decision with input as authorization_input == {"allow": true}
}

test_environment_cleanup_requires_owner_or_admin_and_confirmed_existence if {
	authorization_input := {
		"action": "environments.instances.delete",
		"subject": {"type": "user", "id": "user-2", "project_role": "developer"},
		"resource": {
			"kind": "environment_instance",
			"project_id": "project-1",
			"owner_id": "user-1",
			"exists": true,
		},
		"requested_project_id": "project-1",
	}
	data.devops.authorization.decision with input as authorization_input == {"allow": false}
}

test_environment_cleanup_denies_missing_existence_facts if {
	authorization_input := {
		"action": "environments.instances.delete",
		"subject": {"type": "user", "id": "user-1", "project_role": "developer"},
		"resource": {"kind": "environment_instance", "project_id": "project-1"},
		"requested_project_id": "project-1",
	}
	data.devops.authorization.decision with input as authorization_input == {"allow": false}
}

test_environment_instances_deny_cross_project_member if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "environments.instances.get", "requested_project_id": "p1", "resource": {"kind": "project", "project_id": "p2"}}
	result == false
}

test_other_project_denied if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "projects.get", "requested_project_id": "p1", "resource": {"kind": "projects", "project_id": "p2"}}
	result == false
}

test_empty_project_list_has_authenticated_decision if {
	allow with input as {"subject": {"id": "u1", "type": "user"}, "action": "projects.list", "resource": {"kind": "projects", "project_id": null}}
}

test_developer_cannot_list_project_members if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "projects.members.list", "requested_project_id": "p1", "resource": {"kind": "projects", "project_id": "p1"}}
	result == false
}

test_member_manage_requires_admin if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "projects.members.manage", "requested_project_id": "p1", "resource": {"kind": "projects", "project_id": "p1"}}
	result == false
}

test_project_read_missing_requested_project_denied if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "projects.get", "resource": {"kind": "projects", "project_id": "p1"}}
	result == false
}

test_project_read_missing_membership_denied if {
	result := allow with input as {"subject": {"id": "u1", "type": "user"}, "action": "projects.get", "requested_project_id": "p1", "resource": {"kind": "projects", "project_id": "p1"}}
	result == false
}

test_project_member_list_allowed_only_for_admin if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "projects.members.list", "requested_project_id": "p1", "resource": {"kind": "projects", "project_id": "p1"}}
}
