#!/usr/bin/env python3
"""Run the refactored spider CLI."""

import subprocess
import sys
from pathlib import Path


def main() -> int:
    target = Path(__file__).resolve().with_name("test_extended_spider.py")
    cmd = [sys.executable, str(target), "run", "--mode", "daily", "--since-days", "3", *sys.argv[1:]]
    return subprocess.call(cmd, cwd=str(target.parent))


if __name__ == "__main__":
    raise SystemExit(main())
