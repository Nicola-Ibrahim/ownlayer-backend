package devops.delivery

test_project_admin_can_request_build_for_existing_repository if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "delivery.builds.request", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true}}
}

test_project_developer_editor_can_request_build if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.builds.request", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true, "repository_role": "editor"}}
}

test_repository_viewer_cannot_request_build if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.builds.request", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true, "repository_role": "viewer"}}
	result == false
}

test_build_request_requires_confirmed_repository_and_membership if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.builds.request", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1"}}
	result == false
}

test_build_request_rejects_mismatched_project_repository if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "delivery.builds.request", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p2", "exists": true}}
	result == false
}

test_project_developer_can_read_provider_run if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.workflow_runs.get", "requested_project_id": "p1", "resource": {"kind": "delivery", "project_id": "p1", "exists": true, "repository_role": "viewer"}}
}

test_delivery_action_rejects_cross_project if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "delivery.workflow_runs.cancel", "requested_project_id": "p1", "resource": {"kind": "delivery", "project_id": "p2", "exists": true}}
	result == false
}

test_project_developer_can_trigger_provider_workflow if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.workflows.trigger", "requested_project_id": "p1", "resource": {"kind": "delivery", "project_id": "p1", "exists": true, "repository_role": "editor"}}
}

test_developer_viewer_cannot_trigger_workflow if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.workflows.trigger", "requested_project_id": "p1", "resource": {"kind": "delivery", "project_id": "p1", "exists": true, "repository_role": "viewer"}}
	result == false
}

test_project_admin_does_not_need_explicit_repository_role if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "delivery.workflows.trigger", "requested_project_id": "p1", "resource": {"kind": "delivery", "project_id": "p1", "exists": true}}
}

test_admin_cannot_read_run_without_existence_fact if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "delivery.workflow_runs.get", "requested_project_id": "p1", "resource": {"kind": "delivery", "project_id": "p1"}}
	result == false
}

test_developer_cannot_list_runs_without_repository_permission if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.workflow_runs.list", "requested_project_id": "p1", "resource": {"kind": "delivery", "project_id": "p1", "exists": true}}
	result == false
}

test_developer_cannot_list_runs_without_confirmed_repository if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.workflow_runs.list", "requested_project_id": "p1", "resource": {"kind": "delivery", "project_id": "p1", "repository_role": "viewer"}}
	result == false
}

test_project_developer_can_list_pull_requests_with_repository_access if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.pull_requests.list", "requested_project_id": "p1", "resource": {"kind": "pull_request", "project_id": "p1", "exists": true, "repository_role": "viewer"}}
}

test_pull_request_listing_requires_confirmed_repository if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "delivery.pull_requests.list", "requested_project_id": "p1", "resource": {"kind": "pull_request", "project_id": "p1"}}
	not result
}

test_developer_can_read_pull_request_with_repository_access if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.pull_requests.get", "requested_project_id": "p1", "resource": {"kind": "pull_request", "project_id": "p1", "exists": true, "repository_role": "viewer"}}
}

test_pull_request_read_requires_confirmed_repository if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "delivery.pull_requests.get", "requested_project_id": "p1", "resource": {"kind": "pull_request", "project_id": "p1"}}
	not result
}

test_developer_can_resolve_source_revision_with_repository_access if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.source_revisions.resolve", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true, "repository_role": "viewer"}}
}

test_source_revision_resolution_requires_confirmed_repository if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "delivery.source_revisions.resolve", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1"}}
	not result
}

test_developer_can_get_source_archive_with_repository_access if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.source_archives.get", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true, "repository_role": "viewer"}}
}

test_source_archive_rejects_missing_repository_fact if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "delivery.source_archives.get", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1"}}
	not result
}

test_project_admin_can_request_durable_source_preparation_for_existing_repository if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "delivery.source_preparations.request", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true}}
}

test_developer_editor_can_request_durable_source_preparation if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.source_preparations.request", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true, "repository_role": "editor"}}
}

test_developer_viewer_cannot_request_durable_source_preparation if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.source_preparations.request", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true, "repository_role": "viewer"}}
	not result
}

test_source_preparation_request_requires_existing_repository_and_membership if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "delivery.source_preparations.request", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1"}}
	not result
}

test_project_member_can_read_only_their_existing_preparation if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.source_preparations.get", "requested_project_id": "p1", "resource": {"kind": "source_preparation", "project_id": "p1", "exists": true, "repository_role": "viewer"}}
}

test_source_preparation_read_rejects_missing_target_or_membership if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "delivery.source_preparations.get", "requested_project_id": "p1", "resource": {"kind": "source_preparation", "project_id": "p1"}}
	not result
}

