package devops.environments

import data.devops.environments.allow

test_verified_pull_request_cleanup_is_internal if {
	allow with input as {"subject": {"id": "00000000-0000-0000-0000-000000000000", "type": "system"}, "action": "environments.preview.pull_request.closed", "resource": {"kind": "system"}}
}

test_user_cannot_dispatch_internal_pull_request_cleanup if {
	not allow with input as {"subject": {"id": "user-1", "type": "user"}, "action": "environments.preview.pull_request.closed", "resource": {"kind": "system"}}
}

test_system_cannot_dispatch_unrelated_environment_action if {
	not allow with input as {"subject": {"id": "00000000-0000-0000-0000-000000000000", "type": "system"}, "action": "environments.instances.delete", "resource": {"kind": "system"}}
}
