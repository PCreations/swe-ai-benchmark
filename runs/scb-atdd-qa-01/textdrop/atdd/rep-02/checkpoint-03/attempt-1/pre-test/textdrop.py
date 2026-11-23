"""TextDrop: a self-hosted plain-text / markdown sharing service."""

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
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import mdrender

DEFAULT_PORT = 8080
DEFAULT_HOST = ""  # all interfaces
ID_ALPHABET = string.ascii_letters + string.digits
ID_LENGTH = 8
MAX_BODY = 10 * 1024 * 1024
SUPPORTED_MODES = ("", "markdown")

NOTE_RE = re.compile(r"^/n/([A-Za-z0-9]{1,64})$")
NOTE_TEXT_RE = re.compile(r"^/n/([A-Za-z0-9]{1,64})/text$")


# ---------------------------------------------------------------- storage

class NoteStore:
    def __init__(self, path):
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        with self._lock:
            self._conn.execute(
                "CREATE TABLE IF NOT EXISTS notes ("
                " id TEXT PRIMARY KEY,"
                " content TEXT NOT NULL,"
                " mode TEXT NOT NULL DEFAULT '')"
            )
            self._conn.commit()

    def create(self, content, mode=""):
        with self._lock:
            while True:
                note_id = "".join(secrets.choice(ID_ALPHABET) for _ in range(ID_LENGTH))
                try:
                    self._conn.execute(
                        "INSERT INTO notes (id, content, mode) VALUES (?, ?, ?)",
                        (note_id, content, mode),
                    )
                    self._conn.commit()
                    return note_id
                except sqlite3.IntegrityError:
                    continue

    def get(self, note_id):
        with self._lock:
            row = self._conn.execute(
                "SELECT content, mode FROM notes WHERE id = ?", (note_id,)
            ).fetchone()
        return (row[0], row[1]) if row else None


# ---------------------------------------------------------------- templates

def page(title, body):
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{html.escape(title)} - TextDrop</title>\n"
        "<style>body{font-family:sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem}"
        "textarea{width:100%;min-height:20rem;font-family:monospace}"
        "pre{background:#f4f4f4;padding:1rem;overflow:auto}"
        "table{border-collapse:collapse}th,td{border:1px solid #ccc;padding:.25rem .5rem}"
        "blockquote{border-left:4px solid #ccc;margin-left:0;padding-left:1rem;color:#555}"
        + mdrender.HIGHLIGHT_CSS.replace("\n", "") +
        "</style>\n"
        "</head>\n<body>\n"
        f"{body}\n"
        "</body>\n</html>\n"
    )


EDITOR_PAGE = page(
    "New note",
    '<h1><a href="/">TextDrop</a></h1>\n'
    '<form method="post" action="/submit" enctype="application/x-www-form-urlencoded">\n'
    '<textarea name="content" required placeholder="Paste or type your text here"></textarea>\n'
    '<p><label>Format: <select name="mode">'
    '<option value="" selected>Plain text</option>'
    '<option value="markdown">Markdown</option>'
    "</select></label></p>\n"
    '<p><button type="submit">Save</button></p>\n'
    "</form>",
)


def status_page(status, message):
    phrase = HTTPStatus(status).phrase
    return page(
        f"{status} {phrase}",
        f"<h1>{status} {html.escape(phrase)}</h1>\n"
        f"<p>{html.escape(message)}</p>\n"
        '<p><a href="/">Back to the editor</a></p>',
    )


def note_page(note_id, content, mode=""):
    if mode == "markdown":
        rendered = f'<div class="markdown">\n{mdrender.render(content)}\n</div>'
    else:
        rendered = f"<pre><code>{html.escape(content, quote=True)}</code></pre>"
    return page(
        f"Note {note_id}",
        '<header><p><a href="/">TextDrop</a> | '
        f'<a href="/n/{note_id}/text">Raw text</a></p></header>\n'
        f"{rendered}",
    )


# ---------------------------------------------------------------- handler

