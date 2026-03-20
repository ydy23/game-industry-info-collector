from __future__ import annotations

import csv
import json
import re
from datetime import datetime
from dataclasses import dataclass
from pathlib import Path
from typing import Any


EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
DEFAULT_GROUP = "daily"


@dataclass
class ConfigResult:
    ok: bool
    code: str
    message: str
    data: dict[str, Any] | None = None


def _base_dir() -> Path:
    return Path(__file__).resolve().parents[2]


def _legacy_config_path() -> Path:
    return Path(__file__).resolve().parents[1] / "配置文件" / "recipients_config.json"


def _default_config() -> dict[str, Any]:
    return {
        "version": 1,
        "defaults": {
            "retry_times": 2,
            "retry_backoff_seconds": 2,
            "send_interval_seconds": 1,
        },
        "groups": {
            "daily": {"enabled": True, "template_mode": "reserved"},
            "cn-only": {"enabled": True, "template_mode": "reserved"},
            "en-only": {"enabled": True, "template_mode": "reserved"},
        },
        "recipients": [],
    }


def config_path() -> Path:
    return _base_dir() / "配置文件" / "recipients_config.json"


def load_config(path: Path | None = None) -> dict[str, Any]:
    target = path or config_path()
    if path is None or target == config_path():
        _migrate_legacy_config(target)
    if not target.exists():
        return _default_config()
    try:
        payload = json.loads(target.read_text(encoding="utf-8-sig"))
    except Exception:
        return _default_config()
    if not isinstance(payload, dict):
        return _default_config()
    return _ensure_schema(payload)


def save_config(payload: dict[str, Any], path: Path | None = None) -> None:
    target = path or config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _migrate_legacy_config(target: Path) -> None:
    legacy = _legacy_config_path()
    if not legacy.exists() or legacy == target:
        return
    try:
        legacy_payload = json.loads(legacy.read_text(encoding="utf-8-sig"))
    except Exception:
        return
    if not isinstance(legacy_payload, dict):
        return
    legacy_payload = _ensure_schema(legacy_payload)

    if not target.exists():
        save_config(legacy_payload, target)
        _rename_legacy(legacy)
        return

    try:
        target_payload = json.loads(target.read_text(encoding="utf-8-sig"))
    except Exception:
        target_payload = _default_config()
    if not isinstance(target_payload, dict):
        target_payload = _default_config()
    target_payload = _ensure_schema(target_payload)

    merged = _merge_config(target_payload, legacy_payload)
    save_config(merged, target)
    _rename_legacy(legacy)


def _rename_legacy(legacy: Path) -> None:
    try:
        stamp = datetime.now().strftime("%Y%m%d%H%M%S")
        legacy.rename(legacy.with_suffix(f".migrated_{stamp}.json"))
    except Exception:
        pass


