"""K's settings that differ from stock OpenJarvis, applied to config.toml once.

Written into the user's own config (rather than changing OpenJarvis defaults)
so they are visible and easy to change, and upstream behaviour is untouched.
"""

from __future__ import annotations

from pathlib import Path

import tomllib

_MEMORY_BLOCK = """
# Added by K: remember durable facts about you across sessions. Facts are
# extracted by the local model and stored on this machine only. Set
# enabled = false to turn this off.
[memory]
enabled = true
"""


def ensure_k_defaults(config_path: Path | None = None) -> list[str]:
    """Add K's defaults to config.toml where the user hasn't set them.

    Returns the names of the settings that were added.
    """
    if config_path is None:
        from openjarvis.core.config import DEFAULT_CONFIG_PATH

        config_path = DEFAULT_CONFIG_PATH
    path = Path(config_path).expanduser()
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    try:
        data = tomllib.loads(text) if text else {}
    except tomllib.TOMLDecodeError:
        return []  # never touch a file we can't parse
    added = []
    if "memory" not in data:
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(_MEMORY_BLOCK)
        added.append("memory.enabled")
    return added


__all__ = ["ensure_k_defaults"]
