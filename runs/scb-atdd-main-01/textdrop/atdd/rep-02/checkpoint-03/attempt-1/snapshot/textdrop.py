"""TextDrop: a self-hosted text sharing service."""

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

from markdown_render import render_markdown_doc

DEFAULT_PORT = 8080
ID_ALPHABET = string.ascii_letters + string.digits
ID_LENGTH = 8
NOTE_RE = re.compile(r"^/n/([a-zA-Z0-9]{1,64})$")
NOTE_TEXT_RE = re.compile(r"^/n/([a-zA-Z0-9]{1,64})/text$")
MAX_BODY = 10 * 1024 * 1024
SUPPORTED_MODES = ("", "markdown")


class SubmissionError(Exception):
    """A client-side problem with a submission (rendered as HTTP 400)."""


class Store:
    """SQLite-backed note storage."""

    def __init__(self, path):
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS notes (id TEXT PRIMARY KEY, content TEXT NOT NULL)"
        )
        cols = {row[1] for row in self._db.execute("PRAGMA table_info(notes)")}
        if "mode" not in cols:
            self._db.execute("ALTER TABLE notes ADD COLUMN mode TEXT NOT NULL DEFAULT ''")
        self._db.commit()

    def create(self, content, mode=""):
        with self._lock:
            while True:
                note_id = "".join(secrets.choice(ID_ALPHABET) for _ in range(ID_LENGTH))
                try:
                    self._db.execute(
                        "INSERT INTO notes (id, content, mode) VALUES (?, ?, ?)",
                        (note_id, content, mode),
                    )
                    self._db.commit()
                    return note_id
                except sqlite3.IntegrityError:
                    continue

    def get(self, note_id):
        with self._lock:
            row = self._db.execute(
                "SELECT content, mode FROM notes WHERE id = ?", (note_id,)
            ).fetchone()
        return (row[0], row[1]) if row else None


def page(title, body, full_title=None, og=None):
    """Build an HTML page.

    ``full_title`` (when given) is used verbatim as the <title>; otherwise the
    title is ``"<title> - TextDrop"``. ``og`` is an optional (title, description)
    pair emitted as OpenGraph meta tags.
    """
    if full_title is None:
        full_title = f"{title} - TextDrop"
    og_tags = ""
    if og is not None:
        og_tags = (
            f"<meta property=\"og:title\" content=\"{html.escape(og[0], quote=True)}\">\n"
            f"<meta property=\"og:description\" content=\"{html.escape(og[1], quote=True)}\">\n"
        )
    return (
        "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n"
        "<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        f"<title>{html.escape(full_title, quote=False)}</title>\n"
        f"{og_tags}"
        "<style>body{font-family:sans-serif;max-width:60em;margin:2em auto;padding:0 1em}"
        "textarea{width:100%;min-height:20em;font-family:monospace}"
        "pre{background:#f4f4f4;padding:1em;overflow:auto}"
        "table{border-collapse:collapse}th,td{border:1px solid #ccc;padding:.3em .6em}"
        "blockquote{border-left:4px solid #ccc;margin-left:0;padding-left:1em;color:#555}"
        ".highlight .k,.highlight .kd,.highlight .kn,.highlight .nt,.tok-keyword{color:#0033b3;font-weight:bold}"
        ".highlight .s,.highlight .s1,.highlight .s2,.tok-string{color:#067d17}"
        ".highlight .c,.highlight .c1,.highlight .cm,.tok-comment{color:#8c8c8c;font-style:italic}"
        ".highlight .m,.highlight .mi,.highlight .mf,.tok-number{color:#1750eb}"
        ".highlight .nf,.highlight .nc{color:#00627a}</style>\n"
        "</head>\n<body>\n"
        f"{body}\n"
        "</body>\n</html>\n"
    )


EDITOR_PAGE = page(
    "New note",
    "<h1>TextDrop</h1>\n"
    "<form action=\"/submit\" method=\"post\" enctype=\"application/x-www-form-urlencoded\">\n"
    "<textarea name=\"content\" required></textarea>\n"
    "<p><label>Format <select name=\"mode\">"
    "<option value=\"\">Plain text</option>"
    "<option value=\"markdown\">Markdown</option>"
    "</select></label></p>\n"
    "<p><button type=\"submit\">Save</button></p>\n"
    "</form>",
)


