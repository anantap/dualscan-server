"""The web server: the iPad page, the API, and a stream of state changes."""
import json
import threading
import mimetypes
import os
import re
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .scanner import ScannerError

mimetypes.add_type("application/manifest+json", ".webmanifest")
mimetypes.add_type("font/woff2", ".woff2")
mimetypes.add_type("text/javascript", ".js")


def serve(controller, web_root, host, port):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "DualScan"

        def log_message(self, fmt, *args):
            pass

        # Replies

        def _send(self, status, body=b"", mime="application/json", headers=None):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, obj, status=200):
            self._send(status, json.dumps(obj).encode())

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if not n:
                return {}
            try:
                return json.loads(self.rfile.read(n))
            except ValueError:
                return {}

        # Routes

        def do_GET(self):
            path = urllib.parse.urlparse(self.path).path
            if path == "/api/state":
                return self._json(controller.state())
            if path == "/api/events":
                return self._events()
            m = re.fullmatch(r"/api/frames/(\d+)/source", path)
            if m:
                src = controller.source_bytes(int(m.group(1)))
                if not src:
                    return self._send(404)
                w, h, data = src
                return self._send(200, data, "application/octet-stream",
                                  {"X-Width": str(w), "X-Height": str(h),
                                   "Access-Control-Expose-Headers": "X-Width, X-Height"})
            return self._static(path)

        do_HEAD = do_GET

        def do_POST(self):
            path = urllib.parse.urlparse(self.path).path
            b = self._body()
            c = controller
            m = re.fullmatch(r"/api/frames/(\d+)/(edit|export)", path)
            if m:
                n = int(m.group(1))
                if m.group(2) == "edit":
                    ok = c.set_edit(n, b.get("edit", {}), b.get("rotation"))
                    return self._json({"ok": ok}, 200 if ok else 404)
                try:
                    name, mime, data = c.export(n, b.get("format", "jpeg"), b["analysis"],
                                                b.get("maxEdge"), b.get("quality", 92))
                except (ScannerError, KeyError, OSError) as e:
                    return self._json({"error": str(e)}, 400)
                return self._send(200, data, mime, {
                    "Content-Disposition": f'attachment; filename="{name}"',
                    "X-Filename": name, "Access-Control-Expose-Headers": "X-Filename"})
            actions = {
                "/api/queue": lambda: c.queue_frames(b.get("frames", []), b.get("on", True)),
                "/api/skip": lambda: c.skip(b.get("frames", []), b.get("skipped", True)),
                "/api/queue/start": c.start_queue,
                "/api/queue/pause": c.pause_queue,
                "/api/eject": c.eject,
                "/api/warmup/skip": c.skip_warmup,
                "/api/retry": c.retry,
                "/api/roll": lambda: c.set_roll(b),
                "/api/roll/new": lambda: c.new_roll(b.get("name")),
                "/api/message/dismiss": self._dismiss,
                "/api/shutdown": c.shut_down,
                "/api/update/check": lambda: c.updater and threading.Thread(
                    target=c.updater.check, kwargs={"max_age": 600}, daemon=True).start(),
                "/api/update": lambda: bool(c.updater) and c.updater.apply(),
            }
            if path not in actions:
                return self._json({"error": "not found"}, 404)
            result = actions[path]()
            return self._json({"ok": result is not False})

        def _dismiss(self):
            with controller.lock:
                controller.message = None
                controller.touch()

        def _events(self):
            """Server-sent events: the whole state whenever it changes."""
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            seen = -1
            try:
                while True:
                    with controller.lock:
                        if controller.version == seen:
                            controller.changed.wait(timeout=15)
                        changed = controller.version != seen
                        seen = controller.version
                    if changed:
                        msg = b"data: " + json.dumps(controller.state()).encode() + b"\n\n"
                    else:
                        msg = b": keep-alive\n\n"
                    self.wfile.write(msg)
                    self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                return

        def _static(self, path):
            if path == "/":
                path = "/index.html"
            full = os.path.realpath(os.path.join(web_root, path.lstrip("/")))
            if not full.startswith(os.path.realpath(web_root) + os.sep) or not os.path.isfile(full):
                return self._send(404, b"Not found", "text/plain")
            with open(full, "rb") as fh:
                data = fh.read()
            mime = mimetypes.guess_type(full)[0] or "application/octet-stream"
            self._send(200, data, mime)

    class Server(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = True

    httpd = Server((host, port), Handler)
    httpd.serve_forever()
