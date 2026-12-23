"""The web server: the iPad page, the API, and a stream of state changes."""
import json
import threading
import mimetypes
import os
import re
import socket
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .dial import DialError
from .exports import disposition
from .nas import NasError
from .network import NetworkError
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

        def handle_one_request(self):
            self.counted = False
            try:
                super().handle_one_request()
            finally:
                if self.counted:
                    with controller.lock:
                        controller.requests -= 1

        def parse_request(self):
            ok = super().parse_request()
            if ok:
                self.counted = True
                with controller.lock:
                    controller.requests += 1
            return ok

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
            m = re.fullmatch(r"/api/exports/([\w-]+)/(?:photo/(\d+)|[^/]+)", path)
            if m:
                return self._download(m.group(1), m.group(2))
            if path.startswith("/api/library"):
                return self._library(path, urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query))
            return self._static(path)

        def _library(self, path, q):
            lib = controller.library
            if not lib:
                return self._json({"error": "There is no NAS."}, 404)
            arg = lambda k: (q.get(k) or [""])[0]
            try:
                if path == "/api/library":
                    return self._json({"folders": lib.folders()})
                if path == "/api/library/folder":
                    return self._json(lib.folder(arg("name")))
                if path == "/api/library/picture":
                    data, key = lib.picture(arg("folder"), arg("file"), arg("size") or "thumb")
                    # The address carries the picture's key, so the iPad may keep it for good.
                    cache = "public, max-age=31536000, immutable" if arg("v") == key else "no-cache"
                    return self._send(200, data, "image/jpeg", {"Cache-Control": cache})
            except NasError as err:
                return self._json({"error": str(err)}, 503)
            except (FileNotFoundError, NotADirectoryError):
                return self._json({"error": "Not on the NAS."}, 404)
            except OSError as err:
                return self._json({"error": f"The NAS: {err.strerror or err}."}, 503)
            except (ValueError, KeyError) as err:
                return self._json({"error": f"Can't show this file: {err}"}, 415)
            return self._json({"error": "not found"}, 404)

        do_HEAD = do_GET

        def do_POST(self):
            path = urllib.parse.urlparse(self.path).path
            b = self._body()
            c = controller
            m = re.fullmatch(r"/api/frames/(\d+)/edit", path)
            if m:
                ok = c.set_edit(int(m.group(1)), b.get("edit", {}), b.get("rotation"))
                return self._json({"ok": ok}, 200 if ok else 404)
            if path == "/api/exports":
                try:
                    e = c.prepare_export(b["frames"], b["formats"], b["analysis"], b.get("maxEdge"))
                except (ScannerError, KeyError) as err:
                    return self._json({"error": str(err)}, 400)
                return self._json(e.to_json())
            if path == "/api/network":
                return self._network(b)
            if path == "/api/dial/pair":
                try:
                    if not c.dial:
                        raise DialError("The stick has no Bluetooth.")
                    c.dial.ask_pair()
                except DialError as err:
                    return self._json({"error": str(err)}, 400)
                return self._json({"ok": True})
            actions = {
                "/api/queue": lambda: c.queue_frames(b.get("frames", []), b.get("on", True)),
                "/api/skip": lambda: c.skip(b.get("frames", []), b.get("skipped", True)),
                "/api/queue/start": c.start_queue,
                "/api/queue/pause": c.pause_queue,
                "/api/eject": c.eject,
                "/api/warmup/skip": c.skip_warmup,
                "/api/retry": c.retry,
                "/api/nas/retry": c.retry_nas,
                "/api/roll": lambda: c.set_roll(b),
                "/api/roll/new": lambda: c.new_roll(b.get("name")),
                "/api/message/dismiss": self._dismiss,
                "/api/shutdown": c.shut_down,
                "/api/dial/here": lambda: c.page_touched(b.get("page")),
                "/api/update/check": lambda: c.updater and threading.Thread(
                    target=c.updater.check, kwargs={"max_age": 600}, daemon=True).start(),
                "/api/update": lambda: bool(c.updater) and c.updater.apply(),
            }
            if path not in actions:
                return self._json({"error": "not found"}, 404)
            result = actions[path]()
            return self._json({"ok": result is not False})

        def _network(self, b):
            # Only our own page may do this, not some other site the iPad has open.
            origin = self.headers.get("Origin")
            if origin and urllib.parse.urlparse(origin).netloc != self.headers.get("Host"):
                return self._json({"error": "Open the page on the stick itself to do this."}, 403)
            action = b.get("action")
            try:
                if not controller.network:
                    raise NetworkError("The stick can't change its network.")
                if action in ("direct", "wifi", "join") and (controller.queue_running or controller.preview_running):
                    raise NetworkError("Wait until the scanner is done.")
                controller.network.ask(action, str(b.get("ssid") or "").strip(), str(b.get("password") or ""))
            except NetworkError as e:
                return self._json({"error": str(e)}, 400)
            return self._json({"ok": True})

        def _dismiss(self):
            with controller.lock:
                controller.message = None
                controller.touch()

        def _download(self, id, photo):
            """An export, rendered while it downloads; or one of its photos, to look at."""
            e = controller.exports.get(id)
            if not e or (photo and int(photo) not in e.photos):
                return self._send(404, b"This download has expired. Go back and export again.", "text/plain")
            zipped = len(e.files) > 1 and not photo
            if self.command == "HEAD":
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg" if photo else e.mime)
                self.send_header("Content-Disposition", "inline" if photo else disposition(e.name))
                self.end_headers()
                return
            try:
                if not photo:
                    controller.downloading(e, 0)
                if photo:
                    return self._send(200, e.photo(int(photo)), "image/jpeg")
                if not zipped:
                    self._send(200, e.single(), e.mime, {"Content-Disposition": disposition(e.name)})
                else:
                    self._send_chunks(e)
            except (ConnectionError, TimeoutError):
                self.close_connection = True        # cancelled on the iPad
                return
            except Exception as err:                # cut off, so Safari doesn't keep half a zip
                self.close_connection = True
                controller.export_failed(err)
                if not zipped:
                    self._send(500, b"The export failed.", "text/plain")
                return
            finally:
                if not photo:
                    controller.downloading(e, None)
            controller.exported(e)

        def _send_chunks(self, e):
            """A zip has no known length up front, so it goes in chunks."""
            self.send_response(200)
            self.send_header("Content-Type", e.mime)
            self.send_header("Content-Disposition", disposition(e.name))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for sent, data in enumerate(e.zip_chunks()):
                controller.downloading(e, min(sent, len(e.files)))
                self.wfile.write(b"%x\r\n" % len(data))
                self.wfile.write(data)
                self.wfile.write(b"\r\n")
            self.wfile.write(b"0\r\n\r\n")

        def _events(self):
            """Server-sent events: the whole state whenever it changes, and what the Dial does."""
            page = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("page", [""])[0]
            if hasattr(socket, "TCP_USER_TIMEOUT"):     # notice an iPad that left within a minute
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT, 30000)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            seen = -1
            stream = controller.page_opened(page)
            try:
                while True:
                    with controller.lock:
                        turns = []

                        def news():
                            turns.extend(controller.dial_turns(stream))
                            return turns or controller.version != seen
                        controller.changed.wait_for(news, timeout=15)
                        changed = controller.version != seen
                        seen = controller.version
                    msg = b""
                    if turns:
                        msg += b"event: dial\ndata: " + json.dumps(turns).encode() + b"\n\n"
                    if changed:
                        msg += b"data: " + json.dumps(controller.state()).encode() + b"\n\n"
                    self.wfile.write(msg or b"event: ping\ndata:\n\n")
                    self.wfile.flush()
            except OSError:
                return
            finally:
                controller.page_gone(stream)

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
