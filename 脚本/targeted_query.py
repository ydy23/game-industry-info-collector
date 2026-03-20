#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import html
import importlib.util
import json
import mimetypes
import os
import re
import smtplib
import ssl
import subprocess
import sys
import tempfile
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path
from typing import Any
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import quote_plus, unquote, urljoin, urlparse, urlunparse
import xml.etree.ElementTree as ET

from services import ai_config_service, config_service

try:
    from rapidfuzz.fuzz import token_set_ratio as _token_set_ratio
except Exception:  # pragma: no cover
    _token_set_ratio = None


BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "原始数据"
CONFIG_DIR = BASE_DIR / "配置文件"
SPIDER_SCRIPT = BASE_DIR / "脚本" / "test_extended_spider.py"


_GAME_ALIAS_RULES: dict[str, list[str]] = {
    "\u8f90\u5c043": ["fallout 3", "fallout3"],
    "\u8f90\u5c04": ["fallout"],
    "fallout 3": ["fallout3", "\u8f90\u5c043"],
    "fallout3": ["fallout 3", "\u8f90\u5c043"],
}

_EDITION_SYNONYM_RULES: list[tuple[re.Pattern[str], list[str]]] = [
    (
        re.compile(r"(?i)(?:\bremaster(?:ed)?\b|\bremake\b)"),
        ["remaster", "remastered", "\u91cd\u5236\u7248", "\u91cd\u5236", "\u590d\u523b\u7248", "\u590d\u523b"],
    ),
    (
        re.compile(r"(?:\u91cd\u5236\u7248|\u91cd\u5236|\u590d\u523b\u7248|\u590d\u523b)"),
        ["\u91cd\u5236\u7248", "\u91cd\u5236", "\u590d\u523b\u7248", "\u590d\u523b", "remaster", "remastered"],
    ),
]

_TARGETED_SEARCH_EXCLUDED_PLATFORMS = set()

_TARGETED_SEARCH_NOISE_PATTERNS = [
    re.compile(r"(?i)\bfree download\b"),
    re.compile(r"(?i)\bdownloads?\b"),
    re.compile(r"(?i)\bmods?\b"),
    re.compile(r"(?i)\badult\b"),
    re.compile(r"(?i)\bwalkthrough\b"),
    re.compile(r"(?i)\btrainer\b"),
    re.compile(r"(?i)\bcollection\b"),
    re.compile(r"(?i)\bcheat\b"),
]

_SITE_HISTORY_SEARCH_URLS: dict[str, list[str]] = {
    "3dm": [
        "https://so.3dmgame.com/?keyword={q}",
        "https://www.3dmgame.com/search/?keyword={q}",
    ],
    "gamersky": [
        "https://so.gamersky.com/all/news?s={q}&type=time&sort=des",
        "https://so.gamersky.com/all/news?s={q}",
        "https://so.gamersky.com/?s={q}&type=time&sort=des",
        "https://so.gamersky.com/?s={q}",
    ],
    "youxichaguan": [
        "https://youxichaguan.com/?s={q}",
        "https://youxichaguan.com/search/{q}",
    ],
    "gamelook": [
        "https://www.gamelook.com.cn/?s={q}",
        "https://www.gamelook.com.cn/?s={q}&cat=0",
    ],
    "youxituoluo": [
        "https://www.youxituoluo.com/?s={q}",
        "https://www.youxituoluo.com/search/{q}",
    ],
}

_GAME_CONTEXT_HINTS = [
    "game",
    "gaming",
    "games",
    "steam",
    "xbox",
    "playstation",
    "ps5",
    "ps4",
    "switch",
    "nintendo",
    "dlc",
    "rpg",
    "mmo",
    "taptap",
    "gamer",
    "gamersky",
    "3dmgame",
    "gamelook",
    "youxichaguan",
    "fallout",
    "elden ring",
    "resident evil",
    "monster hunter",
    "final fantasy",
]

_NON_GAME_HINTS = [
    "iphone",
    "ipad",
    "macbook",
    "windows",
    "tesla",
    "electric car",
    "chip",
    "cpu",
    "gpu",
    "movie",
    "tv",
    "box office",
    "celebrity",
    "banana",
    "stock",
]

_SITE_SCOPE_URL_PATTERNS: dict[str, list[str]] = {
    "3dm": [
        r"^https?://(?:www\.)?3dmgame\.com/news/\d{6}/\d+\.html$",
        r"^https?://(?:www\.)?3dmgame\.com/news/\d{6}/\d+$",
    ],
    "gamersky": [
        r"^https?://(?:www\.|i\.)?gamersky\.com/news/\d+/\d+\.shtml$",
        r"^https?://(?:wap\.)?gamersky\.com/news/\d+/\d+\.shtml$",
    ],
    "youxichaguan": [
        r"^https?://(?:www\.)?youxichaguan\.com/archives/\d+/?$",
    ],
    "gamelook": [
        r"^https?://(?:www\.)?gamelook\.com\.cn/\d{4}/\d{2}/\d+/?$",
        r"^https?://(?:www\.)?gamelook\.com\.cn/\d{4}/\d{2}/\d+\.html$",
    ],
}

_TARGETED_SEARCH_SITE_DOMAINS: dict[str, list[str]] = {
    "3dm": ["3dmgame.com"],
    "游民星空": ["gamersky.com"],
    "ign": ["ign.com"],
    "pc gamer": ["pcgamer.com"],
    "gamesindustry.biz": ["gamesindustry.biz"],
    "game developer": ["gamedeveloper.com"],
    "pocketgamer.biz": ["pocketgamer.biz"],
    "游戏茶馆": ["youxichaguan.com"],
    "游戏陀螺": ["youxituoluo.com"],
    "gamelook": ["gamelook.com.cn"],
    "newzoo": ["newzoo.com"],
}

_TARGETED_EXPANDED_MEDIA_DOMAINS: dict[str, list[str]] = {
    "ign": [
        "gamespot.com",
        "gamesradar.com",
        "eurogamer.net",
        "polygon.com",
        "videogameschronicle.com",
    ],
    "pc gamer": [
        "pcgamesn.com",
        "tweaktown.com",
        "pushsquare.com",
        "rockpapershotgun.com",
    ],
    "gamesindustry.biz": [
        "venturebeat.com",
        "windowscentral.com",
        "yahoo.com",
        "msn.com",
    ],
    "game developer": [
        "gamasutra.com",
        "develop-online.net",
    ],
}

_TARGETED_CJK_SEARCH_DOMAINS = {
    "3dmgame.com",
    "gamersky.com",
    "youxichaguan.com",
    "youxituoluo.com",
    "gamelook.com.cn",
}

_TARGETED_UNICODE_ESCAPE_RE = re.compile(r"\\u([0-9a-fA-F]{4})|\\U([0-9a-fA-F]{8})")
_TARGETED_FORBIDDEN_ESCAPE_RE = re.compile(r"\\u[0-9a-fA-F]{4}|\\U[0-9a-fA-F]{8}")
_TARGETED_ESCAPE_TOKEN_RE = re.compile(r"\\u[0-9a-fA-F]{4}|\\U[0-9a-fA-F]{8}")
_TARGETED_GARBLED_HINT_TOKENS = [
    "娓",
    "鏄",
    "锛",
    "銆",
    "鈥",
    "鏈",
    "鍙",
    "鐨",
    "鏌ョ湅",
    "璇︽儏",
    "鍘熸枃",
]
_TARGETED_NORMALIZE_FIELDS = (
    "platform",
    "title",
    "summary",
    "description",
    "source_date",
    "targeted_match_token",
)



def _progress_path(path_arg: str | None = None) -> Path:
    if path_arg:
        return Path(path_arg).resolve()
    return DATA_DIR / ".targeted_progress.json"


