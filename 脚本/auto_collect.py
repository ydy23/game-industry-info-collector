#!/usr/bin/env python3
"""???????????????"""

import subprocess
import sys
from pathlib import Path


def main() -> int:
    target = Path(__file__).resolve().with_name("auto_run.py")
    args = sys.argv[1:] or ["--all"]
    cmd = [sys.executable, str(target), *args]
    return subprocess.call(cmd, cwd=str(target.parent))


if __name__ == "__main__":
    raise SystemExit(main())