def list_recipients(payload: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    payload = payload or load_config()
    recipients = payload.get("recipients", [])
    if not isinstance(recipients, list):
        return []
    return [r for r in recipients if isinstance(r, dict)]


def list_groups(payload: dict[str, Any] | None = None) -> list[str]:
    payload = payload or load_config()
    groups = payload.get("groups", {})
    if not isinstance(groups, dict):
        return [DEFAULT_GROUP]
    names = [g for g in groups.keys() if isinstance(g, str)]
    if DEFAULT_GROUP in names:
        names = [DEFAULT_GROUP] + sorted([g for g in names if g != DEFAULT_GROUP])
        return names
    return sorted(names)


def add_recipient(email: str, groups: list[str] | None = None, enabled: bool = True, note: str | None = None) -> ConfigResult:
    email = (email or "").strip()
    if not _is_valid_email(email):
        return ConfigResult(False, "invalid_email", "邮箱格式不正确。")

    payload = load_config()
    recipients = list_recipients(payload)
    email_key = email.lower()
    for existing in recipients:
        if str(existing.get("email", "")).strip().lower() == email_key:
            return ConfigResult(False, "exists", "邮箱已存在。", {"email": email})

    group_list = _normalize_groups(groups)
    entry = {
        "email": email,
        "enabled": bool(enabled),
        "groups": group_list or [DEFAULT_GROUP],
    }
    if note:
        entry["note"] = note

    recipients.append(entry)
    payload["recipients"] = recipients
    save_config(payload)
    return ConfigResult(True, "added", "已新增邮箱。", {"email": email})


def bulk_add(text: str, default_groups: list[str] | None = None) -> ConfigResult:
    payload = load_config()
    recipients = list_recipients(payload)
    existing = {str(item.get("email", "")).strip().lower() for item in recipients}
    added = 0
    duplicate = 0
    invalid = 0

    for line in (text or "").splitlines():
        email, groups = _parse_line(line, default_groups=default_groups)
        if not email:
            continue
        if not _is_valid_email(email):
            invalid += 1
            continue
        key = email.lower()
        if key in existing:
            duplicate += 1
            continue
        existing.add(key)
        recipients.append(
            {
                "email": email,
                "enabled": True,
                "groups": groups or [DEFAULT_GROUP],
            }
        )
        added += 1

    payload["recipients"] = recipients
    save_config(payload)
    return ConfigResult(
        True,
        "bulk_added",
        "批量导入完成。",
        {"added": added, "duplicate": duplicate, "invalid": invalid},
    )


def set_enabled(email: str, enabled: bool) -> ConfigResult:
    payload = load_config()
    recipients = list_recipients(payload)
    email_key = (email or "").strip().lower()
    for entry in recipients:
        if str(entry.get("email", "")).strip().lower() == email_key:
            entry["enabled"] = bool(enabled)
            payload["recipients"] = recipients
            save_config(payload)
            return ConfigResult(True, "updated", "收件人已更新。", {"email": email})
    return ConfigResult(False, "not_found", "未找到该收件人。", {"email": email})


def update_groups(email: str, groups: list[str]) -> ConfigResult:
    payload = load_config()
    recipients = list_recipients(payload)
    email_key = (email or "").strip().lower()
    group_list = _normalize_groups(groups)
    for entry in recipients:
        if str(entry.get("email", "")).strip().lower() == email_key:
            entry["groups"] = group_list or [DEFAULT_GROUP]
            payload["recipients"] = recipients
            save_config(payload)
            return ConfigResult(True, "updated", "分组已更新。", {"email": email})
    return ConfigResult(False, "not_found", "未找到该收件人。", {"email": email})


def delete_recipient(email: str) -> ConfigResult:
    payload = load_config()
    recipients = list_recipients(payload)
    email_key = (email or "").strip().lower()
    new_list = [entry for entry in recipients if str(entry.get("email", "")).strip().lower() != email_key]
    if len(new_list) == len(recipients):
        return ConfigResult(False, "not_found", "未找到该收件人。", {"email": email})
    payload["recipients"] = new_list
    save_config(payload)
    return ConfigResult(True, "deleted", "收件人已删除。", {"email": email})


def import_json(path: Path) -> ConfigResult:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception:
        return ConfigResult(False, "invalid_json", "JSON 文件无效。")
    if not isinstance(payload, dict):
        return ConfigResult(False, "invalid_json", "JSON 根节点必须是对象。")
    payload = _ensure_schema(payload)
    save_config(payload)
    return ConfigResult(True, "imported", "JSON 导入成功。")


def import_csv(path: Path) -> ConfigResult:
    payload = load_config()
    recipients = list_recipients(payload)
    existing = {str(item.get("email", "")).strip().lower() for item in recipients}
    added = 0
    duplicate = 0
    invalid = 0

    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            email = (row.get("email") or "").strip()
            if not _is_valid_email(email):
                invalid += 1
                continue
            key = email.lower()
            if key in existing:
                duplicate += 1
                continue
            groups = _split_groups(row.get("groups"))
            enabled = str(row.get("enabled", "true")).strip().lower() not in {"0", "false", "no"}
            note = (row.get("note") or "").strip()
            entry = {"email": email, "enabled": enabled, "groups": groups or [DEFAULT_GROUP]}
            if note:
                entry["note"] = note
            recipients.append(entry)
            existing.add(key)
            added += 1

    payload["recipients"] = recipients
    save_config(payload)
    return ConfigResult(True, "imported", "CSV 导入成功。", {"added": added, "duplicate": duplicate, "invalid": invalid})


def export_json(path: Path) -> ConfigResult:
    payload = load_config()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return ConfigResult(True, "exported", "JSON 导出成功。", {"path": str(path)})


def export_csv(path: Path) -> ConfigResult:
    recipients = list_recipients()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["email", "enabled", "groups", "note"])
        writer.writeheader()
        for entry in recipients:
            writer.writerow(
                {
                    "email": entry.get("email", ""),
                    "enabled": "true" if entry.get("enabled", True) else "false",
                    "groups": ";".join(_normalize_groups(entry.get("groups"))),
                    "note": entry.get("note", ""),
                }
            )
    return ConfigResult(True, "exported", "CSV 导出成功。", {"path": str(path)})


