"""Instant answers K can give without asking the language model.

On a small Mac every model call costs seconds, so the commonest trivial
questions (time, date, day) are answered directly from the clock.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Callable, Optional

_TIME = re.compile(
    r"^(?:what(?:'s| is) the time|what time is it|(?:tell me )?the time)"
    r"(?: (?:now|right now|please))*[?.!]*$"
)
_DATE = re.compile(
    r"^(?:what(?:'s| is) (?:the date|today's date|the date today)|"
    r"what day is it(?: today)?|what(?:'s| is) today)(?: please)?[?.!]*$"
)


def _clean(text: str) -> str:
    text = text.lower().strip()
    text = re.sub(r"^(?:k|kay)[,.]?\s+", "", text)
    text = re.sub(r"^(?:please|can you tell me|could you tell me)\s+", "", text)
    return re.sub(r"\s+", " ", text)


def _hour_minute(now: datetime) -> str:
    hour = now.hour % 12 or 12
    suffix = "AM" if now.hour < 12 else "PM"
    return f"{hour}:{now.minute:02d} {suffix}"


def quick_answer(
    text: str, now: Callable[[], datetime] = datetime.now
) -> Optional[str]:
    """Return a spoken answer for a trivial question, or None for the model."""
    cleaned = _clean(text)
    if _TIME.match(cleaned):
        return f"It's {_hour_minute(now())}."
    if _DATE.match(cleaned):
        current = now()
        return f"It's {current:%A}, {current.day} {current:%B}."
    return None


_GREETING_WORDS = frozenset({"hi", "hello", "yo", "morning", "good"})


def _part_of_day(hour: int) -> str:
    if 5 <= hour < 12:
        return "morning"
    if 12 <= hour < 18:
        return "afternoon"
    return "evening"


def greeting_reply(
    phrase: str, now: Callable[[], datetime] = datetime.now
) -> Optional[str]:
    """K's reply when a wake phrase is a greeting said on its own.

    ``phrase`` is the matched wake phrase ("good morning k"). Returns None for
    plain wake phrases such as "hey k", which get the usual acknowledgement.
    """
    words = phrase.lower().split()
    if not words or words[0] not in _GREETING_WORDS:
        return None
    actual = _part_of_day(now().hour)
    said = next((w for w in words if w in {"morning", "afternoon", "evening"}), "")
    if said and said != actual:
        return f"Good {actual}, sir, though I admire the optimism. What can I do?"
    if said or words[0] == "good":
        return f"Good {actual}, sir. What can I do for you?"
    return "Hello, sir. What can I do for you?"


__all__ = ["greeting_reply", "quick_answer"]