def _save_progress(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = dict(payload)
    data["updated_at"] = datetime.now().isoformat()
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _load_dotenv() -> None:
    env_file = BASE_DIR / ".env"
    if not env_file.exists():
        return
    try:
        lines = env_file.read_text(encoding="utf-8-sig", errors="ignore").splitlines()
    except Exception:
        return
    for raw in lines:
        line = str(raw).strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def _read_text_with_fallbacks(path: Path) -> str | None:
    for encoding in ("utf-8", "utf-8-sig", "gb18030", "gbk", "big5"):
        try:
            return path.read_text(encoding=encoding)
        except Exception:
            continue
    return None


def _clean_targeted_text(value: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(str(value or ""))).strip()


def _decode_targeted_unicode_escapes(text: str) -> str:
    if not text:
        return ""

    def replace_match(match: re.Match[str]) -> str:
        code = match.group(1) or match.group(2)
        try:
            return chr(int(code, 16))
        except Exception:
            return ""

    return _TARGETED_UNICODE_ESCAPE_RE.sub(replace_match, text)


def _targeted_garbled_score(text: str) -> float:
    if not text:
        return 0.0
    lowered = text.lower()
    token_hits = sum(lowered.count(token.lower()) for token in _TARGETED_GARBLED_HINT_TOKENS)
    replacement_hits = text.count("�")
    escaped_hits = len(_TARGETED_UNICODE_ESCAPE_RE.findall(text))
    cjk_count = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    if cjk_count <= 0:
        return float(replacement_hits + escaped_hits + token_hits)
    return (token_hits * 1.0 + replacement_hits * 2.0 + escaped_hits * 2.0) / cjk_count


def _targeted_detect_garbled_text(text: str) -> dict[str, Any]:
    if not text:
        return {"has_garbled": False, "score": 0.0, "reasons": []}
    reasons: list[str] = []
    score = _targeted_garbled_score(text)
    if "�" in text:
        reasons.append("replacement_char")
    if _TARGETED_UNICODE_ESCAPE_RE.search(text):
        reasons.append("unicode_escape")
    if any(token in text for token in _TARGETED_GARBLED_HINT_TOKENS):
        reasons.append("mojibake_token")
    if score >= 0.2:
        reasons.append("garbled_score")
    return {
        "has_garbled": bool(reasons),
        "score": round(score, 4),
        "reasons": reasons,
    }


def _targeted_sanitize_garbled_text(text: str) -> str:
    if not text:
        return ""

    cleaned = str(text)
    tokens = _TARGETED_ESCAPE_TOKEN_RE.findall(cleaned)
    if tokens and len(tokens) != len(set(tokens)):
        for token in set(tokens):
            cleaned = cleaned.replace(token, "")

    cleaned = _decode_targeted_unicode_escapes(cleaned)
    cleaned = _TARGETED_FORBIDDEN_ESCAPE_RE.sub("", cleaned)
    cleaned = cleaned.replace("�", "")
    base_score = _targeted_garbled_score(cleaned)

    for source_encoding, target_encoding in (("gb18030", "utf-8"), ("latin-1", "utf-8")):
        try:
            candidate = cleaned.encode(source_encoding).decode(target_encoding)
            if candidate and _targeted_garbled_score(candidate) < base_score:
                cleaned = candidate
                base_score = _targeted_garbled_score(cleaned)
        except Exception:
            continue

    for token in _TARGETED_GARBLED_HINT_TOKENS:
        cleaned = cleaned.replace(token, "")

    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if _targeted_garbled_score(cleaned) >= max(0.2, base_score):
        cleaned = re.sub(r"[^\w\s\u4e00-\u9fff\u3000-\u303f\uff00-\uffef.,:;!?()\[\]#/%&+\-\"'《》【】（）“”‘’。，、！？：；…·]", "", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = _TARGETED_FORBIDDEN_ESCAPE_RE.sub("", cleaned).replace("�", "")
    return _clean_targeted_text(cleaned)


def _normalize_targeted_text(value: Any) -> tuple[str, bool]:
    original = _clean_targeted_text(str(value or ""))
    if not original:
        return "", False
    detection = _targeted_detect_garbled_text(original)
    if not detection.get("has_garbled"):
        return original, False
    repaired = _targeted_sanitize_garbled_text(original)
    repaired_score = _targeted_garbled_score(repaired)
    if repaired and repaired_score < float(detection.get("score", 0.0)):
        return repaired, repaired != original
    return original, False


def _empty_text_normalization_stats() -> dict[str, Any]:
    return {
        "rows_checked": 0,
        "rows_repaired": 0,
        "field_repairs": defaultdict(int),
    }


def _merge_text_normalization_stats(target: dict[str, Any], repaired_fields: list[str]) -> None:
    target["rows_checked"] = int(target.get("rows_checked", 0)) + 1
    if not repaired_fields:
        return
    target["rows_repaired"] = int(target.get("rows_repaired", 0)) + 1
    field_repairs = target.get("field_repairs")
    if not isinstance(field_repairs, defaultdict):
        current = defaultdict(int)
        if isinstance(field_repairs, dict):
            for key, value in field_repairs.items():
                try:
                    current[str(key)] = int(value)
                except Exception:
                    current[str(key)] = 0
        target["field_repairs"] = current
        field_repairs = current
    for field in repaired_fields:
        field_repairs[str(field)] += 1


def _finalize_text_normalization_stats(stats: dict[str, Any]) -> dict[str, Any]:
    field_repairs = stats.get("field_repairs")
    serializable = dict(field_repairs) if isinstance(field_repairs, (dict, defaultdict)) else {}
    return {
        "rows_checked": int(stats.get("rows_checked", 0)),
        "rows_repaired": int(stats.get("rows_repaired", 0)),
        "field_repairs": dict(sorted(serializable.items(), key=lambda item: item[0])),
    }


def _extract_date_from_url(url: str) -> date | None:
    raw = str(url or "").strip()
    if not raw:
        return None
    patterns = [
        r"(20\d{2})(\d{2})(\d{2})",
        r"(20\d{2})-(\d{2})-(\d{2})",
        r"(20\d{2})/(\d{2})/(\d{2})",
    ]
    for pattern in patterns:
        match = re.search(pattern, raw)
        if not match:
            continue
        try:
            return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except Exception:
            continue
    month_match = re.search(r"(20\d{2})(\d{2})", raw)
    if not month_match:
        return None
    try:
        return date(int(month_match.group(1)), int(month_match.group(2)), 1)
    except Exception:
        return None


def _normalize_targeted_row(row: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    normalized = dict(row)
    repaired_fields: list[str] = []
    for field in _TARGETED_NORMALIZE_FIELDS:
        value = normalized.get(field, "")
        fixed, changed = _normalize_targeted_text(value)
        normalized[field] = fixed
        if changed:
            repaired_fields.append(field)

    for field in ("url", "canonical_url"):
        normalized[field] = str(normalized.get(field, "") or "").strip()

    if not normalized.get("canonical_url") and normalized.get("url"):
        normalized["canonical_url"] = normalized["url"]

    source_date = str(normalized.get("source_date", "") or "").strip()
    if not source_date:
        inferred = _extract_date_from_url(str(normalized.get("canonical_url") or normalized.get("url") or ""))
        if inferred:
            normalized["source_date"] = inferred.isoformat()

    platform = str(normalized.get("platform", "") or "").strip()
    if platform:
        # For targeted runs, classify by site name.
        normalized["final_tags"] = [platform]

    return normalized, repaired_fields


def _probe_spider_runtime() -> dict[str, Any]:
    modules = {
        "scrapy": bool(importlib.util.find_spec("scrapy")),
        "scrapy_playwright": bool(importlib.util.find_spec("scrapy_playwright")),
        "rapidfuzz": bool(importlib.util.find_spec("rapidfuzz")),
    }
    return {
        "python_executable": sys.executable,
        "modules": modules,
        "scrapy_available": bool(modules.get("scrapy")),
    }


def _is_scrapy_dependency_error(*parts: str) -> bool:
    combined = "\n".join(str(part or "") for part in parts)
    lowered = combined.lower()
    return "modulenotfounderror" in lowered and ("no module named 'scrapy'" in lowered or 'no module named "scrapy"' in lowered)


def _parse_date(value: str | None) -> date | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text).date()
    except Exception:
        pass
    normalized = text.replace("年", "-").replace("月", "-").replace("日", "")
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d"):
        try:
            return datetime.strptime(normalized, fmt).date()
        except Exception:
            continue
    return None


def _normalize_range(start_text: str, end_text: str) -> tuple[date | None, date | None, str | None]:
    start = _parse_date(start_text)
    end = _parse_date(end_text)
    if start and not end:
        end = start
    if end and not start:
        start = end
    if start and end and start > end:
        return None, None, "start_date_later_than_end_date"
    return start, end, None


def _split_tokens(text: str) -> list[str]:
    raw = str(text or "").strip()
    if not raw:
        return []
    parts = re.split(r"[,\n\r;|]+", raw)
    out: list[str] = []
    seen: set[str] = set()

    def add_token(value: str) -> None:
        token = re.sub(r"\s+", " ", str(value or "")).strip()
        if not token:
            return
        key = token.lower()
        if key in seen:
            return
        seen.add(key)
        out.append(token)

    def expand_variants(value: str) -> list[str]:
        base = re.sub(r"\s+", " ", str(value or "")).strip()
        if not base:
            return []
        variants: list[str] = []
        variants.append(base)
        stripped = re.sub(r"[《》“”\"'‘’\[\]（）(){}<>]", "", base).strip()
        if stripped:
            variants.append(stripped)
        normalized = re.sub(r"[：:／/\\·•\-—_]+", " ", stripped or base)
        normalized = re.sub(r"\s+", " ", normalized).strip()
        if normalized:
            variants.append(normalized)
            compact = normalized.replace(" ", "")
            if compact:
                variants.append(compact)
            for part in normalized.split(" "):
                part = part.strip()
                if len(part) >= 2:
                    variants.append(part)
        return variants

    for part in parts:
        for candidate in expand_variants(part):
            add_token(candidate)
    return out



def _normalize_alias_key(text: str) -> str:
    lowered = str(text or "").strip().lower()
    lowered = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", lowered)
    return lowered


def _expand_game_tokens_with_aliases(tokens: list[str]) -> list[str]:
    if not tokens:
        return []
    out: list[str] = []
    seen: set[str] = set()

    def add_token(value: str) -> None:
        token = re.sub(r"\s+", " ", str(value or "")).strip()
        if len(token) < 2:
            return
        low = token.lower()
        if low in seen:
            return
        seen.add(low)
        out.append(token)

    normalized_rules: list[tuple[str, list[str]]] = [
        (_normalize_alias_key(k), [str(v).strip() for v in vals if str(v).strip()])
        for k, vals in _GAME_ALIAS_RULES.items()
    ]

    for token in tokens:
        add_token(token)
        norm = _normalize_alias_key(token)
        if not norm:
            continue
        for key, aliases in normalized_rules:
            if not key:
                continue
            allow_partial = len(key) >= 3
            if key == norm or (allow_partial and key in norm):
                for alias in aliases:
                    add_token(alias)
    return out


def _build_relaxed_game_tokens(tokens: list[str]) -> list[str]:
    if not tokens:
        return []
    out: list[str] = []
    seen: set[str] = set()
    generic_stop = {
        "remaster",
        "remastered",
        "remake",
        "definitive",
        "edition",
        "deluxe",
        "complete",
        "hd",
        "goty",
    }

    def add_token(value: str) -> None:
        token = re.sub(r"\s+", " ", str(value or "")).strip()
        if len(token) < 2:
            return
        low = token.lower().strip(" -_:")
        if low in generic_stop:
            return
        if low in seen:
            return
        seen.add(low)
        out.append(token)

    for raw in tokens:
        base = re.sub(r"\s+", " ", str(raw or "")).strip()
        if not base:
            continue
        base = re.sub(r"[\"'`《》“”‘’\[\]{}()<>（）]", "", base).strip()
        if not base:
            continue

        add_token(base)

        core = re.split(r"[:：_\-/|·•]+", base)[0].strip()
        if core:
            add_token(core)

        for candidate in (core, base):
            if not candidate:
                continue
            no_edition = re.sub(
                r"(?i)(\bremaster(?:ed)?\b|\bremake\b|\bdefinitive(?: edition)?\b|\bdeluxe(?: edition)?\b|\bcomplete(?: edition)?\b)$",
                "",
                candidate,
            ).strip(" -_:")
            if no_edition:
                add_token(no_edition)
                # Derive broad series tokens in recall mode, e.g. "fallout3" -> "fallout".
                ascii_stem = re.sub(r"(?i)^([a-z][a-z0-9 ]*[a-z])\d+$", r"\1", no_edition).strip()
                if ascii_stem and ascii_stem.lower() != no_edition.lower():
                    add_token(ascii_stem)
                ascii_only = re.sub(r"(?i)[^a-z]", "", no_edition).strip()
                if len(ascii_only) >= 4:
                    add_token(ascii_only)
                cjk_no_num = re.sub(r"[0-9０-９]", "", no_edition).strip()
                cjk_no_num = re.sub(r"\s+", "", cjk_no_num)
                cjk_no_edition = re.sub(r"(重制版|重制|复刻版|复刻)$", "", cjk_no_num).strip()
                if len(cjk_no_edition) >= 2:
                    add_token(cjk_no_edition)

    return _expand_edition_synonyms(_expand_game_tokens_with_aliases(out))


def _normalize_site_names(value: str) -> list[str]:
    raw = str(value or "").strip()
    if not raw:
        return []
    names = [part.strip() for part in re.split(r"[,\n\r;|]+", raw) if str(part or "").strip()]
    if not names:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for name in names:
        item = name.strip()
        if not item:
            continue
        key = item.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def _targeted_search_enabled() -> bool:
    return str(os.getenv("TARGETED_ENABLE_SEARCH_AUGMENT", "1") or "1").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _targeted_expanded_media_enabled() -> bool:
    return str(os.getenv("TARGETED_ENABLE_EXPANDED_MEDIA_SOURCES", "1") or "1").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _targeted_recall_mode() -> bool:
    # Recall mode favors broad capture for targeted game queries.
    return str(os.getenv("TARGETED_RECALL_MODE", "1") or "1").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _targeted_recall_fuzzy_threshold() -> int:
    raw = str(os.getenv("TARGETED_RECALL_FUZZY_THRESHOLD", "50")).strip()
    try:
        value = int(raw)
    except Exception:
        value = 50
    return max(40, min(85, value))


def _targeted_recall_soft_threshold() -> int:
    raw = str(os.getenv("TARGETED_RECALL_SOFT_THRESHOLD", "45")).strip()
    try:
        value = int(raw)
    except Exception:
        value = 45
    return max(35, min(70, value))


def _targeted_recall_allow_no_text() -> bool:
    return str(os.getenv("TARGETED_RECALL_ALLOW_NO_TEXT", "1") or "1").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _targeted_recall_detail_cap() -> int:
    raw = str(os.getenv("TARGETED_RECALL_DETAIL_CAP", "360")).strip()
    try:
        value = int(raw)
    except Exception:
        value = 360
    return max(120, min(2000, value))


def _targeted_recall_require_core() -> bool:
    return str(os.getenv("TARGETED_RECALL_REQUIRE_CORE_GUARD", "1") or "1").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _targeted_search_token_limit() -> int:
    raw = str(os.getenv("TARGETED_SEARCH_TOKEN_LIMIT", "6")).strip()
    try:
        value = int(raw)
    except Exception:
        value = 4
    return max(1, min(8, value))


def _targeted_search_result_limit() -> int:
    raw = str(os.getenv("TARGETED_SEARCH_RESULT_LIMIT", "6")).strip()
    try:
        value = int(raw)
    except Exception:
        value = 6
    return max(1, min(20, value))


def _targeted_search_timeout() -> int:
    raw = str(os.getenv("TARGETED_SEARCH_TIMEOUT_SECONDS", "20")).strip()
    try:
        value = int(raw)
    except Exception:
        value = 20
    return max(5, min(60, value))


def _targeted_site_history_search_enabled() -> bool:
    return str(os.getenv("TARGETED_ENABLE_SITE_HISTORY_SEARCH", "1") or "1").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _targeted_site_history_query_limit() -> int:
    raw = str(os.getenv("TARGETED_SITE_HISTORY_QUERY_LIMIT", "4")).strip()
    try:
        value = int(raw)
    except Exception:
        value = 4
    return max(1, min(8, value))


def _targeted_site_history_result_limit() -> int:
    raw = str(os.getenv("TARGETED_SITE_HISTORY_RESULT_LIMIT", "20")).strip()
    try:
        value = int(raw)
    except Exception:
        value = 20
    return max(5, min(80, value))


def _targeted_history_prefer_min_selected() -> int:
    raw = str(os.getenv("TARGETED_HISTORY_PREFER_MIN_SELECTED", "1")).strip()
    try:
        value = int(raw)
    except Exception:
        value = 1
    return max(1, min(100, value))


def _targeted_history_prefer_min_detail_rows() -> int:
    raw = str(os.getenv("TARGETED_HISTORY_PREFER_MIN_DETAIL_ROWS", "3")).strip()
    try:
        value = int(raw)
    except Exception:
        value = 3
    return max(1, min(100, value))


def _normalize_platform_key(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def _expand_edition_synonyms(tokens: list[str]) -> list[str]:
    if not tokens:
        return []
    out: list[str] = []
    seen: set[str] = set()

    def add_token(value: str) -> None:
        token = re.sub(r"\s+", " ", str(value or "")).strip(" -_:：")
        if len(token) < 2:
            return
        low = token.lower()
        if low in seen:
            return
        seen.add(low)
        out.append(token)

    for raw in tokens:
        token = re.sub(r"\s+", " ", str(raw or "")).strip()
        if not token:
            continue
        add_token(token)
        for pattern, replacements in _EDITION_SYNONYM_RULES:
            if not pattern.search(token):
                continue
            stem = pattern.sub("", token)
            stem = re.sub(r"[:：_\-/|·•]+$", "", stem).strip(" -_:：")
            stem = re.sub(r"[:：_\-/|·•]+", " ", stem)
            stem = re.sub(r"\s+", " ", stem).strip()
            stem_variants = _expand_game_tokens_with_aliases([stem]) if stem else []
            if stem:
                stem_variants = [stem] + stem_variants
            for stem_variant in stem_variants:
                normalized_stem = re.sub(r"\s+", " ", str(stem_variant or "")).strip(" -_:：")
                if len(normalized_stem) < 2:
                    continue
                add_token(normalized_stem)
                has_cjk = bool(re.search(r"[\u4e00-\u9fff]", normalized_stem))
                for replacement in replacements:
                    if has_cjk:
                        merged = f"{normalized_stem}{replacement}"
                    else:
                        merged = f"{normalized_stem} {replacement}"
                    add_token(merged)
    return out


def _targeted_search_domains(platforms: list[str], include_expanded: bool = False) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    seen: set[str] = set()
    for platform in platforms:
        key = _normalize_platform_key(platform)
        if key in _TARGETED_SEARCH_EXCLUDED_PLATFORMS:
            continue
        domains = list(_TARGETED_SEARCH_SITE_DOMAINS.get(key, []))
        if include_expanded and _targeted_expanded_media_enabled():
            domains.extend(_TARGETED_EXPANDED_MEDIA_DOMAINS.get(key, []))
        for domain in domains:
            token = f"{key}|{domain}"
            if token in seen:
                continue
            seen.add(token)
            rows.append((platform, domain))
    return rows


def _search_domain_prefers_cjk(domain: str) -> bool:
    raw = str(domain or "").strip().lower()
    return any(raw.endswith(item) for item in _TARGETED_CJK_SEARCH_DOMAINS)


def _build_search_query_variants(domain: str, game_tokens: list[str]) -> list[str]:
    search_tokens = _build_search_tokens(game_tokens)
    queries: list[str] = []
    seen: set[str] = set()
    prefers_cjk = _search_domain_prefers_cjk(domain)
    relaxed_tokens = _build_relaxed_game_tokens(game_tokens)

    chinese_stems: list[str] = []
    english_stems: list[str] = []
    chinese_editions: list[str] = []
    english_editions: list[str] = []

    def add_query(text: str) -> None:
        query = str(text or "").strip()
        if not query or query in seen:
            return
        seen.add(query)
        queries.append(query)

    def add_unique(values: list[str], target: list[str], limit: int) -> None:
        for value in values:
            item = re.sub(r"\s+", " ", str(value or "")).strip(" -_:：")
            if len(item) < 2 or item in target:
                continue
            target.append(item)
            if len(target) >= limit:
                break

    edition_pattern = re.compile(r"(?i)(?:remaster(?:ed)?|remake)|(?:\u91cd\u5236\u7248|\u91cd\u5236|\u590d\u523b\u7248|\u590d\u523b)")
    for token in relaxed_tokens:
        cleaned = re.sub(r"\s+", " ", str(token or "")).strip(" -_:：")
        if len(cleaned) < 2:
            continue
        if edition_pattern.search(cleaned):
            if re.search(r"[\u4e00-\u9fff]", cleaned):
                for edition in ("\u91cd\u5236\u7248", "\u590d\u523b\u7248", "\u91cd\u5236", "\u590d\u523b"):
                    if edition in cleaned and edition not in chinese_editions:
                        chinese_editions.append(edition)
            if re.search(r"[a-z]", cleaned.lower()):
                for edition in ("remastered", "remaster"):
                    if edition in cleaned.lower() and edition not in english_editions:
                        english_editions.append(edition)
        stem = edition_pattern.sub("", cleaned)
        stem = re.sub(r"\s+", " ", stem).strip(" -_:：")
        if len(stem) < 2:
            continue
        if re.search(r"[\u4e00-\u9fff]", stem) and not re.search(r"[a-z]", stem.lower()):
            add_unique([stem], chinese_stems, 4)
        if re.search(r"[a-z]", stem.lower()) and not re.search(r"[\u4e00-\u9fff]", stem):
            add_unique([stem], english_stems, 4)

    if not chinese_editions:
        chinese_editions = ["\u91cd\u5236\u7248", "\u590d\u523b\u7248"]
    if not english_editions:
        english_editions = ["remastered", "remaster"]

    for token in search_tokens:
        add_query(f'site:{domain} "{token}"')
        add_query(f"site:{domain} {token}")

    if prefers_cjk:
        for stem in chinese_stems[:2]:
            for edition in chinese_editions[:2]:
                add_query(f"site:{domain} {stem} {edition}")
        for stem in chinese_stems[:2]:
            add_query(f"site:{domain} {stem}")
    else:
        for stem in english_stems[:2]:
            for edition in english_editions[:2]:
                add_query(f'site:{domain} "{stem}" {edition}')
                add_query(f"site:{domain} {stem} {edition}")
        for stem in english_stems[:2]:
            add_query(f'site:{domain} "{stem}"')
            add_query(f"site:{domain} {stem}")
    return queries[:10]


def _build_search_tokens(game_tokens: list[str]) -> list[str]:
    if not game_tokens:
        return []
    relaxed = _build_relaxed_game_tokens(game_tokens)
    raw_candidates = list(game_tokens) + list(relaxed)
    out: list[str] = []
    seen: set[str] = set()
    for token in raw_candidates:
        cleaned = str(token or "")
        cleaned = re.sub(r"[《》“”\"'‘’\[\]{}()<>（）]", "", cleaned)
        cleaned = re.sub(r"\s*[:：]\s*", " ", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
        if len(cleaned) < 2:
            continue
        low = cleaned.lower()
        if low in seen:
            continue
        seen.add(low)
        out.append(cleaned)

    def search_priority(token: str) -> tuple[int, int, int, int, int, int]:
        low = token.lower()
        has_edition = 1 if any(pattern.search(token) for pattern, _ in _EDITION_SYNONYM_RULES) else 0
        has_digit = 1 if re.search(r"\d", token) else 0
        has_cjk = 1 if re.search(r"[\u4e00-\u9fff]", token) else 0
        has_ascii = 1 if re.search(r"[a-z]", low) else 0
        mixed_script_penalty = 1 if has_cjk and has_ascii else 0
        generic = 1 if low in {"fallout", "\u8f90\u5c04"} else 0
        return (has_edition, has_digit, has_cjk, -mixed_script_penalty, -generic, len(token))

    ranked = sorted(out, key=lambda x: search_priority(x), reverse=True)
    limit = _targeted_search_token_limit()
    selected: list[str] = []
    seen_selected: set[str] = set()

    def take_from(bucket: list[str], count: int) -> None:
        for token in bucket:
            low = token.lower()
            if low in seen_selected:
                continue
            selected.append(token)
            seen_selected.add(low)
            if len(selected) >= count:
                break

    chinese_only = [t for t in ranked if re.search(r"[\u4e00-\u9fff]", t) and not re.search(r"[a-z]", t.lower())]
    english_only = [t for t in ranked if re.search(r"[a-z]", t.lower()) and not re.search(r"[\u4e00-\u9fff]", t)]
    mixed = [t for t in ranked if t not in chinese_only and t not in english_only]

    take_from(chinese_only, min(3, limit))
    if len(selected) < limit:
        remaining = limit - len(selected)
        take_from(english_only, len(selected) + min(3, remaining))
    if len(selected) < limit:
        for bucket in (mixed, ranked):
            for token in bucket:
                low = token.lower()
                if low in seen_selected:
                    continue
                selected.append(token)
                seen_selected.add(low)
                if len(selected) >= limit:
                    break
            if len(selected) >= limit:
                break
    return selected[:limit]


def _fetch_rss_entries(feed_url: str, timeout_seconds: int) -> list[dict[str, str]]:
    req = urlrequest.Request(
        feed_url,
        headers={
            "User-Agent": "Mozilla/5.0",
            "Accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.8",
        },
    )
    try:
        with urlrequest.urlopen(req, timeout=timeout_seconds) as resp:
            raw = resp.read()
    except Exception:
        return []
    try:
        root = ET.fromstring(raw)
    except Exception:
        return []
    rows: list[dict[str, str]] = []
    for item in root.findall(".//item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        pub_date = (item.findtext("pubDate") or "").strip()
        description = (item.findtext("description") or "").strip()
        if not link:
            continue
        rows.append(
            {
                "title": title,
                "link": link,
                "pubDate": pub_date,
                "description": description,
            }
        )
    return rows


def _strip_html_tags(text: str) -> str:
    cleaned = re.sub(r"<[^>]+>", " ", str(text or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _extract_duckduckgo_result_url(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    match = re.search(r"[?&]uddg=([^&]+)", raw)
    if match:
        return unquote(match.group(1))
    if raw.startswith("//"):
        return "https:" + raw
    return raw


def _fetch_duckduckgo_entries(query: str, timeout_seconds: int) -> list[dict[str, str]]:
    search_url = "https://html.duckduckgo.com/html/?q=" + quote_plus(query)
    req = urlrequest.Request(
        search_url,
        headers={
            "User-Agent": "Mozilla/5.0",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        },
    )
    try:
        with urlrequest.urlopen(req, timeout=timeout_seconds) as resp:
            html = resp.read().decode("utf-8", errors="ignore")
    except Exception:
        return []

    pattern = re.compile(
        r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>',
        re.IGNORECASE | re.DOTALL,
    )
    rows: list[dict[str, str]] = []
    for match in pattern.finditer(html):
        url = _extract_duckduckgo_result_url(match.group(1))
        title = _strip_html_tags(match.group(2))
        if not url:
            continue
        rows.append({"title": title, "link": url, "description": "", "pubDate": ""})
    return rows


def _fetch_bing_entries(query: str, timeout_seconds: int) -> list[dict[str, str]]:
    search_url = "https://www.bing.com/search?q=" + quote_plus(query)
    req = urlrequest.Request(
        search_url,
        headers={
            "User-Agent": "Mozilla/5.0",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        },
    )
    try:
        with urlrequest.urlopen(req, timeout=timeout_seconds) as resp:
            html_text = resp.read().decode("utf-8", errors="ignore")
    except Exception:
        return []

    pattern = re.compile(
        r'<li[^>]+class="[^"]*\bb_algo\b[^"]*"[^>]*>[\s\S]*?<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>',
        re.IGNORECASE,
    )
    rows: list[dict[str, str]] = []
    for match in pattern.finditer(html_text):
        link = _extract_duckduckgo_result_url(str(match.group(1) or "").strip())
        title = _strip_html_tags(match.group(2))
        if not link:
            continue
        rows.append({"title": title, "link": link, "description": "", "pubDate": ""})
    return rows


def _fetch_bing_news_entries(query: str, timeout_seconds: int) -> list[dict[str, str]]:
    feed_url = "https://www.bing.com/news/search?q=" + quote_plus(query) + "&format=rss"
    return _fetch_rss_entries(feed_url, timeout_seconds)


def _resolve_final_url(url: str, timeout_seconds: int) -> str:
    req = urlrequest.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        },
    )
    try:
        with urlrequest.urlopen(req, timeout=timeout_seconds) as resp:
            return str(resp.geturl() or url).strip()
    except Exception:
        return str(url or "").strip()


def _fetch_html_text(url: str, timeout_seconds: int) -> str:
    def decode_html_bytes(raw: bytes, content_type: str = "") -> str:
        body = raw or b""
        if not body:
            return ""
        ascii_head = body[:4096].decode("latin-1", errors="ignore")
        encodings: list[str] = []
        for source in (str(content_type or ""), ascii_head):
            for match in re.finditer(r"(?i)charset\s*=\s*['\"]?([a-z0-9_\-]+)", source):
                encoding = str(match.group(1) or "").strip().lower()
                if encoding:
                    encodings.append(encoding)
        encodings.extend(["utf-8", "utf-8-sig", "gb18030", "gbk", "big5"])
        seen: set[str] = set()
        for encoding in encodings:
            key = str(encoding or "").strip().lower()
            if not key or key in seen:
                continue
            seen.add(key)
            try:
                return body.decode(key, errors="ignore")
            except Exception:
                continue
        return body.decode("utf-8", errors="ignore")

    req = urlrequest.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        },
    )
    try:
        with urlrequest.urlopen(req, timeout=timeout_seconds) as resp:
            raw = resp.read()
            return decode_html_bytes(raw, str(resp.headers.get("Content-Type", "") or ""))
    except Exception:
        try:
            insecure_ctx = ssl.create_default_context()
            insecure_ctx.check_hostname = False
            insecure_ctx.verify_mode = ssl.CERT_NONE
            with urlrequest.urlopen(req, timeout=timeout_seconds, context=insecure_ctx) as resp:
                raw = resp.read()
                return decode_html_bytes(raw, str(resp.headers.get("Content-Type", "") or ""))
        except Exception:
            return ""


def _canonicalize_candidate_url(url: str) -> str:
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
        if not parsed.scheme or not parsed.netloc:
            return raw.split("#", 1)[0].strip()
        cleaned = parsed._replace(query="", fragment="")
        return urlunparse(cleaned).strip()
    except Exception:
        return raw.split("#", 1)[0].strip()


def _extract_anchor_rows_from_html(html: str, base_url: str) -> list[dict[str, str]]:
    pattern = re.compile(
        r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a>',
        re.IGNORECASE | re.DOTALL,
    )
    rows: list[dict[str, str]] = []
    for match in pattern.finditer(str(html or "")):
        raw_tag = str(match.group(0) or "")
        href = str(match.group(1) or "").strip()
        if not href:
            continue
        low = href.lower()
        if low.startswith("#") or low.startswith("javascript:") or low.startswith("mailto:"):
            continue
        resolved = _canonicalize_candidate_url(urljoin(base_url, href))
        if not resolved:
            continue
        title = _strip_html_tags(match.group(2))
        if not title:
            attr_match = re.search(r'(?i)\btitle=["\']([^"\']+)["\']', raw_tag)
            if attr_match:
                title = _strip_html_tags(attr_match.group(1))
        if not title:
            aria_match = re.search(r'(?i)\baria-label=["\']([^"\']+)["\']', raw_tag)
            if aria_match:
                title = _strip_html_tags(aria_match.group(1))
        rows.append({"url": resolved, "title": title})
    return rows


def _extract_meta_content(page_html: str, key: str, attr: str = "name") -> str:
    pattern = re.compile(
        rf'<meta[^>]+{attr}=["\']{re.escape(key)}["\'][^>]+content=["\']([^"\']+)["\']',
        re.IGNORECASE,
    )
    match = pattern.search(page_html)
    if not match:
        return ""
    return html.unescape(_strip_html_tags(match.group(1)))


def _extract_page_title_summary(url: str, timeout_seconds: int) -> tuple[str, str]:
    page_html = _fetch_html_text(url, timeout_seconds)
    if not page_html:
        return "", ""
    title_match = re.search(r"<title[^>]*>(.*?)</title>", page_html, re.IGNORECASE | re.DOTALL)
    title = html.unescape(_strip_html_tags(title_match.group(1))) if title_match else ""
    summary = _extract_meta_content(page_html, "description", attr="name")
    if not summary:
        summary = _extract_meta_content(page_html, "og:description", attr="property")
    return title.strip(), summary.strip()


def _targeted_site_history_candidate_boost(platforms: list[str], game_tokens: list[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if not _targeted_site_history_search_enabled() or not platforms or not game_tokens:
        return [], {
            "enabled": _targeted_site_history_search_enabled(),
            "sites": 0,
            "tokens": [],
            "queries": 0,
            "hits": 0,
        }

    timeout_seconds = _targeted_search_timeout()
    query_limit = _targeted_site_history_query_limit()
    result_limit = _targeted_site_history_result_limit()
    site_domains = _targeted_search_domains(platforms, include_expanded=False)
    search_tokens = _build_search_tokens(game_tokens)[:query_limit]
    rows: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    query_count = 0
    site_count = 0
    enforce_site_scope = not (_targeted_recall_mode() and bool(game_tokens))

    for platform, domain in site_domains:
        scope_key = _site_scope_key(platform, f"https://{domain}/")
        templates = _SITE_HISTORY_SEARCH_URLS.get(scope_key, [])
        if not templates:
            continue
        site_count += 1
        for token in search_tokens:
            for template in templates:
                query_count += 1
                search_url = template.format(q=quote_plus(token), token=quote_plus(token))
                html = _fetch_html_text(search_url, timeout_seconds)
                if not html:
                    continue
                local_rows = _extract_anchor_rows_from_html(html, search_url)
                if not local_rows:
                    continue
                kept_in_query = 0
                for entry in local_rows:
                    final_url = str(entry.get("url", "") or "").strip()
                    title = str(entry.get("title", "") or "").strip()
                    lower_url = final_url.lower()
                    if not final_url or domain not in lower_url:
                        continue
                    row_for_scope = {
                        "platform": platform,
                        "url": final_url,
                        "canonical_url": final_url,
                        "title": title,
                        "summary": "",
                        "description": "",
                        "_targeted_candidate_source": "site_search",
                    }
                    if enforce_site_scope and not _passes_targeted_site_scope(row_for_scope):
                        continue
                    merged_text = f"{title}\n{final_url}"
                    if any(pattern.search(merged_text) for pattern in _TARGETED_SEARCH_NOISE_PATTERNS):
                        continue
                    if final_url in seen_urls:
                        continue
                    seen_urls.add(final_url)
                    rows.append(
                        {
                            "site_name": platform,
                            "url": final_url,
                            "prefill": {
                                "title": title,
                                "summary": "",
                                "description": "",
                                "source_date": "",
                                "_targeted_candidate_source": "site_search",
                            },
                        }
                    )
                    kept_in_query += 1
                    if kept_in_query >= result_limit:
                        break

    return rows, {
        "enabled": True,
        "sites": site_count,
        "tokens": search_tokens,
        "queries": query_count,
        "hits": len(rows),
    }


def _targeted_search_candidate_boost(platforms: list[str], game_tokens: list[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if not _targeted_search_enabled() or not platforms or not game_tokens:
        return [], {"enabled": _targeted_search_enabled(), "domains": 0, "tokens": [], "queries": 0, "hits": 0}

    timeout_seconds = _targeted_search_timeout()
    search_tokens = _build_search_tokens(game_tokens)
    site_domains = _targeted_search_domains(platforms, include_expanded=True)
    result_limit = _targeted_search_result_limit()
    rows: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    query_count = 0
    rss_hits = 0
    ddg_hits = 0

    for platform, domain in site_domains:
        domain_hits = 0
        query_variants = _build_search_query_variants(domain, game_tokens)
        for query in query_variants:
            query_count += 1
            local_seen: set[str] = set()
            feed_url = (
                "https://news.google.com/rss/search?q="
                f"{quote_plus(query)}&hl=zh-CN&gl=CN&ceid=CN:zh-Hans"
            )
            search_entries = _fetch_rss_entries(feed_url, timeout_seconds)
            if not search_entries:
                search_entries = _fetch_bing_news_entries(query, timeout_seconds)
            if not search_entries:
                search_entries = _fetch_duckduckgo_entries(query, timeout_seconds)
            if not search_entries:
                search_entries = _fetch_bing_entries(query, timeout_seconds)
            for entry in search_entries[:result_limit]:
                final_url = _resolve_final_url(entry.get("link", ""), timeout_seconds)
                final_lower = final_url.lower()
                title = str(entry.get("title", "") or "").strip()
                description = str(entry.get("description", "") or "").strip()
                merged_text = f"{title}\n{description}\n{final_url}"
                if not final_url or domain not in final_lower:
                    continue
                if any(pattern.search(merged_text) for pattern in _TARGETED_SEARCH_NOISE_PATTERNS):
                    continue
                if final_url in local_seen or final_url in seen_urls:
                    continue
                local_seen.add(final_url)
                seen_urls.add(final_url)
                if "news.google.com" in str(entry.get("link", "")).lower():
                    rss_hits += 1
                else:
                    ddg_hits += 1
                domain_hits += 1
                rows.append(
                    {
                        "site_name": platform,
                        "url": final_url,
                        "prefill": {
                            "title": title,
                            "summary": description,
                            "description": description,
                            "source_date": "",
                            "_targeted_candidate_source": "search",
                        },
                    }
                )
        # Fallback: generic Bing News query, then restrict by domain locally.
        if domain_hits == 0:
            for token in search_tokens[:3]:
                query_count += 1
                generic_entries = _fetch_bing_news_entries(token, timeout_seconds)
                if not generic_entries:
                    continue
                local_seen: set[str] = set()
                for entry in generic_entries[: max(result_limit, 8)]:
                    final_url = _resolve_final_url(entry.get("link", ""), timeout_seconds)
                    final_lower = final_url.lower()
                    title = str(entry.get("title", "") or "").strip()
                    description = str(entry.get("description", "") or "").strip()
                    merged_text = f"{title}\n{description}\n{final_url}"
                    if not final_url or domain not in final_lower:
                        continue
                    if any(pattern.search(merged_text) for pattern in _TARGETED_SEARCH_NOISE_PATTERNS):
                        continue
                    if final_url in local_seen or final_url in seen_urls:
                        continue
                    local_seen.add(final_url)
                    seen_urls.add(final_url)
                    rss_hits += 1
                    domain_hits += 1
                    rows.append(
                        {
                            "site_name": platform,
                            "url": final_url,
                            "prefill": {
                                "title": title,
                                "summary": description,
                                "description": description,
                                "source_date": "",
                                "_targeted_candidate_source": "search",
                            },
                        }
                    )
                if domain_hits >= result_limit:
                    break

    return rows, {
        "enabled": True,
        "expanded_media_enabled": _targeted_expanded_media_enabled(),
        "domains": len(site_domains),
        "tokens": search_tokens,
        "queries": query_count,
        "rss_hits": rss_hits,
        "ddg_hits": ddg_hits,
        "hits": len(rows),
    }


def _site_scope_key(platform: str, url: str) -> str:
    p = str(platform or "").strip().lower()
    u = str(url or "").strip().lower()
    if "3dmgame.com" in u or p == "3dm":
        return "3dm"
    if "gamersky.com" in u or "gamersky" in p:
        return "gamersky"
    if "youxichaguan.com" in u or "youxichaguan" in p:
        return "youxichaguan"
    if "gamelook.com.cn" in u or "gamelook" in p:
        return "gamelook"
    return ""


def _passes_targeted_site_scope(row: dict[str, Any]) -> bool:
    url = str(row.get("canonical_url") or row.get("url") or "").strip().lower()
    title = str(row.get("title", "") or "").strip().lower()
    summary = str(row.get("summary", "") or "").strip().lower()
    desc = str(row.get("description", "") or "").strip().lower()
    candidate_source = str(row.get("_targeted_candidate_source", "") or "").strip().lower()
    content = f"{title}\n{summary}\n{desc}\n{url}"

    key = _site_scope_key(str(row.get("platform", "") or ""), url)
    if key and key in _SITE_SCOPE_URL_PATTERNS:
        patterns = _SITE_SCOPE_URL_PATTERNS.get(key, [])
        if patterns and not any(re.search(pat, url) for pat in patterns):
            if candidate_source in {"search", "site_search"}:
                pass
            else:
                return False

    if candidate_source in {"search", "site_search"}:
        if key == "gamersky" and re.search(r"^https?://(?:www\.|wap\.)?gamersky\.com/z/[^/]+", url):
            return True
        if key == "3dm" and re.search(r"^https?://(?:www\.)?3dmgame\.com/news/\d{6}/\d+\.html$", url):
            return True
        if key == "youxichaguan" and re.search(r"^https?://(?:www\.)?youxichaguan\.com/(?:archives/\d+/?|tag/[^/]+/?)", url):
            return True
        if key == "gamelook" and re.search(r"^https?://(?:www\.)?gamelook\.com\.cn/\d{4}/\d{2}/\d+/?", url):
            return True

    if key and key in _SITE_SCOPE_URL_PATTERNS:
        patterns = _SITE_SCOPE_URL_PATTERNS.get(key, [])
        if patterns and not any(re.search(pat, url) for pat in patterns):
            return False

    if key in {"3dm", "gamersky", "youxichaguan", "gamelook"}:
        has_non_game = any(word in content for word in _NON_GAME_HINTS)
        has_game_context = any(word in content for word in _GAME_CONTEXT_HINTS)
        if has_non_game and not has_game_context:
            return False
    return True


def _latest_files(prefix: str) -> list[Path]:
    files = sorted(DATA_DIR.glob(f"{prefix}_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    return files


def _include_previous_targeted_history() -> bool:
    return str(os.getenv("TARGETED_INCLUDE_PREVIOUS_TARGETED_DATA", "1") or "1").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _load_json(path: Path) -> Any:
    try:
        text = _read_text_with_fallbacks(path)
        if text is None:
            return None
        return json.loads(text)
    except Exception:
        return None


def _load_history_items(
    platforms: list[str] | None = None,
    game_tokens: list[str] | None = None,
    match_mode: str = "fuzzy",
    threshold: int = 70,
) -> tuple[list[dict[str, Any]], list[str], dict[str, Any]]:
    files = sorted(DATA_DIR.glob("game_industry_data_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if _include_previous_targeted_history():
        extra = sorted(DATA_DIR.glob("targeted_data_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        seen_extra: set[str] = set()
        dedup_extra: list[Path] = []
        for path in extra:
            name = path.name.lower()
            if name in seen_extra:
                continue
            seen_extra.add(name)
            dedup_extra.append(path)
        files = sorted(files + dedup_extra, key=lambda p: p.stat().st_mtime, reverse=True)
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    used_files: list[str] = []
    normalization_stats = _empty_text_normalization_stats()
    platform_set = {str(p or "").strip().lower() for p in (platforms or []) if str(p or "").strip()}
    history_match_tokens = _build_prefilter_tokens(game_tokens or [])
    history_recall_mode = _targeted_recall_mode() and bool(history_match_tokens)
    for path in files:
        payload = _load_json(path)
        if not isinstance(payload, list):
            continue
        used_files.append(path.name)
        for row in payload:
            if not isinstance(row, dict):
                continue
            normalized_row, repaired_fields = _normalize_targeted_row(dict(row))
            _merge_text_normalization_stats(normalization_stats, repaired_fields)
            row_platform = str(normalized_row.get("platform", "") or "").strip().lower()
            if platform_set and row_platform not in platform_set:
                continue
            if history_match_tokens:
                matched, _, _ = _match_game(
                    normalized_row,
                    history_match_tokens,
                    match_mode,
                    threshold,
                    recall_mode=history_recall_mode,
                )
                if not matched:
                    continue
            key = str(normalized_row.get("canonical_url") or normalized_row.get("url") or "").strip()
            if not key:
                key = f"{normalized_row.get('platform','')}|{normalized_row.get('title','')}|{normalized_row.get('source_date','')}"
            if key in seen:
                continue
            seen.add(key)
            merged.append(normalized_row)
    return merged, used_files, _finalize_text_normalization_stats(normalization_stats)


def _combine_items(rows_a: list[dict[str, Any]], rows_b: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for row in rows_a + rows_b:
        key = str(row.get("canonical_url") or row.get("url") or "").strip()
        if not key:
            key = f"{row.get('platform','')}|{row.get('title','')}|{row.get('source_date','')}"
        if key in seen:
            continue
        seen.add(key)
        merged.append(row)
    return merged


def _compute_since_days(start_day: date | None) -> int:
    if not start_day:
        # Unbounded date range: use a very large lookback so real-time crawl
        # does not get constrained to recent days.
        raw = str(os.getenv("TARGETED_ALL_TIME_LOOKBACK_DAYS", "3650")).strip()
        try:
            value = int(raw)
        except Exception:
            value = 3650
        return max(30, value)
    today = datetime.now().date()
    if start_day > today:
        return 1
    return max(1, (today - start_day).days + 1)


def _run_spider_command(args: list[str], extra_env: dict[str, str] | None = None) -> tuple[int, str, str]:
    env = os.environ.copy()
    # Force child Python processes to emit UTF-8 so captured tails stay readable on Windows.
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")
    if extra_env:
        env.update({k: str(v) for k, v in extra_env.items()})
    proc = subprocess.run(
        args,
        cwd=str(BASE_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore",
        env=env,
    )
    return proc.returncode, proc.stdout or "", proc.stderr or ""


def _realtime_base_args(sites: list[str], since_days: int) -> list[str]:
    args = [
        sys.executable,
        str(SPIDER_SCRIPT),
        "run",
        "--mode",
        "daily",
        "--since-days",
        str(since_days),
    ]
    if sites:
        args.extend(["--sites", ",".join(sites)])
    return args


def _search_target_platforms(platforms: list[str], sites: list[str]) -> list[str]:
    selected = platforms or sites
    if selected:
        return selected
    return list(_TARGETED_SEARCH_SITE_DOMAINS.keys())


def _targeted_spider_env(unbounded_range: bool = False) -> dict[str, str]:
    enabled = str(os.getenv("TARGETED_DISABLE_KEYWORD_FILTER", "1") or "1").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    payload: dict[str, str] = {}
    if enabled:
        payload.update(
            {
                "TARGETED_DISABLE_SITE_EXCLUDE_KEYWORDS": "1",
                "TARGETED_DISABLE_GLOBAL_EXCLUDE_KEYWORDS": "1",
            }
        )
    if unbounded_range:
        payload["TARGETED_DISABLE_RECENT_WINDOW"] = "1"
    return payload


def _candidate_to_row(candidate: dict[str, Any]) -> dict[str, Any]:
    prefill = candidate.get("prefill", {}) if isinstance(candidate.get("prefill"), dict) else {}
    site_name = str(candidate.get("site_name", "") or "").strip()
    url = str(candidate.get("url", "") or "").strip()
    row = {
        "title": str(prefill.get("title", "") or "").strip(),
        "summary": str(prefill.get("summary", "") or "").strip(),
        "description": str(prefill.get("description", "") or "").strip(),
        "source_date": str(prefill.get("source_date", "") or "").strip(),
        "platform": site_name,
        "url": url,
        "canonical_url": url,
        "_targeted_candidate_source": str(prefill.get("_targeted_candidate_source", "") or "").strip(),
    }
    normalized_row, _ = _normalize_targeted_row(row)
    return normalized_row


def _candidate_detail_cap() -> int:
    raw = str(os.getenv("TARGETED_REALTIME_DETAIL_CAP", "180")).strip()
    try:
        value = int(raw)
    except Exception:
        value = 180
    return max(20, min(1200, value))


def _prefilter_no_text_cap_per_site() -> int:
    raw = str(os.getenv("TARGETED_PREFILTER_NO_TEXT_PER_SITE", "10")).strip()
    try:
        value = int(raw)
    except Exception:
        value = 10
    return max(0, min(50, value))


def _prefilter_no_text_site_search_cap_per_site() -> int:
    raw = str(os.getenv("TARGETED_PREFILTER_NO_TEXT_SITE_SEARCH_PER_SITE", "2")).strip()
    try:
        value = int(raw)
    except Exception:
        value = 2
    return max(0, min(20, value))


def _relaxed_fallback_min_keep() -> int:
    raw = str(os.getenv("TARGETED_RELAXED_FALLBACK_MIN_KEEP", "2")).strip()
    try:
        value = int(raw)
    except Exception:
        value = 2
    return max(0, min(20, value))


def _build_prefilter_tokens(game_tokens: list[str]) -> list[str]:
    prefilter_tokens = list(game_tokens)
    if not game_tokens:
        return prefilter_tokens
    relaxed_tokens = _build_relaxed_game_tokens(game_tokens)
    seen_prefilter_tokens = {t.lower() for t in prefilter_tokens}
    for token in relaxed_tokens:
        low = token.lower()
        if low in seen_prefilter_tokens:
            continue
        seen_prefilter_tokens.add(low)
        prefilter_tokens.append(token)
    return prefilter_tokens


def _merge_candidate_sources(*candidate_groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for group in candidate_groups:
        for row in group:
            if not isinstance(row, dict):
                continue
            url = str(row.get("url", "") or "").strip()
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            merged.append(row)
    return merged


def _materialize_candidate_rows(candidates: list[dict[str, Any]], timeout_seconds: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        row = _candidate_to_row(candidate)
        if not str(row.get("title", "") or "").strip() and not str(row.get("summary", "") or "").strip():
            title, summary = _extract_page_title_summary(str(row.get("canonical_url") or row.get("url") or ""), timeout_seconds)
            if title and not row.get("title"):
                row["title"] = title
            if summary and not row.get("summary"):
                row["summary"] = summary
            if summary and not row.get("description"):
                row["description"] = summary
            row, _ = _normalize_targeted_row(row)
        rows.append(row)
    return rows


def _run_realtime_collect_search_only(
    *,
    sites: list[str],
    since_days: int,
    progress_path: Path,
    run_id: str,
    unbounded_range: bool,
    start_day: date | None,
    end_day: date | None,
    platforms: list[str],
    game_tokens: list[str],
    match_mode: str,
    threshold: int,
    runtime_check: dict[str, Any],
    fallback_reason: str,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    search_platforms = _search_target_platforms(platforms, sites)
    prefilter_tokens = _build_prefilter_tokens(game_tokens)
    history_candidates: list[dict[str, Any]] = []
    history_search_meta: dict[str, Any] = {
        "enabled": _targeted_site_history_search_enabled() and unbounded_range,
        "sites": 0,
        "tokens": [],
        "queries": 0,
        "hits": 0,
    }
    if unbounded_range:
        history_candidates, history_search_meta = _targeted_site_history_candidate_boost(search_platforms, game_tokens)
    search_candidates, search_meta = _targeted_search_candidate_boost(search_platforms, game_tokens)
    merged_candidates = _merge_candidate_sources(history_candidates, search_candidates)
    selected_candidates, prefilter_stats = _prefilter_realtime_candidates(
        candidates=merged_candidates,
        start_day=start_day,
        end_day=end_day,
        platforms=platforms,
        game_tokens=prefilter_tokens,
        match_mode=match_mode,
        threshold=threshold,
    )
    timeout_seconds = _targeted_search_timeout()
    rows = _materialize_candidate_rows(selected_candidates, timeout_seconds)
    _save_progress(
        progress_path,
        {
            "running": True,
            "phase": "collecting_realtime_fallback",
            "percent": 25,
            "message": f"实时采集切换到搜索兜底模式，候选 {len(merged_candidates)} 条，保留 {len(rows)} 条。",
            "run_id": run_id,
        },
    )
    return rows, {
        "ok": True,
        "strategy": "search_only_fallback",
        "fallback_reason": fallback_reason,
        "runtime_check": runtime_check,
        "search_platforms": search_platforms,
        "search_meta": search_meta,
        "history_search_meta": history_search_meta,
        "prefilter_stats": prefilter_stats,
        "prefilter_game_tokens": prefilter_tokens,
        "row_count": len(rows),
    }


def _prefilter_realtime_candidates(
    candidates: list[dict[str, Any]],
    start_day: date | None,
    end_day: date | None,
    platforms: list[str],
    game_tokens: list[str],
    match_mode: str,
    threshold: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    platform_set = {p.lower() for p in platforms if p}
    recall_mode = _targeted_recall_mode() and bool(game_tokens)
    require_core_guard = recall_mode and _targeted_recall_require_core()
    core_tokens = _game_core_tokens(game_tokens) if require_core_guard else []
    enforce_site_scope = not recall_mode
    allow_no_text = _targeted_recall_allow_no_text()
    detail_cap = _candidate_detail_cap()
    if recall_mode:
        detail_cap = max(detail_cap, _targeted_recall_detail_cap())
    scored: list[tuple[float, int, int, dict[str, Any]]] = []
    no_text_rows: list[dict[str, Any]] = []
    site_search_text_cache: dict[str, tuple[str, str]] = {}
    stats = {
        "input_candidates": len(candidates),
        "platform_filtered": 0,
        "site_scope_filtered": 0,
        "no_date_deferred": 0,
        "out_of_range": 0,
        "no_game_match": 0,
        "core_guard_filtered": 0,
        "no_text_passed": 0,
        "no_text_url_miss": 0,
        "no_text_site_search_skipped": 0,
        "no_text_selected": 0,
        "pre_kept": 0,
        "kept_after_cap": 0,
        "detail_cap": detail_cap,
    }

    for idx, candidate in enumerate(candidates):
        if not isinstance(candidate, dict):
            continue
        site_name = str(candidate.get("site_name", "") or "").strip()
        url = str(candidate.get("url", "") or "").strip()
        if not site_name or not url:
            continue

        if platform_set and site_name.lower() not in platform_set:
            stats["platform_filtered"] += 1
            continue

        row = _candidate_to_row(candidate)
        if enforce_site_scope and not _passes_targeted_site_scope(row):
            stats["site_scope_filtered"] += 1
            continue
        ok_date, reason = _date_in_range(str(row.get("source_date", "") or ""), start_day, end_day)
        if not ok_date:
            if reason == "no_date":
                # Candidate stage may miss publish date; defer strict check to final filtering.
                stats["no_date_deferred"] += 1
            else:
                stats["out_of_range"] += 1
                continue

        has_prefill_text = bool(str(row.get("title", "")).strip() or str(row.get("summary", "")).strip() or str(row.get("description", "")).strip())
        if not has_prefill_text:
            source = str(row.get("_targeted_candidate_source", "") or "").strip().lower()
            if source == "site_search":
                title, summary = site_search_text_cache.get(url, ("", ""))
                if not title and not summary:
                    title, summary = _extract_page_title_summary(url, timeout_seconds=_targeted_search_timeout())
                    site_search_text_cache[url] = (title, summary)
                if title or summary:
                    row["title"] = title
                    row["summary"] = summary
                    row["description"] = summary
                    has_prefill_text = True
                else:
                    stats["no_text_site_search_skipped"] += 1
                    continue
            else:
                if require_core_guard and not _match_tokens_in_text(url, core_tokens, min_len=2):
                    stats["no_text_url_miss"] += 1
                    continue
                if recall_mode and (not allow_no_text) and not _match_url_keyword(url, game_tokens):
                    stats["no_text_url_miss"] += 1
                    continue
                stats["no_text_passed"] += 1
                no_text_rows.append(
                    {
                        "site_name": site_name,
                        "url": url,
                        "prefill": row.copy(),
                    }
                )
                continue

        matched, token, score = _match_game(row, game_tokens, match_mode, threshold, recall_mode=recall_mode)
        if not matched:
            stats["no_game_match"] += 1
            continue
        if require_core_guard and not _passes_core_guard(row, game_tokens, core_tokens=core_tokens):
            stats["core_guard_filtered"] += 1
            continue

        enriched_prefill = row.copy()
        enriched_prefill["targeted_match_token"] = token
        enriched_prefill["targeted_match_score"] = round(score, 2)
        source_day = _parse_date(str(row.get("source_date", "") or ""))
        source_ord = source_day.toordinal() if source_day else 0
        scored.append(
            (
                float(score),
                source_ord,
                -idx,
                {
                    "site_name": site_name,
                    "url": url,
                    "prefill": enriched_prefill,
                },
            )
        )

    scored.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
    selected = [row for _, _, _, row in scored]
    cap = int(stats["detail_cap"])
    if len(selected) < cap and no_text_rows:
        cap_per_site = _prefilter_no_text_cap_per_site()
        if cap_per_site > 0:
            by_site: dict[str, deque[dict[str, Any]]] = defaultdict(deque)
            for item in no_text_rows:
                key = str(item.get("site_name", "") or "").strip().lower() or "_"
                by_site[key].append(item)
            site_keys = list(by_site.keys())
            selected_counts: dict[str, int] = defaultdict(int)
            while len(selected) < cap and site_keys:
                next_keys: list[str] = []
                for key in site_keys:
                    queue = by_site.get(key)
                    if not queue:
                        continue
                    if selected_counts[key] >= cap_per_site:
                        continue
                    selected.append(queue.popleft())
                    selected_counts[key] += 1
                    stats["no_text_selected"] += 1
                    if len(selected) >= cap:
                        break
                    if queue and selected_counts[key] < cap_per_site:
                        next_keys.append(key)
                site_keys = next_keys
    stats["pre_kept"] = len(selected)
    stats["kept_after_cap"] = len(selected)
    return selected, stats


def _run_realtime_collect_full(
    sites: list[str],
    since_days: int,
    progress_path: Path,
    run_id: str,
    unbounded_range: bool,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    runtime_check = _probe_spider_runtime()
    output_file = DATA_DIR / f"targeted_raw_data_{run_id}.json"
    report_file = DATA_DIR / f"targeted_raw_report_{run_id}.json"
    garble_file = DATA_DIR / f"targeted_raw_garble_{run_id}.json"
    args = _realtime_base_args(sites, since_days)
    args.extend(
        [
            "--output-file",
            str(output_file),
            "--report-file",
            str(report_file),
            "--garble-report-file",
            str(garble_file),
        ]
    )

    _save_progress(
        progress_path,
        {
            "running": True,
            "phase": "collecting_realtime",
            "percent": 8,
            "message": (
                f"实时采集中，站点={len(sites) if sites else 'all'}，时间窗=不限（回溯{since_days}天）。"
                if unbounded_range
                else f"实时采集中，站点={len(sites) if sites else 'all'}，时间窗={since_days}天。"
            ),
            "run_id": run_id,
        },
    )
    code, stdout, stderr = _run_spider_command(args, extra_env=_targeted_spider_env(unbounded_range=unbounded_range))
    payload = _load_json(output_file)
    rows = payload if isinstance(payload, list) else []
    meta = {
        "ok": code == 0,
        "strategy": "full",
        "returncode": code,
        "output_file": output_file.name,
        "report_file": report_file.name,
        "garble_file": garble_file.name,
        "stdout_tail": stdout[-2000:],
        "stderr_tail": stderr[-2000:],
        "row_count": len(rows),
        "runtime_check": runtime_check,
    }
    return rows, meta


def _run_realtime_detail_from_candidates(
    *,
    sites: list[str],
    since_days: int,
    progress_path: Path,
    run_id: str,
    unbounded_range: bool,
    selected_candidates: list[dict[str, Any]],
    selected_candidates_file: Path,
    detail_output_file: Path,
    detail_report_file: Path,
    detail_garble_file: Path,
    progress_message: str,
    progress_percent: int = 22,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    selected_candidates_file.write_text(json.dumps(selected_candidates, ensure_ascii=False, indent=2), encoding="utf-8")
    _save_progress(
        progress_path,
        {
            "running": True,
            "phase": "collecting_realtime_detail",
            "percent": progress_percent,
            "message": progress_message,
            "run_id": run_id,
        },
    )

    detail_args = _realtime_base_args(sites, since_days)
    detail_args.extend(
        [
            "--phase",
            "detail",
            "--candidates-in",
            str(selected_candidates_file),
            "--output-file",
            str(detail_output_file),
            "--report-file",
            str(detail_report_file),
            "--garble-report-file",
            str(detail_garble_file),
            "--progress-file",
            str(progress_path),
            "--progress-group",
            "targeted_realtime_detail",
            "--progress-total",
            str(len(selected_candidates)),
        ]
    )
    detail_code, detail_stdout, detail_stderr = _run_spider_command(
        detail_args,
        extra_env=_targeted_spider_env(unbounded_range=unbounded_range),
    )
    detail_payload = _load_json(detail_output_file)
    detail_rows = detail_payload if isinstance(detail_payload, list) else []
    return detail_rows, {
        "detail_returncode": detail_code,
        "detail_stdout_tail": detail_stdout[-2000:],
        "detail_stderr_tail": detail_stderr[-2000:],
        "detail_rows": len(detail_rows),
        "row_count": len(detail_rows),
        "output_file": detail_output_file.name,
        "report_file": detail_report_file.name,
        "garble_file": detail_garble_file.name,
    }


def _run_realtime_collect_prefilter(
    sites: list[str],
    since_days: int,
    progress_path: Path,
    run_id: str,
    unbounded_range: bool,
    start_day: date | None,
    end_day: date | None,
    platforms: list[str],
    game_tokens: list[str],
    match_mode: str,
    threshold: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    runtime_check = _probe_spider_runtime()
    discover_output_file = DATA_DIR / f"targeted_discover_data_{run_id}.json"
    discover_report_file = DATA_DIR / f"targeted_discover_report_{run_id}.json"
    discover_garble_file = DATA_DIR / f"targeted_discover_garble_{run_id}.json"
    discover_candidates_file = DATA_DIR / f"targeted_candidates_{run_id}.json"

    detail_output_file = DATA_DIR / f"targeted_raw_data_{run_id}.json"
    detail_report_file = DATA_DIR / f"targeted_raw_report_{run_id}.json"
    detail_garble_file = DATA_DIR / f"targeted_raw_garble_{run_id}.json"
    selected_candidates_file = DATA_DIR / f"targeted_candidates_selected_{run_id}.json"

    prefilter_tokens = _build_prefilter_tokens(game_tokens)
    search_candidates: list[dict[str, Any]] = []
    search_meta: dict[str, Any] = {
        "enabled": _targeted_search_enabled(),
        "domains": 0,
        "tokens": [],
        "queries": 0,
        "hits": 0,
    }
    history_candidates: list[dict[str, Any]] = []
    history_search_meta: dict[str, Any] = {
        "enabled": _targeted_site_history_search_enabled() and unbounded_range,
        "sites": 0,
        "tokens": [],
        "queries": 0,
        "hits": 0,
    }
    history_first_attempt: dict[str, Any] = {
        "used": False,
        "selected": 0,
        "detail_rows": 0,
        "detail_returncode": 0,
    }
    history_first_rows: list[dict[str, Any]] = []

    # Date-unbounded queries first try site-native history search to recover old articles.
    if unbounded_range:
        _save_progress(
            progress_path,
            {
                "running": True,
                "phase": "collecting_realtime_history_search",
                "percent": 7,
                "message": f"历史站内检索中，站点={len(platforms) if platforms else 'all'}。",
                "run_id": run_id,
            },
        )
        history_candidates, history_search_meta = _targeted_site_history_candidate_boost(platforms, game_tokens)
        search_candidates, search_meta = _targeted_search_candidate_boost(platforms, game_tokens)
        history_first_candidates = _merge_candidate_sources(history_candidates, search_candidates)
        history_selected, history_prefilter_stats = _prefilter_realtime_candidates(
            candidates=history_first_candidates,
            start_day=start_day,
            end_day=end_day,
            platforms=platforms,
            game_tokens=prefilter_tokens,
            match_mode=match_mode,
            threshold=threshold,
        )
        history_first_attempt["used"] = True
        history_first_attempt["selected"] = len(history_selected)
        if len(history_selected) >= _targeted_history_prefer_min_selected():
            detail_rows, detail_meta = _run_realtime_detail_from_candidates(
                sites=sites,
                since_days=since_days,
                progress_path=progress_path,
                run_id=run_id,
                unbounded_range=unbounded_range,
                selected_candidates=history_selected,
                selected_candidates_file=selected_candidates_file,
                detail_output_file=detail_output_file,
                detail_report_file=detail_report_file,
                detail_garble_file=detail_garble_file,
                progress_message=f"历史模式详情抓取中（预筛后 {len(history_selected)} 条候选）。",
                progress_percent=18,
            )
            history_first_rows = detail_rows
            history_first_attempt["detail_rows"] = int(detail_meta.get("detail_rows", 0))
            history_first_attempt["detail_returncode"] = int(detail_meta.get("detail_returncode", 0))
            enough_detail_rows = len(detail_rows) >= min(
                len(history_selected),
                _targeted_history_prefer_min_detail_rows(),
            )
            history_first_attempt["accepted"] = bool(enough_detail_rows)
            if detail_rows and enough_detail_rows:
                return detail_rows, {
                    "ok": bool(detail_meta.get("detail_returncode", 1) == 0),
                    "strategy": "history_search_prefilter",
                    "history_search_meta": history_search_meta,
                    "search_meta": search_meta,
                    "history_prefilter_stats": history_prefilter_stats,
                    "prefilter_stats": history_prefilter_stats,
                    "prefilter_game_tokens": prefilter_tokens,
                    **detail_meta,
                }

    _save_progress(
        progress_path,
        {
            "running": True,
            "phase": "collecting_realtime_discover",
            "percent": 8,
            "message": (
                f"实时采集候选发现中，站点={len(sites) if sites else 'all'}，时间窗=不限（回溯{since_days}天）。"
                if unbounded_range
                else f"实时采集候选发现中，站点={len(sites) if sites else 'all'}，时间窗={since_days}天。"
            ),
            "run_id": run_id,
        },
    )

    discover_args = _realtime_base_args(sites, since_days)
    discover_args.extend(
        [
            "--phase",
            "discover",
            "--output-file",
            str(discover_output_file),
            "--report-file",
            str(discover_report_file),
            "--garble-report-file",
            str(discover_garble_file),
            "--candidates-out",
            str(discover_candidates_file),
        ]
    )
    discover_code, discover_stdout, discover_stderr = _run_spider_command(
        discover_args,
        extra_env=_targeted_spider_env(unbounded_range=unbounded_range),
    )
    discover_payload = _load_json(discover_candidates_file)
    discovered_candidates = discover_payload if isinstance(discover_payload, list) else []
    if not unbounded_range:
        search_candidates, search_meta = _targeted_search_candidate_boost(platforms, game_tokens)

    merged_candidates = _merge_candidate_sources(discovered_candidates, history_candidates, search_candidates)
    if discover_code != 0:
        if _is_scrapy_dependency_error(discover_stdout, discover_stderr):
            return _run_realtime_collect_search_only(
                sites=sites,
                since_days=since_days,
                progress_path=progress_path,
                run_id=run_id,
                unbounded_range=unbounded_range,
                start_day=start_day,
                end_day=end_day,
                platforms=platforms,
                game_tokens=game_tokens,
                match_mode=match_mode,
                threshold=threshold,
                runtime_check=runtime_check,
                fallback_reason="scrapy_missing_after_discover_failed",
            )
        fallback_rows, fallback_meta = _run_realtime_collect_full(
            sites=sites,
            since_days=since_days,
            progress_path=progress_path,
            run_id=run_id,
            unbounded_range=unbounded_range,
        )
        fallback_meta["strategy"] = "full_fallback_after_discover_failed"
        fallback_meta["discover_meta"] = {
            "returncode": discover_code,
            "stdout_tail": discover_stdout[-2000:],
            "stderr_tail": discover_stderr[-2000:],
            "candidate_count": len(merged_candidates),
            "search_meta": search_meta,
            "history_search_meta": history_search_meta,
            "history_first_attempt": history_first_attempt,
        }
        return fallback_rows, fallback_meta

    selected_candidates, prefilter_stats = _prefilter_realtime_candidates(
        candidates=merged_candidates,
        start_day=start_day,
        end_day=end_day,
        platforms=platforms,
        game_tokens=prefilter_tokens,
        match_mode=match_mode,
        threshold=threshold,
    )

    if not selected_candidates:
        combined_rows = _combine_items(history_first_rows, [])
        return combined_rows, {
            "ok": True,
            "strategy": "discover_prefilter",
            "discover_returncode": discover_code,
            "discover_stdout_tail": discover_stdout[-2000:],
            "discover_stderr_tail": discover_stderr[-2000:],
            "discover_candidates": len(merged_candidates),
            "search_meta": search_meta,
            "history_search_meta": history_search_meta,
            "history_first_attempt": history_first_attempt,
            "prefilter_stats": prefilter_stats,
            "prefilter_game_tokens": prefilter_tokens,
            "detail_returncode": 0,
            "detail_rows": len(combined_rows),
            "row_count": len(combined_rows),
            "output_file": detail_output_file.name,
            "report_file": detail_report_file.name,
            "garble_file": detail_garble_file.name,
        }

    detail_rows, detail_meta = _run_realtime_detail_from_candidates(
        sites=sites,
        since_days=since_days,
        progress_path=progress_path,
        run_id=run_id,
        unbounded_range=unbounded_range,
        selected_candidates=selected_candidates,
        selected_candidates_file=selected_candidates_file,
        detail_output_file=detail_output_file,
        detail_report_file=detail_report_file,
        detail_garble_file=detail_garble_file,
        progress_message=f"实时详情抓取中（预筛后 {len(selected_candidates)} 条候选）。",
    )
    if int(detail_meta.get("detail_returncode", 0)) != 0 and not detail_rows and _is_scrapy_dependency_error(
        str(detail_meta.get("detail_stdout_tail", "")),
        str(detail_meta.get("detail_stderr_tail", "")),
    ):
        return _run_realtime_collect_search_only(
            sites=sites,
            since_days=since_days,
            progress_path=progress_path,
            run_id=run_id,
            unbounded_range=unbounded_range,
            start_day=start_day,
            end_day=end_day,
            platforms=platforms,
            game_tokens=game_tokens,
            match_mode=match_mode,
            threshold=threshold,
            runtime_check=runtime_check,
            fallback_reason="scrapy_missing_after_detail_failed",
        )
    detail_rows = _combine_items(history_first_rows, detail_rows)
    detail_meta["detail_rows"] = len(detail_rows)
    detail_meta["row_count"] = len(detail_rows)
    return detail_rows, {
        "ok": bool(detail_meta.get("detail_returncode", 1) == 0),
        "strategy": "discover_prefilter",
        "discover_returncode": discover_code,
        "discover_stdout_tail": discover_stdout[-2000:],
        "discover_stderr_tail": discover_stderr[-2000:],
        "discover_candidates": len(merged_candidates),
        "search_meta": search_meta,
        "history_search_meta": history_search_meta,
        "history_first_attempt": history_first_attempt,
        "prefilter_stats": prefilter_stats,
        "prefilter_game_tokens": prefilter_tokens,
        "runtime_check": runtime_check,
        **detail_meta,
    }


def _run_realtime_collect(
    sites: list[str],
    since_days: int,
    progress_path: Path,
    run_id: str,
    unbounded_range: bool,
    start_day: date | None,
    end_day: date | None,
    platforms: list[str],
    game_tokens: list[str],
    match_mode: str,
    threshold: int,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    runtime_check = _probe_spider_runtime()
    if not bool(runtime_check.get("scrapy_available")):
        return _run_realtime_collect_search_only(
            sites=sites,
            since_days=since_days,
            progress_path=progress_path,
            run_id=run_id,
            unbounded_range=unbounded_range,
            start_day=start_day,
            end_day=end_day,
            platforms=platforms,
            game_tokens=game_tokens,
            match_mode=match_mode,
            threshold=threshold,
            runtime_check=runtime_check,
            fallback_reason="scrapy_missing_preflight",
        )
    policy = str(os.getenv("TARGETED_REALTIME_PREFILTER", "auto") or "auto").strip().lower()
    if policy in {"off", "false", "0"}:
        return _run_realtime_collect_full(
            sites=sites,
            since_days=since_days,
            progress_path=progress_path,
            run_id=run_id,
            unbounded_range=unbounded_range,
        )

    use_prefilter = bool(game_tokens)
    if policy in {"on", "true", "1", "force"}:
        use_prefilter = True
    if use_prefilter:
        return _run_realtime_collect_prefilter(
            sites=sites,
            since_days=since_days,
            progress_path=progress_path,
            run_id=run_id,
            unbounded_range=unbounded_range,
            start_day=start_day,
            end_day=end_day,
            platforms=platforms,
            game_tokens=game_tokens,
            match_mode=match_mode,
            threshold=threshold,
        )
    return _run_realtime_collect_full(
        sites=sites,
        since_days=since_days,
        progress_path=progress_path,
        run_id=run_id,
        unbounded_range=unbounded_range,
    )


def _date_in_range(source: str, start_day: date | None, end_day: date | None) -> tuple[bool, str]:
    # No date bounds means full history mode: do not filter by source_date.
    if start_day is None and end_day is None:
        return True, ""
    day = _parse_date(source)
    if day is None:
        return False, "no_date"
    if start_day and day < start_day:
        return False, "out_of_range"
    if end_day and day > end_day:
        return False, "out_of_range"
    return True, ""


def _ratio(left: str, right: str) -> float:
    if _token_set_ratio is not None:
        try:
            return float(_token_set_ratio(left, right))
        except Exception:
            return 0.0
    import difflib

    return round(difflib.SequenceMatcher(None, left, right).ratio() * 100, 2)


def _game_keyword_tokens(game_tokens: list[str]) -> list[str]:
    if not game_tokens:
        return []
    source = list(game_tokens) + _build_relaxed_game_tokens(game_tokens)
    out: list[str] = []
    seen: set[str] = set()
    generic_tokens = {
        "remaster",
        "remastered",
        "remake",
        "edition",
        "definitive",
        "deluxe",
        "complete",
        "重制版",
        "重制",
        "复刻版",
        "复刻",
        "版本",
        "版",
    }
    for token in source:
        clean = re.sub(r"\s+", " ", str(token or "")).strip().lower()
        if not clean:
            continue
        compact = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", clean)
        if len(compact) >= 3 and compact not in seen and compact not in generic_tokens:
            seen.add(compact)
            out.append(compact)
        for part in re.split(r"[^0-9a-z\u4e00-\u9fff]+", clean):
            p = part.strip()
            if len(p) < 3:
                continue
            if p in generic_tokens:
                continue
            if p in seen:
                continue
            seen.add(p)
            out.append(p)
    out.sort(key=len, reverse=True)
    return out


def _game_core_tokens(game_tokens: list[str]) -> list[str]:
    if not game_tokens:
        return []
    source = list(game_tokens) + _build_relaxed_game_tokens(game_tokens)
    out: list[str] = []
    seen: set[str] = set()
    generic = {
        "game",
        "games",
        "edition",
        "remaster",
        "remastered",
        "remake",
        "definitive",
        "deluxe",
        "complete",
        "版本",
        "游戏",
        "重制",
        "重制版",
        "复刻",
        "复刻版",
    }

    def add_token(value: str) -> None:
        token = str(value or "").strip().lower()
        if len(token) < 2 or token in generic or token in seen:
            return
        seen.add(token)
        out.append(token)

    for token in source:
        raw = re.sub(r"\s+", " ", str(token or "")).strip().lower()
        if not raw:
            continue
        raw = re.sub(r"(?i)\b(remaster(?:ed)?|remake|definitive|deluxe|complete|edition|game|games)\b", " ", raw)
        raw = re.sub(r"(重制版|重制|复刻版|复刻|版本|游戏)", " ", raw)
        raw = re.sub(r"[0-9０-９]+", " ", raw)
        raw = re.sub(r"\s+", " ", raw).strip()
        if not raw:
            continue
        for cjk in re.findall(r"[\u4e00-\u9fff]{2,}", raw):
            add_token(cjk)
        for ascii_word in re.findall(r"[a-z]{4,}", raw):
            add_token(ascii_word)
        compact_ascii = re.sub(r"[^a-z]", "", raw)
        if len(compact_ascii) >= 5:
            add_token(compact_ascii)

    out.sort(key=len, reverse=True)
    return out


def _match_tokens_in_text(text: str, tokens: list[str], min_len: int = 2) -> str:
    raw = str(text or "").strip().lower()
    if not raw:
        return ""
    compact = re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", raw)
    for token in tokens:
        t = str(token or "").strip().lower()
        if len(t) < min_len:
            continue
        if t in raw or t in compact:
            return t
    return ""


def _match_url_keyword(url: str, game_tokens: list[str]) -> str:
    return _match_tokens_in_text(unquote(str(url or "")), _game_keyword_tokens(game_tokens), min_len=3)


def _match_text_keyword(text: str, game_tokens: list[str]) -> str:
    return _match_tokens_in_text(text, _game_keyword_tokens(game_tokens), min_len=3)


def _passes_core_guard(row: dict[str, Any], game_tokens: list[str], core_tokens: list[str] | None = None) -> bool:
    tokens = list(core_tokens or [])
    if not tokens:
        tokens = _game_core_tokens(game_tokens)
    core_tokens = tokens
    if not core_tokens:
        return True
    text = "\n".join(
        [
            str(row.get("title", "") or ""),
            str(row.get("summary", "") or ""),
            str(row.get("description", "") or ""),
            str(row.get("canonical_url") or row.get("url") or ""),
        ]
    )
    return bool(_match_tokens_in_text(text, core_tokens, min_len=2))


def _match_game(
    row: dict[str, Any],
    game_tokens: list[str],
    match_mode: str,
    threshold: int,
    title_url_only: bool = False,
    recall_mode: bool = False,
) -> tuple[bool, str, float]:
    if not game_tokens:
        return True, "", 0.0
    title = str(row.get("title", "") or "")
    summary = str(row.get("summary", "") or "")
    desc = str(row.get("description", "") or "")
    url = str(row.get("canonical_url") or row.get("url") or "")
    hay_all = f"{title}\n{summary}\n{desc}\n{url}".lower()
    hay_primary = f"{title}\n{url}".lower()
    hay = hay_primary if title_url_only else hay_all
    if match_mode == "exact":
        for token in game_tokens:
            if token.lower() in hay:
                return True, token, 100.0
        return False, "", 0.0

    best_score = 0.0
    best_token = ""
    title_lower = title.lower()
    url_lower = url.lower()
    ratio_hay = hay_all if (recall_mode and not title_url_only) else hay_primary
    for token in game_tokens:
        token_lower = token.lower()
        if token_lower in hay:
            return True, token, 100.0
        score = max(
            _ratio(token_lower, title_lower),
            _ratio(token_lower, url_lower),
            _ratio(token_lower, ratio_hay),
        )
        if score > best_score:
            best_score = score
            best_token = token
    if recall_mode:
        text_keyword = _match_text_keyword(hay_all, game_tokens)
        if text_keyword:
            return True, text_keyword, max(float(_targeted_recall_soft_threshold()), best_score)
        keyword = _match_url_keyword(url, game_tokens)
        if keyword:
            return True, keyword, max(float(_targeted_recall_soft_threshold()), best_score)
        soft_threshold = float(min(_targeted_recall_soft_threshold(), threshold))
        if best_score >= soft_threshold and best_token:
            return True, best_token, best_score
    return best_score >= float(threshold), best_token, best_score


def _site_stat_name(row: dict[str, Any]) -> str:
    platform = str(row.get("platform", "") or "").strip()
    if platform:
        return platform
    url = str(row.get("canonical_url") or row.get("url") or "").strip()
    try:
        host = urlparse(url).netloc.strip().lower()
    except Exception:
        host = ""
    return host or "(unknown)"


def _empty_site_filter_stats() -> dict[str, Any]:
    return {
        "candidate_count": 0,
        "kept": 0,
        "filtered": defaultdict(int),
    }


def _serialize_site_filter_stats(site_stats: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for site_name, stats in site_stats.items():
        filtered = stats.get("filtered")
        filtered_map = dict(filtered) if isinstance(filtered, (dict, defaultdict)) else {}
        rows.append(
            {
                "site": site_name,
                "candidate_count": int(stats.get("candidate_count", 0)),
                "kept": int(stats.get("kept", 0)),
                "filtered": dict(sorted(filtered_map.items(), key=lambda item: item[0])),
            }
        )
    rows.sort(key=lambda row: (-int(row.get("candidate_count", 0)), str(row.get("site", ""))))
    return rows


def _filter_items(
    items: list[dict[str, Any]],
    start_day: date | None,
    end_day: date | None,
    platforms: list[str],
    game_tokens: list[str],
    match_mode: str,
    threshold: int,
    title_url_only: bool = False,
) -> tuple[list[dict[str, Any]], dict[str, int], list[dict[str, Any]]]:
    keep: list[dict[str, Any]] = []
    recall_mode = _targeted_recall_mode() and bool(game_tokens)
    require_core_guard = recall_mode and _targeted_recall_require_core()
    core_tokens = _game_core_tokens(game_tokens) if require_core_guard else []
    enforce_site_scope = not recall_mode
    site_stats: dict[str, dict[str, Any]] = {}
    stats = {
        "total_input": len(items),
        "platform_filtered": 0,
        "site_scope_filtered": 0,
        "no_date": 0,
        "out_of_range": 0,
        "no_game_match": 0,
        "core_guard_filtered": 0,
        "kept": 0,
    }
    platform_set = {p.lower() for p in platforms if p}
    for row in items:
        if not isinstance(row, dict):
            continue
        site_name = _site_stat_name(row)
        site_entry = site_stats.setdefault(site_name, _empty_site_filter_stats())
        site_entry["candidate_count"] = int(site_entry.get("candidate_count", 0)) + 1
        if platform_set:
            platform = str(row.get("platform", "") or "").strip().lower()
            if platform not in platform_set:
                stats["platform_filtered"] += 1
                site_entry["filtered"]["platform_filtered"] += 1
                continue
        if enforce_site_scope and not _passes_targeted_site_scope(row):
            stats["site_scope_filtered"] += 1
            site_entry["filtered"]["site_scope_filtered"] += 1
            continue
        ok_date, reason = _date_in_range(str(row.get("source_date", "") or ""), start_day, end_day)
        if not ok_date:
            if reason == "no_date":
                stats["no_date"] += 1
                site_entry["filtered"]["no_date"] += 1
            else:
                stats["out_of_range"] += 1
                site_entry["filtered"]["out_of_range"] += 1
            continue
        matched, token, score = _match_game(
            row,
            game_tokens,
            match_mode,
            threshold,
            title_url_only=title_url_only,
            recall_mode=recall_mode,
        )
        if not matched:
            stats["no_game_match"] += 1
            site_entry["filtered"]["no_game_match"] += 1
            continue
        if require_core_guard and not _passes_core_guard(row, game_tokens, core_tokens=core_tokens):
            stats["core_guard_filtered"] += 1
            site_entry["filtered"]["core_guard_filtered"] += 1
            continue
        item = dict(row)
        item["targeted_match_mode"] = match_mode if game_tokens else "none"
        item["targeted_match_token"] = token
        item["targeted_match_score"] = round(score, 2)
        keep.append(item)
        site_entry["kept"] = int(site_entry.get("kept", 0)) + 1
    stats["kept"] = len(keep)
    return keep, stats, _serialize_site_filter_stats(site_stats)


def _query_output_paths(output_file: str, report_file: str, run_id: str) -> tuple[Path, Path]:
    out_path = Path(output_file).resolve() if output_file else DATA_DIR / f"targeted_data_{run_id}.json"
    rep_path = Path(report_file).resolve() if report_file else DATA_DIR / f"targeted_report_{run_id}.json"
    return out_path, rep_path


def _run_query(args: argparse.Namespace) -> int:
    _load_dotenv()
    run_started_at = datetime.now()
    run_id = run_started_at.strftime("%Y%m%d_%H%M%S")
    progress_file = _progress_path(args.progress_file)
    start_day, end_day, range_error = _normalize_range(args.start_date, args.end_date)
    if range_error:
        _save_progress(
            progress_file,
            {
                "running": False,
                "phase": "failed",
                "percent": 0,
                "message": "开始日期不能晚于结束日期。",
                "finished_at": datetime.now().isoformat(),
            },
        )
        print("ERROR: start_date later than end_date")
        return 2

    requested_match_mode = "fuzzy" if str(args.match_mode).strip().lower() == "fuzzy" else "exact"
    requested_threshold = int(args.fuzzy_threshold or 70)
    threshold = max(60, min(90, requested_threshold))
    game_tokens = _expand_game_tokens_with_aliases(_split_tokens(args.game_query))
    recall_mode = _targeted_recall_mode() and bool(game_tokens)
    match_mode = requested_match_mode
    if recall_mode and match_mode == "exact":
        match_mode = "fuzzy"
    if recall_mode and match_mode == "fuzzy":
        threshold = min(max(35, min(90, requested_threshold)), _targeted_recall_fuzzy_threshold())
    platforms = _normalize_site_names(args.platforms)
    sites = _normalize_site_names(args.sites)
    data_mode = "history_plus_realtime" if str(args.data_mode).strip().lower() == "history_plus_realtime" else "history_only"

    _save_progress(
        progress_file,
        {
            "running": True,
            "phase": "loading_history",
            "percent": 3,
            "message": "加载历史采集数据中。",
            "run_id": run_id,
            "request": {
                "start_date": start_day.isoformat() if start_day else "",
                "end_date": end_day.isoformat() if end_day else "",
                "platforms": platforms,
                "game_query": args.game_query or "",
                "requested_match_mode": requested_match_mode,
                "match_mode": match_mode,
                "requested_fuzzy_threshold": requested_threshold,
                "fuzzy_threshold": threshold,
                "recall_mode": recall_mode,
                "data_mode": data_mode,
            },
        },
    )

    history_items, history_files, history_text_normalization = _load_history_items(
        platforms=platforms,
        game_tokens=game_tokens,
        match_mode=match_mode,
        threshold=threshold,
    )
    realtime_items: list[dict[str, Any]] = []
    realtime_meta: dict[str, Any] = {"ok": False, "row_count": 0}
    if data_mode == "history_plus_realtime":
        since_days = _compute_since_days(start_day)
        realtime_items, realtime_meta = _run_realtime_collect(
            sites=sites,
            since_days=since_days,
            progress_path=progress_file,
            run_id=run_id,
            unbounded_range=(start_day is None and end_day is None),
            start_day=start_day,
            end_day=end_day,
            platforms=platforms,
            game_tokens=game_tokens,
            match_mode=match_mode,
            threshold=threshold,
        )

    _save_progress(
        progress_file,
        {
            "running": True,
            "phase": "filtering",
            "percent": 55,
            "message": "执行日期/平台/游戏条件过滤中。",
            "run_id": run_id,
        },
    )

    all_items = _combine_items(history_items, realtime_items)
    kept, stats, site_stats = _filter_items(
        items=all_items,
        start_day=start_day,
        end_day=end_day,
        platforms=platforms,
        game_tokens=game_tokens,
        match_mode=match_mode,
        threshold=threshold,
    )
    effective_tokens = list(game_tokens)
    fallback_info: dict[str, Any] = {"applied": False}
    if game_tokens and len(kept) < _relaxed_fallback_min_keep():
        relaxed_tokens = _build_relaxed_game_tokens(game_tokens)
        if relaxed_tokens and set(t.lower() for t in relaxed_tokens) != set(t.lower() for t in game_tokens):
            kept_relaxed, stats_relaxed, site_stats_relaxed = _filter_items(
                items=all_items,
                start_day=start_day,
                end_day=end_day,
                platforms=platforms,
                game_tokens=relaxed_tokens,
                match_mode=match_mode,
                threshold=threshold,
                title_url_only=True,
            )
            fallback_info = {
                "applied": True,
                "reason": "insufficient_result_with_original_tokens",
                "original_tokens": game_tokens,
                "relaxed_tokens": relaxed_tokens,
                "kept_with_original_tokens": len(kept),
                "kept_with_relaxed_tokens": len(kept_relaxed),
                "title_url_only": True,
            }
            if len(kept_relaxed) > len(kept):
                kept = kept_relaxed
                stats = stats_relaxed
                site_stats = site_stats_relaxed
                effective_tokens = relaxed_tokens
    kept = sorted(kept, key=lambda x: str(x.get("source_date", "")), reverse=True)
    out_path, rep_path = _query_output_paths(args.output_file, args.report_file, run_id)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rep_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(kept, ensure_ascii=False, indent=2), encoding="utf-8")

    run_finished_at = datetime.now()
    duration_seconds = round((run_finished_at - run_started_at).total_seconds(), 3)
    report = {
        "started_at": run_started_at.isoformat(),
        "finished_at": run_finished_at.isoformat(),
        "duration_seconds": duration_seconds,
        "run_id": run_id,
        "status": "ok",
        "request": {
            "start_date": start_day.isoformat() if start_day else "",
            "end_date": end_day.isoformat() if end_day else "",
            "platforms": platforms,
            "game_query": args.game_query or "",
            "game_tokens": game_tokens,
            "effective_game_tokens": effective_tokens,
            "requested_match_mode": requested_match_mode,
            "match_mode": match_mode,
            "requested_fuzzy_threshold": requested_threshold,
            "fuzzy_threshold": threshold,
            "recall_mode": recall_mode,
            "data_mode": data_mode,
            "sites": sites,
            "realtime_strategy": str(realtime_meta.get("strategy", "none")) if data_mode == "history_plus_realtime" else "none",
            "fallback": fallback_info,
        },
        "source_stats": {
            "history_files": history_files,
            "history_count": len(history_items),
            "history_text_normalization": history_text_normalization,
            "realtime_count": len(realtime_items),
            "realtime_meta": realtime_meta,
            "combined_count": len(all_items),
        },
        "filter_stats": stats,
        "site_stats": site_stats,
        "output_files": {
            "data_file": out_path.name,
            "report_file": rep_path.name,
        },
    }
    rep_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    _save_progress(
        progress_file,
        {
            "running": False,
            "phase": "done",
            "percent": 100,
            "message": f"精准采集完成，命中 {len(kept)} 条。",
            "run_id": run_id,
            "data_file": out_path.name,
            "report_file": rep_path.name,
            "finished_at": run_finished_at.isoformat(),
        },
    )
    print(json.dumps({"ok": True, "data_file": str(out_path), "report_file": str(rep_path), "kept": len(kept)}, ensure_ascii=False))
    return 0


def _valid_email(email: str) -> bool:
    return bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", str(email or "").strip()))


def _resolve_group_recipients(group: str) -> list[str]:
    payload = config_service.load_config()
    recipients = config_service.list_recipients(payload)
    resolved: list[str] = []
    seen: set[str] = set()
    for row in recipients:
        if not isinstance(row, dict):
            continue
        if not bool(row.get("enabled", True)):
            continue
        groups = row.get("groups", [])
        if not isinstance(groups, list) or group not in [str(g).strip() for g in groups]:
            continue
        email = str(row.get("email", "")).strip()
        if not _valid_email(email):
            continue
        key = email.lower()
        if key in seen:
            continue
        seen.add(key)
        resolved.append(email)
    return resolved


def _latest_targeted_data_file() -> Path | None:
    files = _latest_files("targeted_data")
    return files[0] if files else None


def _build_targeted_html(items: list[dict[str, Any]], title: str) -> str:
    lines = [
        "<!doctype html><html lang='zh'><head><meta charset='utf-8' />",
        f"<title>{title}</title>",
        "<style>body{font-family:Arial,Helvetica,sans-serif;background:#f4f6f8;padding:18px;color:#111} .card{background:#fff;border:1px solid #e6e9ef;border-radius:10px;padding:12px;margin-top:10px;} .meta{color:#555;font-size:12px;margin-bottom:6px;} a{color:#2563eb;text-decoration:none;}</style>",
        "</head><body>",
        f"<h2>{title}</h2>",
        f"<div class='meta'>生成时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')} · 条目：{len(items)}</div>",
    ]
    for row in items:
        t = str(row.get("title", "") or "").strip()
        d = str(row.get("source_date", "") or "-").strip()
        p = str(row.get("platform", "") or "-").strip()
        s = str(row.get("summary") or row.get("description") or "摘要暂缺").strip()
        u = str(row.get("canonical_url") or row.get("url") or "").strip()
        token = str(row.get("targeted_match_token", "") or "").strip()
        score = str(row.get("targeted_match_score", "") or "").strip()
        lines.append("<div class='card'>")
        lines.append(f"<div><strong>{t}</strong></div>")
        lines.append(f"<div class='meta'>{d} · {p}</div>")
        if token:
            lines.append(f"<div class='meta'>命中：{token}（{score}）</div>")
        lines.append(f"<div>{s}</div>")
        if u:
            lines.append(f"<div style='margin-top:6px;'><a href='{u}' target='_blank'>原文链接</a></div>")
        lines.append("</div>")
    lines.append("</body></html>")
    return "".join(lines)


def _send_email(sender: str, password: str, receiver: str, subject: str, html_body: str) -> tuple[bool, str]:
    msg = MIMEMultipart("alternative")
    msg["From"] = sender
    msg["To"] = receiver
    msg["Subject"] = subject
    msg.attach(MIMEText(html_body, "html", "utf-8"))
    try:
        server = smtplib.SMTP("smtp.qq.com", 587, timeout=30)
        server.starttls()
        server.login(sender, password)
        server.sendmail(sender, receiver, msg.as_string())
        server.quit()
        return True, ""
    except Exception as exc:
        return False, str(exc)


def _run_send(args: argparse.Namespace) -> int:
    _load_dotenv()
    data_file = Path(args.result_file).resolve() if args.result_file else _latest_targeted_data_file()
    if not data_file or not data_file.exists():
        print("ERROR: targeted_data file not found.")
        return 2
    payload = _load_json(data_file)
    if not isinstance(payload, list):
        print("ERROR: targeted_data invalid.")
        return 2
    rows = [row for row in payload if isinstance(row, dict)]
    group = str(args.group or "daily").strip() or "daily"
    selected = _split_tokens(args.selected_emails)
    selected = [x for x in selected if _valid_email(x)]
    group_recipients = _resolve_group_recipients(group)
    recipients: list[str] = []
    seen: set[str] = set()
    for email in group_recipients + selected:
        key = email.lower()
        if key in seen:
            continue
        seen.add(key)
        recipients.append(email)
    if not recipients:
        print("ERROR: no recipients resolved.")
        return 2

    sender = str(os.getenv("GAME_INFO_EMAIL_SENDER", "")).strip()
    password = str(os.getenv("GAME_INFO_EMAIL_PASSWORD", "")).strip()
    if not sender or not password:
        print("ERROR: GAME_INFO_EMAIL_SENDER/GAME_INFO_EMAIL_PASSWORD missing.")
        return 2

    subject = str(args.subject or f"精准采集结果_{datetime.now().strftime('%Y%m%d_%H%M')}").strip()
    html_body = _build_targeted_html(rows, subject)
    details: list[dict[str, Any]] = []
    success = 0
    failed = 0
    for receiver in recipients:
        ok, err = _send_email(sender, password, receiver, subject, html_body)
        details.append({"receiver": receiver, "status": "success" if ok else "failed", "error": err})
        if ok:
            success += 1
        else:
            failed += 1

    report = {
        "started_at": datetime.now().isoformat(),
        "finished_at": datetime.now().isoformat(),
        "group": group,
        "result_file": data_file.name,
        "total_targets": len(recipients),
        "success_count": success,
        "failed_count": failed,
        "details": details,
    }
    report_file = DATA_DIR / f"targeted_send_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    report_file.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": failed == 0, "success_count": success, "failed_count": failed, "report_file": str(report_file)}, ensure_ascii=False))
    return 0 if failed == 0 else 1


def _extract_model_text(payload: dict[str, Any], wire_api: str) -> str:
    if wire_api == "responses":
        text = str(payload.get("output_text", "") or "").strip()
        if text:
            return text
        output = payload.get("output")
        if isinstance(output, list):
            chunks: list[str] = []
            for row in output:
                if not isinstance(row, dict):
                    continue
                content = row.get("content")
                if isinstance(content, list):
                    for part in content:
                        if isinstance(part, dict):
                            part_text = str(part.get("text", "") or "").strip()
                            if part_text:
                                chunks.append(part_text)
            if chunks:
                return "\n".join(chunks)
        return ""

    choices = payload.get("choices", [])
    if not isinstance(choices, list) or not choices:
        return ""
    message = choices[0].get("message", {}) if isinstance(choices[0], dict) else {}
    return str(message.get("content", "") or "").strip()


def _chat_with_image(provider_cfg: dict[str, Any], image_path: Path, override_key: str | None = None) -> tuple[bool, str]:
    base_url = str(provider_cfg.get("base_url", "") or "").strip().rstrip("/")
    model = str(provider_cfg.get("model", "") or "").strip()
    wire_api = str(provider_cfg.get("wire_api", "responses") or "responses").strip().lower()
    api_key_env = str(provider_cfg.get("api_key_env", "OPENAI_API_KEY") or "OPENAI_API_KEY").strip()
    api_key = str(override_key or os.getenv(api_key_env, "")).strip()
    if not base_url or not model or not api_key:
        return False, "missing_base_url_or_model_or_api_key"

    mime = mimetypes.guess_type(str(image_path))[0] or "image/png"
    b64 = base64.b64encode(image_path.read_bytes()).decode("ascii")
    image_data_url = f"data:{mime};base64,{b64}"
    prompt = (
        "识别这张图可能对应的游戏。"
        "请只输出 JSON：{\"candidates\":[{\"name\":\"游戏名\",\"confidence\":0-1,\"reason\":\"简短理由\"}],\"best_guess\":\"名称\"}。"
    )
    if wire_api == "responses":
        body = {
            "model": model,
            "input": [
                {
                    "role": "user",
                    "content": [
                        {"type": "input_text", "text": prompt},
                        {"type": "input_image", "image_url": image_data_url},
                    ],
                }
            ],
            "temperature": 0.2,
            "store": False,
        }
        url = f"{base_url}/responses"
    else:
        body = {
            "model": model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": image_data_url}},
                    ],
                }
            ],
            "temperature": 0.2,
        }
        url = f"{base_url}/chat/completions"

    try:
        req = urlrequest.Request(
            url=url,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        )
        with urlrequest.urlopen(req, timeout=60) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
        payload = json.loads(raw)
        text = _extract_model_text(payload, wire_api=wire_api)
        return True, text
    except urlerror.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="ignore")
        except Exception:
            detail = ""
        return False, f"http_{exc.code}:{detail[:240]}"
    except Exception as exc:
        return False, f"request_error:{exc}"


def _extract_json_block(text: str) -> dict[str, Any]:
    raw = str(text or "").strip()
    if not raw:
        return {}
    fenced = re.search(r"```(?:json)?\s*(\{[\s\S]*\})\s*```", raw, re.IGNORECASE)
    if fenced:
        raw = fenced.group(1).strip()
    else:
        start = raw.find("{")
        end = raw.rfind("}")
        if start >= 0 and end > start:
            raw = raw[start : end + 1]
    try:
        payload = json.loads(raw)
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _run_identify_image(args: argparse.Namespace) -> int:
    _load_dotenv()
    image_path = Path(args.image_path).resolve()
    if not image_path.exists():
        print(json.dumps({"ok": False, "code": "image_not_found", "message": str(image_path)}, ensure_ascii=False))
        return 2

    cfg = ai_config_service.load_config()
    provider_name, provider_cfg = ai_config_service.get_provider(cfg, args.provider)
    if not provider_cfg:
        print(json.dumps({"ok": False, "code": "provider_not_found"}, ensure_ascii=False))
        return 2
    ok, content = _chat_with_image(provider_cfg, image_path, override_key=(args.temp_api_key or None))
    if not ok:
        print(json.dumps({"ok": False, "code": "identify_failed", "message": content}, ensure_ascii=False))
        return 1
    parsed = _extract_json_block(content)
    candidates = parsed.get("candidates", []) if isinstance(parsed.get("candidates", []), list) else []
    best_guess = str(parsed.get("best_guess", "") or "").strip()
    result = {
        "ok": True,
        "provider": provider_name,
        "image": image_path.name,
        "best_guess": best_guess,
        "candidates": candidates[:8],
        "raw_preview": content[:600],
    }
    report_file = DATA_DIR / f"targeted_identify_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    report_file.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    result["report_file"] = report_file.name
    print(json.dumps(result, ensure_ascii=False))
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Targeted query tools")
    sub = parser.add_subparsers(dest="command")

    query = sub.add_parser("query", help="run targeted query")
    query.add_argument("--start-date", default="")
    query.add_argument("--end-date", default="")
    query.add_argument("--platforms", default="")
    query.add_argument("--sites", default="")
    query.add_argument("--game-query", default="")
    query.add_argument("--match-mode", choices=["exact", "fuzzy"], default="exact")
    query.add_argument("--fuzzy-threshold", type=int, default=70)
    query.add_argument("--data-mode", choices=["history_only", "history_plus_realtime"], default="history_plus_realtime")
    query.add_argument("--progress-file", default="")
    query.add_argument("--output-file", default="")
    query.add_argument("--report-file", default="")

    send = sub.add_parser("send", help="send targeted result by email")
    send.add_argument("--result-file", default="")
    send.add_argument("--group", default="daily")
    send.add_argument("--selected-emails", default="")
    send.add_argument("--subject", default="")

    identify = sub.add_parser("identify-image", help="identify game name from image")
    identify.add_argument("--image-path", required=True)
    identify.add_argument("--provider", default="")
    identify.add_argument("--temp-api-key", default="")

    args = parser.parse_args()
    if args.command == "query":
        raise SystemExit(_run_query(args))
    if args.command == "send":
        raise SystemExit(_run_send(args))
    if args.command == "identify-image":
        raise SystemExit(_run_identify_image(args))
    parser.print_help()


if __name__ == "__main__":
    main()
