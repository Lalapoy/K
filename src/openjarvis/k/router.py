"""Decide when K answers herself and when she asks Claude.

Order of routing (cheapest first):

1. instant rules (clock, messaging, map lookups) - handled before this module
2. local Llama 3.2 3B - chit-chat, greetings, opinions, short banter
3. Claude Haiku - factual questions, short explanations, quick drafts
4. Claude Sonnet - summaries, longer drafts, multi-part questions
5. Claude Opus - long research, documents, deep analysis (rare)

The decision is a fast local heuristic (no model call, no network), plus a
cheap check on the local answer: if Llama hedges or admits it doesn't know,
the question is escalated once. Claude runs through Claude Code on Owen's Mac
(`claude -p`), signed in with his Claude plan. K never uses a paid API key:
``ANTHROPIC_API_KEY`` is stripped from the child environment.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

from openjarvis.k import state

LOCAL = "local"
HAIKU = "haiku"
SONNET = "sonnet"
OPUS = "opus"

TIMEOUTS = {HAIKU: 45, SONNET: 75, OPUS: 150}

# After a usage limit or sign-in failure, stop trying Claude for a while so K
# doesn't make Owen wait on a call that will fail again.
_COOLDOWN_SECONDS = {"limit": 30 * 60, "auth": 10 * 60, "missing": 10 * 60}

HANDOFF_LINES = {
    HAIKU: "Let me ask my cleverer cousin, sir.",
    SONNET: "That one needs my cleverer cousin, sir. One moment.",
    OPUS: "That's a job for my cleverest cousin, sir. This may take a minute.",
}

_SYSTEM = (
    "You are K, Owen's witty, British, Jarvis-style assistant, speaking through "
    "a voice interface. Address Owen as 'sir' now and then, with bold, cheeky wit "
    "that never gets in the way of accuracy, and offer a useful next step when one "
    "fits. Owen lives in Bandung, Indonesia unless he says otherwise. Answer accurately. Format: first, a spoken answer of at "
    "most two plain sentences (no markdown, no lists, no links). If more detail "
    "would help, add a blank line and then the full answer in Markdown. Never "
    "mention being Claude or an AI model; you are K. If you are not sure of a "
    "fact, say so rather than guess. You have no tools and cannot browse; "
    "do not claim to have searched, sent or changed anything."
)

# ---------------------------------------------------------------- classify

_HEAVY = re.compile(
    r"\b(?:research|in[- ]depth|deep dive|thorough(?:ly)?|comprehensive|"
    r"white ?paper|literature review|business plan|study plan|"
    r"(?:write|draft|make|create|prepare|build)\b.{0,30}\b(?:report|essay|"
    r"document|presentation|slides|deck|proposal|article|plan|itinerary|"
    r"strategy|speech))\b",
    re.I,
)
_MEDIUM = re.compile(
    r"\b(?:summari[sz]e|summary|explain|translate|proofread|rewrite|rephrase|"
    r"draft|compose|reply to|compare|difference between|pros and cons|"
    r"how does|how do|how many|how much|why (?:is|are|do|does|did|can|would)|"
    r"what(?:'s| is| are| was| were) (?:the )?(?:capital|population|meaning|"
    r"definition|difference|cause|history|origin|formula)|"
    r"who (?:is|was|were|invented|discovered|wrote|won|founded|painted)|"
    r"when (?:is|was|did|does|will)|where (?:is|was|did)|which (?:is|was)|"
    r"calculate|convert|solve|equation|percent|recipe|"
    r"should i|recommend|advice|"
    r"(?:write|give|tell) me (?:a |an |some )?(?:email|message|poem|story|"
    r"caption|joke about|summary))\b",
    re.I,
)
_SONNET_HINT = re.compile(
    r"\b(?:summari[sz]e|translate|proofread|rewrite|draft|compose|compare|"
    r"pros and cons|email|essay|story|poem|solve|equation|step by step|"
    r"code|python|script|debug|legal|medical|tax|invest)\b",
    re.I,
)
_CHATTER = re.compile(
    r"^(?:hi|hello|hey|yo|thanks|thank you|cheers|ok|okay|yes|no|yeah|nope|"
    r"sure|cool|nice|great|good (?:morning|afternoon|evening|night)|bye|"
    r"goodbye|see you|how are you|how're you|what'?s up|who are you|"
    r"what'?s your name|tell me a joke|i'?m bored|"
    r"are you there|you there|never ?mind|stop|cancel|good job|well done)\b",
    re.I,
)


@dataclass(frozen=True)
class Route:
    tier: str
    reason: str


def classify(text: str, brain: str = "hybrid") -> Route:
    """Pick who should answer. Pure and instant; no model or network.

    With ``brain="all"`` nothing stays local: pure chatter goes to Haiku
    (fast), everything else to Sonnet at least (quality over credits), heavy
    jobs to Opus.
    """
    route = _classify(text)
    if brain == "all":
        if route.tier == LOCAL:
            return Route(HAIKU if route.reason == "chatter" else SONNET, route.reason)
        if route.tier == HAIKU:
            return Route(SONNET, route.reason)
    return route


def _classify(text: str) -> Route:
    cleaned = re.sub(r"^(?:hey |ok |okay )?(?:k|kay)[,.]?\s+", "", text.strip(), flags=re.I)
    words = cleaned.split()
    if len(words) <= 2 or _CHATTER.match(cleaned):
        return Route(LOCAL, "chatter")
    if _HEAVY.search(cleaned) or len(words) > 70:
        return Route(OPUS, "heavy task")
    if _MEDIUM.search(cleaned) or (cleaned.endswith("?") and len(words) >= 6):
        tier = SONNET if (_SONNET_HINT.search(cleaned) or len(words) > 30) else HAIKU
        return Route(tier, "needs accuracy")
    return Route(LOCAL, "simple")


_UNSURE = re.compile(
    r"\b(?:i(?:'m| am) not (?:sure|certain|aware)|i (?:don't|do not|cannot|can't) "
    r"(?:know|say|tell|be sure|verify|access|browse|find)|i have no (?:idea|way|"
    r"information|record)|as an ai|i(?:'m| am) (?:just )?(?:a|an) (?:ai|language "
    r"model|assistant)|my (?:knowledge|training)|i(?:'m| am) unable|"
    r"it(?:'s| is) (?:difficult|hard|impossible) to (?:say|know|tell)|"
    r"not (?:able|sure) to (?:provide|confirm)|i apologi[sz]e|i'm sorry, but)\b",
    re.I,
)


def local_answer_unsure(question: str, answer: str) -> bool:
    """True when a local answer to a real question is empty or hedging."""
    asked = question.strip().endswith("?") or len(question.split()) >= 5
    if not asked:
        return False
    stripped = answer.strip()
    return len(stripped) < 3 or bool(_UNSURE.search(stripped))


# ------------------------------------------------------------- claude call


@dataclass
class ClaudeResult:
    ok: bool
    tier: str
    spoken: str = ""
    full: str = ""
    # "missing", "auth", "limit", "timeout", "error" when not ok.
    problem: str = ""
    seconds: float = 0.0
    cost_usd: float = 0.0
    # True when the spoken part was already said aloud while streaming.
    streamed: bool = False


def find_claude(configured: str = "") -> Optional[str]:
    """Path of the Claude Code command, or None if it isn't installed."""
    candidates = [configured] if configured else []
    home = Path.home()
    candidates += [
        shutil.which("claude") or "",
        str(home / ".local/bin/claude"),
        "/opt/homebrew/bin/claude",
        "/usr/local/bin/claude",
        str(home / ".claude/local/claude"),
    ]
    for cand in candidates:
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def _cooldown_active() -> Optional[str]:
    until = state.get("claude_cooldown_until", 0)
    if isinstance(until, (int, float)) and until > time.time():
        return str(state.get("claude_cooldown_reason", "error"))
    return None


