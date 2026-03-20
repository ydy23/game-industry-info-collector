from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib import error as urlerror
from urllib import request as urlrequest

from . import ai_config_service, ai_progress_service


def _base_dir() -> Path:
    return Path(__file__).resolve().parents[2]


def _data_dir() -> Path:
    return _base_dir() / "原始数据"


def _safe_text(value: Any, limit: int = 0) -> str:
    text = str(value or "").strip()
    if limit > 0 and len(text) > limit:
        return text[:limit]
    return text


def _load_dotenv() -> None:
    env_file = _base_dir() / ".env"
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


_DOTENV_LOADED = False


def _ensure_env_loaded() -> None:
    global _DOTENV_LOADED
    if _DOTENV_LOADED:
        return
    _load_dotenv()
    _DOTENV_LOADED = True


def _provider_cfg_with_env_overrides(provider_cfg: dict[str, Any]) -> dict[str, Any]:
    _ensure_env_loaded()
    cfg = dict(provider_cfg)
    base_url = _safe_text(os.getenv("GAME_INFO_AI_BASE_URL") or os.getenv("OPENAI_BASE_URL"), 400)
    model = _safe_text(os.getenv("GAME_INFO_AI_MODEL") or os.getenv("OPENAI_MODEL"), 120)
    api_key_env = _safe_text(os.getenv("GAME_INFO_AI_KEY_ENV"), 120)
    wire_api = _safe_text(os.getenv("GAME_INFO_AI_WIRE_API"), 40)
    reasoning_effort = _safe_text(os.getenv("GAME_INFO_AI_REASONING_EFFORT"), 40)
    max_items = _safe_text(os.getenv("GAME_INFO_AI_MAX_ITEMS"), 20)
    max_chars = _safe_text(os.getenv("GAME_INFO_AI_MAX_CHARS_PER_ITEM"), 20)
    timeout_seconds = _safe_text(os.getenv("GAME_INFO_AI_TIMEOUT_SECONDS"), 20)
    retry_times = _safe_text(os.getenv("GAME_INFO_AI_RETRY_TIMES"), 20)
    temperature = _safe_text(os.getenv("GAME_INFO_AI_TEMPERATURE"), 20)
    if os.getenv("GAME_INFO_AI_DISABLE_RESPONSE_STORAGE"):
        cfg["disable_response_storage"] = os.getenv("GAME_INFO_AI_DISABLE_RESPONSE_STORAGE", "").strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
    if base_url:
        cfg["base_url"] = base_url
    if model:
        cfg["model"] = model
    if api_key_env:
        cfg["api_key_env"] = api_key_env
    if wire_api:
        cfg["wire_api"] = wire_api
    if reasoning_effort:
        cfg["reasoning_effort"] = reasoning_effort
    if max_items:
        try:
            cfg["max_items"] = max(1, int(max_items))
        except Exception:
            pass
    if max_chars:
        try:
            cfg["max_chars_per_item"] = max(200, int(max_chars))
        except Exception:
            pass
    if timeout_seconds:
        try:
            cfg["timeout_seconds"] = max(5, int(timeout_seconds))
        except Exception:
            pass
    if retry_times:
        try:
            cfg["retry_times"] = max(0, int(retry_times))
        except Exception:
            pass
    if temperature:
        try:
            val = float(temperature)
            cfg["temperature"] = min(1.5, max(0.0, val))
        except Exception:
            pass
    return cfg


def _item_id(item: dict[str, Any]) -> str:
    key = _safe_text(item.get("canonical_url") or item.get("url"))
    if key:
        return key
    title = _safe_text(item.get("title"))
    date = _safe_text(item.get("source_date"))
    return f"{title}|{date}"


