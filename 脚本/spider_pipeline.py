#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from services import lock_service, progress_service


SCRIPT_DIR = Path(__file__).resolve().parent
BASE_DIR = SCRIPT_DIR.parent
CONFIG_FILE = BASE_DIR / "配置文件" / "spider_config_extended.json"
DATA_DIR = BASE_DIR / "原始数据"
SPIDER_FILE = SCRIPT_DIR / "test_extended_spider.py"


def _safe_print(text: str) -> None:
    try:
        print(text)
    except UnicodeEncodeError:
        enc = sys.stdout.encoding or "utf-8"
        cleaned = text.encode(enc, errors="replace").decode(enc, errors="replace")
        print(cleaned)


def _load_config(config_file: str | None) -> dict[str, Any]:
    if config_file:
        p = Path(config_file)
        if not p.is_absolute():
            p = (BASE_DIR / p).resolve()
    else:
        p = CONFIG_FILE
    return json.loads(p.read_text(encoding="utf-8-sig"))


def _selected_sites(config: dict[str, Any], sites: str) -> list[dict[str, Any]]:
    site_filter: set[str] = set()
    if sites and sites != "all":
        site_filter = {x.strip() for x in sites.split(",") if x.strip()}
    rows = [s for s in config.get("target_websites", []) if s.get("enabled", True)]
    if site_filter:
        rows = [s for s in rows if s.get("name") in site_filter]
    return rows


