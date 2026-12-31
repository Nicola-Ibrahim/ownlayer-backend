"""The customer-hosting runtime stays isolated and refuses unknown host state."""

import json
import pathlib
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).parents[2]


def test_customer_docker_playbook_is_packaged_and_fails_closed_on_existing_installations() -> None:
    playbook = ROOT / "worker/src/worker/templates/ansible/customer-vps/1.0.0/configure_docker.yml"
    assert playbook.is_file()
    parsed = yaml.safe_load(playbook.read_text())
    assert len(parsed) == 1
    tasks = parsed[0]["pre_tasks"]
    task_names = {task["name"] for task in tasks}
    assert "Refuse to adopt pre-existing Docker installations or configuration" in task_names
    assert "Refuse to adopt an unknown runtime marker" in task_names
    assert parsed[0]["become"] is True
    assert parsed[0]["hosts"] == "customer_vps"
    assert "StrictHostKeyChecking=yes" in parsed[0]["vars"]["ansible_ssh_common_args"]
    content = playbook.read_text()
    assert "ansible.builtin.shell" not in content
    assert "ansible.builtin.raw" not in content
    assert "Refuse an unsafe migration from an older rootful Docker runtime" in task_names
    runtime_tasks = {task["name"]: task for task in parsed[0]["tasks"]}
    subordinate_id_script = runtime_tasks[
        "Select unused subordinate UID and GID ranges for rootless Docker"
    ]["ansible.builtin.command"]["argv"][2]
    compile(subordinate_id_script, "rootless-subordinate-id-allocation", "exec")
    assert (
        runtime_tasks["Persist the deployment user's subordinate UID range"][
            "ansible.builtin.lineinfile"
        ]["path"]
        == "/etc/subuid"
    )
    assert (
        runtime_tasks["Persist the deployment user's subordinate GID range"][
            "ansible.builtin.lineinfile"
        ]["path"]
        == "/etc/subgid"
    )
    deployment_user = runtime_tasks["Ensure the unprivileged deployment account exists"]
    assert deployment_user["ansible.builtin.user"]["groups"] == []
    assert "group" not in deployment_user["ansible.builtin.user"]
    rootless_packages = runtime_tasks[
        "Install Docker Engine, Compose v2, and rootless runtime support"
    ]["ansible.builtin.apt"]["name"]
    assert "docker-ce-rootless-extras" in rootless_packages
    assert runtime_tasks["Install and start the rootless Docker user service"][
        "ansible.builtin.command"
    ]["argv"] == ["dockerd-rootless-setuptool.sh", "install", "--force"]
    assert (
        runtime_tasks["Start the lingering deployment user's systemd manager"][
            "ansible.builtin.systemd_service"
        ]["state"]
        == "started"
    )
    assert runtime_tasks["Wait for the deployment user's systemd bus"][
        "ansible.builtin.wait_for"
    ] == {
        "path": "/run/user/{{ devhub_deployment_account.uid }}/bus",
        "state": "present",
        "timeout": 30,
    }
    assert runtime_tasks["Stop and disable the unused rootful Docker service"][
        "ansible.builtin.service"
    ] == {"name": "docker", "state": "stopped", "enabled": False}


