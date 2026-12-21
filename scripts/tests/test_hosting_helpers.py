"""Host helper checks use temporary files only; no host or Docker effects."""

import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

HELPERS = Path(__file__).resolve().parents[2] / "infrastructure/scripts/helpers"


def load(name):
    spec = importlib.util.spec_from_file_location(name, HELPERS / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class HostingHelperTests(unittest.TestCase):
    def test_control_plane_backup_uses_the_compose_postgres_profile(self):
        root = Path(__file__).resolve().parents[2]
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            binary_dir = directory / "bin"
            binary_dir.mkdir()
            call_log = directory / "docker-args"
            docker = binary_dir / "docker"
            docker.write_text(
                '#!/bin/sh\nprintf "%s\\n" "$*" >> "$DOCKER_CALL_LOG"\nprintf \'test-dump\'\n'
            )
            age = binary_dir / "age"
            age.write_text(
                "#!/bin/sh\n"
                "output= input=\n"
                "while [ $# -gt 0 ]; do\n"
                '  case "$1" in\n'
                "    --recipient) shift 2 ;;\n"
                "    --output) output=$2; shift 2 ;;\n"
                "    *) input=$1; shift ;;\n"
                "  esac\n"
                "done\n"
                'cp "$input" "$output"\n'
            )
            docker.chmod(0o755)
            age.chmod(0o755)
            destination = directory / "backup"
            environment = os.environ.copy()
            environment.update(
                {
                    "PATH": f"{binary_dir}:{environment['PATH']}",
                    "AGE_RECIPIENT": "age1" + "a" * 20,
                    "DOCKER_CALL_LOG": str(call_log),
                }
            )

            result = subprocess.run(
                [str(root / "infrastructure/scripts/backup-control-plane.sh"), str(destination)],
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(
                "compose --profile local-services exec -T postgres pg_dump",
                call_log.read_text(),
            )
            archives = list(destination.glob("control-plane-*.dump.age"))
            self.assertEqual(len(archives), 1)
            self.assertTrue(Path(str(archives[0]) + ".sha256").is_file())
            self.assertFalse(list(destination.glob(".control-plane-*.dump")))

    def test_storage_preserves_other_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "daemon.json"
            path.write_text('{"log-driver":"local"}')
            load("configure_docker_storage").configure(path, "/approved/data")
            self.assertEqual(
                json.loads(path.read_text()),
                {"log-driver": "local", "data-root": "/approved/data"},
            )
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_conflicting_or_invalid_storage_is_not_replaced(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "daemon.json"
            for content in ('{"data-root":"/other"}', "[]", "invalid"):
                path.write_text(content)
                with self.assertRaises((ValueError, TypeError)):
                    load("configure_docker_storage").configure(path, "/approved/data")
                self.assertEqual(path.read_text(), content)

    def test_storage_rejects_symlink(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "outside"
            target.write_text("{}")
            path = Path(folder) / "daemon.json"
            path.symlink_to(target)
            with self.assertRaises((ValueError, TypeError)):
                load("configure_docker_storage").configure(path, "/approved/data")
            self.assertEqual(target.read_text(), "{}")

    def test_restore_password_is_private_and_not_overwritten(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            name = load("prepare_restore").prepare(directory)
            path = directory / "postgres_password"
            before = path.read_bytes()
            self.assertTrue(name.startswith("devops-hub-restore-"))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn(before.strip().decode(), name)
            with self.assertRaises(FileExistsError):
                load("prepare_restore").prepare(directory)
            self.assertEqual(path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
