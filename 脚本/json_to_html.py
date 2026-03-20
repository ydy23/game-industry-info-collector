#!/usr/bin/env python3
"""Convert latest spider JSON to HTML (interactive tags)."""

from __future__ import annotations

import html
import json
import os
import re
from collections import defaultdict
from datetime import datetime, timedelta, date
from pathlib import Path
from typing import Any

from services import ai_service, ranking_service

BASE_DIR = Path(__file__).resolve().parent.parent
OUTPUT_DIR = BASE_DIR / "信息收集文档"
DATA_DIR = BASE_DIR / "原始数据"
CONFIG_FILE = BASE_DIR / "配置文件" / "spider_config_extended.json"
OUTPUT_NAME = "游戏行业信息收集.html"
TOP_TAGS = 8
SUMMARY_MAX = 240
# Default to two-level expand structure:
# 1) click tag -> show titles
# 2) click detail button -> show summary + source link
INTERACTIVE_MODE = os.getenv("HTML_INTERACTIVE_MODE", "details").strip().lower()
UNICODE_ESCAPE_RE = re.compile(r"\\u([0-9a-fA-F]{4})|\\U([0-9a-fA-F]{8})")
FORBIDDEN_ESCAPE_RE = re.compile(r"\\u[0-9a-fA-F]{4}|\\U[0-9a-fA-F]{8}")
ESCAPE_TOKEN_RE = re.compile(r"\\u[0-9a-fA-F]{4}|\\U[0-9a-fA-F]{8}")
GARBLED_HINT_TOKENS = ["娓", "鏄", "锛", "銆", "鈥", "鏈", "鍙", "鐨", "鏌ョ湅", "璇︽儏", "鍘熸枃"]


def load_json_data(json_file: Path) -> list[dict]:
    return json.loads(json_file.read_text(encoding="utf-8"))


def load_guard_config() -> dict[str, Any]:
    try:
        payload = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
        return payload.get("garble_guard", {}) if isinstance(payload, dict) else {}
    except Exception:
        return {}


def parse_date(value: str) -> date | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value).date()
    except ValueError:
        return None


def filter_recent(data: list[dict], days: int = 3) -> tuple[list[dict], int]:
    cutoff = datetime.now().date() - timedelta(days=days)
    filtered: list[dict] = []
    removed = 0
    for item in data:
        source_date = parse_date(item.get("source_date", ""))
        if source_date is None or source_date < cutoff:
            removed += 1
            continue
        filtered.append(item)
    return filtered, removed


def get_primary_tag(item: dict) -> str:
    tags = item.get("final_tags") or item.get("auto_tags") or item.get("tags") or []
    if isinstance(tags, list):
        for tag in tags:
            if isinstance(tag, str) and tag.startswith("类型:"):
                return tag.replace("类型:", "")
    return "其他"


def summarize(text: str) -> str:
    if not text:
        return ""
    cleaned = " ".join(text.split())
    if len(cleaned) <= SUMMARY_MAX:
        return cleaned
    return cleaned[:SUMMARY_MAX] + "..."


def build_groups(items: list[dict]) -> dict[str, list[dict]]:
    buckets: dict[str, list[dict]] = defaultdict(list)
    for item in items:
        key = get_primary_tag(item)
        buckets[key].append(item)
    # sort items by date desc
    for key in buckets:
        buckets[key] = sorted(buckets[key], key=lambda x: x.get("source_date", ""), reverse=True)
    # pick top tags
    ordered = sorted(buckets.items(), key=lambda x: len(x[1]), reverse=True)
    top = ordered[:TOP_TAGS]
    rest = ordered[TOP_TAGS:]
    result: dict[str, list[dict]] = {}
    for key, vals in top:
        result[key] = vals
    if rest:
        other_items: list[dict] = []
        for _, vals in rest:
            other_items.extend(vals)
        result.setdefault("其他", [])
        result["其他"].extend(other_items)
        result["其他"] = sorted(result["其他"], key=lambda x: x.get("source_date", ""), reverse=True)
    return result


def esc_text(text: str) -> str:
    return html.escape(_sanitize_display_text(text or ""), quote=False)


def esc_attr(text: str) -> str:
    return html.escape(_sanitize_display_text(text or ""), quote=True)


