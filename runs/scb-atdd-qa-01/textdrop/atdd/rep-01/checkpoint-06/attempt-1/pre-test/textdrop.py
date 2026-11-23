"""TextDrop: a small self-hosted text sharing service."""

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
import string
import sys
import threading
from http.cookies import CookieError, SimpleCookie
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


def _derive_note_id(data, user_id):
    """Build a note ID from the content, the user identity and a random nonce."""
    digest = hashlib.sha256()
    digest.update(user_id.encode("utf-8") + b"\0")
    digest.update(secrets.token_bytes(16))
    digest.update(data)
    num = int.from_bytes(digest.digest(), "big")
    chars = []
    for _ in range(ID_LENGTH):
        num, rem = divmod(num, len(ID_ALPHABET))
        chars.append(ID_ALPHABET[rem])
    return "".join(chars)


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


class UserIdentity:
    """Generates and validates signed, URL-safe user_id tokens."""

    COOKIE = "user_id"

    def __init__(self, seed):
        self.key = seed.encode("utf-8")

    def _sign(self, uid):
        return _b64(hmac.new(self.key, uid.encode("ascii"), hashlib.sha256).digest())

    def new_token(self):
        uid = secrets.token_hex(16)
        return f"{uid}.{self._sign(uid)}"

    def is_valid(self, token):
        if not token or token.count(".") != 1:
            return False
        uid, sig = token.split(".")
        if not re.fullmatch(r"[0-9a-f]{32}", uid):
            return False
        return hmac.compare_digest(sig, self._sign(uid))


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

    def create(self, content, mode="", user_id=""):
        data = content.encode("utf-8")
        with self._lock:
            while True:
                note_id = _derive_note_id(data, user_id)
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


APP_DIR = os.path.dirname(os.path.abspath(__file__))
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
    ".woff2": "font/woff2",
}
# Used only if no layout template can be read at all (e.g. a debug
# filesystem without ./templates/page.html), so error pages still render.
FALLBACK_LAYOUT = (
    "<!DOCTYPE html>\n"
    '<html lang="en">\n'
    "<head>\n"
    '<meta charset="utf-8">\n'
    '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
    "<title>$title</title>\n"
    "$og_tags"
    "</head>\n"
    "<body>\n$body\n</body>\n"
    "</html>\n"
)


def _insert_before(text, tag, snippet):
    """Insert ``snippet`` before the first closing ``tag`` (case-insensitive).

    Returns None if the tag is not present.
    """
    m = re.search(r"</\s*" + tag + r"\s*>", text, re.IGNORECASE)
    if m is None:
        return None
    return text[: m.start()] + snippet + text[m.start():]


def _usable_layout(text):
    """Return a layout derived from ``text`` that can carry page content.

    The template's own text is always kept (so edits to it are reflected).
    If it lacks the ``$body`` / ``$og_tags`` / ``$title`` placeholders, they
    are injected at the natural place (before ``</body>``, before
    ``</head>``, or into a new ``<title>`` in the head) so rendered content
    is never silently dropped. Only an empty template falls back to the
    built-in layout.
    """
    if not text.strip():
        return FALLBACK_LAYOUT
    names = set()
    for m in string.Template.pattern.finditer(text):
        name = m.group("named") or m.group("braced")
        if name:
            names.add(name)
    if "body" not in names:
        injected = _insert_before(text, "body", "$body\n")
        if injected is None:
            injected = _insert_before(text, "html", "$body\n")
        text = injected if injected is not None else text + "\n$body\n"
    if "og_tags" not in names:
        injected = _insert_before(text, "head", "$og_tags")
        if injected is not None:
            text = injected
    if "title" not in names and re.search(r"<\s*title[\s>]", text, re.IGNORECASE) is None:
        injected = _insert_before(text, "head", "<title>$title</title>\n")
        if injected is not None:
            text = injected
    return text


def guess_mime(filename):
    ext = os.path.splitext(filename)[1].lower()
    if ext in MIME_OVERRIDES:
        return MIME_OVERRIDES[ext]
    mime, _ = mimetypes.guess_type(filename)
    return mime or "application/octet-stream"


