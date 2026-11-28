"""Spoken e-mail and WhatsApp for K, with a hard confirmation step.

Reading ("any new emails?", "any WhatsApp messages?") is answered straight
from the connectors, in a sentence or two, without asking the language model.

Sending is never immediate: K reads the message back, keeps it as the single
*pending* action, and sends only if the very next thing Owen says is a clear
yes within two minutes. Anything else cancels it. K reports what actually
happened and never claims a send that wasn't confirmed by the connector.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Callable, Optional

from openjarvis.k import mail, state, whatsapp

CONFIRM_WINDOW_SECONDS = 120
_YES = re.compile(
    r"^(?:yes|yeah|yep|yup|sure|confirm(?:ed)?|do it|go ahead|send it|send|"
    r"affirmative|please do|that's right|correct)(?: please| k| sir)?[.!]*$"
)


@dataclass(frozen=True)
class Reply:
    text: str
    follow_up: bool = False  # listen again without the wake word


@dataclass
class _Pending:
    kind: str  # "whatsapp" | "email"
    target: str  # jid or e-mail address
    label: str  # spoken recipient
    body: str
    subject: str
    expires: float


_pending: Optional[_Pending] = None
_last_read: list[str] = []  # full text of the messages K last read aloud
_MENTIONS = re.compile(
    r"\b(?:whats ?app|e-?mails?|inbox|gmail|my (?:new )?(?:messages|texts)|new (?:messages|texts))\b", re.I
)
_READ_AGAIN = re.compile(
    r"^(?:(?:do |could you |can you )?(?:please )?read (?:them|it|that|those|the (?:message|messages))"
    r"(?: out)?(?: to me| for me)?(?: in full| again| properly)?|in full|"
    r"(?:read|say) (?:it|that|them) again|(?:but )?in full(?: please)?)$",
    re.I,
)
_DID_SEND = re.compile(
    r"^(?:did|has|have|had)\s+(?P<who>[a-z][a-z' .-]{1,40}?)\s+"
    r"(?:perhaps |just |ever )?(?:send|sent|message|messaged|text|texted|write|wrote|say|said|reply|replied)\b",
    re.I,
)


# Whisper mangles "WhatsApp" (heard: "what sub", "what's up", "watts app").
_WA_MISHEARD = re.compile(
    r"\b(?:what(?:'s|s| is)?[ -]?(?:sub|sup|sap+|app|up|ap)|watt?s?[ -]?(?:app|ap|up)|"
    r"whatsap+|whats up)(?=\s+(?:messages?|texts?|chats?|notifications?)\b|[?.!]*$)",
    re.I,
)


def _clean(text: str) -> str:
    text = _WA_MISHEARD.sub("whatsapp", text.strip())
    text = re.sub(r"^(?:hey |ok |okay |hi )?(?:k|kay)[,.!]?\s+", "", text, flags=re.I)
    text = re.sub(r"^(?:please|can you|could you|would you)\s+", "", text, flags=re.I)
    return re.sub(r"\s+", " ", text).strip()


_MAIL_CHECK = re.compile(r"\b(?:e-?mails?|inbox|gmail)\b", re.I)
_CHECK_VERB = re.compile(
    r"^(?:(?:have (?:i|you|we) (?:got )?|have any|has any|do i have|have i got|is there|are there|any|check|read|what(?:'s| is| are)|"
    r"what do i have|tell me|show|anything|how many|did anyone|did i get|"
    r"got any)\b)",
    re.I,
)
_SEND_EMAIL = re.compile(
    r"^(?:send|write|compose|draft)\s+(?:an?\s+|my\s+)?e-?mail\s+to\s+(?P<who>.+?)"
    r"(?:\s+(?:about|regarding)\s+(?P<subject>.+?))?"
    r"\s+(?:saying|say|that says|telling (?:him|her|them))\s+(?P<body>.+)$",
    re.I,
)
_SEND_WA = re.compile(
    r"^(?:(?:send|write)\s+(?:a\s+)?(?:whats ?app\s+)?(?:message|text)?\s*(?:on whats ?app\s+)?to\s+|"
    r"whats ?app\s+|text\s+|message\s+|tell\s+)(?P<who>.+?)"
    r"(?:\s+on whats ?app)?\s+(?:saying|say|that says|that|:)\s*(?P<body>.+)$",
    re.I,
)
_SEND_WA_MESSAGE = re.compile(
    r"^(?:send|text|message|whatsapp)\s+(?P<who>.+?)\s+(?:a |the )?(?:whats ?app )?"
    r"(?:message|text)(?:\s+(?:saying|that says|that|:))?\s+(?P<body>.+)$",
    re.I,
)
_WA_CHECK = re.compile(
    r"\b(?:whats ?app|messages?|texts?|dms?)\b", re.I
)


def _is_mail_check(c: str) -> bool:
    return bool(_MAIL_CHECK.search(c)) and bool(_CHECK_VERB.match(c))


def _is_wa_check(c: str) -> bool:
    if re.match(r"^whats ?app (?:messages?|texts?)\b", c, re.I):
        return True  # e.g. "WhatsApp messages for me"
    return bool(_WA_CHECK.search(c)) and bool(_CHECK_VERB.match(c))


def _confirm_prompt(p: _Pending) -> str:
    where = "by email" if p.kind == "email" else "on WhatsApp"
    return (
        f"I'll send this to {p.label} {where}: {p.body}. "
        "Say yes to send it, or anything else to cancel."
    )


def _spoken_senders(names: list[str]) -> str:
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + " and " + names[-1]


def _read_mail() -> Reply:
    try:
        total, headers = mail.unread(5)
    except mail.MailError as exc:
        return Reply(str(exc))
    if total == 0:
        return Reply("Your inbox is clear, sir. Nothing unread.")
    # Remember senders so Owen can say "email Alex" later.
    book = state.get("email_contacts", {}) or {}
    for h in headers:
        if h.sender_name and h.sender_address:
            book[h.sender_name.lower()] = h.sender_address
    state.put("email_contacts", book)
    top = "; ".join(f"{h.sender_name}, about {h.subject}" for h in headers[:3])
    more = f" and {total - 3} more" if total > 3 else ""
    word = "email" if total == 1 else "emails"
    return Reply(f"You have {total} unread {word}, sir: {top}{more}.")


def _read_whatsapp() -> Reply:
    if not whatsapp.is_linked():
        return Reply("WhatsApp isn't linked yet, sir. Run 'k whatsapp link' in Terminal.")
    total, msgs = whatsapp.recent(3)
    if total == 0:
        return Reply("No new WhatsApp messages since I started listening, sir.")
    parts = []
    _last_read[:] = []
    for m in msgs:
        who = "a group" if m.group else m.name
        parts.append(f"{who} says {m.text[:140]}")
        _last_read.append(f"{who} says {m.text}")
    more = f" Plus {total - len(msgs)} more." if total > len(msgs) else ""
    word = "message" if total == 1 else "messages"
    return Reply(f"{total} new WhatsApp {word}, sir. " + "; ".join(parts) + "." + more)


def _prepare_whatsapp(who: str, body: str) -> Reply:
    global _pending
    if not whatsapp.is_linked():
        return Reply("WhatsApp isn't linked yet, sir. Run 'k whatsapp link' in Terminal.")
    if who.lower() in {"me", "myself"}:
        jid = whatsapp.owner_jid()
        found = [(jid, "you")] if jid else []
    else:
        found = whatsapp.resolve(who)
    if not found:
        return Reply(
            f"I don't know a {who} on WhatsApp yet, sir. I learn names from people "
            "who message you, or give me their number."
        )
    if len(found) > 1:
        names = _spoken_senders([n for _, n in found[:3]])
        return Reply(f"Which {who}, sir? I know {names}.")
    jid, label = found[0]
    _pending = _Pending("whatsapp", jid, label, body, "", time.time() + CONFIRM_WINDOW_SECONDS)
    return Reply(_confirm_prompt(_pending), follow_up=True)


def _prepare_email(who: str, subject: str, body: str) -> Reply:
    global _pending
    if not mail.is_connected():
        return Reply("Gmail isn't connected yet, sir. Run 'k mail setup' in Terminal.")
    address = who if "@" in who else (state.get("email_contacts", {}) or {}).get(who.lower())
    if not address:
        return Reply(
            f"I don't have an email address for {who}, sir. I learn them from your "
            "inbox when I read it to you."
        )
    subject = subject or " ".join(body.split()[:6])
    _pending = _Pending("email", address, who, body, subject, time.time() + CONFIRM_WINDOW_SECONDS)
    return Reply(_confirm_prompt(_pending), follow_up=True)


def _execute(p: _Pending) -> Reply:
    if p.kind == "whatsapp":
        result = whatsapp.send_text(p.target, p.body)
        if result == "sent":
            return Reply(f"Sent to {p.label}, sir.")
        if result == "failed":
            return Reply(f"WhatsApp refused it, sir. Nothing was sent to {p.label}.")
        return Reply(
            f"I've handed it to WhatsApp for {p.label}, sir, but I can't confirm it went through."
        )
    try:
        mail.send(p.target, p.subject, p.body)
    except mail.MailError as exc:
        return Reply(f"{exc} Nothing was sent.")
    return Reply(f"Emailed {p.label}, sir.")


def cancel_pending() -> None:
    global _pending
    _pending = None


def handle(text: str, now: Callable[[], float] = time.time) -> Optional[Reply]:
    """Reply for an e-mail/WhatsApp request or a yes/no to a pending send.

    Returns None when ``text`` is not about messaging.
    """
    global _pending
    cleaned = _clean(text)
    low = re.sub(r"[?!.,]+$", "", cleaned.lower())

    if _pending is not None:
        pending, _pending = _pending, None  # one shot: any answer clears it
        if now() > pending.expires:
            return Reply("That send timed out, sir, so I didn't send it. Ask me again.")
        if _YES.match(low):
            return _execute(pending)
        return Reply("Cancelled. Nothing was sent.")

    if _last_read and _READ_AGAIN.match(low):
        return Reply(" ".join(_last_read))
    match = _DID_SEND.match(low)
    if match and whatsapp.is_linked():
        found = whatsapp.from_sender(match["who"].strip())
        if not found:
            return Reply(
                f"I have nothing from {match['who'].strip()}, sir. I only see messages "
                "that arrive while my listener is running."
            )
        _last_read[:] = [f"{m.name} says {m.text}" for m in found]
        return Reply(f"{found[0].name} said: {found[0].text}")
    match = _SEND_EMAIL.match(cleaned)
    if match:
        return _prepare_email(
            match["who"].strip(), (match["subject"] or "").strip(), match["body"].strip()
        )
    if _is_mail_check(low):
        return _read_mail()
    match = _SEND_WA.match(cleaned) or _SEND_WA_MESSAGE.match(cleaned)
    if match:
        return _prepare_whatsapp(match["who"].strip(), match["body"].strip())
    if _is_wa_check(low):
        return _read_whatsapp()
    if _MENTIONS.search(low):
        # Never let the small model guess at what Owen's messages say.
        return Reply(
            "I can't tell what you want done with your messages, sir. Say 'any new "
            "WhatsApp messages', 'any new emails', or 'text Alex saying hi'. I don't "
            "make up message contents."
        )
    return None


__all__ = ["Reply", "cancel_pending", "handle"]
