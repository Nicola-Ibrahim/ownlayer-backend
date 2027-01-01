"""Verify migration execution with settings injected by the local Compose process."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "docker" / "migrate.sh"


class MigrationStartupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.log = self.root / "calls.log"
        self.write_executable(
            "alembic",
            '#!/bin/sh\nprintf "alembic %s\\n" "$*" >> "$MIGRATION_TEST_LOG"\n',
        )
        self.write_executable(
            "python",
            "#!/bin/sh\n"
            'if [ "$1" = -m ]; then\n'
            '  printf "python %s\\n" "$*" >> "$MIGRATION_TEST_LOG"\n'
            "  exit 0\n"
            "fi\n"
            'printf "python\\n" >> "$MIGRATION_TEST_LOG"\n'
            'exit "${MIGRATION_DATABASE_READY:-0}"\n',
        )
        self.write_executable(
            "sleep",
            '#!/bin/sh\nprintf "sleep %s\\n" "$*" >> "$MIGRATION_TEST_LOG"\n',
        )
        self.write_executable(
            "doppler",
            '#!/bin/sh\nwhile [ "$#" -gt 0 ] && [ "$1" != -- ]; do shift; done\n'
            '[ "$#" -gt 0 ] || exit 2\nshift\nexec "$@"\n',
        )
        self.environment = {
            "PATH": str(self.bin) + os.pathsep + os.environ["PATH"],
            "MIGRATION_TEST_LOG": str(self.log),
        }

    def write_executable(self, name: str, contents: str) -> None:
        path = self.bin / name
        path.write_text(contents)
        path.chmod(0o755)

    def run_migration(self, **environment: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["sh", str(SCRIPT)],
            env=dict(self.environment, **environment),
            capture_output=True,
            text=True,
            check=False,
        )

    def test_compose_migration_runs_without_connection_retry(self) -> None:
        result = subprocess.run(
            ["sh", str(SCRIPT)],
            env=dict(
                self.environment,
                MIGRATION_WAIT_FOR_DATABASE="false",
                MIGRATION_DATABASE_READY="1",
            ),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.log.read_text()
        self.assertEqual(
            calls,
            "alembic upgrade head\npython -m migrations.permissions\n",
        )

    def test_independent_migration_job_keeps_connection_retry(self) -> None:
        result = self.run_migration(MIGRATION_DATABASE_READY="0")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.log.read_text()
        self.assertIn("python\n", calls)
        self.assertIn("alembic upgrade head\n", calls)
        self.assertIn("python -m migrations.permissions\n", calls)

    def test_independent_migration_job_reports_bounded_timeout(self) -> None:
        result = self.run_migration(MIGRATION_DATABASE_READY="1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("after up to 118 seconds", result.stderr)
        calls = self.log.read_text().splitlines()
        self.assertEqual(calls.count("python"), 30)
        self.assertEqual(calls.count("sleep 2"), 29)
        self.assertNotIn("alembic upgrade head", calls)

    def test_invalid_migration_wait_mode_fails_closed(self) -> None:
        result = self.run_migration(MIGRATION_WAIT_FOR_DATABASE="sometimes")
        self.assertEqual(result.returncode, 2)
        self.assertIn("must be true or false", result.stderr)
        self.assertFalse(self.log.exists())


if __name__ == "__main__":
    unittest.main()
