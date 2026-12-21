#!/usr/bin/env python3
"""Return success while a Compose-managed long-running process is present."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def process_is_running(marker: str, procfs: Path = Path("/proc")) -> bool:
    current_pid = os.getpid()
    try:
        processes = procfs.iterdir()
        for process in processes:
            if not process.name.isdecimal() or int(process.name) == current_pid:
                continue
            try:
                command_line = (process / "cmdline").read_bytes().replace(b"\0", b" ")
            except (FileNotFoundError, PermissionError, ProcessLookupError):
                continue
            if marker.encode() in command_line:
                return True
    except OSError:
        return False
    return False


def main() -> int:
    if len(sys.argv) != 2 or not sys.argv[1].strip():
        return 2
    return 0 if process_is_running(sys.argv[1]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