class Handler(BaseHTTPRequestHandler):
    server_version = "TextDrop/1.0"
    store = None  # set at startup

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, status, body, content_type, headers=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _html(self, status, body, headers=None):
        self._send(status, body, "text/html; charset=utf-8", headers)

    def _error(self, status, message):
        self._html(status, status_page(status, message))

    def _path(self):
        return urlsplit(self.path).path

    def do_GET(self):
        path = self._path()
        if path in ("/", "/submit"):
            return self._html(200, EDITOR_PAGE)
        if path == "/health":
            return self._send(200, json.dumps({"status": "active"}, separators=(",", ":")), "application/json")
        m = NOTE_RE.match(path)
        if m:
            note = self.store.get(m.group(1))
            if note is None:
                return self._error(404, "Note not found.")
            return self._html(200, note_page(m.group(1), *note))
        m = NOTE_TEXT_RE.match(path)
        if m:
            note = self.store.get(m.group(1))
            if note is None:
                return self._error(404, "Note not found.")
            return self._send(200, note[0], "text/plain; charset=utf-8")
        return self._error(404, "The requested page does not exist.")

    do_HEAD = do_GET

    def do_POST(self):
        if self._path() != "/submit":
            return self._error(404, "The requested page does not exist.")
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._error(400, "Invalid Content-Length.")
        if length < 0:
            return self._error(400, "Invalid Content-Length.")
        if length > MAX_BODY:
            return self._error(413, "Submission is too large.")
        raw = self.rfile.read(length) if length else b""
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype not in ("application/x-www-form-urlencoded", "application/json"):
            return self._error(
                400, "Submissions must be application/x-www-form-urlencoded or application/json."
            )
        try:
            text = raw.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            return self._error(400, "Submission is not valid UTF-8.")
        if ctype == "application/json":
            try:
                data = json.loads(text)
            except ValueError:
                return self._error(400, "Submission is not valid JSON.")
            if not isinstance(data, dict):
                return self._error(400, "JSON submission must be an object.")
            content = data.get("body")
            mode = data.get("mode")
            if content is None:
                content = ""
            if mode is None:
                mode = ""
            if not isinstance(content, str) or not isinstance(mode, str):
                return self._error(400, "Fields 'body' and 'mode' must be strings.")
        else:
            try:
                fields = parse_qs(
                    text, keep_blank_values=True, strict_parsing=False, errors="strict",
                )
            except (UnicodeDecodeError, ValueError):
                return self._error(400, "Submission is not valid UTF-8.")
            content = fields.get("content", [""])[0]
            mode = fields.get("mode", [""])[0]
        try:
            content.encode("utf-8")
            mode.encode("utf-8")
        except UnicodeEncodeError:
            return self._error(400, "Submission is not valid UTF-8.")
        if mode not in SUPPORTED_MODES:
            return self._error(400, "Unsupported rendering mode.")
        if not content.strip():
            return self._error(400, "Content must not be empty.")
        note_id = self.store.create(content, mode)
        self._send(302, "", "text/plain; charset=utf-8", {"Location": f"/n/{note_id}"})

    def _not_found_any(self):
        self._error(404, "The requested page does not exist.")

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _not_found_any


# ---------------------------------------------------------------- main

def parse_args(argv):
    parser = argparse.ArgumentParser(description="TextDrop text sharing service")
    parser.add_argument("--host", default=None, help="address to bind (default: all interfaces)")
    parser.add_argument("--port", type=int, default=None, help="port to listen on (default: 8080)")
    args = parser.parse_args(argv)

    host = args.host
    if host is None:
        host = os.environ.get("TEXTDROP_HOST", DEFAULT_HOST)
    port = args.port
    if port is None:
        env_port = os.environ.get("TEXTDROP_PORT")
        if env_port:
            try:
                port = int(env_port)
            except ValueError:
                parser.error(f"invalid TEXTDROP_PORT: {env_port!r}")
        else:
            port = DEFAULT_PORT
    if not 0 <= port <= 65535:
        parser.error(f"port out of range: {port}")
    return host, port


def main(argv=None):
    host, port = parse_args(sys.argv[1:] if argv is None else argv)
    Handler.store = NoteStore(os.environ.get("TEXTDROP_DB", ":memory:"))
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    print(f"TextDrop listening on {host or '0.0.0.0'}:{port}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
