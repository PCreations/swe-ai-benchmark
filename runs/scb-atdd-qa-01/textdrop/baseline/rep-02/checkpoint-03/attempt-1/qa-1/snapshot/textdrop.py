#!/usr/bin/env python3
"""TextDrop - a self-hosted text sharing service."""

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

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from markdown_render import render_markdown_meta  # noqa: E402

ID_ALPHABET = string.ascii_letters + string.digits
ID_LENGTH = 8
MAX_BODY = 10 * 1024 * 1024
MAX_DISCARD = 64 * 1024 * 1024
SUPPORTED_MODES = ("", "markdown")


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
BAD_PERCENT_RE = re.compile(r"%(?![0-9A-Fa-f]{2})")
NOTE_TEXT_RE = re.compile(r"^/n/([A-Za-z0-9]{1,64})/text$")


def page(title, body, full_title=None, head_extra=""):
    if full_title is None:
        full_title = title + " - TextDrop"
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "<title>" + html.escape(full_title, quote=False) + "</title>\n" + head_extra +
        "<style>body{font-family:sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem}"
        "pre{background:#f5f5f5;padding:1rem;overflow:auto}"
        "textarea{width:100%;font-family:monospace}"
        "table{border-collapse:collapse}th,td{border:1px solid #ccc;padding:.25rem .5rem}"
        "blockquote{border-left:4px solid #ccc;margin-left:0;padding-left:1rem;color:#555}"
        "code{background:#f5f5f5}"
        ".k,.kd,.kn,.kc,.kr,.kt{color:#008000;font-weight:bold}.s,.s1,.s2,.sb,.sd{color:#ba2121}"
        ".c,.c1,.cm,.ch{color:#408080;font-style:italic}.m,.mi,.mf{color:#666}"
        ".nf,.fm{color:#00f}.nc{color:#00f;font-weight:bold}.o,.ow{color:#666}</style>\n"
        "</head>\n<body>\n"
        '<header><a href="/">TextDrop</a></header>\n'
        "<main>\n" + body + "\n</main>\n</body>\n</html>\n"
    )


EDITOR_PAGE = page(
    "New note",
    '<h1>New note</h1>\n'
    '<form method="post" action="/submit" enctype="application/x-www-form-urlencoded">\n'
    '<p><textarea name="content" rows="20" cols="80" required></textarea></p>\n'
    '<p><label>Mode: <select name="mode">'
    '<option value="">Plain text</option>'
    '<option value="markdown">Markdown</option>'
    "</select></label></p>\n"
    '<p><button type="submit">Save</button></p>\n'
    "</form>",
)


def og_tags(title, preview):
    return (
        '<meta property="og:title" content="%s">\n'
        '<meta property="og:description" content="%s">\n'
        % (html.escape(title, quote=True), html.escape(preview, quote=True))
    )


