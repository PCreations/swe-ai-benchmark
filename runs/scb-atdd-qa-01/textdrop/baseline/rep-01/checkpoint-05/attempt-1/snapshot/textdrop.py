#!/usr/bin/env python3
"""TextDrop - a self-hosted text sharing service (stdlib only)."""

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
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from mdrender import render_markdown_meta

ID_ALPHABET = string.ascii_letters + string.digits
ID_LENGTH = 8
NOTE_ID_RE = re.compile(r"^[A-Za-z0-9]{4,12}$")
MAX_BODY = 10 * 1024 * 1024
VALID_MODES = ("", "markdown")


def _is_valid_utf8_text(s):
    try:
        s.encode("utf-8")
    except UnicodeEncodeError:  # lone surrogates, e.g. from JSON escapes
        return False
    return True


def _gen_note_id(content, user):
    """Derive a note ID from fresh randomness mixed with the user identity."""
    h = hashlib.sha256()
    h.update(secrets.token_bytes(32))
    h.update(user.encode("utf-8", "replace"))
    h.update(b"\x00")
    h.update(content.encode("utf-8", "replace"))
    n = int.from_bytes(h.digest(), "big")
    out = []
    for _ in range(ID_LENGTH):
        n, r = divmod(n, len(ID_ALPHABET))
        out.append(ID_ALPHABET[r])
    return "".join(out)


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _sign_uid(seed, uid):
    mac = hmac.new(seed.encode("utf-8", "surrogateescape"),
                   b"textdrop-user:" + uid.encode("ascii"), hashlib.sha256).digest()
    return _b64(mac)


def make_user_token(seed):
    uid = secrets.token_hex(16)
    return "%s.%s" % (uid, _sign_uid(seed, uid))


USER_TOKEN_RE = re.compile(r"^([0-9a-f]{32})\.([A-Za-z0-9_-]{43})$")


def valid_user_token(seed, token):
    if not seed or not token:
        return False
    m = USER_TOKEN_RE.match(token)
    if not m:
        return False
    return hmac.compare_digest(_sign_uid(seed, m.group(1)), m.group(2))


class Store:
    """SQLite-backed note store."""

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        if path != ":memory:":
            d = os.path.dirname(os.path.abspath(path))
            os.makedirs(d, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        with self.lock:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS notes ("
                "id TEXT PRIMARY KEY, content TEXT NOT NULL, mode TEXT NOT NULL,"
                " created REAL NOT NULL)"
            )
            self.conn.commit()

    def create(self, content, mode="", user=""):
        with self.lock:
            while True:
                nid = _gen_note_id(content, user)
                try:
                    self.conn.execute(
                        "INSERT INTO notes (id, content, mode, created) VALUES (?, ?, ?, ?)",
                        (nid, content, mode, time.time()),
                    )
                    self.conn.commit()
                    return nid
                except sqlite3.IntegrityError:
                    continue

    def get(self, nid):
        with self.lock:
            row = self.conn.execute(
                "SELECT content, mode FROM notes WHERE id = ?", (nid,)
            ).fetchone()
        return row

    def count(self):
        with self.lock:
            return self.conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]


BASE_DIR = os.path.dirname(os.path.abspath(__file__))

ROBOTS_TXT = (
    "User-agent: *\n"
    "Disallow: /n/\n"
    "Disallow: /submit\n"
    "Disallow: /render\n"
    "Disallow: /_health\n"
    "Disallow: /_ops/\n"
    "Allow: /\n"
)

DEFAULT_LAYOUT = (
    "<!DOCTYPE html>\n"
    '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
    '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
    "<title>{{title}}</title>\n{{head}}"
    '<link rel="stylesheet" href="/static/style.css">\n'
    "</head>\n<body>\n"
    '<header><a href="/">TextDrop</a></header>\n'
    "<main>\n{{body}}\n</main>\n</body>\n</html>\n"
)

MIME_OVERRIDES = {
    ".css": "text/css",
    ".js": "application/javascript",
    ".mjs": "application/javascript",
    ".ico": "image/x-icon",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".json": "application/json",
    ".txt": "text/plain",
    ".html": "text/html",
    ".htm": "text/html",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".map": "application/json",
    ".xml": "application/xml",
    ".pdf": "application/pdf",
}


def guess_mime(name):
    ext = os.path.splitext(name)[1].lower()
    if ext in MIME_OVERRIDES:
        return MIME_OVERRIDES[ext]
    guessed = mimetypes.guess_type(name)[0]
    return guessed or "application/octet-stream"


def _safe_rel(rel):
    """Validate a relative resource path; return its parts or None."""
    if not rel or "\x00" in rel or "\\" in rel:
        return None
    parts = rel.split("/")
    for part in parts:
        if part in ("", ".", "..") or part.startswith("."):
            return None
    return parts


