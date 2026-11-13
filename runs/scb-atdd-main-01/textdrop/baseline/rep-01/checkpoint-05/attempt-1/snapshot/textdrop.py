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
import string
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

from tdmarkdown import render_document
from textdrop_bundle import BUNDLE

ID_ALPHABET = string.ascii_letters + string.digits
ID_LENGTH = 8
ID_RE = re.compile(r"^[A-Za-z0-9]{4,12}$")
MAX_BODY = 10 * 1024 * 1024
MODES = ("", "markdown")


class SubmissionError(Exception):
    pass


class NoteStore:
    """Thread-safe note store persisted as one file per note."""

    def __init__(self, directory):
        self.directory = directory
        self.lock = threading.Lock()
        self.cache = {}
        os.makedirs(directory, exist_ok=True)

    def _path(self, note_id):
        return os.path.join(self.directory, note_id + ".txt")

    def _mode_path(self, note_id):
        return os.path.join(self.directory, note_id + ".mode")

    @staticmethod
    def _new_id(user_id=None):
        if not user_id:
            return "".join(secrets.choice(ID_ALPHABET) for _ in range(ID_LENGTH))
        digest = hmac.new(user_id.encode("utf-8"), secrets.token_bytes(16),
                          hashlib.sha256).digest()
        return "".join(ID_ALPHABET[b % len(ID_ALPHABET)] for b in digest[:ID_LENGTH])

    def create(self, content, mode="", user_id=None):
        with self.lock:
            while True:
                note_id = self._new_id(user_id)
                if note_id not in self.cache and not os.path.exists(self._path(note_id)):
                    break
            self.cache[note_id] = (content, mode)
            try:
                if mode:
                    mtmp = self._mode_path(note_id) + ".tmp"
                    with open(mtmp, "w", encoding="utf-8") as f:
                        f.write(mode)
                    os.replace(mtmp, self._mode_path(note_id))
                tmp = self._path(note_id) + ".tmp"
                with open(tmp, "wb") as f:
                    f.write(content.encode("utf-8", "surrogatepass"))
                os.replace(tmp, self._path(note_id))
            except OSError:
                pass  # keep in memory even if disk persistence fails
            return note_id

    def get(self, note_id):
        if not ID_RE.match(note_id):
            return None
        with self.lock:
            if note_id in self.cache:
                return self.cache[note_id]
            try:
                with open(self._path(note_id), "rb") as f:
                    content = f.read().decode("utf-8", "surrogatepass")
            except OSError:
                return None
            mode = ""
            try:
                with open(self._mode_path(note_id), "r", encoding="utf-8") as f:
                    mode = f.read().strip()
            except OSError:
                pass
            if mode not in MODES:
                mode = ""
            self.cache[note_id] = (content, mode)
            return self.cache[note_id]


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


class UserTokens:
    """Generates and validates HMAC-signed user_id tokens bound to a seed."""

    def __init__(self, seed):
        self.key = hashlib.sha256(b"textdrop-user-id:" + seed.encode("utf-8")).digest()

    def _sig(self, nonce):
        return _b64(hmac.new(self.key, nonce.encode("ascii"), hashlib.sha256).digest())

    def new(self):
        nonce = _b64(secrets.token_bytes(16))
        return "%s.%s" % (nonce, self._sig(nonce))

    def valid(self, token):
        if not token or token.count(".") != 1:
            return False
        nonce, sig = token.split(".")
        if not re.match(r"^[A-Za-z0-9_-]+$", nonce) or not re.match(r"^[A-Za-z0-9_-]+$", sig):
            return False
        return hmac.compare_digest(sig, self._sig(nonce))


def json_body(obj):
    return json.dumps(obj, separators=(",", ":"))


