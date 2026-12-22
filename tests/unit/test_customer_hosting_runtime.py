"""The customer-hosting runtime stays isolated and refuses unknown host state."""

import json
import pathlib
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).parents[2]


def test_customer_docker_playbook_is_packaged_and_fails_closed_on_existing_installations() -> None:
    playbook = ROOT / "src/worker/templates/ansible/customer-vps/1.0.0/configure_docker.yml"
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
    playbook = ROOT / "src/worker/templates/ansible/customer-vps/1.0.0/configure_docker.yml"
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
    playbook = ROOT / "src/worker/templates/ansible/customer-vps/1.0.0/configure_docker.yml"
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


def test_only_the_infrastructure_worker_gets_ansible_and_ssh_tools() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text()
    ci = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text())
    application_worker = compose["services"]["worker"]
    worker = compose["services"]["infrastructure-worker"]
    scheduler = compose["services"]["infrastructure-scheduler"]

    assert application_worker["build"]["target"] == "worker-runtime"
    assert application_worker["build"]["dockerfile"] == "Dockerfile"
    assert worker["build"]["target"] == "infrastructure-runtime"
    assert worker["build"]["dockerfile"] == "Dockerfile"
    assert "INFRASTRUCTURE_WORKER_IMAGE" in worker["image"]
    assert scheduler["image"].startswith("${WORKER_IMAGE")
    api_and_worker, infrastructure_stage = dockerfile.split(
        "FROM python-base AS infrastructure-runtime", 1
    )
    api_runtime, worker_stage = api_and_worker.split("FROM python-base AS worker-runtime", 1)
    api_runtime = api_runtime.split("FROM python-base AS api-runtime", 1)[1]
    for ordinary_runtime in (api_runtime, worker_stage):
        assert "ansible" not in ordinary_runtime.lower()
        assert "terraform" not in ordinary_runtime.lower()
        assert "openssh-client" not in ordinary_runtime
    assert "--extra customer-infrastructure" in dockerfile
    assert "openssh-client" in infrastructure_stage
    assert "terraform_1.10.5" in infrastructure_stage
    assert "ANSIBLE_LOCAL_TEMP=/tmp/ansible/local" in dockerfile
    assert "FROM openpolicyagent/opa:1.0.1-static AS opa-runtime" in dockerfile
    assert "--extra customer-infrastructure" in ci["jobs"]["backend"]["steps"][2]["run"]
    syntax_check = next(
        step
        for step in ci["jobs"]["backend"]["steps"]
        if step.get("name") == "Validate customer VPS Ansible playbook syntax"
    )
    assert "ansible-playbook --syntax-check" in syntax_check["run"]
    assert (
        "src/worker/templates/ansible/customer-vps/1.0.0/configure_docker.yml"
        in syntax_check["run"]
    )


def test_migration_service_has_no_legacy_organization_backfill_settings() -> None:
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text())
    migrate_environment = compose["services"]["migrate"]["environment"]

    assert "DATABASE_URL" in migrate_environment
    assert not any(name.startswith("LEGACY_ORGANIZATION_") for name in migrate_environment)