def _read_file(path):
    try:
        if not os.path.isfile(path):
            return None
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return None


def _scan_docs(root):
    """Return {route: abs_path} for every .md file under root."""
    routes = {}
    if not os.path.isdir(root):
        return routes
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
        for fn in sorted(filenames):
            if fn.startswith(".") or not fn.endswith(".md"):
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            routes["/" + rel[:-3]] = full
    return routes


class Resources:
    """Templates, static assets and documentation (bundled or debug fs)."""

    def __init__(self, debug=False):
        self.debug = debug
        base = os.getcwd() if debug else BASE_DIR
        self.static_dir = os.path.join(base, "static")
        self.docs_dir = os.path.join(base, "docs")
        self.templates_dir = os.path.join(base, "templates")
        self.doc_paths = _scan_docs(self.docs_dir)
        self._layout = None
        self._docs = {}
        self._static = {}
        if not debug:
            self._layout = self._load_layout()
            for rel in self._iter_static():
                data = _read_file(os.path.join(self.static_dir, *rel.split("/")))
                if data is not None:
                    self._static[rel] = data
            for route, path in self.doc_paths.items():
                data = _read_file(path)
                if data is not None:
                    self._docs[route] = render_doc(data.decode("utf-8", "replace"))

    def _iter_static(self):
        out = []
        if not os.path.isdir(self.static_dir):
            return out
        for dirpath, _dirnames, filenames in os.walk(self.static_dir):
            for fn in filenames:
                rel = os.path.relpath(os.path.join(dirpath, fn), self.static_dir)
                out.append(rel.replace(os.sep, "/"))
        return out

    def _load_layout(self):
        data = _read_file(os.path.join(self.templates_dir, "page.html"))
        if data is None:
            return DEFAULT_LAYOUT
        return data.decode("utf-8", "replace")

    def layout(self):
        if self.debug:
            return self._load_layout()
        return self._layout or DEFAULT_LAYOUT

    def static(self, rel):
        parts = _safe_rel(rel)
        if parts is None:
            return None
        if self.debug:
            return _read_file(os.path.join(self.static_dir, *parts))
        return self._static.get("/".join(parts))

    def has_doc(self, route):
        return route in self.doc_paths

    def doc(self, route):
        if route not in self.doc_paths:
            return None
        if self.debug:
            data = _read_file(self.doc_paths[route])
            if data is None:
                return None
            return render_doc(data.decode("utf-8", "replace"))
        return self._docs.get(route)


RESOURCES = None


def _resources():
    global RESOURCES
    if RESOURCES is None:
        RESOURCES = Resources(False)
    return RESOURCES


_SLOT_RE = re.compile(r"\{\{\s*(title|head|body)\s*\}\}")


def page(title, body, exact_title=False, head_extra=""):
    if not exact_title:
        title = "%s - TextDrop" % title
    values = {"title": html.escape(title), "head": head_extra, "body": body}
    layout = _resources().layout()
    present = {m.group(1) for m in _SLOT_RE.finditer(layout)}
    out = _SLOT_RE.sub(lambda m: values[m.group(1)], layout)
    # Templates without slots (e.g. hand-edited debug templates) still get
    # the page content injected so it is never silently dropped.
    if "head" not in present and head_extra:
        out = _inject_before(out, "</head>", head_extra)
    if "body" not in present:
        out = _inject_before(out, "</body>", body)
    return out


def _inject_before(doc, tag, content):
    idx = doc.lower().rfind(tag)
    if idx < 0:
        return doc + content
    return doc[:idx] + content + doc[idx:]


def og_head(title, preview):
    return (
        '<meta property="og:title" content="%s">\n'
        '<meta property="og:description" content="%s">\n'
        % (html.escape(title, quote=True), html.escape(preview, quote=True))
    )


def render_doc(text):
    """Render a documentation page; returns (title, head_extra, body)."""
    rendered, title, preview = render_markdown_meta(text)
    title = title or "TextDrop"
    body = '<article class="markdown doc">\n%s\n</article>' % rendered
    return title, og_head(title, preview), body


def editor_html():
    return page(
        "New note",
        '<h1>New note</h1>\n'
        '<form method="post" action="/submit" enctype="application/x-www-form-urlencoded">\n'
        '<textarea name="content" required placeholder="Paste or type your text here"></textarea>\n'
        '<p><label>Mode <select name="mode">'
        '<option value="">Plain text</option>'
        '<option value="markdown">Markdown</option>'
        '</select></label></p>\n'
        '<p><button type="submit">Save</button></p>\n'
        "</form>",
    )


