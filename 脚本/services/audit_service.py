from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any


def _base_dir() -> Path:
    return Path(__file__).resolve().parents[2]


def _log_path() -> Path:
    today = datetime.now().strftime("%Y%m%d")
    return _base_dir() / "原始数据" / f"audit_log_{today}.jsonl"


def write_event(action: str, status: str, detail: dict[str, Any] | None = None) -> None:
    payload = {
        "time": datetime.now().isoformat(),
        "action": action,
        "status": status,
        "detail": detail or {},
    }
    path = _log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
