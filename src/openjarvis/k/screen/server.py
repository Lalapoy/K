"""Tiny local server for K's screen. Binds to 127.0.0.1 only; stdlib only."""

from __future__ import annotations

import json
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from openjarvis.k.screen import blocks, events

PORT = 8765
STATIC = Path(__file__).parent / "static"
_busy = threading.Lock()
_history: list[tuple[str, str]] = []


def _panel(name: str) -> dict:
    from openjarvis.k import runtools

    fns = {
        "weather": runtools.weather,
        "whatsapp": runtools.whatsapp_unread,
        "mail": runtools.mail_unread,
    }
    fn = fns.get(name)
    if fn is None:
        return {"error": "unknown panel"}
    try:
        text = fn()
    except Exception as exc:  # never crash the page over a panel
        text = f"Could not load: {exc}"
    return {"name": name, "text": text}


def ask(question: str) -> None:
    """Run one typed question through Claude in the run folder (K's persona)."""
    from openjarvis.k import router

    if not _busy.acquire(blocking=False):
        events.emit("notice", text="K is still on the last question.")
        return
    try:
        events.emit("user", text=question, source="screen")
        events.state_event("thinking")
        route = router.classify(question, "all")
        res = router.stream_claude(question, route.tier, lambda s: None, _history)
        if res.ok:
            text, blks = blocks.extract(res.full)
            _history.extend([("Owen", question), ("K", text)])
            events.emit("answer", text=text, spoken=res.spoken, blocks=blks, source="screen")
        else:
            events.emit("answer", text=router.brain_down_line(res.problem), blocks=[], source="screen")
    except Exception as exc:
        events.emit("answer", text=f"Something broke on my side, sir: {exc}", blocks=[], source="screen")
    finally:
        events.state_event("idle")
        _busy.release()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # quiet
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _local(self) -> bool:
        # Guard against other web pages poking the server (DNS rebinding / CSRF).
        host = (self.headers.get("Host") or "").split(":")[0]
        origin = self.headers.get("Origin") or ""
        return host in ("127.0.0.1", "localhost") and (
            not origin or origin.split("//")[-1].split(":")[0] in ("127.0.0.1", "localhost")
        )

    def do_GET(self):
        if not self._local():
            return self._send(403, b"no", "text/plain")
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            return self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
        if path == "/api/history":
            return self._send(200, json.dumps(events.recent()).encode(), "application/json")
        if path.startswith("/api/panel/"):
            return self._send(200, json.dumps(_panel(path.rsplit("/", 1)[1])).encode(), "application/json")
        if path == "/events":
            return self._stream()
        self._send(404, b"not found", "text/plain")

    def _stream(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        # start at the end; earlier events come from /api/history
        offset = events.log_path().stat().st_size if events.log_path().exists() else 0
        beat = 0.0
        try:
            while True:
                evs, offset = events.read_since(offset)
                for ev in evs:
                    self.wfile.write(f"data: {json.dumps(ev)}\n\n".encode())
                if evs:
                    self.wfile.flush()
                elif time.time() - beat > 15:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    beat = time.time()
                time.sleep(0.25)
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    def do_POST(self):
        if not self._local():
            return self._send(403, b"no", "text/plain")
        if self.path != "/api/ask":
            return self._send(404, b"not found", "text/plain")
        try:
            n = min(int(self.headers.get("Content-Length") or 0), 10_000)
            text = str(json.loads(self.rfile.read(n)).get("text", "")).strip()[:2000]
        except ValueError:
            text = ""
        if not text:
            return self._send(400, b'{"error":"empty"}', "application/json")
        threading.Thread(target=ask, args=(text,), daemon=True).start()
        self._send(202, b'{"ok":true}', "application/json")


def serve(port: int = PORT, open_browser: bool = True) -> int:
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError:
        print(f"K's screen is already running (or port {port} is busy).")
        if open_browser:
            webbrowser.open(f"http://127.0.0.1:{port}/")
        return 0
    httpd.daemon_threads = True
    url = f"http://127.0.0.1:{port}/"
    print(f"K's screen: {url}  (Ctrl-C to stop)")
    if open_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def main(args: list[str]) -> int:
    port = PORT
    if "--port" in args:
        port = int(args[args.index("--port") + 1])
    return serve(port, open_browser="--no-open" not in args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
