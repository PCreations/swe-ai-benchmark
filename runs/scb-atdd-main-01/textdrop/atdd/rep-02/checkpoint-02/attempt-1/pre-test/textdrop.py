"""TextDrop: a self-hosted text sharing service (stdlib only)."""

import argparse
import html
import json
import os
import re
import secrets
import sqlite3
import string
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

DEFAULT_PORT = 8080
ID_ALPHABET = string.ascii_letters + string.digits
ID_LENGTH = 8
NOTE_RE = re.compile(r"^/n/([a-zA-Z0-9]{1,64})$")
NOTE_TEXT_RE = re.compile(r"^/n/([a-zA-Z0-9]{1,64})/text$")
MAX_BODY = 10 * 1024 * 1024


class Store:
    """SQLite-backed note storage."""

    def __init__(self, path):
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS notes (id TEXT PRIMARY KEY, content TEXT NOT NULL)"
        )
        self._db.commit()

    def create(self, content):
        with self._lock:
            while True:
                note_id = "".join(secrets.choice(ID_ALPHABET) for _ in range(ID_LENGTH))
                try:
                    self._db.execute(
                        "INSERT INTO notes (id, content) VALUES (?, ?)", (note_id, content)
                    )
                    self._db.commit()
                    return note_id
                except sqlite3.IntegrityError:
                    continue

    def get(self, note_id):
        with self._lock:
            row = self._db.execute(
                "SELECT content FROM notes WHERE id = ?", (note_id,)
            ).fetchone()
        return row[0] if row else None


def page(title, body):
    return (
        "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n"
        "<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        f"<title>{html.escape(title)} - TextDrop</title>\n"
        "<style>body{font-family:sans-serif;max-width:60em;margin:2em auto;padding:0 1em}"
        "textarea{width:100%;min-height:20em;font-family:monospace}"
        "pre{background:#f4f4f4;padding:1em;overflow:auto}</style>\n"
        "</head>\n<body>\n"
        f"{body}\n"
        "</body>\n</html>\n"
    )


EDITOR_PAGE = page(
    "New note",
    "<h1>TextDrop</h1>\n"
    "<form action=\"/submit\" method=\"post\" enctype=\"application/x-www-form-urlencoded\">\n"
    "<textarea name=\"content\" required></textarea>\n"
    "<input type=\"hidden\" name=\"mode\" value=\"\">\n"
    "<p><button type=\"submit\">Save</button></p>\n"
    "</form>",
)


def status_page(code, title, message):
    return page(
        f"{code} {title}",
        f"<h1>{code} {html.escape(title)}</h1>\n<p>{html.escape(message)}</p>\n"
        "<p><a href=\"/\">Back to editor</a></p>",
    )


class Handler(BaseHTTPRequestHandler):
    server_version = "TextDrop/1.0"
    store = None  # set at startup

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, code, body, content_type, extra_headers=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _html(self, code, body, extra_headers=None):
        self._send(code, body, "text/html; charset=utf-8", extra_headers)

    def _error(self, code, title, message):
        self._html(code, status_page(code, title, message))

    def _not_found(self):
        self._error(404, "Not Found", "The page you requested does not exist.")

    def do_GET(self):
        path = urlsplit(self.path).path
        if path in ("/", "/submit"):
            return self._html(200, EDITOR_PAGE)
        if path == "/health":
            return self._send(200, json.dumps({"status": "active"}), "application/json")
        m = NOTE_RE.match(path)
        if m:
            content = self.store.get(m.group(1))
            if content is None:
                return self._not_found()
            body = (
                "<h1>Note " + html.escape(m.group(1)) + "</h1>\n"
                "<p><a href=\"/n/" + m.group(1) + "/text\">Raw text</a> | "
                "<a href=\"/\">New note</a></p>\n"
                "<pre><code>" + html.escape(content, quote=True) + "</code></pre>"
            )
            return self._html(200, page("Note " + m.group(1), body))
        m = NOTE_TEXT_RE.match(path)
        if m:
            content = self.store.get(m.group(1))
            if content is None:
                return self._not_found()
            return self._send(200, content, "text/plain; charset=utf-8")
        return self._not_found()

    do_HEAD = do_GET

    def do_POST(self):
        path = urlsplit(self.path).path
        if path != "/submit":
            return self._not_found()
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            return self._error(400, "Bad Request", "Invalid request body.")
        raw = self.rfile.read(length) if length else b""
        try:
            fields = parse_qs(
                raw.decode("utf-8"), keep_blank_values=True, strict_parsing=False,
                encoding="utf-8", errors="strict",
            )
        except (UnicodeDecodeError, ValueError):
            return self._error(400, "Bad Request", "The submission could not be decoded.")
        content = fields.get("content", [""])[0]
        mode = fields.get("mode", [""])[0]
        if mode != "":
            return self._error(400, "Bad Request", "Unsupported rendering mode.")
        if not content.strip():
            return self._error(400, "Bad Request", "Content must not be empty.")
        note_id = self.store.create(content)
        self._send(302, "", "text/plain; charset=utf-8", {"Location": f"/n/{note_id}"})


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="TextDrop text sharing service")
    parser.add_argument("--host", default=None, help="address to bind (default: all interfaces)")
    parser.add_argument("--port", type=int, default=None, help="port to listen on (default: 8080)")
    args = parser.parse_args(argv)
    host = args.host if args.host is not None else os.environ.get("TEXTDROP_HOST", "")
    if args.port is not None:
        port = args.port
    else:
        env_port = os.environ.get("TEXTDROP_PORT")
        try:
            port = int(env_port) if env_port else DEFAULT_PORT
        except ValueError:
            parser.error(f"invalid TEXTDROP_PORT: {env_port!r}")
    return host, port


def main(argv=None):
    host, port = parse_args(argv)
    Handler.store = Store(os.path.join(os.getcwd(), "textdrop.db"))
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    print(f"TextDrop listening on {host or '0.0.0.0'}:{port}", file=sys.stderr, flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