def _start_cooldown(problem: str) -> None:
    seconds = _COOLDOWN_SECONDS.get(problem)
    if seconds:
        state.put("claude_cooldown_until", time.time() + seconds)
        state.put("claude_cooldown_reason", problem)


def _classify_failure(text: str) -> str:
    low = text.lower()
    if any(s in low for s in ("usage limit", "rate limit", "limit reached", "limit will reset", "overloaded")):
        return "limit"
    if any(s in low for s in ("not logged in", "please run /login", "invalid api key", "authentication", "oauth", "sign in", "login")):
        return "auth"
    return "error"


def split_reply(text: str) -> tuple[str, str]:
    """Split Claude's reply into (what K says aloud, the full text)."""
    full = text.strip()
    first = re.split(r"\n\s*\n", full, maxsplit=1)[0].strip()
    spoken = re.sub(r"[*_`#>]+", "", first)
    return spoken, full


def _log(entry: dict) -> None:
    try:
        path = state.k_dir() / "claude_log.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
    except OSError:
        pass


_RUN_SYSTEM = (
    "Voice mode: the user is speaking to you hands-free and your reply is read "
    "aloud by a British text-to-speech voice. Format: first, a spoken answer of "
    "at most two plain sentences (no markdown, no lists, no links). Be creative "
    "and fresh, and never repeat a joke (check memory/jokes.md). If more "
    "detail would help, add a blank line and then the full answer in Markdown."
)

