"""TextDrop: a self-hosted text sharing service."""

import argparse
import html
import json
import os
import secrets
import string
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

from textdrop_markdown import render_document

DEFAULT_PORT = 8080
ID_ALPHABET = string.ascii_letters + string.digits
ID_LENGTH = 8
MAX_BODY = 10 * 1024 * 1024


class RenderedNote:
    """A note's source plus its rendered HTML (None for plain text) and metadata."""

    __slots__ = ("content", "rendered", "title", "preview")

    def __init__(self, content, rendered=None, title=None, preview=""):
        self.content = content
        self.rendered = rendered
        self.title = title
        self.preview = preview


def render_note(content, mode=""):
    if mode == "markdown":
        rendered, title, preview = render_document(content)
        return RenderedNote(content, rendered, title, preview)
    return RenderedNote(content)


class NoteStore:
    """Thread-safe in-memory note storage."""

    def __init__(self):
        self._notes = {}
        self._lock = threading.Lock()

    def add(self, content, mode=""):
        doc = render_note(content, mode)
        with self._lock:
            while True:
                note_id = "".join(secrets.choice(ID_ALPHABET) for _ in range(ID_LENGTH))
                if note_id not in self._notes:
                    self._notes[note_id] = doc
                    return note_id

    def get(self, note_id):
        with self._lock:
            return self._notes.get(note_id)


def page(title, body, og=None):
    og_tags = ""
    if og is not None:
        og_title, og_desc = og
        og_tags = (
            f'<meta property="og:title" content="{html.escape(og_title, quote=True)}">\n'
            f'<meta property="og:description" content="{html.escape(og_desc, quote=True)}">\n'
        )
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        f"<title>{html.escape(title)}</title>\n"
        f"{og_tags}"
        "<style>body{font-family:sans-serif;max-width:60em;margin:2em auto;padding:0 1em}"
        "textarea{width:100%;font-family:monospace}"
        "pre{background:#f4f4f4;padding:1em;overflow:auto}</style>\n"
        "</head>\n<body>\n"
        f"{body}\n"
        "</body>\n</html>\n"
    )


EDITOR_PAGE = page(
    "TextDrop",
    '<h1>TextDrop</h1>\n'
    '<form action="/submit" method="post" enctype="application/x-www-form-urlencoded">\n'
    '<textarea name="content" rows="20" cols="80" required></textarea>\n'
    '<input type="hidden" name="mode" value="">\n'
    '<p><button type="submit">Save</button></p>\n'
    "</form>",
)


def status_page(code, message):
    return page(
        f"{code} - TextDrop",
        f"<h1>{code}</h1>\n<p>{html.escape(message)}</p>\n<p><a href=\"/\">Back to editor</a></p>",
    )


def _main_html(note):
    if note.rendered is None:
        return f"<pre><code>{html.escape(note.content, quote=True)}</code></pre>"
    return f'<article class="markdown">\n{note.rendered}\n</article>'


def _og(note):
    return (note.title or "TextDrop", note.preview or "")


def note_page(note_id, note):
    return page(
        note.title or "TextDrop",
        f'<p class="note-nav">Note {html.escape(note_id)} | '
        f"<a href=\"/n/{note_id}/text\">Raw text</a> | <a href=\"/\">New note</a></p>\n"
        f"{_main_html(note)}",
        og=_og(note),
    )


def preview_page(note):
    title = f"{note.title} - Preview" if note.title else "TextDrop - Preview"
    return page(
        title,
        '<p class="note-nav">Preview (not saved) | <a href="/">New note</a></p>\n'
        f"{_main_html(note)}",
        og=_og(note),
    )


