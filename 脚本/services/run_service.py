from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import ai_progress_service, audit_service, config_service, lock_service, progress_service, targeted_progress_service


@dataclass
class RunResult:
    ok: bool
    code: str
    message: str
    data: dict[str, Any] | None = None


CN_PRIORITY_SITES = {
    "3DM",
    "游民星空",
    "游戏茶馆",
    "游戏陀螺",
    "GameLook",
}

EN_PRIORITY_SITES = {
    "IGN",
    "PC Gamer",
    "GamesIndustry.biz",
    "Game Developer",
    "PocketGamer.biz",
    "Newzoo",
}


def _script_dir() -> Path:
    return Path(__file__).resolve().parents[1]


def _base_dir() -> Path:
    return _script_dir().parent


def _auto_run_path() -> Path:
    return _script_dir() / "auto_run.py"


def _spider_run_path() -> Path:
    return _script_dir() / "test_extended_spider.py"


def _pipeline_run_path() -> Path:
    return _script_dir() / "spider_pipeline.py"


def _targeted_run_path() -> Path:
    return _script_dir() / "targeted_query.py"


def _spider_config_path() -> Path:
    return _base_dir() / "配置文件" / "spider_config_extended.json"


def _contains_cjk(text: str) -> bool:
    for ch in str(text or ""):
        if "\u4e00" <= ch <= "\u9fff":
            return True
    return False


def _all_enabled_site_names() -> list[str]:
    path = _spider_config_path()
    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return []
    rows = payload.get("target_websites", [])
    if not isinstance(rows, list):
        return []
    names: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if not bool(row.get("enabled", True)):
            continue
        name = str(row.get("name", "")).strip()
        if name:
            names.append(name)
    return names


def list_enabled_site_names() -> list[str]:
    return _all_enabled_site_names()


def _sites_for_group(group: str) -> list[str]:
    normalized = str(group or "daily").strip() or "daily"
    all_sites = _all_enabled_site_names()
    if normalized == "daily":
        return all_sites

    picked: list[str] = []
    for name in all_sites:
        if normalized == "cn-only":
            if name in CN_PRIORITY_SITES or (name not in EN_PRIORITY_SITES and _contains_cjk(name)):
                picked.append(name)
        elif normalized == "en-only":
            if name in EN_PRIORITY_SITES or (name not in CN_PRIORITY_SITES and not _contains_cjk(name)):
                picked.append(name)
    return picked or all_sites


def _build_spider_args(group: str) -> tuple[list[str], list[str]]:
    normalized_group = str(group or "daily").strip() or "daily"
    use_pipeline = os.getenv("GAME_INFO_SPIDER_PIPELINE", "1").strip().lower() not in {"0", "false", "no", "off"}
    spider_entry = _pipeline_run_path() if use_pipeline else _spider_run_path()
    selected_sites = _sites_for_group(normalized_group)
    args = [
        sys.executable,
        str(spider_entry),
        "run",
        "--mode",
        "daily",
        "--since-days",
        "3",
        "--group",
        normalized_group,
    ]
    if selected_sites:
        args.extend(["--sites", ",".join(selected_sites)])
    return args, selected_sites