def test_customer_firewall_preserves_existing_policy_and_allows_only_the_runtime_ports(
    monkeypatch, capsys
) -> None:
    playbook = ROOT / "worker/src/worker/templates/ansible/customer-vps/1.0.0/configure_docker.yml"
    parsed = yaml.safe_load(playbook.read_text())[0]
    pre_tasks = {task["name"]: task for task in parsed["pre_tasks"]}
    tasks = {task["name"]: task for task in parsed["tasks"]}

    listener_script = pre_tasks[
        "Inspect customer network listeners before configuring ingress and firewall rules"
    ]["ansible.builtin.command"]["argv"][2]
    compile(listener_script, "customer-listener-preflight", "exec")
    monkeypatch.setattr(sys, "argv", ["listener-check", "2222", "80", "443"])

    def fake_ss(arguments, **_kwargs):
        output = {
            "-ltn": (
                "LISTEN 0 128 0.0.0.0:2222 0.0.0.0:*\n"
                "LISTEN 0 128 0.0.0.0:80 0.0.0.0:*\n"
                "LISTEN 0 128 127.0.0.1:5432 0.0.0.0:*\n"
                "LISTEN 0 128 0.0.0.0:8080 0.0.0.0:*\n"
            ),
            "-lun": "UNCONN 0 0 0.0.0.0:5353 0.0.0.0:*\n",
        }
        return subprocess.CompletedProcess(arguments, 0, output[arguments[2]], "")

    monkeypatch.setattr(subprocess, "run", fake_ss)
    exec(compile(listener_script, "customer-listener-preflight", "exec"), {})
    inspection = json.loads(capsys.readouterr().out)
    assert inspection["web_conflicts"] == [
        {"host": "0.0.0.0", "port": 80, "protocol": "tcp", "loopback": False}
    ]
    assert inspection["unmanaged"] == [
        {"host": "0.0.0.0", "port": 8080, "protocol": "tcp", "loopback": False},
        {"host": "0.0.0.0", "port": 5353, "protocol": "udp", "loopback": False},
    ]
    assert "Refuse to replace an existing customer reverse proxy" in pre_tasks
    assert "Refuse to enable a new firewall over unrelated public listeners" in pre_tasks
    assert "Refuse to overlap an independently managed firewall" in pre_tasks
    assert tasks["Set the default inbound policy on a new UFW firewall"]["when"] == (
        "not devhub_ufw_was_active"
    )
    assert tasks["Allow the registered SSH management port through UFW"]["when"] == (
        "not devhub_ufw_was_active"
    )
    assert tasks["Allow public HTTP through UFW"]["ansible.builtin.command"]["argv"][-1] == (
        "80/tcp"
    )
    assert tasks["Allow public HTTPS through UFW"]["ansible.builtin.command"]["argv"][-1] == (
        "443/tcp"
    )
    assert "ufw delete" not in playbook.read_text()
    assert "ufw reset" not in playbook.read_text()


def test_rootless_subordinate_id_ranges_skip_ranges_assigned_to_other_users(
    monkeypatch, capsys
) -> None:
    playbook = ROOT / "worker/src/worker/templates/ansible/customer-vps/1.0.0/configure_docker.yml"
    parsed = yaml.safe_load(playbook.read_text())[0]
    task = next(
        task
        for task in parsed["tasks"]
        if task["name"] == "Select unused subordinate UID and GID ranges for rootless Docker"
    )
    script = task["ansible.builtin.command"]["argv"][2]
    contents = {
        "/etc/subuid": "another-user:100000:65536\n",
        "/etc/subgid": "another-user:100000:65536\n",
    }
    monkeypatch.setattr(pathlib.Path, "exists", lambda _path: True)
    monkeypatch.setattr(pathlib.Path, "read_text", lambda path: contents[str(path)])
    monkeypatch.setattr(sys, "argv", ["subid-allocation", "developers-hub-deploy"])

    exec(compile(script, "rootless-subordinate-id-allocation", "exec"), {})

    assert json.loads(capsys.readouterr().out) == {
        "uid_start": 165536,
        "uid_add": True,
        "gid_start": 165536,
        "gid_add": True,
    }


