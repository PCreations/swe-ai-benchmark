#!/usr/bin/env python3
"""TextDrop - a self-hosted text sharing service (stdlib only)."""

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
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from mdrender import render_markdown_meta

ID_ALPHABET = string.ascii_letters + string.digits
ID_LENGTH = 8
NOTE_ID_RE = re.compile(r"^[A-Za-z0-9]{4,12}$")
MAX_BODY = 10 * 1024 * 1024
VALID_MODES = ("", "markdown")


def _is_valid_utf8_text(s):
    try:
        s.encode("utf-8")
    except UnicodeEncodeError:  # lone surrogates, e.g. from JSON escapes
        return False
    return True


class Store:
    """SQLite-backed note store."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        if path != ":memory:":
            d = os.path.dirname(os.path.abspath(path))
            os.makedirs(d, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        with self.lock:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS notes ("
                "id TEXT PRIMARY KEY, content TEXT NOT NULL, mode TEXT NOT NULL,"
                " created REAL NOT NULL)"
            )
            self.conn.commit()

    def create(self, content, mode=""):
        with self.lock:
            while True:
                nid = "".join(secrets.choice(ID_ALPHABET) for _ in range(ID_LENGTH))
                try:
                    self.conn.execute(
                        "INSERT INTO notes (id, content, mode, created) VALUES (?, ?, ?, ?)",
                        (nid, content, mode, time.time()),
                    )
                    self.conn.commit()
                    return nid
                except sqlite3.IntegrityError:
                    continue

    def get(self, nid):
        with self.lock:
            row = self.conn.execute(
                "SELECT content, mode FROM notes WHERE id = ?", (nid,)
            ).fetchone()
        return row

    def count(self):
        with self.lock:
            return self.conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]


def page(title, body, exact_title=False, head_extra=""):
    if not exact_title:
        title = "%s - TextDrop" % title
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "<title>%s</title>\n%s"
        "<style>body{font-family:sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem}"
        "textarea{width:100%%;min-height:20rem;font-family:monospace}"
        "pre{background:#f4f4f4;padding:1rem;overflow:auto;white-space:pre-wrap}</style>\n"
        "</head>\n<body>\n"
        '<header><a href="/">TextDrop</a></header>\n'
        "<main>\n%s\n</main>\n</body>\n</html>\n"
    ) % (html.escape(title), head_extra, body)


EDITOR_HTML = page(
    "New note",
    '<h1>New note</h1>\n'
    '<form method="post" action="/submit" enctype="application/x-www-form-urlencoded">\n'
    '<textarea name="content" required placeholder="Paste or type your text here"></textarea>\n'
    '<p><label>Mode <select name="mode">'
    '<option value="">Plain text</option>'
    '<option value="markdown">Markdown</option>'
    '</select></label></p>\n'
    '<p><button type="submit">Save</button></p>\n'
    "</form>",
)


def render_page(content, mode, nid=None):
    """Render a note (stored when nid is given, else an ephemeral preview)."""
    if mode == "markdown":
        rendered, title, preview = render_markdown_meta(content)
        main = '<article class="markdown">\n%s\n</article>' % rendered
    else:
        title, preview = None, ""
        main = "<pre><code>%s</code></pre>" % html.escape(content, quote=True)
    og_title = title or "TextDrop"
    page_title = og_title if nid else "%s - Preview" % og_title
    head = (
        '<meta property="og:title" content="%s">\n'
        '<meta property="og:description" content="%s">\n'
        % (html.escape(og_title, quote=True), html.escape(preview, quote=True))
    )
    if nid:
        # The note's own headings come from the markdown, so the page
        # chrome avoids adding another heading element.
        meta = ('<p class="note-meta">Note %s &middot; '
                '<a href="/n/%s/text">Raw text</a></p>\n' % (nid, nid))
    else:
        meta = '<p class="note-meta">Preview &middot; not saved</p>\n'
    return page(page_title, meta + main, exact_title=True, head_extra=head)


def error_page(status, title, message):
    return page(
        "%d %s" % (status, title),
        "<h1>%d %s</h1>\n<p>%s</p>\n<p><a href=\"/\">Back to editor</a></p>"
        % (status, html.escape(title), html.escape(message)),
    )


class Handler(BaseHTTPRequestHandler):
    server_version = "TextDrop/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    # --- helpers -------------------------------------------------------
    def send(self, status, body, ctype, headers=None, head_only=False):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    def send_html(self, status, body, **kw):
        self.send(status, body, "text/html; charset=utf-8", **kw)

    def send_error_page(self, status, title, message, headers=None, head_only=False):
        self.send_html(status, error_page(status, title, message),
                       headers=headers, head_only=head_only)

    def not_found(self, head_only=False):
        self.send_error_page(404, "Not Found",
                             "The page you requested does not exist.",
                             head_only=head_only)

    # --- methods -------------------------------------------------------
    def do_GET(self, head_only=False):
        path = urlsplit(self.path).path
        store = self.server.store
        if path in ("/", "/submit"):
            return self.send_html(200, EDITOR_HTML, head_only=head_only)
        if path == "/health":
            body = json.dumps({"status": "active", "notes": store.count()})
            return self.send(200, body, "application/json", head_only=head_only)
        m = re.match(r"^/n/([^/]+)(/text)?$", path)
        if m:
            nid, raw = m.group(1), m.group(2)
            row = store.get(nid) if NOTE_ID_RE.match(nid) else None
            if row is None:
                return self.not_found(head_only)
            content = row[0]
            if raw:
                return self.send(200, content, "text/plain; charset=utf-8",
                                 head_only=head_only)
            return self.send_html(200, render_page(content, row[1], nid),
                                  head_only=head_only)
        return self.not_found(head_only)

    def do_HEAD(self):
        return self.do_GET(head_only=True)

    def do_POST(self):
        path = urlsplit(self.path).path
        if path not in ("/submit", "/render"):
            self._drain()
            return self.not_found()
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            self.close_connection = True
            return self.send_error_page(400 if length < 0 else 413,
                                        "Bad Request" if length < 0 else "Payload Too Large",
                                        "Invalid request body.")
        raw = self.rfile.read(length) if length else b""
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype not in ("application/x-www-form-urlencoded", "application/json"):
            return self.send_error_page(
                400, "Bad Request",
                "Unsupported Content-Type; use application/x-www-form-urlencoded "
                "or application/json.")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return self.send_error_page(400, "Bad Request", "Content must be valid UTF-8.")
        if ctype == "application/json":
            try:
                data = json.loads(text) if text.strip() else None
            except ValueError:
                return self.send_error_page(400, "Bad Request", "Malformed JSON body.")
            if not isinstance(data, dict):
                return self.send_error_page(400, "Bad Request",
                                            "JSON body must be an object.")
            content = data.get("body", "")
            mode = data.get("mode", "")
            if content is None:
                content = ""
            if mode is None:
                mode = ""
            if not isinstance(content, str) or not isinstance(mode, str):
                return self.send_error_page(400, "Bad Request",
                                            "Fields 'body' and 'mode' must be strings.")
        else:
            try:
                fields = parse_qs(text, keep_blank_values=True, strict_parsing=False,
                                  encoding="utf-8", errors="strict")
            except UnicodeDecodeError:
                return self.send_error_page(400, "Bad Request",
                                            "Content must be valid UTF-8.")
            except ValueError:
                return self.send_error_page(400, "Bad Request", "Malformed form data.")
            content = fields.get("content", [""])[0]
            mode = fields.get("mode", [""])[0]
        if not _is_valid_utf8_text(content) or not _is_valid_utf8_text(mode):
            return self.send_error_page(400, "Bad Request", "Content must be valid UTF-8.")
        if mode not in VALID_MODES:
            return self.send_error_page(400, "Bad Request",
                                        "Unsupported rendering mode.")
        if not content.strip():
            return self.send_error_page(400, "Bad Request",
                                        "Content must not be empty.")
        if path == "/render":
            return self.send_html(200, render_page(content, mode))
        nid = self.server.store.create(content, mode)
        loc = "/n/%s" % nid
        self.send_html(302, page("Redirecting",
                                 '<p>Redirecting to <a href="%s">%s</a></p>' % (loc, loc)),
                       headers={"Location": loc})

    def _drain(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if 0 < length <= MAX_BODY:
                self.rfile.read(length)
            elif length:
                self.close_connection = True
        except ValueError:
            self.close_connection = True

    def _other(self):
        self._drain()
        self.not_found()

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _other


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="TextDrop text sharing service")
    p.add_argument("--host", default=None)
    p.add_argument("--port", type=int, default=None)
    p.add_argument("--db", default=None, help="SQLite database path")
    a = p.parse_args(argv)
    host = a.host if a.host is not None else os.environ.get("TEXTDROP_HOST", "")
    port = a.port
    if port is None:
        env = os.environ.get("TEXTDROP_PORT")
        port = int(env) if env else 8080
    db = a.db or os.environ.get("TEXTDROP_DB") or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "data", "textdrop.db")
    return host, port, db


def main(argv=None):
    host, port, db = parse_args(argv)
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    server.store = Store(db)
    sys.stderr.write("TextDrop listening on %s:%d\n" % (host or "0.0.0.0", port))
    sys.stderr.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
