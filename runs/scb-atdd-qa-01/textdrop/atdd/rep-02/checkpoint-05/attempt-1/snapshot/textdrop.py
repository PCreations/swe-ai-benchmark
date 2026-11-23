"""TextDrop: a self-hosted plain-text / markdown sharing service."""

import argparse
import base64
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
from http import HTTPStatus
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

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

    def create(self, content, mode="", user_id=""):
        with self._lock:
            while True:
                note_id = make_note_id(content, user_id)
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


def make_note_id(content, user_id=""):
    """Derive a short ID from the content, the submitting user and fresh randomness."""
    h = hashlib.sha256()
    h.update(user_id.encode("utf-8") + b"\0")
    h.update(content.encode("utf-8") + b"\0")
    h.update(secrets.token_bytes(16))
    n = int.from_bytes(h.digest(), "big")
    out = []
    for _ in range(ID_LENGTH):
        n, r = divmod(n, len(ID_ALPHABET))
        out.append(ID_ALPHABET[r])
    return "".join(out)


# ---------------------------------------------------------------- identity

def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _token_sig(seed, uid):
    return _b64(hmac.new(seed.encode("utf-8"), b"user_id:" + uid.encode("ascii"), hashlib.sha256).digest())


def issue_user_token(seed):
    uid = secrets.token_hex(16)
    return f"{uid}.{_token_sig(seed, uid)}"


def verify_user_token(seed, token):
    """Return the user ID carried by a token signed with `seed`, or None."""
    if not seed or not token or token.count(".") != 1:
        return None
    uid, sig = token.split(".")
    if not re.fullmatch(r"[0-9a-f]{32}", uid):
        return None
    if not hmac.compare_digest(sig, _token_sig(seed, uid)):
        return None
    return uid


# ---------------------------------------------------------------- templates

DEFAULT_LAYOUT = (
    "<!DOCTYPE html>\n"
    '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
    '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
    "<title>$title</title>\n"
    "$head"
    '<link rel="stylesheet" href="/static/style.css">\n'
    "<style>$style</style>\n"
    "</head>\n<body>\n"
    "$body\n"
    "</body>\n</html>\n"
)

INLINE_STYLE = (
    "body{font-family:sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem}"
    "textarea{width:100%;min-height:20rem;font-family:monospace}"
    "pre{background:#f4f4f4;padding:1rem;overflow:auto}"
    "table{border-collapse:collapse}th,td{border:1px solid #ccc;padding:.25rem .5rem}"
    "blockquote{border-left:4px solid #ccc;margin-left:0;padding-left:1rem;color:#555}"
    + mdrender.HIGHLIGHT_CSS.replace("\n", "")
)

NOT_FOUND_MESSAGE = "The requested page does not exist."
BODY_PLACEHOLDER_RE = re.compile(r"\$(?:body\b|\{body\})")
HEAD_PLACEHOLDER_RE = re.compile(r"\$(?:head\b|\{head\})")


def _inject_placeholder(layout, closing_tag, placeholder):
    """Insert placeholder before the last closing_tag (case-insensitive), else append."""
    idx = layout.lower().rfind(closing_tag)
    if idx == -1:
        return layout + placeholder
    return layout[:idx] + placeholder + layout[idx:]

RESOURCES = None  # set at startup (Resources instance)


def page(title, body, full_title=None, head_extra=""):
    if full_title is None:
        full_title = f"{title} - TextDrop"
    layout = RESOURCES.layout() if RESOURCES is not None else DEFAULT_LAYOUT
    return string.Template(layout).safe_substitute(
        title=html.escape(full_title),
        head=head_extra,
        style=INLINE_STYLE,
        body=body,
    )


