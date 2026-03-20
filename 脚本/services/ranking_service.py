from __future__ import annotations

import json
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any


BASE_DIR = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = BASE_DIR / "配置文件" / "spider_config_extended.json"

DEFAULT_HIDDEN_RANKING: dict[str, Any] = {
    "enabled": True,
    "recency_window_days": 7,
    "top_pinned_per_tag": 3,
    "weights": {
        "recency": 0.45,
        "source": 0.25,
        "keyword": 0.2,
        "quality": 0.1,
    },
    "source_weights": {
        "gamesindustry.biz": 1.0,
        "taptap": 0.9,
        "unity": 0.85,
        "steam": 0.8,
        "itch.io": 0.75,
    },
    "keyword_rules": [
        {"pattern": "融资", "weight": 1.0},
        {"pattern": "funding", "weight": 1.0},
        {"pattern": "收购", "weight": 0.9},
        {"pattern": "acquisition", "weight": 0.9},
        {"pattern": "裁员", "weight": 0.9},
        {"pattern": "layoff", "weight": 0.9},
        {"pattern": "政策", "weight": 0.8},
        {"pattern": "regulation", "weight": 0.8},
        {"pattern": "发行", "weight": 0.7},
        {"pattern": "launch", "weight": 0.7},
    ],
}


def _safe_float(value: Any, fallback: float = 0.0) -> float:
    try:
        return float(value)
    except Exception:
        return fallback


def _safe_int(value: Any, fallback: int = 0) -> int:
    try:
        return int(value)
    except Exception:
        return fallback


def _clamp(value: float, low: float = 0.0, high: float = 1.0) -> float:
    return max(low, min(high, value))


def _merge_dict(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _merge_dict(merged[key], value)  # type: ignore[arg-type]
        else:
            merged[key] = value
    return merged


def load_hidden_ranking_config(config_path: Path | None = None) -> dict[str, Any]:
    target = config_path or DEFAULT_CONFIG_PATH
    if not target.exists():
        return dict(DEFAULT_HIDDEN_RANKING)
    try:
        payload = json.loads(target.read_text(encoding="utf-8-sig"))
    except Exception:
        return dict(DEFAULT_HIDDEN_RANKING)
    user_cfg = payload.get("hidden_ranking", {}) if isinstance(payload, dict) else {}
    if not isinstance(user_cfg, dict):
        user_cfg = {}
    return _merge_dict(DEFAULT_HIDDEN_RANKING, user_cfg)


def _parse_date(value: str) -> date | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value).date()
    except Exception:
        return None


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _summary_text(text: str, max_len: int = 220) -> str:
    cleaned = _normalize_text(text)
    if len(cleaned) <= max_len:
        return cleaned
    return cleaned[:max_len] + "..."


def _extract_primary_tag(item: dict[str, Any]) -> str:
    tags = item.get("final_tags") or item.get("auto_tags") or item.get("tags") or []
    if not isinstance(tags, list):
        tags = []

    preferred_prefix = ("类型:", "平台:")
    for prefix in preferred_prefix:
        for raw in tags:
            if not isinstance(raw, str):
                continue
            if raw.startswith(prefix):
                value = raw.split(":", 1)[-1].strip()
                if value:
                    return value

    for raw in tags:
        if not isinstance(raw, str):
            continue
        value = raw.split(":", 1)[-1].strip() if ":" in raw else raw.strip()
        if value and value not in {"中文", "英文"}:
            return value

    platform = str(item.get("platform", "")).strip()
    return platform or "其他"


def _recency_score(source_date: str, window_days: int, now: date) -> float:
    parsed = _parse_date(source_date)
    if not parsed:
        return 0.2
    days = max(0, (now - parsed).days)
    if window_days <= 0:
        return 1.0
    return _clamp(1.0 - (days / float(window_days)))


def _source_score(platform: str, source_weights: dict[str, Any]) -> float:
    key = platform.strip().lower()
    if not key:
        return 0.5
    if key in source_weights:
        return _clamp(_safe_float(source_weights.get(key), 0.5))
    for src_key, weight in source_weights.items():
        if str(src_key).lower() in key:
            return _clamp(_safe_float(weight, 0.5))
    return 0.5


def _keyword_score(text: str, rules: list[dict[str, Any]]) -> float:
    haystack = text.lower()
    score = 0.0
    for rule in rules:
        pattern = str(rule.get("pattern", "")).strip().lower()
        if not pattern:
            continue
        weight = _safe_float(rule.get("weight"), 0.0)
        if pattern in haystack:
            score += weight
    return _clamp(score, 0.0, 2.0) / 2.0


def _quality_score(item: dict[str, Any]) -> float:
    base = _clamp(_safe_float(item.get("quality_score"), 0.5))
    fields = [
        str(item.get("title", "")).strip(),
        str(item.get("description", "")).strip(),
        str(item.get("canonical_url") or item.get("url") or "").strip(),
        str(item.get("source_date", "")).strip(),
    ]
    completeness = sum(1 for value in fields if value) / float(len(fields))
    return _clamp(base * 0.7 + completeness * 0.3)