def run_spider(group: str = "daily") -> RunResult:
    normalized_group = str(group or "daily").strip() or "daily"
    current = lock_service.current_lock()
    if current and current.get("action") == "spider" and bool(current.get("_pid_alive", True)) and not bool(current.get("_stale", False)):
        payload = {
            "pid": current.get("pid"),
            "started_at": current.get("started_at"),
            "log_path": current.get("log_path"),
            "group": current.get("group") or normalized_group,
            "sites": current.get("sites") or [],
            "message": "Spider is already running; start request ignored.",
        }
        audit_service.write_event("spider", "already_running", payload)
        return RunResult(True, "already_running", "Spider already running.", payload)

    use_pipeline = os.getenv("GAME_INFO_SPIDER_PIPELINE", "1").strip().lower() not in {"0", "false", "no", "off"}
    args, selected_sites = _build_spider_args(normalized_group)
    lock = lock_service.acquire_lock(
        "spider",
        {
            "args": args,
            "mode": "background",
            "pipeline_enabled": use_pipeline,
            "group": normalized_group,
            "sites": selected_sites,
        },
    )
    if not lock.ok:
        audit_service.write_event("spider", "blocked", lock.data or {})
        return RunResult(False, "locked", "Task is already running.", lock.data)

    log_path = _base_dir() / "原始数据" / "spider_last_run.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
    with log_path.open("w", encoding="utf-8") as log_file:
        process = subprocess.Popen(
            args,
            cwd=str(_base_dir()),
            stdout=log_file,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="ignore",
            creationflags=creationflags,
        )

    payload = dict(lock.data or {})
    payload["pid"] = process.pid
    payload["log_path"] = str(log_path)
    lock_service.overwrite_lock(payload)
    progress_service.save_progress(
        {
            "running": True,
            "action": "spider",
            "phase": "starting",
            "percent": 0,
            "message": f"采集任务已启动，分组={normalized_group}，站点数={len(selected_sites)}。",
            "pid": process.pid,
            "log_path": str(log_path),
            "started_at": payload.get("started_at"),
            "group": normalized_group,
            "sites": selected_sites,
        }
    )
    audit_service.write_event(
        "spider",
        "started",
        {
            "pid": process.pid,
            "log_path": str(log_path),
            "group": normalized_group,
            "sites": selected_sites,
        },
    )
    return RunResult(
        True,
        "started",
        "Spider started in background.",
        {
            "pid": process.pid,
            "log_path": str(log_path),
            "group": normalized_group,
            "sites": selected_sites,
        },
    )


def stop_spider() -> RunResult:
    lock_info = lock_service.current_lock()
    if not lock_info:
        return RunResult(False, "not_running", "No running spider task.")
    if lock_info.get("action") != "spider":
        return RunResult(False, "wrong_action", "Current lock is not a spider task.", lock_info)

    pid = lock_info.get("pid") if isinstance(lock_info.get("pid"), int) else None
    primary_ok, primary_msg = lock_service.terminate_pid(pid)
    sweep_killed, sweep_msgs = lock_service.terminate_spider_processes([pid] if pid else None)
    remain = lock_service.find_spider_process_pids()
    if remain:
        message = f"remaining_pids={remain}; primary={primary_msg}; sweep={' | '.join(sweep_msgs)}"
        audit_service.write_event("spider", "stop_failed", {"pid": pid, "message": message})
        return RunResult(False, "stop_failed", "Failed to stop spider.", {"pid": pid, "message": message})

    lock_service.force_clear_lock()
    stop_detail = {
        "pid": pid,
        "primary": primary_msg,
        "sweep_killed": sweep_killed,
        "sweep": sweep_msgs,
    }
    progress_service.update_progress(
        {
            "running": False,
            "phase": "stopped",
            "message": f"Stopped by user: {primary_msg}; sweep_killed={sweep_killed}",
            "finished_at": datetime.now().isoformat(),
        }
    )
    audit_service.write_event("spider", "stopped", stop_detail)
    if primary_ok or sweep_killed > 0 or primary_msg == "already_stopped":
        return RunResult(True, "stopped", "Spider stopped.", stop_detail)
    return RunResult(True, "stopped_clean_lock", "Spider process not found; stale lock cleared.", stop_detail)


def run_dry_send(group: str) -> RunResult:
    return _run_with_lock(
        "dry_send",
        [
            sys.executable,
            str(_auto_run_path()),
            "--send",
            "--group",
            group,
            "--dry-run",
        ],
    )


def run_send(group: str) -> RunResult:
    return _run_with_lock(
        "send",
        [
            sys.executable,
            str(_auto_run_path()),
            "--send",
            "--group",
            group,
        ],
    )


def run_test_send(selected_emails: list[str]) -> RunResult:
    selected = [email.strip() for email in selected_emails if email.strip()]
    if not selected:
        return RunResult(False, "no_recipients", "No recipients selected.")

    temp_config = _build_temp_config(selected)
    try:
        return _run_with_lock(
            "test_send",
            [
                sys.executable,
                str(_auto_run_path()),
                "--send",
                "--group",
                "adhoc",
                "--recipients-config",
                str(temp_config),
            ],
        )
    finally:
        if temp_config.exists():
            temp_config.unlink()