test_source_preparation_read_rejects_cross_project_target if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "delivery.source_preparations.get", "requested_project_id": "p1", "resource": {"kind": "source_preparation", "project_id": "p2", "exists": true}}
	not result
}

test_source_archive_rejects_cross_project_repository if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "delivery.source_archives.get", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p2", "exists": true}}
	not result
}

test_developer_without_repository_role_cannot_get_source_archive if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.source_archives.get", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true}}
	not result
}

test_developer_can_list_branches_with_repository_access if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.branches.list", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true, "repository_role": "viewer"}}
}

test_branch_list_requires_confirmed_repository if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "delivery.branches.list", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1"}}
	not result
}

test_admin_can_read_project_build if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "delivery.builds.get", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true}}
}

test_developer_with_repository_viewer_can_list_builds if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.builds.list", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true, "repository_role": "viewer"}}
}

test_build_read_requires_confirmed_repository_and_membership if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.builds.get", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true}}
	not result
}

test_developer_editor_can_retry_build if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.builds.retry", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true, "repository_role": "editor"}}
}

test_repository_viewer_cannot_cancel_build if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.builds.cancel", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true, "repository_role": "viewer"}}
	not result
}

test_admin_can_read_external_provider_deployment if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "delivery.provider_deployments.get", "requested_project_id": "p1", "resource": {"kind": "workflow", "project_id": "p1", "exists": true}}
}

test_developer_can_list_external_provider_deployments_with_repository_access if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.provider_deployments.list", "requested_project_id": "p1", "resource": {"kind": "workflow", "project_id": "p1", "exists": true, "repository_role": "viewer"}}
}

test_unsupported_deployment_action_is_denied if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "delivery.deployments.trigger", "requested_project_id": "p1", "resource": {"kind": "deployment", "project_id": "p1", "exists": true}}
	not result
}

test_project_admin_can_delete_managed_deployment if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "delivery.deployments.delete", "requested_project_id": "p1", "resource": {"kind": "deployment", "project_id": "p1", "exists": true}}
}

test_developer_editor_can_delete_managed_deployment if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.deployments.delete", "requested_project_id": "p1", "resource": {"kind": "deployment", "project_id": "p1", "exists": true, "repository_role": "editor"}}
}

test_developer_viewer_cannot_delete_managed_deployment if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.deployments.delete", "requested_project_id": "p1", "resource": {"kind": "deployment", "project_id": "p1", "exists": true, "repository_role": "viewer"}}
	not result
}

test_deployment_delete_requires_existing_target if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "delivery.deployments.delete", "requested_project_id": "p1", "resource": {"kind": "deployment", "project_id": "p1"}}
	not result
}

test_admin_can_request_managed_deployment if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "delivery.deployments.request", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true}}
}

test_repository_editor_can_request_managed_deployment if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.deployments.request", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true, "repository_role": "editor"}}
}

test_repository_editor_can_promote_a_ready_release if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.deployments.promote", "requested_project_id": "p1", "resource": {"kind": "deployment", "project_id": "p1", "exists": true, "repository_role": "editor"}}
}

test_repository_viewer_cannot_promote_a_release if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.deployments.promote", "requested_project_id": "p1", "resource": {"kind": "deployment", "project_id": "p1", "exists": true, "repository_role": "viewer"}}
	result == false
}

test_repository_viewer_cannot_request_managed_deployment if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.deployments.request", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true, "repository_role": "viewer"}}
	not result
}

test_managed_deployment_request_requires_repository_existence if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "delivery.deployments.request", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1"}}
	not result
}

test_managed_deployment_request_rejects_cross_project_repository if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "delivery.deployments.request", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p2", "exists": true}}
	not result
}

test_admin_can_request_preview_for_connected_repository if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "environments.previews.request", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true}}
}

test_repository_editor_can_request_preview if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "environments.previews.request", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true, "repository_role": "editor"}}
}

test_repository_viewer_cannot_request_preview if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "environments.previews.request", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true, "repository_role": "viewer"}}
	not result
}

test_preview_request_requires_project_membership_and_repository_fact if {
	result := allow with input as {"subject": {"id": "u1", "type": "user"}, "action": "environments.previews.request", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true, "repository_role": "editor"}}
	not result
}

test_project_admin_can_list_managed_deployments if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "admin"}, "action": "delivery.deployments.list", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true}}
}

test_repository_viewer_can_read_managed_deployment if {
	allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.deployments.get", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true, "repository_role": "viewer"}}
}

test_managed_deployment_read_requires_repository_and_membership if {
	result := allow with input as {"subject": {"id": "u1", "type": "user", "project_role": "developer"}, "action": "delivery.deployments.get", "requested_project_id": "p1", "resource": {"kind": "repository", "project_id": "p1", "exists": true}}
	not result
}