def _is_invalid_numeric_taptap(platform: str, title: str) -> bool:
    if platform.strip().lower() != "taptap":
        return False
    return bool(re.fullmatch(r"\d{4,}", title.strip()))


def _weights(cfg: dict[str, Any]) -> dict[str, float]:
    raw = cfg.get("weights", {})
    if not isinstance(raw, dict):
        raw = {}
    merged = _merge_dict(DEFAULT_HIDDEN_RANKING["weights"], raw)
    return {
        "recency": _safe_float(merged.get("recency"), 0.45),
        "source": _safe_float(merged.get("source"), 0.25),
        "keyword": _safe_float(merged.get("keyword"), 0.2),
        "quality": _safe_float(merged.get("quality"), 0.1),
    }


def _keyword_rules(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    raw = cfg.get("keyword_rules", [])
    if not isinstance(raw, list):
        return list(DEFAULT_HIDDEN_RANKING["keyword_rules"])
    rows = [rule for rule in raw if isinstance(rule, dict)]
    return rows or list(DEFAULT_HIDDEN_RANKING["keyword_rules"])


def build_ranked_view(
    items: list[dict[str, Any]],
    cfg: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    config = _merge_dict(DEFAULT_HIDDEN_RANKING, cfg or {})
    ranking_enabled = bool(config.get("enabled", True))
    current_date = (now or datetime.now()).date()
    recency_window = max(1, _safe_int(config.get("recency_window_days"), 7))
    weights = _weights(config)
    source_weights = config.get("source_weights", {})
    if not isinstance(source_weights, dict):
        source_weights = {}
    rules = _keyword_rules(config)
    top_pinned = max(0, _safe_int(config.get("top_pinned_per_tag"), 3))

    tag_rows: dict[str, list[dict[str, Any]]] = {}
    timeline_rows: list[dict[str, Any]] = []
    serial = 0

    for raw in items:
        if not isinstance(raw, dict):
            continue
        url = str(raw.get("canonical_url") or raw.get("url") or "").strip()
        title = _normalize_text(str(raw.get("title", "") or ""))
        if not url or not title:
            continue
        platform = str(raw.get("platform", "") or "").strip()
        if _is_invalid_numeric_taptap(platform, title):
            continue

        serial += 1
        source_date = str(raw.get("source_date", "") or "").strip()
        raw_summary = str(raw.get("summary", "") or "").strip()
        raw_description = str(raw.get("description", "") or "").strip()
        summary = _summary_text(raw_summary or raw_description)
        if not summary:
            summary = "摘要暂缺，请查看原文链接。"
        combined = f"{title} {summary}".strip()

        recency = _recency_score(source_date, recency_window, current_date)
        source = _source_score(platform, source_weights)
        keyword = _keyword_score(combined, rules)
        quality = _quality_score(raw)
        priority = (
            recency * weights["recency"]
            + source * weights["source"]
            + keyword * weights["keyword"]
            + quality * weights["quality"]
        )
        if not ranking_enabled:
            priority = recency

        row = {
            "id": f"detail-{serial}",
            "title": title,
            "summary": summary,
            "url": url,
            "source_date": source_date,
            "platform": platform,
            "content_type": str(raw.get("content_type", "") or ""),
            "tag": _extract_primary_tag(raw),
            "_priority": round(priority, 6),
        }
        if isinstance(raw.get("ai_insight"), dict):
            row["ai_insight"] = dict(raw.get("ai_insight"))
        tag_rows.setdefault(row["tag"], []).append(row)
        timeline_rows.append(row)

    def sort_key(row: dict[str, Any]) -> tuple[float, str, str]:
        return (
            -_safe_float(row.get("_priority"), 0.0),
            str(row.get("source_date", "")),
            str(row.get("title", "")),
        )

    for tag, rows in tag_rows.items():
        rows.sort(key=sort_key)
        for index, row in enumerate(rows):
            row["pinned"] = index < top_pinned

    tag_stats: list[tuple[str, int, float]] = []
    for tag, rows in tag_rows.items():
        max_priority = max((_safe_float(row.get("_priority"), 0.0) for row in rows), default=0.0)
        tag_stats.append((tag, len(rows), max_priority))
    tag_stats.sort(key=lambda x: (-x[2], -x[1], x[0]))

    ordered_tags = [{"name": tag, "count": count} for tag, count, _ in tag_stats]
    ordered_items: dict[str, list[dict[str, Any]]] = {}
    for tag, _, _ in tag_stats:
        rows = []
        for row in tag_rows.get(tag, []):
            clean = dict(row)
            clean.pop("_priority", None)
            rows.append(clean)
        ordered_items[tag] = rows

    timeline_rows.sort(key=sort_key)
    timeline = []
    for row in timeline_rows:
        clean = dict(row)
        clean.pop("_priority", None)
        timeline.append(clean)

    return {
        "generated_at": datetime.now().isoformat(),
        "total_items": len(timeline),
        "tag_count": len(ordered_tags),
        "ranking_enabled": ranking_enabled,
        "top_pinned_per_tag": top_pinned,
        "tags": ordered_tags,
        "items_by_tag": ordered_items,
        "timeline": timeline,
    }