_RUN_TOOLS = [
    "Bash(tools/k-tool:*)", "Read", "Glob", "Grep",
    "Edit(memory/**)",
]


def run_dir() -> Optional[Path]:
    """The "run side" folder (``<repo>/run``, or ``$K_RUN_DIR``) if it is set up.

    When present, Claude is started inside it, so its CLAUDE.md persona, memory
    notes and ``tools/k-tool`` apply to hands-free answers too.
    """
    path = Path(os.environ.get("K_RUN_DIR") or Path(__file__).resolve().parents[3] / "run")
    return path if (path / "CLAUDE.md").is_file() else None


def _claude_mode() -> tuple[list[str], Optional[Path]]:
    """Tool/system flags and working directory for a headless Claude call."""
    run = run_dir()
    if run is not None:
        return ["--allowedTools", *_RUN_TOOLS, "--append-system-prompt", _RUN_SYSTEM], run
    return ["--tools", "", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
            "--append-system-prompt", _SYSTEM], None


def ask_claude(
    question: str,
    tier: str,
    context: Sequence[tuple[str, str]] = (),
    claude_path: str = "",
    runner=subprocess.run,
) -> ClaudeResult:
    """Ask Claude Code (headless) and return a spoken line plus the full text."""
    cooling = _cooldown_active()
    if cooling:
        return ClaudeResult(False, tier, problem=cooling)
    exe = find_claude(claude_path)
    if exe is None:
        return ClaudeResult(False, tier, problem="missing")

    prompt = question
    if context:
        lines = [f"{who}: {what[:300]}" for who, what in context[-4:]]
        prompt = "Recent conversation:\n" + "\n".join(lines) + f"\n\nOwen now asks: {question}"

    mode_args, run_cwd = _claude_mode()
    # Never a paid API key: strip it so Claude Code uses the plan login.
    env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}
    cmd = [
        exe, "-p", prompt,
        "--model", tier,
        "--output-format", "json",
        *mode_args,
    ]
    started = time.time()
    try:
        # Run side if set up; otherwise an empty temp dir so no CLAUDE.md loads.
        with tempfile.TemporaryDirectory(prefix="k-claude-") as tmp:
            cwd = str(run_cwd or tmp)
            proc = runner(
                cmd, capture_output=True, text=True, timeout=TIMEOUTS.get(tier, 60),
                env=env, cwd=cwd, stdin=subprocess.DEVNULL,
            )
    except subprocess.TimeoutExpired:
        return ClaudeResult(False, tier, problem="timeout", seconds=time.time() - started)
    except OSError:
        return ClaudeResult(False, tier, problem="missing")
    seconds = time.time() - started

    payload: dict = {}
    try:
        parsed = json.loads(proc.stdout or "")
        if isinstance(parsed, dict):
            payload = parsed
    except ValueError:
        pass
    text = str(payload.get("result") or "").strip()
    if proc.returncode != 0 or payload.get("is_error") or not text:
        problem = _classify_failure(" ".join([text, proc.stdout or "", proc.stderr or ""]))
        _start_cooldown(problem)
        _log({"ts": time.time(), "tier": tier, "ok": False, "problem": problem, "seconds": round(seconds, 1)})
        return ClaudeResult(False, tier, problem=problem, seconds=seconds)

    spoken, full = split_reply(text)
    cost = float(payload.get("total_cost_usd") or 0.0)
    _log({"ts": time.time(), "tier": tier, "ok": True, "seconds": round(seconds, 1),
          "cost_usd": cost, "question": question[:200], "answer": full})
    return ClaudeResult(True, tier, spoken=spoken, full=full, seconds=seconds, cost_usd=cost)


_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def _spoken_sentences(text: str, final: bool) -> list[str]:
    """Complete sentences of the first paragraph (at most two) in ``text``."""
    first, sep, _ = text.partition("\n\n")
    done = final or bool(sep)
    parts = [p for p in _SENTENCE_END.split(first.strip()) if p]
    if not done and parts:
        # the last piece may still be growing unless whitespace followed it
        if not re.search(r"[.!?]\s$", first):
            parts = parts[:-1]
    return [re.sub(r"[*_`#>]+", "", p) for p in parts[:2]]