def _read_bytes(path):
    """Return file bytes, or None if the path is not a readable regular file."""
    try:
        if not os.path.isfile(path):
            return None
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def _safe_join(root, rel):
    """Join a URL-relative path under root; None if it escapes or is invalid."""
    parts = rel.split("/")
    if not rel or any(p in ("", ".", "..") or "\\" in p or "\x00" in p for p in parts):
        return None
    full = os.path.normpath(os.path.join(root, *parts))
    root_abs = os.path.normpath(root)
    if os.path.commonpath([root_abs, full]) != root_abs:
        return None
    return full


def _scan_docs(root):
    """Map route -> absolute .md path for every markdown file under root."""
    routes = {}
    if not os.path.isdir(root):
        return routes
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            if not name.endswith(".md"):
                continue
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            routes["/" + rel[: -len(".md")]] = full
    return routes


def _render_doc(source):
    rendered, title, preview = render_document(source)
    return f'<article class="markdown">\n{rendered}\n</article>', title, preview


class Resources:
    """Templates, docs and static assets: bundled (in memory) or debug (disk)."""

    def __init__(self, debug=False):
        self.debug = debug
        base = os.getcwd() if debug else APP_DIR
        self.static_dir = os.path.join(base, "static")
        self.docs_dir = os.path.join(base, "docs")
        self.templates_dir = os.path.join(base, "templates")
        # Documentation routes are fixed for the process lifetime.
        self.doc_routes = _scan_docs(self.docs_dir)
        if not debug:
            layout = _read_bytes(os.path.join(self.templates_dir, LAYOUT_TEMPLATE))
            self._layout = (
                _usable_layout(layout.decode("utf-8")) if layout is not None else FALLBACK_LAYOUT
            )
            self._docs = {}
            for route, path in self.doc_routes.items():
                with open(path, encoding="utf-8") as f:
                    self._docs[route] = _render_doc(f.read())
            self._static = {}
            if os.path.isdir(self.static_dir):
                for dirpath, _dirs, filenames in os.walk(self.static_dir):
                    for name in filenames:
                        full = os.path.join(dirpath, name)
                        rel = os.path.relpath(full, self.static_dir).replace(os.sep, "/")
                        with open(full, "rb") as f:
                            self._static[rel] = f.read()

    def layout(self):
        if not self.debug:
            return self._layout
        data = _read_bytes(os.path.join(self.templates_dir, LAYOUT_TEMPLATE))
        if data is None:
            return FALLBACK_LAYOUT
        return _usable_layout(data.decode("utf-8", errors="replace"))

    def doc(self, route):
        """Return (html fragment, title, preview) or None."""
        if route not in self.doc_routes:
            return None
        if not self.debug:
            return self._docs[route]
        data = _read_bytes(self.doc_routes[route])
        if data is None:
            return None
        return _render_doc(data.decode("utf-8", errors="replace"))

    def static(self, rel):
        """Return file bytes for a static asset, or None."""
        if not self.debug:
            return self._static.get(rel)
        path = _safe_join(self.static_dir, rel)
        if path is None:
            return None
        return _read_bytes(path)


RESOURCES = None


def resources():
    global RESOURCES
    if RESOURCES is None:
        RESOURCES = Resources(debug=False)
    return RESOURCES


