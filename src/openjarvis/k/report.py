"""K tells Owen what changed, and what broke.

* After an update installs (the code's git commit changed since K last ran),
  K says out loud what's new, using the commit subjects, and texts it to
  Owen's WhatsApp if that's linked.
* If K crashes, the reason is saved and announced on the next start (and
  texted), because launchd restarts K a few seconds later.

Nothing here claims more than it knows: the text is exactly what changed or
the exception that was raised.
"""

from __future__ import annotations

import re
import subprocess
import traceback
from pathlib import Path
from typing import Optional

from openjarvis.k import state, whatsapp

_REPO = Path(__file__).resolve().parents[3]
_MAX_ITEMS = 5


def _git(*args: str) -> Optional[str]:
    if not (_REPO / ".git").exists():
        return None
    try:
        out = subprocess.run(
            ["git", "-C", str(_REPO), *args],
            capture_output=True, text=True, timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def current_version() -> Optional[str]:
    return _git("rev-parse", "HEAD")


def _humanise(subject: str) -> str:
    subject = re.sub(r"^\w+(?:\([^)]*\))?!?:\s*", "", subject)
    subject = re.sub(r"\s*\(#\d+\)$", "", subject)
    return subject[:1].lower() + subject[1:]


def whats_new(old: str, new: str) -> list[str]:
    log = _git("log", "--no-merges", "--format=%s", f"{old}..{new}")
    return [_humanise(s) for s in (log or "").splitlines() if s.strip()][:_MAX_ITEMS]


def startup_report() -> Optional[str]:
    """What K should say on start: an update note and/or a crash note."""
    parts = []
    crash = state.get("last_crash")
    if crash:
        state.put("last_crash", None)
        parts.append(
            f"I restarted after a problem, sir: {crash.get('summary', 'unknown error')}."
        )
    version = current_version()
    last = state.get("announced_version")
    if version and version != last:
        state.put("announced_version", version)
        if last:  # first ever run just records the version
            items = whats_new(last, version)
            if items:
                parts.append("I've been updated, sir. What's new: " + "; ".join(items) + ".")
            else:
                parts.append("I've been updated, sir.")
    if not parts:
        return None
    text = " ".join(parts)
    whatsapp.notify_owner("K: " + text)
    return text


def report_crash(exc: BaseException) -> None:
    """Record why K stopped, for the next start to announce."""
    last = traceback.extract_tb(exc.__traceback__)[-1:] or []
    where = f" ({Path(last[0].filename).name}:{last[0].lineno})" if last else ""
    summary = f"{type(exc).__name__}: {str(exc)[:160]}{where}"
    try:
        state.put("last_crash", {"summary": summary})
        whatsapp.notify_owner(f"K hit a problem and is restarting: {summary}")
    except Exception:  # reporting must never mask the original error
        pass


__all__ = ["report_crash", "startup_report", "whats_new"]
