package devops.delivery

import data.devops.common

default allow := false

default target_not_found := false

list_actions := {
	"delivery.workflows.list",
	"delivery.workflow_runs.list",
	"delivery.provider_deployments.list",
	"delivery.pull_requests.list",
	"delivery.branches.list",
	"delivery.source_revisions.resolve",
	"delivery.source_archives.get",
	"delivery.builds.list",
	"delivery.deployments.list",
}

target_read_actions := {
	"delivery.source_preparations.get",
	"delivery.pull_requests.get",
	"delivery.workflow_runs.get",
	"delivery.workflow_runs.logs.get",
	"delivery.provider_deployments.get",
	"delivery.builds.get",
	"delivery.deployments.get",
}

write_actions := {
	"delivery.source_preparations.request",
	"delivery.builds.request",
	"delivery.builds.cancel",
	"delivery.builds.retry",
	"delivery.deployments.delete",
	"delivery.deployments.request",
	"delivery.deployments.promote",
	"environments.previews.request",
	"delivery.workflows.trigger",
	"delivery.workflow_runs.retry",
	"delivery.workflow_runs.cancel",
}

allow if {
	input.action in list_actions
	common.authenticated_user
	input.subject.project_role == "admin"
	common.project_matches
	input.resource.exists == true
}

allow if {
	input.action in list_actions
	common.authenticated_user
	input.subject.project_role == "developer"
	input.resource.repository_role in {"editor", "viewer"}
	common.project_matches
	input.resource.exists == true
}

allow if {
	input.action in target_read_actions
	common.authenticated_user
	input.subject.project_role == "admin"
	common.project_matches
	input.resource.exists == true
}

allow if {
	input.action in target_read_actions
	common.authenticated_user
	input.subject.project_role == "developer"
	input.resource.repository_role in {"editor", "viewer"}
	common.project_matches
	input.resource.exists == true
}

allow if {
	input.action in write_actions
	common.authenticated_user
	input.subject.project_role == "admin"
	common.project_matches
	input.resource.exists == true
}

allow if {
	input.action in write_actions
	common.authenticated_user
	input.subject.project_role == "developer"
	input.resource.repository_role == "editor"
	common.project_matches
	input.resource.exists == true
}

target_not_found if {
	input.action in ((list_actions | target_read_actions) | write_actions)
	common.authenticated_user
	input.subject.project_role in {"developer", "admin"}
	common.project_matches
	input.resource.exists == false
}
