"""TextDrop: a small self-hosted text sharing service."""

import argparse
import html
import json
import os
import re
import secrets
import string
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote_to_bytes, urlsplit

from mdrender import render_document

DEFAULT_PORT = 8080
ID_ALPHABET = string.ascii_letters + string.digits
ID_LENGTH = 8
ID_RE = re.compile(r"^[a-zA-Z0-9]{4,12}$")
NOTE_RE = re.compile(r"^/n/([^/]+)$")
NOTE_TEXT_RE = re.compile(r"^/n/([^/]+)/text$")
MAX_BODY = 10 * 1024 * 1024
MODES = ("", "markdown")
FORM_TYPE = "application/x-www-form-urlencoded"
JSON_TYPE = "application/json"


class BadRequest(Exception):
    pass


class NoteStore:
    """File-backed note storage; one UTF-8 file per note."""

    def __init__(self, directory):
        self.directory = os.path.abspath(directory)
        os.makedirs(self.directory, exist_ok=True)
        self._lock = threading.Lock()

    def _path(self, note_id):
        return os.path.join(self.directory, note_id + ".txt")

    def _meta_path(self, note_id):
        return os.path.join(self.directory, note_id + ".meta.json")

    def create(self, content, mode=""):
        data = content.encode("utf-8")
        with self._lock:
            while True:
                note_id = "".join(secrets.choice(ID_ALPHABET) for _ in range(ID_LENGTH))
                try:
                    fd = os.open(self._path(note_id), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
                except FileExistsError:
                    continue
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                if mode:
                    with open(self._meta_path(note_id), "w", encoding="utf-8") as f:
                        json.dump({"mode": mode}, f)
                return note_id

    def get(self, note_id):
        if not ID_RE.match(note_id):
            return None
        try:
            with open(self._path(note_id), "rb") as f:
                return f.read().decode("utf-8")
        except FileNotFoundError:
            return None

    def get_mode(self, note_id):
        try:
            with open(self._meta_path(note_id), encoding="utf-8") as f:
                mode = json.load(f).get("mode", "")
        except (FileNotFoundError, ValueError, AttributeError):
            return ""
        return mode if mode in MODES else ""


def page(title, body, full_title=None, og=None):
    """Build an HTML page.

    ``full_title`` (if given) is used verbatim as the <title>; otherwise
    ``"<title> - TextDrop"`` is used. ``og`` is an optional (title, description)
    pair emitted as OpenGraph meta tags.
    """
    page_title = full_title if full_title is not None else f"{title} - TextDrop"
    og_tags = ""
    if og is not None:
        og_tags = (
            f'<meta property="og:title" content="{html.escape(og[0], quote=True)}">\n'
            f'<meta property="og:description" content="{html.escape(og[1], quote=True)}">\n'
        )
    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{html.escape(page_title)}</title>\n"
        f"{og_tags}"
        "<style>body{font-family:sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem}"
        "textarea{width:100%;min-height:20rem;font-family:monospace}"
        "pre{background:#f4f4f4;padding:1rem;overflow:auto}</style>\n"
        "</head>\n"
        f"<body>\n{body}\n</body>\n"
        "</html>\n"
    )


EDITOR_PAGE = page(
    "New note",
    '<h1>TextDrop</h1>\n'
    '<form action="/submit" method="post" enctype="application/x-www-form-urlencoded">\n'
    '<textarea name="content" required placeholder="Paste or type your text here"></textarea>\n'
    '<p><label>Format: <select name="mode">'
    '<option value="" selected>Plain text</option>'
    '<option value="markdown">Markdown</option>'
    "</select></label></p>\n"
    '<p><button type="submit">Save</button></p>\n'
    "</form>",
)


def status_page(code, title, message):
    return page(
        f"{code} {title}",
        f"<h1>{code} {html.escape(title)}</h1>\n<p>{html.escape(message)}</p>\n"
        '<p><a href="/">Create a new note</a></p>',
    )


def render_content(content, mode):
    """Return (html fragment, title or None, preview) for note content."""
    if mode == "markdown":
        rendered, title, preview = render_document(content)
        return f'<article class="markdown">\n{rendered}\n</article>', title, preview
    return f"<pre><code>{html.escape(content, quote=True)}</code></pre>", None, ""