def _latest_data_file() -> Path | None:
    data_dir = _data_dir()
    if not data_dir.exists():
        return None
    files = sorted(data_dir.glob("game_industry_data_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0] if files else None


def _load_items(path: Path) -> list[dict[str, Any]]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(payload, list):
        return []
    return [row for row in payload if isinstance(row, dict)]


def _build_item_prompt(item: dict[str, Any], max_chars: int) -> str:
    title = _safe_text(item.get("title"), 300)
    summary = _safe_text(item.get("summary"), max_chars)
    if not summary:
        summary = _safe_text(item.get("description"), max_chars)
    platform = _safe_text(item.get("platform"), 100)
    source_date = _safe_text(item.get("source_date"), 30)
    url = _safe_text(item.get("canonical_url") or item.get("url"), 800)
    tags = item.get("final_tags") or item.get("auto_tags") or item.get("tags") or []
    if isinstance(tags, list):
        tags_text = ", ".join(_safe_text(tag, 60) for tag in tags if str(tag).strip())
    else:
        tags_text = ""
    return (
        f"标题: {title}\n"
        f"日期: {source_date}\n"
        f"来源: {platform}\n"
        f"标签: {tags_text}\n"
        f"摘要: {summary}\n"
        f"原文: {url}"
    )


def _system_prompt(template_name: str) -> str:
    if template_name != "insight_v1":
        template_name = "insight_v1"
    return (
        "你是游戏行业资讯解读助手。"
        "请严格输出 JSON 对象，不要输出 markdown。"
        "JSON 字段固定为: summary_brief, trend, risk, opportunity, impact, cause, action, confidence。"
        "其中 confidence 取值 0-1。所有内容用中文，保持克制和事实导向。"
    )


def _extract_json_text(text: str) -> str:
    raw = text.strip()
    if not raw:
        return "{}"
    fenced = re.search(r"```(?:json)?\s*(\{[\s\S]*\})\s*```", raw, re.IGNORECASE)
    if fenced:
        return fenced.group(1).strip()
    start = raw.find("{")
    end = raw.rfind("}")
    if start >= 0 and end > start:
        return raw[start : end + 1]
    return "{}"


def _normalize_insight(payload: dict[str, Any]) -> dict[str, Any]:
    def _val(key: str, limit: int) -> str:
        return _safe_text(payload.get(key, ""), limit)

    confidence_raw = payload.get("confidence", 0.5)
    try:
        confidence = float(confidence_raw)
    except Exception:
        confidence = 0.5
    confidence = max(0.0, min(1.0, confidence))

    return {
        "summary_brief": _val("summary_brief", 240),
        "trend": _val("trend", 220),
        "risk": _val("risk", 220),
        "opportunity": _val("opportunity", 220),
        "impact": _val("impact", 220),
        "cause": _val("cause", 220),
        "action": _val("action", 220),
        "confidence": round(confidence, 3),
    }


def _api_key(provider_cfg: dict[str, Any], override_key: str | None = None) -> str:
    _ensure_env_loaded()
    if override_key:
        return override_key.strip()
    env_name = _safe_text(provider_cfg.get("api_key_env"), 120)
    if not env_name:
        return ""
    return _safe_text(os.getenv(env_name), 500)


def _chat_completion(provider_cfg: dict[str, Any], messages: list[dict[str, str]], override_key: str | None = None) -> tuple[bool, str]:
    cfg = _provider_cfg_with_env_overrides(provider_cfg)
    base_url = _safe_text(cfg.get("base_url"), 400).rstrip("/")
    model = _safe_text(cfg.get("model"), 120)
    api_key = _api_key(cfg, override_key)
    missing: list[str] = []
    if not base_url:
        missing.append("base_url")
    if not model:
        missing.append("model")
    if not api_key:
        env_name = _safe_text(cfg.get("api_key_env"), 120) or "OPENAI_API_KEY"
        missing.append(f"api_key:{env_name}")
    if missing:
        return False, "missing_" + "_".join(missing)

    timeout_seconds = int(cfg.get("timeout_seconds", 30) or 30)
    retry_times = int(cfg.get("retry_times", 2) or 2)
    temperature = float(cfg.get("temperature", 0.2) or 0.2)
    wire_api = _safe_text(cfg.get("wire_api"), 40).lower() or "chat_completions"
    path_default = "/responses" if wire_api == "responses" else "/chat/completions"
    path = _safe_text(os.getenv("GAME_INFO_AI_CHAT_PATH"), 120) or path_default
    if not path.startswith("/"):
        path = "/" + path
    url = f"{base_url}{path}"
    auth_header = _safe_text(os.getenv("GAME_INFO_AI_AUTH_HEADER"), 120) or "Authorization"
    auth_prefix = _safe_text(os.getenv("GAME_INFO_AI_AUTH_PREFIX"), 50) or "Bearer"
    auth_value = f"{auth_prefix} {api_key}".strip() if auth_prefix else api_key
    if wire_api == "responses":
        input_rows: list[dict[str, Any]] = []
        for msg in messages:
            role = _safe_text(msg.get("role"), 20) or "user"
            content = _safe_text(msg.get("content"), 8000)
            input_rows.append(
                {
                    "role": role,
                    "content": [{"type": "input_text", "text": content}],
                }
            )
        body = {
            "model": model,
            "input": input_rows,
            "temperature": temperature,
            "store": not bool(cfg.get("disable_response_storage", False)),
        }
        reasoning_effort = _safe_text(cfg.get("reasoning_effort"), 20).lower()
        if reasoning_effort in {"low", "medium", "high"}:
            body["reasoning"] = {"effort": reasoning_effort}
    else:
        body = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
        }

    for attempt in range(retry_times + 1):
        try:
            req = urlrequest.Request(
                url=url,
                data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    auth_header: auth_value,
                },
                method="POST",
            )
            with urlrequest.urlopen(req, timeout=timeout_seconds) as resp:
                raw = resp.read().decode("utf-8", errors="ignore")
            payload = json.loads(raw)
            content_text = _extract_model_text(payload, wire_api)
            if not content_text:
                return False, "empty_content"
            return True, content_text
        except urlerror.HTTPError as exc:
            reason = f"http_{exc.code}"
            try:
                err_body = exc.read().decode("utf-8", errors="ignore")
                err_body = _safe_text(err_body, 240)
                if err_body:
                    reason = f"{reason}:{err_body}"
            except Exception:
                pass
            if attempt >= retry_times:
                return False, reason
            time.sleep(1 + attempt)
        except Exception as exc:
            reason = f"request_error:{exc}"
            if attempt >= retry_times:
                return False, reason
            time.sleep(1 + attempt)
    return False, "unknown_error"