class Resources:
    """Resolves docs, static assets and templates from the bundle or, in debug
    mode, from ./docs, ./static and ./templates under the working directory."""

    def __init__(self, debug=False, base=None):
        self.debug = debug
        self.base = os.path.abspath(base or os.getcwd())
        routes = {}
        for rel in BUNDLE["docs"]:
            if rel.endswith(".md"):
                routes["/" + rel[:-3]] = rel
        if debug:
            docs_dir = os.path.join(self.base, "docs")
            for dirpath, _dirs, files in os.walk(docs_dir):
                for name in files:
                    if name.endswith(".md"):
                        rel = os.path.relpath(os.path.join(dirpath, name), docs_dir)
                        rel = rel.replace(os.sep, "/")
                        routes["/" + rel[:-3]] = rel
        self.doc_routes = routes
        self._doc_cache = {}
        if not debug:
            for route, rel in routes.items():
                self._doc_cache[route] = self._render_doc(BUNDLE["docs"][rel])

    @staticmethod
    def _safe_rel(rel):
        if not rel or rel.startswith("/") or "\\" in rel or "\x00" in rel:
            return None
        parts = rel.split("/")
        if any(p in ("", ".", "..") for p in parts):
            return None
        return rel

    def read(self, kind, rel):
        rel = self._safe_rel(rel)
        if rel is None:
            return None
        if not self.debug:
            return BUNDLE[kind].get(rel)
        path = os.path.join(self.base, kind, *rel.split("/"))
        if not os.path.isfile(path):
            return None
        try:
            with open(path, "rb") as f:
                return f.read()
        except OSError:
            return None

    @staticmethod
    def _render_doc(data):
        text = data.decode("utf-8", "replace")
        rendered, title, preview = render_document(text)
        return title, '<div class="markdown">\n%s\n</div>' % rendered, preview

    def doc(self, route):
        rel = self.doc_routes.get(route)
        if rel is None:
            return None
        if not self.debug:
            return self._doc_cache.get(route)
        data = self.read("docs", rel)
        if data is None:
            return None
        return self._render_doc(data)

    def template(self, name):
        data = self.read("templates", name)
        if data is None:
            data = BUNDLE["templates"][name]
        return data.decode("utf-8", "replace")


RESOURCES = Resources(debug=False)

MIME_TYPES = {
    ".css": "text/css",
    ".js": "application/javascript",
    ".mjs": "application/javascript",
    ".json": "application/json",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".svg": "image/svg+xml",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".txt": "text/plain",
    ".html": "text/html",
    ".htm": "text/html",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".map": "application/json",
    ".xml": "application/xml",
    ".pdf": "application/pdf",
}


def guess_type(name):
    ext = os.path.splitext(name)[1].lower()
    if ext in MIME_TYPES:
        return MIME_TYPES[ext]
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


ROBOTS_TXT = (
    "User-agent: *\n"
    "Disallow: /n/\n"
    "Disallow: /submit\n"
    "Disallow: /render\n"
    "Disallow: /_health\n"
    "Disallow: /_ops/\n"
    "Allow: /\n"
)


def page(title, body, og=None):
    meta = ""
    if og is not None:
        meta = ('<meta property="og:title" content="%s">\n'
                '<meta property="og:description" content="%s">\n'
                % (html.escape(og[0], quote=True), html.escape(og[1], quote=True)))
    tpl = string.Template(RESOURCES.template("page.html"))
    return tpl.safe_substitute(title=html.escape(title), meta=meta, body=body)


def editor_page():
    return page(
    "TextDrop",
    '<h1><a href="/">TextDrop</a></h1>\n'
    '<form method="post" action="/submit" enctype="application/x-www-form-urlencoded">\n'
    '<p><textarea name="content" placeholder="Paste or type your text here" required></textarea></p>\n'
    '<p><label>Mode <select name="mode"><option value="">Plain text</option>'
    '<option value="markdown">Markdown</option></select></label></p>\n'
    '<p><button type="submit">Save</button></p>\n'
    "</form>",
    )


def error_page(status, message):
    from http import HTTPStatus

    try:
        phrase = HTTPStatus(status).phrase
    except ValueError:
        phrase = "Error"
    title = "%d %s" % (status, phrase)
    return page(
        title,
        "<h1>%s</h1>\n<p>%s</p>\n<p><a href=\"/\">Back to editor</a></p>"
        % (html.escape(title), html.escape(message)),
    )


def render_note(content, mode):
    """Return (html, title or None, preview) for the note content."""
    if mode == "markdown":
        rendered, title, preview = render_document(content)
        return '<div class="markdown">\n%s\n</div>' % rendered, title, preview
    rendered = "<pre><code>%s</code></pre>" % (
        html.escape(content, quote=True).replace("&#x27;", "&#39;"))
    return rendered, None, ""


