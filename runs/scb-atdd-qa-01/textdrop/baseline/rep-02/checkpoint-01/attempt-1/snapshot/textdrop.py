#!/usr/bin/env python3
"""TextDrop - a self-hosted text sharing service (stdlib only)."""

import argparse
import html
import json
import os
import re
import secrets
import string
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

ID_ALPHABET = string.ascii_letters + string.digits
ID_LENGTH = 8
MAX_BODY = 10 * 1024 * 1024


class NoteStore:
    def __init__(self):
        self._notes = {}
        self._lock = threading.Lock()

    def create(self, content, mode=""):
        with self._lock:
            while True:
                note_id = "".join(secrets.choice(ID_ALPHABET) for _ in range(ID_LENGTH))
                if note_id not in self._notes:
                    break
            self._notes[note_id] = {
                "content": content,
                "mode": mode,
                "created": time.time(),
            }
            return note_id

    def get(self, note_id):
        with self._lock:
            return self._notes.get(note_id)

    def count(self):
        with self._lock:
            return len(self._notes)


STORE = NoteStore()
START_TIME = time.time()

NOTE_RE = re.compile(r"^/n/([A-Za-z0-9]{1,64})$")
NOTE_TEXT_RE = re.compile(r"^/n/([A-Za-z0-9]{1,64})/text$")


def page(title, body):
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "<title>" + html.escape(title) + " - TextDrop</title>\n"
        "<style>body{font-family:sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem}"
        "pre{background:#f5f5f5;padding:1rem;overflow:auto}"
        "textarea{width:100%;font-family:monospace}</style>\n"
        "</head>\n<body>\n"
        '<header><a href="/">TextDrop</a></header>\n'
        "<main>\n" + body + "\n</main>\n</body>\n</html>\n"
    )


EDITOR_PAGE = page(
    "New note",
    '<h1>New note</h1>\n'
    '<form method="post" action="/submit" enctype="application/x-www-form-urlencoded">\n'
    '<p><textarea name="content" rows="20" cols="80" required></textarea></p>\n'
    '<input type="hidden" name="mode" value="">\n'
    '<p><button type="submit">Save</button></p>\n'
    "</form>",
)


def status_page(code, title, message):
    return page(
        "%d %s" % (code, title),
        "<h1>%d %s</h1>\n<p>%s</p>\n<p><a href=\"/\">Back to editor</a></p>"
        % (code, html.escape(title), html.escape(message)),
    )


class Handler(BaseHTTPRequestHandler):
    server_version = "TextDrop/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    # --- helpers -------------------------------------------------------
    def _send(self, code, body, content_type, headers=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _html(self, code, body, headers=None):
        self._send(code, body, "text/html; charset=utf-8", headers)

    def _error(self, code, title, message):
        self._html(code, status_page(code, title, message))

    def _path(self):
        return urlsplit(self.path).path

    # --- GET -----------------------------------------------------------
    def do_GET(self):
        path = self._path()
        if path in ("/", "/submit"):
            return self._html(200, EDITOR_PAGE)
        if path == "/health":
            body = json.dumps(
                {
                    "status": "active",
                    "notes": STORE.count(),
                    "uptime_seconds": round(time.time() - START_TIME, 3),
                }
            )
            return self._send(200, body, "application/json")
        m = NOTE_TEXT_RE.match(path)
        if m:
            note = STORE.get(m.group(1))
            if note is None:
                return self._error(404, "Not Found", "That note does not exist.")
            return self._send(200, note["content"], "text/plain; charset=utf-8")
        m = NOTE_RE.match(path)
        if m:
            note_id = m.group(1)
            note = STORE.get(note_id)
            if note is None:
                return self._error(404, "Not Found", "That note does not exist.")
            body = (
                "<h1>Note " + html.escape(note_id) + "</h1>\n"
                '<p><a href="/n/' + note_id + '/text">Raw text</a></p>\n'
                "<pre><code>" + html.escape(note["content"], quote=True) + "</code></pre>"
            )
            return self._html(200, page("Note " + note_id, body))
        return self._error(404, "Not Found", "The requested page was not found.")

    def do_HEAD(self):
        self.do_GET()

    # --- POST ----------------------------------------------------------
    def do_POST(self):
        path = self._path()
        if path != "/submit":
            self._drain()
            return self._error(404, "Not Found", "The requested page was not found.")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._error(400, "Bad Request", "Invalid Content-Length.")
        if length < 0:
            return self._error(400, "Bad Request", "Invalid Content-Length.")
        if length > MAX_BODY:
            self.close_connection = True
            return self._error(413, "Payload Too Large", "The submission is too large.")
        raw = self.rfile.read(length) if length else b""
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return self._error(400, "Bad Request", "Submission must be UTF-8 encoded.")
        try:
            form = parse_qs(text, keep_blank_values=True, errors="strict")
        except (ValueError, UnicodeDecodeError):
            return self._error(400, "Bad Request", "Malformed form data.")
        content = form.get("content", [""])[0]
        mode = form.get("mode", [""])[0]
        if mode != "":
            return self._error(400, "Bad Request", "Unsupported rendering mode.")
        if not content.strip():
            return self._error(400, "Bad Request", "Content must not be empty.")
        note_id = STORE.create(content, mode)
        self._send(
            302,
            "",
            "text/plain; charset=utf-8",
            {"Location": "/n/" + note_id},
        )

    def _drain(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if 0 < length <= MAX_BODY:
            self.rfile.read(length)

    def _not_allowed(self):
        self._drain()
        self._error(404, "Not Found", "The requested page was not found.")

    do_PUT = do_DELETE = do_PATCH = _not_allowed


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="TextDrop text sharing service")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args(argv)
    host = args.host if args.host is not None else os.environ.get("TEXTDROP_HOST", "")
    if args.port is not None:
        port = args.port
    else:
        env_port = os.environ.get("TEXTDROP_PORT")
        try:
            port = int(env_port) if env_port else 8080
        except ValueError:
            parser.error("invalid TEXTDROP_PORT: %r" % env_port)
    return host, port


def main(argv=None):
    host, port = parse_args(argv)
    ThreadingHTTPServer.allow_reuse_address = True
    ThreadingHTTPServer.daemon_threads = True
    server = ThreadingHTTPServer((host, port), Handler)
    print("TextDrop listening on %s:%d" % (host or "0.0.0.0", port), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
