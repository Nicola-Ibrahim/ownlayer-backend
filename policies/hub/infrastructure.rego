package devops.infrastructure

import data.devops.common

default allow := false

default target_not_found := false

organization_scoped_actions := {
	"infrastructure.servers.register",
	"infrastructure.servers.verify",
	"infrastructure.servers.configure",
	"infrastructure.servers.read",
	"infrastructure.servers.disconnect",
	"infrastructure.servers.list",
	"infrastructure.aws.connect",
	"infrastructure.terraform.create",
	"infrastructure.terraform.plan",
	"infrastructure.terraform.approve",
	"infrastructure.terraform.read",
	"infrastructure.terraform.list",
	"infrastructure.terraform.run.list",
	"infrastructure.terraform.disconnect",
	"infrastructure.terraform.run.read",
}

server_id_actions := {
	"infrastructure.servers.verify",
	"infrastructure.servers.configure",
	"infrastructure.servers.read",
	"infrastructure.servers.disconnect",
}

target_not_found_actions := {
	"infrastructure.servers.verify",
	"infrastructure.servers.configure",
	"infrastructure.servers.read",
	"infrastructure.servers.disconnect",
	"infrastructure.terraform.plan",
	"infrastructure.terraform.approve",
	"infrastructure.terraform.read",
	"infrastructure.terraform.disconnect",
	"infrastructure.terraform.run.list",
	"infrastructure.terraform.run.read",
}

internal_server_verification_actions := {
	"infrastructure.servers.verify.context",
	"infrastructure.servers.verify.result",
}

trusted_internal_system_id := "00000000-0000-0000-0000-000000000000"

allow if {
	input.action in internal_server_verification_actions
	input.subject.type == "system"
	input.subject.id == trusted_internal_system_id
}

valid_server_target if {
	input.action in server_id_actions
	is_string(input.resource.id)
}

valid_server_target if {
	not input.action in server_id_actions
}

allow if {
	input.action in organization_scoped_actions
	common.organization_admin
	common.organization_matches
	input.resource.exists == true
	valid_server_target
}

target_not_found if {
	input.action in target_not_found_actions
	common.organization_admin
	common.organization_matches
	input.resource.exists == false
}
