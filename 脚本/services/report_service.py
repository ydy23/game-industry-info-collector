from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from . import ai_service, ranking_service


def _base_dir() -> Path:
    return Path(__file__).resolve().parents[2]


def _data_dir() -> Path:
    return _base_dir() / "原始数据"


def _config_dir() -> Path:
    return _base_dir() / "配置文件"


def latest_report(prefix: str) -> dict[str, Any] | None:
    data_dir = _data_dir()
    if not data_dir.exists():
        return None
    files = sorted(data_dir.glob(f"{prefix}_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        return None
    try:
        return json.loads(files[0].read_text(encoding="utf-8"))
    except Exception:
        return {"_error": "invalid_json", "_path": str(files[0])}


def latest_report_path(prefix: str) -> Path | None:
    data_dir = _data_dir()
    if not data_dir.exists():
        return None
    files = sorted(data_dir.glob(f"{prefix}_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0] if files else None


def latest_data_items() -> list[dict[str, Any]]:
    path = latest_report_path("game_industry_data")
    if not path:
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(payload, list):
        return []
    rows = [row for row in payload if isinstance(row, dict)]
    return ai_service.merge_latest_ai(rows, path.name)


def _latest_items_by_prefix(prefix: str, prefer_non_empty: bool = True) -> tuple[list[dict[str, Any]], Path | None]:
    data_dir = _data_dir()
    if not data_dir.exists():
        return [], None
    files = sorted(data_dir.glob(f"{prefix}_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        return [], None

    if not prefer_non_empty:
        path = files[0]
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            return [], path
        if not isinstance(payload, list):
            return [], path
        rows = [row for row in payload if isinstance(row, dict)]
        return ai_service.merge_latest_ai(rows, path.name), path

    fallback_path: Path | None = files[0]
    for path in files:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            if fallback_path is None:
                fallback_path = path
            continue
        if not isinstance(payload, list):
            if fallback_path is None:
                fallback_path = path
            continue
        rows = [row for row in payload if isinstance(row, dict)]
        if rows:
            return ai_service.merge_latest_ai(rows, path.name), path
        if fallback_path is None:
            fallback_path = path

    return [], fallback_path


def _prefix_ranked_view_ids(view: dict[str, Any], prefix: str) -> dict[str, Any]:
    safe_prefix = str(prefix or "").strip()
    if not safe_prefix:
        return view

    items_by_tag = view.get("items_by_tag", {})
    if isinstance(items_by_tag, dict):
        for _, rows in items_by_tag.items():
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                row_id = str(row.get("id", "") or "").strip()
                if row_id:
                    row["id"] = f"{safe_prefix}-{row_id}"

    timeline = view.get("timeline", [])
    if isinstance(timeline, list):
        for row in timeline:
            if not isinstance(row, dict):
                continue
            row_id = str(row.get("id", "") or "").strip()
            if row_id:
                row["id"] = f"{safe_prefix}-{row_id}"
    return view


def _build_ranked_view(prefix: str, id_prefix: str = "") -> dict[str, Any]:
    rows, source_path = _latest_items_by_prefix(prefix, prefer_non_empty=True)
    config_path = _config_dir() / "spider_config_extended.json"
    rank_cfg = ranking_service.load_hidden_ranking_config(config_path)
    view = ranking_service.build_ranked_view(rows, rank_cfg)
    view["source_file"] = source_path.name if source_path else ""
    return _prefix_ranked_view_ids(view, id_prefix)


def build_ranked_report_view() -> dict[str, Any]:
    return _build_ranked_view("game_industry_data", id_prefix="main")


def _normalize_site_names(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    names: list[str] = []
    seen: set[str] = set()
    for raw in values:
        name = str(raw or "").strip()
        if not name:
            continue
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        names.append(name)
    return names


def _enabled_target_site_names() -> list[str]:
    config_path = _config_dir() / "spider_config_extended.json"
    if not config_path.exists():
        return []
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8-sig"))
    except Exception:
        return []
    rows = payload.get("target_websites", []) if isinstance(payload, dict) else []
    if not isinstance(rows, list):
        return []
    names: list[str] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        if not bool(row.get("enabled", True)):
            continue
        name = str(row.get("name", "") or "").strip()
        if not name:
            continue
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        names.append(name)
    return names


def _targeted_rows_grouped_by_site(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: list[dict[str, Any]] = []
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        item = dict(raw)
        site_name = str(item.get("platform", "") or "").strip() or "其他"
        item["final_tags"] = [site_name]
        grouped.append(item)
    return grouped


def _ordered_targeted_sites(rep: dict[str, Any]) -> list[str]:
    if not isinstance(rep, dict):
        return []
    request = rep.get("request", {})
    if not isinstance(request, dict):
        request = {}
    requested = _normalize_site_names(request.get("platforms"))
    if requested:
        return requested
    return _normalize_site_names(request.get("sites"))


def _apply_targeted_site_view_meta(view: dict[str, Any], rep: dict[str, Any]) -> dict[str, Any]:
    tags = view.get("tags", [])
    items_by_tag = view.get("items_by_tag", {})
    if not isinstance(tags, list) or not isinstance(items_by_tag, dict):
        return view

    requested_sites = _ordered_targeted_sites(rep)
    enabled_sites = _enabled_target_site_names()
    enabled_set = {name.lower() for name in enabled_sites}
    if enabled_set:
        requested_sites = [name for name in requested_sites if name.lower() in enabled_set]

    tag_counts: dict[str, int] = {}
    for row in tags:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name", "") or "").strip()
        if not name:
            continue
        if enabled_set and name.lower() not in enabled_set:
            continue
        tag_counts[name] = int(row.get("count", 0) or 0)

    if enabled_set:
        items_by_tag = {name: rows for name, rows in items_by_tag.items() if str(name).lower() in enabled_set}

    for site_name in requested_sites:
        items_by_tag.setdefault(site_name, [])
        tag_counts.setdefault(site_name, 0)

    extra_sites = [name for name in tag_counts.keys() if name not in requested_sites]
    ordered_names = list(requested_sites) + sorted(extra_sites, key=lambda value: value.lower())
    ordered_tags = [{"name": name, "count": int(tag_counts.get(name, 0))} for name in ordered_names if name]

    matched_sites = [name for name in requested_sites if int(tag_counts.get(name, 0)) > 0]
    missing_sites = [name for name in requested_sites if int(tag_counts.get(name, 0)) <= 0]

    site_stats = rep.get("site_stats", []) if isinstance(rep, dict) else []
    stats_map: dict[str, dict[str, Any]] = {}
    if isinstance(site_stats, list):
        for row in site_stats:
            if not isinstance(row, dict):
                continue
            site_name = str(row.get("site", "") or "").strip()
            if not site_name:
                continue
            stats_map[site_name] = row

    reason_labels = {
        "no_candidates": "无候选",
        "no_game_match": "无匹配",
        "platform_filtered": "平台过滤",
        "site_scope_filtered": "站点范围过滤",
        "no_date": "无日期",
        "out_of_range": "日期范围外",
        "core_guard_filtered": "核心词过滤",
        "filtered": "过滤",
        "unknown": "未知",
    }
    reason_labels.update(
        {
            "no_candidates": "无候选",
            "no_game_match": "有候选，但未匹配当前游戏",
            "platform_filtered": "平台过滤",
            "site_scope_filtered": "站点范围过滤",
            "no_date": "无日期",
            "out_of_range": "日期范围过滤",
            "core_guard_filtered": "核心词过滤",
            "filtered": "已过滤",
            "unknown": "未知",
        }
    )
    missing_reason_map: dict[str, str] = {}
    for name in missing_sites:
        row = stats_map.get(name)
        if not isinstance(row, dict):
            missing_reason_map[name] = reason_labels["no_candidates"]
            continue
        candidate_count = int(row.get("candidate_count", 0) or 0)
        kept = int(row.get("kept", 0) or 0)
        filtered = row.get("filtered", {}) if isinstance(row.get("filtered"), dict) else {}
        if candidate_count <= 0:
            missing_reason_map[name] = reason_labels["no_candidates"]
            continue
        if kept > 0:
            continue
        if int(filtered.get("no_game_match", 0) or 0) >= candidate_count:
            missing_reason_map[name] = reason_labels["no_game_match"]
        elif int(filtered.get("platform_filtered", 0) or 0) >= candidate_count:
            missing_reason_map[name] = reason_labels["platform_filtered"]
        elif int(filtered.get("site_scope_filtered", 0) or 0) >= candidate_count:
            missing_reason_map[name] = reason_labels["site_scope_filtered"]
        elif int(filtered.get("no_date", 0) or 0) >= candidate_count:
            missing_reason_map[name] = reason_labels["no_date"]
        elif int(filtered.get("out_of_range", 0) or 0) >= candidate_count:
            missing_reason_map[name] = reason_labels["out_of_range"]
        elif int(filtered.get("core_guard_filtered", 0) or 0) >= candidate_count:
            missing_reason_map[name] = reason_labels["core_guard_filtered"]
        else:
            missing_reason_map[name] = reason_labels["filtered"]

    view["tags"] = ordered_tags
    view["tag_count"] = len(ordered_tags)
    view["items_by_tag"] = items_by_tag
    view["group_label"] = "网站"
    view["requested_sites"] = requested_sites
    view["matched_sites"] = matched_sites
    view["missing_sites"] = missing_sites
    view["missing_site_reason_map"] = missing_reason_map
    view["missing_sites_detail"] = [
        {"name": name, "reason": missing_reason_map.get(name, reason_labels["unknown"])}
        for name in missing_sites
    ]
    return view


def build_targeted_ranked_report_view() -> dict[str, Any]:
    data_dir = _data_dir()
    rep = latest_report("targeted_report") or {}
    explicit_name = (
        str(((rep.get("output_files") or {}).get("data_file") if isinstance(rep, dict) else "") or "").strip()
    )
    explicit_path: Path | None = None
    if explicit_name:
        candidate = data_dir / explicit_name
        if candidate.exists():
            explicit_path = candidate

    if explicit_path is not None:
        try:
            payload = json.loads(explicit_path.read_text(encoding="utf-8"))
        except Exception:
            rows: list[dict[str, Any]] = []
        else:
            if isinstance(payload, list):
                rows = [row for row in payload if isinstance(row, dict)]
            else:
                rows = []
        merged = ai_service.merge_latest_ai(rows, explicit_path.name)
        merged = _targeted_rows_grouped_by_site(merged)
        config_path = _config_dir() / "spider_config_extended.json"
        rank_cfg = ranking_service.load_hidden_ranking_config(config_path)
        view = ranking_service.build_ranked_view(merged, rank_cfg)
        view["source_file"] = explicit_path.name
        view = _apply_targeted_site_view_meta(view, rep)
        return _prefix_ranked_view_ids(view, prefix="targeted")

    rows, source_path = _latest_items_by_prefix("targeted_data", prefer_non_empty=False)
    rows = _targeted_rows_grouped_by_site(rows)
    config_path = _config_dir() / "spider_config_extended.json"
    rank_cfg = ranking_service.load_hidden_ranking_config(config_path)
    view = ranking_service.build_ranked_view(rows, rank_cfg)
    view["source_file"] = source_path.name if source_path else ""
    view = _apply_targeted_site_view_meta(view, rep)
    return _prefix_ranked_view_ids(view, prefix="targeted")


def summarize_report(report: dict[str, Any] | None, prefix: str) -> str:
    if not report:
        return f"{prefix}: 暂无报告"
    if report.get("_error"):
        return f"{prefix}: JSON 解析失败（{report.get('_path')}）"
    if prefix == "send_report":
        return (
            f"send_report: 分组={report.get('group')} 总数={report.get('total_targets')} "
            f"成功={report.get('success_count')} 失败={report.get('failed_count')} "
            f"干跑={report.get('dry_run')} 完成时间={report.get('finished_at')}"
        )
    if prefix == "crawl_report":
        return f"crawl_report: 完成时间={report.get('finished_at', report.get('finished_at_local', 'n/a'))}"
    if prefix == "garble_report":
        return f"garble_report: 异常={report.get('issue_count', 'n/a')} 生成时间={report.get('generated_at', 'n/a')}"
    return f"{prefix}: {report.get('finished_at', 'n/a')}"


def report_bundle() -> dict[str, Any]:
    return {
        "crawl": latest_report("crawl_report"),
        "send": latest_report("send_report"),
        "garble": latest_report("garble_report"),
        "generated_at": datetime.now().isoformat(),
    }
