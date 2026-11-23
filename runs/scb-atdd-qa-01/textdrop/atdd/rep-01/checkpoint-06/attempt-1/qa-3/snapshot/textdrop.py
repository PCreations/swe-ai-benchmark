"""TextDrop: a small self-hosted text sharing service."""

import argparse
import base64
import hashlib
import hmac
import html
import http.client
import json
import mimetypes
import os
import re
import secrets
import string
import sys
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote_to_bytes, urlsplit

from mdrender import render_document

DEFAULT_PORT = 8080
DEFAULT_STORE = "local:./"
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


class StoreError(Exception):
    """A storage backend operation failed (not a missing note)."""


class ConfigError(Exception):
    """The storage configuration is invalid or the backend is unusable."""


def _now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def format_timestamp(value):
    """Normalise an ISO 8601 timestamp to YYYY-MM-DDTHH:MM:SSZ (UTC)."""
    if not isinstance(value, str) or not value:
        return None
    v = value.strip()
    if v.endswith(("Z", "z")):
        v = v[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(v)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _make_record(content, mode, created_at):
    return {"content": content, "mode": mode if mode in MODES else "", "created_at": created_at}


class LocalStore:
    """File-backed note storage; one UTF-8 file per note plus a metadata file."""

    def __init__(self, directory):
        self.directory = os.path.abspath(directory)
        try:
            os.makedirs(self.directory, exist_ok=True)
        except OSError as exc:
            raise ConfigError(f"cannot use local storage directory {directory!r}: {exc}")
        if not os.path.isdir(self.directory) or not os.access(self.directory, os.W_OK):
            raise ConfigError(f"local storage directory {directory!r} is not writable")
        self._lock = threading.Lock()

    def _path(self, note_id):
        return os.path.join(self.directory, note_id + ".txt")

    def _meta_path(self, note_id):
        return os.path.join(self.directory, note_id + ".meta.json")

    def create(self, content, mode="", user_id=""):
        data = content.encode("utf-8")
        try:
            with self._lock:
                while True:
                    note_id = _derive_note_id(data, user_id)
                    try:
                        fd = os.open(self._path(note_id), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
                    except FileExistsError:
                        continue
                    with os.fdopen(fd, "wb") as f:
                        f.write(data)
                    with open(self._meta_path(note_id), "w", encoding="utf-8") as f:
                        json.dump({"mode": mode, "created_at": _now_iso()}, f)
                    return note_id
        except OSError as exc:
            raise StoreError(str(exc))

    def get(self, note_id):
        if not ID_RE.match(note_id):
            return None
        try:
            with open(self._path(note_id), "rb") as f:
                content = f.read().decode("utf-8")
            mtime = os.path.getmtime(self._path(note_id))
        except FileNotFoundError:
            return None
        except (OSError, UnicodeDecodeError) as exc:
            raise StoreError(str(exc))
        meta = {}
        try:
            with open(self._meta_path(note_id), encoding="utf-8") as f:
                meta = json.load(f)
            if not isinstance(meta, dict):
                meta = {}
        except (OSError, ValueError):
            meta = {}
        created = format_timestamp(meta.get("created_at")) or datetime.fromtimestamp(
            mtime, timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
        return _make_record(content, meta.get("mode", ""), created)


class ObjectStore:
    """S3-compatible object storage (path-style, AWS Signature Version 4)."""

    KEYS = ("url", "key_id", "key_secret", "container")
    TIMEOUT = 15
    WRITE_CACHE_SIZE = 10000
    TRANSIENT_STATUSES = (500, 502, 503, 504)
    READ_RETRY_DELAYS = (0.1, 0.3, 0.6)

    def __init__(self, url, key_id, key_secret, container):
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ConfigError(f"invalid object storage url {url!r}")
        if not container or "/" in container:
            raise ConfigError(f"invalid container name {container!r}")
        self.scheme = parts.scheme
        self.netloc = parts.netloc
        self.host = parts.hostname
        self.port = parts.port
        self.prefix = parts.path.rstrip("/")
        self.key_id = key_id
        self.key_secret = key_secret
        self.container = container
        # Records written by this process, used to guarantee read-after-write
        # consistency when the provider has not yet made a new object visible.
        self._written = OrderedDict()
        self._written_lock = threading.Lock()
        m = re.search(r"s3[.-]([a-z0-9-]+)\.amazonaws\.com", self.host)
        self.region = m.group(1) if m and m.group(1) != "external-1" else "us-east-1"
        try:
            status, _ = self._request("HEAD", "")
        except OSError as exc:
            raise ConfigError(f"cannot reach object storage at {url}: {exc}")
        if status != 200:
            raise ConfigError(
                f"object storage container {container!r} is not accessible (HTTP {status})"
            )

    def _path(self, key):
        path = f"{self.prefix}/{quote(self.container, safe='-_.~')}"
        if key:
            path += "/" + quote(key, safe="-_.~/")
        return path

    def _sign(self, method, path, headers, payload_hash):
        now = datetime.now(timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        datestamp = now.strftime("%Y%m%d")
        headers["x-amz-date"] = amz_date
        headers["x-amz-content-sha256"] = payload_hash
        signed = sorted(k.lower() for k in headers)
        lower = {k.lower(): str(v).strip() for k, v in headers.items()}
        canonical_headers = "".join(f"{k}:{lower[k]}\n" for k in signed)
        signed_headers = ";".join(signed)
        canonical = "\n".join([method, path, "", canonical_headers, signed_headers, payload_hash])
        scope = f"{datestamp}/{self.region}/s3/aws4_request"
        to_sign = "\n".join(
            ["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()]
        )
        k = ("AWS4" + self.key_secret).encode("utf-8")
        for part in (datestamp, self.region, "s3", "aws4_request"):
            k = hmac.new(k, part.encode("utf-8"), hashlib.sha256).digest()
        signature = hmac.new(k, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
        headers["Authorization"] = (
            f"AWS4-HMAC-SHA256 Credential={self.key_id}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        )

    def _request(self, method, key, body=b"", content_type=None):
        path = self._path(key)
        headers = {"Host": self.netloc}
        if content_type:
            headers["Content-Type"] = content_type
        self._sign(method, path, headers, hashlib.sha256(body).hexdigest())
        if method == "PUT" or body:
            headers["Content-Length"] = str(len(body))
        cls = http.client.HTTPSConnection if self.scheme == "https" else http.client.HTTPConnection
        conn = cls(self.host, self.port, timeout=self.TIMEOUT)
        try:
            conn.request(method, path, body=body or None, headers=headers)
            resp = conn.getresponse()
            data = b"" if method == "HEAD" else resp.read()
            return resp.status, data
        finally:
            conn.close()

    def create(self, content, mode="", user_id=""):
        data = content.encode("utf-8")
        note_id = _derive_note_id(data, user_id)
        record = _make_record(content, mode, _now_iso())
        body = json.dumps(record, ensure_ascii=False).encode("utf-8")
        try:
            status, _ = self._request("PUT", f"{note_id}.json", body, "application/json")
        except (OSError, http.client.HTTPException) as exc:
            raise StoreError(str(exc))
        if status not in (200, 201, 204):
            raise StoreError(f"object PUT failed with HTTP {status}")
        with self._written_lock:
            self._written[note_id] = dict(record)
            while len(self._written) > self.WRITE_CACHE_SIZE:
                self._written.popitem(last=False)
        return note_id

    def _recent(self, note_id):
        with self._written_lock:
            rec = self._written.get(note_id)
        return dict(rec) if rec is not None else None

    def get(self, note_id):
        if not ID_RE.match(note_id):
            return None
        status, data, error = None, b"", None
        for delay in self.READ_RETRY_DELAYS + (None,):
            try:
                status, data = self._request("GET", f"{note_id}.json")
                error = None
            except (OSError, http.client.HTTPException) as exc:
                status, error = None, exc
            if isinstance(error, TimeoutError):
                break  # already waited the full timeout; do not multiply it
            transient = error is not None or status in self.TRANSIENT_STATUSES
            if not transient or delay is None:
                break
            # Providers report not-yet-propagated writes and throttling with
            # transient 5xx answers; retry briefly like S3 clients do.
            time.sleep(delay)
        if error is not None:
            raise StoreError(str(error))
        if status == 404:
            # Not yet visible at the provider: serve what this process wrote.
            return self._recent(note_id)
        if status != 200:
            raise StoreError(f"object GET failed with HTTP {status}")
        try:
            rec = json.loads(data.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise StoreError(f"invalid stored record: {exc}")
        if not isinstance(rec, dict) or not isinstance(rec.get("content"), str):
            raise StoreError("invalid stored record")
        mode = rec.get("mode") if isinstance(rec.get("mode"), str) else ""
        return _make_record(rec["content"], mode, format_timestamp(rec.get("created_at")))


def open_store(spec):
    """Build a storage backend from a '<type>:<config>' spec, or raise ConfigError."""
    if ":" not in spec:
        raise ConfigError(f"malformed storage spec {spec!r}: expected '<type>:<config>'")
    kind, config = spec.split(":", 1)
    if kind == "local":
        return LocalStore(config or ".")
    if kind == "object":
        try:
            cfg = json.loads(config)
        except ValueError as exc:
            raise ConfigError(f"invalid JSON in object storage config: {exc}")
        if not isinstance(cfg, dict):
            raise ConfigError("object storage config must be a JSON object")
        extra = sorted(set(cfg) - set(ObjectStore.KEYS))
        if extra:
            raise ConfigError(f"unexpected object storage config keys: {', '.join(extra)}")
        for key in ObjectStore.KEYS:
            if key not in cfg:
                raise ConfigError(f"missing object storage config key {key!r}")
            if not isinstance(cfg[key], str):
                raise ConfigError(f"object storage config key {key!r} must be a string")
        return ObjectStore(**{k: cfg[k] for k in ObjectStore.KEYS})
    raise ConfigError(f"unknown storage type {kind!r} (expected 'local' or 'object')")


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
            record = self._load_note(m.group(1))
            if record is None:
                return None
            return self._send(200, record["content"], "text/plain; charset=utf-8")
        m = NOTE_RE.match(path)
        if m:
            note_id = m.group(1)
            record = self._load_note(note_id)
            if record is None:
                return None
            rendered, title, preview = render_content(record["content"], record["mode"])
            created = record.get("created_at")
            created_html = (
                f'<div class="note-created">Created '
                f'<time datetime="{html.escape(created)}">{html.escape(created)}</time></div>\n'
                if created
                else ""
            )
            body = (
                # No heading, paragraph or emphasis markup here: such elements
                # on a note page must come only from the rendered note content.
                # The note ID appears only inside the note's URLs, so pages for
                # the same source differ only by URL and creation timestamp.
                f'<nav class="note-links"><a href="/n/{html.escape(note_id)}/text">Raw text</a> · '
                '<a href="/">New note</a></nav>\n'
                f"{created_html}"
                f"{rendered}"
            )
            og_title = title if title is not None else "TextDrop"
            return self._html(
                200, page("", body, full_title=og_title, og=(og_title, preview))
            )
        return self._not_found()

    do_HEAD = do_GET

    def _load_note(self, note_id):
        """Fetch a note record; on missing/failure send the status page and return None."""
        try:
            record = self.store.get(note_id)
        except StoreError:
            self._error(500, "Internal Server Error", "The note could not be loaded.")
            return None
        if record is None:
            self._not_found()
        return record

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
        try:
            note_id = self.store.create(content, mode, user_id)
        except StoreError:
            return self._error(500, "Internal Server Error", "The note could not be saved.")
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
    parser.add_argument(
        "--store",
        default=None,
        help="storage backend as <type>:<config>, e.g. local:./data or object:{...} "
        "(env: TEXTDROP_STORE, default: local:./)",
    )
    args = parser.parse_args(argv)
    store = args.store if args.store is not None else os.environ.get("TEXTDROP_STORE")
    if store is None:
        store = DEFAULT_STORE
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
    return host, port, args.debug, ops_secret, id_seed, store


def main(argv=None):
    global RESOURCES
    host, port, debug, ops_secret, id_seed, store_spec = parse_args(
        sys.argv[1:] if argv is None else argv
    )
    try:
        store = open_store(store_spec)
    except ConfigError as exc:
        print(f"textdrop: storage configuration error: {exc}", file=sys.stderr)
        sys.exit(2)
    RESOURCES = Resources(debug=debug)
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    server.store = store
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