def _normalize_escapes(text: str) -> str:
    if not text:
        return ""
    if not UNICODE_ESCAPE_RE.search(text):
        return text

    def replace_match(match: re.Match[str]) -> str:
        hex_value = match.group(1) or match.group(2)
        try:
            return chr(int(hex_value, 16))
        except (TypeError, ValueError):
            return ""

    return UNICODE_ESCAPE_RE.sub(replace_match, text)


def _garbled_score(text: str) -> float:
    if not text:
        return 0.0
    token_hits = sum(text.count(token) for token in GARBLED_HINT_TOKENS)
    replacement_hits = text.count("�")
    escaped_hits = len(UNICODE_ESCAPE_RE.findall(text))
    cjk_count = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    if cjk_count <= 0:
        return float(token_hits + replacement_hits + escaped_hits)
    return (token_hits + replacement_hits * 2 + escaped_hits * 2) / cjk_count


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
    return {"has_garbled": bool(reasons), "score": round(score, 4), "reasons": reasons}


def sanitize_garbled_text(text: str) -> str:
    if not text:
        return ""
    cleaned = _normalize_escapes(text).replace("�", "")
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
    return cleaned


def _sanitize_display_text(text: str) -> str:
    if not text:
        return ""
    raw = html.unescape(text)
    escape_tokens = ESCAPE_TOKEN_RE.findall(raw)
    if escape_tokens and len(escape_tokens) != len(set(escape_tokens)):
        # Drop field when duplicated unicode escape tokens are detected.
        return ""

    cleaned = _normalize_escapes(raw)
    cleaned = FORBIDDEN_ESCAPE_RE.sub("", cleaned)
    cleaned = cleaned.replace("�", "")
    if detect_garbled_text(cleaned)["has_garbled"]:
        cleaned = sanitize_garbled_text(cleaned)
    cleaned = FORBIDDEN_ESCAPE_RE.sub("", cleaned)
    cleaned = cleaned.replace("�", "")
    cleaned = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]", "", cleaned)
    cleaned = re.sub(r"[^0-9A-Za-z_\u4e00-\u9fff\s.,:;!?()\[\]#/%&+\-\"'《》【】（）“”‘’。，、！？：；…·]", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if detect_garbled_text(cleaned)["has_garbled"]:
        return ""
    return cleaned.strip()


def apply_garble_guard(items: list[dict], max_samples: int = 20) -> tuple[list[dict], dict[str, Any]]:
    stats: dict[str, Any] = {
        "total_checked": 0,
        "hit_count": 0,
        "by_field": {},
        "actions": {},
        "samples": [],
    }
    cleaned_items: list[dict] = []
    for item in items:
        new_item = dict(item)
        drop_item = False
        for field_name in ("title", "description"):
            value = str(new_item.get(field_name, "") or "")
            stats["total_checked"] += 1
            if not value:
                continue
            detection = detect_garbled_text(value)
            if not detection["has_garbled"]:
                continue

            stats["hit_count"] += 1
            stats["by_field"][field_name] = int(stats["by_field"].get(field_name, 0)) + 1
            sanitized = sanitize_garbled_text(value)
            after = detect_garbled_text(sanitized)
            action = "fixed"
            if not sanitized:
                if field_name == "title":
                    drop_item = True
                    action = "dropped"
                else:
                    sanitized = "摘要已清理（原文疑似乱码）"
                    action = "cleared"
            elif after["has_garbled"]:
                if field_name == "title":
                    drop_item = True
                    action = "dropped"
                else:
                    sanitized = "摘要已清理（原文疑似乱码）"
                    action = "cleared"
            new_item[field_name] = sanitized
            stats["actions"][action] = int(stats["actions"].get(action, 0)) + 1
            if len(stats["samples"]) < max_samples:
                stats["samples"].append(
                    {
                        "field": field_name,
                        "action": action,
                        "reasons": detection.get("reasons", []),
                        "sample": value[:180],
                        "url": new_item.get("url", ""),
                    }
                )
        if not drop_item:
            cleaned_items.append(new_item)
    return cleaned_items, stats


def _build_sections_details(ranked_view: dict[str, Any]) -> str:
    tags = ranked_view.get("tags", [])
    items_by_tag = ranked_view.get("items_by_tag", {})
    if not isinstance(tags, list) or not isinstance(items_by_tag, dict):
        return "<div class='tag-group'><div class='item'>暂无可展示条目。</div></div>"

    sections = []
    for idx, tag_row in enumerate(tags):
        tag = str(tag_row.get("name", "")).strip()
        vals = items_by_tag.get(tag, [])
        if not tag:
            continue
        if not isinstance(vals, list):
            vals = []
        open_attr = " open" if idx == 0 else ""
        lines = [f"<details class='tag-group'{open_attr}>"]
        lines.append(f"<summary>#{esc_text(tag)} ({len(vals)})</summary>")
        for item in vals:
            pinned = bool(item.get("pinned", False))
            title = esc_text(item.get("title", "Untitled"))
            url = esc_attr(item.get("canonical_url") or item.get("url", ""))
            date_text = esc_text(item.get("source_date", ""))
            desc = esc_text(summarize(item.get("summary") or item.get("description", "")) or "摘要暂缺，请查看原文链接。")
            lines.append("<div class='item'>")
            title_line = f"<div class='item-title-line'><span class='item-date'>{date_text}</span><span class='item-title-text'>{title}</span>"
            if pinned:
                title_line += "<span class='pin-badge'>置顶</span>"
            title_line += "</div>"
            lines.append(title_line)
            lines.append("<details class='item-detail-box'>")
            lines.append("<summary class='detail-summary'>查看详情</summary>")
            lines.append("<div class='item-detail'>")
            lines.append(f"<div class='item-summary'>{desc}</div>")
            ai_html = _build_ai_detail_html(item)
            if ai_html:
                lines.append(ai_html)
            lines.append(f"<div class='item-link'><a href='{url}' target='_blank'>原文链接</a></div>")
            lines.append("</div>")
            lines.append("</details>")
            lines.append("</div>")
        lines.append("</details>")
        sections.append("\n".join(lines))
    return "\n".join(sections)


def _build_sections_js(ranked_view: dict[str, Any]) -> tuple[str, str]:
    tags = ranked_view.get("tags", [])
    items_by_tag = ranked_view.get("items_by_tag", {})
    if not isinstance(tags, list) or not isinstance(items_by_tag, dict):
        return "", "<div class='tag-section'><div class='item'>暂无可展示条目。</div></div>"

    tag_buttons = []
    sections = []
    item_id = 0
    for idx, tag_row in enumerate(tags):
        tag = str(tag_row.get("name", "")).strip()
        vals = items_by_tag.get(tag, [])
        if not tag:
            continue
        if not isinstance(vals, list):
            vals = []
        active = "active" if idx == 0 else ""
        tag_buttons.append(
            f"<button class='tag-btn {active}' data-tag='tag-{idx}'>#{esc_text(tag)} ({len(vals)})</button>"
        )
        visible = "" if idx == 0 else "hidden"
        lines = [f"<div class='tag-section' id='tag-{idx}' {visible}>"]
        for item in vals:
            item_id += 1
            pinned = bool(item.get("pinned", False))
            title = esc_text(item.get("title", "Untitled"))
            url = esc_attr(item.get("canonical_url") or item.get("url", ""))
            date_text = esc_text(item.get("source_date", ""))
            desc = esc_text(summarize(item.get("summary") or item.get("description", "")) or "摘要暂缺，请查看原文链接。")
            detail_id = f"detail-{item_id}"
            lines.append("<div class='item'>")
            item_title = f"<div class='item-title'><span class='item-date'>{date_text}</span><span>{title}</span>"
            if pinned:
                item_title += "<span class='pin-badge'>置顶</span>"
            item_title += "</div>"
            lines.append(item_title)
            lines.append(f"<button class='toggle-btn' data-target='{detail_id}'>查看详情</button>")
            lines.append(f"<div class='item-detail' id='{detail_id}' hidden>")
            lines.append(f"<div class='item-summary'>{desc}</div>")
            ai_html = _build_ai_detail_html(item)
            if ai_html:
                lines.append(ai_html)
            lines.append(f"<div class='item-link'><a href='{url}' target='_blank'>原文链接</a></div>")
            lines.append("</div>")
            lines.append("</div>")
        lines.append("</div>")
        sections.append("\n".join(lines))
    return "".join(tag_buttons), "\n".join(sections)


def _build_ai_detail_html(item: dict[str, Any]) -> str:
    insight = item.get("ai_insight")
    if not isinstance(insight, dict):
        return ""

    def val(key: str) -> str:
        return esc_text(insight.get(key, ""))

    summary_brief = val("summary_brief")
    trend = val("trend")
    risk = val("risk")
    opportunity = val("opportunity")
    impact = val("impact")
    cause = val("cause")
    action = val("action")
    confidence = insight.get("confidence")
    if not any([summary_brief, trend, risk, opportunity, impact, cause, action]):
        return ""

    conf_text = ""
    try:
        conf_text = f"{float(confidence):.2f}"
    except Exception:
        conf_text = ""
    lines = ["<div class='ai-block'>", "<div class='ai-title'>AI解读</div>"]
    if summary_brief:
        lines.append(f"<div><strong>摘要:</strong> {summary_brief}</div>")
    if trend:
        lines.append(f"<div><strong>趋势:</strong> {trend}</div>")
    if risk:
        lines.append(f"<div><strong>风险:</strong> {risk}</div>")
    if opportunity:
        lines.append(f"<div><strong>机会:</strong> {opportunity}</div>")
    if impact:
        lines.append(f"<div><strong>影响:</strong> {impact}</div>")
    if cause:
        lines.append(f"<div><strong>原因:</strong> {cause}</div>")
    if action:
        lines.append(f"<div><strong>对策:</strong> {action}</div>")
    if conf_text:
        lines.append(f"<div class='ai-confidence'>置信度: {esc_text(conf_text)}</div>")
    lines.append("</div>")
    return "".join(lines)


def generate_html(ranked_view: dict[str, Any], removed_count: int) -> str:
    total_count = int(ranked_view.get("total_items", 0))
    tag_count = int(ranked_view.get("tag_count", 0))
    now_text = datetime.now().strftime("%Y-%m-%d %H:%M")

    if INTERACTIVE_MODE == "js":
        tag_buttons, sections_html = _build_sections_js(ranked_view)
    else:
        tag_buttons = ""
        sections_html = _build_sections_details(ranked_view)

    html_text = f"""<!doctype html>
<html lang="zh">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>游戏行业信息收集</title>
  <style>
    body {{ font-family: Arial, Helvetica, sans-serif; margin: 0; background: #f5f6f8; color: #222; }}
    .container {{ max-width: 1100px; margin: 0 auto; padding: 24px; }}
    .header {{ background: #111827; color: #fff; padding: 20px 24px; border-radius: 12px; }}
    .header h1 {{ margin: 0 0 8px 0; font-size: 22px; }}
    .meta {{ font-size: 13px; color: #d1d5db; }}
    .tags {{ margin: 16px 0; display: flex; flex-wrap: wrap; gap: 8px; }}
    .tag-btn {{ border: 1px solid #e5e7eb; background: #fff; padding: 8px 12px; border-radius: 20px; cursor: pointer; font-size: 13px; }}
    .tag-btn.active {{ background: #2563eb; color: #fff; border-color: #2563eb; }}
    .tag-section {{ background: #fff; border-radius: 12px; padding: 16px; box-shadow: 0 2px 6px rgba(0,0,0,0.05); }}
    .tag-group {{ background: #fff; border-radius: 12px; padding: 12px 16px; margin-top: 14px; box-shadow: 0 2px 6px rgba(0,0,0,0.05); }}
    .tag-group summary {{ cursor: pointer; font-weight: 600; font-size: 14px; padding: 6px 0; list-style: none; }}
    .tag-group summary::-webkit-details-marker {{ display: none; }}
    .item {{ margin: 10px 0; border-top: 1px solid #f0f0f0; padding-top: 10px; }}
    .item-title-line {{ display: flex; gap: 10px; align-items: center; font-size: 14px; }}
    .pin-badge {{ font-size: 12px; color: #7c2d12; background: #ffedd5; border: 1px solid #fed7aa; border-radius: 999px; padding: 1px 8px; }}
    .item-detail-box summary {{ list-style: none; }}
    .item-detail-box summary::-webkit-details-marker {{ display: none; }}
    .detail-summary {{ margin-top: 8px; display: inline-block; background: #f3f4f6; border-radius: 6px; padding: 6px 10px; cursor: pointer; font-size: 12px; }}
    .item-date {{ color: #6b7280; font-size: 12px; min-width: 90px; }}
    .toggle-btn {{ margin-top: 8px; background: #f3f4f6; border: none; padding: 6px 10px; border-radius: 6px; cursor: pointer; font-size: 12px; }}
    .item-detail {{ margin-top: 8px; background: #f9fafb; padding: 10px; border-radius: 8px; font-size: 13px; }}
    .item-summary {{ margin-bottom: 6px; color: #374151; }}
    .item-link a {{ color: #2563eb; text-decoration: none; }}
    .ai-block {{ margin: 8px 0; border: 1px solid #dbeafe; background: #eff6ff; border-radius: 6px; padding: 8px; }}
    .ai-title {{ font-weight: 600; margin-bottom: 4px; color: #1e3a8a; }}
    .ai-confidence {{ color: #1d4ed8; font-size: 12px; margin-top: 4px; }}
  </style>
</head>
<body>
  <div class="container">
    <div class="header">
      <h1>游戏行业信息收集</h1>
      <div class="meta">生成时间: {now_text} ｜ 当前条目: {total_count} ｜ 标签: {tag_count} ｜ 时间窗外过滤: {removed_count}</div>
    </div>

    {"<div class='tags'>" + tag_buttons + "</div>" if tag_buttons else ""}

    {sections_html}
  </div>
  {"""
  <script>
    const tagButtons = document.querySelectorAll('.tag-btn');
    const sections = document.querySelectorAll('.tag-section');
    tagButtons.forEach(btn => {
      btn.addEventListener('click', () => {
        tagButtons.forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        sections.forEach(sec => sec.hidden = true);
        const target = document.getElementById(btn.dataset.tag);
        if (target) target.hidden = false;
      });
    });
    const toggleButtons = document.querySelectorAll('.toggle-btn');
    toggleButtons.forEach(btn => {
      btn.addEventListener('click', () => {
        const target = document.getElementById(btn.dataset.target);
        if (!target) return;
        const isHidden = target.hidden;
        target.hidden = !isHidden;
        btn.textContent = isHidden ? '收起详情' : '查看详情';
      });
    });
  </script>
  """ if INTERACTIVE_MODE == "js" else ""}
</body>
</html>
"""
    return html_text


def main() -> None:
    json_files = sorted(DATA_DIR.glob("game_industry_data_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not json_files:
        print("No JSON data file found.")
        return

    latest_json: Path | None = None
    data: list[dict] | None = None
    for candidate in json_files:
        try:
            payload = load_json_data(candidate)
        except Exception:
            continue
        if isinstance(payload, list) and payload:
            latest_json = candidate
            data = payload
            break

    if latest_json is None or data is None:
        print("No valid JSON data file found.")
        return

    if not data or not isinstance(data, list):
        print("Latest JSON has no data.")
        return

    if data[0].get("schema_version") != 2:
        print("Only schema_version=2 is supported by this converter.")
        return

    filtered_data, removed_count = filter_recent(data, days=3)
    filtered_data = ai_service.merge_latest_ai(filtered_data, latest_json.name)
    guard_cfg = load_guard_config()
    max_samples = int(guard_cfg.get("max_samples", 20))
    cleaned_data, garble_stats = apply_garble_guard(filtered_data, max_samples=max_samples)
    rank_cfg = ranking_service.load_hidden_ranking_config(CONFIG_FILE)
    ranked_view = ranking_service.build_ranked_view(cleaned_data, rank_cfg)
    html_content = generate_html(ranked_view, removed_count)

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    output_file = OUTPUT_DIR / f"{datetime.now().strftime('%Y%m%d')}_{OUTPUT_NAME}"
    output_file.write_text(html_content, encoding="utf-8")
    report_file = OUTPUT_DIR / f"garble_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    report_file.write_text(
        json.dumps(
            {
                "source_json": latest_json.name,
                "output_html": output_file.name,
                "item_count_before": len(filtered_data),
                "item_count_after": len(cleaned_data),
                "tag_count": ranked_view.get("tag_count", 0),
                "garble_stats": garble_stats,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )

    print(f"HTML generated: {output_file}")
    print(f"Garble report: {report_file}")


if __name__ == "__main__":
    main()
