from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class AIConfigResult:
    ok: bool
    code: str
    message: str
    data: dict[str, Any] | None = None


def _base_dir() -> Path:
    return Path(__file__).resolve().parents[2]


def config_path() -> Path:
    return _base_dir() / "配置文件" / "ai_provider_config.json"


def _default_config() -> dict[str, Any]:
    return {
        "version": 1,
        "enabled": True,
        "default_provider": "openai_compatible",
        "prompt_template": "insight_v1",
        "providers": {
            "openai_compatible": {
                "enabled": True,
                "base_url": "https://code.ppchat.vip/v1",
                "model": "gpt-5.3-codex",
                "wire_api": "responses",
                "reasoning_effort": "high",
                "disable_response_storage": True,
                "api_key_env": "OPENAI_API_KEY",
                "timeout_seconds": 30,
                "retry_times": 2,
                "max_items": 25,
                "max_chars_per_item": 1200,
                "temperature": 0.2,
            }
        },
    }


def _ensure_schema(payload: dict[str, Any]) -> dict[str, Any]:
    defaults = _default_config()
    result = dict(defaults)
    result.update(payload if isinstance(payload, dict) else {})

    if not isinstance(result.get("providers"), dict):
        result["providers"] = {}

    merged_providers: dict[str, Any] = {}
    for name, value in defaults["providers"].items():
        merged_providers[name] = dict(value)
    for name, value in result["providers"].items():
        if not isinstance(name, str) or not isinstance(value, dict):
            continue
        base = merged_providers.get(name, {})
        base = dict(base) if isinstance(base, dict) else {}
        base.update(value)
        merged_providers[name] = base
    result["providers"] = merged_providers

    if not isinstance(result.get("enabled"), bool):
        result["enabled"] = bool(result.get("enabled"))
    if not isinstance(result.get("default_provider"), str) or not result.get("default_provider"):
        result["default_provider"] = defaults["default_provider"]
    if not isinstance(result.get("prompt_template"), str) or not result.get("prompt_template"):
        result["prompt_template"] = defaults["prompt_template"]
    if result["default_provider"] not in result["providers"]:
        names = list(result["providers"].keys())
        result["default_provider"] = names[0] if names else defaults["default_provider"]
    return result


def load_config(path: Path | None = None) -> dict[str, Any]:
    target = path or config_path()
    if not target.exists():
        return _default_config()
    try:
        payload = json.loads(target.read_text(encoding="utf-8-sig"))
    except Exception:
        return _default_config()
    if not isinstance(payload, dict):
        return _default_config()
    return _ensure_schema(payload)


def save_config(payload: dict[str, Any], path: Path | None = None) -> AIConfigResult:
    target = path or config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    normalized = _ensure_schema(payload)
    target.write_text(json.dumps(normalized, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return AIConfigResult(True, "saved", "AI config saved.", {"path": str(target)})


def get_provider(payload: dict[str, Any], provider_name: str | None = None) -> tuple[str, dict[str, Any] | None]:
    providers = payload.get("providers", {})
    if not isinstance(providers, dict) or not providers:
        return "", None
    name = (provider_name or payload.get("default_provider") or "").strip()
    if name and isinstance(providers.get(name), dict):
        return name, providers[name]
    first_name = next(iter(providers.keys()))
    item = providers.get(first_name)
    return (first_name, item if isinstance(item, dict) else None)


def list_provider_names(payload: dict[str, Any] | None = None) -> list[str]:
    cfg = payload or load_config()
    providers = cfg.get("providers", {})
    if not isinstance(providers, dict):
        return []
    return [k for k, v in providers.items() if isinstance(k, str) and isinstance(v, dict)]