def test_local_compose_is_local_only_and_scopes_runtime_configuration() -> None:
    compose = yaml.safe_load((ROOT / "compose.yaml").read_text())
    services = compose["services"]
    assert set(services) == {
        "api",
        "worker",
        "scheduler",
        "outbox-relay",
        "infrastructure-worker",
        "infrastructure-scheduler",
        "migrate",
        "opa",
        "postgres",
        "redis",
    }
    assert compose["name"] == "devops-hub"
    assert set(compose["volumes"]) == {"control_plane_data", "task_queue_data"}
    assert services["postgres"]["volumes"] == ["control_plane_data:/var/lib/postgresql/data"]
    assert services["redis"]["volumes"] == ["task_queue_data:/data"]
    assert services["infrastructure-worker"]["profiles"] == ["infrastructure"]
    assert services["infrastructure-scheduler"]["profiles"] == ["infrastructure"]
    assert services["migrate"]["restart"] == "no"
    assert services["migrate"]["image"].startswith("${API_IMAGE")
    assert services["api"]["image"].startswith("${API_IMAGE")
    assert services["worker"]["image"].startswith("${WORKER_IMAGE")
    assert services["scheduler"]["image"].startswith("${WORKER_IMAGE")
    assert services["outbox-relay"]["image"].startswith("${WORKER_IMAGE")
    assert services["infrastructure-scheduler"]["image"].startswith("${WORKER_IMAGE")
    assert "INFRASTRUCTURE_WORKER_IMAGE" in services["infrastructure-worker"]["image"]
    assert "OPA_IMAGE" in services["opa"]["image"]
    assert services["worker"]["volumes"] == ["/var/run/docker.sock:/var/run/docker.sock"]
    assert services["worker"]["group_add"] == ["${DOCKER_SOCKET_GID:-0}"]
    assert "volumes" not in services["api"]
    assert "volumes" not in services["infrastructure-worker"]
    assert all(
        "profiles" not in service
        for name, service in services.items()
        if not name.startswith("infrastructure-")
    )
    assert all("network_mode" not in service for service in services.values())
    assert all("env_file" not in service for service in services.values())

    api_environment = services["api"]["environment"]
    worker_environment = services["worker"]["environment"]
    infrastructure_environment = services["infrastructure-worker"]["environment"]
    relay_environment = services["outbox-relay"]["environment"]
    for service_name in ("scheduler", "infrastructure-scheduler"):
        scheduler_environment = services[service_name]["environment"]
        assert not any(
            name.startswith(("BACKEND_", "AWS_", "API_")) for name in scheduler_environment
        )
        assert "volumes" not in services[service_name]
    assert "BACKEND_GITHUB_CLIENT_SECRET" in api_environment
    assert "BACKEND_GITHUB_WEBHOOK_SECRET" in api_environment
    assert "BACKEND_TOKEN_PEPPER" in api_environment
    assert "BACKEND_CUSTOMER_SERVER_EXECUTION_ENABLED" in api_environment
    assert "BACKEND_AWS_CONNECTION_ACCESS_KEY_ID" in api_environment
    assert "BACKEND_AWS_CONNECTION_SECRET_ACCESS_KEY" in api_environment
    assert "AWS_ACCESS_KEY_ID" not in api_environment
    assert "AWS_SECRET_ACCESS_KEY" not in api_environment
    assert "BACKEND_GITHUB_CLIENT_SECRET" not in worker_environment
    assert "BACKEND_GITHUB_WEBHOOK_SECRET" not in worker_environment
    assert "BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY" not in worker_environment
    assert "BACKEND_CUSTOMER_SERVER_EXECUTION_ENABLED" not in worker_environment
    assert "BACKEND_BUILD_REGISTRY_PASSWORD" in worker_environment
    assert "AWS_SECRET_ACCESS_KEY" in worker_environment
    assert "TASKIQ_RECOVERY_REARM_SECONDS" in worker_environment
    assert "TASKIQ_OUTBOX_POLL_INTERVAL_SECONDS" in relay_environment
    assert "TASKIQ_RECOVERY_REARM_SECONDS" not in relay_environment
    assert not any(name.startswith(("BACKEND_", "AWS_", "API_")) for name in relay_environment)
    assert set(infrastructure_environment) == {
        "DATABASE_URL",
        "DATABASE_CONNECT_TIMEOUT",
        "DATABASE_POOL_SIZE",
        "DATABASE_MAX_OVERFLOW",
        "DATABASE_POOL_TIMEOUT",
        "DATABASE_POOL_RECYCLE_SECONDS",
        "TASKIQ_REDIS_URL",
        "TASKIQ_QUEUE_NAME",
        "TASKIQ_CONSUMER_GROUP",
        "TASKIQ_MAX_CONNECTIONS",
        "TASKIQ_STREAM_MAX_LENGTH",
        "TASKIQ_IDLE_TIMEOUT_MS",
        "TASKIQ_RECLAIM_LOCK_TIMEOUT_SECONDS",
        "TASKIQ_RETRY_COUNT",
        "TASKIQ_RETRY_DELAY_SECONDS",
        "TASKIQ_RETRY_MAX_DELAY_SECONDS",
        "BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY",
        "BACKEND_CUSTOMER_SERVER_CREDENTIAL_KEY_ID",
        "BACKEND_CUSTOMER_SERVER_EXECUTION_ENABLED",
        "BACKEND_TERRAFORM_EXECUTION_ENABLED",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "AWS_REGION",
        "AWS_DEFAULT_REGION",
    }
    assert not any(key.startswith(("BACKEND_", "API_", "AWS_")) for key in relay_environment)
    assert "TASKIQ_OUTBOX_POLL_INTERVAL_SECONDS" in relay_environment
