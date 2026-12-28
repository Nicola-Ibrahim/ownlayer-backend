package devops.source_control

test_admin_can_connect_provider_in_own_project if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "source_control.connection.connect", "requested_project_id": "p1", "resource": {"kind": "source_control", "project_id": "p1"}}
}

test_admin_can_create_repository_with_confirmed_connector if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "source_control.repositories.create", "requested_project_id": "p1", "resource": {"kind": "source_control", "project_id": "p1", "exists": true}}
}

test_repository_creation_denied_without_connector_fact if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "source_control.repositories.create", "requested_project_id": "p1", "resource": {"kind": "source_control", "project_id": "p1"}}
	result == false
}

test_admin_can_review_source_import_for_connected_project_connector if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "source_control.source_import.review", "requested_project_id": "p1", "resource": {"kind": "source_control", "project_id": "p1", "exists": true}}
}

test_source_import_review_denied_without_connector_fact if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "source_control.source_import.review", "requested_project_id": "p1", "resource": {"kind": "source_control", "project_id": "p1"}}
	result == false
}

test_admin_can_publish_source_import_for_connected_project_connector if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "source_control.source_import.publish", "requested_project_id": "p1", "resource": {"kind": "source_control", "project_id": "p1", "exists": true}}
}

test_source_import_publish_denied_without_connector_fact if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "source_control.source_import.publish", "requested_project_id": "p1", "resource": {"kind": "source_control", "project_id": "p1"}}
	result == false
}

test_developer_cannot_connect_provider if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "source_control.connection.connect", "requested_project_id": "p1", "resource": {"kind": "source_control", "project_id": "p1"}}
	result == false
}

test_connector_from_other_project_denied if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "source_control.repositories.disconnect", "requested_project_id": "p1", "resource": {"kind": "source_control", "project_id": "p2"}}
	result == false
}

test_admin_can_read_any_connected_repository_in_project if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "source_control.repositories.get", "requested_project_id": "p1", "resource": {"kind": "source_control", "project_id": "p1", "exists": true}}
}

test_developer_requires_repository_role_to_read_repository if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "source_control.repositories.get", "requested_project_id": "p1", "resource": {"kind": "source_control", "project_id": "p1", "exists": true, "repository_role": "viewer"}}
}

test_developer_without_repository_role_is_denied if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "source_control.repositories.get", "requested_project_id": "p1", "resource": {"kind": "source_control", "project_id": "p1", "exists": true}}
	result == false
}

test_only_project_admin_can_list_repository_members if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "source_control.repository_access.list", "requested_project_id": "p1", "resource": {"kind": "source_control", "project_id": "p1"}}
	result == false
}

test_admin_repository_list_scope_is_all if {
	result := data.devops.authorization.decision with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "source_control.repositories.list", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1"}}
	result.allow == true
	result.visibility == "all"
}

test_developer_repository_list_scope_is_assigned if {
	result := data.devops.authorization.decision with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "source_control.repositories.list", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1"}}
	result.allow == true
	result.visibility == "assigned"
}

test_missing_project_role_has_no_repository_visibility_scope if {
	result := data.devops.authorization.decision with input as {"subject": {"id": "u1", "type": "user"}, "action": "source_control.repositories.list", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1"}}
	result.allow == false
	result.visibility == null
}

test_admin_cannot_disconnect_missing_repository if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "source_control.repositories.disconnect", "requested_project_id": "p1", "resource": {"kind": "source_control", "project_id": "p1", "exists": false}}
	result == false
}

test_admin_cannot_list_available_repositories_without_connector_fact if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "source_control.repositories.available.list", "requested_project_id": "p1", "resource": {"kind": "source_control", "project_id": "p1"}}
	result == false
}

test_repository_read_denied_without_requested_project_fact if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "source_control.repositories.get", "resource": {"kind": "source_control", "project_id": "p1", "exists": true}}
	result == false
}

test_creation_status_is_visible_to_its_requester if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "source_control.repositories.create_status", "requested_project_id": "p1", "resource": {"kind": "source_control", "project_id": "p1", "exists": true, "owner_id": "u1"}}
}

test_source_import_status_is_visible_to_project_admin if {
	allow with input as {"subject": {"id": "u2", "type": "user", "project_role": "admin"}, "action": "source_control.source_import.get", "requested_project_id": "p1", "resource": {"kind": "source_control", "project_id": "p1", "exists": true, "owner_id": "u1"}}
}

test_status_is_not_visible_to_another_project_member if {
	result := allow with input as {"subject": {"id": "u2", "type": "user", "project_role": "developer"}, "action": "source_control.source_import.get", "requested_project_id": "p1", "resource": {"kind": "source_control", "project_id": "p1", "exists": true, "owner_id": "u1"}}
	result == false
}

test_missing_status_target_is_not_found_for_project_member if {
	target_not_found with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "source_control.source_import.get", "requested_project_id": "p1", "resource": {"kind": "source_control", "project_id": "p1", "exists": false}}
}
