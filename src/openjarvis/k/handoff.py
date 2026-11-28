"""Glue between the chat loop and the Claude router (speaks the hand-off)."""

from __future__ import annotations

import logging
from typing import Any, Optional, Sequence

from openjarvis.k import router

logger = logging.getLogger(__name__)

_ORDER = [router.HAIKU, router.SONNET, router.OPUS]


def _cap(tier: str, max_model: str) -> str:
    """Never go above the model Owen allowed."""
    limit = max_model if max_model in _ORDER else router.OPUS
    return _ORDER[min(_ORDER.index(tier), _ORDER.index(limit))]


def _context(history: Sequence[Any]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for msg in history:
        role = getattr(msg.role, "value", msg.role)
        if role in ("user", "assistant"):
            out.append(("Owen" if role == "user" else "K", str(msg.content)))
    return out


def _say_handoff(tier: str, console: Any, session: Any, ack: Any, quiet: bool = False) -> None:
    if quiet:  # Claude is K's whole brain; don't announce every quick answer
        return
    line = router.HANDOFF_LINES[tier]
    console.print(f"[dim]{line}[/dim]")
    if session is None:
        return
    if ack is not None:  # the generic "one moment" is already playing
        ack.join(timeout=10)
    from openjarvis.cli._voice_chat import speak

    speak(line, console, session)


def _run(question, tier, history, kcfg, console, session, ack, stream=False):
    brain_all = getattr(kcfg, "claude_brain", "hybrid") == "all"
    _say_handoff(tier, console, session, ack, quiet=brain_all and tier == router.HAIKU)
    path = getattr(kcfg, "claude_path", "")
    if stream and session is not None:
        from openjarvis.cli._voice_chat import speak

        pending = [ack]

        def on_sentence(sentence: str) -> None:
            if pending[0] is not None:  # let the "one moment" finish first
                pending[0].join(timeout=10)
                pending[0] = None
            speak(sentence, console, session)

        return router.stream_claude(
            question, tier, on_sentence, _context(history), claude_path=path
        )
    with console.status("[dim]Asking Claude...[/dim]"):
        result = router.ask_claude(question, tier, _context(history), claude_path=path)
    if ack is not None:
        ack.join(timeout=10)
    return result


def route_and_ask(
    user_input: str,
    model_input: str,
    history: Sequence[Any],
    kcfg: Any,
    console: Any,
    session: Any,
    ack: Any,
):
    """Return (route, ClaudeResult | None, problem).

    ``problem`` is non-empty when Claude was wanted but unavailable, so the
    caller can say so honestly before giving the local answer.
    """
    route = router.classify(user_input, getattr(kcfg, "claude_brain", "hybrid"))
    if route.tier == router.LOCAL:
        return route, None, ""
    tier = _cap(route.tier, getattr(kcfg, "claude_max_model", "opus"))
    try:
        result = _run(model_input, tier, history, kcfg, console, session, ack, stream=True)
    except Exception:
        logger.debug("K claude hand-off failed", exc_info=True)
        return route, None, "error"
    if result.ok:
        return route, result, ""
    return route, None, result.problem


def escalate_unsure(
    user_input: str,
    local_answer: str,
    history: Sequence[Any],
    kcfg: Any,
    console: Any,
    session: Any,
):
    """Ask Claude after a hedging local answer; None keeps the local answer."""
    if not router.local_answer_unsure(user_input, local_answer):
        return None
    try:
        result = _run(user_input, router.HAIKU, history[:-1], kcfg, console, session, None)
    except Exception:
        logger.debug("K claude escalation failed", exc_info=True)
        return None
    return result if result.ok else None


__all__ = ["escalate_unsure", "route_and_ask"]


class NoLocalEngine:
    """Stand-in engine for ``claude_brain = "all"``: Claude answers everything.

    Lets the chat loop start when Ollama is off. Any attempt to generate
    locally fails loudly instead of quietly answering with a different brain.
    """

    engine_id = "none"

    def list_models(self):
        return ["claude"]

    def health(self) -> bool:
        return True

    def generate(self, *args, **kwargs):
        raise RuntimeError("No local model: K's brain is Claude (claude_brain = all).")

    def stream(self, *args, **kwargs):
        raise RuntimeError("No local model: K's brain is Claude (claude_brain = all).")

    def close(self) -> None:
        pass


__all__ += ["NoLocalEngine"]
