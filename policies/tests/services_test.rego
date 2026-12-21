package devops.services

test_service_write_requires_existing_repository_fact if {
	not allow with input as {
		"action": "services.create",
		"subject": {"type": "user", "id": "u1", "project_role": "developer"},
		"resource": {"project_id": "p1", "repository_role": "editor"},
		"requested_project_id": "p1",
	}
}

test_project_admin_can_create_service_for_project_repository if {
	allow with input as {
		"action": "services.create",
		"subject": {"type": "user", "id": "u1", "project_role": "admin"},
		"resource": {"project_id": "p1", "exists": true},
		"requested_project_id": "p1",
	}
}

test_developer_editor_can_update_service if {
	allow with input as {
		"action": "services.update",
		"subject": {"type": "user", "id": "u1", "project_role": "developer"},
		"resource": {"project_id": "p1", "exists": true, "repository_role": "editor"},
		"requested_project_id": "p1",
	}
}

test_developer_viewer_cannot_update_service if {
	not allow with input as {
		"action": "services.update",
		"subject": {"type": "user", "id": "u1", "project_role": "developer"},
		"resource": {"project_id": "p1", "exists": true, "repository_role": "viewer"},
		"requested_project_id": "p1",
	}
}

test_cross_project_service_target_denied if {
	not allow with input as {
		"action": "services.get",
		"subject": {"type": "user", "id": "u1", "project_role": "admin"},
		"resource": {"project_id": "p2", "exists": true},
		"requested_project_id": "p1",
	}
}

test_service_listing_visibility_is_owned_by_services_policy if {
	admin := data.devops.authorization.decision with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "services.list", "requested_project_id": "p1", "resource": {"project_id": "p1"}}
	admin.visibility == "all"
	developer := data.devops.authorization.decision with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "services.list", "requested_project_id": "p1", "resource": {"project_id": "p1"}}
	developer.visibility == "assigned"
	unauthenticated := data.devops.authorization.decision with input as {"subject": {"id": "u1", "type": "user"}, "action": "services.list", "requested_project_id": "p1", "resource": {"project_id": "p1"}}
	unauthenticated.allow == false
	unauthenticated.visibility == null
}