def run_full_pipeline(group: str, dry_run: bool = False) -> RunResult:
    args = [
        sys.executable,
        str(_auto_run_path()),
        "--all",
        "--group",
        group,
    ]
    if dry_run:
        args.append("--dry-run")
    return _run_with_lock("full_pipeline", args)


def run_ai_enrich(provider_name: str | None = None) -> RunResult:
    args = [
        sys.executable,
        str(_auto_run_path()),
        "--ai-enrich",
    ]
    if provider_name and provider_name.strip():
        args.extend(["--ai-provider", provider_name.strip()])
    current = lock_service.current_lock()
    if current and current.get("action") == "ai_enrich" and bool(current.get("_pid_alive", True)) and not bool(current.get("_stale", False)):
        payload = {
            "pid": current.get("pid"),
            "started_at": current.get("started_at"),
            "log_path": current.get("log_path"),
            "provider": provider_name.strip() if provider_name else current.get("provider"),
            "message": "AI enrich is already running; start request ignored.",
        }
        audit_service.write_event("ai_enrich", "already_running", payload)
        return RunResult(True, "already_running", "AI enrich already running.", payload)

    lock = lock_service.acquire_lock(
        "ai_enrich",
        {
            "args": args,
            "mode": "background",
            "provider": provider_name.strip() if provider_name else "",
        },
    )
    if not lock.ok:
        audit_service.write_event("ai_enrich", "blocked", lock.data or {})
        return RunResult(False, "locked", "Task is already running.", lock.data)

    log_path = _base_dir() / "原始数据" / "ai_enrich_last_run.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
    with log_path.open("w", encoding="utf-8") as log_file:
        process = subprocess.Popen(
            args,
            cwd=str(_base_dir()),
            stdout=log_file,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="ignore",
            creationflags=creationflags,
        )

    payload = dict(lock.data or {})
    payload["pid"] = process.pid
    payload["log_path"] = str(log_path)
    lock_service.overwrite_lock(payload)
    ai_progress_service.save_progress(
        {
            "running": True,
            "phase": "starting",
            "percent": 0,
            "message": "AI 解读任务正在启动。",
            "provider": provider_name.strip() if provider_name else "",
            "processed_count": 0,
            "total_targets": 0,
            "success_count": 0,
            "failed_count": 0,
            "current_item": "",
        }
    )
    audit_service.write_event(
        "ai_enrich",
        "started",
        {
            "pid": process.pid,
            "log_path": str(log_path),
            "provider": provider_name.strip() if provider_name else "",
        },
    )
    return RunResult(
        True,
        "started",
        "AI enrich started in background.",
        {
            "pid": process.pid,
            "log_path": str(log_path),
            "provider": provider_name.strip() if provider_name else "",
        },
    )


def _normalize_csv_tokens(text: str) -> list[str]:
    raw = str(text or "").strip()
    if not raw:
        return []
    parts = re.split(r"[,\n\r;|]+", raw)
    out: list[str] = []
    seen: set[str] = set()
    for part in parts:
        token = part.strip()
        if not token:
            continue
        key = token.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(token)
    return out


