#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
dl_api.py - a tiny "resolve" endpoint for Walid's iPhone shortcut.

The shortcut sends a video link, this answers with a direct media URL the
phone can download itself. Only metadata leaves the app: the video never
passes through FadeHost, so the 1 GB/day traffic limit and the "no bulk
media delivery" rule are both untouched.

Start it by importing it (it starts a daemon thread), or run it alone:
    python dl_api.py

Env:
    DL_KEY   shared secret, required. Requests send it in the X-Key header
             (or Authorization: Bearer). It is never read from the URL.
    PORT     port to listen on (FadeHost sets it, default 8080)
"""

import hmac
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

KEY = (os.environ.get("DL_KEY") or "").strip()
PORT = int(os.environ.get("PORT") or "8080")

# Only these sites are accepted. Add more here if he needs them.
ALLOWED = (
    "tiktok.com", "vm.tiktok.com",
    "instagram.com", "instagr.am",
    "x.com", "twitter.com",
    "facebook.com", "fb.watch", "fb.com",
    "youtube.com", "youtu.be",
)

MAX_PER_HOUR = 40          # protects the 0.25 vCPU box
YTDLP_TIMEOUT = 45         # seconds, whole yt-dlp run
MAX_BODY = 4096            # bytes

_lock = threading.Lock()   # one yt-dlp at a time (256 MB box)
_hits = []
_hits_lock = threading.Lock()


def _rate_ok():
    now = time.time()
    with _hits_lock:
        while _hits and now - _hits[0] > 3600:
            _hits.pop(0)
        if len(_hits) >= MAX_PER_HOUR:
            return False
        _hits.append(now)
        return True


def _host_ok(url):
    try:
        host = (urlparse(url).hostname or "").lower()
    except Exception:
        return False
    if not host:
        return False
    return any(host == d or host.endswith("." + d) for d in ALLOWED)


def _run_ytdlp(url, fmt):
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "-f", fmt, "-g",
        "--no-playlist", "--no-warnings", "--no-cache-dir",
        "--socket-timeout", "20",
        url,
    ]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=YTDLP_TIMEOUT)
    lines = [l.strip() for l in (p.stdout or "").splitlines() if l.strip().startswith("http")]
    return lines, (p.stderr or "").strip()


def resolve(url):
    """Returns (http_status, dict)."""
    if not _host_ok(url):
        return 400, {"status": "error", "code": "bad_url"}

    host = (urlparse(url).hostname or "").lower()

    # YouTube: the server gets no progressive (audio+video) file any more and
    # its media URLs are tied to the server's own IP, so the phone cannot pull
    # them. Say so clearly instead of failing silently.
    if host.endswith("youtube.com") or host.endswith("youtu.be"):
        return 200, {"status": "error", "code": "youtube"}

    if not _rate_ok():
        return 429, {"status": "error", "code": "busy"}

    if not _lock.acquire(blocking=False):
        return 200, {"status": "error", "code": "busy"}

    try:
        try:
            lines, err = _run_ytdlp(url, "b[ext=mp4]/b")
            if not lines:
                lines, err = _run_ytdlp(url, "b")
        except subprocess.TimeoutExpired:
            return 200, {"status": "error", "code": "timeout"}
        except Exception as exc:                      # noqa: BLE001
            return 200, {"status": "error", "code": "failed", "detail": str(exc)[:200]}
    finally:
        _lock.release()

    if not lines:
        return 200, {"status": "error", "code": "failed", "detail": err[-300:]}
    return 200, {"status": "ok", "url": lines[0]}


class Handler(BaseHTTPRequestHandler):
    server_version = "dlapi"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):               # keep the console quiet
        pass

    def _send(self, code, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        # One request per connection: an unread body would otherwise be parsed
        # as the next request line and answered with 501.
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def _key_ok(self):
        """The key travels in a header only, never in the URL, so it cannot
        end up in an access log or a referrer."""
        if not KEY:
            return False
        given = (self.headers.get("X-Key") or "").strip()
        if not given:
            auth = (self.headers.get("Authorization") or "").strip()
            if auth.lower().startswith("bearer "):
                given = auth[7:].strip()
        return hmac.compare_digest(given, KEY)

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/healthz"):
            self._send(200, {"status": "ok", "service": "dl_api"})
            return
        self._send(404, {"status": "error", "code": "not_found"})

    def do_POST(self):
        if urlparse(self.path).path != "/resolve":
            self._send(404, {"status": "error", "code": "not_found"})
            return
        # Read the body first, whatever we answer, so nothing is left in the
        # socket to corrupt the next request on this connection.
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > MAX_BODY:
            self._send(413, {"status": "error", "code": "bad_body"})
            return
        raw = self.rfile.read(length) if length > 0 else b""
        if not self._key_ok():
            self._send(401, {"status": "error", "code": "unauthorized"})
            return
        if not raw:
            self._send(400, {"status": "error", "code": "bad_body"})
            return
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
            url = str(data.get("url") or "").strip()
        except Exception:
            self._send(400, {"status": "error", "code": "bad_body"})
            return
        if not url:
            self._send(400, {"status": "error", "code": "bad_body"})
            return
        code, payload = resolve(url)
        self._send(code, payload)


STARTED = False
FAILED = False


def serve():
    global STARTED, FAILED
    if not KEY:
        print("dl_api: DL_KEY is not set, endpoint stays off")
        FAILED = True
        return
    try:
        httpd = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
        httpd.daemon_threads = True
        STARTED = True
        print("dl_api: listening on 0.0.0.0:%s" % PORT)
        httpd.serve_forever()
    except Exception as exc:                          # noqa: BLE001
        FAILED = True
        print("dl_api: could not start:", exc)


def start_in_thread(wait=10.0):
    """Starts the server thread and waits briefly so the caller knows if the
    port really opened (another server may already own PORT)."""
    t = threading.Thread(target=serve, name="dl-api", daemon=True)
    t.start()
    deadline = time.time() + wait
    while time.time() < deadline and not (STARTED or FAILED):
        time.sleep(0.05)
    return t


if __name__ == "__main__":
    serve()
else:
    start_in_thread()