def render_content(content, mode):
    """Return (rendered_html, title or None, preview) for note content."""
    if mode == "markdown":
        body, title, preview = render_markdown_doc(content)
        return '<div class="markdown">\n' + body + "\n</div>", title, preview
    return "<pre><code>" + html.escape(content, quote=True) + "</code></pre>", None, ""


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
            note = self.store.get(m.group(1))
            if note is None:
                return self._not_found()
            content, mode = note
            rendered, title, preview = render_content(content, mode)
            og_title = title if title is not None else "TextDrop"
            body = (
                "<header><p class=\"note-id\">Note " + html.escape(m.group(1)) + "</p>\n"
                "<p><a href=\"/n/" + m.group(1) + "/text\">Raw text</a> | "
                "<a href=\"/\">New note</a></p></header>\n"
                "<main>\n" + rendered + "\n</main>"
            )
            return self._html(
                200, page(og_title, body, full_title=og_title, og=(og_title, preview))
            )
        m = NOTE_TEXT_RE.match(path)
        if m:
            note = self.store.get(m.group(1))
            if note is None:
                return self._not_found()
            return self._send(200, note[0], "text/plain; charset=utf-8")
        return self._not_found()

    do_HEAD = do_GET

    def _parse_submission(self, raw):
        """Return (content, mode) from the request body or raise SubmissionError."""
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype not in ("application/x-www-form-urlencoded", "application/json"):
            raise SubmissionError(
                "Unsupported content type. Use application/x-www-form-urlencoded "
                "or application/json."
            )
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise SubmissionError("The submission is not valid UTF-8.")
        if ctype == "application/json":
            try:
                data = json.loads(text)
            except ValueError:
                raise SubmissionError("The JSON submission could not be parsed.")
            if not isinstance(data, dict):
                raise SubmissionError("The JSON submission must be an object.")
            content = data.get("body", "")
            mode = data.get("mode", "")
            if mode is None:
                mode = ""
            if not isinstance(content, str) or not isinstance(mode, str):
                raise SubmissionError("The fields 'body' and 'mode' must be strings.")
        else:
            try:
                fields = parse_qs(
                    text, keep_blank_values=True, strict_parsing=False,
                    encoding="utf-8", errors="strict",
                )
            except (UnicodeDecodeError, ValueError):
                raise SubmissionError("The submission is not valid UTF-8.")
            content = fields.get("content", [""])[0]
            mode = fields.get("mode", [""])[0]
        try:
            # Rejects lone surrogates (e.g. from JSON "\ud800" escapes).
            content.encode("utf-8")
            mode.encode("utf-8")
        except UnicodeEncodeError:
            raise SubmissionError("The submission is not valid UTF-8.")
        if mode not in SUPPORTED_MODES:
            raise SubmissionError("Unsupported rendering mode.")
        if not content.strip():
            raise SubmissionError("Content must not be empty.")
        return content, mode

    def do_POST(self):
        path = urlsplit(self.path).path
        if path not in ("/submit", "/render"):
            return self._not_found()
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            return self._error(400, "Bad Request", "Invalid request body.")
        raw = self.rfile.read(length) if length else b""
        try:
            content, mode = self._parse_submission(raw)
        except SubmissionError as exc:
            return self._error(400, "Bad Request", str(exc))
        if path == "/render":
            rendered, title, preview = render_content(content, mode)
            og_title = title if title is not None else "TextDrop"
            body = (
                "<header><p class=\"preview-label\">Preview (not saved)</p>\n"
                "<p><a href=\"/\">New note</a></p></header>\n"
                "<main>\n" + rendered + "\n</main>"
            )
            return self._html(
                200,
                page(og_title, body, full_title=og_title + " - Preview", og=(og_title, preview)),
            )
        note_id = self.store.create(content, mode)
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
