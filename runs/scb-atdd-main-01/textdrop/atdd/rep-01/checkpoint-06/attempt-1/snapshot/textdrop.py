"""TextDrop: a self-hosted text sharing service."""

import argparse
import hashlib
import hmac
import html
import json
import os
import secrets
import string
import sys
import mimetypes
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlsplit

from textdrop_markdown import render_document
from textdrop_storage import (
    DEFAULT_STORE,
    StoreConfigError,
    StoreError,
    format_timestamp,
    make_record,
    open_store,
    valid_note_id,
)

DEFAULT_PORT = 8080
ID_ALPHABET = string.ascii_letters + string.digits
ID_LENGTH = 8
MAX_BODY = 10 * 1024 * 1024
BUNDLE_ROOT = Path(__file__).resolve().parent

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
    ".json": "application/json",
    ".ico": "image/x-icon",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".txt": "text/plain",
    ".html": "text/html",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
}

RESOURCES = None  # set at startup


class RenderedNote:
    """A note's source plus its rendered HTML (None for plain text) and metadata."""

    __slots__ = ("content", "rendered", "title", "preview", "created_at")

    def __init__(self, content, rendered=None, title=None, preview="", created_at=""):
        self.content = content
        self.rendered = rendered
        self.title = title
        self.preview = preview
        self.created_at = created_at


def render_note(content, mode="", created_at=""):
    if mode == "markdown":
        rendered, title, preview = render_document(content)
        return RenderedNote(content, rendered, title, preview, created_at)
    return RenderedNote(content, created_at=created_at)


def _make_note_id(content, user_id=None):
    """Random note ID; the user identity (if any) is mixed into the derivation."""
    material = secrets.token_bytes(16) + b"\0" + (user_id or "").encode() + b"\0"
    material += content.encode("utf-8", "surrogatepass")
    n = int.from_bytes(hashlib.sha256(material).digest(), "big")
    out = []
    for _ in range(ID_LENGTH):
        n, r = divmod(n, len(ID_ALPHABET))
        out.append(ID_ALPHABET[r])
    return "".join(out)


class Identity:
    """Signed user_id tokens: '<hex random id>.<hex HMAC-SHA256(seed, id)>'."""

    _UID_RE = re.compile(r"[0-9a-f]{32}")
    _SIG_RE = re.compile(r"[0-9a-f]{64}")

    def __init__(self, seed):
        self._key = hashlib.sha256(b"textdrop-user-id\0" + seed.encode("utf-8", "surrogateescape")).digest()

    def _sig(self, uid):
        return hmac.new(self._key, uid.encode("ascii"), hashlib.sha256).hexdigest()

    def new(self):
        uid = secrets.token_hex(16)
        return uid, f"{uid}.{self._sig(uid)}"

    def verify(self, token):
        """Return the user id for a valid token, else None."""
        if not token or token.count(".") != 1:
            return None
        uid, sig = token.split(".")
        if not self._UID_RE.fullmatch(uid) or not self._SIG_RE.fullmatch(sig):
            return None
        if not hmac.compare_digest(sig, self._sig(uid)):
            return None
        return uid


class NoteStore:
    """Note storage on top of a pluggable backend (see textdrop_storage).

    Backend failures surface as StoreError; a missing note is None."""

    def __init__(self, backend):
        self.backend = backend

    def add(self, content, mode="", user_id=None):
        record = make_record(content, mode)
        for _ in range(16):
            note_id = _make_note_id(content, user_id)
            if self.backend.create(note_id, record):
                return note_id
        raise StoreError("could not allocate a unique note ID")

    def get(self, note_id):
        if not valid_note_id(note_id):
            return None
        record = self.backend.get(note_id)
        if record is None:
            return None
        return render_note(
            record["content"], record["mode"], format_timestamp(record.get("created_at"))
        )


DEFAULT_TEMPLATE = (
    "<!DOCTYPE html>\n"
    '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
    "<title>{{title}}</title>\n"
    "{{head}}"
    "<style>body{font-family:sans-serif;max-width:60em;margin:2em auto;padding:0 1em}"
    "textarea{width:100%;font-family:monospace}"
    "pre{background:#f4f4f4;padding:1em;overflow:auto}</style>\n"
    "</head>\n<body>\n"
    "{{body}}\n"
    "</body>\n</html>\n"
)

_PLACEHOLDER_RE = re.compile(r"\{\{(title|head|body)\}\}")