def render_note(content, mode):
    """Return (body_html, title or None, preview)."""
    if mode == "markdown":
        rendered, title, preview = render_markdown_meta(content)
        return '<article class="markdown-body">\n' + rendered + "\n</article>", title, preview
    return "<pre><code>" + html.escape(content, quote=True) + "</code></pre>", None, ""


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
            inner, title, preview = render_note(note["content"], note["mode"])
            body = (
                '<p class="note-meta">Note ' + html.escape(note_id)
                + ' &middot; <a href="/n/' + note_id + '/text">Raw text</a></p>\n' + inner
            )
            shown = title if title is not None else "TextDrop"
            return self._html(200, page("Note " + note_id, body, full_title=shown,
                                        head_extra=og_tags(shown, preview)))
        return self._error(404, "Not Found", "The requested page was not found.")

    def do_HEAD(self):
        self.do_GET()

    # --- POST ----------------------------------------------------------
    def do_POST(self):
        path = self._path()
        if path not in ("/submit", "/render"):
            self._drain()
            return self._error(404, "Not Found", "The requested page was not found.")
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            raw = self._read_chunked()
            if raw is None:
                self.close_connection = True
                return self._error(400, "Bad Request", "Malformed chunked body.")
            if len(raw) > MAX_BODY:
                self.close_connection = True
                return self._error(413, "Payload Too Large", "The submission is too large.")
        else:
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                self.close_connection = True
                return self._error(400, "Bad Request", "Invalid Content-Length.")
            if length < 0:
                self.close_connection = True
                return self._error(400, "Bad Request", "Invalid Content-Length.")
            if length > MAX_BODY:
                self.close_connection = True
                self._discard(length)
                return self._error(413, "Payload Too Large", "The submission is too large.")
            raw = self.rfile.read(length) if length else b""
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype not in ("application/x-www-form-urlencoded", "application/json"):
            return self._error(
                400,
                "Bad Request",
                "Unsupported Content-Type; use application/x-www-form-urlencoded "
                "or application/json.",
            )
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return self._error(400, "Bad Request", "Submission must be valid UTF-8.")
        if ctype == "application/json":
            if text.startswith("\ufeff"):
                text = text[1:]
            try:
                data = json.loads(text)
            except (ValueError, RecursionError, MemoryError, TypeError):
                return self._error(400, "Bad Request", "Malformed JSON body.")
            if not isinstance(data, dict):
                return self._error(400, "Bad Request", "JSON body must be an object.")
            if "body" not in data:
                return self._error(400, "Bad Request", "Missing field 'body'.")
            content = data["body"]
            mode = data.get("mode", "")
            if not isinstance(content, str):
                return self._error(400, "Bad Request", "Field 'body' must be a string.")
            if not isinstance(mode, str):
                return self._error(400, "Bad Request", "Unsupported rendering mode.")
        else:
            if BAD_PERCENT_RE.search(text):
                return self._error(400, "Bad Request", "Malformed form body.")
            try:
                form = parse_qs(text, keep_blank_values=True, errors="strict")
            except UnicodeDecodeError:
                return self._error(400, "Bad Request", "Submission must be valid UTF-8.")
            except ValueError:
                return self._error(400, "Bad Request", "Malformed form body.")
            # Like common form handling, URL query values act as a fallback
            # for fields absent from the request body.
            try:
                query = parse_qs(urlsplit(self.path).query, keep_blank_values=True,
                                 errors="strict")
            except UnicodeDecodeError:
                return self._error(400, "Bad Request", "Submission must be valid UTF-8.")
            except ValueError:
                query = {}
            for key, values in query.items():
                form.setdefault(key, values)
            if "content" in form:
                content = form["content"][0]
            else:
                content = form.get("body", [""])[0]
            mode = form.get("mode", [""])[0]
        if not _valid_utf8(content) or not _valid_utf8(mode):
            return self._error(400, "Bad Request", "Submission must be valid UTF-8.")
        if mode not in SUPPORTED_MODES:
            return self._error(400, "Bad Request", "Unsupported rendering mode.")
        if not content.strip():
            return self._error(400, "Bad Request", "Content must not be empty.")
        if path == "/render":
            inner, title, preview = render_note(content, mode)
            shown = title if title is not None else "TextDrop"
            body = '<p class="note-meta">Preview (not saved)</p>\n' + inner
            return self._html(200, page("Preview", body, full_title=shown + " - Preview",
                                        head_extra=og_tags(shown, preview)))
        note_id = STORE.create(content, mode)
        self._send(
            302,
            "",
            "text/plain; charset=utf-8",
            {"Location": "/n/" + note_id},
        )

    def _read_chunked(self):
        parts = []
        total = 0
        try:
            while True:
                line = self.rfile.readline(65537)
                size = int(line.split(b";", 1)[0].strip(), 16)
                if size < 0:
                    return None
                if size == 0:
                    while True:
                        trailer = self.rfile.readline(65537)
                        if trailer in (b"\r\n", b"\n", b""):
                            break
                    if total > MAX_BODY:
                        return b"x" * (MAX_BODY + 1)
                    return b"".join(parts)
                total += size
                if total > MAX_BODY:
                    if total <= MAX_DISCARD:
                        self._discard(size)
                        self.rfile.readline(65537)
                        continue
                    return b"x" * (MAX_BODY + 1)
                parts.append(self.rfile.read(size))
                self.rfile.readline(65537)
        except (ValueError, OSError):
            return None

    def _discard(self, length):
        """Read and drop up to MAX_DISCARD bytes so the client can read our reply."""
        remaining = min(length, MAX_DISCARD)
        try:
            while remaining > 0:
                chunk = self.rfile.read(min(remaining, 65536))
                if not chunk:
                    break
                remaining -= len(chunk)
        except OSError:
            pass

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


def _valid_utf8(value):
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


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
