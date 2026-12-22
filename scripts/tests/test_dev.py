"""Exercise Bash routing and cache boundaries with an isolated mocked Docker CLI."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1]


class DeveloperCommandTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in ("scripts/shell", "bin"):
            (self.root / name).mkdir(parents=True)
        shutil.copy(SOURCE / "dev.sh", self.root / "scripts/dev.sh")
        shutil.copy(SOURCE.parent / "compose.yaml", self.root / "compose.yaml")
        for name in (
            "menu.sh",
            "docker.sh",
            "cleanup.sh",
            "dev-docker.sh",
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
            '"$API_IMAGE" "$WORKER_IMAGE" "$INFRASTRUCTURE_WORKER_IMAGE" '
            '>> "$DOCKER_TEST_LOG"; fi\n'
            'if [ "$1" = info ]; then exit "${DOCKER_TEST_INFO:-0}"; fi\n'
            'if [ "$1" = volume ]; then exit 0; fi\n'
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
            '  while [ "$#" -gt 0 ] && [ "$1" != -- ]; do shift; done\n'
            '  [ "$#" -gt 0 ] && shift\n'
            "  BACKEND_CUSTOMER_SERVER_EXECUTION_ENABLED="
            '"${DOPPLER_TEST_CUSTOMER_SERVER_ENABLED:-false}" '
            'BACKEND_TERRAFORM_EXECUTION_ENABLED="${DOPPLER_TEST_TERRAFORM_ENABLED:-false}" '
            'exec "$@"\n'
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

    def test_wrong_doppler_project_is_rejected_before_compose(self):
        result = self.run_command("up", DOPPLER_TEST_PROJECT="another-project")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must use Doppler project `developers-hub`", result.stderr)
        self.assertFalse(self.log.exists())

    def test_up_and_down_run_full_platform_and_preserve_volumes(self):
        result = self.run_command("up")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.log.read_text()
        self.assertIn(
            "--project-name devops-hub up --build",
            calls,
        )
        self.assertIn(
            "local-images:ownlayer/api:local:ownlayer/worker:local:"
            "ownlayer/infrastructure-worker:local",
            calls,
        )
        self.assertIn("--env-file /dev/null", calls)
        self.assertNotIn("build --tag", calls)
        doppler_calls = (self.root / "doppler.calls").read_text()
        self.assertIn("run --config dev --preserve-env=false --", doppler_calls)
        self.assertIn("COMPOSE_DISABLE_ENV_FILE=true", doppler_calls)
        self.assertEqual(self.run_command("down").returncode, 0)
        self.assertIn(
            "--project-name devops-hub --profile infrastructure down --remove-orphans",
            self.log.read_text(),
        )
        self.assertNotIn("--volumes", self.log.read_text())

    def test_removed_worker_flags_are_rejected_before_docker_or_env(self):
        for args in (("up", "--resources"), ("up", "--application-delivery")):
            self.assertEqual(self.run_command(*args).returncode, 2)
        self.assertFalse(self.log.exists())
        self.assertFalse((self.root / ".env").exists())

    def test_api_and_worker_images_use_non_root_users_and_package_taskiq_entrypoints(self):
        dockerfile = (SOURCE.parent / "Dockerfile").read_text()
        package_config = (SOURCE.parent / "pyproject.toml").read_text()
        self.assertIn("USER 10001:10001", dockerfile)
        self.assertIn("FROM python-base AS api-runtime", dockerfile)
        self.assertIn("FROM python-base AS worker-runtime", dockerfile)
        self.assertIn("FROM python-base AS infrastructure-runtime", dockerfile)
        self.assertIn("FROM openpolicyagent/opa:1.0.1-static AS opa-runtime", dockerfile)
        self.assertIn('CMD ["fastapi", "run", "--entrypoint", "api.asgi:app"]', dockerfile)
        self.assertIn('"--max-async-tasks", "10"', dockerfile)
        self.assertIn('"--max-async-tasks", "2"', dockerfile)
        self.assertIn('"--max-prefetch", "0"', dockerfile)
        self.assertIn('"--ack-type", "when_saved"', dockerfile)
        self.assertIn('"--wait-tasks-timeout", "60"', dockerfile)
        compose = (SOURCE.parent / "compose.yaml").read_text()
        self.assertIn('"worker.runtime:broker"', compose)
        self.assertIn('"worker.infrastructure_runtime:broker"', compose)
        self.assertEqual(compose.count('"--max-async-tasks"'), 2)
        self.assertNotIn("ENTRYPOINT", dockerfile)
        self.assertNotIn("util-linux", dockerfile)
        self.assertNotIn("setpriv", dockerfile)
        self.assertIn('"src/worker"', package_config)

    def test_infrastructure_execution_is_an_optional_compose_profile(self):
        result = self.run_command("up", "--infrastructure")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.log.read_text()
        self.assertIn("--profile infrastructure up --build", calls)

    def test_smoke_stack_uses_ephemeral_database_and_redis_host_ports(self):
        smoke = (SOURCE / "smoke_stack.sh").read_text()
        self.assertIn("export POSTGRES_HOST_PORT=0", smoke)
        self.assertIn("export TASKIQ_REDIS_HOST_PORT=0", smoke)

    def test_enabled_infrastructure_capabilities_require_the_infrastructure_profile(self):
        for setting in (
            {"DOPPLER_TEST_CUSTOMER_SERVER_ENABLED": "true"},
            {"DOPPLER_TEST_TERRAFORM_ENABLED": "true"},
        ):
            self.log.unlink(missing_ok=True)
            result = self.run_command("up", **setting)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("up --infrastructure", result.stderr)
            self.assertFalse(self.log.exists())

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
