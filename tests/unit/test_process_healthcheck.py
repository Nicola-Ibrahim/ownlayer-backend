from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType


def load_healthcheck() -> ModuleType:
    script = Path(__file__).parents[2] / "scripts/docker/process-healthcheck.py"
    spec = importlib.util.spec_from_file_location("process_healthcheck", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_process_healthcheck_matches_running_command_arguments(tmp_path: Path) -> None:
    healthcheck = load_healthcheck()
    pid = tmp_path / "987654321"
    pid.mkdir()
    (pid / "cmdline").write_bytes(b"python\0-m\0taskiq\0worker\0worker.runtime:broker\0")

    assert healthcheck.process_is_running("taskiq worker", tmp_path)
    assert healthcheck.process_is_running("worker.runtime:broker", tmp_path)
    assert not healthcheck.process_is_running("worker.relay", tmp_path)


def test_process_healthcheck_fails_closed_when_procfs_is_unavailable(tmp_path: Path) -> None:
    healthcheck = load_healthcheck()

    assert not healthcheck.process_is_running("taskiq worker", tmp_path / "missing")
