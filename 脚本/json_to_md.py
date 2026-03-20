#!/usr/bin/env python3
"""Convert latest spider JSON to Markdown (new schema, last 3 days)."""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timedelta, date
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
OUTPUT_DIR = BASE_DIR / "信息收集文档"
DATA_DIR = BASE_DIR / "原始数据"
OUTPUT_NAME = "游戏行业信息收集.md"


def load_json_data(json_file: Path) -> list[dict]:
    return json.loads(json_file.read_text(encoding="utf-8"))


def parse_date(value: str) -> date | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value).date()
    except ValueError:
        return None


def filter_recent(data: list[dict], days: int = 3) -> tuple[list[dict], int]:
    today = datetime.now().date()
    start_day = today - timedelta(days=days - 1)
    kept = []
    removed = 0
    for item in data:
        item_day = parse_date(item.get("source_date", ""))
        if item_day and start_day <= item_day <= today:
            kept.append(item)
        else:
            removed += 1
    return kept, removed


def group_by_platform(data: list[dict]) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = defaultdict(list)
    for item in data:
        grouped[item.get("platform", "Unknown")].append(item)
    return grouped


def generate_markdown(
    data: list[dict],
    grouped: dict[str, list[dict]],
    total_count: int,
    removed_count: int,
    failure_info: dict | None,
) -> str:
    today = datetime.now().date()
    start_day = today - timedelta(days=2)

    lines = [
        f"# 游戏行业信息收集 - {today.strftime('%Y-%m-%d')}",
        "",
        f"> 采集时间: {today}",
        f"> 时间窗口: {start_day} ~ {today} (最近3天)",
        "",
        "---",
        "",
        "## 统计",
        "",
        f"- 原始数据: **{total_count}**",
        f"- 时间窗口外过滤: **{removed_count}**",
        f"- 最终保留: **{len(data)}**",
        "",
    ]

    if failure_info:
        lines.extend(
            [
                "## 失败站点",
                "",
            ]
        )
        for site, stats in failure_info.items():
            if stats.get("failed_requests", 0) > 0:
                lines.append(f"- {site}: {stats.get('failed_requests')} (last_error: {stats.get('last_error', '')})")
        lines.append("")

    lines.append("---")
    lines.append("")

    if not data:
        lines.extend(["> 无符合条件的内容。", ""])
        return "\n".join(lines)

    for platform, items in sorted(grouped.items()):
        lines.append(f"## {platform}")
        lines.append("")

        items_sorted = sorted(
            items,
            key=lambda x: x.get("source_date", ""),
            reverse=True,
        )

        for idx, item in enumerate(items_sorted, 1):
            title = item.get("title", "Untitled")
            url = item.get("canonical_url") or item.get("url", "")
            description = item.get("description", "")
            source_date = item.get("source_date", "")
            tags = item.get("final_tags") or item.get("auto_tags") or item.get("tags") or []

            if len(description) > 220:
                description = description[:220] + "..."

            lines.append(f"### {idx}. {title}")
            lines.append("")
            lines.append(f"- 信息发布时间: {source_date}")
            if tags:
                if isinstance(tags, list):
                    tags_text = " / ".join([str(t) for t in tags if t])
                else:
                    tags_text = str(tags)
                if tags_text:
                    lines.append(f"- 标签: {tags_text}")
            lines.append(f"- 内容简介: {description}")
            lines.append(f"- 原链接: {url}")
            lines.append("")

        lines.append("---")
        lines.append("")

    return "\n".join(lines)


def main() -> None:
    json_files = sorted(DATA_DIR.glob("game_industry_data_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not json_files:
        print("No JSON data file found.")
        return

    latest_json = json_files[0]
    data = load_json_data(latest_json)
    if not data or not isinstance(data, list):
        print("Latest JSON has no data.")
        return

    if data[0].get("schema_version") != 2:
        print("Only schema_version=2 is supported by this converter.")
        return

    removed_count = 0
    filtered_data, removed_count = filter_recent(data, days=3)

    grouped = group_by_platform(filtered_data)

    report_file = latest_json.with_name(latest_json.name.replace("game_industry_data", "crawl_report"))
    failure_info = None
    if report_file.exists():
        try:
            report_payload = json.loads(report_file.read_text(encoding="utf-8"))
            failure_info = report_payload.get("sites", {})
        except Exception:
            failure_info = None

    md_content = generate_markdown(
        filtered_data,
        grouped,
        total_count=len(data),
        removed_count=removed_count,
        failure_info=failure_info,
    )

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    output_file = OUTPUT_DIR / f"{datetime.now().strftime('%Y%m%d')}_{OUTPUT_NAME}"
    output_file.write_text(md_content, encoding="utf-8")

    print(f"Markdown generated: {output_file}")


if __name__ == "__main__":
    main()
