#!/usr/bin/env python3
"""Daily pipeline: crawl -> markdown -> email."""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import smtplib
import subprocess
import sys
import time
import traceback
from datetime import datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.base import MIMEBase
from email import encoders
from pathlib import Path
from typing import Any

import schedule

from services import ai_service, lock_service

SCRIPT_DIR = Path(__file__).resolve().parent
BASE_DIR = SCRIPT_DIR.parent
COLLECT_DOC_DIR = BASE_DIR / "信息收集文档"
DATA_DIR = BASE_DIR / "原始数据"
DEFAULT_RECIPIENTS_CONFIG = BASE_DIR / "配置文件" / "recipients_config.json"
SCHEDULE_TIME = os.getenv("GAME_INFO_SCHEDULE_TIME", "18:00")
UNICODE_ESCAPE_RE = re.compile(r"\\u([0-9a-fA-F]{4})|\\U([0-9a-fA-F]{8})")
FORBIDDEN_ESCAPE_RE = re.compile(r"\\u[0-9a-fA-F]{4}|\\U[0-9a-fA-F]{8}")
ESCAPE_TOKEN_RE = re.compile(r"\\u[0-9a-fA-F]{4}|\\U[0-9a-fA-F]{8}")
GARBLED_HINT_CHARS = "锛銆鈥鍙鏄鐨鏈浠娓琛屼笟淇伅鏀堕泦鏌ョ湅璇︽儏閾炬帴"
GARBLED_HINT_TOKENS = ["娓", "鏄", "锛", "銆", "鈥", "鏈", "鍙", "鐨", "鏌ョ湅", "璇︽儏", "鍘熸枃"]
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _safe_echo(text: str) -> None:
    try:
        print(text, end="")
    except UnicodeEncodeError:
        encoding = sys.stdout.encoding or "utf-8"
        cleaned = text.encode(encoding, errors="replace").decode(encoding, errors="replace")
        print(cleaned, end="")


def run_spider() -> bool:
    print("=" * 60)
    print("Step 1: run spider")
    print("=" * 60)

    spider_file = SCRIPT_DIR / "test_extended_spider.py"
    process = subprocess.Popen(
        [sys.executable, str(spider_file), "run", "--mode", "daily", "--since-days", "3"],
        cwd=str(BASE_DIR),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="ignore",
    )

    assert process.stdout is not None
    for line in process.stdout:
        _safe_echo(line)

    process.wait()
    if process.returncode == 0:
        print("Spider finished successfully.")
        return True

    print("Spider failed.")
    return False


def run_ai_enrich(provider_name: str | None = None, force: bool = False) -> bool:
    print()
    print("=" * 60)
    print("Step 1.5: run ai enrich")
    print("=" * 60)
    result = ai_service.run_ai_enrich_latest(provider_name=provider_name, force=force)
    code = str(result.get("code", "unknown"))
    msg = str(result.get("message", ""))
    print(f"AI enrich result: code={code}, message={msg}")
    if result.get("sidecar_path"):
        print(f"AI sidecar: {result.get('sidecar_path')}")
    if result.get("report_path"):
        print(f"AI report: {result.get('report_path')}")
    if code in {"disabled", "provider_disabled"}:
        return True
    if code == "ok":
        return True
    # AI is an enhancement layer; do not block pipeline.
    print("AI enrich failed or no success items; continue without AI.")
    return False


