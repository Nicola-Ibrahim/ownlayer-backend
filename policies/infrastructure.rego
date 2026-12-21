package devops.infrastructure

import data.devops.common

default allow := false

allow if {
	input.action == "infrastructure.servers.register"
	common.authenticated_user
	is_string(input.organization_id)
	input.resource.organization_id == input.organization_id
	input.resource.exists == true
	input.subject.organization_role in {"owner", "admin"}
}

allow if {
	input.action in {
		"infrastructure.servers.verify",
		"infrastructure.servers.configure",
		"infrastructure.servers.read",
		"infrastructure.servers.disconnect",
	}
	common.authenticated_user
	is_string(input.resource.id)
	is_string(input.organization_id)
	input.resource.organization_id == input.organization_id
	input.resource.exists == true
	input.subject.organization_role in {"owner", "admin"}
}

allow if {
	input.action == "infrastructure.servers.list"
	common.authenticated_user
	is_string(input.organization_id)
	input.resource.organization_id == input.organization_id
	input.resource.exists == true
	input.subject.organization_role in {"owner", "admin"}
}

allow if {
	input.action == "infrastructure.aws.connect"
	common.authenticated_user
	is_string(input.organization_id)
	input.resource.organization_id == input.organization_id
	input.resource.exists == true
	input.subject.organization_role in {"owner", "admin"}
}

allow if {
	input.action == "infrastructure.terraform.create"
	common.authenticated_user
	is_string(input.organization_id)
	input.resource.organization_id == input.organization_id
	input.resource.exists == true
	input.subject.organization_role in {"owner", "admin"}
}

allow if {
	input.action in {
		"infrastructure.terraform.plan",
		"infrastructure.terraform.approve",
		"infrastructure.terraform.read",
		"infrastructure.terraform.list",
		"infrastructure.terraform.run.list",
		"infrastructure.terraform.disconnect",
	}
	common.authenticated_user
	is_string(input.organization_id)
	input.resource.organization_id == input.organization_id
	input.resource.exists == true
	input.subject.organization_role in {"owner", "admin"}
}

allow if {
	input.action == "infrastructure.terraform.run.read"
	common.authenticated_user
	is_string(input.organization_id)
	input.resource.organization_id == input.organization_id
	input.resource.exists == true
	input.subject.organization_role in {"owner", "admin"}
}

target_not_found if {
	input.action in {
		"infrastructure.servers.verify",
		"infrastructure.servers.configure",
		"infrastructure.servers.read",
		"infrastructure.servers.disconnect",
	}
	input.resource.exists == false
}

target_not_found if {
	input.action in {
		"infrastructure.terraform.plan",
		"infrastructure.terraform.approve",
		"infrastructure.terraform.read",
		"infrastructure.terraform.disconnect",
		"infrastructure.terraform.run.list",
		"infrastructure.terraform.run.read",
	}
	input.resource.exists == false
}
