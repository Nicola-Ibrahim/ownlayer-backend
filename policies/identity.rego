package devops.identity

default allow := false

allow if {
	input.subject.type == "system"
	input.subject.id == "00000000-0000-0000-0000-000000000000"
	input.resource.kind == "system"
	input.action in {
		"identity.users.create",
		"identity.beta_invitations.issue",
		"identity.users.activate",
		"identity.users.deactivate",
		"identity.password_setup.start",
	}
}

allow if {
	input.subject.type == "user"
	is_string(input.subject.id)
	is_string(input.resource.owner_id)
	input.subject.id == input.resource.owner_id
	input.resource.exists == true
	input.resource.kind in {"session", "profile", "identity"}
	input.action in {
		"identity.sessions.list",
		"identity.profile.get",
		"identity.csrf.recover",
		"identity.sessions.logout",
		"identity.sessions.revoke_all",
		"identity.sessions.revoke",
		"identity.password.change",
		"identity.profile.update",
	}
}