def test_component_images_keep_customer_infrastructure_tools_in_the_worker_image() -> None:
    api_dockerfile = (ROOT / "backend/Dockerfile").read_text()
    worker_dockerfile = (ROOT / "worker/Dockerfile").read_text()
    opa_dockerfile = (ROOT / "policies/Dockerfile").read_text()
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text())
    application_worker = compose["services"]["worker"]
    provisioning_worker = compose["services"]["provisioning-worker"]
    provisioning_scheduler = compose["services"]["provisioning-scheduler"]

    assert application_worker["build"]["dockerfile"] == "worker/Dockerfile"
    assert provisioning_worker["build"]["dockerfile"] == "worker/Dockerfile"
    assert application_worker["build"]["context"] == "."
    assert provisioning_worker["image"] == application_worker["image"]
    assert provisioning_scheduler["image"] == application_worker["image"]
    assert provisioning_worker["environment"]["WORKER_ROLE"] == "provisioning"
    assert not (ROOT / "Dockerfile").exists()
    assert "--package ownlayer-worker" in worker_dockerfile
    assert "--package ownlayer-backend" in api_dockerfile
    assert "openssh-client" in worker_dockerfile
    assert "terraform_1.10.5" in worker_dockerfile
    assert "ANSIBLE_LOCAL_TEMP=/tmp/ansible/local" in worker_dockerfile
    assert "ansible" not in api_dockerfile.lower()
    assert "terraform" not in api_dockerfile.lower()
    assert "openssh-client" not in api_dockerfile
    assert "EXPOSE 8000" in api_dockerfile
    assert "FROM openpolicyagent/opa:1.0.1-static" in opa_dockerfile
    assert "common/*.rego /policies/common/" in opa_dockerfile
    assert "identity/*.rego /policies/identity/" in opa_dockerfile
    assert "hub/*.rego /policies/hub/" in opa_dockerfile
    assert "tests" not in opa_dockerfile
    assert (
        "uv sync --frozen --python 3.14 --all-packages --group dev"
        in ci["jobs"]["backend"]["steps"][2]["run"]
    )
    syntax_check = next(
        step
        for step in ci["jobs"]["backend"]["steps"]
        if step.get("name") == "Validate customer VPS Ansible playbook syntax"
    )
    assert "ansible-playbook --syntax-check" in syntax_check["run"]
    assert (
        "worker/src/worker/templates/ansible/customer-vps/1.0.0/configure_docker.yml"
        in syntax_check["run"]
    )


def test_migration_service_uses_runtime_configuration_source() -> None:
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text())
    migrate_environment = compose["services"]["migrate"]["environment"]

    assert "DATABASE_URL" in migrate_environment
    assert not any(name.startswith("DOPPLER_") for name in migrate_environment)
    assert not any(name.startswith("LEGACY_ORGANIZATION_") for name in migrate_environment)


def test_dependency_layers_precede_application_source_in_api_and_worker_images() -> None:
    for image_path, distribution, source_copy in (
        (ROOT / "backend/Dockerfile", "ownlayer-backend", "COPY backend/src backend/src"),
        (ROOT / "worker/Dockerfile", "ownlayer-worker", "COPY worker/src worker/src"),
    ):
        dockerfile = image_path.read_text()
        manifest_copy = dockerfile.index("COPY pyproject.toml uv.lock ./")
        project_copy = dockerfile.index(source_copy)
        package_sync = dockerfile.index(
            f"uv sync --frozen --no-dev --no-editable --package {distribution}"
        )
        assert manifest_copy < project_copy < package_sync


def test_ci_and_release_build_only_component_owned_images() -> None:
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    release = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
    build_action = "docker/build-push-action"

    architecture_job = ci["jobs"]["container-architectures"]
    assert architecture_job["strategy"]["matrix"]["platform"] == ["linux/arm64"]
    architecture_builds = [
        step for step in architecture_job["steps"] if step.get("uses", "").startswith(build_action)
    ]
    assert len(architecture_builds) == 3
    assert {
        (step["with"].get("context", "."), step["with"].get("file", "Dockerfile"))
        for step in architecture_builds
    } == {
        (".", "backend/Dockerfile"),
        (".", "worker/Dockerfile"),
        ("policies", "Dockerfile"),
    }
    assert all(
        step["with"]["platforms"] == "${{ matrix.platform }}" for step in architecture_builds
    )
    assert all(
        "push" not in step["with"] and "load" not in step["with"] for step in architecture_builds
    )
    assert all(
        "file" not in step["with"]
        for step in architecture_builds
        if step["with"].get("context") == "policies"
    )

    ci_builds = [
        step
        for step in ci["jobs"]["backend"]["steps"]
        if step.get("uses", "").startswith(build_action)
    ]
    release_builds = [
        step
        for step in release["jobs"]["publish"]["steps"]
        if step.get("uses", "").startswith(build_action)
    ]
    expected = {
        (".", "backend/Dockerfile"),
        (".", "worker/Dockerfile"),
        ("policies", "Dockerfile"),
    }
    for steps in (ci_builds, release_builds):
        assert len(steps) == 3
        assert {
            (step["with"].get("context", "."), step["with"].get("file", "Dockerfile"))
            for step in steps
        } == expected
        assert all("target" not in step["with"] for step in steps)
        opa_build = next(step for step in steps if step["with"].get("context") == "policies")
        assert "file" not in opa_build["with"]

    expected_opa_image = "openpolicyagent/opa:1.0.1-static"
    assert f"FROM {expected_opa_image}" in (ROOT / "policies/Dockerfile").read_text()
    assert f"opa_image='{expected_opa_image}'" in (ROOT / ".github/workflows/ci.yml").read_text()

    workflows = (ROOT / ".github/workflows/ci.yml").read_text() + (
        ROOT / ".github/workflows/release.yml"
    ).read_text()
    assert "terraform apply" not in workflows.lower()