def run_targeted_query(
    start_date: str = "",
    end_date: str = "",
    platforms: list[str] | None = None,
    game_query: str = "",
    match_mode: str = "exact",
    fuzzy_threshold: int = 70,
    data_mode: str = "history_plus_realtime",
    sites: list[str] | None = None,
) -> RunResult:
    current = lock_service.current_lock()
    if current and current.get("action") == "targeted_spider" and bool(current.get("_pid_alive", True)) and not bool(current.get("_stale", False)):
        payload = {
            "pid": current.get("pid"),
            "started_at": current.get("started_at"),
            "log_path": current.get("log_path"),
            "message": "Targeted query is already running; start request ignored.",
        }
        audit_service.write_event("targeted_spider", "already_running", payload)
        return RunResult(True, "already_running", "Targeted query already running.", payload)

    norm_platforms = [p.strip() for p in (platforms or []) if p and p.strip()]
    norm_sites = [s.strip() for s in (sites or []) if s and s.strip()]
    norm_mode = "fuzzy" if str(match_mode).strip().lower() == "fuzzy" else "exact"
    norm_data_mode = "history_plus_realtime" if str(data_mode).strip().lower() == "history_plus_realtime" else "history_only"
    norm_threshold = max(60, min(90, int(fuzzy_threshold or 70)))
    args = [
        sys.executable,
        str(_targeted_run_path()),
        "query",
        "--start-date",
        str(start_date or "").strip(),
        "--end-date",
        str(end_date or "").strip(),
        "--platforms",
        ",".join(norm_platforms),
        "--game-query",
        str(game_query or "").strip(),
        "--match-mode",
        norm_mode,
        "--fuzzy-threshold",
        str(norm_threshold),
        "--data-mode",
        norm_data_mode,
    ]
    if norm_sites:
        args.extend(["--sites", ",".join(norm_sites)])
    progress_file = _base_dir() / "原始数据" / ".targeted_progress.json"
    args.extend(["--progress-file", str(progress_file)])

    lock = lock_service.acquire_lock(
        "targeted_spider",
        {
            "args": args,
            "mode": "background",
            "start_date": str(start_date or "").strip(),
            "end_date": str(end_date or "").strip(),
            "platforms": norm_platforms,
            "game_query": str(game_query or "").strip(),
            "match_mode": norm_mode,
            "fuzzy_threshold": norm_threshold,
            "data_mode": norm_data_mode,
            "sites": norm_sites,
        },
    )
    if not lock.ok:
        audit_service.write_event("targeted_spider", "blocked", lock.data or {})
        return RunResult(False, "locked", "Task is already running.", lock.data)

    log_path = _base_dir() / "原始数据" / "targeted_last_run.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
    with log_path.open("w", encoding="utf-8") as log_file:
        process = subprocess.Popen(
            args,
            cwd=str(_base_dir()),
            stdout=log_file,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="ignore",
            creationflags=creationflags,
        )

    payload = dict(lock.data or {})
    payload["pid"] = process.pid
    payload["log_path"] = str(log_path)
    lock_service.overwrite_lock(payload)
    targeted_progress_service.save_progress(
        {
            "running": True,
            "phase": "starting",
            "percent": 0,
            "message": "精准采集任务已启动。",
            "pid": process.pid,
            "log_path": str(log_path),
            "started_at": payload.get("started_at"),
            "request": {
                "start_date": str(start_date or "").strip(),
                "end_date": str(end_date or "").strip(),
                "platforms": norm_platforms,
                "game_query": str(game_query or "").strip(),
                "match_mode": norm_mode,
                "fuzzy_threshold": norm_threshold,
                "data_mode": norm_data_mode,
                "sites": norm_sites,
            },
        }
    )
    audit_service.write_event(
        "targeted_spider",
        "started",
        {
            "pid": process.pid,
            "log_path": str(log_path),
            "request": payload.get("detail", {}),
        },
    )
    return RunResult(
        True,
        "started",
        "Targeted query started in background.",
        {
            "pid": process.pid,
            "log_path": str(log_path),
        },
    )


def stop_targeted_query() -> RunResult:
    lock_info = lock_service.current_lock()
    if not lock_info:
        return RunResult(False, "not_running", "No running targeted query.")
    if lock_info.get("action") != "targeted_spider":
        return RunResult(False, "wrong_action", "Current lock is not a targeted query task.", lock_info)
    pid = lock_info.get("pid") if isinstance(lock_info.get("pid"), int) else None
    ok, msg = lock_service.terminate_pid(pid)
    if not ok and msg != "already_stopped":
        audit_service.write_event("targeted_spider", "stop_failed", {"pid": pid, "message": msg})
        return RunResult(False, "stop_failed", "Failed to stop targeted query.", {"pid": pid, "message": msg})
    lock_service.force_clear_lock()
    targeted_progress_service.update_progress(
        {
            "running": False,
            "phase": "stopped",
            "percent": 0,
            "message": f"精准采集已停止: {msg}",
            "finished_at": datetime.now().isoformat(),
        }
    )
    audit_service.write_event("targeted_spider", "stopped", {"pid": pid, "message": msg})
    return RunResult(True, "stopped", "Targeted query stopped.", {"pid": pid, "message": msg})


