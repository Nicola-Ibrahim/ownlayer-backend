"""Exercise Bash routing and cache boundaries with an isolated mocked Docker CLI."""

import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1]


class DeveloperCommandTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "tmp").mkdir()
        for name in ("scripts/shell", "bin"):
            (self.root / name).mkdir(parents=True)
        shutil.copy(SOURCE / "dev.sh", self.root / "scripts/dev.sh")
        shutil.copy(SOURCE.parent / "compose.yaml", self.root / "compose.yaml")
        for name in (
            "menu.sh",
            "docker.sh",
            "cleanup.sh",
            "database.sh",
        ):
            source = SOURCE / "shell" / name
            if source.exists():
                shutil.copy(source, self.root / "scripts/shell" / name)
        self.log = self.root / "docker.calls"
        self.command_log = self.root / "commands.calls"
        mock = self.root / "bin/docker"
        mock.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$*" >> "$DOCKER_TEST_LOG"\n'
            'if [ "$1" = compose ]; then printf "local-images:%s:%s:%s\\n" '
            '"$API_IMAGE" "$WORKER_IMAGE" "$OPA_IMAGE" '
            '>> "$DOCKER_TEST_LOG"; fi\n'
            'if [ "$1" = info ]; then exit "${DOCKER_TEST_INFO:-0}"; fi\n'
            'if [ "$1" = volume ]; then exit 0; fi\n'
            'if [ "$1" = ps ]; then printf "test-container\\n"; exit 0; fi\n'
            'if [ "$1" = network ] && [ "$2" = ls ]; then printf "test-network\\n"; exit 0; fi\n'
            'case " $* " in *" config --format json "*) '
            'printf \'{"services":{"api":{"image":"ownlayer/api:local"},'
            '"worker":{"image":"ownlayer/worker:local"},'
            '"opa":{"image":"ownlayer/opa:local"}}}\\n\';; esac\n'
            "exit 0\n"
        )
        mock.chmod(0o755)
        doppler = self.root / "bin/doppler"
        doppler.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$*" >> "$DOPPLER_TEST_LOG"\n'
            'if [ "$1" = configure ]; then\n'
            '  [ "${DOPPLER_TEST_AUTH:-0}" = 0 ] || exit "$DOPPLER_TEST_AUTH"\n'
            '  case "$3" in\n'
            '    token) printf "mock-token\\n" ;;\n'
            '    project) printf "%s\\n" "${DOPPLER_TEST_PROJECT:-developers-hub}" ;;\n'
            '    config) printf "%s\\n" "${DOPPLER_TEST_CONFIG:-dev}" ;;\n'
            "  esac\n"
            "  exit 0\n"
            "fi\n"
            'if [ "$1" = me ]; then exit "${DOPPLER_TEST_AUTH:-0}"; fi\n'
            'if [ "$1" = run ]; then\n'
            '  printf "COMPOSE_DISABLE_ENV_FILE=%s\\n" "$COMPOSE_DISABLE_ENV_FILE" '
            '>> "$DOPPLER_TEST_LOG"\n'
            '  [ "${DOPPLER_TEST_RUN_EXIT:-0}" = 0 ] || exit "$DOPPLER_TEST_RUN_EXIT"\n'
            '  sleep "${DOPPLER_TEST_RUN_DELAY:-0}"\n'
            '  while [ "$#" -gt 0 ] && [ "$1" != -- ]; do shift; done\n'
            '  [ "$#" -gt 0 ] && shift\n'
            '  server_enabled="${DOPPLER_TEST_CUSTOMER_SERVER_ENABLED:-false}"\n'
            '  terraform_enabled="${DOPPLER_TEST_TERRAFORM_ENABLED:-false}"\n'
            '  local_enabled="${DOPPLER_TEST_LOCAL_PROVIDER_ENABLED:-false}"\n'
            '  case "${DOPPLER_TOKEN:-}" in\n'
            "    api-test-token) "
            'server_enabled="${DOPPLER_TEST_API_SERVER_ENABLED:-$server_enabled}"; '
            'terraform_enabled="${DOPPLER_TEST_API_TERRAFORM_ENABLED:-$terraform_enabled}"; '
            'local_enabled="${DOPPLER_TEST_API_LOCAL_ENABLED:-$local_enabled}" ;;\n'
            '    worker-test-token) server_enabled="${DOPPLER_TEST_APP_SERVER_ENABLED:-false}"; '
            'terraform_enabled="${DOPPLER_TEST_APP_TERRAFORM_ENABLED:-false}"; '
            'local_enabled="${DOPPLER_TEST_APP_LOCAL_ENABLED:-$local_enabled}" ;;\n'
            "    provisioning-test-token) "
            'server_enabled="${DOPPLER_TEST_PROVISIONING_SERVER_ENABLED:-$server_enabled}"; '
            'terraform_enabled="${DOPPLER_TEST_PROVISIONING_TERRAFORM_ENABLED:-'
            '$terraform_enabled}" ;;\n'
            "  esac\n"
            '  BACKEND_CUSTOMER_SERVER_EXECUTION_ENABLED="$server_enabled" '
            'BACKEND_TERRAFORM_EXECUTION_ENABLED="$terraform_enabled" '
            'BACKEND_LOCAL_PROVIDER_ENABLED="$local_enabled" '
            "DOPPLER_API_SERVICE_TOKEN=api-test-token "
            "DOPPLER_DATABASE_SERVICE_TOKEN=database-test-token "
            "DOPPLER_APPLICATION_WORKER_SERVICE_TOKEN=worker-test-token "
            "DOPPLER_RELAY_SERVICE_TOKEN=relay-test-token "
            "DOPPLER_SCHEDULER_SERVICE_TOKEN=scheduler-test-token "
            "DOPPLER_PROVISIONING_WORKER_SERVICE_TOKEN=provisioning-test-token "
            "DOPPLER_PROVISIONING_SCHEDULER_SERVICE_TOKEN=provisioning-scheduler-test-token "
            "POSTGRES_DB=platform POSTGRES_USER=platform POSTGRES_PASSWORD=postgres-test-password "
            "API_PORT=8000 POSTGRES_IMAGE=postgres:16.6 REDIS_IMAGE=redis:7.4-alpine "
            'API_FRONTEND_ORIGIN="${DOPPLER_TEST_FRONTEND_ORIGIN:-https://frontend.test}" '
            'BACKEND_GITHUB_APP_ID="${DOPPLER_TEST_GITHUB_APP_ID:-test-github-app}" '
            'exec env -u "${DOPPLER_TEST_MISSING_ROLE_TOKEN:-__none__}" "$@"\n'
            "fi\n"
            'if [ "$1" = login ]; then exit "${DOPPLER_TEST_LOGIN:-0}"; fi\n'
            "exit 0\n"
        )
        doppler.chmod(0o755)
        for name in ("uv", "npm", "python3"):
            command = self.root / "bin" / name
            if name == "python3":
                command.write_text(
                    '#!/bin/sh\nprintf "python3 %s\\n" "$*" >> "$COMMAND_TEST_LOG"\n'
                    'exit "${PYTHON_TEST_EXIT:-0}"\n'
                )
            else:
                command.write_text(
                    f'#!/bin/sh\nprintf "{name} %s\\n" "$*" >> "$COMMAND_TEST_LOG"\n'
                    f'exit "${{{name.upper()}_TEST_EXIT:-0}}"\n'
                )
            command.chmod(0o755)
        db_menu = self.root / "scripts/db.sh"
        db_menu.write_text('#!/bin/sh\nprintf "db %s\\n" "$*" >> "$COMMAND_TEST_LOG"\n')
        self.env = dict(
            os.environ,
            PATH=str(self.root / "bin") + os.pathsep + os.environ["PATH"],
            DOCKER_TEST_LOG=str(self.log),
            COMMAND_TEST_LOG=str(self.command_log),
            DOPPLER_TEST_LOG=str(self.root / "doppler.calls"),
            TMPDIR=str(self.root / "tmp"),
            DOCKER_HOST="unix:///tmp/mock-docker.sock",
            DOCKER_CONTEXT="",
        )

    def run_command(self, *args, **environment):
        return subprocess.run(
            ["bash", str(self.root / "scripts/dev.sh"), *args],
            check=False,
            cwd="/",
            env=dict(self.env, **environment),
            text=True,
            capture_output=True,
        )

    def assert_compose_not_started(self):
        calls = self.log.read_text().splitlines() if self.log.exists() else []
        self.assertFalse(any(call.startswith("compose ") for call in calls))

    def test_help_and_invalid_options_have_no_docker_or_env_effects(self):
        self.assertEqual(self.run_command("help").returncode, 0)
        self.assertEqual(self.run_command("up", "--unknown").returncode, 2)
        self.assertEqual(self.run_command("backend").returncode, 2)
        self.assertFalse(self.log.exists())
        self.assertFalse((self.root / ".env").exists())

    def test_unreachable_daemon_does_not_generate_credentials(self):
        self.assertNotEqual(self.run_command("up", DOCKER_TEST_INFO="1").returncode, 0)
        self.assertFalse((self.root / ".env").exists())

    def test_remote_daemon_is_refused_for_start_and_stop(self):
        for action in ("up", "down", "status"):
            self.assertNotEqual(
                self.run_command(action, DOCKER_HOST="tcp://remote.invalid:2375").returncode,
                0,
            )
        self.assertFalse(self.log.exists())
        self.assertFalse((self.root / ".env").exists())

    def test_start_uses_one_explicit_authenticated_doppler_configuration(self):
        result = self.run_command("up")
        self.assertEqual(result.returncode, 0, result.stderr)
        doppler_calls = (self.root / "doppler.calls").read_text().splitlines()
        run_calls = [
            call for call in doppler_calls if "--project developers-hub --config dev" in call
        ]
        self.assertEqual(len(run_calls), 1)
        self.assertIn("--project developers-hub --config dev --no-fallback --", run_calls[0])

    def test_concurrent_compose_start_is_rejected_before_container_creation(self):
        first = subprocess.Popen(
            ["bash", str(self.root / "scripts/dev.sh"), "up"],
            cwd="/",
            env=dict(self.env, DOPPLER_TEST_RUN_DELAY="1"),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        lock_dir = self.root / "tmp/ownlayer-compose-up-devops-hub.lock"
        deadline = time.monotonic() + 2
        while not lock_dir.is_symlink() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(lock_dir.is_symlink())
        concurrent = self.run_command("up")
        self.assertNotEqual(concurrent.returncode, 0)
        self.assertIn("Another `scripts/dev.sh up` is already starting", concurrent.stderr)
        stdout, stderr = first.communicate(timeout=5)
        self.assertEqual(first.returncode, 0, stdout + stderr)
        self.assertFalse(lock_dir.exists())

    def test_independent_compose_projects_have_independent_start_locks(self):
        first = subprocess.Popen(
            ["bash", str(self.root / "scripts/dev.sh"), "up"],
            cwd="/",
            env=dict(self.env, DOPPLER_TEST_RUN_DELAY="1", DEVOPS_HUB_PROJECT="project-one"),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        first_lock = self.root / "tmp/ownlayer-compose-up-project-one.lock"
        deadline = time.monotonic() + 2
        while not first_lock.is_symlink() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(first_lock.is_symlink())
        second = self.run_command("up", DEVOPS_HUB_PROJECT="project-two")
        self.assertEqual(second.returncode, 0, second.stderr)
        stdout, stderr = first.communicate(timeout=5)
        self.assertEqual(first.returncode, 0, stdout + stderr)
        self.assertFalse(first_lock.exists())

    def test_new_start_clears_an_interrupted_process_lock(self):
        lock = self.root / "tmp/ownlayer-compose-up-devops-hub.lock"
        lock.symlink_to("99999999:interrupted-process")
        result = self.run_command("up")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(lock.exists())

    def test_doppler_container_entrypoint_handles_direct_and_scoped_runtime_configuration(self):
        entrypoint = SOURCE / "docker" / "doppler-entrypoint.sh"
        command = [
            "sh",
            str(entrypoint),
            "sh",
            "-c",
            '[ -z "${DOPPLER_TOKEN:-}" ] && [ -z "${DOPPLER_RUNTIME:-}" ] '
            '&& [ "$API_FRONTEND_ORIGIN" = "https://frontend.test" ] '
            '&& [ "$BACKEND_GITHUB_APP_ID" = "test-github-app" ] '
            '&& [ "$BACKEND_TERRAFORM_EXECUTION_ENABLED" = "true" ]',
        ]
        direct = subprocess.run(
            command,
            env=dict(
                self.env,
                DOPPLER_TOKEN="direct-mode-token-is-removed",
                API_FRONTEND_ORIGIN="https://frontend.test",
                BACKEND_GITHUB_APP_ID="test-github-app",
                BACKEND_TERRAFORM_EXECUTION_ENABLED="true",
            ),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(direct.returncode, 0, direct.stderr)

        doppler = subprocess.run(
            command,
            env=dict(
                self.env,
                DOPPLER_TOKEN="scoped-test-token",
                DOPPLER_RUNTIME="local",
                DOPPLER_TEST_FRONTEND_ORIGIN="https://frontend.test",
                DOPPLER_TEST_GITHUB_APP_ID="test-github-app",
                DOPPLER_TEST_TERRAFORM_ENABLED="true",
            ),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(doppler.returncode, 0, doppler.stderr)
        self.assertNotIn("scoped-test-token", doppler.stdout + doppler.stderr)
        self.assertIn("run --no-fallback --", (self.root / "doppler.calls").read_text())
        self.assertNotIn("--only-secrets", (self.root / "doppler.calls").read_text())
        self.assertNotIn("direct-mode-token-is-removed", direct.stdout + direct.stderr)

    def test_doppler_runtime_failure_is_nonzero_and_does_not_log_service_tokens(self):
        entrypoint = SOURCE / "docker" / "doppler-entrypoint.sh"
        result = subprocess.run(
            ["sh", str(entrypoint), "sh", "-c", "exit 0"],
            env=dict(
                self.env,
                DOPPLER_TOKEN="scoped-test-token",
                DOPPLER_RUNTIME="local",
                DOPPLER_TEST_RUN_EXIT="19",
            ),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 19)
        self.assertNotIn("scoped-test-token", result.stdout + result.stderr)

    def test_doppler_entrypoint_fails_clearly_without_a_local_service_token(self):
        entrypoint = SOURCE / "docker" / "doppler-entrypoint.sh"
        result = subprocess.run(
            ["sh", str(entrypoint), "sh", "-c", "exit 0"],
            env=dict(self.env, DOPPLER_RUNTIME="local", DOPPLER_TOKEN=""),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("requires a role-scoped service token", result.stderr)

    def test_up_and_down_run_full_platform_and_preserve_volumes(self):
        result = self.run_command("up")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.log.read_text()
        self.assertIn(
            "--project-name devops-hub up --build",
            calls,
        )
        self.assertIn(
            "local-images:ownlayer/api:local:ownlayer/worker:local:ownlayer/opa:local",
            calls,
        )
        self.assertIn("--env-file /dev/null", calls)
        self.assertNotIn("build --tag", calls)
        doppler_calls = (self.root / "doppler.calls").read_text()
        self.assertIn("--no-fallback --", doppler_calls)
        self.assertIn(
            "run --project developers-hub --config dev --no-fallback -- bash ",
            doppler_calls,
        )
        self.assertNotIn("--only-secrets", doppler_calls)
        self.assertIn("COMPOSE_DISABLE_ENV_FILE=true", doppler_calls)
        self.assertEqual(self.run_command("down").returncode, 0)
        self.assertIn(
            "label=com.docker.compose.project=devops-hub",
            self.log.read_text(),
        )
        self.assertIn("stop --time 60 test-container", self.log.read_text())
        self.assertIn("rm test-container", self.log.read_text())
        self.assertIn("network rm test-network", self.log.read_text())
        self.assertNotIn("--volumes", self.log.read_text())

    def test_up_fails_before_docker_when_a_required_role_token_is_missing(self):
        result = self.run_command("up", DOPPLER_TEST_MISSING_ROLE_TOKEN="DOPPLER_API_SERVICE_TOKEN")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DOPPLER_API_SERVICE_TOKEN", result.stderr)
        self.assert_compose_not_started()

    def test_infrastructure_profile_requires_its_scoped_worker_tokens(self):
        result = self.run_command(
            "up",
            "--infrastructure",
            DOPPLER_TEST_MISSING_ROLE_TOKEN="DOPPLER_PROVISIONING_WORKER_SERVICE_TOKEN",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DOPPLER_PROVISIONING_WORKER_SERVICE_TOKEN", result.stderr)
        self.assert_compose_not_started()

    def test_api_feature_flags_must_match_their_scoped_runtime_configuration(self):
        result = self.run_command("up", DOPPLER_TEST_API_SERVER_ENABLED="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("differs between the host and API Doppler configurations", result.stderr)
        self.assert_compose_not_started()

    def test_application_worker_capability_must_match_the_api(self):
        result = self.run_command(
            "up",
            "--local-docker",
            DOPPLER_TEST_LOCAL_PROVIDER_ENABLED="true",
            DOPPLER_TEST_APP_LOCAL_ENABLED="false",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("differs between the host and application worker", result.stderr)
        self.assert_compose_not_started()

    def test_provisioning_worker_capabilities_must_match_the_api(self):
        result = self.run_command(
            "up",
            "--infrastructure",
            DOPPLER_TEST_CUSTOMER_SERVER_ENABLED="true",
            DOPPLER_TEST_PROVISIONING_SERVER_ENABLED="false",
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("differs between the host and provisioning worker", result.stderr)
        self.assert_compose_not_started()

    def test_status_remains_available_when_doppler_is_unavailable(self):
        (self.root / "bin/doppler").rename(self.root / "bin/doppler.disabled")
        result = self.run_command(
            "status", DOPPLER_TEST_MISSING_ROLE_TOKEN="DOPPLER_API_SERVICE_TOKEN"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "label=com.docker.compose.project=devops-hub",
            self.log.read_text(),
        )
        self.assertIn("test-container", result.stdout)

    def test_logs_and_shutdown_remain_available_when_doppler_is_unavailable(self):
        (self.root / "bin/doppler").rename(self.root / "bin/doppler.disabled")
        self.assertEqual(self.run_command("logs", "api").returncode, 0)
        self.assertIn("logs --follow test-container", self.log.read_text())
        self.assertEqual(self.run_command("down").returncode, 0)

    def test_no_build_preserves_explicit_immutable_image_references(self):
        result = self.run_command(
            "up",
            "--no-build",
            API_IMAGE="ghcr.io/acme/ownlayer-api@sha256:api-digest",
            WORKER_IMAGE="ghcr.io/acme/ownlayer-worker@sha256:worker-digest",
            OPA_IMAGE="ghcr.io/acme/ownlayer-opa@sha256:opa-digest",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.log.read_text()
        self.assertIn("--project-name devops-hub up --no-build", calls)
        self.assertIn(
            "local-images:ghcr.io/acme/ownlayer-api@sha256:api-digest:"
            "ghcr.io/acme/ownlayer-worker@sha256:worker-digest:"
            "ghcr.io/acme/ownlayer-opa@sha256:opa-digest",
            calls,
        )

    def test_no_build_is_supported_with_the_local_docker_profile(self):
        result = self.run_command(
            "up",
            "--local-docker",
            "--no-build",
            DOPPLER_TEST_LOCAL_PROVIDER_ENABLED="true",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "--profile local-docker up --no-build --scale worker=0",
            self.log.read_text(),
        )

    def test_removed_worker_flags_are_rejected_before_docker_or_env(self):
        for args in (("up", "--resources"), ("up", "--application-delivery")):
            self.assertEqual(self.run_command(*args).returncode, 2)
        self.assertFalse(self.log.exists())
        self.assertFalse((self.root / ".env").exists())

    def test_api_and_worker_images_use_non_root_users_and_package_taskiq_entrypoints(self):
        api_dockerfile = (SOURCE.parent / "src/api/Dockerfile").read_text()
        worker_dockerfile = (SOURCE.parent / "src/worker/Dockerfile").read_text()
        opa_dockerfile = (SOURCE.parent / "policies/Dockerfile").read_text()
        worker_start = (SOURCE.parent / "scripts/docker/worker-start.sh").read_text()
        package_config = (SOURCE.parent / "pyproject.toml").read_text()
        self.assertIn("USER 10001:10001", api_dockerfile)
        self.assertIn("USER 10001:10001", worker_dockerfile)
        self.assertIn('CMD ["fastapi", "run", "--entrypoint", "api.asgi:app"]', api_dockerfile)
        self.assertIn('CMD ["/usr/local/bin/ownlayer-worker-start"]', worker_dockerfile)
        self.assertIn("FROM openpolicyagent/opa:1.0.1-static@sha256:", opa_dockerfile)
        self.assertIn("FROM python:3.12-slim@sha256:", api_dockerfile + worker_dockerfile)
        self.assertIn("FROM ghcr.io/astral-sh/uv:0.8.6@sha256:", api_dockerfile + worker_dockerfile)
        self.assertIn("FROM dopplerhq/cli:3.77.1@sha256:", api_dockerfile + worker_dockerfile)
        self.assertNotIn("RUN chmod 0755 /usr/local/bin/doppler", api_dockerfile)
        self.assertIn("COPY --chmod=0755 --from=doppler", api_dockerfile)
        self.assertIn("max_async_tasks=10", worker_start)
        self.assertIn("max_async_tasks=2", worker_start)
        self.assertIn("--max-prefetch 0", worker_start)
        self.assertIn("--ack-type when_saved", worker_start)
        self.assertIn("--wait-tasks-timeout 60", worker_start)
        compose = (SOURCE.parent / "compose.yaml").read_text()
        self.assertIn("WORKER_ROLE: application", compose)
        token_names = (
            "DOPPLER_API_SERVICE_TOKEN",
            "DOPPLER_DATABASE_SERVICE_TOKEN",
            "DOPPLER_APPLICATION_WORKER_SERVICE_TOKEN",
            "DOPPLER_RELAY_SERVICE_TOKEN",
            "DOPPLER_SCHEDULER_SERVICE_TOKEN",
            "DOPPLER_PROVISIONING_WORKER_SERVICE_TOKEN",
            "DOPPLER_PROVISIONING_SCHEDULER_SERVICE_TOKEN",
        )
        for token_name in token_names:
            self.assertIn(token_name, compose)
        self.assertNotIn("DOPPLER_SCOPE", compose)
        self.assertNotIn("DOPPLER_PROJECT:", compose)
        self.assertNotIn("DOPPLER_CONFIG:", compose)
        self.assertNotIn('user: "0:0"', compose)
        self.assertNotIn("cap_add:", compose)
        self.assertNotIn("SETUID", compose)
        entrypoint = (SOURCE / "docker" / "doppler-entrypoint.sh").read_text()
        self.assertIn("doppler run --no-fallback", entrypoint)
        self.assertNotIn("--only-secrets", entrypoint)
        self.assertNotIn("setpriv", entrypoint)
        self.assertNotIn("worker.infrastructure_runtime", compose)
        self.assertIn("local-docker-worker", compose)
        self.assertEqual(compose.count("command: *scheduler-command"), 2)
        self.assertIn('  - "1"', compose)
        worker_service = compose.split("\n  worker:\n", 1)[1].split("\n  local-docker-worker:", 1)[
            0
        ]
        self.assertNotIn("/var/run/docker.sock", worker_service)
        self.assertNotIn("terraform", api_dockerfile.lower())
        self.assertNotIn("ansible-core", api_dockerfile.lower())
        self.assertNotIn("openssh-client", api_dockerfile)
        self.assertNotIn("process-healthcheck.py", api_dockerfile)
        self.assertIn("openssh-client", worker_dockerfile)
        self.assertNotIn("unzip", worker_dockerfile)
        self.assertNotIn("util-linux", worker_dockerfile)
        self.assertNotIn("alembic.ini", worker_dockerfile)
        self.assertNotIn("COPY migrations", worker_dockerfile)
        self.assertIn("--no-editable", api_dockerfile)
        self.assertIn("--no-editable", worker_dockerfile)
        self.assertIn('"src/worker"', package_config)

    def test_infrastructure_execution_is_an_optional_compose_profile(self):
        result = self.run_command("up", "--infrastructure")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.log.read_text()
        self.assertIn("--profile infrastructure up --build", calls)

    def test_local_docker_execution_is_isolated_and_requires_explicit_selection(self):
        result = self.run_command("up", DOPPLER_TEST_LOCAL_PROVIDER_ENABLED="true")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("up --local-docker", result.stderr)
        self.assert_compose_not_started()

        result = self.run_command(
            "up", "--local-docker", DOPPLER_TEST_LOCAL_PROVIDER_ENABLED="true"
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.log.read_text()
        self.assertIn("--profile local-docker up --build --scale worker=0", calls)

        self.log.unlink()
        result = self.run_command("up", "--local-docker")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("BACKEND_LOCAL_PROVIDER_ENABLED=true", result.stderr)
        self.assert_compose_not_started()

    def test_enabled_infrastructure_capabilities_require_the_infrastructure_profile(self):
        for setting in (
            {"DOPPLER_TEST_CUSTOMER_SERVER_ENABLED": "true"},
            {"DOPPLER_TEST_TERRAFORM_ENABLED": "true"},
            {"DOPPLER_TEST_CUSTOMER_SERVER_ENABLED": "TRUE"},
            {"DOPPLER_TEST_TERRAFORM_ENABLED": "1"},
            {"DOPPLER_TEST_TERRAFORM_ENABLED": "yes"},
            {"DOPPLER_TEST_CUSTOMER_SERVER_ENABLED": "on"},
        ):
            self.log.unlink(missing_ok=True)
            result = self.run_command("up", **setting)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("up --infrastructure", result.stderr)
            self.assert_compose_not_started()

            result = self.run_command("up", "--infrastructure", **setting)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("--profile infrastructure up --build", self.log.read_text())

    def test_clean_is_preview_first_and_refuses_symlink(self):
        cache = self.root / ".pytest_cache"
        cache.mkdir()
        sentinel = cache / "sentinel"
        sentinel.write_text("cache")
        self.assertEqual(self.run_command("clean").returncode, 0)
        self.assertTrue(sentinel.exists())
        self.assertEqual(self.run_command("clean", "--apply").returncode, 0)
        self.assertFalse(cache.exists())
        outside = self.root / "outside"
        outside.mkdir()
        cache.symlink_to(outside, target_is_directory=True)
        self.assertNotEqual(self.run_command("clean", "--apply").returncode, 0)
        self.assertTrue(outside.is_dir())
        self.assertEqual(self.run_command("logs", "arbitrary").returncode, 2)
        for service in ("resource-worker", "application-worker"):
            self.assertEqual(self.run_command("logs", service).returncode, 2)

    def test_no_arguments_is_help_without_tty(self):
        result = self.run_command()
        self.assertEqual(result.returncode, 0)
        self.assertIn("Usage:", result.stdout)
        self.assertFalse(self.command_log.exists())

    def test_menu_retries_invalid_then_returns_on_back_and_eof_quits(self):
        result = subprocess.run(
            ["bash", str(self.root / "scripts/dev.sh"), "menu"],
            cwd="/",
            env=self.env,
            input="99\nb\n",
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Invalid choice", result.stderr)
        result = subprocess.run(
            ["bash", str(self.root / "scripts/dev.sh"), "menu"],
            cwd="/",
            env=self.env,
            input="",
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0)

    def test_menu_routes_database_to_compose_migration_commands(self):
        result = subprocess.run(
            ["bash", str(self.root / "scripts/dev.sh"), "menu"],
            cwd="/",
            env=self.env,
            input="2\n3\nb\nq\n",
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("alembic history --verbose", self.log.read_text())
        self.assertFalse(self.command_log.exists())

    def test_integrated_database_quit_exits_dev_but_back_returns(self):
        for data in ("2\nq\n", "2\n8\nq\n"):
            result = subprocess.run(
                ["bash", str(self.root / "scripts/dev.sh"), "menu"],
                input=data,
                text=True,
                capture_output=True,
                env=self.env,
                check=False,
                timeout=5,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr.count("OWNLAYER | Developer workspace"), 1)
            self.assertFalse(self.log.exists())
        result = subprocess.run(
            ["bash", str(self.root / "scripts/dev.sh"), "menu"],
            input="2\nb\nq\n",
            text=True,
            capture_output=True,
            env=self.env,
            check=False,
            timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr.count("OWNLAYER | Developer workspace"), 2)

    def test_docker_menu_starts_full_platform_and_returns_with_back(self):
        result = subprocess.run(
            ["bash", str(self.root / "scripts/dev.sh"), "menu"],
            cwd="/",
            env=self.env,
            input="1\n1\nb\nb\n",
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(
            "--file "
            + str(self.root / "compose.yaml")
            + " --project-directory "
            + str(self.root)
            + " --project-name devops-hub up --build",
            self.log.read_text(),
            (self.command_log.read_text() if self.command_log.exists() else "") + result.stderr,
        )
        self.assertIn("up --build", self.log.read_text())
        self.assertNotIn("profile", result.stderr.lower())
        self.assertNotIn("worker startup", result.stdout.lower())

    def test_interactive_start_and_nested_quit_exits(self):
        result = subprocess.run(
            ["bash", str(self.root / "scripts/dev.sh"), "menu"],
            cwd="/",
            env=self.env,
            input="1\n1\nb\nb\n",
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("up --build", self.log.read_text())
        self.log.unlink()
        result = subprocess.run(
            ["bash", str(self.root / "scripts/dev.sh"), "menu"],
            cwd="/",
            env=self.env,
            input="1\nq\n",
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main()
