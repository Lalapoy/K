import json
import threading
import urllib.request

from openjarvis.k.screen import blocks, events, server


def test_extract_blocks():
    text = 'Hello there.\n\nDetails.\n\n```k-block\n{"type":"table","columns":["a"],"rows":[["1"]]}\n```\n```k-block\nnot json\n```\n```k-block\n{"type":"evil"}\n```'
    clean, blks = blocks.extract(text)
    assert [b["type"] for b in blks] == ["table"]
    assert "k-block" not in clean and clean.endswith("Details.")


def test_events_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("K_HOME", str(tmp_path))
    events.emit("user", text="hi")
    events.emit("answer", text="yo", blocks=[])
    evs, off = events.read_since(0)
    assert [e["kind"] for e in evs] == ["user", "answer"]
    assert events.read_since(off) == ([], off)
    assert len(events.recent()) == 2


def test_server_local_only_and_ask(tmp_path, monkeypatch):
    monkeypatch.setenv("K_HOME", str(tmp_path))
    from http.server import ThreadingHTTPServer

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    assert httpd.server_address[0] == "127.0.0.1"
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    assert b"<title>K</title>" in urllib.request.urlopen(base + "/").read()
    req = urllib.request.Request(base + "/api/ask", data=b'{"text":""}', method="POST")
    try:
        urllib.request.urlopen(req)
        assert False
    except urllib.error.HTTPError as exc:
        assert exc.code == 400
    bad = urllib.request.Request(base + "/", headers={"Host": "evil.example"})
    try:
        urllib.request.urlopen(bad)
        assert False
    except urllib.error.HTTPError as exc:
        assert exc.code == 403
    httpd.shutdown()