class Handler(BaseHTTPRequestHandler):
    server_version = "TextDrop/1.0"
    protocol_version = "HTTP/1.1"
    store = None
    ops_secret = ""
    tokens = None
    state = {"drained": False}

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, status, body, ctype, headers=None, head_only=False):
        data = body.encode("utf-8", "surrogatepass") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    def _html(self, status, body, head_only=False):
        self._send(status, body, "text/html; charset=utf-8", head_only=head_only)

    def _error(self, status, message, head_only=False, headers=None):
        self._send(status, error_page(status, message), "text/html; charset=utf-8",
                   headers=headers, head_only=head_only)

    def _path(self):
        return urlsplit(self.path).path

    def _handle_get(self, head_only=False):
        path = self._path()
        if path in ("/", "/submit"):
            return self._html(200, editor_page(), head_only)
        if path in ("/health", "/_health"):
            if self.state["drained"]:
                return self._send(404, json_body({"status": "drained"}),
                                  "application/json", head_only=head_only)
            return self._send(200, json_body({"status": "active"}),
                              "application/json", head_only=head_only)
        if path == "/_ops/drain" and not head_only:
            return self._drain()
        if path == "/robots.txt":
            return self._send(200, ROBOTS_TXT, "text/plain", head_only=head_only)
        if path == "/favicon.ico":
            data = RESOURCES.read("static", "favicon.ico")
            if data is None:
                return self._error(404, "The requested page was not found.", head_only)
            return self._send(200, data, "image/x-icon", head_only=head_only)
        if path == "/static" or path.startswith("/static/"):
            rel = unquote(path[len("/static/"):]) if path.startswith("/static/") else ""
            data = RESOURCES.read("static", rel)
            if data is None:
                return self._error(404, "The requested file was not found.", head_only)
            return self._send(200, data, guess_type(rel), head_only=head_only)
        doc = RESOURCES.doc(path)
        if doc is not None:
            title, rendered, preview = doc
            title = title if title is not None else "TextDrop"
            body = '<h1><a href="/">TextDrop</a></h1>\n%s' % rendered
            return self._html(200, page(title, body, (title, preview)), head_only)
        parts = path.split("/")
        # /n/{id} -> ['', 'n', id]; /n/{id}/text -> ['', 'n', id, 'text']
        if len(parts) >= 3 and parts[1] == "n" and parts[2]:
            note_id = parts[2]
            if len(parts) == 3 or (len(parts) == 4 and parts[3] == "text"):
                note = self.store.get(note_id)
                if note is None:
                    return self._error(404, "Note not found.", head_only)
                content, mode = note
                if len(parts) == 4:
                    return self._send(200, content, "text/plain; charset=utf-8",
                                      head_only=head_only)
                rendered, title, preview = render_note(content, mode)
                body = (
                    '<h1><a href="/">TextDrop</a></h1>\n'
                    '<p><a href="/n/%s/text">Raw text</a></p>\n'
                    "%s"
                ) % (note_id, rendered)
                og_title = title if title is not None else "TextDrop"
                return self._html(200, page(og_title, body, (og_title, preview)),
                                  head_only)
        return self._error(404, "The requested page was not found.", head_only)

    def _drain(self):
        secret = self.ops_secret or ""
        auth = self.headers.get("Authorization")
        ok = False
        if secret and auth is not None:
            ok = hmac.compare_digest(auth.encode("utf-8", "surrogateescape"),
                                     ("Bearer " + secret).encode("utf-8", "surrogateescape"))
        if not ok:
            return self._send(401, json_body({"error": "unauthorized"}), "application/json")
        self.state["drained"] = True
        return self._send(200, json_body({"status": "ok"}), "application/json")

    def _incoming_user_id(self):
        raw = self.headers.get("Cookie")
        if not raw:
            return None
        for part in raw.split(";"):
            name, sep, value = part.strip().partition("=")
            if sep and name.strip() == "user_id":
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] == '"':
                    value = value[1:-1]
                if self.tokens.valid(value):
                    return value
        return None

    def do_GET(self):
        self._handle_get()

    def do_HEAD(self):
        self._handle_get(head_only=True)

    def do_POST(self):
        path = self._path()
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0:
            self.close_connection = True
            return self._error(400, "Invalid Content-Length.")
        if length > MAX_BODY:
            self.close_connection = True
            return self._error(413, "Submission too large.")
        raw = self.rfile.read(length) if length else b""

        if path not in ("/submit", "/render"):
            return self._error(404, "The requested page was not found.")

        try:
            content, mode = self._parse_submission(raw)
        except SubmissionError as exc:
            return self._error(400, str(exc))
        if path == "/render":
            rendered, title, preview = render_note(content, mode)
            og_title = title if title is not None else "TextDrop"
            body = ('<h1><a href="/">TextDrop</a></h1>\n'
                    '<p><em>Preview (not saved)</em></p>\n%s') % rendered
            return self._html(200, page(og_title + " - Preview", body,
                                        (og_title, preview)))
        headers = {}
        user_id = None
        if self.tokens is not None:
            user_id = self._incoming_user_id()
            if user_id is None:
                user_id = self.tokens.new()
            headers["Set-Cookie"] = ("user_id=%s; Path=/; Max-Age=31536000; HttpOnly; "
                                     "SameSite=Lax" % user_id)
        note_id = self.store.create(content, mode, user_id)
        location = "/n/" + note_id
        headers["Location"] = location
        self._send(302, page("Redirecting", '<p><a href="%s">%s</a></p>' % (location, location)),
                   "text/html; charset=utf-8", headers=headers)

    def _parse_submission(self, raw):
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype not in ("application/x-www-form-urlencoded", "application/json"):
            raise SubmissionError(
                "Unsupported Content-Type; use application/x-www-form-urlencoded "
                "or application/json.")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            raise SubmissionError("Content must be valid UTF-8.")
        if ctype == "application/json":
            try:
                data = json.loads(text)
            except ValueError:
                raise SubmissionError("Request body is not valid JSON.")
            if not isinstance(data, dict):
                raise SubmissionError("JSON submission must be an object.")
            content = data.get("body")
            if content is None:
                content = data.get("content", "")
            mode = data.get("mode")
            if mode is None:
                mode = ""
            if not isinstance(content, str):
                raise SubmissionError("Field 'body' must be a string.")
            if not isinstance(mode, str):
                raise SubmissionError("Unsupported rendering mode.")
        else:
            try:
                fields = parse_qs(text, keep_blank_values=True, errors="strict")
            except UnicodeDecodeError:
                raise SubmissionError("Content must be valid UTF-8.")
            if "content" in fields:
                content = fields["content"][0]
            else:
                content = fields.get("body", [""])[0]
            mode = fields.get("mode", [""])[0]
        try:
            content.encode("utf-8")
            mode.encode("utf-8")
        except UnicodeEncodeError:
            raise SubmissionError("Content must be valid UTF-8.")
        if mode not in MODES:
            raise SubmissionError("Unsupported rendering mode.")
        if not content.strip():
            raise SubmissionError("Content must not be empty.")
        return content, mode

    def _not_allowed(self):
        self._error(405, "Method not allowed.")

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _not_allowed


