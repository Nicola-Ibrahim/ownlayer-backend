"""Readiness locates the Alembic files shipped beside the application image."""

import sys
from pathlib import Path

from api.health.readiness import _find_alembic_config


def test_alembic_config_is_found_above_installed_wheel_location(tmp_path: Path) -> None:
    application_root = tmp_path / "app"
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    package_file = application_root / f".venv/lib/{version}/site-packages/api/health/readiness.py"
    package_file.parent.mkdir(parents=True)
    package_file.touch()
    config = application_root / "alembic.ini"
    config.touch()

    assert _find_alembic_config(package_file, tmp_path) == config
