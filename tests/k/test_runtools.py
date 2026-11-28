import json
import time

from openjarvis.k import runtools, whatsapp


def _linked(monkeypatch, tmp_path):
    monkeypatch.setenv("K_HOME", str(tmp_path))
    monkeypatch.setattr(whatsapp, "is_linked", lambda: True)
    monkeypatch.setattr(whatsapp, "resolve", lambda who: [("1@s.whatsapp.net", "Rey")])


def test_send_refused_without_confirmed(monkeypatch, tmp_path):
    _linked(monkeypatch, tmp_path)
    assert "Refused" in runtools.whatsapp_send(False)


def test_draft_then_send_only_that_draft(monkeypatch, tmp_path):
    _linked(monkeypatch, tmp_path)
    sent = []
    monkeypatch.setattr(whatsapp, "send_text", lambda j, t, **k: sent.append((j, t)) or "sent")
    assert "not sent" in runtools.whatsapp_draft("rey", "hi")
    assert sent == []
    assert "Sent to Rey" in runtools.whatsapp_send(True)
    assert sent == [("1@s.whatsapp.net", "hi")]
    assert "No pending draft" in runtools.whatsapp_send(True)


def test_expired_draft_not_sent(monkeypatch, tmp_path):
    _linked(monkeypatch, tmp_path)
    runtools.whatsapp_draft("rey", "hi")
    p = runtools._draft_path()
    d = json.loads(p.read_text())
    d["ts"] = time.time() - 9999
    p.write_text(json.dumps(d))
    assert "expired" in runtools.whatsapp_send(True)


def test_unconfirmed_delivery_is_not_claimed(monkeypatch, tmp_path):
    _linked(monkeypatch, tmp_path)
    monkeypatch.setattr(whatsapp, "send_text", lambda *a, **k: "unconfirmed")
    runtools.whatsapp_draft("rey", "hi")
    assert "NOT confirmed" in runtools.whatsapp_send(True)
