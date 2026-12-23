"""Verify local migration startup and production connection retries without a database."""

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
            '#!/bin/sh\nprintf "python\\n" >> "$MIGRATION_TEST_LOG"\n'
            'exit "${MIGRATION_DATABASE_READY:-0}"\n',
        )
        self.write_executable(
            "sleep",
            '#!/bin/sh\nprintf "sleep %s\\n" "$*" >> "$MIGRATION_TEST_LOG"\n',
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

    def test_local_compose_migration_uses_compose_database_health_check(self) -> None:
        result = self.run_migration(DOPPLER_RUNTIME="local")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.log.read_text()
        self.assertEqual(calls, "alembic upgrade head\n")

    def test_independent_migration_job_keeps_connection_retry(self) -> None:
        result = self.run_migration(MIGRATION_DATABASE_READY="0")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = self.log.read_text()
        self.assertIn("python\n", calls)
        self.assertIn("alembic upgrade head\n", calls)

    def test_independent_migration_job_reports_bounded_timeout(self) -> None:
        result = self.run_migration(MIGRATION_DATABASE_READY="1")
        self.assertEqual(result.returncode, 1)
        self.assertIn("after 120 seconds", result.stderr)
        calls = self.log.read_text().splitlines()
        self.assertEqual(calls.count("python"), 60)
        self.assertEqual(calls.count("sleep 2"), 60)
        self.assertNotIn("alembic upgrade head", calls)


if __name__ == "__main__":
    unittest.main()