def _extract_model_text(payload: dict[str, Any], wire_api: str) -> str:
    if wire_api == "responses":
        output_text = _safe_text(payload.get("output_text"), 12000)
        if output_text:
            return output_text
        output = payload.get("output")
        if isinstance(output, list):
            texts: list[str] = []
            for row in output:
                if not isinstance(row, dict):
                    continue
                content = row.get("content")
                if isinstance(content, list):
                    for part in content:
                        if not isinstance(part, dict):
                            continue
                        text = _safe_text(part.get("text"), 8000)
                        if text:
                            texts.append(text)
                elif isinstance(content, str):
                    text = _safe_text(content, 8000)
                    if text:
                        texts.append(text)
            if texts:
                return "\n".join(texts)
        return ""

    choices = payload.get("choices", [])
    if not isinstance(choices, list) or not choices:
        return ""
    message = choices[0].get("message", {}) if isinstance(choices[0], dict) else {}
    content = message.get("content", "") if isinstance(message, dict) else ""
    return _safe_text(content, 12000)


def enrich_items(
    items: list[dict[str, Any]],
    provider_cfg: dict[str, Any],
    prompt_template: str = "insight_v1",
    override_key: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    effective_cfg = _provider_cfg_with_env_overrides(provider_cfg)
    max_items = int(effective_cfg.get("max_items", 25) or 25)
    max_chars = int(effective_cfg.get("max_chars_per_item", 1200) or 1200)
    targets = items[: max(0, max_items)]

    enriched_rows: list[dict[str, Any]] = []
    success_count = 0
    failed_count = 0
    errors: list[dict[str, Any]] = []

    total_targets = len(targets)
    for index, item in enumerate(targets, start=1):
        title = _safe_text(item.get("title"), 120)
        ai_progress_service.update_progress(
            {
                "running": True,
                "phase": "running",
                "percent": max(1, min(99, int(((index - 1) * 100) / max(1, total_targets)))),
                "message": f"AI 解读中 {index}/{total_targets}",
                "current_item": title,
                "processed_count": index - 1,
                "total_targets": total_targets,
                "success_count": success_count,
                "failed_count": failed_count,
            }
        )
        system = _system_prompt(prompt_template)
        user_text = _build_item_prompt(item, max_chars=max_chars)
        ok, content = _chat_completion(
            provider_cfg=effective_cfg,
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user_text}],
            override_key=override_key,
        )
        row = {"item_id": _item_id(item)}
        if not ok:
            failed_count += 1
            row["error"] = content
            errors.append({"item_id": row["item_id"], "error": content})
            enriched_rows.append(row)
            ai_progress_service.update_progress(
                {
                    "running": True,
                    "phase": "running",
                    "percent": max(1, min(99, int((index * 100) / max(1, total_targets)))),
                    "message": f"AI 解读中 {index}/{total_targets}",
                    "current_item": title,
                    "processed_count": index,
                    "total_targets": total_targets,
                    "success_count": success_count,
                    "failed_count": failed_count,
                }
            )
            continue

        try:
            parsed = json.loads(_extract_json_text(content))
            if not isinstance(parsed, dict):
                raise ValueError("parsed_not_object")
            insight = _normalize_insight(parsed)
            insight["generated_at"] = datetime.now().isoformat()
            insight["model"] = _safe_text(effective_cfg.get("model"), 120)
            row["ai_insight"] = insight
            success_count += 1
        except Exception as exc:
            failed_count += 1
            row["error"] = f"parse_error:{exc}"
            errors.append({"item_id": row["item_id"], "error": row["error"]})
        enriched_rows.append(row)
        ai_progress_service.update_progress(
            {
                "running": True,
                "phase": "running",
                "percent": max(1, min(99, int((index * 100) / max(1, total_targets)))),
                "message": f"AI 解读中 {index}/{total_targets}",
                "current_item": title,
                "processed_count": index,
                "total_targets": total_targets,
                "success_count": success_count,
                "failed_count": failed_count,
            }
        )

    metrics = {
        "total_targets": len(targets),
        "success_count": success_count,
        "failed_count": failed_count,
        "errors": errors[:20],
    }
    return enriched_rows, metrics