def render_page(content, mode, nid=None):
    """Render a note (stored when nid is given, else an ephemeral preview)."""
    if mode == "markdown":
        rendered, title, preview = render_markdown_meta(content)
        main = '<article class="markdown">\n%s\n</article>' % rendered
    else:
        title, preview = None, ""
        main = "<pre><code>%s</code></pre>" % html.escape(content, quote=True)
    og_title = title or "TextDrop"
    page_title = og_title if nid else "%s - Preview" % og_title
    head = og_head(og_title, preview)
    if nid:
        # The note's own headings come from the markdown, so the page
        # chrome avoids adding another heading element.
        meta = ('<p class="note-meta">Note %s &middot; '
                '<a href="/n/%s/text">Raw text</a></p>\n' % (nid, nid))
    else:
        meta = '<p class="note-meta">Preview &middot; not saved</p>\n'
    return page(page_title, meta + main, exact_title=True, head_extra=head)


def error_page(status, title, message):
    return page(
        "%d %s" % (status, title),
        "<h1>%d %s</h1>\n<p>%s</p>\n<p><a href=\"/\">Back to editor</a></p>"
        % (status, html.escape(title), html.escape(message)),
    )


class Handler(BaseHTTPRequestHandler):
    server_version = "TextDrop/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    # --- helpers -------------------------------------------------------
    def send(self, status, body, ctype, headers=None, head_only=False):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    def send_html(self, status, body, **kw):
        self.send(status, body, "text/html; charset=utf-8", **kw)

    def send_error_page(self, status, title, message, headers=None, head_only=False):
        self.send_html(status, error_page(status, title, message),
                       headers=headers, head_only=head_only)

    def not_found(self, head_only=False):
        self.send_error_page(404, "Not Found",
                             "The page you requested does not exist.",
                             head_only=head_only)

    # --- methods -------------------------------------------------------
    def do_GET(self, head_only=False):
        path = urlsplit(self.path).path
        store = self.server.store
        if path in ("/", "/submit"):
            return self.send_html(200, editor_html(), head_only=head_only)
        res = _resources()
        if path == "/robots.txt":
            return self.send(200, ROBOTS_TXT, "text/plain; charset=utf-8",
                             head_only=head_only)
        if path == "/favicon.ico":
            data = res.static("favicon.ico")
            if data is None:
                return self.not_found(head_only)
            return self.send(200, data, "image/x-icon", head_only=head_only)
        if path == "/static" or path.startswith("/static/"):
            rel = unquote(path[len("/static/"):]) if path.startswith("/static/") else ""
            data = res.static(rel)
            if data is None:
                return self.not_found(head_only)
            return self.send(200, data, guess_mime(rel), head_only=head_only)
        if path in ("/health", "/_health"):
            if self.server.drained:
                return self.send(404, '{"status":"drained"}', "application/json",
                                 head_only=head_only)
            body = json.dumps({"status": "active", "notes": store.count()})
            return self.send(200, body, "application/json", head_only=head_only)
        if path == "/_ops/drain":
            if not self._ops_authorized():
                return self.send(401, '{"error":"unauthorized"}', "application/json",
                                 head_only=head_only)
            self.server.drained = True
            return self.send(200, '{"status":"ok"}', "application/json",
                             head_only=head_only)
        if res.has_doc(path):
            doc = res.doc(path)
            if doc is None:
                return self.not_found(head_only)
            title, head, body = doc
            return self.send_html(200, page(title, body, exact_title=True,
                                            head_extra=head),
                                  head_only=head_only)
        m = re.match(r"^/n/([^/]+)(/text)?$", path)
        if m:
            nid, raw = m.group(1), m.group(2)
            row = store.get(nid) if NOTE_ID_RE.match(nid) else None
            if row is None:
                return self.not_found(head_only)
            content = row[0]
            if raw:
                return self.send(200, content, "text/plain; charset=utf-8",
                                 head_only=head_only)
            return self.send_html(200, render_page(content, row[1], nid),
                                  head_only=head_only)
        return self.not_found(head_only)

    def _ops_authorized(self):
        secret = self.server.ops_secret or ""
        if not secret:
            return False
        values = self.headers.get_all("Authorization") or []
        if len(values) != 1:
            return False
        # http.server decodes header bytes as latin-1, so this is lossless.
        got = values[0].encode("latin-1", "replace")
        expected = ("Bearer " + secret).encode("utf-8", "surrogateescape")
        return hmac.compare_digest(got, expected)

    def _user_cookie(self):
        """Return the request's user_id token if it is valid for the seed."""
        for raw in self.headers.get_all("Cookie") or []:
            for part in raw.split(";"):
                name, sep, value = part.strip().partition("=")
                if sep and name.strip() == "user_id":
                    v = value.strip()
                    if len(v) >= 2 and v[0] == v[-1] == '"':
                        v = v[1:-1]
                    if valid_user_token(self.server.id_seed, v):
                        return v
        return None

    def do_HEAD(self):
        return self.do_GET(head_only=True)

    def do_POST(self):
        path = urlsplit(self.path).path
        if path not in ("/submit", "/render"):
            self._drain()
            return self.not_found()
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            self.close_connection = True
            return self.send_error_page(400 if length < 0 else 413,
                                        "Bad Request" if length < 0 else "Payload Too Large",
                                        "Invalid request body.")
        raw = self.rfile.read(length) if length else b""
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype not in ("application/x-www-form-urlencoded", "application/json"):
            return self.send_error_page(
                400, "Bad Request",
                "Unsupported Content-Type; use application/x-www-form-urlencoded "
                "or application/json.")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return self.send_error_page(400, "Bad Request", "Content must be valid UTF-8.")
        if ctype == "application/json":
            try:
                data = json.loads(text) if text.strip() else None
            except ValueError:
                return self.send_error_page(400, "Bad Request", "Malformed JSON body.")
            if not isinstance(data, dict):
                return self.send_error_page(400, "Bad Request",
                                            "JSON body must be an object.")
            content = data.get("body", "")
            mode = data.get("mode", "")
            if content is None:
                content = ""
            if mode is None:
                mode = ""
            if not isinstance(content, str) or not isinstance(mode, str):
                return self.send_error_page(400, "Bad Request",
                                            "Fields 'body' and 'mode' must be strings.")
        else:
            try:
                fields = parse_qs(text, keep_blank_values=True, strict_parsing=False,
                                  encoding="utf-8", errors="strict")
            except UnicodeDecodeError:
                return self.send_error_page(400, "Bad Request",
                                            "Content must be valid UTF-8.")
            except ValueError:
                return self.send_error_page(400, "Bad Request", "Malformed form data.")
            content = fields.get("content", [""])[0]
            mode = fields.get("mode", [""])[0]
        if not _is_valid_utf8_text(content) or not _is_valid_utf8_text(mode):
            return self.send_error_page(400, "Bad Request", "Content must be valid UTF-8.")
        if mode not in VALID_MODES:
            return self.send_error_page(400, "Bad Request",
                                        "Unsupported rendering mode.")
        if not content.strip():
            return self.send_error_page(400, "Bad Request",
                                        "Content must not be empty.")
        if path == "/render":
            return self.send_html(200, render_page(content, mode))
        headers = {}
        user = ""
        seed = self.server.id_seed
        if seed:
            token = self._user_cookie()
            if token is None:
                token = make_user_token(seed)
                headers["Set-Cookie"] = (
                    "user_id=%s; Path=/; Max-Age=31536000; HttpOnly; SameSite=Lax"
                    % token)
            user = token.split(".", 1)[0]
        nid = self.server.store.create(content, mode, user)
        loc = "/n/%s" % nid
        headers["Location"] = loc
        self.send_html(302, page("Redirecting",
                                 '<p>Redirecting to <a href="%s">%s</a></p>' % (loc, loc)),
                       headers=headers)

    def _drain(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if 0 < length <= MAX_BODY:
                self.rfile.read(length)
            elif length:
                self.close_connection = True
        except ValueError:
            self.close_connection = True

    def _other(self):
        self._drain()
        self.not_found()

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _other


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="TextDrop text sharing service")
    p.add_argument("--host", default=None)
    p.add_argument("--port", type=int, default=None)
    p.add_argument("--db", default=None, help="SQLite database path")
    p.add_argument("--debug", action="store_true",
                   help="load templates, assets and docs from the working directory")
    p.add_argument("--ops_secret", "--ops-secret", dest="ops_secret", default=None,
                   help="bearer token required by /_ops/drain")
    p.add_argument("--id_seed", "--id-seed", dest="id_seed", default=None,
                   help="seed for signing user_id cookies")
    a = p.parse_args(argv)
    host = a.host if a.host is not None else os.environ.get("TEXTDROP_HOST", "")
    port = a.port
    if port is None:
        env = os.environ.get("TEXTDROP_PORT")
        port = int(env) if env else 8080
    db = a.db or os.environ.get("TEXTDROP_DB") or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "data", "textdrop.db")
    ops_secret = a.ops_secret if a.ops_secret is not None else os.environ.get(
        "TEXTDROP_OPS_SECRET", "")
    id_seed = a.id_seed if a.id_seed is not None else os.environ.get(
        "TEXTDROP_ID_SEED", "")
    return host, port, db, a.debug, ops_secret, id_seed


def main(argv=None):
    global RESOURCES
    host, port, db, debug, ops_secret, id_seed = parse_args(argv)
    RESOURCES = Resources(debug)
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    server.store = Store(db)
    server.ops_secret = ops_secret
    server.id_seed = id_seed
    server.drained = False
    sys.stderr.write("TextDrop listening on %s:%d\n" % (host or "0.0.0.0", port))
    sys.stderr.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
