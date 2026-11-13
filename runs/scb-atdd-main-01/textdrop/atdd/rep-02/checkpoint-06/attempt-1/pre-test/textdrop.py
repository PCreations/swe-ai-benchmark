"""TextDrop: a self-hosted text sharing service."""

import argparse
import hashlib
import hmac
import html
import json
import mimetypes
import os
import re
import secrets
import sqlite3
import string
import sys
import threading
from pathlib import Path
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

    def create(self, content, mode="", user_id=""):
        with self._lock:
            while True:
                note_id = _generate_note_id(content, user_id)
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


def _generate_note_id(content, user_id=""):
    """Derive a short note ID from fresh randomness, the user identity and content."""
    digest = hashlib.sha256(
        secrets.token_bytes(16) + b"\0" + user_id.encode("utf-8") + b"\0"
        + content.encode("utf-8")
    ).digest()
    return "".join(ID_ALPHABET[b % len(ID_ALPHABET)] for b in digest[:ID_LENGTH])


class Identity:
    """Signed user identity tokens of the form ``<uid-hex>.<hmac-hex>``."""

    def __init__(self, seed):
        self._key = hashlib.sha256(b"textdrop-user-id\0" + seed.encode("utf-8")).digest()

    def _sign(self, uid):
        return hmac.new(self._key, uid.encode("ascii"), hashlib.sha256).hexdigest()[:32]

    def new_token(self):
        uid = secrets.token_hex(16)
        return f"{uid}.{self._sign(uid)}"

    def validate(self, token):
        """Return the user id if ``token`` is valid for this seed, else None."""
        if not token or not re.fullmatch(r"[0-9a-f]{32}\.[0-9a-f]{32}", token):
            return None
        uid, sig = token.split(".", 1)
        return uid if hmac.compare_digest(sig, self._sign(uid)) else None


class OpsState:
    """Lifecycle state shared between request handlers."""

    def __init__(self, secret=""):
        self.secret = secret or ""
        self.drained = False
        self.lock = threading.Lock()

    def authorized(self, header_value):
        if not self.secret or header_value is None:
            return False
        expected = "Bearer " + self.secret
        return hmac.compare_digest(header_value.encode("utf-8", "surrogateescape"),
                                   expected.encode("utf-8", "surrogateescape"))


def compact_json(obj):
    return json.dumps(obj, separators=(",", ":"))


BUNDLED_ROOT = Path(__file__).resolve().parent
ROBOTS_TXT = (
    "User-agent: *\n"
    "Disallow: /n/\n"
    "Disallow: /submit\n"
    "Disallow: /render\n"
    "Disallow: /_health\n"
    "Disallow: /_ops/\n"
    "Allow: /\n"
)
MIME_OVERRIDES = {
    ".css": "text/css",
    ".js": "application/javascript",
    ".mjs": "application/javascript",
    ".ico": "image/x-icon",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".json": "application/json",
    ".txt": "text/plain",
    ".html": "text/html",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
}
TEXT_TYPES = ("text/", "application/javascript", "application/json", "image/svg+xml")

FALLBACK_TEMPLATE = (
    "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n"
    "<meta charset=\"utf-8\">\n"
    "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
    "<title>$title</title>\n"
    "$head<link rel=\"stylesheet\" href=\"/static/style.css\">\n"
    "</head>\n<body>\n$body\n</body>\n</html>\n"
)


def mime_type(name):
    ext = os.path.splitext(name)[1].lower()
    ctype = MIME_OVERRIDES.get(ext) or mimetypes.guess_type(name)[0] or "application/octet-stream"
    if ctype.startswith(TEXT_TYPES):
        ctype += "; charset=utf-8"
    return ctype


def _safe_relpath(name):
    """Return a normalized relative path, or None if unsafe/empty."""
    if not name or "\\" in name or "\x00" in name:
        return None
    parts = name.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    return "/".join(parts)