def _safe_load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _normalize_url(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlsplit(raw)
        cleaned = parsed._replace(fragment="")
        normalized = urlunsplit(cleaned)
    except Exception:
        normalized = raw
    if normalized.endswith("/") and len(normalized) > len("https://a.b/"):
        normalized = normalized.rstrip("/")
    return normalized


def _candidate_key(site_name: str, url: str) -> str:
    return f"{site_name.strip()}|{_normalize_url(url)}"


def _load_recent_seen_candidate_keys(selected_sites: list[str], lookback_files: int) -> set[str]:
    keys: set[str] = set()
    site_set = {s.strip() for s in selected_sites if s.strip()}
    files = sorted(DATA_DIR.glob("game_industry_data_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if lookback_files > 0:
        files = files[:lookback_files]
    for path in files:
        rows = _safe_load_json(path, [])
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            site_name = str(row.get("platform", "")).strip()
            if not site_name or (site_set and site_name not in site_set):
                continue
            url = str(row.get("canonical_url") or row.get("url") or "").strip()
            if not url:
                continue
            keys.add(_candidate_key(site_name, url))
    return keys


def _filter_incremental_candidates(
    candidates: list[dict[str, Any]],
    selected_sites: list[str],
    lookback_files: int,
) -> tuple[list[dict[str, Any]], int]:
    if not candidates:
        return [], 0
    seen_keys = _load_recent_seen_candidate_keys(selected_sites, lookback_files)
    if not seen_keys:
        return candidates, 0
    kept: list[dict[str, Any]] = []
    skipped = 0
    for row in candidates:
        if not isinstance(row, dict):
            continue
        site_name = str(row.get("site_name", "")).strip()
        url = str(row.get("url", "")).strip()
        if not site_name or not url:
            continue
        if _candidate_key(site_name, url) in seen_keys:
            skipped += 1
            continue
        kept.append(row)
    return kept, skipped


def _run_cmd(args: list[str], cwd: Path) -> tuple[int, str]:
    result = subprocess.run(
        args,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore",
    )
    out = (result.stdout or "") + ("\n" + result.stderr if result.stderr else "")
    if out.strip():
        _safe_print(out.rstrip())
    return result.returncode, out


def _run_discover_with_progress(
    args: list[str],
    cwd: Path,
    progress_file: Path,
    start_time_iso: str,
    run_id: str,
    group: str,
    selected_sites: list[str],
) -> tuple[int, str]:
    log_file = progress_file.with_suffix(".cmd.log")
    log_file.parent.mkdir(parents=True, exist_ok=True)
    with log_file.open("w", encoding="utf-8") as out_fp:
        proc = subprocess.Popen(
            args,
            cwd=str(cwd),
            stdout=out_fp,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="ignore",
        )

    while proc.poll() is None:
        prog = _read_worker_progress(progress_file)
        list_pages = int(prog.get("list_pages", 0)) if isinstance(prog, dict) else 0
        failed = int(prog.get("failed", 0)) if isinstance(prog, dict) else 0
        # Discover has no reliable total upfront; map list_pages to a soft 2~28 range.
        percent = 2 + min(26, int(min(list_pages, 130) * 26 / 130))
        message = f"Discovering detail candidates... list_pages={list_pages}, failed={failed}"
        _save_progress(
            {
                "running": True,
                "action": "spider",
                "phase": "discover",
                "percent": percent,
                "message": message,
                "started_at": start_time_iso,
                "mode": "pipeline",
                "run_id": run_id,
                "group": group,
                "sites": selected_sites,
                "processed_candidates": 0,
                "total_candidates": 0,
                "workers": {},
            }
        )
        time.sleep(1.0)

    rc = int(proc.returncode or 0)
    out = ""
    try:
        out = log_file.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        out = ""
    if out.strip():
        _safe_print(out.rstrip())
    return rc, out


def _launch_detail_worker(name: str, args: list[str], cwd: Path) -> subprocess.Popen[str]:
    print(f"[PIPELINE] start worker={name}")
    return subprocess.Popen(
        args,
        cwd=str(cwd),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="ignore",
    )


def _split_weighted(names: list[str], group_count: int, weights: dict[str, int] | None = None) -> list[list[str]]:
    groups = [{"load": 0, "names": []} for _ in range(max(1, group_count))]
    weight_map = weights or {}
    ordered = sorted(names, key=lambda n: (-int(weight_map.get(n, 1)), n))
    for name in ordered:
        w = max(1, int(weight_map.get(name, 1)))
        target = min(groups, key=lambda g: (g["load"], len(g["names"])))
        target["names"].append(name)
        target["load"] += w
    return [g["names"] for g in groups]


def _split_candidates(rows: list[dict[str, Any]], shard_count: int) -> list[list[dict[str, Any]]]:
    if shard_count <= 1 or len(rows) <= 1:
        return [rows]
    groups: list[list[dict[str, Any]]] = [[] for _ in range(max(1, shard_count))]
    for i, row in enumerate(rows):
        groups[i % len(groups)].append(row)
    return [g for g in groups if g]


def _merge_items(item_files: list[Path], output_file: Path) -> int:
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for path in item_files:
        rows = _safe_load_json(path, [])
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            key = str(row.get("canonical_url") or row.get("url") or "").strip()
            if not key or key in seen:
                continue
            seen.add(key)
            merged.append(row)
    output_file.parent.mkdir(parents=True, exist_ok=True)
    output_file.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    return len(merged)


def _merge_reports(report_files: list[Path], final_report: Path, start_time: datetime, pipeline_meta: dict[str, Any]) -> None:
    sites: dict[str, dict[str, Any]] = {}
    filtered_reasons: dict[str, int] = defaultdict(int)
    filtered_samples: list[dict[str, Any]] = []
    garble_total_checked = 0
    garble_hit_count = 0
    garble_by_field: dict[str, int] = defaultdict(int)
    garble_actions: dict[str, int] = defaultdict(int)
    garble_samples: list[dict[str, Any]] = []

    for path in report_files:
        rep = _safe_load_json(path, {})
        if not isinstance(rep, dict):
            continue
        site_block = rep.get("sites", {})
        if isinstance(site_block, dict):
            for name, stats in site_block.items():
                if not isinstance(stats, dict):
                    continue
                cur = sites.setdefault(
                    name,
                    {
                        "list_pages": 0,
                        "detail_pages": 0,
                        "items_kept": 0,
                        "items_filtered": 0,
                        "failed_requests": 0,
                        "last_error": "",
                    },
                )
                for key in ("list_pages", "detail_pages", "items_kept", "items_filtered", "failed_requests"):
                    cur[key] += int(stats.get(key, 0))
                if not cur["last_error"] and stats.get("last_error"):
                    cur["last_error"] = str(stats.get("last_error", ""))
        fr = rep.get("filtered_reasons", {})
        if isinstance(fr, dict):
            for k, v in fr.items():
                filtered_reasons[k] += int(v)
        fs = rep.get("filtered_samples", [])
        if isinstance(fs, list):
            for row in fs:
                if isinstance(row, dict) and len(filtered_samples) < 200:
                    filtered_samples.append(row)
        gs = rep.get("garble_stats", {})
        if isinstance(gs, dict):
            garble_total_checked += int(gs.get("total_checked", 0))
            garble_hit_count += int(gs.get("hit_count", 0))
            bf = gs.get("by_field", {})
            if isinstance(bf, dict):
                for k, v in bf.items():
                    garble_by_field[k] += int(v)
            ac = gs.get("actions", {})
            if isinstance(ac, dict):
                for k, v in ac.items():
                    garble_actions[k] += int(v)
            sm = gs.get("samples", [])
            if isinstance(sm, list):
                for row in sm:
                    if isinstance(row, dict) and len(garble_samples) < 100:
                        garble_samples.append(row)

    end_time = datetime.now()
    payload = {
        "start_time": start_time.isoformat(),
        "end_time": end_time.isoformat(),
        "duration_seconds": (end_time - start_time).total_seconds(),
        "sites": sites,
        "filtered_reasons": dict(filtered_reasons),
        "filtered_samples": filtered_samples,
        "garble_stats": {
            "total_checked": garble_total_checked,
            "hit_count": garble_hit_count,
            "by_field": dict(garble_by_field),
            "actions": dict(garble_actions),
            "samples": garble_samples,
        },
        "pipeline": pipeline_meta,
    }
    final_report.parent.mkdir(parents=True, exist_ok=True)
    final_report.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _write_final_garble(garble_report: Path, crawl_report: Path) -> None:
    rep = _safe_load_json(crawl_report, {})
    payload = {
        "start_time": rep.get("start_time"),
        "end_time": rep.get("end_time"),
        "duration_seconds": rep.get("duration_seconds", 0.0),
        "garble_stats": rep.get("garble_stats", {}),
    }
    garble_report.parent.mkdir(parents=True, exist_ok=True)
    garble_report.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _to_int_env(name: str, default: int, min_value: int = 1) -> int:
    raw = os.getenv(name, str(default)).strip()
    try:
        value = int(raw)
    except Exception:
        value = default
    return max(min_value, value)


def _terminate_process(proc: subprocess.Popen[str], grace_seconds: float = 3.0) -> None:
    try:
        proc.terminate()
    except Exception:
        return
    deadline = time.time() + max(0.2, grace_seconds)
    while time.time() < deadline:
        if proc.poll() is not None:
            return
        time.sleep(0.1)
    if proc.poll() is None:
        try:
            proc.kill()
        except Exception:
            pass


def _canonical_detail_url(url: str) -> str:
    normalized = _normalize_url(url)
    if not normalized:
        return ""
    try:
        parsed = urlsplit(normalized)
        parsed = parsed._replace(query="", fragment="")
        cleaned = urlunsplit(parsed)
    except Exception:
        cleaned = normalized
    if cleaned.endswith("/") and len(cleaned) > len("https://a.b/"):
        cleaned = cleaned.rstrip("/")
    return cleaned


def _dedupe_candidates(candidates: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    seen: set[str] = set()
    kept: list[dict[str, Any]] = []
    removed = 0
    for row in candidates:
        if not isinstance(row, dict):
            continue
        site_name = str(row.get("site_name", "")).strip()
        url = _canonical_detail_url(str(row.get("url", "")).strip())
        if not site_name or not url:
            continue
        key = f"{site_name}|{url}"
        if key in seen:
            removed += 1
            continue
        seen.add(key)
        copy = dict(row)
        copy["url"] = url
        kept.append(copy)
    return kept, removed


def _site_candidates(candidates: list[dict[str, Any]], sites: list[str]) -> list[dict[str, Any]]:
    site_set = {s.strip() for s in sites if s.strip()}
    return [row for row in candidates if isinstance(row, dict) and str(row.get("site_name", "")).strip() in site_set]


def _group_sites(
    static_sites: list[str],
    playwright_sites: list[str],
    candidate_weights: dict[str, int] | None = None,
) -> list[tuple[str, list[str]]]:
    groups: list[tuple[str, list[str]]] = []
    weights = candidate_weights or {}
    if static_sites:
        static_workers = min(len(static_sites), _to_int_env("GAME_INFO_STATIC_WORKERS", 3, min_value=1))
        for idx, chunk in enumerate(_split_weighted(static_sites, static_workers, weights), start=1):
            if chunk:
                groups.append((f"static_g{idx}", chunk))
    if playwright_sites:
        playwright_workers = min(len(playwright_sites), _to_int_env("GAME_INFO_PLAYWRIGHT_WORKERS", 1, min_value=1))
        for idx, chunk in enumerate(_split_weighted(playwright_sites, playwright_workers, weights), start=1):
            if chunk:
                groups.append((f"playwright_g{idx}", chunk))
    return groups


def _save_progress(payload: dict[str, Any]) -> None:
    progress_service.save_progress(payload)


def _read_worker_progress(path: Path) -> dict[str, Any]:
    payload = _safe_load_json(path, {})
    return payload if isinstance(payload, dict) else {}


def _parse_iso_ts(text: str) -> float | None:
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw).timestamp()
    except Exception:
        return None


def _release_own_spider_lock() -> None:
    try:
        payload = lock_service.current_lock() or {}
        pid = payload.get("pid")
        action = str(payload.get("action", "")).strip()
        if action == "spider" and isinstance(pid, int) and pid == os.getpid():
            lock_service.force_clear_lock()
    except Exception:
        pass


def run_pipeline(config_file: str | None, mode: str, since_days: int, sites: str, group: str = "daily") -> int:
    start_time = datetime.now()
    normalized_group = str(group or "daily").strip() or "daily"
    config = _load_config(config_file)
    selected = _selected_sites(config, sites)
    selected_names = [s.get("name", "") for s in selected if s.get("name")]
    if not selected_names:
        _save_progress(
            {
                "running": False,
                "action": "spider",
                "phase": "failed",
                "percent": 0,
                "message": "No enabled sites selected.",
                "finished_at": datetime.now().isoformat(),
                "group": normalized_group,
                "sites": [],
            }
        )
        print("[PIPELINE] no enabled sites selected.")
        _release_own_spider_lock()
        return 1

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    final_output = DATA_DIR / f"game_industry_data_{ts}.json"
    final_report = DATA_DIR / f"crawl_report_{ts}.json"
    final_garble = DATA_DIR / f"garble_report_{ts}.json"
    temp_dir = DATA_DIR / "pipeline_temp" / ts
    temp_dir.mkdir(parents=True, exist_ok=True)
    discover_output = temp_dir / "discover_output.json"
    discover_report = temp_dir / "discover_report.json"
    discover_garble = temp_dir / "discover_garble.json"
    discover_progress = temp_dir / "discover_progress.json"
    candidates_file = temp_dir / "candidates.json"

    _save_progress(
        {
            "running": True,
            "action": "spider",
            "phase": "discover",
            "percent": 2,
            "message": "Discovering detail candidates...",
            "started_at": start_time.isoformat(),
            "mode": "pipeline",
            "run_id": ts,
            "group": normalized_group,
            "sites": selected_names,
            "processed_candidates": 0,
            "total_candidates": 0,
            "workers": {},
        }
    )

    selected_arg = ",".join(selected_names)
    discover_start = datetime.now()
    discover_args = [
        sys.executable,
        str(SPIDER_FILE),
        "run",
        "--mode",
        mode,
        "--since-days",
        str(since_days),
        "--sites",
        selected_arg,
        "--phase",
        "discover",
        "--candidates-out",
        str(candidates_file),
        "--output-file",
        str(discover_output),
        "--report-file",
        str(discover_report),
        "--garble-report-file",
        str(discover_garble),
        "--progress-file",
        str(discover_progress),
        "--progress-group",
        "discover",
    ]
    code, _ = _run_discover_with_progress(
        discover_args,
        BASE_DIR,
        discover_progress,
        start_time.isoformat(),
        ts,
        normalized_group,
        selected_names,
    )
    discover_end = datetime.now()
    if code != 0:
        _save_progress(
            {
                "running": False,
                "action": "spider",
                "phase": "failed",
                "percent": 5,
                "message": f"Discover stage failed (code={code}).",
                "finished_at": datetime.now().isoformat(),
                "group": normalized_group,
                "sites": selected_names,
            }
        )
        _release_own_spider_lock()
        return code

    candidates = _safe_load_json(candidates_file, [])
    if not isinstance(candidates, list):
        candidates = []
    original_candidates = len(candidates)
    candidates, dedupe_removed = _dedupe_candidates(candidates)

    incremental_enabled = os.getenv("GAME_INFO_INCREMENTAL_DETAIL", "1").strip().lower() not in {"0", "false", "no", "off"}
    lookback_files = _to_int_env("GAME_INFO_INCREMENTAL_LOOKBACK_FILES", 3, min_value=1)
    skipped_incremental = 0
    if incremental_enabled:
        candidates, skipped_incremental = _filter_incremental_candidates(candidates, selected_names, lookback_files)
    candidates_file.write_text(json.dumps(candidates, ensure_ascii=False, indent=2), encoding="utf-8")
    site_candidate_weights: dict[str, int] = defaultdict(int)
    for row in candidates:
        if not isinstance(row, dict):
            continue
        site_name = str(row.get("site_name", "")).strip()
        if site_name:
            site_candidate_weights[site_name] += 1

    static_sites = [s.get("name", "") for s in selected if s.get("render_mode") != "playwright" and s.get("name")]
    playwright_sites = [s.get("name", "") for s in selected if s.get("render_mode") == "playwright" and s.get("name")]
    group_specs = _group_sites(static_sites, playwright_sites, dict(site_candidate_weights))

    _save_progress(
        {
            "running": True,
            "action": "spider",
            "phase": "detail",
            "percent": 30,
            "message": "Detail stage started.",
            "group": normalized_group,
            "sites": selected_names,
            "discover_candidates_total": original_candidates,
            "discover_dedupe_removed": dedupe_removed,
            "incremental_enabled": incremental_enabled,
            "incremental_skipped": skipped_incremental,
            "processed_candidates": 0,
            "total_candidates": len(candidates),
            "workers": {},
        }
    )

    detail_start = datetime.now()
    worker_procs: list[dict[str, Any]] = []
    detail_total_candidates = 0
    detail_shard_threshold = _to_int_env("GAME_INFO_DETAIL_SHARD_THRESHOLD", 450, min_value=120)
    detail_max_shards_per_group = _to_int_env("GAME_INFO_DETAIL_MAX_SHARDS_PER_GROUP", 2, min_value=1)
    for group_name, group_sites in group_specs:
        group_candidates = _site_candidates(candidates, group_sites)
        if not group_candidates:
            continue
        shard_count = 1
        if detail_max_shards_per_group > 1 and len(group_candidates) > detail_shard_threshold:
            shard_count = min(
                detail_max_shards_per_group,
                (len(group_candidates) + detail_shard_threshold - 1) // detail_shard_threshold,
            )
        shards = _split_candidates(group_candidates, shard_count)
        if len(shards) > 1:
            _safe_print(
                f"[PIPELINE] split group={group_name} candidates={len(group_candidates)} into {len(shards)} shards"
            )
        for idx, shard_candidates in enumerate(shards, start=1):
            worker_name = group_name if len(shards) == 1 else f"{group_name}_s{idx}"
            group_candidates_file = temp_dir / f"{worker_name}_candidates.json"
            group_candidates_file.write_text(
                json.dumps(shard_candidates, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            group_progress = temp_dir / f"{worker_name}_progress.json"
            group_output = temp_dir / f"{worker_name}_output.json"
            group_report = temp_dir / f"{worker_name}_report.json"
            group_garble = temp_dir / f"{worker_name}_garble.json"
            detail_total_candidates += len(shard_candidates)
            args = [
                sys.executable,
                str(SPIDER_FILE),
                "run",
                "--mode",
                mode,
                "--since-days",
                str(since_days),
                "--sites",
                ",".join(group_sites),
                "--phase",
                "detail",
                "--candidates-in",
                str(group_candidates_file),
                "--output-file",
                str(group_output),
                "--report-file",
                str(group_report),
                "--garble-report-file",
                str(group_garble),
                "--progress-file",
                str(group_progress),
                "--progress-group",
                worker_name,
                "--progress-total",
                str(len(shard_candidates)),
            ]
            proc = _launch_detail_worker(worker_name, args, BASE_DIR)
            worker_procs.append(
                {
                    "name": worker_name,
                    "sites": group_sites,
                    "candidates": len(shard_candidates),
                    "progress": group_progress,
                    "output": group_output,
                    "report": group_report,
                    "proc": proc,
                }
            )

    worker_item_files: list[Path] = []
    worker_report_files: list[Path] = [discover_report]
    worker_status: list[dict[str, Any]] = []
    soft_failed_workers: list[dict[str, Any]] = []
    max_rc = 0
    stall_seconds = _to_int_env("GAME_INFO_WORKER_STALL_SECONDS", 420, min_value=120)
    stall_warn_seconds = _to_int_env("GAME_INFO_WORKER_STALL_WARN_SECONDS", 180, min_value=60)
    if stall_warn_seconds >= stall_seconds:
        stall_warn_seconds = max(60, stall_seconds - 60)
    stall_fast_forward_seconds = _to_int_env("GAME_INFO_STALL_FAST_FORWARD_SECONDS", 240, min_value=120)
    if stall_fast_forward_seconds >= stall_seconds:
        stall_fast_forward_seconds = max(120, stall_seconds - 60)
    finished_exit_grace_seconds = _to_int_env("GAME_INFO_WORKER_FINISHED_EXIT_GRACE_SECONDS", 90, min_value=15)
    last_heartbeat_at: dict[str, float] = {}
    last_heartbeat_marker: dict[str, str] = {}
    last_processed: dict[str, int] = {}
    finished_seen_at: dict[str, float] = {}
    stalled_workers: set[str] = set()
    finished_hang_terminated_workers: set[str] = set()
    now_ts = time.time()
    last_total_progress_at = now_ts
    last_total_progress_value = 0
    for worker in worker_procs:
        name = str(worker["name"])
        last_heartbeat_at[name] = now_ts
        last_heartbeat_marker[name] = ""
        last_processed[name] = 0

    if not worker_procs:
        _save_progress(
            {
                "running": True,
                "action": "spider",
                "phase": "merge",
                "percent": 95,
                "message": "No detail workers needed.",
                "group": normalized_group,
                "sites": selected_names,
                "processed_candidates": 0,
                "total_candidates": detail_total_candidates,
                "workers": {},
            }
        )

    while worker_procs:
        loop_now = time.time()
        running_count = 0
        processed_total = 0
        workers_view: dict[str, Any] = {}
        stalled_warn_workers: list[tuple[str, int]] = []
        stalled_warn_names: set[str] = set()
        active_incomplete_names: set[str] = set()
        for worker in worker_procs:
            proc: subprocess.Popen[str] = worker["proc"]
            prog = _read_worker_progress(worker["progress"])
            total = int(prog.get("total", worker["candidates"]))
            processed = int(prog.get("processed", 0))
            progress_finished = bool(prog.get("finished", False))
            logically_finished = progress_finished or (total > 0 and processed >= total)
            processed_total += min(processed, total if total > 0 else processed)
            done = proc.poll() is not None
            worker_name = str(worker["name"])
            prev_processed = last_processed.get(worker_name, 0)
            if processed > prev_processed:
                last_processed[worker_name] = processed
                last_heartbeat_at[worker_name] = loop_now
            hb_marker = str(prog.get("updated_at", "")).strip() if isinstance(prog, dict) else ""
            if hb_marker and hb_marker != last_heartbeat_marker.get(worker_name, ""):
                hb_ts = _parse_iso_ts(hb_marker)
                if hb_ts is None:
                    hb_ts = loop_now
                last_heartbeat_at[worker_name] = max(float(last_heartbeat_at.get(worker_name, loop_now)), float(hb_ts))
                last_heartbeat_marker[worker_name] = hb_marker
            if logically_finished and worker_name not in finished_seen_at:
                finished_seen_at[worker_name] = loop_now
            stalled = False
            finalizing_hang = False
            heartbeat_age = 0
            if not done:
                if logically_finished:
                    finished_elapsed = loop_now - float(finished_seen_at.get(worker_name, loop_now))
                    if finished_elapsed >= float(finished_exit_grace_seconds):
                        finalizing_hang = True
                        finished_hang_terminated_workers.add(worker_name)
                        _safe_print(
                            f"[PIPELINE] worker={worker_name} already finished by progress "
                            f"but not exited for {int(finished_elapsed)}s, terminating."
                        )
                        _terminate_process(proc)
                        done = proc.poll() is not None
                else:
                    # Only treat a worker as stalled when it is still not finished logically.
                    active_incomplete_names.add(worker_name)
                    elapsed = loop_now - float(last_heartbeat_at.get(worker_name, loop_now))
                    heartbeat_age = int(max(0, elapsed))
                    if elapsed >= float(stall_warn_seconds):
                        stalled_warn_workers.append((worker_name, heartbeat_age))
                        stalled_warn_names.add(worker_name)
                    if elapsed >= float(stall_seconds):
                        stalled = True
                        stalled_workers.add(worker_name)
                        _safe_print(
                            f"[PIPELINE] worker={worker_name} no heartbeat for {int(elapsed)}s "
                            f"(processed={processed}, total={total}), terminating."
                        )
                        _terminate_process(proc)
                        done = proc.poll() is not None
            if not done:
                running_count += 1
            state = "done" if done else "running"
            if not done and logically_finished:
                state = "finalizing"
            if finalizing_hang:
                state = "finalizing_hang"
            if stalled:
                state = "stalled"
            elif (not done) and (not logically_finished) and heartbeat_age >= int(stall_warn_seconds):
                state = "stalled_warn"
            workers_view[worker["name"]] = {
                "sites": worker["sites"],
                "processed": processed,
                "total": total,
                "state": state,
                "heartbeat_age_seconds": heartbeat_age,
            }

        if processed_total > last_total_progress_value:
            last_total_progress_value = processed_total
            last_total_progress_at = loop_now
        total_idle_seconds = int(max(0, loop_now - last_total_progress_at))

        # Fast-forward: if all incomplete workers are already in stalled_warn and no total progress
        # for a while, terminate them early instead of waiting for full stall timeout.
        if (
            active_incomplete_names
            and stalled_warn_names
            and stalled_warn_names == active_incomplete_names
            and total_idle_seconds >= int(stall_fast_forward_seconds)
        ):
            _safe_print(
                f"[PIPELINE] all incomplete workers stalled for {total_idle_seconds}s "
                f"(warn={stall_warn_seconds}s, stop={stall_seconds}s); fast-forward terminating."
            )
            for worker in worker_procs:
                worker_name = str(worker["name"])
                if worker_name not in active_incomplete_names:
                    continue
                proc: subprocess.Popen[str] = worker["proc"]
                if proc.poll() is None:
                    stalled_workers.add(worker_name)
                    _terminate_process(proc)
            # Refresh running count in next iteration.

        if detail_total_candidates > 0:
            detail_percent = min(100, int((processed_total * 100) / detail_total_candidates))
            overall_percent = min(98, 30 + int(detail_percent * 0.7))
        else:
            overall_percent = 95
        detail_message = f"Detail processing {processed_total}/{detail_total_candidates}"
        if stalled_warn_workers:
            top = sorted(stalled_warn_workers, key=lambda x: x[1], reverse=True)[:3]
            names = ",".join([name for name, _ in top])
            max_age = top[0][1]
            detail_message += f" | suspect stalled: {names} ({max_age}s no heartbeat, auto-stop={stall_seconds}s)"
            if total_idle_seconds >= int(stall_fast_forward_seconds):
                detail_message += f", fast-forward={stall_fast_forward_seconds}s"
        _save_progress(
            {
                "running": True,
                "action": "spider",
                "phase": "detail",
                "percent": overall_percent,
                "message": detail_message,
                "group": normalized_group,
                "sites": selected_names,
                "processed_candidates": processed_total,
                "total_candidates": detail_total_candidates,
                "workers": workers_view,
            }
        )
        if running_count == 0:
            break
        time.sleep(1.0)

    for worker in worker_procs:
        proc: subprocess.Popen[str] = worker["proc"]
        out, _ = proc.communicate()
        rc_raw = int(proc.returncode or 0)
        rc = rc_raw
        worker_name = str(worker["name"])
        if worker_name in finished_hang_terminated_workers and rc_raw != 0:
            rc = 0
        elif worker_name in stalled_workers and rc_raw != 0:
            prog = _read_worker_progress(worker["progress"])
            processed = int(prog.get("processed", 0)) if isinstance(prog, dict) else 0
            total = int(prog.get("total", worker["candidates"])) if isinstance(prog, dict) else int(worker["candidates"])
            has_partial_progress = processed > 0
            has_partial_output = bool(worker["output"].exists() and worker["output"].stat().st_size > 2)
            # Downgrade stalled workers to soft-fail so one hanging site group does not fail the whole daily run.
            if has_partial_progress or has_partial_output:
                rc = 0
                soft_failed_workers.append(
                    {
                        "group": worker_name,
                        "reason": "stalled_timeout",
                        "processed": processed,
                        "total": total,
                        "output_exists": has_partial_output,
                    }
                )
        max_rc = max(max_rc, rc)
        if out.strip():
            _safe_print(f"[PIPELINE][{worker['name']}]")
            _safe_print(out.rstrip())
        worker_item_files.append(worker["output"])
        worker_report_files.append(worker["report"])
        worker_status.append(
            {
                "group": worker["name"],
                "sites": worker["sites"],
                "returncode": rc,
                "returncode_raw": rc_raw,
                "candidates": worker["candidates"],
                "stalled_terminated": worker["name"] in stalled_workers,
                "finished_hang_terminated": worker["name"] in finished_hang_terminated_workers,
            }
        )

    detail_end = datetime.now()
    if max_rc != 0:
        _save_progress(
            {
                "running": True,
                "action": "spider",
                "phase": "merge",
                "percent": 98,
                "message": "Merging partial outputs after worker failure...",
                "group": normalized_group,
                "sites": selected_names,
            }
        )
        merged_items = _merge_items(worker_item_files, final_output)
        pipeline_meta = {
            "mode": "A+B",
            "status": "failed_partial",
            "discover_candidates_total": original_candidates,
            "discover_candidates_after_dedupe": original_candidates - dedupe_removed,
            "discover_dedupe_removed": dedupe_removed,
            "discover_candidates": len(candidates),
            "incremental_enabled": incremental_enabled,
            "incremental_skipped": skipped_incremental,
            "detail_shard_threshold": detail_shard_threshold,
            "detail_max_shards_per_group": detail_max_shards_per_group,
            "detail_workers_launched": len(worker_status),
            "workers": worker_status,
            "soft_failed_workers": soft_failed_workers,
            "phase_timings": {
                "discover_seconds": (discover_end - discover_start).total_seconds(),
                "detail_seconds": (detail_end - detail_start).total_seconds(),
                "total_seconds": (datetime.now() - start_time).total_seconds(),
            },
        }
        _merge_reports(worker_report_files, final_report, start_time, pipeline_meta)
        _write_final_garble(final_garble, final_report)
        _save_progress(
            {
                "running": False,
                "action": "spider",
                "phase": "failed",
                "percent": 99,
                "message": f"Detail workers failed (max_rc={max_rc}).",
                "group": normalized_group,
                "sites": selected_names,
                "output_file": str(final_output),
                "report_file": str(final_report),
                "garble_file": str(final_garble),
                "partial_kept_items": merged_items,
                "finished_at": datetime.now().isoformat(),
            }
        )
        _release_own_spider_lock()
        return max_rc

    _save_progress(
        {
            "running": True,
            "action": "spider",
            "phase": "merge",
            "percent": 98,
            "message": "Merging outputs...",
            "group": normalized_group,
            "sites": selected_names,
        }
    )
    merged_items = _merge_items(worker_item_files, final_output)
    pipeline_meta = {
        "mode": "A+B",
        "status": "ok",
        "discover_candidates_total": original_candidates,
        "discover_candidates_after_dedupe": original_candidates - dedupe_removed,
        "discover_dedupe_removed": dedupe_removed,
        "discover_candidates": len(candidates),
        "incremental_enabled": incremental_enabled,
        "incremental_skipped": skipped_incremental,
        "detail_shard_threshold": detail_shard_threshold,
        "detail_max_shards_per_group": detail_max_shards_per_group,
        "detail_workers_launched": len(worker_status),
        "workers": worker_status,
        "soft_failed_workers": soft_failed_workers,
        "phase_timings": {
            "discover_seconds": (discover_end - discover_start).total_seconds(),
            "detail_seconds": (detail_end - detail_start).total_seconds(),
            "total_seconds": (datetime.now() - start_time).total_seconds(),
        },
    }
    _merge_reports(worker_report_files, final_report, start_time, pipeline_meta)
    _write_final_garble(final_garble, final_report)

    done_message = f"Pipeline completed, kept items={merged_items}."
    if soft_failed_workers:
        done_message += f" Partial groups={len(soft_failed_workers)} (stalled timeout)."
    _save_progress(
        {
            "running": False,
            "action": "spider",
            "phase": "done",
            "percent": 100,
            "message": done_message,
            "group": normalized_group,
            "sites": selected_names,
            "processed_candidates": detail_total_candidates,
            "total_candidates": detail_total_candidates,
            "output_file": str(final_output),
            "report_file": str(final_report),
            "garble_file": str(final_garble),
            "soft_failed_workers": soft_failed_workers,
            "finished_at": datetime.now().isoformat(),
        }
    )

    print("\nPipeline finished.")
    print(f"Data file: {final_output}")
    print(f"Report file: {final_report}")
    print(f"Garble report: {final_garble}")
    print(f"[PIPELINE] kept items total: {merged_items}")
    _release_own_spider_lock()
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="A+B pipeline for game spider")
    parser.add_argument("--config", "-c", default=str(CONFIG_FILE), help="Config file path")
    subparsers = parser.add_subparsers(dest="command")
    run_parser = subparsers.add_parser("run", help="Run pipeline")
    run_parser.add_argument("--mode", choices=["daily", "test"], default="daily")
    run_parser.add_argument("--since-days", type=int, default=3)
    run_parser.add_argument("--sites", default="all", help="all or comma-separated site names")
    run_parser.add_argument("--group", default="daily", help="daily / cn-only / en-only")

    args = parser.parse_args()
    if args.command != "run":
        parser.print_help()
        return
    rc = run_pipeline(args.config, args.mode, args.since_days, args.sites, args.group)
    raise SystemExit(rc)


if __name__ == "__main__":
    main()