def main(argv=None):
    parser = argparse.ArgumentParser(description="TextDrop text sharing service")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", default=None)
    parser.add_argument("--debug", action="store_true",
                        help="load templates, docs and static files from ./templates, "
                             "./docs and ./static (re-read on every request)")
    parser.add_argument("--ops_secret", "--ops-secret", dest="ops_secret", default=None)
    parser.add_argument("--id_seed", "--id-seed", dest="id_seed", default=None)
    args = parser.parse_args(argv)

    ops_secret = (args.ops_secret if args.ops_secret is not None
                  else os.environ.get("TEXTDROP_OPS_SECRET", ""))
    id_seed = (args.id_seed if args.id_seed is not None
               else os.environ.get("TEXTDROP_ID_SEED", ""))
    Handler.ops_secret = ops_secret or ""
    Handler.tokens = UserTokens(id_seed) if id_seed else None
    Handler.state = {"drained": False}

    global RESOURCES
    RESOURCES = Resources(debug=args.debug)

    host = args.host if args.host is not None else os.environ.get("TEXTDROP_HOST", "")
    port_raw = args.port if args.port is not None else os.environ.get("TEXTDROP_PORT", "8080")
    try:
        port = int(port_raw)
        if not 0 <= port <= 65535:
            raise ValueError
    except ValueError:
        parser.error("invalid port: %r" % port_raw)

    data_dir = os.environ.get(
        "TEXTDROP_DATA_DIR",
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"),
    )
    Handler.store = NoteStore(data_dir)

    ThreadingHTTPServer.allow_reuse_address = True
    ThreadingHTTPServer.daemon_threads = True
    server = ThreadingHTTPServer((host, port), Handler)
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