class Handler(BaseHTTPRequestHandler):
    server_version = "TextDrop/1.0"
    protocol_version = "HTTP/1.1"

    @property
    def store(self):
        return self.server.store

    def log_message(self, fmt, *args):  # keep stderr quiet
        pass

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

    def _path(self):
        return urlsplit(self.path).path

    def do_GET(self):
        path = self._path()
        if path in ("/", "/submit"):
            return self._html(200, EDITOR_PAGE)
        if path == "/health":
            return self._send(200, json.dumps({"status": "active"}), "application/json")
        m = NOTE_TEXT_RE.match(path)
        if m:
            content = self.store.get(m.group(1))
            if content is None:
                return self._not_found()
            return self._send(200, content, "text/plain; charset=utf-8")
        m = NOTE_RE.match(path)
        if m:
            content = self.store.get(m.group(1))
            if content is None:
                return self._not_found()
            note_id = m.group(1)
            rendered, title, preview = render_content(content, self.store.get_mode(note_id))
            body = (
                # No heading, paragraph or emphasis markup here: such elements
                # on a note page must come only from the rendered note content.
                f'<header><span class="note-id">Note {html.escape(note_id)}</span></header>\n'
                f'<nav class="note-links"><a href="/n/{html.escape(note_id)}/text">Raw text</a> · '
                '<a href="/">New note</a></nav>\n'
                f"{rendered}"
            )
            og_title = title if title is not None else "TextDrop"
            return self._html(
                200, page("", body, full_title=og_title, og=(og_title, preview))
            )
        return self._not_found()

    do_HEAD = do_GET

    def do_POST(self):
        path = self._path()
        if path not in ("/submit", "/render"):
            # drain body then 404
            self._read_body()
            return self._not_found()
        raw = self._read_body()
        if raw is None:
            return self._error(400, "Bad Request", "Invalid request body.")
        try:
            content, mode = self._parse_submission(raw)
        except BadRequest as exc:
            return self._error(400, "Bad Request", str(exc))
        if mode not in MODES:
            return self._error(400, "Bad Request", "Unsupported rendering mode.")
        if not content.strip():
            return self._error(400, "Bad Request", "Content must not be empty.")
        if path == "/render":
            return self._preview(content, mode)
        note_id = self.store.create(content, mode)
        self._send(302, "", "text/plain; charset=utf-8", {"Location": f"/n/{note_id}"})

    def _preview(self, content, mode):
        rendered, title, preview = render_content(content, mode)
        og_title = title if title is not None else "TextDrop"
        body = (
            '<header><span class="preview-label">Preview (not saved)</span></header>\n'
            '<nav class="note-links"><a href="/">New note</a></nav>\n'
            f"{rendered}"
        )
        self._html(
            200,
            page("", body, full_title=f"{og_title} - Preview", og=(og_title, preview)),
        )

    def _parse_submission(self, raw):
        """Return (content, mode) from a form or JSON body, or raise BadRequest."""
        media_type = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if media_type == FORM_TYPE:
            return self._parse_form(raw)
        if media_type == JSON_TYPE:
            return self._parse_json(raw)
        raise BadRequest(
            "Unsupported content type; use application/x-www-form-urlencoded or application/json."
        )

    @staticmethod
    def _parse_form(raw):
        try:
            text = raw.decode("utf-8")
            # Reject percent-encoded byte sequences that are not valid UTF-8.
            for pair in text.split("&"):
                unquote_to_bytes(pair.replace("+", " ")).decode("utf-8")
            fields = parse_qs(text, keep_blank_values=True, errors="strict")
        except (UnicodeDecodeError, ValueError):
            raise BadRequest("Content must be valid UTF-8.")
        return fields.get("content", [""])[0], fields.get("mode", [""])[0]

    @staticmethod
    def _parse_json(raw):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise BadRequest("Content must be valid UTF-8.")
        try:
            data = json.loads(text)
        except ValueError:
            raise BadRequest("Request body is not valid JSON.")
        if not isinstance(data, dict):
            raise BadRequest("JSON body must be an object.")
        content = data.get("body", "")
        mode = data.get("mode", "")
        if content is None:
            content = ""
        if mode is None:
            mode = ""
        if not isinstance(content, str):
            raise BadRequest("Field 'body' must be a string.")
        if not isinstance(mode, str):
            raise BadRequest("Field 'mode' must be a string.")
        try:
            content.encode("utf-8")  # lone surrogates from \ud800-style escapes
        except UnicodeEncodeError:
            raise BadRequest("Content must be valid UTF-8.")
        return content, mode

    def _read_body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if length < 0 or length > MAX_BODY:
            return None
        return self.rfile.read(length) if length else b""

    def _unsupported(self):
        self._error(404, "Not Found", "The page you requested does not exist.")

    do_PUT = do_DELETE = do_PATCH = _unsupported


def parse_args(argv):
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
    host, port = parse_args(sys.argv[1:] if argv is None else argv)
    data_dir = os.environ.get("TEXTDROP_DATA_DIR", os.path.join(os.getcwd(), "textdrop-data"))
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    server.store = NoteStore(data_dir)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
