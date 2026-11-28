"""Structured blocks in K's answers.

K writes a fenced block tagged ``k-block`` holding one JSON object with a
``type`` (table, list, chart, image, link, weather, messages). The screen draws
them; the plain text stays readable without them.
"""

from __future__ import annotations

import json
import re

_FENCE = re.compile(r"```k-block[ \t]*\n(.*?)```", re.S)
TYPES = {"table", "list", "chart", "image", "link", "weather", "messages", "map"}


def extract(text: str) -> tuple[str, list[dict]]:
    """Return (text without block fences, parsed blocks). Bad JSON is dropped."""
    blocks: list[dict] = []

    def _take(m: re.Match) -> str:
        try:
            obj = json.loads(m.group(1))
        except ValueError:
            return ""
        if isinstance(obj, dict) and obj.get("type") in TYPES:
            blocks.append(obj)
        return ""

    clean = _FENCE.sub(_take, text)
    return re.sub(r"\n{3,}", "\n\n", clean).strip(), blocks
