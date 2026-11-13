#!/usr/bin/env python3
"""TextDrop - a self-hosted text sharing service."""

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

ID_ALPHABET = string.ascii_letters + string.digits
ID_LENGTH = 8
NOTE_ID_RE = re.compile(r"^[A-Za-z0-9]{4,12}$")
MAX_BODY = 10 * 1024 * 1024


class Store:
    """SQLite-backed note storage."""

    def __init__(self, path):
        self.lock = threading.Lock()
        if path != ":memory:":
            d = os.path.dirname(os.path.abspath(path))
            os.makedirs(d, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        with self.lock:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS notes ("
                "id TEXT PRIMARY KEY, content TEXT NOT NULL, mode TEXT NOT NULL DEFAULT '',"
                "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )
            self.conn.commit()

    def create(self, content, mode=""):
        with self.lock:
            while True:
                nid = "".join(secrets.choice(ID_ALPHABET) for _ in range(ID_LENGTH))
                try:
                    self.conn.execute(
                        "INSERT INTO notes (id, content, mode) VALUES (?, ?, ?)",
                        (nid, content, mode),
                    )
                    self.conn.commit()
                    return nid
                except sqlite3.IntegrityError:
                    continue

    def get(self, nid):
        with self.lock:
            row = self.conn.execute(
                "SELECT content FROM notes WHERE id = ?", (nid,)
            ).fetchone()
        return row[0] if row else None


def page(title, body):
    return (
        "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n"
        "<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        f"<title>{html.escape(title)}</title>\n"
        "<style>body{font-family:sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem}"
        "pre{background:#f4f4f4;padding:1rem;overflow:auto}"
        "textarea{width:100%;font-family:monospace}</style>\n"
        "</head>\n<body>\n"
        f"{body}\n</body>\n</html>\n"
    )


EDITOR_HTML = page(
    "TextDrop",
    "<h1>TextDrop</h1>\n"
    "<form method=\"post\" action=\"/submit\" enctype=\"application/x-www-form-urlencoded\">\n"
    "<textarea name=\"content\" rows=\"20\" required></textarea>\n"
    "<input type=\"hidden\" name=\"mode\" value=\"\">\n"
    "<p><button type=\"submit\">Submit</button></p>\n"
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
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    # --- helpers -------------------------------------------------------
    def send(self, code, body, ctype, headers=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_html(self, code, body, headers=None):
        self.send(code, body, "text/html; charset=utf-8", headers)

    def send_error_page(self, code, title, message, headers=None):
        self.send_html(code, status_page(code, title, message), headers)

    def not_found(self):
        self.send_error_page(404, "Not Found", "The requested page could not be found.")

    def path_only(self):
        return urlsplit(self.path).path

    # --- routing -------------------------------------------------------
    def do_GET(self):
        path = self.path_only()
        if path in ("/", "/submit"):
            return self.send_html(200, EDITOR_HTML)
        if path == "/health":
            return self.send(200, json.dumps({"status": "active"}), "application/json")
        m = re.match(r"^/n/([^/]+)(/text)?$", path)
        if m:
            nid, raw = m.group(1), m.group(2)
            content = self.server.store.get(nid) if NOTE_ID_RE.match(nid) else None
            if content is None:
                return self.send_error_page(404, "Not Found", "That note does not exist.")
            if raw:
                return self.send(200, content, "text/plain; charset=utf-8")
            body = (
                f"<h1>Note {html.escape(nid)}</h1>\n"
                f"<p><a href=\"/n/{nid}/text\">Raw</a> | <a href=\"/\">New note</a></p>\n"
                f"<pre><code>{html.escape(content, quote=True)}</code></pre>"
            )
            return self.send_html(200, page(f"Note {nid}", body))
        return self.not_found()

    do_HEAD = do_GET

    def do_POST(self):
        path = self.path_only()
        if path != "/submit":
            self.discard_body()
            return self.not_found()
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            self.close_connection = True
            return self.send_error_page(400, "Bad Request", "Invalid request body.")
        raw = self.rfile.read(length) if length else b""
        try:
            form = parse_qs(raw.decode("utf-8"), keep_blank_values=True, strict_parsing=False)
        except UnicodeDecodeError:
            return self.send_error_page(400, "Bad Request", "Request body must be UTF-8.")
        content = form.get("content", [""])[0]
        mode = form.get("mode", [""])[0]
        if mode != "":
            return self.send_error_page(400, "Bad Request", "Unsupported rendering mode.")
        if not content.strip():
            return self.send_error_page(400, "Bad Request", "Content must not be empty.")
        nid = self.server.store.create(content, mode)
        location = f"/n/{nid}"
        body = status_page(302, "Found", f"Note created at {location}")
        self.send_html(302, body, {"Location": location})

    def discard_body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if 0 < length <= MAX_BODY:
            self.rfile.read(length)

    def _other(self):
        self.discard_body()
        self.not_found()

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _other


class TextDropServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main(argv=None):
    parser = argparse.ArgumentParser(description="TextDrop text sharing service")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--db", default=None, help="SQLite database path")
    args = parser.parse_args(argv)

    host = args.host if args.host is not None else os.environ.get("TEXTDROP_HOST", "")
    port = args.port if args.port is not None else int(os.environ.get("TEXTDROP_PORT") or 8080)
    db = args.db or os.environ.get("TEXTDROP_DB") or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "data", "textdrop.db"
    )

    server = TextDropServer((host, port), Handler)
    server.store = Store(db)
    sys.stderr.write(f"TextDrop listening on {host or '0.0.0.0'}:{port}\n")
    sys.stderr.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