def _write_json(prefix: str, payload: dict[str, Any]) -> Path:
    data_dir = _data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    path = data_dir / f"{prefix}_{ts}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def run_ai_enrich_latest(provider_name: str | None = None, override_key: str | None = None, force: bool = False) -> dict[str, Any]:
    cfg = ai_config_service.load_config()
    if not bool(cfg.get("enabled", False)) and not force:
        ai_progress_service.save_progress(
            {
                "running": False,
                "phase": "disabled",
                "percent": 0,
                "message": "AI 解读已在配置中关闭。",
                "finished_at": datetime.now().isoformat(),
            }
        )
        return {"ok": True, "code": "disabled", "message": "AI is disabled by config."}

    provider_key, provider_cfg = ai_config_service.get_provider(cfg, provider_name)
    if not provider_cfg:
        ai_progress_service.save_progress(
            {
                "running": False,
                "phase": "failed",
                "percent": 0,
                "message": "AI provider not found.",
                "finished_at": datetime.now().isoformat(),
            }
        )
        return {"ok": False, "code": "provider_not_found", "message": "AI provider not found."}
    if not bool(provider_cfg.get("enabled", True)) and not force:
        ai_progress_service.save_progress(
            {
                "running": False,
                "phase": "disabled",
                "percent": 0,
                "message": "当前 AI Provider 已禁用。",
                "finished_at": datetime.now().isoformat(),
            }
        )
        return {"ok": True, "code": "provider_disabled", "message": "AI provider is disabled."}

    data_file = _latest_data_file()
    if not data_file:
        ai_progress_service.save_progress(
            {
                "running": False,
                "phase": "failed",
                "percent": 0,
                "message": "没有可用的最新采集数据。",
                "finished_at": datetime.now().isoformat(),
            }
        )
        return {"ok": False, "code": "data_not_found", "message": "No latest data file."}
    items = _load_items(data_file)
    if not items:
        ai_progress_service.save_progress(
            {
                "running": False,
                "phase": "failed",
                "percent": 0,
                "message": "最新数据文件为空。",
                "finished_at": datetime.now().isoformat(),
            }
        )
        return {"ok": False, "code": "empty_data", "message": "Latest data file has no items."}

    started_at = datetime.now().isoformat()
    prompt_template = _safe_text(cfg.get("prompt_template"), 80) or "insight_v1"
    effective_cfg = _provider_cfg_with_env_overrides(provider_cfg)
    total_targets = min(len(items), int(effective_cfg.get("max_items", 25) or 25))
    ai_progress_service.save_progress(
        {
            "running": True,
            "phase": "starting",
            "percent": 0,
            "message": "AI 解读任务已启动。",
            "provider": provider_key,
            "model": _safe_text(effective_cfg.get("model"), 120),
            "source_data_file": data_file.name,
            "started_at": started_at,
            "processed_count": 0,
            "total_targets": total_targets,
            "success_count": 0,
            "failed_count": 0,
            "current_item": "",
        }
    )
    rows, metrics = enrich_items(items, provider_cfg, prompt_template=prompt_template, override_key=override_key)

    sidecar_payload = {
        "generated_at": datetime.now().isoformat(),
        "source_data_file": data_file.name,
        "provider": provider_key,
        "model": _safe_text(provider_cfg.get("model"), 120),
        "prompt_template": prompt_template,
        "total_items": len(items),
        "total_targets": metrics.get("total_targets", 0),
        "success_count": metrics.get("success_count", 0),
        "failed_count": metrics.get("failed_count", 0),
        "items": rows,
    }
    sidecar_path = _write_json("game_industry_ai", sidecar_payload)

    report_payload = {
        "started_at": started_at,
        "finished_at": datetime.now().isoformat(),
        "provider": provider_key,
        "model": _safe_text(provider_cfg.get("model"), 120),
        "source_data_file": data_file.name,
        "total_items": len(items),
        "total_targets": metrics.get("total_targets", 0),
        "success_count": metrics.get("success_count", 0),
        "failed_count": metrics.get("failed_count", 0),
        "errors": metrics.get("errors", []),
        "sidecar_file": sidecar_path.name,
    }
    report_path = _write_json("ai_report", report_payload)
    ok = int(metrics.get("success_count", 0)) > 0
    ai_progress_service.save_progress(
        {
            "running": False,
            "phase": "done" if ok else "failed",
            "percent": 100 if ok else 0,
            "message": "AI 解读完成。" if ok else "AI 解读未产生有效结果。",
            "provider": provider_key,
            "model": _safe_text(effective_cfg.get("model"), 120),
            "source_data_file": data_file.name,
            "started_at": started_at,
            "finished_at": datetime.now().isoformat(),
            "processed_count": int(metrics.get("total_targets", 0)),
            "total_targets": int(metrics.get("total_targets", 0)),
            "success_count": int(metrics.get("success_count", 0)),
            "failed_count": int(metrics.get("failed_count", 0)),
            "current_item": "",
            "report_file": report_path.name,
            "sidecar_file": sidecar_path.name,
        }
    )
    return {
        "ok": ok,
        "code": "ok" if ok else "all_failed",
        "message": "AI enrich completed.",
        "sidecar_path": str(sidecar_path),
        "report_path": str(report_path),
        "success_count": metrics.get("success_count", 0),
        "failed_count": metrics.get("failed_count", 0),
    }