def editor_page():
    return page(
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


def render_content(content, mode=""):
    """Return (rendered_html, title or None, preview)."""
    if mode == "markdown":
        body, title, preview = mdrender.render_document(content)
        return f'<div class="markdown">\n{body}\n</div>', title, preview
    return f"<pre><code>{html.escape(content, quote=True)}</code></pre>", None, ""


def og_tags(title, preview):
    return (
        f'<meta property="og:title" content="{html.escape(title or "TextDrop", quote=True)}">\n'
        f'<meta property="og:description" content="{html.escape(preview, quote=True)}">\n'
    )


def note_page(note_id, content, mode=""):
    rendered, title, preview = render_content(content, mode)
    return page(
        None,
        '<header><p><a href="/">TextDrop</a> | '
        f'<a href="/n/{note_id}/text">Raw text</a></p></header>\n'
        f"{rendered}",
        full_title=title or "TextDrop",
        head_extra=og_tags(title, preview),
    )


def preview_page(content, mode=""):
    rendered, title, preview = render_content(content, mode)
    return page(
        None,
        '<header><p><a href="/">TextDrop</a> | Preview (not saved)</p></header>\n'
        f"{rendered}",
        full_title=f"{title or 'TextDrop'} - Preview",
        head_extra=og_tags(title, preview),
    )


def doc_page(source):
    rendered, title, preview = render_content(source, "markdown")
    return page(
        None,
        '<header><p><a href="/">TextDrop</a></p></header>\n'
        f"{rendered}",
        full_title=title or "TextDrop",
        head_extra=og_tags(title, preview),
    )


# ---------------------------------------------------------------- resources

BUNDLED_ROOT = Path(__file__).resolve().parent / "assets"
LAYOUT_TEMPLATE = "page.html"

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
    ".md": "text/markdown",
    ".woff2": "font/woff2",
    ".woff": "font/woff",
    ".webp": "image/webp",
}


def guess_mime(name):
    ext = os.path.splitext(name)[1].lower()
    ctype = MIME_OVERRIDES.get(ext) or mimetypes.guess_type(name)[0] or "application/octet-stream"
    if ctype.startswith("text/") or ctype in ("application/javascript", "application/json", "image/svg+xml"):
        ctype += "; charset=utf-8"
    return ctype


def safe_relpath(rel):
    """Validate a URL-relative path; return its segments or None if unsafe/empty."""
    if not rel or "\x00" in rel or "\\" in rel:
        return None
    parts = rel.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    return parts


def scan_docs(docs_dir):
    """Map route -> relative path parts for every .md file under docs_dir."""
    routes = {}
    if not docs_dir.is_dir():
        return routes
    for f in sorted(docs_dir.rglob("*.md")):
        if not f.is_file():
            continue
        rel = f.relative_to(docs_dir).as_posix()
        routes["/" + rel[: -len(".md")]] = rel
    return routes


class Resources:
    """Static assets, documentation and layout templates (bundled or debug/filesystem)."""

    def __init__(self, debug=False):
        self.debug = debug
        self.root = Path.cwd() if debug else BUNDLED_ROOT
        self.static_dir = self.root / "static"
        self.docs_dir = self.root / "docs"
        self.templates_dir = self.root / "templates"
        self.doc_routes = scan_docs(self.docs_dir)
        self._layout = None if debug else self._read_layout()
        self._docs_cache = {}

    def prerender(self):
        """Render bundled documentation once (no-op in debug mode)."""
        if not self.debug:
            for route in self.doc_routes:
                source = self._read_doc_source(route)
                if source is not None:
                    self._docs_cache[route] = doc_page(source)

    def _read_layout(self):
        try:
            layout = (self.templates_dir / LAYOUT_TEMPLATE).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return DEFAULT_LAYOUT
        # A layout without a body placeholder must still show the page content
        # (docs, notes, status pages) while keeping the template's own markup:
        # inject the placeholders where they naturally belong.
        if not BODY_PLACEHOLDER_RE.search(layout):
            layout = _inject_placeholder(layout, "</body>", "$body\n")
        if not HEAD_PLACEHOLDER_RE.search(layout):
            idx = layout.lower().rfind("</head>")
            if idx != -1:
                layout = layout[:idx] + "$head" + layout[idx:]
        return layout

    def layout(self):
        if self.debug:
            return self._read_layout()
        return self._layout

    def _read_doc_source(self, route):
        rel = self.doc_routes.get(route)
        if rel is None:
            return None
        f = self.docs_dir / rel
        try:
            if not f.is_file():
                return None
            return f.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None

    def doc(self, route):
        """Rendered HTML for a doc route, or None."""
        if route not in self.doc_routes:
            return None
        if not self.debug:
            return self._docs_cache.get(route)
        source = self._read_doc_source(route)
        return doc_page(source) if source is not None else None

    def static(self, rel):
        """Return (bytes, content_type) for a static file, or None."""
        parts = safe_relpath(rel)
        if parts is None:
            return None
        f = self.static_dir.joinpath(*parts)
        try:
            base = self.static_dir.resolve()
            target = f.resolve()
            if base not in target.parents:
                return None
            if not target.is_file():
                return None
            data = target.read_bytes()
        except OSError:
            return None
        return data, guess_mime(parts[-1])


