#!/usr/bin/env python
"""Run one project Python step with merged stdout/stderr and isolated import path.

Windows PowerShell 5.1 converts a native process's stderr into ErrorRecords.
Progress bars (tqdm) and third-party log handlers use stderr, which can make a
healthy pipeline look like it failed. This tiny wrapper merges the child streams
at the OS pipe level and writes them to its own stdout, so PowerShell sees a
single normal output stream and the real exit code.

The child is launched with ``-E -B`` to ignore a pre-existing PYTHONPATH (this
machine has one pointing at a Python 3.8 user-site directory). System
environment variables are not modified.
"""

from __future__ import annotations

import subprocess
import sys


def main() -> int:
    if len(sys.argv) < 3 or sys.argv[1] != "--":
        print("Usage: run_step.py -- <script.py> [args...]", file=sys.stderr)
        return 2
    target = sys.argv[2:]
    command = [sys.executable, "-E", "-B", "-u", *target]
    process = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
    )
    assert process.stdout is not None
    while True:
        chunk = process.stdout.read(8192)
        if not chunk:
            break
        sys.stdout.buffer.write(chunk)
        sys.stdout.buffer.flush()
    return int(process.wait())


if __name__ == "__main__":
    raise SystemExit(main())