def convert_to_markdown() -> bool:
    print()
    print("=" * 60)
    print("Step 2: convert json to markdown")
    print("=" * 60)

    converter_file = SCRIPT_DIR / "json_to_md.py"
    result = subprocess.run(
        [sys.executable, str(converter_file)],
        cwd=str(BASE_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore",
    )

    if result.returncode == 0:
        print("Markdown conversion finished successfully.")
        return True

    print(f"Markdown conversion failed: {result.stderr}")
    return False


def convert_to_html() -> bool:
    print()
    print("=" * 60)
    print("Step 3: convert json to html")
    print("=" * 60)

    converter_file = SCRIPT_DIR / "json_to_html.py"
    result = subprocess.run(
        [sys.executable, str(converter_file)],
        cwd=str(BASE_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore",
    )

    if result.returncode == 0:
        print("HTML conversion finished successfully.")
        return True

    print(f"HTML conversion failed: {result.stderr}")
    return False


def get_latest_md_file() -> Path | None:
    if not COLLECT_DOC_DIR.exists():
        return None

    files = sorted(
        COLLECT_DOC_DIR.glob("*.md"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return files[0] if files else None


def get_latest_html_file() -> Path | None:
    if not COLLECT_DOC_DIR.exists():
        return None

    files = sorted(
        COLLECT_DOC_DIR.glob("*.html"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return files[0] if files else None


def get_latest_data_file() -> Path | None:
    if not DATA_DIR.exists():
        return None
    files = sorted(
        DATA_DIR.glob("game_industry_data_*.json"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return files[0] if files else None


def ensure_fresh_html_file(preferred_html: Path | None = None) -> Path | None:
    """Ensure sending uses HTML generated from the latest data file."""
    latest_data = get_latest_data_file()
    html_file = preferred_html if preferred_html and preferred_html.exists() else get_latest_html_file()
    if not latest_data:
        return html_file
    if html_file and html_file.exists() and html_file.stat().st_mtime >= latest_data.stat().st_mtime:
        return html_file

    print("Detected stale/missing HTML. Refreshing HTML from latest JSON before sending...")
    if convert_to_html():
        refreshed = get_latest_html_file()
        if refreshed:
            return refreshed
    print("HTML refresh failed, fallback to existing HTML.")
    return html_file


def _get_sender_settings() -> tuple[str, str] | None:
    sender = os.getenv("GAME_INFO_EMAIL_SENDER")
    password = os.getenv("GAME_INFO_EMAIL_PASSWORD")
    if not all([sender, password]):
        print("Email settings missing; skip sending.")
        return None
    return sender, password


def _is_valid_email(email: str) -> bool:
    return bool(email and EMAIL_RE.match(email.strip()))


def _load_recipients_config(config_path: Path) -> dict[str, Any] | None:
    if not config_path.exists():
        return None
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        print(f"Recipients config load failed: {exc}")
        return None
    if not isinstance(payload, dict):
        print("Recipients config is not a JSON object; skip.")
        return None
    return payload


def _normalize_groups(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, list):
        groups: list[str] = []
        for item in value:
            if isinstance(item, str) and item.strip():
                groups.append(item.strip())
        return groups
    return []


def _resolve_recipients(group: str, recipients_config_path: Path) -> tuple[list[str], dict[str, Any]]:
    report_meta: dict[str, Any] = {
        "group": group,
        "config_path": str(recipients_config_path),
        "config_used": False,
        "invalid_recipients": [],
        "duplicate_recipients": [],
        "group_enabled": True,
        "template_mode": "reserved",
    }
    payload = _load_recipients_config(recipients_config_path)
    if not payload:
        fallback = os.getenv("GAME_INFO_EMAIL_RECEIVER", "").strip()
        if _is_valid_email(fallback):
            report_meta["config_path"] = "env:GAME_INFO_EMAIL_RECEIVER"
            return [fallback], report_meta
        print("No recipients config and GAME_INFO_EMAIL_RECEIVER missing; skip sending.")
        return [], report_meta

    report_meta["config_used"] = True
    groups_cfg = payload.get("groups", {})
    if isinstance(groups_cfg, dict):
        group_cfg = groups_cfg.get(group, {})
        if isinstance(group_cfg, dict):
            report_meta["group_enabled"] = bool(group_cfg.get("enabled", True))
            report_meta["template_mode"] = str(group_cfg.get("template_mode", "reserved"))
        elif group not in groups_cfg:
            report_meta["group_enabled"] = False

    if not report_meta["group_enabled"]:
        print(f"Group '{group}' is disabled or not found.")
        return [], report_meta

    seen: set[str] = set()
    resolved: list[str] = []
    for entry in payload.get("recipients", []):
        if not isinstance(entry, dict):
            continue
        if not bool(entry.get("enabled", True)):
            continue
        entry_groups = _normalize_groups(entry.get("groups", []))
        if group not in entry_groups:
            continue
        email = str(entry.get("email", "")).strip()
        if not _is_valid_email(email):
            report_meta["invalid_recipients"].append(email)
            continue
        if email in seen:
            report_meta["duplicate_recipients"].append(email)
            continue
        seen.add(email)
        resolved.append(email)

    if not resolved:
        fallback = os.getenv("GAME_INFO_EMAIL_RECEIVER", "").strip()
        if _is_valid_email(fallback):
            print("No recipients matched group; fallback to GAME_INFO_EMAIL_RECEIVER.")
            resolved = [fallback]
            report_meta["config_path"] = "env:GAME_INFO_EMAIL_RECEIVER"
            report_meta["config_used"] = False
    return resolved, report_meta


def _decode_unicode_escapes(text: str) -> str:
    def replace_match(match: re.Match[str]) -> str:
        hex_value = match.group(1) or match.group(2)
        try:
            return chr(int(hex_value, 16))
        except (TypeError, ValueError):
            return ""

    return UNICODE_ESCAPE_RE.sub(replace_match, text)


def _is_probably_garbled(text: str) -> bool:
    if not text:
        return False
    if "�" in text:
        return True
    if UNICODE_ESCAPE_RE.search(text):
        return True

    cjk_count = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    if cjk_count < 6:
        return False
    hint_count = sum(text.count(ch) for ch in GARBLED_HINT_CHARS)
    return hint_count >= max(3, cjk_count // 3)


def _try_fix_utf8_gbk_mojibake(text: str) -> str:
    try:
        repaired = text.encode("gb18030").decode("utf-8")
    except Exception:
        return text
    if repaired and not _is_probably_garbled(repaired):
        return repaired
    return text


def _sanitize_text_node(text: str) -> str:
    escape_tokens = ESCAPE_TOKEN_RE.findall(text or "")
    if escape_tokens and len(escape_tokens) != len(set(escape_tokens)):
        return ""

    cleaned = _decode_unicode_escapes(text)
    cleaned = FORBIDDEN_ESCAPE_RE.sub("", cleaned)
    cleaned = cleaned.replace("�", "")

    if _is_probably_garbled(cleaned):
        candidate = _try_fix_utf8_gbk_mojibake(cleaned)
        cleaned = candidate if candidate else ""

    if _is_probably_garbled(cleaned):
        # Keep only broadly safe readable characters if still suspicious.
        cleaned = re.sub(r"[^\w\s\u4e00-\u9fff\u3000-\u303f\uff00-\uffef.,:;!?()\[\]#/%&+\-\"'《》【】（）“”‘’。，、！？：；…·]", "", cleaned)
    cleaned = re.sub(r"[^0-9A-Za-z_\u4e00-\u9fff\s.,:;!?()\[\]#/%&+\-\"'《》【】（）“”‘’。，、！？：；…·]", "", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()

    if _is_probably_garbled(cleaned):
        return ""
    return cleaned


def _strip_forbidden_unicode_sequences(text: str) -> str:
    escape_tokens = ESCAPE_TOKEN_RE.findall(text or "")
    if escape_tokens and len(escape_tokens) != len(set(escape_tokens)):
        for token in set(escape_tokens):
            text = text.replace(token, "")
    cleaned = FORBIDDEN_ESCAPE_RE.sub("", text)
    cleaned = cleaned.replace("�", "")
    for token in GARBLED_HINT_TOKENS:
        cleaned = cleaned.replace(token, "")
    return cleaned


def _sanitize_html_content(content: str) -> str:
    content = _decode_unicode_escapes(content)
    content = _strip_forbidden_unicode_sequences(content)
    # Keep hidden state to avoid exposing raw/debug blocks in email clients.
    content = re.sub(r"<pre[\s\S]*?\\[uU][0-9a-fA-F]{4,8}[\s\S]*?</pre>", "", content, flags=re.IGNORECASE)
    content = re.sub(r"<code[\s\S]*?\\[uU][0-9a-fA-F]{4,8}[\s\S]*?</code>", "", content, flags=re.IGNORECASE)

    protected_blocks: list[str] = []

    def _protect(match: re.Match[str]) -> str:
        protected_blocks.append(match.group(0))
        return f"__PROTECTED_BLOCK_{len(protected_blocks)-1}__"

    content = re.sub(r"<style[\s\S]*?</style>", _protect, content, flags=re.IGNORECASE)
    content = re.sub(r"<script[\s\S]*?</script>", _protect, content, flags=re.IGNORECASE)

    def replace_text_node(match: re.Match[str]) -> str:
        return f">{_sanitize_text_node(match.group(1))}<"

    content = re.sub(r">([^<>]+)<", replace_text_node, content)
    content = _strip_forbidden_unicode_sequences(content)

    for idx, block in enumerate(protected_blocks):
        content = content.replace(f"__PROTECTED_BLOCK_{idx}__", block)
    return content


def _measure_garbled_html(content: str) -> dict[str, float | int]:
    plain = re.sub(r"<[^>]+>", " ", content)
    hit_count = sum(plain.count(token) for token in GARBLED_HINT_TOKENS)
    replacement_count = plain.count("�")
    escape_count = len(UNICODE_ESCAPE_RE.findall(plain))
    cjk_count = sum(1 for ch in plain if "\u4e00" <= ch <= "\u9fff")
    ratio = 0.0
    if cjk_count > 0:
        ratio = (hit_count + replacement_count * 2 + escape_count * 2) / cjk_count
    elif (hit_count + replacement_count + escape_count) > 0:
        ratio = 1.0
    return {
        "hit_count": hit_count + replacement_count + escape_count,
        "ratio": round(ratio, 4),
        "cjk_count": cjk_count,
    }


def _build_fallback_email_html(content: str) -> str:
    pairs = re.findall(
        r"<span class='item-title-text'>(.*?)</span>[\s\S]*?<a href='(.*?)'[^>]*>",
        content,
        flags=re.IGNORECASE,
    )
    if not pairs:
        pairs = re.findall(r"<a href='(.*?)'[^>]*>(.*?)</a>", content, flags=re.IGNORECASE)
        pairs = [(title, url) for url, title in pairs]

    lines = [
        "<!doctype html><html lang='zh'><head><meta charset='utf-8' />",
        "<title>游戏行业信息收集（降级版）</title></head><body>",
        "<h2>游戏行业信息收集（降级版）</h2>",
        "<p>检测到正文存在疑似乱码，已自动降级为标题+链接模式。</p>",
        "<ul>",
    ]
    for raw_title, raw_url in pairs[:80]:
        title = _sanitize_text_node(html.unescape(raw_title))
        url = html.unescape(raw_url).strip()
        if not title or not url:
            continue
        lines.append(f"<li>{html.escape(title)} - <a href='{html.escape(url)}' target='_blank'>原文链接</a></li>")
    lines.append("</ul></body></html>")
    return "\n".join(lines)


def _apply_email_garble_guard(content: str) -> tuple[str, dict[str, float | int], bool]:
    cleaned = _strip_forbidden_unicode_sequences(content)
    stats = _measure_garbled_html(cleaned)
    threshold = float(os.getenv("GAME_INFO_MAX_GARBLED_RATIO", "0.03"))
    fallback = False
    has_forbidden = bool(FORBIDDEN_ESCAPE_RE.search(content)) or ("�" in content)
    if has_forbidden or float(stats.get("ratio", 0.0)) > threshold:
        cleaned = _build_fallback_email_html(cleaned)
        cleaned = _strip_forbidden_unicode_sequences(cleaned)
        fallback = True
        stats = _measure_garbled_html(cleaned)
    return cleaned, stats, fallback


def _build_email_body_from_html(html_path: Path | None) -> str:
    if not html_path or not html_path.exists():
        return "<p>HTML 内容未找到，请检查导出步骤。</p>"
    content = html_path.read_text(encoding="utf-8", errors="ignore")
    return _sanitize_html_content(content)


def _write_send_report(report: dict[str, Any]) -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    report_path = DATA_DIR / f"send_report_{ts}.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report_path


def _build_email_message(
    sender: str,
    receiver: str,
    subject: str,
    body_html: str,
    attach_html: bool,
    attachment_name: str,
) -> MIMEMultipart:
    message = MIMEMultipart("mixed" if attach_html else "alternative")
    message["From"] = sender
    message["To"] = receiver
    message["Subject"] = subject
    message.attach(MIMEText(body_html, "html", "utf-8"))
    if attach_html:
        attachment = MIMEBase("text", "html")
        attachment.set_payload(body_html)
        encoders.encode_base64(attachment)
        attachment.add_header("Content-Disposition", f"attachment; filename={attachment_name}")
        message.attach(attachment)
    return message


def _send_email_once(sender: str, password: str, receiver: str, message: MIMEMultipart) -> tuple[bool, str]:
    try:
        server = smtplib.SMTP("smtp.qq.com", 587, timeout=30)
        server.starttls()
        server.login(sender, password)
        server.sendmail(sender, receiver, message.as_string())
        server.quit()
        return True, ""
    except Exception as exc:  # pragma: no cover
        return False, str(exc)


def send_email(
    html_file_path: Path | None,
    group: str = "daily",
    recipients_config_path: Path | None = None,
    dry_run: bool = False,
) -> bool:
    print()
    print("=" * 60)
    print("Step 4: send email")
    print("=" * 60)

    recipients_path = recipients_config_path or DEFAULT_RECIPIENTS_CONFIG
    recipients, recipients_meta = _resolve_recipients(group=group, recipients_config_path=recipients_path)
    if not recipients:
        print("No recipients resolved; skip sending.")
        return False

    if not dry_run:
        html_file_path = ensure_fresh_html_file(html_file_path)

    config_payload = _load_recipients_config(recipients_path) if recipients_meta.get("config_used") else None
    defaults = config_payload.get("defaults", {}) if isinstance(config_payload, dict) else {}
    retry_times = max(0, int(defaults.get("retry_times", 2)))
    retry_backoff = max(0, int(defaults.get("retry_backoff_seconds", 2)))
    send_interval = max(0, int(defaults.get("send_interval_seconds", 1)))

    report: dict[str, Any] = {
        "started_at": datetime.now().isoformat(),
        "group": group,
        "recipients_config": str(recipients_path),
        "config_used": recipients_meta.get("config_used", False),
        "template_mode": recipients_meta.get("template_mode", "reserved"),
        "group_enabled": recipients_meta.get("group_enabled", True),
        "dry_run": dry_run,
        "retry_times": retry_times,
        "retry_backoff_seconds": retry_backoff,
        "send_interval_seconds": send_interval,
        "total_targets": len(recipients),
        "invalid_recipients": recipients_meta.get("invalid_recipients", []),
        "duplicate_recipients": recipients_meta.get("duplicate_recipients", []),
        "details": [],
    }

    if dry_run:
        print(f"Dry run mode. Group={group}, targets={len(recipients)}")
        for receiver in recipients:
            print(f"- {receiver}")
            report["details"].append({"receiver": receiver, "status": "dry_run", "attempts": 0, "error": ""})
        report["success_count"] = 0
        report["failed_count"] = 0
        report["finished_at"] = datetime.now().isoformat()
        report_path = _write_send_report(report)
        print(f"Send report: {report_path}")
        return True

    sender_settings = _get_sender_settings()
    if not sender_settings:
        return False
    sender, password = sender_settings

    subject = f"game_industry_info_{datetime.now().strftime('%Y%m%d')}"
    attach_html = os.getenv("GAME_INFO_ATTACH_HTML", "0").strip().lower() in {"1", "true", "yes", "on"}
    body_html = _build_email_body_from_html(html_file_path)
    body_html, guard_stats, used_fallback = _apply_email_garble_guard(body_html)
    print(
        "Garble guard stats: "
        f"hit_count={guard_stats.get('hit_count')} ratio={guard_stats.get('ratio')} "
        f"fallback={'yes' if used_fallback else 'no'}"
    )
    attachment_name = html_file_path.name if html_file_path and html_file_path.exists() else "game_industry_info.html"

    success_count = 0
    failed_count = 0
    for idx, receiver in enumerate(recipients):
        attempts = 0
        last_error = ""
        sent = False
        for attempt in range(retry_times + 1):
            attempts = attempt + 1
            message = _build_email_message(
                sender=sender,
                receiver=receiver,
                subject=subject,
                body_html=body_html,
                attach_html=attach_html,
                attachment_name=attachment_name,
            )
            ok, err = _send_email_once(sender=sender, password=password, receiver=receiver, message=message)
            if ok:
                sent = True
                break
            last_error = err
            if attempt < retry_times and retry_backoff > 0:
                time.sleep(retry_backoff * (attempt + 1))

        if sent:
            success_count += 1
            print(f"Email sent successfully: {receiver}")
            report["details"].append({"receiver": receiver, "status": "success", "attempts": attempts, "error": ""})
        else:
            failed_count += 1
            print(f"Email sending failed: {receiver} ({last_error})")
            report["details"].append({"receiver": receiver, "status": "failed", "attempts": attempts, "error": last_error})

        if idx < len(recipients) - 1 and send_interval > 0:
            time.sleep(send_interval)

    report["success_count"] = success_count
    report["failed_count"] = failed_count
    report["finished_at"] = datetime.now().isoformat()
    report_path = _write_send_report(report)
    print(f"Send report: {report_path}")
    return failed_count == 0 and success_count > 0


def run_full_pipeline(
    send_mail: bool = True,
    group: str = "daily",
    recipients_config_path: Path | None = None,
    dry_run: bool = False,
    ai_provider: str | None = None,
    ai_disabled: bool = False,
) -> bool:
    print()
    print("=" * 60)
    print("Game industry daily pipeline")
    print(f"Run time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 60)

    if not run_spider():
        print("Pipeline aborted: spider failed.")
        return False

    if not ai_disabled:
        run_ai_enrich(provider_name=ai_provider, force=False)

    if not convert_to_markdown():
        print("Pipeline aborted: markdown conversion failed.")
        return False

    if not convert_to_html():
        print("Pipeline aborted: html conversion failed.")
        return False

    if send_mail:
        send_email(
            get_latest_html_file(),
            group=group,
            recipients_config_path=recipients_config_path,
            dry_run=dry_run,
        )

    print()
    print("=" * 60)
    print("Pipeline done.")
    print("=" * 60)
    return True


def _validate_schedule_time(schedule_time: str) -> str:
    try:
        datetime.strptime(schedule_time, "%H:%M")
    except ValueError as exc:
        raise ValueError("Invalid schedule time, expected HH:MM (24-hour).") from exc
    return schedule_time


def start_schedule(schedule_time: str, run_immediately: bool = True) -> None:
    schedule_time = _validate_schedule_time(schedule_time)

    def scheduled_job() -> bool:
        """Keep scheduler alive even when a single run fails."""
        try:
            return run_full_pipeline()
        except Exception as exc:  # pragma: no cover
            print(f"Scheduled run crashed: {exc}")
            traceback.print_exc()
            return False

    schedule.every().day.at(schedule_time).do(scheduled_job)

    print("=" * 60)
    print("Scheduler started.")
    print(f"Daily run time: {schedule_time}")
    print("Press Ctrl+C to exit.")
    print("=" * 60)

    if run_immediately:
        run_full_pipeline()

    while True:
        try:
            schedule.run_pending()
            time.sleep(60)
        except KeyboardInterrupt:
            print("Scheduler stopped by user.")
            break
        except Exception as exc:  # pragma: no cover
            print(f"Scheduler loop error: {exc}")
            traceback.print_exc()
            time.sleep(5)


def main() -> None:
    parser = argparse.ArgumentParser(description="Game industry daily pipeline")
    parser.add_argument("--all", "-a", action="store_true", help="run full pipeline")
    parser.add_argument("--spider", "-s", action="store_true", help="run spider only")
    parser.add_argument("--convert", "-c", action="store_true", help="run markdown conversion only")
    parser.add_argument("--convert-html", action="store_true", help="run html conversion only")
    parser.add_argument("--send", action="store_true", help="send email only")
    parser.add_argument("--ai-enrich", action="store_true", help="run ai enrich only on latest data")
    parser.add_argument("--ai-provider", default=None, help="ai provider name from ai_provider_config.json")
    parser.add_argument("--ai-disabled", action="store_true", help="disable ai enrich in current run")
    parser.add_argument("--schedule", action="store_true", help="run daily schedule")
    parser.add_argument("--schedule-time", default=None, help="schedule time in HH:MM format")
    parser.add_argument("--group", default="daily", help="recipient group for batch sending")
    parser.add_argument(
        "--recipients-config",
        default=str(DEFAULT_RECIPIENTS_CONFIG),
        help="path to recipients config json",
    )
    parser.add_argument("--dry-run", action="store_true", help="resolve recipients only, do not send")
    parser.add_argument(
        "--no-bootstrap",
        action="store_true",
        help="do not run pipeline immediately when scheduler starts",
    )
    args = parser.parse_args()

    try:
        if args.schedule:
            target_time = args.schedule_time or SCHEDULE_TIME
            start_schedule(schedule_time=target_time, run_immediately=not args.no_bootstrap)
        elif args.all:
            run_full_pipeline(
                send_mail=True,
                group=args.group,
                recipients_config_path=Path(args.recipients_config),
                dry_run=args.dry_run,
                ai_provider=args.ai_provider,
                ai_disabled=args.ai_disabled,
            )
        elif args.spider:
            run_spider()
        elif args.ai_enrich:
            run_ai_enrich(provider_name=args.ai_provider, force=True)
        elif args.convert:
            convert_to_markdown()
        elif args.convert_html:
            convert_to_html()
        elif args.send:
            send_email(
                get_latest_html_file(),
                group=args.group,
                recipients_config_path=Path(args.recipients_config),
                dry_run=args.dry_run,
            )
        else:
            parser.print_help()
    finally:
        current = lock_service.current_lock() or {}
        if current.get("action") == "ai_enrich" and current.get("pid") == os.getpid():
            lock_service.force_clear_lock()


if __name__ == "__main__":
    main()