def run_targeted_send(group: str = "daily", selected_emails: list[str] | None = None, result_file: str = "", subject: str = "") -> RunResult:
    selected = [e.strip() for e in (selected_emails or []) if e and e.strip()]
    args = [
        sys.executable,
        str(_targeted_run_path()),
        "send",
        "--group",
        str(group or "daily").strip() or "daily",
        "--selected-emails",
        ",".join(selected),
    ]
    if result_file:
        args.extend(["--result-file", str(result_file).strip()])
    if subject:
        args.extend(["--subject", str(subject).strip()])
    return _run_with_lock("targeted_send", args)


def run_targeted_identify_image(image_path: str, provider_name: str | None = None, temp_api_key: str | None = None) -> RunResult:
    path = str(image_path or "").strip()
    if not path:
        return RunResult(False, "missing_image", "Image path is required.")
    args = [
        sys.executable,
        str(_targeted_run_path()),
        "identify-image",
        "--image-path",
        path,
    ]
    if provider_name and provider_name.strip():
        args.extend(["--provider", provider_name.strip()])
    if temp_api_key and temp_api_key.strip():
        args.extend(["--temp-api-key", temp_api_key.strip()])

    result = subprocess.run(
        args,
        cwd=str(_base_dir()),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore",
    )
    stdout = (result.stdout or "").strip()
    stderr = (result.stderr or "").strip()
    payload: dict[str, Any] = {
        "stdout": stdout[-8000:] if stdout else "",
        "stderr": stderr[-4000:] if stderr else "",
        "returncode": result.returncode,
    }
    json_line = ""
    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            json_line = line
            break
    if json_line:
        try:
            parsed = json.loads(json_line)
            if isinstance(parsed, dict):
                payload["result"] = parsed
        except Exception:
            pass
    ok = result.returncode == 0
    audit_service.write_event("targeted_identify", "ok" if ok else "failed", {"returncode": result.returncode})
    return RunResult(ok, "ok" if ok else "failed", "Identify command finished.", payload)


def _run_with_lock(action: str, args: list[str]) -> RunResult:
    lock = lock_service.acquire_lock(action, {"args": args})
    if not lock.ok:
        audit_service.write_event(action, "blocked", lock.data or {})
        return RunResult(False, "locked", "Task is already running.", lock.data)

    try:
        result = subprocess.run(
            args,
            cwd=str(_base_dir()),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
        )
        ok = result.returncode == 0
        payload = {
            "stdout": result.stdout[-8000:] if result.stdout else "",
            "stderr": result.stderr[-8000:] if result.stderr else "",
            "returncode": result.returncode,
        }
        audit_service.write_event(action, "ok" if ok else "failed", {"returncode": result.returncode})
        return RunResult(ok, "ok" if ok else "failed", "Command finished.", payload)
    finally:
        lock_service.release_lock()


def _build_temp_config(selected_emails: list[str]) -> Path:
    base = config_service.load_config()
    temp_payload = {
        "version": base.get("version", 1),
        "defaults": base.get("defaults", {}),
        "groups": {"adhoc": {"enabled": True, "template_mode": "reserved"}},
        "recipients": [{"email": email, "enabled": True, "groups": ["adhoc"]} for email in selected_emails],
    }
    data_dir = _base_dir() / "原始数据"
    data_dir.mkdir(parents=True, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(prefix="recipients_temp_", suffix=".json", dir=str(data_dir))
    temp_file = Path(temp_path)
    try:
        os.close(fd)
    except Exception:
        pass
    temp_file.write_text(json.dumps(temp_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return temp_file
