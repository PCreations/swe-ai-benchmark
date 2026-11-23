#!/usr/bin/env python3
"""TextDrop - a self-hosted text sharing service."""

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
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from markdown_render import render_markdown_meta  # noqa: E402
from storage import BackendError, StoreConfigError, normalize_iso, open_store, utc_now_iso  # noqa: E402,E501

ID_ALPHABET = string.ascii_letters + string.digits
ID_LENGTH = 8
MAX_BODY = 10 * 1024 * 1024
MAX_DISCARD = 64 * 1024 * 1024
SUPPORTED_MODES = ("", "markdown")


class NoteStore:
    """ID generation and record shaping on top of a pluggable backend."""

    def __init__(self, backend=None):
        self.backend = backend
        self._lock = threading.Lock()

    def create(self, content, mode="", user=""):
        """Persist a note; raises storage.BackendError on failure."""
        if self.backend is None:
            self.backend = open_store("local:./")
        with self._lock:
            while True:
                digest = hashlib.sha256(
                    user.encode("utf-8", "surrogatepass") + b"\0" + secrets.token_bytes(16)
                    + content.encode("utf-8", "surrogatepass")).digest()
                note_id = "".join(ID_ALPHABET[b % len(ID_ALPHABET)] for b in digest[:ID_LENGTH])
                if self.backend.exists(note_id):
                    continue
                record = {"content": content, "mode": mode,
                          "created_at": utc_now_iso(), "user": user}
                if self.backend.put(note_id, record):
                    return note_id

    def get(self, note_id):
        """Return record dict or None; raises storage.BackendError on failure."""
        if self.backend is None:
            return None
        return self.backend.get(note_id)

    def count(self):
        if self.backend is None:
            return 0
        try:
            return self.backend.count()
        except Exception:
            return 0


STORE = NoteStore()
START_TIME = time.time()

NOTE_RE = re.compile(r"^/n/([A-Za-z0-9]{1,64})$")
BAD_PERCENT_RE = re.compile(r"%(?![0-9A-Fa-f]{2})")
NOTE_TEXT_RE = re.compile(r"^/n/([A-Za-z0-9]{1,64})/text$")


import bundled_assets  # noqa: E402

DEBUG = False
OPS_SECRET = ""
ID_SEED = ""
DRAINED = False
STORE_SPEC = "local:./"


def _b64(data):
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _sign_user(nonce):
    return _b64(hmac.new(ID_SEED.encode("utf-8", "surrogateescape"),
                         b"user_id:" + nonce.encode("ascii"), hashlib.sha256).digest()[:18])


def new_user_token():
    nonce = _b64(secrets.token_bytes(12))
    return nonce + "." + _sign_user(nonce)


_TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{1,64}\.[A-Za-z0-9_-]{1,64}")


def valid_user_token(token):
    if not ID_SEED or not token or not _TOKEN_RE.fullmatch(token):
        return False
    nonce, sig = token.split(".", 1)
    return hmac.compare_digest(sig, _sign_user(nonce))


def parse_cookies(header):
    cookies = {}
    for part in (header or "").split(";"):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip()
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] == '"':
            v = v[1:-1]
        cookies.setdefault(k, v)
    return cookies

ROBOTS_TXT = (
    "User-agent: *\n"
    "Disallow: /n/\n"
    "Disallow: /submit\n"
    "Disallow: /render\n"
    "Disallow: /_health\n"
    "Disallow: /_ops/\n"
    "Allow: /\n"
)

MIME_TYPES = {
    ".css": "text/css",
    ".js": "application/javascript",
    ".mjs": "application/javascript",
    ".json": "application/json",
    ".html": "text/html",
    ".htm": "text/html",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".map": "application/json",
    ".xml": "application/xml",
    ".pdf": "application/pdf",
    ".wasm": "application/wasm",
}


def guess_mime(name):
    ext = os.path.splitext(name)[1].lower()
    if ext in MIME_TYPES:
        return MIME_TYPES[ext]
    guessed = mimetypes.guess_type(name)[0]
    return guessed or "application/octet-stream"


def _safe_rel(rel):
    """Return a normalised relative path, or None if unsafe / empty."""
    if not rel or "\x00" in rel or "\\" in rel:
        return None
    parts = rel.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    return "/".join(parts)


def _read_disk(base, rel):
    rel = _safe_rel(rel)
    if rel is None:
        return None
    root = os.path.realpath(os.path.join(os.getcwd(), base))
    full = os.path.realpath(os.path.join(root, *rel.split("/")))
    if not full.startswith(root + os.sep) or not os.path.isfile(full):
        return None
    try:
        with open(full, "rb") as fh:
            return fh.read()
    except OSError:
        return None


def load_resource(kind, rel):
    """kind in ('static', 'docs', 'templates'); returns bytes or None."""
    if DEBUG:
        return _read_disk(kind, rel)
    table = {"static": bundled_assets.STATIC, "docs": bundled_assets.DOCS,
             "templates": bundled_assets.TEMPLATES}[kind]
    rel = _safe_rel(rel)
    return table.get(rel) if rel is not None else None


