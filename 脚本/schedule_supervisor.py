#!/usr/bin/env python3
"""Keep scheduler process alive by auto-restarting it on unexpected exits."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
BASE_DIR = SCRIPT_DIR.parent
IS_WINDOWS = os.name == "nt"


def _get_background_python() -> str:
    """Prefer pythonw.exe on Windows so no terminal window is shown."""
    exe = Path(sys.executable)
    if IS_WINDOWS:
        if exe.name.lower() == "pythonw.exe":
            return str(exe)
        candidate = exe.with_name("pythonw.exe")
        if candidate.exists():
            return str(candidate)
    return str(exe)


def _creation_flags() -> int:
    if not IS_WINDOWS:
        return 0
    flags = 0
    flags |= getattr(subprocess, "CREATE_NO_WINDOW", 0)
    flags |= getattr(subprocess, "DETACHED_PROCESS", 0)
    return flags


def run_supervisor(schedule_time: str, run_now: bool, restart_delay: int) -> None:
    print("=" * 60)
    print("Scheduler supervisor started.")
    print(f"Schedule time: {schedule_time}")
    print(f"Run immediately: {run_now}")
    print("Press Ctrl+C to stop supervisor.")
    print("=" * 60)

    background_python = _get_background_python()
    creationflags = _creation_flags()

    while True:
        cmd = [
            background_python,
            str(SCRIPT_DIR / "auto_run.py"),
            "--schedule",
            "--schedule-time",
            schedule_time,
        ]
        if not run_now:
            cmd.append("--no-bootstrap")

        print(f"[supervisor] Launching scheduler: {' '.join(cmd)}")
        process = subprocess.Popen(
            cmd,
            cwd=str(BASE_DIR),
            creationflags=creationflags,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        try:
            return_code = process.wait()
        except KeyboardInterrupt:
            print("\n[supervisor] Stopping scheduler...")
            process.terminate()
            try:
                process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                process.kill()
            print("[supervisor] Exited.")
            return

        print(f"[supervisor] Scheduler exited with code {return_code}. Restarting in {restart_delay}s...")
        time.sleep(max(restart_delay, 1))


def main() -> None:
    parser = argparse.ArgumentParser(description="Scheduler supervisor")
    parser.add_argument("--schedule-time", default="18:00", help="schedule time in HH:MM format")
    parser.add_argument("--run-now", action="store_true", help="run pipeline immediately when scheduler starts")
    parser.add_argument("--restart-delay", type=int, default=5, help="restart delay in seconds")
    args = parser.parse_args()

    run_supervisor(schedule_time=args.schedule_time, run_now=args.run_now, restart_delay=args.restart_delay)


if __name__ == "__main__":
    main()
