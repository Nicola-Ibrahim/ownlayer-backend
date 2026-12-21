package devops.identity

test_trusted_system_operations_allowed if {
	allow with input as {"subject": {"id": "00000000-0000-0000-0000-000000000000", "type": "system"}, "action": "identity.users.create", "resource": {"kind": "system"}}
}

test_only_system_can_issue_beta_invitation if {
	allow with input as {"subject": {"id": "00000000-0000-0000-0000-000000000000", "type": "system"}, "action": "identity.beta_invitations.issue", "resource": {"kind": "system"}}
}

test_system_user_activation_allowed if {
	allow with input as {"subject": {"id": "00000000-0000-0000-0000-000000000000", "type": "system"}, "action": "identity.users.activate", "resource": {"kind": "system"}}
}

test_system_user_deactivation_allowed if {
	allow with input as {"subject": {"id": "00000000-0000-0000-0000-000000000000", "type": "system"}, "action": "identity.users.deactivate", "resource": {"kind": "system"}}
}

test_unlisted_system_operation_denied if {
	not allow with input as {"subject": {"id": "00000000-0000-0000-0000-000000000000", "type": "system"}, "action": "identity.profile.get", "resource": {"kind": "system"}}
}

test_fake_system_subject_denied if {
	not allow with input as {"subject": {"id": "user-a", "type": "system"}, "action": "identity.users.create", "resource": {"kind": "system"}}
}

test_profile_owner_allowed if {
	allow with input as {"subject": {"id": "user-a", "type": "user"}, "action": "identity.profile.get", "resource": {"kind": "profile", "owner_id": "user-a", "exists": true}}
}

test_profile_other_owner_denied if {
	not allow with input as {"subject": {"id": "user-a", "type": "user"}, "action": "identity.profile.get", "resource": {"kind": "profile", "owner_id": "user-b", "exists": true}}
}

test_session_owner_allowed if {
	allow with input as {"subject": {"id": "user-a", "type": "user"}, "action": "identity.sessions.list", "resource": {"kind": "session", "owner_id": "user-a", "exists": true}}
}

test_session_other_owner_denied if {
	not allow with input as {"subject": {"id": "user-a", "type": "user"}, "action": "identity.sessions.list", "resource": {"kind": "session", "owner_id": "user-b", "exists": true}}
}

test_unknown_token_action_denied if {
	not allow with input as {"subject": {"id": "user-a", "type": "user"}, "action": "identity.tokens.rotate", "resource": {"kind": "token", "owner_id": "user-a"}}
}

test_missing_subject_denied if {
	not allow with input as {"subject": {"id": null, "type": "user"}, "action": "identity.sessions.list", "resource": {"kind": "session", "owner_id": null, "exists": true}}
}

test_session_operation_requires_confirmed_target if {
	not allow with input as {"subject": {"id": "user-a", "type": "user"}, "action": "identity.sessions.revoke", "resource": {"kind": "session", "owner_id": "user-a", "exists": false}}
}

test_csrf_recovery_is_scoped_to_authenticated_session_owner if {
	allow with input as {"subject": {"id": "user-a", "type": "user"}, "action": "identity.csrf.recover", "resource": {"kind": "session", "owner_id": "user-a", "exists": true}}
}

test_csrf_recovery_missing_owner_denied if {
	not allow with input as {"subject": {"id": "user-a", "type": "user"}, "action": "identity.csrf.recover", "resource": {"kind": "session", "exists": true}}
}
