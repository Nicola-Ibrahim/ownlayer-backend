package devops.environments

default allow := false

allow if {
	input.action == "environments.preview.pull_request.closed"
	input.subject.type == "system"
	input.subject.id == "00000000-0000-0000-0000-000000000000"
	input.resource.kind == "system"
}
