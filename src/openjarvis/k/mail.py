"""Gmail for K: read-only inbox peeks, and sending that needs confirmation.

Uses a Gmail *app password* (free; no Google Cloud project). Reading opens the
inbox read-only and fetches headers only with ``BODY.PEEK``, so nothing is ever
marked as read, moved or deleted. Sending is a separate function that the
caller must only invoke after Owen has said yes out loud (see
:mod:`openjarvis.k.messaging`).

Setup (once, typed by Owen so the password never passes through anyone else):
``k mail setup``.
"""

from __future__ import annotations

import email as email_lib
import imaplib
import smtplib
import ssl
from dataclasses import dataclass
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import parseaddr

from openjarvis.connectors.oauth import load_tokens, save_tokens
from openjarvis.core.config import DEFAULT_CONFIG_DIR

CREDENTIALS_PATH = str(DEFAULT_CONFIG_DIR / "connectors" / "gmail_imap.json")
IMAP_HOST = "imap.gmail.com"
SMTP_HOST = "smtp.gmail.com"
TIMEOUT = 20


class MailError(RuntimeError):
    """A problem K can say out loud."""


@dataclass(frozen=True)
class MailHeader:
    sender_name: str
    sender_address: str
    subject: str


def _credentials() -> tuple[str, str]:
    tokens = load_tokens(CREDENTIALS_PATH) or {}
    address, password = tokens.get("email", ""), tokens.get("password", "")
    if not address or not password:
        raise MailError(
            "Gmail isn't connected yet, sir. Run 'k mail setup' in Terminal."
        )
    return address, password


def is_connected() -> bool:
    try:
        _credentials()
    except MailError:
        return False
    return True


def _decode(value: str) -> str:
    try:
        return str(make_header(decode_header(value or ""))).strip()
    except Exception:
        return (value or "").strip()


def _login() -> imaplib.IMAP4_SSL:
    address, password = _credentials()
    try:
        imap = imaplib.IMAP4_SSL(
            IMAP_HOST, 993, ssl_context=ssl.create_default_context(), timeout=TIMEOUT
        )
        imap.login(address, password)
    except imaplib.IMAP4.error as exc:
        raise MailError(
            "Gmail refused the sign-in, sir. The app password may have been "
            "revoked; run 'k mail setup' again."
        ) from exc
    except OSError as exc:
        raise MailError("I couldn't reach Gmail just now, sir.") from exc
    return imap


def unread(limit: int = 5) -> tuple[int, list[MailHeader]]:
    """Return (unread count, newest ``limit`` headers). Read-only."""
    imap = _login()
    try:
        status, _ = imap.select("INBOX", readonly=True)
        if status != "OK":
            raise MailError("I couldn't open your inbox, sir.")
        _, data = imap.search(None, "UNSEEN")
        ids = data[0].split() if data and data[0] else []
        headers: list[MailHeader] = []
        for msg_id in reversed(ids[-limit:]):
            _, parts = imap.fetch(msg_id, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT)])")
            raw = next((p[1] for p in parts if isinstance(p, tuple)), b"")
            msg = email_lib.message_from_bytes(raw)
            name, addr = parseaddr(_decode(msg.get("From", "")))
            headers.append(
                MailHeader(
                    sender_name=name or addr,
                    sender_address=addr,
                    subject=_decode(msg.get("Subject", "")) or "no subject",
                )
            )
        return len(ids), headers
    except imaplib.IMAP4.error as exc:
        raise MailError("Gmail gave me an error reading the inbox, sir.") from exc
    finally:
        try:
            imap.logout()
        except Exception:
            pass


def send(to: str, subject: str, body: str) -> None:
    """Send an e-mail. Call only after Owen has confirmed out loud."""
    address, password = _credentials()
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = address, to, subject
    msg.set_content(body)
    try:
        with smtplib.SMTP_SSL(
            SMTP_HOST, 465, context=ssl.create_default_context(), timeout=TIMEOUT
        ) as smtp:
            smtp.login(address, password)
            smtp.send_message(msg)
    except smtplib.SMTPAuthenticationError as exc:
        raise MailError("Gmail refused the sign-in when sending, sir.") from exc
    except (smtplib.SMTPException, OSError) as exc:
        raise MailError("The email did not go through, sir.") from exc


def setup(prompt=input, ask_password=None) -> str:
    """Interactive one-time setup. Returns the connected address."""
    import getpass

    ask_password = ask_password or getpass.getpass
    print(
        "Gmail needs an app password (not your normal password):\n"
        "  1. Turn on 2-Step Verification: https://myaccount.google.com/security\n"
        "  2. Create an app password named K: https://myaccount.google.com/apppasswords\n"
        "  3. Paste it below (it won't show as you type).\n"
        "K only reads headers, never marks mail read, and sends only after you say yes."
    )
    address = prompt("Gmail address: ").strip()
    password = ask_password("App password: ").replace(" ", "").strip()
    if not address or not password:
        raise MailError("Both are needed.")
    try:
        imap = imaplib.IMAP4_SSL(IMAP_HOST, 993, timeout=TIMEOUT)
        imap.login(address, password)
        imap.logout()
    except imaplib.IMAP4.error as exc:
        raise MailError("Gmail rejected that address/app password.") from exc
    save_tokens(CREDENTIALS_PATH, {"email": address, "password": password})
    return address


__all__ = ["MailError", "MailHeader", "is_connected", "send", "setup", "unread"]
