#!/usr/bin/env python3
"""
扩展版游戏行业爬虫（重构版）
- 列表页发现详情链接
- 详情页抽取结构化字段
- 质量门禁 + 去重 + 时间窗口过滤（最近 N 天）
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import os
import uuid
import logging
import contextlib
import io
import time
import requests
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse, parse_qsl, urlencode
from xml.etree import ElementTree as ET

import scrapy
from scrapy.crawler import CrawlerProcess
try:
    import feedparser as _feedparser
except Exception:  # pragma: no cover
    _feedparser = None

try:
    from rapidfuzz.fuzz import token_set_ratio as _token_set_ratio
except Exception:  # pragma: no cover
    _token_set_ratio = None

BASE_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = BASE_DIR / "配置文件"
DATA_DIR = BASE_DIR / "原始数据"
DEFAULT_CONFIG_FILE = CONFIG_DIR / "spider_config_extended.json"

_BLOCKED_RESOURCE_TYPES = {"image", "media", "font", "stylesheet"}
UNICODE_ESCAPE_RE = re.compile(r"\\u([0-9a-fA-F]{4})|\\U([0-9a-fA-F]{8})")
FORBIDDEN_ESCAPE_RE = re.compile(r"\\u[0-9a-fA-F]{4}|\\U[0-9a-fA-F]{8}")
ESCAPE_TOKEN_RE = re.compile(r"\\u[0-9a-fA-F]{4}|\\U[0-9a-fA-F]{8}")
GARBLED_HINT_TOKENS = [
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

FALLBACK_REQUEST_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Referer": "https://www.google.com/",
}


def _route_block(route, request):
    if request.resource_type in _BLOCKED_RESOURCE_TYPES:
        return route.abort()
    return route.continue_()


@dataclass
class SiteStats:
    list_pages: int = 0
    detail_pages: int = 0
    items_kept: int = 0
    items_filtered: int = 0
    failed_requests: int = 0
    last_error: str = ""


@dataclass
class CrawlReport:
    start_time: str
    end_time: str = ""
    duration_seconds: float = 0.0
    sites: dict[str, SiteStats] = field(default_factory=dict)
    filtered_reasons: dict[str, int] = field(default_factory=dict)
    filtered_samples: list[dict[str, Any]] = field(default_factory=list)
    garble_stats: dict[str, Any] = field(
        default_factory=lambda: {
            "total_checked": 0,
            "hit_count": 0,
            "by_field": {},
            "actions": {},
            "samples": [],
        }
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "start_time": self.start_time,
            "end_time": self.end_time,
            "duration_seconds": self.duration_seconds,
            "sites": {name: stats.__dict__ for name, stats in self.sites.items()},
            "filtered_reasons": self.filtered_reasons,
            "filtered_samples": self.filtered_samples,
            "garble_stats": self.garble_stats,
        }


def load_config(config_file: str | None) -> dict[str, Any] | None:
    if config_file is None:
        config_path = DEFAULT_CONFIG_FILE
    else:
        candidate = Path(config_file)
        if candidate.is_absolute():
            config_path = candidate
        elif candidate.exists():
            config_path = candidate
        elif (BASE_DIR / candidate).exists():
            config_path = BASE_DIR / candidate
        else:
            config_path = CONFIG_DIR / candidate

    try:
        return json.loads(config_path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        print(f"配置文件 {config_path} 不存在")
        return None
    except json.JSONDecodeError as exc:
        print(f"配置文件 {config_path} 格式错误: {exc}")
        return None


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_date_text(text: str) -> date | None:
    if not text:
        return None
    text = text.strip()
    normalized = text.replace("年", "-").replace("月", "-").replace("日", "")
    normalized = re.sub(r"\s+", " ", normalized).strip()

    extracted_dates = []
    for match in re.finditer(r"(20\d{2})[-/\.](\d{1,2})[-/\.](\d{1,2})", normalized):
        candidate = _safe_date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        if candidate:
            extracted_dates.append(candidate)

    month_map = {
        "jan": 1,
        "january": 1,
        "feb": 2,
        "february": 2,
        "mar": 3,
        "march": 3,
        "apr": 4,
        "april": 4,
        "may": 5,
        "jun": 6,
        "june": 6,
        "jul": 7,
        "july": 7,
        "aug": 8,
        "august": 8,
        "sep": 9,
        "sept": 9,
        "september": 9,
        "oct": 10,
        "october": 10,
        "nov": 11,
        "november": 11,
        "dec": 12,
        "december": 12,
    }

    for match in re.finditer(r"(?i)(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+(\d{1,2}),?\s+(20\d{2})", normalized):
        month = month_map.get(match.group(1).lower())
        candidate = _safe_date(int(match.group(3)), month or 0, int(match.group(2)))
        if candidate:
            extracted_dates.append(candidate)

    for match in re.finditer(r"(?i)(\d{1,2})\s+(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?),?\s+(20\d{2})", normalized):
        month = month_map.get(match.group(2).lower())
        candidate = _safe_date(int(match.group(3)), month or 0, int(match.group(1)))
        if candidate:
            extracted_dates.append(candidate)

    current_year = datetime.now().year
    if not extracted_dates:
        for match in re.finditer(r"(\d{1,2})\s*月\s*(\d{1,2})\s*日", text):
            candidate = _safe_date(current_year, int(match.group(1)), int(match.group(2)))
            if candidate:
                extracted_dates.append(candidate)

    if extracted_dates:
        return max(extracted_dates)

    formats = [
        "%Y-%m-%d",
        "%Y/%m/%d",
        "%Y.%m.%d",
        "%d %B %Y",
        "%B %d, %Y",
        "%d %b %Y",
        "%b %d, %Y",
        "%Y-%m-%d %H:%M",
        "%Y/%m/%d %H:%M",
        "%Y.%m.%d %H:%M",
        "%Y-%m-%dT%H:%M:%S",
        "%Y-%m-%dT%H:%M:%S%z",
    ]
    for fmt in formats:
        try:
            return datetime.strptime(normalized, fmt).date()
        except ValueError:
            pass

    return None


def extract_date_from_url(url: str) -> date | None:
    if not url:
        return None
    patterns = [
        r"(20\d{2})(\d{2})(\d{2})",
        r"(20\d{2})-(\d{2})-(\d{2})",
        r"(20\d{2})/(\d{2})/(\d{2})",
    ]
    for pattern in patterns:
        match = re.search(pattern, url)
        if match:
            return _safe_date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    month_match = re.search(r"(20\d{2})(\d{2})", url)
    if month_match:
        return _safe_date(int(month_match.group(1)), int(month_match.group(2)), 1)
    return None


def normalize_url(url: str) -> str:
    if not url:
        return url
    url = url.strip()
    parts = urlparse(url)
    query_pairs = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_")
        and k.lower() not in {"spm", "from", "ref", "fbclid", "gclid", "igshid", "msclkid"}
    ]
    cleaned = parts._replace(query=urlencode(query_pairs, doseq=True), fragment="")
    return urlunparse(cleaned)


def clean_text(value: str) -> str:
    value = re.sub(r"\s+", " ", value or "").strip()
    return value


def clean_description(value: str) -> str:
    text = clean_text(value)
    if not text:
        return text
    if "<" in text and ">" in text:
        text = re.sub(r"<[^>]+>", " ", text)
        text = clean_text(text)
    text = html.unescape(text)
    markers = ["玩家点评", "热门评论", "全部评论", "责任编辑", "手机浏览", "微信公众号"]
    cut_at = None
    for marker in markers:
        idx = text.find(marker)
        if idx != -1:
            cut_at = idx if cut_at is None else min(cut_at, idx)
    if cut_at is not None:
        text = text[:cut_at].strip()
    return text


def _decode_unicode_escapes(text: str) -> str:
    if not text:
        return ""

    def replace_match(match: re.Match[str]) -> str:
        code = match.group(1) or match.group(2)
        try:
            return chr(int(code, 16))
        except (TypeError, ValueError):
            return ""

    return UNICODE_ESCAPE_RE.sub(replace_match, text)


def _garbled_score(text: str) -> float:
    if not text:
        return 0.0
    lowered = text.lower()
    token_hits = sum(lowered.count(token.lower()) for token in GARBLED_HINT_TOKENS)
    replacement_hits = text.count("�")
    escaped_hits = len(UNICODE_ESCAPE_RE.findall(text))
    cjk_count = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    if cjk_count <= 0:
        return float(replacement_hits + escaped_hits + token_hits)
    return (token_hits * 1.0 + replacement_hits * 2.0 + escaped_hits * 2.0) / cjk_count


def detect_garbled_text(text: str) -> dict[str, Any]:
    if not text:
        return {"has_garbled": False, "score": 0.0, "reasons": []}

    reasons: list[str] = []
    score = _garbled_score(text)
    if "�" in text:
        reasons.append("replacement_char")
    if UNICODE_ESCAPE_RE.search(text):
        reasons.append("unicode_escape")
    if any(token in text for token in GARBLED_HINT_TOKENS):
        reasons.append("mojibake_token")
    if score >= 0.2:
        reasons.append("garbled_score")
    has_garbled = bool(reasons)
    return {"has_garbled": has_garbled, "score": round(score, 4), "reasons": reasons}


def sanitize_garbled_text(text: str) -> str:
    if not text:
        return ""

    tokens = ESCAPE_TOKEN_RE.findall(text)
    if tokens and len(tokens) != len(set(tokens)):
        for token in set(tokens):
            text = text.replace(token, "")

    cleaned = _decode_unicode_escapes(text)
    cleaned = FORBIDDEN_ESCAPE_RE.sub("", cleaned)
    cleaned = cleaned.replace("�", "")
    base_score = _garbled_score(cleaned)

    try:
        candidate = cleaned.encode("gb18030").decode("utf-8")
        if candidate and _garbled_score(candidate) < base_score:
            cleaned = candidate
            base_score = _garbled_score(cleaned)
    except Exception:
        pass

    for token in GARBLED_HINT_TOKENS:
        cleaned = cleaned.replace(token, "")

    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if _garbled_score(cleaned) >= max(0.2, base_score):
        cleaned = re.sub(r"[^\w\s\u4e00-\u9fff\u3000-\u303f\uff00-\uffef.,:;!?()\[\]#/%&+\-\"'《》【】（）“”‘’。，、！？：；…·]", "", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
    cleaned = FORBIDDEN_ESCAPE_RE.sub("", cleaned).replace("�", "")
    return cleaned


def ascii_ratio(text: str) -> float:
    if not text:
        return 0.0
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return 0.0
    ascii_letters = [c for c in letters if c.isascii()]
    return len(ascii_letters) / max(len(letters), 1)


def cjk_char_count(text: str) -> int:
    if not text:
        return 0
    return len(re.findall(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]", text))


def normalize_for_dedupe(text: str) -> str:
    if not text:
        return ""
    lowered = text.lower()
    lowered = re.sub(r"[^\w\u4e00-\u9fff]+", " ", lowered)
    lowered = re.sub(r"\s+", " ", lowered).strip()
    return lowered


class TranslationManager:
    def __init__(self, config: dict[str, Any]):
        self.enabled = bool(config.get("enabled", False))
        self.provider = str(config.get("provider", "argos"))
        self.mode = str(config.get("mode", "overwrite"))
        self.source_lang = str(config.get("source_lang", "en"))
        self.target_lang = str(config.get("target_lang", "zh"))
        self.min_ascii_ratio = float(config.get("min_ascii_ratio", 0.4))
        self.max_chars = int(config.get("max_chars", 1000))
        self.cache_size = int(config.get("cache_size", 500))
        self.cache: dict[str, str] = {}
        self.cache_order: deque[str] = deque()
        self.ready = False
        self._translate = None
        self._package = None

        if not self.enabled:
            return
        if self.provider != "argos":
            self.enabled = False
            return
        os.environ.setdefault("STANZA_LOG_LEVEL", "ERROR")
        os.environ.setdefault("STANZA_NO_PROGRESS_BAR", "1")
        logging.getLogger("argostranslate").setLevel(logging.CRITICAL)
        stanza_logger = logging.getLogger("stanza")
        stanza_logger.setLevel(logging.CRITICAL)
        stanza_logger.propagate = False
        stanza_logger.disabled = True
        stanza_logger.addHandler(logging.NullHandler())
        try:
            logging.disable(logging.CRITICAL)
            import argostranslate.package as _package
            import argostranslate.translate as _translate
        except Exception:
            self.enabled = False
            return
        finally:
            logging.disable(logging.NOTSET)
        self._package = _package
        self._translate = _translate
        self._ensure_model()

    def _ensure_model(self) -> None:
        if not self.enabled or not self._translate or not self._package:
            return
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            logging.disable(logging.CRITICAL)
            try:
                installed = self._translate.get_installed_languages()
                src = next((l for l in installed if l.code == self.source_lang), None)
                dst = next((l for l in installed if l.code == self.target_lang), None)
                if src and dst and src.get_translation(dst):
                    self.ready = True
                    return
                self._package.update_package_index()
                packages = self._package.get_available_packages()
                package = next(
                    (p for p in packages if p.from_code == self.source_lang and p.to_code == self.target_lang),
                    None,
                )
                if package:
                    self._package.install_from_path(package.download())
                installed = self._translate.get_installed_languages()
                src = next((l for l in installed if l.code == self.source_lang), None)
                dst = next((l for l in installed if l.code == self.target_lang), None)
                self.ready = bool(src and dst and src.get_translation(dst))
            except Exception:
                self.ready = False
            finally:
                logging.disable(logging.NOTSET)

    def _cache_set(self, key: str, value: str) -> None:
        if key in self.cache:
            return
        self.cache[key] = value
        self.cache_order.append(key)
        if len(self.cache_order) > self.cache_size:
            oldest = self.cache_order.popleft()
            self.cache.pop(oldest, None)

    def translate(self, text: str) -> str:
        if not self.enabled or not self.ready or not text:
            return text
        if ascii_ratio(text) < self.min_ascii_ratio:
            return text
        if cjk_char_count(text) >= 4:
            return text
        if text in self.cache:
            return self.cache[text]
        source_text = text if len(text) <= self.max_chars else text[: self.max_chars]
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                logging.disable(logging.CRITICAL)
                translated = self._translate.translate(source_text, self.source_lang, self.target_lang)
        except Exception:
            return text
        finally:
            logging.disable(logging.NOTSET)
        if translated:
            self._cache_set(text, translated)
            return translated
        return text

    def translate_for_dedupe(self, text: str) -> str:
        if not self.enabled or not self.ready or not text:
            return ""
        if ascii_ratio(text) < self.min_ascii_ratio:
            return ""
        if cjk_char_count(text) >= 4:
            return ""
        return self.translate(text)


def _is_ascii_keyword(keyword: str) -> bool:
    return bool(keyword) and all(ord(ch) < 128 for ch in keyword)


def _match_keyword(content_lower: str, keyword: str) -> bool:
    if not keyword:
        return False
    kw = keyword.lower()
    if _is_ascii_keyword(kw):
        return re.search(rf"\b{re.escape(kw)}\b", content_lower) is not None
    return kw in content_lower


def _contains_chinese(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text))


def _contains_japanese(text: str) -> bool:
    return bool(re.search(r"[\u3040-\u30ff]", text))


def _contains_korean(text: str) -> bool:
    return bool(re.search(r"[\uac00-\ud7af]", text))


class TaggingManager:
    def __init__(self, config: dict[str, Any], base_dir: Path):
        self.enabled = bool(config.get("enabled", False))
        self.max_genre_tags = int(config.get("max_genre_tags", 3))
        self.genre_rules: dict[str, list[str]] = config.get("genre_rules", {}) or {}
        self.platform_rules: dict[str, list[str]] = config.get("platform_rules", {}) or {}
        self.language_rules: dict[str, list[str]] = config.get("language_rules", {}) or {}
        self.override_mode = str(config.get("override_mode", "replace")).lower()
        self.override_file = str(config.get("override_file", "")).strip()
        self.overrides: dict[str, Any] = {}
        if self.override_file:
            self.overrides = self._load_overrides(base_dir)

    def _load_overrides(self, base_dir: Path) -> dict[str, Any]:
        path = Path(self.override_file)
        if not path.is_absolute():
            path = base_dir / path
        if not path.exists():
            return {}
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            return payload if isinstance(payload, dict) else {}
        except Exception:
            return {}

    def _find_override(self, title: str, url: str, canonical_url: str) -> list[str] | None:
        if not self.overrides:
            return None
        by_url = self.overrides.get("by_url", {})
        if isinstance(by_url, dict):
            if canonical_url in by_url:
                return by_url.get(canonical_url)
            if url in by_url:
                return by_url.get(url)

        by_url_contains = self.overrides.get("by_url_contains", {})
        if isinstance(by_url_contains, dict):
            for key, tags in by_url_contains.items():
                if key and key in url:
                    return tags

        by_title_contains = self.overrides.get("by_title_contains", {})
        if isinstance(by_title_contains, dict):
            for key, tags in by_title_contains.items():
                if key and key in title:
                    return tags
        return None

    def build_tags(self, item: dict[str, Any], raw_title: str, raw_desc: str) -> tuple[list[str], list[str]]:
        if not self.enabled:
            return [], []

        title = item.get("title", "") or ""
        desc = item.get("description", "") or ""
        source_tags = item.get("tags", []) or []
        url = item.get("url", "") or ""
        canonical_url = item.get("canonical_url", "") or url
        platform_name = item.get("platform", "") or ""

        content = " ".join(
            [
                raw_title,
                raw_desc,
                title,
                desc,
                platform_name,
                url,
                " ".join([str(t) for t in source_tags if t]),
            ]
        )
        content_lower = content.lower()

        genre_tags: list[str] = []
        for genre, keywords in self.genre_rules.items():
            for keyword in keywords:
                if _match_keyword(content_lower, keyword):
                    genre_tags.append(f"类型:{genre}")
                    break
            if len(genre_tags) >= self.max_genre_tags:
                break

        platform_tags: list[str] = []
        for platform, keywords in self.platform_rules.items():
            for keyword in keywords:
                if _match_keyword(content_lower, keyword):
                    platform_tags.append(f"平台:{platform}")
                    break

        language_tags: list[str] = []
        raw_content = f"{raw_title} {raw_desc}".strip()
        if raw_content:
            if _contains_chinese(raw_content):
                language_tags.append("语言:中文")
            if _contains_japanese(raw_content):
                language_tags.append("语言:日文")
            if _contains_korean(raw_content):
                language_tags.append("语言:韩文")
            if not language_tags and ascii_ratio(raw_content) >= 0.6:
                language_tags.append("语言:英文")

        if not language_tags and self.language_rules:
            for language, keywords in self.language_rules.items():
                for keyword in keywords:
                    if _match_keyword(content_lower, keyword):
                        language_tags.append(f"语言:{language}")
                        break

        if len(language_tags) > 1:
            language_tags = ["语言:混合"]

        auto_tags = []
        seen = set()
        for tag in genre_tags + platform_tags + language_tags:
            if tag and tag not in seen:
                seen.add(tag)
                auto_tags.append(tag)

        override_tags = self._find_override(title or raw_title, url, canonical_url)
        if override_tags and isinstance(override_tags, list):
            cleaned = [str(t).strip() for t in override_tags if str(t).strip()]
            if self.override_mode == "merge":
                final_tags = auto_tags[:]
                for tag in cleaned:
                    if tag not in final_tags:
                        final_tags.append(tag)
                return auto_tags, final_tags
            return auto_tags, cleaned

        return auto_tags, auto_tags


def first_non_empty(values: list[str | None]) -> str | None:
    for val in values:
        if val:
            cleaned = clean_text(val)
            if cleaned:
                return cleaned
    return None


def extract_json_ld_dates(response: scrapy.http.Response) -> list[str]:
    candidates: list[str] = []
    for script in response.css("script[type='application/ld+json']::text").getall():
        try:
            payload = json.loads(script)
        except json.JSONDecodeError:
            continue
        if isinstance(payload, dict):
            payload = [payload]
        if isinstance(payload, list):
            for entry in payload:
                if not isinstance(entry, dict):
                    continue
                for key in ("datePublished", "dateCreated", "dateModified"):
                    value = entry.get(key)
                    if isinstance(value, str):
                        candidates.append(value)
    return candidates


def extract_json_ld_names(response: scrapy.http.Response) -> list[str]:
    weighted: list[tuple[int, str]] = []
    prefer_types = {
        "softwareapplication",
        "mobileapplication",
        "videogame",
        "product",
        "game",
    }

    def walk(node: Any, weight: int = 0) -> None:
        if isinstance(node, dict):
            node_type = str(node.get("@type", "")).strip().lower()
            node_weight = weight + (2 if node_type in prefer_types else 0)
            for key in ("name", "title", "appName", "app_name"):
                value = node.get(key)
                if isinstance(value, str):
                    cleaned = clean_text(value)
                    if cleaned:
                        weighted.append((node_weight, cleaned))
            for value in node.values():
                walk(value, node_weight)
            return
        if isinstance(node, list):
            for item in node:
                walk(item, weight)

    for script in response.css("script[type='application/ld+json']::text").getall():
        try:
            payload = json.loads(script)
        except json.JSONDecodeError:
            continue
        walk(payload, 0)

    weighted.sort(key=lambda x: x[0], reverse=True)
    out: list[str] = []
    seen: set[str] = set()
    for _, name in weighted:
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(name)
    return out


def extract_json_ld_descriptions(response: scrapy.http.Response) -> list[str]:
    weighted: list[tuple[int, str]] = []
    prefer_types = {
        "softwareapplication",
        "mobileapplication",
        "videogame",
        "product",
        "game",
    }

    def walk(node: Any, weight: int = 0) -> None:
        if isinstance(node, dict):
            node_type = str(node.get("@type", "")).strip().lower()
            node_weight = weight + (2 if node_type in prefer_types else 0)
            for key in ("description", "summary", "abstract"):
                value = node.get(key)
                if isinstance(value, str):
                    cleaned = clean_description(value)
                    if cleaned:
                        weighted.append((node_weight, cleaned))
            for value in node.values():
                walk(value, node_weight)
            return
        if isinstance(node, list):
            for item in node:
                walk(item, weight)

    for script in response.css("script[type='application/ld+json']::text").getall():
        try:
            payload = json.loads(script)
        except json.JSONDecodeError:
            continue
        walk(payload, 0)

    weighted.sort(key=lambda x: x[0], reverse=True)
    out: list[str] = []
    seen: set[str] = set()
    for _, desc in weighted:
        key = desc.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(desc)
    return out


def _decode_js_like_string(value: str) -> str:
    if not value:
        return ""
    text = value.replace("\\/", "/").replace("\\n", " ").replace("\\r", " ").replace("\\t", " ")
    text = _decode_unicode_escapes(text)
    text = html.unescape(text)
    return clean_text(text)


def extract_script_string_values(
    response: scrapy.http.Response,
    keys: list[str],
    *,
    min_len: int = 1,
    max_len: int = 600,
) -> list[str]:
    if not keys:
        return []
    body = response.text or ""
    if not body:
        return []
    key_union = "|".join(re.escape(k) for k in keys if k)
    if not key_union:
        return []

    patterns = [
        re.compile(rf'"(?:{key_union})"\s*:\s*"((?:\\.|[^"\\]){{1,2000}})"', re.IGNORECASE),
        re.compile(rf"'(?:{key_union})'\s*:\s*'((?:\\.|[^'\\]){{1,2000}})'", re.IGNORECASE),
    ]
    out: list[str] = []
    seen: set[str] = set()
    for pattern in patterns:
        for match in pattern.finditer(body):
            raw = match.group(1)
            cleaned = _decode_js_like_string(raw)
            if not cleaned:
                continue
            if len(cleaned) < min_len or len(cleaned) > max_len:
                continue
            key = cleaned.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(cleaned)
    return out


def extract_script_title_candidates(response: scrapy.http.Response) -> list[str]:
    candidates = extract_script_string_values(
        response,
        [
            "appName",
            "app_name",
            "appTitle",
            "app_title",
            "gameName",
            "game_name",
            "name",
            "title",
        ],
        min_len=2,
        max_len=120,
    )
    generic = {
        "taptap",
        "tap tap",
        "app",
        "game",
        "手游",
        "安卓游戏",
        "ios游戏",
        "下载",
    }
    out: list[str] = []
    seen: set[str] = set()
    for text in candidates:
        lowered = text.strip().lower()
        if lowered in generic:
            continue
        if re.fullmatch(r"\d{4,}", text.strip()):
            continue
        if "://" in text:
            continue
        if lowered in seen:
            continue
        seen.add(lowered)
        out.append(text)
    return out


def extract_script_description_candidates(response: scrapy.http.Response) -> list[str]:
    candidates = extract_script_string_values(
        response,
        [
            "description",
            "desc",
            "summary",
            "abstract",
            "introduction",
            "intro",
            "brief",
            "appIntro",
            "app_intro",
            "shortDescription",
            "short_description",
        ],
        min_len=12,
        max_len=800,
    )
    out: list[str] = []
    seen: set[str] = set()
    for text in candidates:
        cleaned = clean_description(text)
        if len(cleaned) < 12:
            continue
        if re.fullmatch(r"\d{4,}", cleaned):
            continue
        lowered = cleaned.lower()
        if lowered in seen:
            continue
        seen.add(lowered)
        out.append(cleaned)
    return out


def parse_feed_items(payload: str) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    if _feedparser is not None:
        parsed = _feedparser.parse(payload)
        for entry in parsed.entries:
            link = entry.get("link")
            if not link and entry.get("links"):
                link = entry.get("links")[0].get("href")
            items.append(
                {
                    "title": entry.get("title", "") or "",
                    "link": link or "",
                    "summary": entry.get("summary", "") or entry.get("description", "") or "",
                    "published": entry.get("published", "") or entry.get("updated", "") or "",
                }
            )
        return items

    try:
        root = ET.fromstring(payload)
    except Exception:
        return items

    def _text(elem: ET.Element | None) -> str:
        if elem is None or elem.text is None:
            return ""
        return elem.text.strip()

    if root.tag.endswith("rss") or root.tag.endswith("RDF"):
        for item in root.findall(".//item"):
            items.append(
                {
                    "title": _text(item.find("title")),
                    "link": _text(item.find("link")),
                    "summary": _text(item.find("description")),
                    "published": _text(item.find("pubDate")),
                }
            )
        return items

    # Atom
    ns = ""
    if root.tag.startswith("{"):
        ns = root.tag.split("}")[0] + "}"
    for entry in root.findall(f".//{ns}entry"):
        link_elem = entry.find(f"{ns}link")
        link = ""
        if link_elem is not None:
            link = link_elem.attrib.get("href", "")
        items.append(
            {
                "title": _text(entry.find(f"{ns}title")),
                "link": link,
                "summary": _text(entry.find(f"{ns}summary")) or _text(entry.find(f"{ns}content")),
                "published": _text(entry.find(f"{ns}published")) or _text(entry.find(f"{ns}updated")),
            }
        )
    return items


def extract_text_block(response: scrapy.http.Response, selector: str) -> str | None:
    parts = [clean_text(t) for t in response.css(selector).getall() if clean_text(t)]
    if not parts:
        return None
    return " ".join(parts)


def looks_fragmented_description(text: str, min_length: int = 40) -> bool:
    cleaned = clean_description(text or "")
    compact = clean_text(cleaned)
    if not compact:
        return True
    if len(compact) < min_length:
        return True
    if compact.startswith(("“", "\"", "'")) and not re.search(r"[。！？!?]", compact):
        return True
    if compact.count(" ") <= 1 and compact.endswith(","):
        return True
    return False


def fetch_fallback_description_candidates(url: str, selectors: list[str]) -> list[str]:
    try:
        response = requests.get(url, headers=FALLBACK_REQUEST_HEADERS, timeout=20)
        response.raise_for_status()
    except Exception:
        return []

    selector = scrapy.Selector(text=response.text)
    raw_candidates = [
        *[extract_text_block(selector, sel) for sel in selectors],
        selector.css("meta[name='description']::attr(content)").get(),
        selector.css("meta[property='og:description']::attr(content)").get(),
        selector.css("meta[name='twitter:description']::attr(content)").get(),
    ]
    cleaned_candidates: list[str] = []
    seen: set[str] = set()
    for candidate in raw_candidates:
        cleaned = clean_description(candidate or "")
        normalized = clean_text(cleaned)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        cleaned_candidates.append(cleaned)
    return cleaned_candidates


def build_quality(item: dict[str, Any], site_name: str, rules: dict[str, Any]) -> tuple[float, list[str]]:
    score = 0.5
    flags: list[str] = []

    title = item.get("title", "")
    desc = item.get("description", "")
    source_date = item.get("source_date", "")

    min_title = int(rules.get("min_title_length", 6))
    min_desc = int(rules.get("min_desc_length", 40))

    if len(title) >= min_title:
        score += 0.1
    else:
        flags.append("title_too_short")

    if len(desc) >= min_desc:
        score += 0.2
    else:
        flags.append("desc_too_short")

    if source_date:
        score += 0.2
    else:
        flags.append("missing_date")

    generic_titles = {
        site_name.lower(),
        "home",
        "homepage",
        "front",
        "index",
        "landing page",
    }
    if title.strip().lower() in generic_titles:
        score -= 0.4
        flags.append("generic_title")

    return max(min(score, 1.0), 0.0), flags


def is_in_recent_days(day: date | None, days: int) -> bool:
    if day is None:
        return False
    today = datetime.now().date()
    start_day = today - timedelta(days=days)
    return start_day <= day <= today


def create_spider(
    config: dict[str, Any],
    site_filter: set[str],
    since_days: int,
    report_file: Path,
    garble_report_file: Path,
    enable_playwright: bool,
    phase: str = "full",
    candidates_in_file: Path | None = None,
    candidates_out_file: Path | None = None,
    progress_file: Path | None = None,
    progress_group: str = "",
    progress_total: int = 0,
):
    class GameIndustrySpider(scrapy.Spider):
        name = config.get("spider_settings", {}).get("name", "game_industry_spider")

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.config = config
            self.sites = [s for s in config.get("target_websites", []) if s.get("enabled", True)]
            if site_filter:
                self.sites = [s for s in self.sites if s.get("name") in site_filter]
            self.start_urls = []
            self.allowed_domains = []
            self.site_map = {}
            for site in self.sites:
                for url in site.get("start_urls", []):
                    self.start_urls.append(url)
                self._extend_allowed_domains(site.get("allowed_domains", []))
                self.site_map[site.get("name")] = site

            self.report = CrawlReport(start_time=datetime.now().isoformat())
            for site in self.sites:
                self.report.sites[site["name"]] = SiteStats()

            self.since_days = since_days
            self.report_file = report_file
            self.garble_report_file = garble_report_file
            self.enable_playwright = enable_playwright
            self.phase = phase
            self.candidates_in_file = candidates_in_file
            self.candidates_out_file = candidates_out_file
            self.progress_file = progress_file
            self.progress_group = progress_group or "default"
            self.progress_total = max(0, int(progress_total or 0))
            self.detail_processed = 0
            self._progress_last_flush = 0.0
            self.seen_urls: set[str] = set()
            self.seen_items: set[str] = set()
            self.discovered_candidates: list[dict[str, Any]] = []
            self.discovered_candidate_keys: set[str] = set()
            self.input_candidates: list[dict[str, Any]] = []
            self.min_desc_length = int(self.config.get("quality_rules", {}).get("min_desc_length", 40))
            self.dedupe_rules = self.config.get("dedupe_rules", {})
            self.enable_dedupe = bool(self.dedupe_rules.get("enabled", False)) and _token_set_ratio is not None
            self.dedupe_title_threshold = int(self.dedupe_rules.get("title_similarity", 90))
            self.dedupe_desc_threshold = int(self.dedupe_rules.get("desc_similarity", 80))
            self.dedupe_days = int(self.dedupe_rules.get("max_days_diff", 1))
            self.seen_texts: deque[dict[str, Any]] = deque(maxlen=2000)
            self.garble_guard = self.config.get("garble_guard", {}) or {}
            self.garble_enabled = bool(self.garble_guard.get("enabled", True))
            self.garble_drop_on_unfixable = bool(self.garble_guard.get("drop_on_unfixable", True))
            self.garble_max_samples = int(self.garble_guard.get("max_samples", 20))
            self.translation = TranslationManager(self.config.get("translation", {}))
            self.tagging = TaggingManager(self.config.get("tagging", {}), BASE_DIR)
            self.disable_site_exclude_keywords = str(os.getenv("TARGETED_DISABLE_SITE_EXCLUDE_KEYWORDS", "0")).strip().lower() in {
                "1",
                "true",
                "yes",
                "on",
            }
            self.disable_global_exclude_keywords = str(os.getenv("TARGETED_DISABLE_GLOBAL_EXCLUDE_KEYWORDS", "0")).strip().lower() in {
                "1",
                "true",
                "yes",
                "on",
            }
            self.disable_recent_window = str(os.getenv("TARGETED_DISABLE_RECENT_WINDOW", "0")).strip().lower() in {
                "1",
                "true",
                "yes",
                "on",
            }
            if self.dedupe_rules.get("enabled", False) and _token_set_ratio is None:
                self.logger.warning("rapidfuzz 未安装，跨平台去重已禁用。")
            if self.config.get("translation", {}).get("enabled", False) and not self.translation.enabled:
                self.logger.warning("离线翻译不可用，已跳过翻译。")

            if self.phase == "detail":
                self.input_candidates = self._load_input_candidates()
                self._extend_allowed_domains_from_candidates(self.input_candidates)
                if self.progress_total <= 0:
                    self.progress_total = len(self.input_candidates)
            self._write_progress(force=True)

        def _sum_site_stat(self, field_name: str) -> int:
            total = 0
            for stats in self.report.sites.values():
                total += int(getattr(stats, field_name, 0))
            return total

        def _domain_variants(self, value: str) -> list[str]:
            raw = str(value or "").strip().lower()
            if not raw:
                return []
            if "://" in raw:
                raw = urlparse(raw).netloc.lower()
            raw = raw.split("@")[-1].split(":")[0].strip(".")
            if not raw:
                return []
            variants: list[str] = [raw]
            for prefix in ("www.", "wap.", "m.", "i."):
                if raw.startswith(prefix):
                    variants.append(raw[len(prefix):])
            out: list[str] = []
            seen: set[str] = set()
            for item in variants:
                token = str(item or "").strip().lower().strip(".")
                if not token or token in seen:
                    continue
                seen.add(token)
                out.append(token)
            return out

        def _extend_allowed_domains(self, domains: list[str]) -> None:
            for domain in domains or []:
                for token in self._domain_variants(str(domain or "")):
                    if token not in self.allowed_domains:
                        self.allowed_domains.append(token)

        def _extend_allowed_domains_from_candidates(self, rows: list[dict[str, Any]]) -> None:
            for row in rows or []:
                if not isinstance(row, dict):
                    continue
                self._extend_allowed_domains([str(row.get("url", "") or "")])

        def _write_progress(self, force: bool = False, finished: bool = False) -> None:
            if not self.progress_file:
                return
            now_ts = time.time()
            if not force and (now_ts - self._progress_last_flush) < 0.8:
                return
            payload: dict[str, Any] = {
                "phase": self.phase,
                "group": self.progress_group,
                "updated_at": datetime.now().isoformat(),
                "list_pages": self._sum_site_stat("list_pages"),
                "detail_pages": self._sum_site_stat("detail_pages"),
                "kept": self._sum_site_stat("items_kept"),
                "filtered": self._sum_site_stat("items_filtered"),
                "failed": self._sum_site_stat("failed_requests"),
            }
            if self.phase == "detail":
                total = max(0, int(self.progress_total))
                processed = max(0, int(self.detail_processed))
                payload["total"] = total
                payload["processed"] = processed
                if total > 0:
                    payload["percent"] = min(100, int((processed * 100) / total))
                else:
                    payload["percent"] = 100 if finished else 0
            if finished:
                payload["finished"] = True
            try:
                self.progress_file.parent.mkdir(parents=True, exist_ok=True)
                self.progress_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
                self._progress_last_flush = now_ts
            except Exception:
                pass

        def _mark_detail_processed(self) -> None:
            if self.phase != "detail":
                return
            self.detail_processed += 1
            if self.progress_total > 0 and self.detail_processed > self.progress_total:
                self.detail_processed = self.progress_total
            self._write_progress()

        def start_requests(self):
            if self.phase == "detail":
                for row in self.input_candidates:
                    link = str(row.get("url", "")).strip()
                    site_name = str(row.get("site_name", "")).strip()
                    prefill = row.get("prefill", {})
                    if not link or not site_name or site_name not in self.site_map:
                        continue
                    request = self._build_request(link, site_name=site_name)
                    if request:
                        request.meta["_candidate_detail"] = True
                        if isinstance(prefill, dict) and prefill:
                            request.meta["prefill"] = prefill
                        yield request
                return

            for site in self.sites:
                feeds = site.get("feeds", [])
                if feeds:
                    for feed in feeds:
                        url = feed.get("url")
                        if not url:
                            continue
                        yield scrapy.Request(
                            url,
                            callback=self.parse_feed,
                            errback=self._on_request_error,
                            meta={"site_name": site["name"], "feed_type": feed.get("type", "rss")},
                            priority=10,
                            dont_filter=True,
                        )
                    if site.get("feeds_only", False):
                        continue
                for url in site.get("start_urls", []):
                    request = self._build_request(url, site_name=site["name"])
                    if request:
                        yield request

        def parse_feed(self, response: scrapy.http.Response):
            site = self._identify_site(response.url, response.meta)
            if not site:
                return
            site_name = site["name"]
            entries = parse_feed_items(response.text)
            limit = int(site.get("feed_item_limit", 20))
            follow_detail = bool(site.get("feed_follow_detail", True))
            for entry in entries[:limit]:
                link = entry.get("link", "")
                title = clean_text(entry.get("title", ""))
                summary = clean_description(entry.get("summary", ""))
                published = entry.get("published", "")

                if not link or not title:
                    continue
                if not link.startswith("http"):
                    link = response.urljoin(link)

                parsed_date = parse_date_text(published)
                if not parsed_date:
                    parsed_date = extract_date_from_url(link)

                prefill = {
                    "title": title,
                    "description": summary,
                    "source_date": parsed_date.isoformat() if parsed_date else "",
                }

                if self.phase == "discover":
                    if self._is_excluded_by_site(site, link, title, summary, record=False):
                        continue
                    if self._is_detail_url(link, site):
                        self._add_candidate(link, site_name, prefill=prefill)
                    continue

                if summary and len(summary) >= self.min_desc_length and parsed_date and is_in_recent_days(parsed_date, self.since_days):
                    item = {
                        "schema_version": 2,
                        "title": title,
                        "url": link,
                        "canonical_url": normalize_url(link),
                        "platform": site_name,
                        "content_type": site.get("source_type", "news"),
                        "crawl_time": datetime.now().isoformat(),
                        "source_date": parsed_date.isoformat(),
                        "description": summary,
                        "price": "",
                        "rating": "",
                        "tags": [],
                        "developer": "",
                        "publisher": "",
                    }
                    if self._emit_item(item, site):
                        yield item
                        continue

                if not follow_detail:
                    continue

                if self._is_excluded_by_site(site, link, title, summary, record=True):
                    continue

                if not self._is_detail_url(link, site):
                    continue
                request = self._build_request(link, site_name=site_name)
                if request:
                    request.meta["prefill"] = prefill
                    yield request

        def _build_request(self, url: str, site_name: str | None = None):
            meta = {}
            if site_name:
                meta["site_name"] = site_name
            if site_name == "TapTap":
                path = urlparse(url).path or ""
                match = re.search(r"/app/(?:id)?(\d+)", path)
                if match:
                    app_id = match.group(1)
                    meta["origin_detail_url"] = normalize_url(url)
                    meta["taptap_app_id"] = app_id
                    meta["taptap_api_detail"] = True
                    url = self._build_taptap_api_url(app_id)
            if url in self.seen_urls:
                return None
            self.seen_urls.add(url)
            if self.enable_playwright and site_name:
                site = self.site_map.get(site_name)
                if site and site.get("render_mode") == "playwright":
                    meta["playwright"] = True
                    anti_bot = site.get("anti_bot", {})
                    page_methods = []
                    try:
                        from scrapy_playwright.page import PageMethod
                        if anti_bot.get("resource_block"):
                            page_methods.append(PageMethod("route", "**/*", _route_block))
                        # TapTap app detail pages are CSR-hydrated and need extra wait to expose title/summary.
                        if site_name == "TapTap" and re.search(r"/app/\d+", url):
                            page_methods.append(PageMethod("wait_for_timeout", 8000))
                            page_methods.append(PageMethod("wait_for_selector", "h1", timeout=30000))
                    except Exception:
                        page_methods = []
                    if page_methods:
                        meta["playwright_page_methods"] = page_methods
                    goto_kwargs = {}
                    wait_until = anti_bot.get("wait_until")
                    timeout_ms = anti_bot.get("timeout_ms")
                    if wait_until:
                        goto_kwargs["wait_until"] = wait_until
                    if timeout_ms:
                        goto_kwargs["timeout"] = timeout_ms
                    if goto_kwargs:
                        meta["playwright_page_goto_kwargs"] = goto_kwargs
                    if anti_bot.get("use_context_headers", True):
                        headers = {
                            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                            "Referer": "https://www.google.com/",
                        }
                        extra_headers = anti_bot.get("extra_headers")
                        if isinstance(extra_headers, dict):
                            headers.update(extra_headers)
                        meta["playwright_context_kwargs"] = {
                            "user_agent": self.config.get("spider_settings", {}).get("user_agent", ""),
                            "extra_http_headers": headers,
                        }

            return scrapy.Request(
                url,
                callback=self.parse,
                errback=self._on_request_error,
                meta=meta,
            )

        def _on_request_error(self, failure):
            request = getattr(failure, "request", None)
            failed_url = request.url if request else "unknown"
            site_name = request.meta.get("site_name") if request else None
            err_value = getattr(failure, "value", None)
            response = getattr(err_value, "response", None)
            status_code = getattr(response, "status", None)
            response_url = getattr(response, "url", failed_url)
            error_label = str(err_value or "error")
            if status_code is not None:
                if "Ignoring non-200 response" in error_label:
                    error_label = f"Ignoring non-200 response (HTTP {status_code})"
                else:
                    error_label = f"HTTP {status_code}: {error_label}"
            if site_name and site_name in self.report.sites:
                stats = self.report.sites[site_name]
                stats.failed_requests += 1
                stats.last_error = error_label
            if request and request.meta.get("_candidate_detail"):
                self._mark_detail_processed()
            else:
                self._write_progress()
            self.logger.warning(
                "请求失败，已跳过: %s (type=%s, status=%s, response_url=%s)",
                failed_url,
                err_value.__class__.__name__ if err_value is not None else "UnknownError",
                status_code if status_code is not None else "-",
                response_url,
            )

        def parse(self, response: scrapy.http.Response):
            site = self._identify_site(response.url, response.meta)
            if not site:
                self.logger.warning(f"无法识别的网站: {response.url}")
                return

            site_name = site["name"]
            if site_name == "TapTap":
                encoding = (response.encoding or "").strip().lower()
                if encoding and encoding not in {"utf-8", "utf8"}:
                    try:
                        response = response.replace(encoding="utf-8")
                    except Exception:
                        pass
                if response.meta.get("taptap_api_detail") and "/webapiv2/app/v6/detail" in response.url:
                    self.report.sites[site_name].detail_pages += 1
                    item = self._parse_taptap_api_detail(response, site)
                    if item:
                        yield item
                    self._mark_detail_processed()
                    return
            is_detail = self._is_detail_url(response.url, site)
            if is_detail:
                if self.phase == "discover":
                    self._add_candidate(response.url, site_name, prefill=response.meta.get("prefill", {}))
                    self._write_progress()
                    return
                self.report.sites[site_name].detail_pages += 1
                item = self._parse_detail(response, site)
                if item:
                    yield item
                self._mark_detail_processed()
                return

            if self.phase == "detail":
                self._write_progress()
                return

            self.report.sites[site_name].list_pages += 1
            self._write_progress()
            yield from self._follow_links(response, site)

        def _identify_site(self, url: str, meta: dict[str, Any]) -> dict[str, Any] | None:
            site_name = meta.get("site_name")
            if site_name and site_name in self.site_map:
                return self.site_map[site_name]
            for site in self.sites:
                if any(domain in url for domain in site.get("allowed_domains", [])):
                    return site
            return None

        def _pattern_target(self, url: str, path: str, pattern: str) -> str:
            if pattern.startswith("^http") or "://" in pattern:
                return url
            if "?" in pattern or "\\?" in pattern or "=" in pattern:
                return url
            return path

        def _is_detail_url(self, url: str, site: dict[str, Any]) -> bool:
            parsed = urlparse(url)
            path = parsed.path or ""
            for pattern in site.get("detail_url_patterns", []):
                target = self._pattern_target(url, path, pattern)
                if re.search(pattern, target):
                    return True
            return False

        def _normalize_follow_link(self, base_url: str, raw_link: str) -> str:
            link = (raw_link or "").strip()
            if not link:
                return ""
            if link.startswith("//"):
                link = f"https:{link}"
            elif not link.startswith("http"):
                if re.match(r"^[a-z0-9.-]+\.[a-z]{2,}([/:?#].*)?$", link, re.IGNORECASE):
                    link = f"https://{link.lstrip('/')}"
                else:
                    link = urljoin(base_url, link)
            return normalize_url(link)

        def _build_taptap_api_url(self, app_id: str) -> str:
            xua = (
                f"V=1&PN=WebApp&LANG=zh_CN&VN_CODE=102&LOC=CN&PLT=PC&DS=Android&"
                f"UID={uuid.uuid4()}&OS=Windows&OSV=10&DT=PC"
            )
            query = urlencode({"id": app_id, "X-UA": xua})
            return f"https://www.taptap.cn/webapiv2/app/v6/detail?{query}"

        def _follow_links(self, response: scrapy.http.Response, site: dict[str, Any]):
            site_name = site["name"]
            anchors = response.css("a")
            list_patterns = site.get("list_url_patterns", [])
            detail_patterns = site.get("detail_url_patterns", [])
            deny_patterns = site.get("deny_url_patterns", [])
            exclude_url_patterns = site.get("exclude_url_patterns", [])
            limits = site.get("site_limits", {})
            max_list = int(limits.get("max_list_pages", 20))
            max_detail = int(limits.get("max_detail_pages", 40))

            def allowed(url: str) -> bool:
                parsed = urlparse(url)
                path = parsed.path or ""
                for pattern in deny_patterns:
                    target = self._pattern_target(url, path, pattern)
                    if re.search(pattern, target):
                        return False
                for pattern in exclude_url_patterns:
                    target = self._pattern_target(url, path, pattern)
                    if re.search(pattern, target):
                        return False
                return True

            for anchor in anchors:
                raw_link = (anchor.attrib.get("href", "") or "").strip()
                if not raw_link or raw_link.startswith("javascript:") or raw_link.startswith("mailto:") or raw_link.startswith("#"):
                    continue
                link = self._normalize_follow_link(response.url, raw_link)
                if not link:
                    continue
                anchor_text = clean_text(" ".join(anchor.css("::text").getall()))
                if not anchor_text:
                    anchor_text = clean_text(anchor.attrib.get("title", "") or anchor.attrib.get("aria-label", ""))
                if not anchor_text:
                    # TapTap cards often keep app name in image alt/title attributes.
                    anchor_text = first_non_empty([
                        anchor.css("img::attr(alt)").get(),
                        anchor.css("img::attr(title)").get(),
                        anchor.css("*::attr(data-name)").get(),
                    ]) or ""
                anchor_desc = first_non_empty([
                    anchor.attrib.get("data-description", ""),
                    anchor.attrib.get("data-desc", ""),
                    anchor.attrib.get("data-summary", ""),
                    " ".join(anchor.css("*[class*='desc']::text").getall()),
                    " ".join(anchor.css("*[class*='intro']::text").getall()),
                    " ".join(anchor.css("*[class*='summary']::text").getall()),
                    " ".join(
                        anchor.xpath(
                            "../*[contains(@class, 'desc') or contains(@class, 'intro') or contains(@class, 'summary')][1]//text()"
                        ).getall()
                    ),
                ]) or ""
                if self._is_excluded_by_site(site, link, "", "", record=False):
                    continue
                if not allowed(link):
                    continue

                parsed = urlparse(link)
                path = parsed.path or ""
                if any(re.search(p, self._pattern_target(link, path, p)) for p in detail_patterns):
                    prefill = {}
                    if anchor_text:
                        prefill["title"] = anchor_text
                    if anchor_desc and len(clean_text(anchor_desc)) >= 12:
                        prefill["description"] = clean_description(anchor_desc)
                    if self.phase == "discover":
                        self._add_candidate(link, site_name, prefill=prefill)
                        continue
                    if self.report.sites[site_name].detail_pages >= max_detail:
                        continue
                    request = self._build_request(link, site_name=site_name)
                    if request:
                        if prefill:
                            request_prefill = request.meta.get("prefill", {})
                            request_prefill.update(prefill)
                            request.meta["prefill"] = request_prefill
                        yield request
                    continue

                if any(re.search(p, self._pattern_target(link, path, p)) for p in list_patterns):
                    if self.report.sites[site_name].list_pages >= max_list:
                        continue
                    request = self._build_request(link, site_name=site_name)
                    if request:
                        yield request

        def _load_input_candidates(self) -> list[dict[str, Any]]:
            path = self.candidates_in_file
            if not path or not path.exists():
                self.logger.warning("detail 阶段未找到候选文件，当前不会抓取详情。")
                return []
            try:
                payload = json.loads(path.read_text(encoding="utf-8-sig"))
            except Exception as exc:
                self.logger.warning(f"候选文件读取失败: {exc}")
                return []
            if not isinstance(payload, list):
                return []
            rows: list[dict[str, Any]] = []
            for row in payload:
                if not isinstance(row, dict):
                    continue
                site_name = str(row.get("site_name", "")).strip()
                url = str(row.get("url", "")).strip()
                if not site_name or not url or site_name not in self.site_map:
                    continue
                rows.append(
                    {
                        "site_name": site_name,
                        "url": normalize_url(url),
                        "prefill": row.get("prefill", {}) if isinstance(row.get("prefill"), dict) else {},
                    }
                )
            return rows

        def _add_candidate(self, url: str, site_name: str, prefill: dict[str, Any] | None = None) -> None:
            if site_name not in self.site_map:
                return
            site = self.site_map[site_name]
            if not self._is_detail_url(url, site):
                return
            normalized_url = normalize_url(url)
            key = f"{site_name}|{normalized_url}"
            if key in self.discovered_candidate_keys:
                return
            self.discovered_candidate_keys.add(key)
            payload = {
                "site_name": site_name,
                "url": normalized_url,
                "prefill": prefill if isinstance(prefill, dict) else {},
            }
            self.discovered_candidates.append(payload)
            self._write_progress()

        def _parse_detail(self, response: scrapy.http.Response, site: dict[str, Any]) -> dict[str, Any] | None:
            self.current_response_meta = response.meta
            selectors = site.get("selectors", {})
            json_ld_names = extract_json_ld_names(response)
            json_ld_descs = extract_json_ld_descriptions(response)
            script_names = extract_script_title_candidates(response)
            script_descs = extract_script_description_candidates(response)

            title = first_non_empty([
                *[response.css(sel).get() for sel in selectors.get("title", [])],
                response.css("meta[property='og:title']::attr(content)").get(),
                response.css("meta[name='twitter:title']::attr(content)").get(),
                *script_names,
                response.css("title::text").get(),
                *json_ld_names,
            ])

            description = first_non_empty([
                *[response.css(sel).get() for sel in selectors.get("description", [])],
                response.css("meta[name='description']::attr(content)").get(),
                response.css("meta[property='og:description']::attr(content)").get(),
                response.css("meta[name='twitter:description']::attr(content)").get(),
                *script_descs,
                *json_ld_descs,
            ])

            if not description or len(clean_text(description or "")) < self.min_desc_length:
                richer_desc_candidates = [
                    *[extract_text_block(response, sel) for sel in selectors.get("description", [])],
                    response.css("meta[name='description']::attr(content)").get(),
                    response.css("meta[property='og:description']::attr(content)").get(),
                    response.css("meta[name='twitter:description']::attr(content)").get(),
                    *script_descs,
                    *json_ld_descs,
                ]
                richer_desc_candidates = [
                    clean_description(candidate or "")
                    for candidate in richer_desc_candidates
                    if clean_text(candidate or "")
                ]
                if richer_desc_candidates:
                    description = max(richer_desc_candidates, key=lambda x: len(clean_text(x)))

            if site.get("name") == "游戏茶馆" and looks_fragmented_description(description or "", self.min_desc_length):
                fallback_candidates = fetch_fallback_description_candidates(
                    response.url,
                    selectors.get("description", []),
                )
                if fallback_candidates:
                    fallback_desc = max(fallback_candidates, key=lambda x: len(clean_text(x)))
                    if len(clean_text(fallback_desc)) > len(clean_text(description or "")):
                        description = fallback_desc

            if site.get("name") == "TapTap":
                # CSR pages often keep the game summary in intro/summary blocks after hydration.
                taptap_desc = first_non_empty([
                    response.css(".app-intro__summary::text").get(),
                    response.css(".moment-article__summary--content::text").get(),
                    " ".join(response.css("[class*='app-intro__summary']::text").getall()),
                ])
                if taptap_desc and (not description or len(clean_text(description or "")) < self.min_desc_length):
                    description = taptap_desc

            if not description:
                paragraphs = response.css("article p::text, .article-content p::text, .content p::text").getall()
                paragraph_text = clean_text(" ".join(paragraphs))
                if paragraph_text:
                    description = paragraph_text

            publish_candidates = [
                *[extract_text_block(response, sel) for sel in selectors.get("publish_date", [])],
                response.css("meta[property='article:published_time']::attr(content)").get(),
                response.css("meta[name='pubdate']::attr(content)").get(),
                response.css("meta[name='date']::attr(content)").get(),
            ]
            publish_candidates.extend(extract_json_ld_dates(response))

            parsed_dates: list[date] = []
            for candidate in publish_candidates:
                parsed = parse_date_text(candidate or "")
                if parsed:
                    parsed_dates.append(parsed)
            url_date = extract_date_from_url(response.url)
            if url_date:
                parsed_dates.append(url_date)
            parsed_date = max(parsed_dates) if parsed_dates else None
            publish_date_text = first_non_empty([c for c in publish_candidates if c])

            prefill = response.meta.get("prefill", {})
            if prefill:
                if not title:
                    title = prefill.get("title", "")
                elif re.fullmatch(r"\d{4,}", title.strip()) or title.strip().lower() in {"taptap", "tap tap"}:
                    # Recover numeric/generic fallback title from list-page prefill when available.
                    prefill_title = clean_text(str(prefill.get("title", "") or ""))
                    prefill_title = sanitize_garbled_text(prefill_title)
                    prefill_title = re.sub(r"(?i)\bicon\b", "", prefill_title).strip()
                    if prefill_title and not re.fullmatch(r"\d{4,}", prefill_title):
                        title = prefill_title
                if not description or len(clean_text(description or "")) < self.min_desc_length:
                    description = prefill.get("description", "")
                if not parsed_date:
                    parsed_date = parse_date_text(prefill.get("source_date", "")) or parsed_date

            if site.get("name") == "TapTap":
                # Final fallback: keep a concise summary text instead of dropping all TapTap rows.
                if (not description or len(clean_text(description or "")) < self.min_desc_length) and title and title.strip().lower() not in {"taptap", "tap tap"}:
                    description = f"{title}（TapTap 热门榜条目，详情请查看原文链接）"

            item = {
                "schema_version": 2,
                "title": title or "",
                "url": response.url,
                "canonical_url": normalize_url(response.url),
                "platform": site.get("name"),
                "content_type": site.get("source_type", "news"),
                "crawl_time": datetime.now().isoformat(),
                "source_date": parsed_date.isoformat() if parsed_date else "",
                "description": clean_description(description or ""),
                "price": first_non_empty([response.css(sel).get() for sel in selectors.get("price", [])]) or "",
                "rating": first_non_empty([response.css(sel).get() for sel in selectors.get("rating", [])]) or "",
                "tags": self._extract_tags(response, selectors),
                "developer": first_non_empty([response.css(sel).get() for sel in selectors.get("developer", [])]) or "",
                "publisher": first_non_empty([response.css(sel).get() for sel in selectors.get("publisher", [])]) or "",
            }

            if site.get("allow_sparse_fields", False):
                slug = (urlparse(response.url).path or "").rstrip("/").split("/")[-1]
                generic_titles = {
                    "",
                    site.get("name", "").strip().lower(),
                    "home",
                    "homepage",
                    "front",
                    "index",
                    "landing page",
                    "taptap",
                }
                if not item["title"]:
                    item["title"] = slug or "untitled"
                if item["title"].strip().lower() in generic_titles:
                    item["title"] = slug or item["title"]
                if not item["description"] or len(clean_text(item["description"])) < 20:
                    fallback_tail = slug or "detail"
                    item["description"] = f"{item['title']} - {fallback_tail}"

            if self._emit_item(item, site, parsed_date, publish_date_text):
                return item
            return None

        def _parse_taptap_api_detail(self, response: scrapy.http.Response, site: dict[str, Any]) -> dict[str, Any] | None:
            try:
                payload = json.loads(response.text or "{}")
            except Exception:
                self._record_filter(site, "invalid_json", url=response.url)
                return None
            app = payload.get("data", {}).get("app", {}) if isinstance(payload, dict) else {}
            if not isinstance(app, dict):
                self._record_filter(site, "invalid_json", url=response.url)
                return None

            title = clean_text(str(app.get("title", "") or ""))
            raw_description = app.get("description", "")
            if isinstance(raw_description, dict):
                description = clean_description(
                    str(
                        raw_description.get("text")
                        or raw_description.get("value")
                        or raw_description.get("summary")
                        or ""
                    )
                )
            elif isinstance(raw_description, list):
                parts: list[str] = []
                for row in raw_description:
                    if isinstance(row, str):
                        parts.append(row)
                    elif isinstance(row, dict):
                        val = row.get("text") or row.get("value") or row.get("summary")
                        if isinstance(val, str):
                            parts.append(val)
                description = clean_description(" ".join(parts))
            else:
                description = clean_description(str(raw_description or ""))
            if not description:
                summary = app.get("summary")
                if isinstance(summary, str):
                    description = clean_description(summary)
            if not description:
                for key in ("intro", "brief", "subtitle", "short_description"):
                    candidate = app.get(key)
                    if isinstance(candidate, str):
                        description = clean_description(candidate)
                    elif isinstance(candidate, dict):
                        description = clean_description(
                            str(
                                candidate.get("text")
                                or candidate.get("value")
                                or candidate.get("summary")
                                or ""
                            )
                        )
                    if description:
                        break
            if (not description or len(clean_text(description)) < self.min_desc_length) and title:
                description = f"{title}（TapTap 热门榜条目，详情请查看原文链接）"

            parsed_date: date | None = None
            raw_release = app.get("release_time")
            if isinstance(raw_release, (int, float)):
                epoch = float(raw_release)
                if epoch > 1e12:
                    epoch = epoch / 1000.0
                try:
                    parsed_date = datetime.fromtimestamp(epoch).date()
                except Exception:
                    parsed_date = None
            elif isinstance(raw_release, str):
                parsed_date = parse_date_text(raw_release)

            if not parsed_date:
                parsed_date = parse_date_text(str(app.get("updated_time", "") or ""))

            tag_rows = app.get("tags", [])
            tags: list[str] = []
            if isinstance(tag_rows, list):
                for row in tag_rows:
                    if not isinstance(row, dict):
                        continue
                    value = clean_text(str(row.get("value") or row.get("name") or ""))
                    if value and value not in tags:
                        tags.append(value)

            stat = app.get("stat", {}) if isinstance(app.get("stat"), dict) else {}
            rating = ""
            if isinstance(stat.get("rating"), dict):
                score = stat["rating"].get("score")
                if score is not None:
                    rating = str(score)

            developer = ""
            if isinstance(app.get("developer"), dict):
                developer = clean_text(str(app["developer"].get("name") or ""))
            developer = developer or clean_text(str(app.get("developer_name") or ""))

            publisher = ""
            if isinstance(app.get("publisher"), dict):
                publisher = clean_text(str(app["publisher"].get("name") or ""))
            publisher = publisher or clean_text(str(app.get("publisher_name") or ""))

            canonical_url = clean_text(str(app.get("url") or response.meta.get("origin_detail_url") or ""))
            if not canonical_url:
                app_id = response.meta.get("taptap_app_id", "")
                canonical_url = f"https://www.taptap.cn/app/{app_id}" if app_id else response.url

            item = {
                "schema_version": 2,
                "title": title,
                "url": canonical_url,
                "canonical_url": normalize_url(canonical_url),
                "platform": site.get("name"),
                "content_type": site.get("source_type", "store"),
                "crawl_time": datetime.now().isoformat(),
                "source_date": parsed_date.isoformat() if parsed_date else "",
                "description": description,
                "summary": description,
                "price": "",
                "rating": rating,
                "tags": tags[:10],
                "developer": developer,
                "publisher": publisher,
            }

            if self._emit_item(item, site, parsed_date, str(raw_release or "")):
                return item
            return None

        def _extract_tags(self, response: scrapy.http.Response, selectors: dict[str, Any]) -> list[str]:
            tags: list[str] = []
            for sel in selectors.get("tags", []):
                tags.extend([clean_text(t) for t in response.css(sel).getall() if clean_text(t)])
            if not tags:
                meta_keywords = response.css("meta[name='keywords']::attr(content)").get()
                if meta_keywords:
                    tags.extend([clean_text(t) for t in meta_keywords.split(",") if clean_text(t)])
            unique = []
            seen = set()
            for tag in tags:
                if tag and tag not in seen:
                    seen.add(tag)
                    unique.append(tag)
            return unique[:10]

        def _record_filter(self, site: dict[str, Any], reason: str, **info: Any):
            self.report.sites[site["name"]].items_filtered += 1
            self.report.filtered_reasons[reason] = self.report.filtered_reasons.get(reason, 0) + 1
            if info and len(self.report.filtered_samples) < 20:
                payload = {"site": site["name"], "reason": reason}
                payload.update(info)
                self.report.filtered_samples.append(payload)

        def _record_garble(self, field_name: str, action: str, reasons: list[str], text: str, site_name: str):
            stats = self.report.garble_stats
            stats["hit_count"] = int(stats.get("hit_count", 0)) + 1
            by_field = stats.setdefault("by_field", {})
            by_field[field_name] = int(by_field.get(field_name, 0)) + 1
            actions = stats.setdefault("actions", {})
            actions[action] = int(actions.get(action, 0)) + 1
            samples = stats.setdefault("samples", [])
            if len(samples) < self.garble_max_samples:
                samples.append(
                    {
                        "site": site_name,
                        "field": field_name,
                        "action": action,
                        "reasons": reasons,
                        "sample": clean_text((text or "")[:200]),
                    }
                )

        def _apply_garble_guard(self, item: dict[str, Any], site: dict[str, Any]) -> bool:
            if not self.garble_enabled:
                return True

            for field_name in ("title", "description"):
                raw_value = item.get(field_name, "") or ""
                self.report.garble_stats["total_checked"] = int(self.report.garble_stats.get("total_checked", 0)) + 1
                if not raw_value:
                    continue
                detection = detect_garbled_text(raw_value)
                if not detection.get("has_garbled"):
                    continue

                reasons = detection.get("reasons", [])
                cleaned_value = sanitize_garbled_text(raw_value)
                cleaned_detection = detect_garbled_text(cleaned_value)
                if cleaned_value and not cleaned_detection.get("has_garbled"):
                    item[field_name] = cleaned_value
                    self._record_garble(field_name, "fixed", reasons, raw_value, site["name"])
                    continue

                if field_name == "description":
                    item[field_name] = "摘要已清理（原文疑似乱码）"
                    self._record_garble(field_name, "cleared", reasons, raw_value, site["name"])
                    continue

                if self.garble_drop_on_unfixable:
                    self._record_garble(field_name, "dropped", reasons, raw_value, site["name"])
                    self._record_filter(site, "garbled_title", url=item.get("url", ""))
                    return False
                item[field_name] = clean_text(cleaned_value)
                self._record_garble(field_name, "soft_keep", reasons, raw_value, site["name"])
            return True

        def _looks_like_deal(self, title: str, description: str, url: str) -> bool:
            content = f"{title} {description}".lower()
            url_lower = (url or "").lower()
            if any(symbol in content for symbol in ("$", "￥", "¥", "€")):
                return True
            if "deal" in url_lower or "deals" in url_lower:
                return True
            if re.search(r"\bdeal(s)?\b", content):
                return True
            if re.search(r"\bdiscount(s)?\b", content):
                return True
            if re.search(r"\bsale\b", content):
                return True
            if re.search(r"\bcoupon(s)?\b", content):
                return True
            if re.search(r"\b\d+%\\s*off\b", content):
                return True
            if re.search(r"\bsave\\s*\\d+%\\b", content):
                return True
            if re.search(r"\bfor just\\b", content):
                return True
            return False

        def _is_excluded_by_site(self, site: dict[str, Any], url: str, title: str, description: str, record: bool) -> bool:
            if site.get("exclude_deals") and self._looks_like_deal(title, description, url):
                if record:
                    self._record_filter(site, "excluded_deal", url=url)
                return True

            exclude_query_keywords = site.get("exclude_query_keywords", [])
            if exclude_query_keywords:
                url_lower = (url or "").lower()
                for keyword in exclude_query_keywords:
                    if keyword.lower() in url_lower:
                        if record:
                            self._record_filter(site, "excluded_query", url=url, keyword=keyword)
                        return True

            exclude_url_patterns = site.get("exclude_url_patterns", [])
            for pattern in exclude_url_patterns:
                if re.search(pattern, url):
                    if record:
                        self._record_filter(site, "excluded_url", url=url, pattern=pattern)
                    return True

            exclude_keywords = site.get("exclude_keywords", [])
            if exclude_keywords and not self.disable_site_exclude_keywords:
                content = f"{title} {description}".lower()
                for keyword in exclude_keywords:
                    if keyword.lower() in content:
                        if record:
                            self._record_filter(site, "excluded_keyword", url=url, keyword=keyword)
                        return True

            non_game_keywords = site.get("non_game_keywords", [])
            if non_game_keywords:
                allow_keywords = site.get("non_game_allow_keywords", [])
                content = f"{title} {description} {url}".lower()
                if any(k.lower() in content for k in non_game_keywords):
                    if not any(k.lower() in content for k in allow_keywords):
                        if record:
                            self._record_filter(site, "excluded_non_game", url=url)
                        return True
            return False

        def _is_cross_duplicate(self, title: str, description: str, parsed_date: date | None) -> bool:
            if not self.enable_dedupe or _token_set_ratio is None:
                return False
            if not title or not description or parsed_date is None:
                return False

            title_norm = normalize_for_dedupe(title)
            desc_norm = normalize_for_dedupe(description)
            if not title_norm or not desc_norm:
                return False

            title_trans_norm = ""
            desc_trans_norm = ""
            if self.translation.enabled:
                title_trans = self.translation.translate_for_dedupe(title)
                desc_trans = self.translation.translate_for_dedupe(description)
                if title_trans:
                    title_trans_norm = normalize_for_dedupe(title_trans)
                if desc_trans:
                    desc_trans_norm = normalize_for_dedupe(desc_trans)

            for entry in self.seen_texts:
                prev_date = entry.get("date")
                if prev_date and abs((parsed_date - prev_date).days) > self.dedupe_days:
                    continue
                title_candidates = [entry.get("title", ""), entry.get("title_zh", "")]
                desc_candidates = [entry.get("desc", ""), entry.get("desc_zh", "")]
                title_inputs = [title_norm, title_trans_norm]
                desc_inputs = [desc_norm, desc_trans_norm]

                title_score = 0
                for t_in in title_inputs:
                    if not t_in:
                        continue
                    for t_ref in title_candidates:
                        if not t_ref:
                            continue
                        score = _token_set_ratio(t_in, t_ref)
                        if score > title_score:
                            title_score = score
                if title_score < self.dedupe_title_threshold:
                    continue
                desc_score = 0
                for d_in in desc_inputs:
                    if not d_in:
                        continue
                    for d_ref in desc_candidates:
                        if not d_ref:
                            continue
                        score = _token_set_ratio(d_in, d_ref)
                        if score > desc_score:
                            desc_score = score
                if desc_score < self.dedupe_desc_threshold:
                    continue
                return True
            return False

        def _emit_item(self, item: dict[str, Any], site: dict[str, Any], parsed_date: date | None = None, raw_date: str = "") -> bool:
            raw_title = item.get("title", "")
            raw_desc = item.get("description", "")

            if site.get("name") == "TapTap" and re.fullmatch(r"\d{4,}", str(raw_title or "").strip()):
                self._record_filter(site, "numeric_title", url=item.get("url", ""), title=raw_title)
                return False

            if self._is_excluded_by_site(site, item.get("url", ""), raw_title, raw_desc, record=True):
                return False
            filter_rules = self.config.get("filter_rules", {})
            exclude_keywords = filter_rules.get("exclude_keywords", [])
            if exclude_keywords and not self.disable_global_exclude_keywords:
                content = f"{raw_title} {raw_desc}".lower()
                for keyword in exclude_keywords:
                    if keyword.lower() in content:
                        self._record_filter(site, "excluded_keyword", url=item.get("url", ""), keyword=keyword)
                        return False

            if parsed_date is None:
                parsed_date = parse_date_text(item.get("source_date", ""))

            allow_missing_date = bool(site.get("allow_missing_date", False))
            if parsed_date is None:
                if allow_missing_date:
                    parsed_date = datetime.now().date()
                    item["source_date"] = parsed_date.isoformat()
                else:
                    self._record_filter(site, "missing_date", url=item.get("url", ""), source_date="", raw_date=raw_date or "")
                    return False

            rules = self.config.get("quality_rules", {})
            score, flags = build_quality(item, site.get("name", ""), rules)
            item["quality_score"] = score
            item["quality_flags"] = flags

            if not self.disable_recent_window and not is_in_recent_days(parsed_date, self.since_days):
                self._record_filter(
                    site,
                    "date_out_of_window",
                    url=item.get("url", ""),
                    source_date=parsed_date.isoformat(),
                    raw_date=raw_date or "",
                )
                return False

            site_min_score = site.get("min_score")
            min_score = float(site_min_score if site_min_score is not None else rules.get("min_score", 0.55))
            if score < min_score:
                self._record_filter(site, "quality_low", url=item.get("url", ""))
                return False

            if not item.get("title") or not item.get("description") or not item.get("source_date"):
                missing: list[str] = []
                if not item.get("title"):
                    missing.append("title")
                if not item.get("description"):
                    missing.append("description")
                if not item.get("source_date"):
                    missing.append("source_date")
                self._record_filter(
                    site,
                    "missing_fields",
                    url=item.get("url", ""),
                    missing=",".join(missing),
                    title_preview=str(item.get("title", ""))[:120],
                    description_preview=str(item.get("description", ""))[:160],
                    prefill_title=str(self.current_response_meta.get("prefill", {}).get("title", ""))[:120] if hasattr(self, "current_response_meta") else "",
                    prefill_description=str(self.current_response_meta.get("prefill", {}).get("description", ""))[:160] if hasattr(self, "current_response_meta") else "",
                )
                return False

            if self._is_cross_duplicate(raw_title, raw_desc, parsed_date):
                self._record_filter(site, "duplicate_cross", url=item.get("url", ""))
                return False

            if self.translation.enabled:
                if self.translation.mode == "overwrite":
                    item["title"] = self.translation.translate(raw_title)
                    item["description"] = self.translation.translate(raw_desc)
                elif self.translation.mode == "description_only":
                    item["description"] = self.translation.translate(raw_desc)

            # Keep a stable summary field for downstream report/email renderers.
            if not str(item.get("summary", "") or "").strip():
                item["summary"] = str(item.get("description", "") or "")

            if not self._apply_garble_guard(item, site):
                return False

            if self.tagging.enabled:
                auto_tags, final_tags = self.tagging.build_tags(item, raw_title, raw_desc)
                item["auto_tags"] = auto_tags
                item["final_tags"] = final_tags

            canonical = item.get("canonical_url") or item.get("url")
            if canonical in self.seen_items:
                self._record_filter(site, "duplicate", url=item.get("url", ""))
                return False
            self.seen_items.add(canonical)
            title_trans_norm = ""
            desc_trans_norm = ""
            if self.translation.enabled:
                title_trans = self.translation.translate_for_dedupe(raw_title)
                desc_trans = self.translation.translate_for_dedupe(raw_desc)
                if title_trans:
                    title_trans_norm = normalize_for_dedupe(title_trans)
                if desc_trans:
                    desc_trans_norm = normalize_for_dedupe(desc_trans)
            self.seen_texts.append({
                "title": normalize_for_dedupe(raw_title),
                "title_zh": title_trans_norm,
                "desc": normalize_for_dedupe(raw_desc),
                "desc_zh": desc_trans_norm,
                "date": parsed_date
            })

            self.report.sites[site["name"]].items_kept += 1
            return True

        def closed(self, reason):
            self.report.end_time = datetime.now().isoformat()
            try:
                start = datetime.fromisoformat(self.report.start_time)
                end = datetime.fromisoformat(self.report.end_time)
                self.report.duration_seconds = (end - start).total_seconds()
            except Exception:
                self.report.duration_seconds = 0.0

            report_file = self.report_file
            report_file.parent.mkdir(parents=True, exist_ok=True)
            report_file.write_text(json.dumps(self.report.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
            garble_payload = {
                "start_time": self.report.start_time,
                "end_time": self.report.end_time,
                "duration_seconds": self.report.duration_seconds,
                "garble_stats": self.report.garble_stats,
            }
            self.garble_report_file.write_text(
                json.dumps(garble_payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            if self.phase == "discover" and self.candidates_out_file:
                self.candidates_out_file.parent.mkdir(parents=True, exist_ok=True)
                self.candidates_out_file.write_text(
                    json.dumps(self.discovered_candidates, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            self._write_progress(force=True, finished=True)

    return GameIndustrySpider


def build_settings(config: dict[str, Any], output_file: Path, enable_playwright: bool) -> dict[str, Any]:
    spider_settings = config.get("spider_settings", {})
    output_settings = config.get("output_settings", {})
    data_fields = config.get("data_fields", {})

    settings: dict[str, Any] = {
        "USER_AGENT": spider_settings.get("user_agent"),
        "ROBOTSTXT_OBEY": spider_settings.get("robotstxt_obey", False),
        "DOWNLOAD_DELAY": spider_settings.get("download_delay", 1.0),
        "CONCURRENT_REQUESTS": spider_settings.get("concurrent_requests", 8),
        "AUTOTHROTTLE_ENABLED": spider_settings.get("autothrottle_enabled", False),
        "AUTOTHROTTLE_TARGET_CONCURRENCY": spider_settings.get("autothrottle_target_concurrency", 2.0),
        "DOWNLOAD_TIMEOUT": spider_settings.get("timeout", 45),
        "RETRY_TIMES": spider_settings.get("retry_times", 2),
        "RETRY_HTTP_CODES": spider_settings.get("retry_http_codes", [403, 429, 500, 502, 503, 504]),
        "DEFAULT_REQUEST_HEADERS": {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Referer": "https://www.google.com/",
        },
        "LOG_LEVEL": "INFO",
        "LOG_FORMAT": "%(levelname)s: %(message)s",
        "FEEDS": {
            str(output_file): {
                "format": output_settings.get("format", "json"),
                "encoding": output_settings.get("encoding", "utf-8"),
                "store_empty": output_settings.get("include_empty", False),
                "fields": data_fields.get("required", []) + data_fields.get("optional", []),
            },
        },
    }

    if enable_playwright:
        settings.update(
            {
                "DOWNLOAD_HANDLERS": {
                    "http": "scrapy_playwright.handler.ScrapyPlaywrightDownloadHandler",
                    "https": "scrapy_playwright.handler.ScrapyPlaywrightDownloadHandler",
                },
                "TWISTED_REACTOR": "twisted.internet.asyncioreactor.AsyncioSelectorReactor",
                "PLAYWRIGHT_LAUNCH_OPTIONS": {"headless": True},
                "PLAYWRIGHT_DEFAULT_NAVIGATION_TIMEOUT": spider_settings.get("playwright_timeout", 45000),
            }
        )

    return settings


def run_spider(
    config_file: str | None,
    mode: str,
    since_days: int,
    sites: str,
    phase: str = "full",
    candidates_in: str | None = None,
    candidates_out: str | None = None,
    output_file_arg: str | None = None,
    report_file_arg: str | None = None,
    garble_report_file_arg: str | None = None,
    progress_file_arg: str | None = None,
    progress_group: str = "",
    progress_total: int = 0,
):
    config = load_config(config_file)
    if not config:
        return

    site_filter = set()
    if sites and sites != "all":
        site_filter = {s.strip() for s in sites.split(",") if s.strip()}

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_file = Path(output_file_arg).resolve() if output_file_arg else DATA_DIR / f"game_industry_data_{ts}.json"
    report_file = Path(report_file_arg).resolve() if report_file_arg else DATA_DIR / f"crawl_report_{ts}.json"
    if garble_report_file_arg:
        garble_report_file = Path(garble_report_file_arg).resolve()
    else:
        garble_report_file = DATA_DIR / f"garble_report_{ts}.json"
    progress_file = Path(progress_file_arg).resolve() if progress_file_arg else None
    candidates_in_file = Path(candidates_in).resolve() if candidates_in else None
    candidates_out_file = Path(candidates_out).resolve() if candidates_out else None

    enable_playwright = any(
        site.get("render_mode") == "playwright" for site in config.get("target_websites", [])
    )
    if enable_playwright:
        try:
            import scrapy_playwright  # noqa: F401
        except Exception:
            print("[WARN] scrapy-playwright 未安装，已自动降级为纯 Scrapy 模式。")
            enable_playwright = False

    selected_sites = [
        site for site in config.get("target_websites", [])
        if site.get("enabled", True) and (not site_filter or site.get("name") in site_filter)
    ]

    Spider = create_spider(
        config,
        site_filter,
        since_days,
        report_file,
        garble_report_file,
        enable_playwright,
        phase=phase,
        candidates_in_file=candidates_in_file,
        candidates_out_file=candidates_out_file,
        progress_file=progress_file,
        progress_group=progress_group,
        progress_total=progress_total,
    )
    settings = build_settings(config, output_file, enable_playwright)

    if mode == "test":
        settings.update({
            "CLOSESPIDER_ITEMCOUNT": 20,
            "CLOSESPIDER_PAGECOUNT": 120,
            "DEPTH_LIMIT": 2,
        })

    process = CrawlerProcess(settings=settings)

    print("=" * 70)
    print("游戏行业信息爬虫启动 (重构版)")
    print("=" * 70)
    print(f"目标站点数量: {len(selected_sites)}")
    print(f"运行阶段: {phase}")
    print(f"输出文件: {output_file.name}")
    print(f"时间窗口: 最近 {since_days} 天")
    print("=" * 70)

    process.crawl(Spider)
    process.start()

    print("\n爬虫运行完成！")
    print(f"数据已保存到 {output_file}")
    print(f"运行报告已保存到 {report_file}")
    print(f"乱码报告已保存到 {garble_report_file}")


def list_sites(config_file: str | None) -> None:
    config = load_config(config_file)
    if not config:
        return
    sites = config.get("target_websites", [])
    print("可用站点:")
    for i, site in enumerate(sites, 1):
        status = "启用" if site.get("enabled", True) else "禁用"
        print(f"  {i:2d}. {site.get('name'):<20} {status}")
    print(f"\n总计: {len(sites)} 个站点")


def validate_config(config_file: str | None) -> None:
    config = load_config(config_file)
    if not config:
        return
    required_keys = ["schema_version", "spider_settings", "target_websites", "output_settings"]
    missing = [k for k in required_keys if k not in config]
    if missing:
        print(f"配置缺少关键字段: {missing}")
        return
    print("配置校验通过。")


def main() -> None:
    parser = argparse.ArgumentParser(description="重构版游戏行业爬虫")
    parser.add_argument("--config", "-c", default=str(DEFAULT_CONFIG_FILE), help="配置文件路径")

    subparsers = parser.add_subparsers(dest="command")

    run_parser = subparsers.add_parser("run", help="运行爬虫")
    run_parser.add_argument("--mode", choices=["daily", "test"], default="daily")
    run_parser.add_argument("--since-days", type=int, default=3)
    run_parser.add_argument("--sites", default="all", help="all 或 逗号分隔站点名")
    run_parser.add_argument("--phase", choices=["full", "discover", "detail"], default="full")
    run_parser.add_argument("--candidates-in", default="")
    run_parser.add_argument("--candidates-out", default="")
    run_parser.add_argument("--output-file", default="")
    run_parser.add_argument("--report-file", default="")
    run_parser.add_argument("--garble-report-file", default="")
    run_parser.add_argument("--progress-file", default="")
    run_parser.add_argument("--progress-group", default="")
    run_parser.add_argument("--progress-total", type=int, default=0)

    subparsers.add_parser("list-sites", help="列出站点")
    subparsers.add_parser("validate-config", help="校验配置")

    args = parser.parse_args()

    if args.command == "run":
        run_spider(
            args.config,
            args.mode,
            args.since_days,
            args.sites,
            phase=args.phase,
            candidates_in=args.candidates_in or None,
            candidates_out=args.candidates_out or None,
            output_file_arg=args.output_file or None,
            report_file_arg=args.report_file or None,
            garble_report_file_arg=args.garble_report_file or None,
            progress_file_arg=args.progress_file or None,
            progress_group=args.progress_group or "",
            progress_total=args.progress_total or 0,
        )
    elif args.command == "list-sites":
        list_sites(args.config)
    elif args.command == "validate-config":
        validate_config(args.config)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
