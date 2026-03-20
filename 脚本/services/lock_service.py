from __future__ import annotations

import json
import os
import signal
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any


@dataclass
class LockResult:
    ok: bool
    code: str
    message: str
    data: dict[str, Any] | None = None


def _base_dir() -> Path:
    return Path(__file__).resolve().parents[2]


def lock_path() -> Path:
    return _base_dir() / "原始数据" / ".run.lock"


def _max_lock_age_seconds() -> int:
    raw = os.getenv("GAME_INFO_LOCK_MAX_AGE_SECONDS", "7200").strip()
    try:
        value = int(raw)
    except Exception:
        value = 7200
    return max(value, 60)


def _load_lock(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _is_stale(payload: dict[str, Any]) -> bool:
    started_at = str(payload.get("started_at", "")).strip()
    if not started_at:
        return True
    try:
        started = datetime.fromisoformat(started_at)
    except Exception:
        return True
    age = (datetime.now() - started).total_seconds()
    return age > _max_lock_age_seconds()


def _is_pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        cmd = [
            "powershell",
            "-NoProfile",
            "-Command",
            f"$p=Get-CimInstance Win32_Process -Filter \"ProcessId={pid}\"; if ($p) {{ '1' }}",
        ]
        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="ignore",
            )
        except Exception:
            return False
        return result.returncode == 0 and "1" in (result.stdout or "")
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _process_commandline(pid: int) -> str:
    if pid <= 0:
        return ""
    if os.name == "nt":
        cmd = [
            "powershell",
            "-NoProfile",
            "-Command",
            f"$p=Get-CimInstance Win32_Process -Filter \"ProcessId={pid}\"; if ($p) {{ $p.CommandLine }}",
        ]
    else:
        cmd = ["ps", "-p", str(pid), "-o", "command="]
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
        )
    except Exception:
        return ""
    if result.returncode != 0:
        return ""
    return (result.stdout or "").strip().lower()


def _pid_matches_action(pid: int | None, action: str | None) -> bool:
    if not pid or pid <= 0:
        return False
    if not action:
        return True
    if action == "targeted_spider":
        cmdline = _process_commandline(pid)
        if not cmdline:
            return False
        return "targeted_query.py" in cmdline
    if action != "spider":
        return True
    cmdline = _process_commandline(pid)
    if not cmdline:
        return False
    return ("spider_pipeline.py" in cmdline) or ("test_extended_spider.py" in cmdline)


def _is_pid_alive_for_action(pid: int | None, action: str | None) -> bool:
    if not _is_pid_alive(pid):
        return False
    return _pid_matches_action(pid, action)


def _should_reclaim(payload: dict[str, Any]) -> bool:
    pid = payload.get("pid")
    action = str(payload.get("action", "")).strip() or None
    if isinstance(pid, int) and pid > 0 and not _is_pid_alive_for_action(pid, action):
        return True
    return _is_stale(payload)


def acquire_lock(action: str, detail: dict[str, Any] | None = None) -> LockResult:
    path = lock_path()
    if path.exists():
        payload = _load_lock(path)
        if _should_reclaim(payload):
            force_clear_lock()
        else:
            return LockResult(False, "locked", "Another task is running.", payload)

    payload = {
        "action": action,
        "detail": detail or {},
        "started_at": datetime.now().isoformat(),
        "pid": os.getpid(),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return LockResult(True, "acquired", "Lock acquired.", payload)


def release_lock() -> None:
    path = lock_path()
    if path.exists():
        path.unlink()


def force_clear_lock() -> bool:
    path = lock_path()
    if not path.exists():
        return False
    path.unlink()
    return True


def overwrite_lock(payload: dict[str, Any]) -> None:
    path = lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def terminate_pid(pid: int | None) -> tuple[bool, str]:
    if not pid or pid <= 0:
        return False, "invalid_pid"
    if not _is_pid_alive(pid):
        return True, "already_stopped"
    if os.name == "nt":
        result = subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
        )
        return result.returncode == 0, (result.stdout or result.stderr or "taskkill_failed").strip()
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError as exc:
        return False, str(exc)
    return True, "terminated"


def find_spider_process_pids() -> list[int]:
    pids: set[int] = set()
    if os.name == "nt":
        cmd = [
            "powershell",
            "-NoProfile",
            "-Command",
            (
                "Get-CimInstance Win32_Process | "
                "Where-Object { $_.Name -like 'python*' -and $_.CommandLine -match "
                "'spider_pipeline\\.py|test_extended_spider\\.py' } | "
                "Select-Object -ExpandProperty ProcessId"
            ),
        ]
    else:
        cmd = ["pgrep", "-f", "spider_pipeline.py|test_extended_spider.py"]
    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
        )
    except Exception:
        return []
    if result.returncode not in {0, 1}:
        return []
    for line in (result.stdout or "").splitlines():
        value = line.strip()
        if not value:
            continue
        try:
            pid = int(value)
        except Exception:
            continue
        if pid > 0:
            pids.add(pid)
    return sorted(pids)


def terminate_spider_processes(extra_pids: list[int] | None = None) -> tuple[int, list[str]]:
    targets: set[int] = set(extra_pids or [])
    targets.update(find_spider_process_pids())
    killed = 0
    messages: list[str] = []
    for pid in sorted(pid for pid in targets if isinstance(pid, int) and pid > 0):
        ok, msg = terminate_pid(pid)
        messages.append(f"{pid}:{msg}")
        if ok and msg != "already_stopped":
            killed += 1
    return killed, messages


def current_lock() -> dict[str, Any] | None:
    path = lock_path()
    if not path.exists():
        return None
    payload = _load_lock(path)
    action = str(payload.get("action", "")).strip() or None
    pid = payload.get("pid") if isinstance(payload.get("pid"), int) else None
    payload["_pid_alive"] = _is_pid_alive_for_action(pid, action)
    payload["_stale"] = _should_reclaim(payload)
    return payload or {"action": "unknown", "_stale": True}
