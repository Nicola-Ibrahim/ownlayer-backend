package devops.environments

import data.devops.environments.allow
import data.devops.resources.allow as resource_allow

test_verified_pull_request_cleanup_is_internal if {
	allow with input as {"subject": {"id": "00000000-0000-0000-0000-000000000000", "type": "system"}, "action": "environments.preview.pull_request.closed", "resource": {"kind": "system"}}
}

test_user_cannot_dispatch_internal_pull_request_cleanup if {
	not allow with input as {"subject": {"id": "user-1", "type": "user"}, "action": "environments.preview.pull_request.closed", "resource": {"kind": "system"}}
}

test_system_cannot_dispatch_unrelated_environment_action if {
	not allow with input as {"subject": {"id": "00000000-0000-0000-0000-000000000000", "type": "system"}, "action": "environments.instances.delete", "resource": {"kind": "system"}}
}

test_environment_instances_require_project_membership_and_matching_project if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "environments.instances.list", "requested_project_id": "p1", "resource": {"kind": "project", "project_id": "p1"}}
	not allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "environments.instances.list", "requested_project_id": "p1", "resource": {"kind": "project", "project_id": "p2"}}
	not allow with input as {"subject": {"id": "u1", "type": "user"}, "action": "environments.instances.list", "requested_project_id": "p1", "resource": {"kind": "project", "project_id": "p1"}}
}

test_environment_owner_can_delete_existing_instance_but_not_another_owners if {
	base := {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "environments.instances.delete", "requested_project_id": "p1", "resource": {"kind": "environment_instance", "project_id": "p1", "owner_id": "u1", "exists": true}}
	allow with input as base
	other_owner := object.union(base, {"resource": object.union(base.resource, {"owner_id": "u2"})})
	not allow with input as other_owner
}

test_environment_delete_requires_confirmed_existence_and_reports_missing_target if {
	request := {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "environments.instances.delete", "requested_project_id": "p1", "resource": {"kind": "environment_instance", "project_id": "p1", "owner_id": "u1", "exists": false}}
	not allow with input as request
	result := data.devops.authorization.decision with input as request
	result.reason == "not_found"
}

test_preview_request_requires_project_and_repository_write_permission if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "environments.previews.request", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true}}
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "environments.previews.request", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true, "repository_role": "editor"}}
	not allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "environments.previews.request", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true, "repository_role": "viewer"}}
	not allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "environments.previews.request", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p2", "exists": true}}
}

test_preview_authorization_also_allows_its_dependent_resource_request if {
	admin := {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "requested_project_id": "p1"}
	developer := {"subject": {"id": "u2", "type": "user", "project_role": "developer"}, "requested_project_id": "p1"}
	allow with input as object.union(admin, {"action": "environments.previews.request", "resource": {"kind": "repository", "project_id": "p1", "exists": true}})
	resource_allow with input as object.union(admin, {"action": "resources.request", "resource": {"kind": "resources", "project_id": "p1"}})
	allow with input as object.union(developer, {"action": "environments.previews.request", "resource": {"kind": "repository", "project_id": "p1", "exists": true, "repository_role": "editor"}})
	resource_allow with input as object.union(developer, {"action": "resources.request", "resource": {"kind": "resources", "project_id": "p1"}})
}