class Handler(BaseHTTPRequestHandler):
    server_version = "TextDrop/1.0"
    protocol_version = "HTTP/1.1"
    store = None  # set at startup

    def log_message(self, format, *args):  # noqa: A002
        sys.stderr.write("%s - %s\n" % (self.address_string(), format % args))

    # ------------------------------------------------------------ helpers
    def _send(self, code, content_type, body, headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _html(self, code, body, headers=None):
        self._send(code, "text/html; charset=utf-8", body, headers)

    def _error(self, code, message):
        self._html(code, status_page(code, message))

    def _not_found(self):
        self._error(404, "The page you requested could not be found.")

    def _path(self):
        return urlsplit(self.path).path

    # ------------------------------------------------------------ routes
    def do_GET(self):
        path = self._path()
        if path in ("/", "/submit"):
            return self._html(200, EDITOR_PAGE)
        if path == "/health":
            return self._send(200, "application/json", json.dumps({"status": "active"}))
        parts = path.split("/")
        # "/n/{id}" -> ["", "n", id]; "/n/{id}/text" -> ["", "n", id, "text"]
        if len(parts) in (3, 4) and parts[1] == "n" and parts[2]:
            if len(parts) == 4 and parts[3] != "text":
                return self._not_found()
            note = self.store.get(parts[2])
            if note is None:
                return self._error(404, "Note not found.")
            if len(parts) == 3:
                return self._html(200, note_page(parts[2], note))
            return self._send(200, "text/plain; charset=utf-8", note.content)
        return self._not_found()

    def do_HEAD(self):
        self.do_GET()

    def do_POST(self):
        path = self._path()
        if path not in ("/submit", "/render"):
            self._discard_body()
            return self._not_found()
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._error(400, "Invalid Content-Length.")
        if length < 0 or length > MAX_BODY:
            self.close_connection = True
            return self._error(400, "Request body too large.")
        raw = self.rfile.read(length) if length else b""
        media_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if media_type not in ("application/x-www-form-urlencoded", "application/json"):
            return self._error(
                400,
                "Unsupported Content-Type; use application/x-www-form-urlencoded or application/json.",
            )
        try:
            text = raw.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            return self._error(400, "Content must be valid UTF-8.")
        if media_type == "application/json":
            try:
                data = json.loads(text)
            except ValueError:
                return self._error(400, "Malformed JSON.")
            if not isinstance(data, dict):
                return self._error(400, "JSON body must be an object.")
            content = data.get("body")
            mode = data.get("mode")
            if content is None:
                content = ""
            if mode is None:
                mode = ""
            if not isinstance(content, str) or not isinstance(mode, str):
                return self._error(400, "JSON fields 'body' and 'mode' must be strings.")
            try:
                content.encode("utf-8")  # rejects lone surrogates from \u escapes
            except UnicodeEncodeError:
                return self._error(400, "Content must be valid UTF-8.")
        else:
            try:
                fields = dict(parse_qsl(text, keep_blank_values=True, errors="strict"))
            except UnicodeDecodeError:
                return self._error(400, "Content must be valid UTF-8.")
            except ValueError:
                return self._error(400, "Malformed form data.")
            content = fields.get("content", "")
            mode = fields.get("mode", "")
        if mode not in ("", "markdown"):
            return self._error(400, "Unsupported rendering mode.")
        if not content.strip():
            return self._error(400, "Content must not be empty.")
        if path == "/render":
            return self._html(200, preview_page(render_note(content, mode)))
        note_id = self.store.add(content, mode)
        self._send(
            302,
            "text/html; charset=utf-8",
            page("Redirecting", f'<p><a href="/n/{note_id}">/n/{note_id}</a></p>'),
            {"Location": f"/n/{note_id}"},
        )

    def _discard_body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if 0 < length <= MAX_BODY:
            self.rfile.read(length)
        elif length:
            self.close_connection = True

    def _other(self):
        self._discard_body()
        self._not_found()

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _other


def parse_config(argv=None, environ=None):
    environ = os.environ if environ is None else environ
    parser = argparse.ArgumentParser(description="TextDrop text sharing service")
    parser.add_argument("--host", default=None, help="address to bind (default: all interfaces)")
    parser.add_argument("--port", type=int, default=None, help="port to listen on (default: 8080)")
    args = parser.parse_args(argv)

    host = args.host if args.host is not None else environ.get("TEXTDROP_HOST", "")
    if args.port is not None:
        port = args.port
    else:
        env_port = environ.get("TEXTDROP_PORT")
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
    host, port = parse_config(argv)
    Handler.store = NoteStore()
    ThreadingHTTPServer.allow_reuse_address = True
    ThreadingHTTPServer.daemon_threads = True
    httpd = ThreadingHTTPServer((host, port), Handler)
    print(f"TextDrop listening on {host or '0.0.0.0'}:{port}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
