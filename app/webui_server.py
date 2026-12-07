"""Local HTTP bridge for the glass UI: static files, JSON RPC to Api methods, and an SSE event stream.
Bound to 127.0.0.1 only. Defence against other local web pages: random per-run token on every call, Host check
(DNS rebinding) and Origin check (CSRF)."""
import json
import mimetypes
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WEB_DIR = Path(__file__).resolve().parent / "web"
HIDDEN = {"bus", "window", "h", "agent_factory", "confirms"}


class UiServer:
    def __init__(self, api, port=0, web_dir=WEB_DIR):
        self.api, self.web_dir, self.token = api, Path(web_dir), secrets.token_urlsafe(24)
        self.methods = {n for n in dir(api) if not n.startswith("_") and n not in HIDDEN and callable(getattr(api, n))}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def log_message(self, *a): pass

            def _host_ok(self):
                host = self.headers.get("Host", ""); port = outer.httpd.server_address[1]
                if host not in (f"127.0.0.1:{port}", f"localhost:{port}"): return False
                origin = self.headers.get("Origin")
                return origin is None or origin in (f"http://127.0.0.1:{port}", f"http://localhost:{port}")

            def _send(self, code, body, ctype="application/json", extra=None):
                if isinstance(body, (dict, list)): body = json.dumps(body, ensure_ascii=False, default=str).encode("utf-8")
                elif isinstance(body, str): body = body.encode("utf-8")
                self.send_response(code); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store"); self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'")
                for k, v in (extra or {}).items(): self.send_header(k, v)
                self.end_headers(); self.wfile.write(body)

            def do_GET(self):
                if not self._host_ok(): return self._send(403, {"ok": False, "error": "forbidden host"})
                path, _, query = self.path.partition("?")
                if path == "/api/events": return self._events(query)
                if path in ("/", "/index.html"):
                    html = (outer.web_dir / "index.html").read_text(encoding="utf-8").replace("__TOKEN__", outer.token)
                    return self._send(200, html, "text/html; charset=utf-8")
                if path.startswith("/static/"):
                    f = (outer.web_dir / path[8:]).resolve()
                    if outer.web_dir.resolve() in f.parents and f.is_file():
                        return self._send(200, f.read_bytes(), mimetypes.guess_type(f.name)[0] or "application/octet-stream")
                self._send(404, {"ok": False, "error": "not found"})

            def do_POST(self):
                if not self._host_ok() or self.headers.get("X-Token") != outer.token: return self._send(403, {"ok": False, "error": "forbidden"})
                name = self.path[5:] if self.path.startswith("/api/") else ""
                if name not in outer.methods: return self._send(404, {"ok": False, "error": f"unknown method {name}"})
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    if n > 2_000_000: return self._send(413, {"ok": False, "error": "too large"})
                    body = json.loads(self.rfile.read(n) or b"{}")
                    out = getattr(outer.api, name)(*body.get("args", []), **body.get("kwargs", {}))
                except Exception as exc:
                    out = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                self._send(200, out)

            def _events(self, query):
                params = dict(p.split("=", 1) for p in query.split("&") if "=" in p)
                if params.get("token") != outer.token: return self._send(403, {"ok": False, "error": "forbidden"})
                after = int(params.get("after", 0) or 0)
                self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.send_header("Cache-Control", "no-store"); self.send_header("Connection", "close"); self.end_headers()
                try:
                    while not outer.stopping.is_set():
                        evs = outer.api.bus.wait(after, 10)
                        if not evs: self.wfile.write(b": ping\n\n"); self.wfile.flush(); continue
                        for e in evs: self.wfile.write(f"id: {e['id']}\ndata: {json.dumps(e, ensure_ascii=False, default=str)}\n\n".encode()); after = e["id"]
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass
                self.close_connection = True

        self.stopping = threading.Event()
        ThreadingHTTPServer.daemon_threads = True
        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.port = self.httpd.server_address[1]; self.url = f"http://127.0.0.1:{self.port}/"

    def start(self):
        threading.Thread(target=self.httpd.serve_forever, daemon=True, name="ui-http").start(); return self

    def stop(self):
        self.stopping.set(); self.httpd.shutdown(); self.httpd.server_close()