# ---------------------------------------------------------------- handler

class SubmissionError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


class Handler(BaseHTTPRequestHandler):
    server_version = "TextDrop/1.0"
    store = None  # set at startup
    ops_secret = ""
    id_seed = ""
    drained = False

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

    def _not_found(self):
        # Every 404 in the service uses the exact same HTML status page.
        self._error(404, NOT_FOUND_MESSAGE)

    def _path(self):
        return urlsplit(self.path).path

    def do_GET(self):
        path = self._path()
        if path in ("/", "/submit"):
            return self._html(200, editor_page())
        if path in ("/health", "/_health"):
            if Handler.drained:
                return self._json(404, {"status": "drained"})
            return self._json(200, {"status": "active"})
        if path == "/_ops/drain":
            return self._drain()
        m = NOTE_RE.match(path)
        if m:
            note = self.store.get(m.group(1))
            if note is None:
                return self._not_found()
            return self._html(200, note_page(m.group(1), *note))
        m = NOTE_TEXT_RE.match(path)
        if m:
            note = self.store.get(m.group(1))
            if note is None:
                return self._not_found()
            return self._send(200, note[0], "text/plain; charset=utf-8")
        if path == "/robots.txt":
            return self._send(200, ROBOTS_TXT, "text/plain; charset=utf-8")
        if path == "/favicon.ico":
            found = RESOURCES.static("favicon.ico")
            if found is None:
                return self._not_found()
            return self._send(200, found[0], "image/x-icon")
        if path == "/static" or path.startswith("/static/"):
            found = RESOURCES.static(unquote(path[len("/static/"):]))
            if found is None:
                return self._not_found()
            return self._send(200, *found)
        doc = RESOURCES.doc(path)
        if doc is not None:
            return self._html(200, doc)
        return self._not_found()

    do_HEAD = do_GET

    def _json(self, status, obj):
        self._send(status, json.dumps(obj, separators=(",", ":")), "application/json")

    def _drain(self):
        secret = self.ops_secret or ""
        auth = self.headers.get("Authorization")
        if not secret or auth is None or not hmac.compare_digest(
            auth.encode("utf-8", "surrogateescape"), f"Bearer {secret}".encode("utf-8", "surrogateescape")
        ):
            return self._json(401, {"error": "unauthorized"})
        Handler.drained = True
        return self._json(200, {"status": "ok"})

    def _cookie(self, name):
        raw = self.headers.get_all("Cookie") or []
        for header in raw:
            for part in header.split(";"):
                k, sep, v = part.strip().partition("=")
                if sep and k.strip() == name:
                    return v.strip().strip('"')
        return None

    def _resolve_user(self):
        """Return (user_id, set_cookie_header_or_None) for the current request."""
        seed = self.id_seed or ""
        if not seed:
            return "", None
        token = self._cookie("user_id")
        uid = verify_user_token(seed, token)
        if uid is not None:
            return uid, None
        token = issue_user_token(seed)
        uid = verify_user_token(seed, token)
        cookie = f"user_id={token}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Lax"
        return uid, cookie

    def do_POST(self):
        path = self._path()
        if path not in ("/submit", "/render"):
            return self._not_found()
        parsed = self._read_submission()
        if parsed is None:
            return
        content, mode = parsed
        if path == "/render":
            return self._html(200, preview_page(content, mode))
        uid, cookie = self._resolve_user()
        note_id = self.store.create(content, mode, uid)
        headers = {"Location": f"/n/{note_id}"}
        if cookie:
            headers["Set-Cookie"] = cookie
        self._send(302, "", "text/plain; charset=utf-8", headers)

    def _read_submission(self):
        """Parse and validate a submission; send an error page and return None on failure."""
        try:
            return self._parse_submission()
        except SubmissionError as exc:
            self._error(exc.status, exc.message)
            return None

    def _parse_submission(self):
        def fail(status, message):
            raise SubmissionError(status, message)

        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return fail(400, "Invalid Content-Length.")
        if length < 0:
            return fail(400, "Invalid Content-Length.")
        if length > MAX_BODY:
            return fail(413, "Submission is too large.")
        raw = self.rfile.read(length) if length else b""
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype not in ("application/x-www-form-urlencoded", "application/json"):
            return fail(
                400, "Submissions must be application/x-www-form-urlencoded or application/json."
            )
        try:
            text = raw.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            return fail(400, "Submission is not valid UTF-8.")
        if ctype == "application/json":
            try:
                data = json.loads(text)
            except ValueError:
                return fail(400, "Submission is not valid JSON.")
            if not isinstance(data, dict):
                return fail(400, "JSON submission must be an object.")
            content = data.get("body")
            mode = data.get("mode")
            if content is None:
                content = ""
            if mode is None:
                mode = ""
            if not isinstance(content, str) or not isinstance(mode, str):
                return fail(400, "Fields 'body' and 'mode' must be strings.")
        else:
            try:
                fields = parse_qs(
                    text, keep_blank_values=True, strict_parsing=False, errors="strict",
                )
            except (UnicodeDecodeError, ValueError):
                return fail(400, "Submission is not valid UTF-8.")
            content = fields.get("content", [""])[0]
            mode = fields.get("mode", [""])[0]
        try:
            content.encode("utf-8")
            mode.encode("utf-8")
        except UnicodeEncodeError:
            return fail(400, "Submission is not valid UTF-8.")
        if mode not in SUPPORTED_MODES:
            return fail(400, "Unsupported rendering mode.")
        if not content.strip():
            return fail(400, "Content must not be empty.")
        return content, mode

    def _not_found_any(self):
        self._not_found()

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _not_found_any


