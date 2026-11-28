"""WhatsApp for K, local and free (a linked device, like WhatsApp Web).

Two halves:

* ``daemon`` -- a background process (``k whatsapp daemon``, run at login by
  ``k whatsapp install``) that owns the Node bridge, stores incoming text
  messages in a small SQLite inbox on this Mac, and sends whatever is dropped
  in the outbox folder.
* helpers (``recent``, ``resolve``, ``send_text``) used by K's chat process.

K can only send what the caller hands ``send_text``; the confirmation step
lives in :mod:`openjarvis.k.messaging`. Messages are stored locally only, and
only text received while the daemon is running is kept.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from openjarvis.k import state

_BRIDGE_SRC = Path(__file__).resolve().parent / "whatsapp_bridge"
POLL_SECONDS = 1.0
_BRIDGE_ARGS_ENV = "K_WHATSAPP_NODE"


def whatsapp_dir() -> Path:
    return state.k_dir() / "whatsapp"


def _db() -> sqlite3.Connection:
    d = whatsapp_dir()
    d.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(d / "inbox.db", timeout=10)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS messages (id TEXT PRIMARY KEY, jid TEXT,"
        " sender TEXT, name TEXT, text TEXT, ts INTEGER, seen INTEGER DEFAULT 0)"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS contacts (jid TEXT PRIMARY KEY, name TEXT)"
    )
    return conn


@dataclass(frozen=True)
class Incoming:
    jid: str
    name: str
    text: str
    ts: int
    group: bool


def is_linked() -> bool:
    return (whatsapp_dir() / "auth" / "creds.json").exists()


def owner_jid() -> str:
    return str(state.get("whatsapp_owner_jid", ""))


def record_message(event: dict) -> None:
    jid, name = event.get("jid", ""), event.get("name", "")
    sender = event.get("sender", "")
    with _db() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO messages (id, jid, sender, name, text, ts)"
            " VALUES (?,?,?,?,?,?)",
            (event.get("id") or uuid.uuid4().hex, jid, sender, name,
             event.get("text", ""), int(event.get("ts") or time.time())),
        )
        if name and name != "You" and not jid.endswith("@g.us"):
            conn.execute(
                "INSERT OR REPLACE INTO contacts (jid, name) VALUES (?,?)", (jid, name)
            )
        if name and name != "You" and sender and sender != jid:
            conn.execute(
                "INSERT OR REPLACE INTO contacts (jid, name) VALUES (?,?)",
                (sender, name),
            )


def recent(limit: int = 5, mark_seen: bool = True) -> tuple[int, list[Incoming]]:
    """Unseen messages (newest first) and the total unseen count."""
    with _db() as conn:
        total = conn.execute("SELECT COUNT(*) FROM messages WHERE seen=0").fetchone()[0]
        rows = conn.execute(
            "SELECT id, jid, name, text, ts FROM messages WHERE seen=0"
            " ORDER BY ts DESC LIMIT ?",
            (limit,),
        ).fetchall()
        if mark_seen and rows:
            conn.executemany(
                "UPDATE messages SET seen=1 WHERE id=?", [(r[0],) for r in rows]
            )
    return total, [
        Incoming(jid, name or _number(jid), text, ts, jid.endswith("@g.us"))
        for _, jid, name, text, ts in rows
    ]


def from_sender(who: str, limit: int = 3) -> list[Incoming]:
    """Latest stored messages (seen or not) from contacts matching ``who``."""
    jids = [j for j, _ in resolve(who)]
    if not jids:
        return []
    marks = ",".join("?" * len(jids))
    with _db() as conn:
        rows = conn.execute(
            f"SELECT jid, name, text, ts FROM messages WHERE jid IN ({marks})"
            " ORDER BY ts DESC LIMIT ?",
            (*jids, limit),
        ).fetchall()
    return [Incoming(j, n or _number(j), t, ts, j.endswith("@g.us")) for j, n, t, ts in rows]


def _number(jid: str) -> str:
    return "+" + jid.split("@")[0].split(":")[0]


def resolve(who: str) -> list[tuple[str, str]]:
    """Find chats matching a spoken name or a phone number: [(jid, label)]."""
    who = who.strip()
    digits = re.sub(r"[\s\-()]", "", who)
    if re.fullmatch(r"\+?\d{7,15}", digits):
        return [(digits.lstrip("+") + "@s.whatsapp.net", "+" + digits.lstrip("+"))]
    want = who.lower()
    with _db() as conn:
        rows = conn.execute("SELECT jid, name FROM contacts").fetchall()
    exact = [(j, n) for j, n in rows if n.lower() == want]
    if exact:
        return exact
    return [(j, n) for j, n in rows if want and want in n.lower()]


def send_text(jid: str, text: str, wait: float = 10.0) -> str:
    """Hand a message to the daemon. Returns "sent", "failed" or "unconfirmed"."""
    if not is_linked():
        return "failed"
    out = whatsapp_dir() / "outbox"
    out.mkdir(parents=True, exist_ok=True)
    msg_id = uuid.uuid4().hex
    tmp = out / f"{msg_id}.tmp"
    tmp.write_text(json.dumps({"id": msg_id, "jid": jid, "text": text}))
    tmp.rename(out / f"{msg_id}.json")
    if wait <= 0:
        return "unconfirmed"
    deadline = time.time() + wait
    while time.time() < deadline:
        for suffix, result in ((".sent", "sent"), (".failed", "failed")):
            if (out / f"{msg_id}{suffix}").exists():
                (out / f"{msg_id}{suffix}").unlink(missing_ok=True)
                return result
        time.sleep(0.25)
    return "unconfirmed"


def notify_owner(text: str) -> bool:
    """Text Owen's own WhatsApp (a message to yourself). Fire and forget."""
    jid = owner_jid()
    if not jid or not is_linked():
        return False
    send_text(jid, text, wait=0)
    return True


