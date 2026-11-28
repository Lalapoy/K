"""``k tool ...``: small JSON-free text tools for the Claude Code "run side".

Claude Code (acting as K from ``~/K/run``) calls these through
``run/tools/k-tool``. They reuse K's existing connectors. Output is plain text.

Sending is two-step on purpose: ``whatsapp-draft`` stores exactly one pending
message, and ``whatsapp-send --confirmed`` can only send that stored draft,
and only within 10 minutes. The caller must show the draft to Owen and get a
yes first (see run/CLAUDE.md).
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Optional

from openjarvis.k import state

_DRAFT_TTL_S = 600
USAGE = """Usage: k tool <command>
  whatsapp-unread [N]            unseen WhatsApp messages (marks them seen)
  whatsapp-from <name> [N]       latest messages from a contact
  whatsapp-draft <who> <text>    store a draft (does NOT send)
  whatsapp-send --confirmed      send the stored draft (only after Owen's yes)
  whatsapp-cancel                discard the draft
  mail-unread [N]                unread Gmail headers (read-only)
  search <query>                 free web search
  places <category words> [--near PLACE]   e.g. "sushi" (default: Bandung)
  weather [PLACE]                current weather + today (Open-Meteo)
  speak <text>                   say it aloud with K's Kokoro voice
"""


def _default_place() -> str:
    try:
        from openjarvis.core.config import load_config

        cfg = load_config()
        value = getattr(getattr(cfg, "k", None), "location", "") or ""
    except Exception:
        value = ""
    return value if value and value != "Singapore" else "Bandung, Indonesia"


def _ago(ts: int) -> str:
    mins = max(0, int((time.time() - ts) / 60))
    if mins < 60:
        return f"{mins}m ago"
    if mins < 1440:
        return f"{mins // 60}h ago"
    return f"{mins // 1440}d ago"


def _wa_lines(rows) -> str:
    return "\n".join(
        f"- {m.name}{' (group)' if m.group else ''} [{_ago(m.ts)}]: {m.text}"
        for m in rows
    )


def whatsapp_unread(limit: int = 5) -> str:
    from openjarvis.k import whatsapp

    if not whatsapp.is_linked():
        return "WhatsApp is not linked. Say so plainly; do not guess."
    total, rows = whatsapp.recent(limit)
    if not rows:
        return "No unseen WhatsApp messages."
    return f"{total} unseen, showing {len(rows)}:\n{_wa_lines(rows)}"


def whatsapp_from(who: str, limit: int = 3) -> str:
    from openjarvis.k import whatsapp

    if not whatsapp.is_linked():
        return "WhatsApp is not linked. Say so plainly; do not guess."
    rows = whatsapp.from_sender(who, limit)
    return _wa_lines(rows) if rows else f"No stored messages from '{who}'."


def _draft_path() -> Path:
    return state.k_dir() / "run_draft.json"


def whatsapp_draft(who: str, text: str) -> str:
    from openjarvis.k import whatsapp

    if not whatsapp.is_linked():
        return "WhatsApp is not linked. Nothing drafted."
    matches = whatsapp.resolve(who)
    if not matches:
        return f"No contact matches '{who}'. Ask Owen for the exact name or number."
    if len(matches) > 1:
        names = ", ".join(label for _, label in matches[:5])
        return f"Several contacts match '{who}': {names}. Ask Owen which one."
    jid, label = matches[0]
    path = _draft_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"jid": jid, "label": label, "text": text,
                                "ts": time.time()}))
    return (f"DRAFT (not sent) to {label}: \"{text}\"\n"
            "Read this back to Owen and wait for an explicit yes in this chat.")


def whatsapp_send(confirmed: bool) -> str:
    from openjarvis.k import whatsapp

    if not confirmed:
        return "Refused: needs --confirmed, and only after Owen said yes."
    path = _draft_path()
    try:
        draft = json.loads(path.read_text())
    except (OSError, ValueError):
        return "No pending draft. Nothing sent."
    if time.time() - draft.get("ts", 0) > _DRAFT_TTL_S:
        path.unlink(missing_ok=True)
        return "The draft expired (10 minutes). Nothing sent; redraft it."
    path.unlink(missing_ok=True)
    result = whatsapp.send_text(draft["jid"], draft["text"])
    if result == "sent":
        return f"Sent to {draft['label']} (confirmed by WhatsApp)."
    if result == "failed":
        return f"FAILED to send to {draft['label']}. Tell Owen it did not go."
    return (f"Handed to WhatsApp for {draft['label']} but delivery is NOT "
            "confirmed. Say \"can't confirm\".")


def whatsapp_cancel() -> str:
    _draft_path().unlink(missing_ok=True)
    return "Draft discarded."


def mail_unread(limit: int = 5) -> str:
    from openjarvis.k import mail

    if not mail.is_connected():
        return "Gmail is not set up yet (Owen runs `k mail setup`). Say so plainly."
    try:
        total, rows = mail.unread(limit)
    except mail.MailError as exc:
        return f"Gmail error: {exc}"
    if not rows:
        return "No unread email."
    lines = "\n".join(f"- {h.sender_name}: {h.subject}" for h in rows)
    return f"{total} unread, newest {len(rows)}:\n{lines}"


def search(query: str) -> str:
    from openjarvis.tools.web_search import WebSearchTool

    res = WebSearchTool(max_results=5).execute(query=query)
    content = getattr(res, "content", "") or ""
    if not getattr(res, "success", False) or not content.strip():
        return "Web search returned nothing or failed. Say so; do not invent results."
    return content[:4000]


def places(words: str, near: Optional[str] = None) -> str:
    from openjarvis.k import places as P

    category, cuisine = P.match_category(words)
    if not category:
        return f"Unknown place type in '{words}'. Known: {', '.join(sorted(P.CATEGORIES))}"
    try:
        loc = P.geocode(near or _default_place())
        found = P.find_nearby(category, loc, cuisine=cuisine, limit=5)
    except P.PlacesError as exc:
        return f"Places lookup failed: {exc}"
    if not found:
        return f"Nothing found near {loc.name}."
    return f"Near {loc.name}:\n" + "\n".join(
        f"- {p.name} ({P.spoken_distance(p.distance_m)})"
        + (f", {p.cuisine}" if p.cuisine else "")
        + (f", hours {p.opening_hours}" if p.opening_hours else "")
        for p in found
    )


_WMO = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "overcast",
        45: "fog", 48: "fog", 51: "light drizzle", 53: "drizzle", 55: "heavy drizzle",
        61: "light rain", 63: "rain", 65: "heavy rain", 80: "showers",
        81: "showers", 82: "heavy showers", 95: "thunderstorm", 96: "thunderstorm",
        99: "thunderstorm"}


def weather(place: Optional[str] = None) -> str:
    import httpx

    from openjarvis.k import places as P

    try:
        loc = P.geocode(place or _default_place())
        r = httpx.get(
            "https://api.open-meteo.com/v1/forecast",
            params={"latitude": loc.lat, "longitude": loc.lon, "timezone": "auto",
                    "current": "temperature_2m,apparent_temperature,weather_code",
                    "daily": "temperature_2m_max,temperature_2m_min,"
                             "precipitation_probability_max",
                    "forecast_days": 1},
            headers={"User-Agent": P.USER_AGENT}, timeout=15)
        r.raise_for_status()
        d = r.json()
    except Exception as exc:
        return f"Weather lookup failed: {exc}"
    c, day = d["current"], d["daily"]
    return (f"{loc.name}: {c['temperature_2m']}C (feels {c['apparent_temperature']}C), "
            f"{_WMO.get(c['weather_code'], 'unsettled')}. Today "
            f"{day['temperature_2m_min'][0]}-{day['temperature_2m_max'][0]}C, "
            f"rain chance {day['precipitation_probability_max'][0]}%.")


def speak(text: str) -> str:
    import subprocess

    from openjarvis.core.config import load_config
    from openjarvis.speech.kokoro_tts import KokoroTTSBackend
    from openjarvis.speech.voice_io import play_wav

    voice = getattr(getattr(load_config(), "speech", None), "voice_id", "") or "bf_emma"
    result = KokoroTTSBackend().synthesize(text, voice_id=voice, output_format="wav")
    if not result.audio:
        return "Nothing to say."
    if sys.platform == "darwin":
        with tempfile.NamedTemporaryFile(suffix=".wav") as f:
            f.write(result.audio)
            f.flush()
            subprocess.run(["afplay", f.name], check=False)
    else:
        play_wav(result.audio)
    return "Spoken."


def main(args: list[str]) -> int:
    cmd, rest = (args[0] if args else ""), args[1:]
    try:
        if cmd == "whatsapp-unread":
            out = whatsapp_unread(int(rest[0]) if rest else 5)
        elif cmd == "whatsapp-from" and rest:
            out = whatsapp_from(rest[0], int(rest[1]) if len(rest) > 1 else 3)
        elif cmd == "whatsapp-draft" and len(rest) >= 2:
            out = whatsapp_draft(rest[0], " ".join(rest[1:]))
        elif cmd == "whatsapp-send":
            out = whatsapp_send("--confirmed" in rest)
        elif cmd == "whatsapp-cancel":
            out = whatsapp_cancel()
        elif cmd == "mail-unread":
            out = mail_unread(int(rest[0]) if rest else 5)
        elif cmd == "search" and rest:
            out = search(" ".join(rest))
        elif cmd == "places" and rest:
            near = None
            if "--near" in rest:
                i = rest.index("--near")
                near, rest = " ".join(rest[i + 1:]), rest[:i]
            out = places(" ".join(rest), near)
        elif cmd == "weather":
            out = weather(" ".join(rest) or None)
        elif cmd == "speak" and rest:
            out = speak(" ".join(rest))
        else:
            print(USAGE, file=sys.stderr)
            return 2
    except Exception as exc:  # report honestly, never crash silently
        print(f"Tool failed: {exc}", file=sys.stderr)
        return 1
    print(out)
    return 0
