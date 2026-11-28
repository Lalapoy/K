"""Event log shared by the listener and the screen server (JSON lines)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from openjarvis.k import state

MAX_BYTES = 2_000_000
_last_state = ""


def log_path() -> Path:
    return state.k_dir() / "screen" / "events.jsonl"


def emit(kind: str, **data: Any) -> None:
    """Append one event. Kinds: state, user, answer, notice.

    Never raises: the screen is optional and must not break the listener.
    """
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size > MAX_BYTES:
            keep = path.read_text(encoding="utf-8").splitlines()[-200:]
            path.write_text("\n".join(keep) + "\n", encoding="utf-8")
        entry = {"ts": time.time(), "kind": kind, **data}
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
    except Exception:
        pass


def state_event(name: str) -> None:
    """Emit orb state (idle, listening, thinking, speaking), skipping repeats."""
    global _last_state
    if name != _last_state:
        _last_state = name
        emit("state", state=name)


def read_since(offset: int) -> tuple[list[dict], int]:
    """Events appended after byte ``offset``; returns (events, new_offset)."""
    path = log_path()
    try:
        size = path.stat().st_size
        if offset > size:  # file was trimmed
            offset = 0
        with path.open("rb") as fh:
            fh.seek(offset)
            raw = fh.read()
    except OSError:
        return [], offset
    end = raw.rfind(b"\n") + 1
    out = []
    for line in raw[:end].splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out, offset + end


def recent(n: int = 60) -> list[dict]:
    try:
        lines = log_path().read_text(encoding="utf-8").splitlines()[-n * 3:]
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out[-n:]