FALLBACK_TEMPLATE = (
    "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
    "<title>{{title}}</title>\n{{head}}<link rel=\"stylesheet\" href=\"/static/style.css\">\n"
    "</head>\n<body>\n<header><a href=\"/\">TextDrop</a></header>\n"
    "<main>\n{{body}}\n</main>\n</body>\n</html>\n"
)


def _template():
    data = load_resource("templates", "page.html")
    if data is None and DEBUG:
        data = bundled_assets.TEMPLATES.get("page.html")
    if data is None:
        return FALLBACK_TEMPLATE
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return FALLBACK_TEMPLATE


_PLACEHOLDER_RE = re.compile(r"\{\{\s*(title|head|body)\s*\}\}")


def page(title, body, full_title=None, head_extra=""):
    if full_title is None:
        full_title = title + " - TextDrop"
    values = {"title": html.escape(full_title, quote=False), "head": head_extra, "body": body}
    return _fill_template(_template(), values)


_TITLE_EL_RE = re.compile(r"(<title[^>]*>)(.*?)(</title\s*>)", re.I | re.S)
_HEAD_CLOSE_RE = re.compile(r"</head\s*>", re.I)
_BODY_CLOSE_RE = re.compile(r"</body\s*>", re.I)


def _fill_template(tpl, values):
    """Substitute {{title}}/{{head}}/{{body}}; for templates lacking a
    placeholder, inject the value at the natural location instead so that
    page content is never dropped."""
    present = {m.group(1) for m in _PLACEHOLDER_RE.finditer(tpl)}
    values = dict(values)
    if "title" not in present:
        if _TITLE_EL_RE.search(tpl):
            tpl = _TITLE_EL_RE.sub(lambda m: m.group(1) + "{{title}}" + m.group(3), tpl, count=1)
        else:
            values["head"] = "<title>" + values["title"] + "</title>\n" + values["head"]
    if "head" not in present:
        m = _HEAD_CLOSE_RE.search(tpl)
        if m:
            tpl = tpl[:m.start()] + "{{head}}" + tpl[m.start():]
        else:
            values["body"] = values["head"] + values["body"]
    if "body" not in present:
        m = _BODY_CLOSE_RE.search(tpl)
        if m:
            tpl = tpl[:m.start()] + "{{body}}" + tpl[m.start():]
        else:
            tpl = tpl + "{{body}}"
    return _PLACEHOLDER_RE.sub(lambda m: values[m.group(1)], tpl)


def _scan_doc_routes():
    """Map route -> relative doc path, fixed at startup."""
    routes = {}
    if DEBUG:
        base = os.path.join(os.getcwd(), "docs")
        rels = []
        for dirpath, dirnames, filenames in os.walk(base):
            for name in filenames:
                full = os.path.join(dirpath, name)
                rels.append(os.path.relpath(full, base).replace(os.sep, "/"))
    else:
        rels = list(bundled_assets.DOCS)
    for rel in rels:
        if rel.endswith(".md") and _safe_rel(rel):
            routes["/" + rel[:-3]] = rel
    return routes


DOC_ROUTES = {}
_DOC_CACHE = {}


def render_doc(rel):
    """Return full HTML page for a doc, or None if unavailable."""
    if not DEBUG and rel in _DOC_CACHE:
        return _DOC_CACHE[rel]
    data = load_resource("docs", rel)
    if data is None:
        return None
    source = data.decode("utf-8", errors="replace")
    rendered, title, preview = render_markdown_meta(source)
    shown = title if title is not None else "TextDrop"
    body = '<article class="markdown-body">\n' + rendered + "\n</article>"
    result = page(shown, body, full_title=shown, head_extra=og_tags(shown, preview))
    if not DEBUG:
        _DOC_CACHE[rel] = result
    return result


def init_resources():
    global DOC_ROUTES
    DOC_ROUTES = _scan_doc_routes()
    _DOC_CACHE.clear()
    if not DEBUG:
        for rel in DOC_ROUTES.values():
            render_doc(rel)