def page(title, body, og=None, template=None):
    og_tags = ""
    if og is not None:
        og_title, og_desc = og
        og_tags = (
            f'<meta property="og:title" content="{html.escape(og_title, quote=True)}">\n'
            f'<meta property="og:description" content="{html.escape(og_desc, quote=True)}">\n'
        )
    values = {"title": html.escape(title), "head": og_tags, "body": body}
    if template is None:
        template = RESOURCES.template() if RESOURCES is not None else DEFAULT_TEMPLATE
    # Single pass so placeholder-like text inside the values is never re-expanded.
    return _PLACEHOLDER_RE.sub(lambda m: values[m.group(1)], template)


def editor_page():
    return page(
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


def _created_html(note):
    if not note.created_at:
        return ""
    ts = html.escape(note.created_at, quote=True)
    return f'<p class="note-created">Created <time datetime="{ts}">{ts}</time></p>\n'


def note_page(note_id, note):
    return page(
        note.title or "TextDrop",
        f'<p class="note-nav">Note {html.escape(note_id)} | '
        f"<a href=\"/n/{note_id}/text\">Raw text</a> | <a href=\"/\">New note</a></p>\n"
        f"{_created_html(note)}"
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



def content_type_for(name):
    ext = os.path.splitext(name)[1].lower()
    ctype = MIME_OVERRIDES.get(ext) or mimetypes.guess_type(name)[0] or "application/octet-stream"
    if ctype.startswith("text/") or ctype in ("application/javascript", "application/json", "image/svg+xml"):
        ctype += "; charset=utf-8"
    return ctype


def _doc_routes(docs_dir):
    """Map route -> relative posix path for every .md file under docs_dir."""
    routes = {}
    if docs_dir.is_dir():
        for p in sorted(docs_dir.rglob("*.md")):
            if p.is_file():
                rel = p.relative_to(docs_dir).as_posix()
                routes["/" + rel[: -len(".md")]] = rel
    return routes


def _safe_rel(rel):
    """Validate a decoded relative path; return its parts or None."""
    if not rel or "\\" in rel or "\x00" in rel:
        return None
    parts = rel.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    return parts


def doc_page(source, template=None):
    rendered, title, preview = render_document(source)
    title = title or "TextDrop"
    return page(
        title,
        '<p class="note-nav"><a href="/">TextDrop</a></p>\n'
        f'<article class="markdown">\n{rendered}\n</article>',
        og=(title, preview or ""),
        template=template,
    )


class Resources:
    """Docs, static assets, and the page template: bundled (preloaded) or debug (filesystem)."""

    def __init__(self, debug=False):
        self.debug = debug
        if debug:
            base = Path.cwd()
        else:
            base = BUNDLE_ROOT
        self.static_dir = base / "static"
        self.docs_dir = base / "docs"
        self.templates_dir = base / "templates"
        self.doc_routes = _doc_routes(self.docs_dir)  # fixed for process lifetime
        if not debug:
            self._template = self._read_template()
            self._static = {}
            if self.static_dir.is_dir():
                for p in self.static_dir.rglob("*"):
                    if p.is_file():
                        self._static[p.relative_to(self.static_dir).as_posix()] = p.read_bytes()
            self._docs = {}
            for route, rel in self.doc_routes.items():
                source = (self.docs_dir / rel).read_text(encoding="utf-8")
                self._docs[route] = doc_page(source, self._template)

    def _read_template(self):
        try:
            return (self.templates_dir / "page.html").read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return DEFAULT_TEMPLATE

    def template(self):
        if self.debug:
            return self._read_template()
        return self._template

    def static(self, rel):
        """Return bytes for a static file, or None."""
        parts = _safe_rel(rel)
        if parts is None:
            return None
        if not self.debug:
            return self._static.get("/".join(parts))
        path = self.static_dir.joinpath(*parts)
        try:
            resolved = path.resolve()
            if not resolved.is_relative_to(self.static_dir.resolve()) or not resolved.is_file():
                return None
            return resolved.read_bytes()
        except OSError:
            return None

    def doc(self, route):
        """Return rendered HTML page for a doc route, or None."""
        rel = self.doc_routes.get(route)
        if rel is None:
            return None
        if not self.debug:
            return self._docs[route]
        try:
            source = (self.docs_dir / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None
        return doc_page(source)


class Handler(BaseHTTPRequestHandler):
    server_version = "TextDrop/1.0"
    protocol_version = "HTTP/1.1"
    store = None  # set at startup
    ops_secret = ""
    identity = None  # Identity when --id_seed is configured
    drained = False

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
            return self._html(200, editor_page())
        if path in ("/health", "/_health"):
            if Handler.drained:
                return self._send(404, "application/json", '{"status":"drained"}')
            return self._send(200, "application/json", json.dumps({"status": "active"}))
        if path == "/_ops/drain":
            return self._drain()
        if path == "/robots.txt":
            return self._send(200, "text/plain; charset=utf-8", ROBOTS_TXT)
        if path == "/favicon.ico":
            return self._static_file("favicon.ico")
        if path.startswith("/static/"):
            return self._static_file(unquote(path[len("/static/"):]))
        doc = RESOURCES.doc(path)
        if doc is not None:
            return self._html(200, doc)
        parts = path.split("/")
        # "/n/{id}" -> ["", "n", id]; "/n/{id}/text" -> ["", "n", id, "text"]
        if len(parts) in (3, 4) and parts[1] == "n" and parts[2]:
            if len(parts) == 4 and parts[3] != "text":
                return self._not_found()
            try:
                note = self.store.get(parts[2])
            except StoreError as e:
                self.log_message("storage read failed: %s", e)
                return self._error(500, "The note could not be loaded due to a storage error.")
            if note is None:
                return self._error(404, "Note not found.")
            if len(parts) == 3:
                return self._html(200, note_page(parts[2], note))
            return self._send(200, "text/plain; charset=utf-8", note.content)
        return self._not_found()

    def _drain(self):
        secret = self.ops_secret or ""
        auth = self.headers.get("Authorization")
        if secret and auth is not None and hmac.compare_digest(
            auth.encode("utf-8", "surrogateescape"),
            f"Bearer {secret}".encode("utf-8", "surrogateescape"),
        ):
            Handler.drained = True
            return self._send(200, "application/json", '{"status":"ok"}')
        return self._send(401, "application/json", '{"error":"unauthorized"}')

    def _cookie_user_token(self):
        for value in self.headers.get_all("Cookie") or []:
            for part in value.split(";"):
                name, sep, val = part.strip().partition("=")
                if sep and name.strip() == "user_id":
                    return val.strip().strip('"')
        return None

    def _static_file(self, rel):
        data = RESOURCES.static(rel)
        if data is None:
            return self._not_found()
        return self._send(200, content_type_for(rel), data)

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
        headers = {}
        user_id = None
        if self.identity is not None:
            token = self._cookie_user_token()
            user_id = self.identity.verify(token)
            if user_id is None:
                user_id, token = self.identity.new()
            headers["Set-Cookie"] = (
                f"user_id={token}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Lax"
            )
        try:
            note_id = self.store.add(content, mode, user_id)
        except StoreError as e:
            self.log_message("storage write failed: %s", e)
            return self._error(500, "The note could not be saved due to a storage error.")
        headers["Location"] = f"/n/{note_id}"
        self._send(
            302,
            "text/html; charset=utf-8",
            page("Redirecting", f'<p><a href="/n/{note_id}">/n/{note_id}</a></p>'),
            headers,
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
    parser.add_argument(
        "--debug",
        action="store_true",
        help="load templates, static assets and docs from ./templates, ./static and ./docs",
    )
    parser.add_argument("--ops_secret", default=None, help="bearer token for /_ops/drain")
    parser.add_argument("--id_seed", default=None, help="seed for signed user_id cookies")
    parser.add_argument(
        "--store",
        default=None,
        help="storage backend: local:<dir> or object:<json> (default: local:./)",
    )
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
    ops_secret = args.ops_secret if args.ops_secret is not None else environ.get("TEXTDROP_OPS_SECRET", "")
    id_seed = args.id_seed if args.id_seed is not None else environ.get("TEXTDROP_ID_SEED", "")
    store = args.store if args.store is not None else environ.get("TEXTDROP_STORE")
    if store is None:
        store = DEFAULT_STORE
    return host, port, args.debug, ops_secret, id_seed, store


def main(argv=None):
    global RESOURCES
    host, port, debug, ops_secret, id_seed, store_spec = parse_config(argv)
    try:
        backend = open_store(store_spec)
    except StoreConfigError as e:
        print(f"textdrop: storage configuration error: {e}", file=sys.stderr, flush=True)
        sys.exit(1)
    Handler.ops_secret = ops_secret
    Handler.identity = Identity(id_seed) if id_seed else None
    Handler.drained = False
    RESOURCES = Resources(debug=debug)
    Handler.store = NoteStore(backend)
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
