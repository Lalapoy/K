"""Wake-phrase matching on transcribed speech ("Hey K, what's the weather?").

Hands-free mode transcribes each utterance it hears and checks whether it
starts with a wake phrase. Doing this on the transcript keeps everything local
(the same faster-whisper model already used for commands) and lets the
assistant be renamed with one config value, at the cost of transcribing every
utterance the mic picks up.

Speech-to-text spells short names inconsistently ("Hey K", "Hey, Kay.",
"Okay K"), so each word of a wake phrase also matches a few sound-alikes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Optional

# Words that sound like the wake-phrase word on the left, as Whisper tends to
# spell them. Keys are lowercase.
_SOUNDS_LIKE: dict[str, frozenset[str]] = {
    "k": frozenset({"k", "kay", "kaye", "cay", "khay", "que"}),
    "hey": frozenset({"hey", "hay", "hi", "hei", "heh", "eh", "a"}),
    "hi": frozenset({"hi", "hey", "hay", "hei"}),
    "okay": frozenset({"okay", "ok"}),
    "ok": frozenset({"okay", "ok"}),
    "hello": frozenset({"hello", "hallo", "hullo", "hiya"}),
    "yo": frozenset({"yo", "yeah"}),
    "morning": frozenset({"morning", "mornin"}),
    "evening": frozenset({"evening", "evenin"}),
    "jarvis": frozenset({"jarvis", "jervis", "travis", "javis"}),
}

# Lead-ins Whisper sometimes keeps before the wake phrase.
_FILLERS = frozenset({"um", "uh", "erm", "oh", "so", "and", "well", "yo"})

# How many non-filler words may come before the wake phrase and still count.
# Tolerates one stray word from speech-to-text ("Uh, so, yeah hey K") while
# keeping "I told her hey K is great" from triggering.
_MAX_LEADING_WORDS = 1

_WORD = re.compile(r"[a-z0-9]+(?:'[a-z0-9]+)*")
_LEADING_JUNK = re.compile(r"^[\s,.;:!?\-–—…]+")


@dataclass(frozen=True)
class WakeMatch:
    """A wake phrase found at the start of a transcript."""

    phrase: str
    command: str  # what followed the wake phrase, "" if nothing


def parse_wake_phrases(value: str | Iterable[str]) -> list[list[str]]:
    """Turn ``"Hey K, Okay K"`` (or a list) into word lists, longest first."""
    items = value.split(",") if isinstance(value, str) else list(value)
    phrases = []
    for item in items:
        words = _WORD.findall(item.lower())
        if words and words not in phrases:
            phrases.append(words)
    return sorted(phrases, key=len, reverse=True)


def _same_word(heard: str, expected: str) -> bool:
    if heard == expected:
        return True
    return heard in _SOUNDS_LIKE.get(expected, ())


_AFTER_BARE_NAME = re.compile(r"\s*(?:[,.!?…:;]|$)")


def _bare_name_ok(text: str, window: list, start: int) -> bool:
    """A one-word wake phrase ("K") must open the utterance and be followed by
    a pause, so "Kay said hi" or "okay" mid-sentence never wakes K."""
    if start != 0 or not window:
        return False
    return bool(_AFTER_BARE_NAME.match(text, window[-1].end()))


def match_wake_phrase(
    transcript: str, phrases: str | Iterable[str]
) -> Optional[WakeMatch]:
    """Return the wake phrase at the start of ``transcript``, or None.

    The command is the original text after the phrase, with leading
    punctuation removed, so "Hey K, text Mum I'm late." gives
    "text Mum I'm late.".
    """
    parsed = parse_wake_phrases(phrases)
    if not parsed or not transcript:
        return None
    lowered = transcript.lower()
    words = list(_WORD.finditer(lowered))

    leading = 0
    for start in range(len(words)):
        if leading > _MAX_LEADING_WORDS:
            break
        # Among phrases that match here, prefer the longest, then the one with
        # the most exact spellings, so "Hi, Kay" is "hi k" rather than the
        # sound-alike "hey k" (the reply to a greeting depends on which).
        best = None
        for phrase in parsed:
            window = words[start : start + len(phrase)]
            if len(phrase) == 1 and not _bare_name_ok(lowered, window, start):
                continue
            if len(window) == len(phrase) and all(
                _same_word(m.group(), w) for m, w in zip(window, phrase)
            ):
                exact = sum(m.group() == w for m, w in zip(window, phrase))
                score = (len(phrase), exact)
                if best is None or score > best[0]:
                    best = (score, phrase, window)
        if best is not None:
            _, phrase, window = best
            rest = transcript[window[-1].end() :]
            command = _LEADING_JUNK.sub("", rest).strip()
            return WakeMatch(phrase=" ".join(phrase), command=command)
        if words[start].group() not in _FILLERS:
            leading += 1
    return None


def is_meaningful_command(text: str) -> bool:
    """True when ``text`` has at least one real word (not just "." or "uh")."""
    return any(w not in _FILLERS for w in _WORD.findall(text.lower()))


__all__ = [
    "WakeMatch",
    "is_meaningful_command",
    "match_wake_phrase",
    "parse_wake_phrases",
]