def page(title, body, full_title=None, og=None):
    """Build an HTML page from the layout template.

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
    return string.Template(resources().layout()).safe_substitute(
        title=html.escape(page_title), og_tags=og_tags, body=body
    )


EDITOR_BODY = (
    '<h1>TextDrop</h1>\n'
    '<form action="/submit" method="post" enctype="application/x-www-form-urlencoded">\n'
    '<textarea name="content" required placeholder="Paste or type your text here"></textarea>\n'
    '<p><label>Format: <select name="mode">'
    '<option value="" selected>Plain text</option>'
    '<option value="markdown">Markdown</option>'
    "</select></label></p>\n"
    '<p><button type="submit">Save</button></p>\n'
    "</form>"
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
            return self._html(200, page("New note", EDITOR_BODY))
        if path in ("/health", "/_health"):
            if self.server.drained:
                return self._send(404, '{"status":"drained"}', JSON_TYPE)
            return self._send(200, json.dumps({"status": "active"}), JSON_TYPE)
        if path == "/_ops/drain":
            return self._drain()
        if path == "/robots.txt":
            return self._send(200, ROBOTS_TXT, "text/plain; charset=utf-8")
        if path == "/favicon.ico":
            data = resources().static("favicon.ico")
            if data is None:
                return self._not_found()
            return self._send(200, data, "image/x-icon")
        if path.startswith("/static/"):
            rel = path[len("/static/"):]
            data = resources().static(rel) if rel else None
            if data is None:
                return self._not_found()
            return self._send(200, data, guess_mime(rel))
        doc = resources().doc(path)
        if doc is not None:
            rendered, title, preview = doc
            doc_title = title if title is not None else "TextDrop"
            return self._html(
                200, page("", rendered, full_title=doc_title, og=(doc_title, preview))
            )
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
                f'<header class="note-id">Note {html.escape(note_id)}</header>\n'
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
        headers = {}
        user_id = ""
        identity = self.server.identity
        if identity is not None:
            user_id = self._cookie(UserIdentity.COOKIE)
            if not identity.is_valid(user_id):
                user_id = identity.new_token()
            headers["Set-Cookie"] = (
                f"{UserIdentity.COOKIE}={user_id}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Lax"
            )
        note_id = self.store.create(content, mode, user_id)
        headers["Location"] = f"/n/{note_id}"
        self._send(302, "", "text/plain; charset=utf-8", headers)

    def _cookie(self, name):
        jar = SimpleCookie()
        for raw in self.headers.get_all("Cookie") or []:
            try:
                jar.load(raw)
            except CookieError:
                continue
        morsel = jar.get(name)
        return morsel.value if morsel is not None else ""

    def _drain(self):
        secret = self.server.ops_secret
        auth = self.headers.get("Authorization")
        if secret and auth is not None and hmac.compare_digest(
            auth.encode("utf-8", "surrogateescape"), f"Bearer {secret}".encode("utf-8")
        ):
            self.server.drained = True
            return self._send(200, '{"status":"ok"}', JSON_TYPE)
        return self._send(401, '{"error":"unauthorized"}', JSON_TYPE)

    def _preview(self, content, mode):
        rendered, title, preview = render_content(content, mode)
        og_title = title if title is not None else "TextDrop"
        body = (
            '<header class="preview-label">Preview (not saved)</header>\n'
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
    parser.add_argument(
        "--debug",
        action="store_true",
        help="load templates, docs and static assets from ./templates, ./docs, ./static",
    )
    parser.add_argument(
        "--ops_secret",
        default=None,
        help="bearer token required by /_ops/drain (env: TEXTDROP_OPS_SECRET)",
    )
    parser.add_argument(
        "--id_seed",
        default=None,
        help="seed for signing user_id cookies (env: TEXTDROP_ID_SEED)",
    )
    args = parser.parse_args(argv)
    ops_secret = args.ops_secret if args.ops_secret is not None else os.environ.get("TEXTDROP_OPS_SECRET", "")
    id_seed = args.id_seed if args.id_seed is not None else os.environ.get("TEXTDROP_ID_SEED", "")
    host = args.host if args.host is not None else os.environ.get("TEXTDROP_HOST", "")
    if args.port is not None:
        port = args.port
    else:
        env_port = os.environ.get("TEXTDROP_PORT")
        try:
            port = int(env_port) if env_port else DEFAULT_PORT
        except ValueError:
            parser.error(f"invalid TEXTDROP_PORT: {env_port!r}")
    return host, port, args.debug, ops_secret, id_seed


def main(argv=None):
    global RESOURCES
    host, port, debug, ops_secret, id_seed = parse_args(sys.argv[1:] if argv is None else argv)
    RESOURCES = Resources(debug=debug)
    data_dir = os.environ.get("TEXTDROP_DATA_DIR", os.path.join(os.getcwd(), "textdrop-data"))
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    server.store = NoteStore(data_dir)
    server.drained = False
    server.ops_secret = ops_secret
    server.identity = UserIdentity(id_seed) if id_seed else None
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