# ---------------------------------------------------------------- main

def parse_args(argv):
    parser = argparse.ArgumentParser(description="TextDrop text sharing service")
    parser.add_argument("--host", default=None, help="address to bind (default: all interfaces)")
    parser.add_argument("--port", type=int, default=None, help="port to listen on (default: 8080)")
    parser.add_argument(
        "--debug", action="store_true",
        help="load templates, static files and docs from ./templates, ./static and ./docs",
    )
    parser.add_argument("--ops_secret", default=None, help="bearer token for /_ops/drain (env: TEXTDROP_OPS_SECRET)")
    parser.add_argument("--id_seed", default=None, help="seed for user identity tokens (env: TEXTDROP_ID_SEED)")
    args = parser.parse_args(argv)
    ops_secret = args.ops_secret if args.ops_secret is not None else os.environ.get("TEXTDROP_OPS_SECRET", "")
    id_seed = args.id_seed if args.id_seed is not None else os.environ.get("TEXTDROP_ID_SEED", "")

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
    return host, port, args.debug, ops_secret, id_seed


def main(argv=None):
    global RESOURCES
    host, port, debug, ops_secret, id_seed = parse_args(sys.argv[1:] if argv is None else argv)
    RESOURCES = Resources(debug=debug)
    RESOURCES.prerender()
    Handler.ops_secret = ops_secret
    Handler.id_seed = id_seed
    Handler.drained = False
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