# ---------------------------------------------------------------- daemon


def _runtime_dir() -> Path:
    return whatsapp_dir() / "bridge"


def _prepare_bridge() -> Path:
    node, npm = shutil.which("node"), shutil.which("npm")
    if not node or not npm:
        raise RuntimeError("Node.js is needed for WhatsApp: brew install node")
    runtime = _runtime_dir()
    runtime.mkdir(parents=True, exist_ok=True)
    for name in ("bridge.mjs", "package.json"):
        shutil.copy2(_BRIDGE_SRC / name, runtime / name)
    if not (runtime / "node_modules").exists():
        subprocess.run([npm, "install", "--omit=dev", "--no-audit", "--no-fund"],
                       cwd=runtime, check=True)
    return runtime / "bridge.mjs"


def _flush_outbox(proc: subprocess.Popen) -> None:
    out = whatsapp_dir() / "outbox"
    for path in sorted(out.glob("*.json")) if out.exists() else []:
        try:
            cmd = json.loads(path.read_text())
            path.unlink()
            proc.stdin.write(json.dumps({"type": "send", **cmd}) + "\n")
            proc.stdin.flush()
        except (OSError, ValueError):
            path.unlink(missing_ok=True)


def run_daemon(phone: str = "") -> int:
    """Run the bridge; exit (so launchd restarts us) if it stops."""
    import select

    bridge = _prepare_bridge()
    auth = whatsapp_dir() / "auth"
    auth.mkdir(parents=True, exist_ok=True)
    os.chmod(auth, 0o700)
    cmd = ["node", str(bridge), "--auth-dir", str(auth)]
    if phone:
        cmd += ["--phone", phone]
    proc = subprocess.Popen(
        cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1
    )
    out = whatsapp_dir() / "outbox"
    out.mkdir(parents=True, exist_ok=True)
    while proc.poll() is None:
        ready, _, _ = select.select([proc.stdout], [], [], POLL_SECONDS)
        if ready:
            line = proc.stdout.readline()
            if line:
                _handle_event(line, out)
        _flush_outbox(proc)
    return proc.returncode or 0


def _handle_event(line: str, out: Path) -> None:
    try:
        event = json.loads(line)
    except ValueError:
        return
    kind = event.get("type")
    if kind == "message":
        record_message(event)
    elif kind == "me":
        state.put("whatsapp_owner_jid", event["jid"])
    elif kind == "sent":
        (out / f"{event['id']}.sent").touch()
    elif kind == "send_failed":
        (out / f"{event['id']}.failed").touch()
    elif kind == "pairing_code":
        print(f"PAIRING CODE: {event['code']}", flush=True)
    elif kind == "qr":
        print("QR ready; use --phone for a pairing code instead.", flush=True)
    elif kind == "status":
        print(f"status: {event.get('status')}", flush=True)
    elif kind == "error":
        print(f"error: {event.get('message')}", file=sys.stderr, flush=True)


__all__ = ["Incoming", "from_sender", "is_linked", "notify_owner", "recent", "resolve",
           "run_daemon", "send_text"]
