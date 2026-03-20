from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any


def _base_dir() -> Path:
    return Path(__file__).resolve().parents[2]


def progress_path() -> Path:
    return _base_dir() / "原始数据" / ".crawl_progress.json"


def load_progress() -> dict[str, Any] | None:
    path = progress_path()
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    return payload


def save_progress(payload: dict[str, Any]) -> None:
    path = progress_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    data = dict(payload)
    data["updated_at"] = datetime.now().isoformat()
    text = json.dumps(data, ensure_ascii=False, indent=2)

    # Windows occasionally keeps a transient file lock on the target; retry replace.
    for i in range(10):
        tmp_path = path.with_name(f"{path.name}.{os.getpid()}.{i}.tmp")
        try:
            tmp_path.write_text(text, encoding="utf-8")
            os.replace(tmp_path, path)
            return
        except PermissionError:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except Exception:
                pass
            time.sleep(0.05 * (i + 1))
        except OSError as exc:
            winerror = getattr(exc, "winerror", None)
            if winerror == 32:
                try:
                    if tmp_path.exists():
                        tmp_path.unlink()
                except Exception:
                    pass
                time.sleep(0.05 * (i + 1))
                continue
            raise

    # Fallback write if atomic replace keeps failing.
    path.write_text(text, encoding="utf-8")


def update_progress(patch: dict[str, Any]) -> dict[str, Any]:
    current = load_progress() or {}
    current.update(patch)
    save_progress(current)
    return current