def latest_ai_sidecar_for_data(data_file_name: str | None) -> dict[str, Any] | None:
    data_dir = _data_dir()
    if not data_dir.exists():
        return None
    files = sorted(data_dir.glob("game_industry_ai_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    fallback: dict[str, Any] | None = None
    for path in files:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(payload, dict):
            continue
        if fallback is None:
            fallback = payload
        if data_file_name and _safe_text(payload.get("source_data_file")) == data_file_name:
            return payload
    return fallback if not data_file_name else None


def merge_ai_into_items(items: list[dict[str, Any]], ai_payload: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not ai_payload or not isinstance(ai_payload, dict):
        return items
    ai_items = ai_payload.get("items", [])
    if not isinstance(ai_items, list):
        return items
    ai_map: dict[str, dict[str, Any]] = {}
    for row in ai_items:
        if not isinstance(row, dict):
            continue
        key = _safe_text(row.get("item_id"), 1000)
        insight = row.get("ai_insight")
        if key and isinstance(insight, dict):
            ai_map[key] = insight
    if not ai_map:
        return items

    merged: list[dict[str, Any]] = []
    for item in items:
        row = dict(item)
        key = _item_id(row)
        insight = ai_map.get(key)
        if insight:
            row["ai_insight"] = insight
        merged.append(row)
    return merged


def merge_latest_ai(items: list[dict[str, Any]], data_file_name: str | None) -> list[dict[str, Any]]:
    payload = latest_ai_sidecar_for_data(data_file_name)
    return merge_ai_into_items(items, payload)


def test_provider_connectivity(provider_name: str | None = None, override_key: str | None = None) -> tuple[bool, str, dict[str, Any]]:
    cfg = ai_config_service.load_config()
    provider_key, provider_cfg = ai_config_service.get_provider(cfg, provider_name)
    if not provider_cfg:
        return False, "provider_not_found", {}
    ok, content = _chat_completion(
        provider_cfg=provider_cfg,
        messages=[
            {"role": "system", "content": "You are a connectivity test assistant."},
            {"role": "user", "content": "Reply with: ok"},
        ],
        override_key=override_key,
    )
    if ok:
        return True, "ok", {"provider": provider_key, "preview": _safe_text(content, 120)}
    return False, content, {"provider": provider_key}