def _scan_docs(root):
    """Map route -> relative .md path for every markdown file under root."""
    routes = {}
    if not root.is_dir():
        return routes
    for path in sorted(root.rglob("*.md")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        routes["/" + rel[: -len(".md")]] = rel
    return routes


class Resources:
    """Templates, documentation and static assets (bundled or debug filesystem)."""

    def __init__(self, debug=False):
        self.debug = debug
        base = Path(os.getcwd()) if debug else BUNDLED_ROOT
        self.static_dir = base / "static"
        self.docs_dir = base / "docs"
        self.templates_dir = base / "templates"
        self.doc_routes = _scan_docs(self.docs_dir)
        self._template = None
        self._docs = {}
        self._static = {}
        if not debug:
            self._template = self._read_template()
            for route, rel in self.doc_routes.items():
                self._docs[route] = render_doc((self.docs_dir / rel).read_text("utf-8"))
            if self.static_dir.is_dir():
                for path in self.static_dir.rglob("*"):
                    if path.is_file():
                        rel = path.relative_to(self.static_dir).as_posix()
                        self._static[rel] = path.read_bytes()

    def _read_template(self):
        try:
            return string.Template((self.templates_dir / "page.html").read_text("utf-8"))
        except OSError:
            return string.Template(FALLBACK_TEMPLATE)

    def template(self):
        if self._template is None or self.debug:
            return self._read_template()
        return self._template

    def doc(self, route):
        """Return (body_html, title, preview) for a doc route, or None."""
        rel = self.doc_routes.get(route)
        if rel is None:
            return None
        if not self.debug:
            return self._docs.get(route)
        try:
            source = (self.docs_dir / rel).read_text("utf-8")
        except (OSError, UnicodeDecodeError):
            return None
        return render_doc(source)

    def static(self, name):
        """Return the bytes of a static file, or None."""
        rel = _safe_relpath(name)
        if rel is None:
            return None
        if not self.debug:
            return self._static.get(rel)
        path = self.static_dir / rel
        try:
            if not path.is_file():
                return None
            return path.read_bytes()
        except OSError:
            return None


def render_doc(source):
    body, title, preview = render_markdown_doc(source)
    return '<div class="markdown">\n' + body + "\n</div>", title, preview


RESOURCES = None  # set at startup


def page(title, body, full_title=None, og=None):
    """Build an HTML page from the layout template.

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
    tpl = RESOURCES.template() if RESOURCES is not None else string.Template(FALLBACK_TEMPLATE)
    return tpl.safe_substitute(
        title=html.escape(full_title, quote=False), head=og_tags, body=body
    )


def editor_page():
    return page(
        "New note",
        "<h1>TextDrop</h1>\n"
        "<form action=\"/submit\" method=\"post\" enctype=\"application/x-www-form-urlencoded\">\n"
        "<textarea name=\"content\" required></textarea>\n"
        "<p><label>Format <select name=\"mode\">"
        "<option value=\"\">Plain text</option>"
        "<option value=\"markdown\">Markdown</option>"
        "</select></label></p>\n"
        "<p><button type=\"submit\">Save</button></p>\n"
        "</form>\n"
        "<p><a href=\"/about\">About</a> | <a href=\"/help/formatting\">Formatting help</a></p>",
    )


def render_content(content, mode):
    """Return (rendered_html, title or None, preview) for note content."""
    if mode == "markdown":
        return render_doc(content)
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
    ops = OpsState()
    identity = None  # Identity when --id_seed is configured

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
            return self._html(200, editor_page())
        if path in ("/health", "/_health"):
            if self.ops.drained:
                return self._send(404, compact_json({"status": "drained"}), "application/json")
            return self._send(200, compact_json({"status": "active"}), "application/json")
        if path == "/_ops/drain":
            if not self.ops.authorized(self.headers.get("Authorization")):
                return self._send(401, compact_json({"error": "unauthorized"}), "application/json")
            with self.ops.lock:
                self.ops.drained = True
            return self._send(200, compact_json({"status": "ok"}), "application/json")
        if path == "/robots.txt":
            return self._send(200, ROBOTS_TXT, "text/plain; charset=utf-8")
        if path == "/favicon.ico":
            data = RESOURCES.static("favicon.ico")
            if data is None:
                return self._not_found()
            return self._send(200, data, "image/x-icon")
        if path.startswith("/static/"):
            name = path[len("/static/"):]
            data = RESOURCES.static(name)
            if data is None:
                return self._not_found()
            return self._send(200, data, mime_type(name))
        doc = RESOURCES.doc(path)
        if doc is not None:
            rendered, title, preview = doc
            doc_title = title if title is not None else "TextDrop"
            body = (
                "<header><p><a href=\"/\">New note</a></p></header>\n"
                "<main>\n" + rendered + "\n</main>"
            )
            return self._html(
                200, page(doc_title, body, og=(doc_title, preview))
            )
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
        headers = {}
        user_id = ""
        if self.identity is not None:
            token = self._cookie("user_id")
            user_id = self.identity.validate(token) if token else None
            if user_id is None:
                token = self.identity.new_token()
                user_id = self.identity.validate(token)
                headers["Set-Cookie"] = (
                    f"user_id={token}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Lax"
                )
        note_id = self.store.create(content, mode, user_id)
        headers["Location"] = f"/n/{note_id}"
        self._send(302, "", "text/plain; charset=utf-8", headers)

    def _cookie(self, name):
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        for part in raw.split(";"):
            key, sep, value = part.strip().partition("=")
            if sep and key.strip() == name:
                return value.strip().strip('"')
        return None


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="TextDrop text sharing service")
    parser.add_argument("--host", default=None, help="address to bind (default: all interfaces)")
    parser.add_argument("--port", type=int, default=None, help="port to listen on (default: 8080)")
    parser.add_argument("--debug", action="store_true",
                        help="load templates, docs and static files from the working directory")
    parser.add_argument("--ops_secret", default=None,
                        help="bearer token required by /_ops/drain (env: TEXTDROP_OPS_SECRET)")
    parser.add_argument("--id_seed", default=None,
                        help="seed for signed user_id cookies (env: TEXTDROP_ID_SEED)")
    args = parser.parse_args(argv)
    ops_secret = args.ops_secret if args.ops_secret is not None else os.environ.get(
        "TEXTDROP_OPS_SECRET", "")
    id_seed = args.id_seed if args.id_seed is not None else os.environ.get(
        "TEXTDROP_ID_SEED", "")
    host = args.host if args.host is not None else os.environ.get("TEXTDROP_HOST", "")
    if args.port is not None:
        port = args.port
    else:
        env_port = os.environ.get("TEXTDROP_PORT")
        try:
            port = int(env_port) if env_port else DEFAULT_PORT
        except ValueError:
            parser.error(f"invalid TEXTDROP_PORT: {env_port!r}")
    return argparse.Namespace(host=host, port=port, debug=args.debug,
                              ops_secret=ops_secret, id_seed=id_seed)


def main(argv=None):
    global RESOURCES
    cfg = parse_args(argv)
    host, port, debug = cfg.host, cfg.port, cfg.debug
    RESOURCES = Resources(debug=debug)
    Handler.ops = OpsState(cfg.ops_secret)
    Handler.identity = Identity(cfg.id_seed) if cfg.id_seed else None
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