def _ensure_schema(payload: dict[str, Any]) -> dict[str, Any]:
    if "version" not in payload:
        payload["version"] = 1
    if "defaults" not in payload or not isinstance(payload["defaults"], dict):
        payload["defaults"] = _default_config()["defaults"]
    if "groups" not in payload or not isinstance(payload["groups"], dict):
        payload["groups"] = _default_config()["groups"]
    if "recipients" not in payload or not isinstance(payload["recipients"], list):
        payload["recipients"] = []
    return payload


def _merge_config(base: dict[str, Any], legacy: dict[str, Any]) -> dict[str, Any]:
    merged = _ensure_schema(base)
    legacy = _ensure_schema(legacy)

    merged["version"] = max(int(merged.get("version", 1)), int(legacy.get("version", 1)))
    if not isinstance(merged.get("defaults"), dict):
        merged["defaults"] = {}
    if isinstance(legacy.get("defaults"), dict):
        merged["defaults"] = {**legacy.get("defaults", {}), **merged.get("defaults", {})}

    groups = {}
    if isinstance(legacy.get("groups"), dict):
        groups.update(legacy.get("groups", {}))
    if isinstance(merged.get("groups"), dict):
        groups.update(merged.get("groups", {}))
    merged["groups"] = groups

    merged_recipients = []
    seen: dict[str, dict[str, Any]] = {}
    for entry in legacy.get("recipients", []):
        if isinstance(entry, dict):
            email = str(entry.get("email", "")).strip()
            if email:
                seen[email.lower()] = entry
    for entry in merged.get("recipients", []):
        if isinstance(entry, dict):
            email = str(entry.get("email", "")).strip()
            if email:
                if email.lower() in seen:
                    legacy_entry = seen[email.lower()]
                    merged_entry = _merge_recipient(entry, legacy_entry)
                    seen[email.lower()] = merged_entry
                else:
                    seen[email.lower()] = entry

    merged_recipients.extend(seen.values())
    merged["recipients"] = merged_recipients
    return merged


def _merge_recipient(primary: dict[str, Any], secondary: dict[str, Any]) -> dict[str, Any]:
    result = dict(primary)
    result["enabled"] = bool(primary.get("enabled", True)) or bool(secondary.get("enabled", True))

    groups_primary = _normalize_groups(primary.get("groups"))
    groups_secondary = _normalize_groups(secondary.get("groups"))
    for group in groups_secondary:
        if group not in groups_primary:
            groups_primary.append(group)
    result["groups"] = groups_primary or [DEFAULT_GROUP]

    if not result.get("note") and secondary.get("note"):
        result["note"] = secondary.get("note")
    return result


def _is_valid_email(email: str) -> bool:
    return bool(email and EMAIL_RE.match(email))


def _normalize_groups(groups: Any) -> list[str]:
    if groups is None:
        return []
    if isinstance(groups, str):
        groups = _split_groups(groups)
    if isinstance(groups, list):
        normalized = [str(item).strip() for item in groups if str(item).strip()]
        seen: set[str] = set()
        result: list[str] = []
        for item in normalized:
            if item not in seen:
                seen.add(item)
                result.append(item)
        return result
    return []


def _split_groups(value: Any) -> list[str]:
    if value is None:
        return []
    text = str(value)
    if not text.strip():
        return []
    parts = re.split(r"[;,|/]+|\s+", text.strip())
    return [p for p in (part.strip() for part in parts) if p]


def _parse_line(line: str, default_groups: list[str] | None = None) -> tuple[str | None, list[str]]:
    text = (line or "").strip()
    if not text:
        return None, []
    match = re.search(r"[^@\s]+@[^@\s]+\.[^@\s]+", text)
    if not match:
        return None, []
    email = match.group(0).strip()
    remainder = text.replace(email, " ").strip()
    groups = _split_groups(remainder)
    if not groups and default_groups:
        groups = list(default_groups)
    return email, groups
