"""K's spoken e-mail/WhatsApp: reading, and sending only after a yes."""

import pytest

from openjarvis.k import mail, messaging, report, whatsapp


@pytest.fixture(autouse=True)
def k_home(tmp_path, monkeypatch):
    monkeypatch.setenv("K_HOME", str(tmp_path))
    messaging.cancel_pending()
    yield
    messaging.cancel_pending()


@pytest.fixture
def linked(monkeypatch):
    monkeypatch.setattr(whatsapp, "is_linked", lambda: True)
    sent = []
    monkeypatch.setattr(
        whatsapp, "send_text", lambda jid, text, wait=10.0: sent.append((jid, text)) or "sent"
    )
    whatsapp.record_message(
        {"id": "1", "jid": "6281@s.whatsapp.net", "name": "Alex", "text": "lunch?", "ts": 5}
    )
    return sent


def test_unrelated_text_is_ignored():
    assert messaging.handle("what's the weather like") is None


def test_whatsapp_send_needs_yes(linked):
    reply = messaging.handle("send a whatsapp to Alex saying I'm running late")
    assert "Say yes" in reply.text and reply.follow_up
    assert linked == []  # nothing sent yet
    reply = messaging.handle("yes")
    assert linked == [("6281@s.whatsapp.net", "I'm running late")]
    assert reply.text.startswith("Sent to Alex")


def test_anything_but_yes_cancels(linked):
    messaging.handle("text Alex saying hi")
    reply = messaging.handle("hmm what time is it")
    assert linked == [] and "Cancelled" in reply.text
    assert messaging.handle("yes") is None  # nothing left pending


def test_confirmation_expires(linked):
    messaging.handle("text Alex saying hi", )
    reply = messaging.handle("yes", now=lambda: 10**12)
    assert linked == [] and "timed out" in reply.text


def test_unknown_contact(linked):
    assert "don't know" in messaging.handle("text Bob saying hi").text


def test_unconfirmed_send_is_not_claimed(monkeypatch, linked):
    monkeypatch.setattr(whatsapp, "send_text", lambda *a, **k: "unconfirmed")
    messaging.handle("text Alex saying hi")
    assert "can't confirm" in messaging.handle("yes").text


def test_read_mail(monkeypatch):
    hdr = mail.MailHeader("Sam", "sam@x.com", "Invoice")
    monkeypatch.setattr(mail, "unread", lambda n=5: (4, [hdr] * 3))
    text = messaging.handle("any new emails?").text
    assert "4 unread" in text and "Sam, about Invoice" in text and "1 more" in text


def test_email_send_needs_yes(monkeypatch):
    monkeypatch.setattr(mail, "is_connected", lambda: True)
    sent = []
    monkeypatch.setattr(mail, "send", lambda *a: sent.append(a))
    messaging.handle("send an email to sam@x.com about lunch saying see you at one")
    assert sent == []
    messaging.handle("yes please")
    assert sent == [("sam@x.com", "lunch", "see you at one")]


def test_whatsapp_unlinked(monkeypatch):
    monkeypatch.setattr(whatsapp, "is_linked", lambda: False)
    assert "isn't linked" in messaging.handle("any new whatsapp messages").text


def test_whatsapp_inbox_read(linked):
    text = messaging.handle("check my messages").text
    assert "Alex says lunch?" in text
    assert "No new" in messaging.handle("any new messages").text


def test_whats_new_subjects():
    assert report._humanise("feat(k): Add Gmail (#4)") == "add Gmail"


def test_send_x_the_message_form(linked):
    reply = messaging.handle("send Alex the message hi")
    assert "Say yes" in reply.text and linked == []
    messaging.handle("yes")
    assert linked == [("6281@s.whatsapp.net", "hi")]


def test_read_them_in_full_rereads_last_batch(linked):
    messaging.handle("any new whatsapp messages")
    assert "Alex says lunch?" in messaging.handle("but in full please").text


def test_did_x_message_me(linked):
    assert "lunch?" in messaging.handle("did Alex perhaps send a message?").text
    assert "nothing from" in messaging.handle("did Zed send me anything").text


def test_unhandled_message_talk_never_reaches_model(linked):
    assert "make up" in messaging.handle("what do my messages say about the weekend").text


@pytest.mark.parametrize(
    "heard",
    [
        "Have any new what sub messages?",
        "what's up messages for me",
        "any new watts app messages",
        "do I have any new whatsap messages",
    ],
)
def test_mangled_whatsapp_still_checks_inbox(linked, heard):
    assert "Alex says lunch?" in messaging.handle(heard).text
    whatsapp.record_message(
        {"id": heard, "jid": "6281@s.whatsapp.net", "name": "Alex", "text": "lunch?", "ts": 9}
    )