def test_local_compose_is_local_only_and_injects_process_settings() -> None:
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text())
    services = compose["services"]
    assert set(services) == {
        "api",
        "worker",
        "scheduler",
        "command-relay",
        "local-docker-worker",
        "provisioning-worker",
        "provisioning-scheduler",
        "migrate",
        "opa",
        "postgres",
        "rabbitmq",
        "rabbitmq-permissions",
        "worker-migrate",
        "server-verification-result-relay",
        "backend-result-consumer",
        "internal-execution-api",
    }
    assert compose["name"] == "ownlayer"
    assert set(compose["volumes"]) == {"control_plane_data", "rabbitmq_data"}
    assert services["postgres"]["volumes"] == ["control_plane_data:/var/lib/postgresql/data"]
    assert services["rabbitmq"]["volumes"] == ["rabbitmq_data:/var/lib/rabbitmq"]
    assert services["provisioning-worker"]["profiles"] == ["infrastructure"]
    assert services["provisioning-scheduler"]["profiles"] == ["infrastructure"]
    for service_name in (
        "server-verification-result-relay",
        "backend-result-consumer",
        "internal-execution-api",
    ):
        assert services[service_name]["profiles"] == ["infrastructure"]
    assert "profiles" not in services["worker-migrate"]
    assert "DATABASE_URL" not in services["worker"]["environment"]
    assert "WORKER_DATABASE_URL" in services["worker"]["environment"]
    assert services["local-docker-worker"]["profiles"] == ["local-docker"]
    assert services["migrate"]["restart"] == "no"
    assert services["migrate"]["image"].startswith("${API_IMAGE")
    assert services["migrate"]["depends_on"]["postgres"]["condition"] == "service_healthy"
    assert services["api"]["build"]["dockerfile"] == "backend/Dockerfile"
    assert "--package ownlayer-backend" in (ROOT / "backend/Dockerfile").read_text()
    assert "--package ownlayer-worker" in (ROOT / "worker/Dockerfile").read_text()
    assert services["opa"]["build"] == {"context": "policies"}
    assert services["scheduler"]["command"] == services["provisioning-scheduler"]["command"]
    assert services["api"]["image"].startswith("${API_IMAGE")
    assert services["worker"]["image"].startswith("${WORKER_IMAGE")
    assert services["scheduler"]["image"].startswith("${WORKER_IMAGE")
    assert services["command-relay"]["image"].startswith("${API_IMAGE")
    assert services["rabbitmq-permissions"]["command"] == [
        "python",
        "-m",
        "shared.messaging.rabbitmq_permissions",
    ]
    assert services["command-relay"]["environment"]["TASKIQ_COMMAND_AMQP_URL"] is None
    assert services["worker"]["environment"]["TASKIQ_WORKER_AMQP_URL"] is None
    assert (
        services["provisioning-worker"]["environment"]["TASKIQ_PROVISIONING_WORKER_AMQP_URL"]
        is None
    )
    assert (
        services["server-verification-result-relay"]["environment"]["TASKIQ_RESULT_AMQP_URL"]
        is None
    )
    assert (
        services["backend-result-consumer"]["environment"]["TASKIQ_RESULT_CONSUMER_AMQP_URL"]
        is None
    )
    assert services["command-relay"]["depends_on"]["rabbitmq-permissions"]["condition"] == (
        "service_completed_successfully"
    )
    assert services["provisioning-scheduler"]["image"].startswith("${WORKER_IMAGE")
    assert "OPA_IMAGE" in services["opa"]["image"]
    assert "volumes" not in services["worker"]
    assert services["local-docker-worker"]["volumes"] == [
        "/var/run/docker.sock:/var/run/docker.sock"
    ]
    assert services["local-docker-worker"]["group_add"] == ["${DOCKER_SOCKET_GID:-0}"]
    assert "group_add" not in services["worker"]
    assert "volumes" not in services["api"]
    assert "volumes" not in services["provisioning-worker"]
    assert all(
        "profiles" not in service
        for name, service in services.items()
        if name
        not in {
            "provisioning-worker",
            "provisioning-scheduler",
            "local-docker-worker",
            "worker-migrate",
            "server-verification-result-relay",
            "backend-result-consumer",
            "internal-execution-api",
        }
    )
    assert all("network_mode" not in service for service in services.values())
    assert all("env_file" not in service for service in services.values())

    for service in services.values():
        assert not any(name.startswith("DOPPLER_") for name in service.get("environment", {}))
    assert "DATABASE_URL" in services["migrate"]["environment"]
    assert "BACKEND_TOKEN_PEPPER" in services["api"]["environment"]
    assert "BACKEND_WORKER_EXECUTION_TOKEN" not in services["api"]["environment"]
    assert "BACKEND_WORKER_EXECUTION_TOKEN" in services["internal-execution-api"]["environment"]
    assert "WORKER_DATABASE_URL" in services["provisioning-worker"]["environment"]
    assert "WORKER_DATABASE_URL" in services["server-verification-result-relay"]["environment"]
    assert "DATABASE_URL" not in services["server-verification-result-relay"]["environment"]
    assert "ports" not in services["internal-execution-api"]
    assert "BACKEND_TOKEN_PEPPER" not in services["worker"]["environment"]
    assert (
        "BACKEND_CUSTOMER_SERVER_EXECUTION_ENABLED"
        in services["provisioning-worker"]["environment"]
    )
    for service_name in ("worker", "local-docker-worker"):
        application_environment = services[service_name]["environment"]
        assert "BACKEND_CUSTOMER_SERVER_EXECUTION_ENABLED" in application_environment
        assert "BACKEND_TERRAFORM_EXECUTION_ENABLED" not in application_environment
        assert "BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY" not in application_environment
        assert "BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY_ID" not in application_environment
    assert (
        "BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY"
        in services["internal-execution-api"]["environment"]
    )
    assert (
        "BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY_ID"
        in services["internal-execution-api"]["environment"]
    )
    assert "BACKEND_GITHUB_APP_PRIVATE_KEY" in services["api"]["environment"]
    assert "BACKEND_GITHUB_APP_PRIVATE_KEY" in services["worker"]["environment"]
    assert "BACKEND_GITHUB_WEBHOOK_SECRET" in services["api"]["environment"]
    assert "BACKEND_GITHUB_WEBHOOK_SECRET" not in services["worker"]["environment"]
    assert "BACKEND_GITHUB_CLIENT_SECRET" in services["api"]["environment"]
    assert "BACKEND_GITHUB_CLIENT_SECRET" not in services["worker"]["environment"]
    for service_name in ("command-relay", "scheduler", "provisioning-scheduler"):
        assert not any(
            name.startswith("BACKEND_") for name in services[service_name]["environment"]
        )
    assert services["migrate"]["environment"]["MIGRATION_WAIT_FOR_DATABASE"] == "false"
    for service_name in (
        "worker",
        "local-docker-worker",
        "scheduler",
        "provisioning-worker",
        "provisioning-scheduler",
    ):
        assert "WORKER_ROLE" in services[service_name]["environment"]
    assert all("user" not in service for service in services.values())
    assert all("cap_add" not in service for service in services.values())
    assert not any("container_name" in service for service in services.values())
    local_docker = (ROOT / "scripts/shell/docker.sh").read_text()
    assert all(f"{name}=" in local_docker for name in ("API_IMAGE", "WORKER_IMAGE", "OPA_IMAGE"))