def editor_page():
    return page(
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
            return self._html(200, editor_page())
        if path == "/_ops/drain":
            return self._ops_drain()
        if path in ("/health", "/_health"):
            if DRAINED:
                return self._send(404, '{"status":"drained"}', "application/json")
            body = json.dumps(
                {
                    "status": "active",
                    "notes": STORE.count(),
                    # Whole seconds: consecutive requests (e.g. /health
                    # vs /_health) report identical bodies.
                    "uptime_seconds": float(int(max(0.0, time.time() - START_TIME))),
                }
            )
            return self._send(200, body, "application/json")
        if path == "/robots.txt":
            return self._send(200, ROBOTS_TXT, "text/plain")
        if path == "/favicon.ico":
            return self._static("favicon.ico", "image/x-icon")
        if path == "/static" or path.startswith("/static/"):
            return self._static(unquote(path[len("/static/"):]))
        if path in DOC_ROUTES:
            doc = render_doc(DOC_ROUTES[path])
            if doc is None:
                return self._error(404, "Not Found", "The requested page was not found.")
            return self._html(200, doc)
        m = NOTE_TEXT_RE.match(path)
        if m:
            note = self._load_note(m.group(1))
            if note is False:
                return None
            if note is None:
                return self._error(404, "Not Found", "The requested page was not found.")
            return self._send(200, note["content"], "text/plain; charset=utf-8")
        m = NOTE_RE.match(path)
        if m:
            note_id = m.group(1)
            note = self._load_note(note_id)
            if note is False:
                return None
            if note is None:
                return self._error(404, "Not Found", "The requested page was not found.")
            inner, title, preview = render_note(note["content"], note["mode"])
            created = normalize_iso(note.get("created_at"))
            created_html = ""
            if created:
                created_html = ' &middot; Created <time>%s</time>' % created
            body = (
                '<p class="note-meta">Note ' + html.escape(note_id) + created_html
                + ' &middot; <a href="/n/' + note_id + '/text">Raw text</a></p>\n' + inner
            )
            shown = title if title is not None else "TextDrop"
            return self._html(200, page("Note " + note_id, body, full_title=shown,
                                        head_extra=og_tags(shown, preview)))
        return self._error(404, "Not Found", "The requested page was not found.")

    def _load_note(self, note_id):
        """Return note dict, None if missing, or False after sending a 500."""
        try:
            return STORE.get(note_id)
        except Exception as exc:  # BackendError or unexpected failure
            sys.stderr.write("storage read failed for %s: %s\n" % (note_id, exc))
            self._error(500, "Internal Server Error",
                        "The note could not be loaded. Please try again later.")
            return False

    def _ops_drain(self):
        global DRAINED
        auth = self.headers.get("Authorization")
        ok = bool(OPS_SECRET) and auth is not None and hmac.compare_digest(
            auth.encode("utf-8", "surrogateescape"),
            ("Bearer " + OPS_SECRET).encode("utf-8", "surrogateescape"))
        if not ok:
            return self._send(401, '{"error":"unauthorized"}', "application/json")
        DRAINED = True
        return self._send(200, '{"status":"ok"}', "application/json")

    def _static(self, rel, ctype=None):
        data = load_resource("static", rel)
        if data is None:
            return self._error(404, "Not Found", "The requested page was not found.")
        headers = {"Cache-Control": "no-cache"} if DEBUG else {}
        return self._send(200, data, ctype or guess_mime(rel), headers)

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
            content = form.get("content", [""])[0]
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
        headers = {}
        user = ""
        if ID_SEED:
            user = parse_cookies(self.headers.get("Cookie")).get("user_id", "")
            if not valid_user_token(user):
                user = new_user_token()
            headers["Set-Cookie"] = ("user_id=%s; Path=/; Max-Age=31536000; HttpOnly; "
                                     "SameSite=Lax" % user)
        try:
            note_id = STORE.create(content, mode, user)
        except Exception as exc:  # BackendError or unexpected failure
            sys.stderr.write("storage write failed: %s\n" % exc)
            return self._error(500, "Internal Server Error",
                               "The note could not be saved. Please try again later.")
        headers["Location"] = "/n/" + note_id
        self._send(302, "", "text/plain; charset=utf-8", headers)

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
    parser.add_argument("--debug", action="store_true", default=False)
    parser.add_argument("--ops_secret", "--ops-secret", dest="ops_secret", default=None)
    parser.add_argument("--id_seed", "--id-seed", dest="id_seed", default=None)
    parser.add_argument("--store", dest="store", default=None)
    args = parser.parse_args(argv)
    global STORE_SPEC
    if args.store is not None:
        STORE_SPEC = args.store
    else:
        STORE_SPEC = os.environ.get("TEXTDROP_STORE") or "local:./"
    global OPS_SECRET, ID_SEED
    OPS_SECRET = (args.ops_secret if args.ops_secret is not None
                  else os.environ.get("TEXTDROP_OPS_SECRET", "")) or ""
    ID_SEED = (args.id_seed if args.id_seed is not None
               else os.environ.get("TEXTDROP_ID_SEED", "")) or ""
    host = args.host if args.host is not None else os.environ.get("TEXTDROP_HOST", "")
    if args.port is not None:
        port = args.port
    else:
        env_port = os.environ.get("TEXTDROP_PORT")
        try:
            port = int(env_port) if env_port else 8080
        except ValueError:
            parser.error("invalid TEXTDROP_PORT: %r" % env_port)
    return host, port, args.debug


def main(argv=None):
    global DEBUG
    host, port, DEBUG = parse_args(argv)
    try:
        STORE.backend = open_store(STORE_SPEC)
    except StoreConfigError as exc:
        sys.stderr.write("textdrop: storage configuration error: %s\n" % exc)
        sys.exit(2)
    except Exception as exc:
        sys.stderr.write("textdrop: storage initialisation failed: %s\n" % exc)
        sys.exit(2)
    init_resources()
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
