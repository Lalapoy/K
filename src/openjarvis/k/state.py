"""K's small persistent state (``~/.openjarvis/k/state.json``).

Holds things like the last version K announced, the owner's WhatsApp id and
saved e-mail addresses. Never holds passwords (those live in the 0600
credential files the connectors already use).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def k_dir() -> Path:
    from openjarvis.core.config import DEFAULT_CONFIG_DIR

    return Path(os.environ.get("K_HOME") or DEFAULT_CONFIG_DIR) / "k"


def _path() -> Path:
    return k_dir() / "state.json"


def load() -> dict[str, Any]:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save(data: dict[str, Any]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(path)


def get(key: str, default: Any = None) -> Any:
    return load().get(key, default)


def put(key: str, value: Any) -> None:
    data = load()
    data[key] = value
    save(data)


__all__ = ["get", "k_dir", "load", "put", "save"]