def stream_claude(
    question: str,
    tier: str,
    on_sentence,
    context: Sequence[tuple[str, str]] = (),
    claude_path: str = "",
    popen=subprocess.Popen,
) -> ClaudeResult:
    """Like ``ask_claude`` but calls ``on_sentence`` as each spoken sentence is
    complete, so K can start talking about a second after Claude starts."""
    import threading

    cooling = _cooldown_active()
    if cooling:
        return ClaudeResult(False, tier, problem=cooling)
    exe = find_claude(claude_path)
    if exe is None:
        return ClaudeResult(False, tier, problem="missing")
    prompt = question
    if context:
        lines = [f"{who}: {what[:300]}" for who, what in context[-4:]]
        prompt = "Recent conversation:\n" + "\n".join(lines) + f"\n\nOwen now asks: {question}"
    mode_args, run_cwd = _claude_mode()
    env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}
    cmd = [
        exe, "-p", prompt, "--model", tier,
        "--output-format", "stream-json", "--verbose", "--include-partial-messages",
        *mode_args,
    ]
    started = time.time()
    text = ""
    final_text = ""
    payload: dict = {}
    spoken: list[str] = []
    timed_out = False
    with tempfile.TemporaryDirectory(prefix="k-claude-") as tmp:
        cwd = str(run_cwd or tmp)
        try:
            proc = popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                         env=env, cwd=cwd, stdin=subprocess.DEVNULL)
        except OSError:
            return ClaudeResult(False, tier, problem="missing")

        def _kill() -> None:
            nonlocal timed_out
            timed_out = True
            proc.kill()

        timer = threading.Timer(TIMEOUTS.get(tier, 60), _kill)
        timer.start()
        try:
            for line in proc.stdout:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                if event.get("type") == "result":
                    payload = event
                    final_text = str(event.get("result") or "")
                    continue
                inner = event.get("event") or {}
                delta = inner.get("delta") or {}
                if inner.get("type") == "content_block_delta" and delta.get("type") == "text_delta":
                    text += str(delta.get("text") or "")
                    ready = _spoken_sentences(text, final=False)
                    while len(spoken) < len(ready):
                        spoken.append(ready[len(spoken)])
                        on_sentence(spoken[-1])
            proc.wait()
            stderr = proc.stderr.read() if proc.stderr else ""
        finally:
            timer.cancel()
    seconds = time.time() - started
    full = (final_text or text).strip()
    if timed_out and not full:
        return ClaudeResult(False, tier, problem="timeout", seconds=seconds)
    if proc.returncode != 0 or payload.get("is_error") or not full:
        problem = _classify_failure(" ".join([full, stderr or ""]))
        _start_cooldown(problem)
        _log({"ts": time.time(), "tier": tier, "ok": False, "problem": problem, "seconds": round(seconds, 1)})
        return ClaudeResult(False, tier, problem=problem, seconds=seconds)
    for sentence in _spoken_sentences(full, final=True)[len(spoken):]:
        spoken.append(sentence)
        on_sentence(sentence)
    cost = float(payload.get("total_cost_usd") or 0.0)
    _log({"ts": time.time(), "tier": tier, "ok": True, "seconds": round(seconds, 1),
          "cost_usd": cost, "question": question[:200], "answer": full, "streamed": True})
    result = ClaudeResult(True, tier, spoken=" ".join(spoken), full=full, seconds=seconds, cost_usd=cost)
    result.streamed = True
    return result


_PROBLEM_LINES = {
    "missing": "My cleverer cousin isn't installed on this Mac, sir, so here's my own best guess.",
    "auth": "My cousin wants me to sign in again, sir, so here's my own best guess.",
    "limit": "My cousin's usage limit is spent for now, sir, so here's my own best guess.",
    "timeout": "My cousin took too long, sir, so here's my own best guess.",
    "error": "My cousin isn't answering, sir, so here's my own best guess.",
}


def fallback_line(problem: str) -> str:
    """What K says when Claude couldn't be reached and local Llama answers."""
    return _PROBLEM_LINES.get(problem, _PROBLEM_LINES["error"])


_DOWN_LINES = {
    "missing": "Claude isn't installed on this Mac, sir, and I have no local brain switched on, so I can't answer that.",
    "auth": "Claude needs you to sign in again, sir, and I have no local brain to fall back on. Run claude in Terminal and sign in.",
    "limit": "My Claude usage limit is spent for now, sir, and I have no local brain on, so I'm stumped until it resets.",
    "timeout": "Claude took too long to answer, sir. Shall I try that again?",
    "error": "Claude isn't answering at the moment, sir, and I have no local brain on. Shall I try again?",
}


def brain_down_line(problem: str) -> str:
    """What K says in claude_brain = "all" mode when Claude can't answer."""
    return _DOWN_LINES.get(problem, _DOWN_LINES["error"])


__all__ = [
    "brain_down_line",
    "HAIKU", "LOCAL", "OPUS", "SONNET", "ClaudeResult", "Route", "ask_claude",
    "classify", "fallback_line", "stream_claude", "find_claude", "local_answer_unsure", "split_reply",
]
