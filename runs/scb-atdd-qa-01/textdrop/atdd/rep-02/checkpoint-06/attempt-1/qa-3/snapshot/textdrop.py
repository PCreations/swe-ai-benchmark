"""TextDrop: a self-hosted plain-text / markdown sharing service."""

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
import sqlite3
import string
import sys
import threading
import urllib.error
import urllib.request
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlsplit

import mdrender

DEFAULT_PORT = 8080
DEFAULT_HOST = ""  # all interfaces
DEFAULT_STORE = "local:./"
STORE_ERROR_MESSAGE = "The note storage backend failed. Please try again later."
ID_ALPHABET = string.ascii_letters + string.digits
ID_LENGTH = 8
MAX_BODY = 10 * 1024 * 1024
SUPPORTED_MODES = ("", "markdown")

NOTE_RE = re.compile(r"^/n/([A-Za-z0-9]{1,64})$")
NOTE_TEXT_RE = re.compile(r"^/n/([A-Za-z0-9]{1,64})/text$")


# ---------------------------------------------------------------- storage

class StoreError(Exception):
    """Raised when a storage backend operation fails."""


class ConfigError(Exception):
    """Raised when the storage configuration is invalid or unusable."""


def utc_timestamp():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


ISO_TS_RE = re.compile(
    r"^(\d{4})-?(\d{2})-?(\d{2})[Tt ](\d{2}):?(\d{2}):?(\d{2})(?:[.,]\d+)?"
    r"([Zz]|[+-]\d{2}(?::?\d{2})?)?$"
)


def format_timestamp(value):
    """Normalise an ISO 8601 timestamp to YYYY-MM-DDTHH:MM:SSZ (UTC)."""
    if not isinstance(value, str) or not value:
        return ""
    s = value.strip()
    if s.endswith(("Z", "z")):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        m = ISO_TS_RE.match(s)
        if not m:
            return ""
        y, mo, d, h, mi, sec, tz = m.groups()
        try:
            dt = datetime(int(y), int(mo), int(d), int(h), int(mi), int(sec))
        except ValueError:
            return ""
        if tz and tz not in ("Z", "z", "+00:00", "+0000", "-00:00"):
            sign = 1 if tz[0] == "+" else -1
            digits = tz[1:].replace(":", "")
            offset = timedelta(hours=int(digits[:2]), minutes=int(digits[2:4] or 0))
            dt = dt.replace(tzinfo=timezone(sign * offset))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class LocalStore:
    """SQLite-backed note store persisted inside a directory."""

    FILENAME = "textdrop.db"

    def __init__(self, directory):
        try:
            os.makedirs(directory or ".", exist_ok=True)
            path = os.path.join(directory or ".", self.FILENAME)
            self._lock = threading.Lock()
            self._conn = sqlite3.connect(path, check_same_thread=False)
            with self._lock:
                self._conn.execute(
                    "CREATE TABLE IF NOT EXISTS notes ("
                    " id TEXT PRIMARY KEY,"
                    " content TEXT NOT NULL,"
                    " mode TEXT NOT NULL DEFAULT '',"
                    " created_at TEXT NOT NULL DEFAULT '')"
                )
                cols = {r[1] for r in self._conn.execute("PRAGMA table_info(notes)")}
                if "created_at" not in cols:
                    self._conn.execute(
                        "ALTER TABLE notes ADD COLUMN created_at TEXT NOT NULL DEFAULT ''"
                    )
                self._conn.commit()
        except (OSError, sqlite3.Error) as exc:
            raise ConfigError(f"cannot open local store in {directory!r}: {exc}") from exc

    def create(self, content, mode="", user_id=""):
        created = utc_timestamp()
        try:
            with self._lock:
                while True:
                    note_id = make_note_id(content, user_id)
                    try:
                        self._conn.execute(
                            "INSERT INTO notes (id, content, mode, created_at) VALUES (?, ?, ?, ?)",
                            (note_id, content, mode, created),
                        )
                        self._conn.commit()
                        return note_id
                    except sqlite3.IntegrityError:
                        continue
        except sqlite3.Error as exc:
            raise StoreError(str(exc)) from exc

    def get(self, note_id):
        try:
            with self._lock:
                row = self._conn.execute(
                    "SELECT content, mode, created_at FROM notes WHERE id = ?", (note_id,)
                ).fetchone()
        except sqlite3.Error as exc:
            raise StoreError(str(exc)) from exc
        return (row[0], row[1], row[2]) if row else None


OBJECT_KEYS = ("url", "key_id", "key_secret", "container")


class ObjectStore:
    """S3-compatible object store using path-style addressing and SigV4 signing."""

    TIMEOUT = 10
    WRITTEN_CACHE_SIZE = 10000

    def __init__(self, url, key_id, key_secret, container):
        self.base = url.rstrip("/")
        self.key_id = key_id
        self.key_secret = key_secret
        self.container = container
        parts = urlsplit(self.base)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ConfigError(f"invalid object storage url: {url!r}")
        self.host = parts.netloc
        self.base_path = parts.path.rstrip("/")
        m = re.match(r"^s3[.-]([a-z0-9-]+)\.amazonaws\.com", parts.hostname or "")
        self.region = m.group(1) if m and m.group(1) != "external-1" else "us-east-1"
        if "storage.googleapis.com" in (parts.hostname or ""):
            self.region = "auto"
        # Records written by this process, used to guarantee read-after-write
        # consistency when the service briefly reports a fresh key as missing.
        self._written = OrderedDict()
        self._written_lock = threading.Lock()

    # -- signing
    def _sign(self, method, path, payload, headers):
        now = datetime.now(timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        datestamp = now.strftime("%Y%m%d")
        payload_hash = hashlib.sha256(payload).hexdigest()
        headers = dict(headers)
        headers["Host"] = self.host
        headers["x-amz-date"] = amz_date
        headers["x-amz-content-sha256"] = payload_hash
        canon = sorted((k.lower(), " ".join(str(v).split())) for k, v in headers.items())
        canonical_headers = "".join(f"{k}:{v}\n" for k, v in canon)
        signed_headers = ";".join(k for k, _ in canon)
        canonical_uri = quote(path, safe="/-_.~")
        canonical_request = "\n".join(
            [method, canonical_uri, "", canonical_headers, signed_headers, payload_hash]
        )
        scope = f"{datestamp}/{self.region}/s3/aws4_request"
        to_sign = "\n".join(
            ["AWS4-HMAC-SHA256", amz_date, scope,
             hashlib.sha256(canonical_request.encode("utf-8")).hexdigest()]
        )

        def h(key, msg):
            return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()

        k = h(("AWS4" + self.key_secret).encode("utf-8"), datestamp)
        k = h(k, self.region)
        k = h(k, "s3")
        k = h(k, "aws4_request")
        sig = hmac.new(k, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
        headers["Authorization"] = (
            f"AWS4-HMAC-SHA256 Credential={self.key_id}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={sig}"
        )
        return headers

    def _request(self, method, key=None, body=b"", content_type=None):
        """Return (status, body bytes). Raises OSError on connectivity problems."""
        path = f"{self.base_path}/{self.container}"
        if key is not None:
            path += f"/{key}"
        headers = {}
        if content_type:
            headers["Content-Type"] = content_type
        headers = self._sign(method, path, body, headers)
        url = f"{self.base}/{quote(self.container, safe='-_.~')}"
        if key is not None:
            url += f"/{quote(key, safe='-_.~')}"
        req = urllib.request.Request(url, data=body if method == "PUT" else None,
                                     method=method, headers=headers)
        try:
            with _NO_REDIRECT_OPENER.open(req, timeout=self.TIMEOUT) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            try:
                data = exc.read()
            except Exception:
                data = b""
            return exc.code, data
        except (OSError, http.client.HTTPException) as exc:
            raise OSError(str(exc)) from exc

    def check(self):
        try:
            status, _ = self._request("HEAD")
        except OSError as exc:
            raise ConfigError(f"cannot reach object storage: {exc}") from exc
        if status != 200:
            raise ConfigError(
                f"object storage container {self.container!r} is not accessible (HTTP {status})"
            )

    def create(self, content, mode="", user_id=""):
        note_id = make_note_id(content, user_id)
        record = {"content": content, "mode": mode, "created_at": utc_timestamp()}
        body = json.dumps(record, ensure_ascii=False).encode("utf-8")
        try:
            status, _ = self._request("PUT", f"{note_id}.json", body, "application/json")
        except OSError as exc:
            raise StoreError(str(exc)) from exc
        if status not in (200, 201, 204):
            raise StoreError(f"object write failed with HTTP {status}")
        with self._written_lock:
            self._written[note_id] = (content, mode, record["created_at"])
            while len(self._written) > self.WRITTEN_CACHE_SIZE:
                self._written.popitem(last=False)
        return note_id

    def get(self, note_id):
        try:
            status, data = self._request("GET", f"{note_id}.json")
        except OSError as exc:
            raise StoreError(str(exc)) from exc
        if status == 404:
            with self._written_lock:
                return self._written.get(note_id)
        if status != 200:
            raise StoreError(f"object read failed with HTTP {status}")
        try:
            rec = json.loads(data.decode("utf-8"))
            content = rec["content"]
            if not isinstance(content, str):
                raise ValueError("content is not a string")
            mode = rec.get("mode") or ""
            created = rec.get("created_at") or ""
        except (ValueError, KeyError, TypeError, AttributeError, UnicodeDecodeError) as exc:
            raise StoreError(f"invalid note record: {exc}") from exc
        return content, str(mode), str(created)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_NO_REDIRECT_OPENER = urllib.request.build_opener(
    _NoRedirect, urllib.request.ProxyHandler({})
)


def open_store(spec):
    """Parse a `<type>:<config>` spec and return a ready storage backend."""
    if ":" not in spec:
        raise ConfigError(f"malformed store spec {spec!r}: expected <type>:<config>")
    kind, _, config = spec.partition(":")
    if kind == "local":
        return LocalStore(config)
    if kind == "object":
        try:
            cfg = json.loads(config)
        except ValueError as exc:
            raise ConfigError(f"invalid JSON for object storage: {exc}") from exc
        if not isinstance(cfg, dict):
            raise ConfigError("object storage config must be a JSON object")
        missing = [k for k in OBJECT_KEYS if k not in cfg]
        if missing:
            raise ConfigError(f"object storage config missing keys: {', '.join(missing)}")
        extra = sorted(k for k in cfg if k not in OBJECT_KEYS)
        if extra:
            raise ConfigError(f"object storage config has unexpected keys: {', '.join(extra)}")
        bad = [k for k in OBJECT_KEYS if not isinstance(cfg[k], str)]
        if bad:
            raise ConfigError(f"object storage config values must be strings: {', '.join(bad)}")
        store = ObjectStore(**{k: cfg[k] for k in OBJECT_KEYS})
        store.check()
        return store
    raise ConfigError(f"unknown store type {kind!r}: expected 'local' or 'object'")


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


def note_page(note_id, content, mode="", created_at=""):
    rendered, title, preview = render_content(content, mode)
    stamp = format_timestamp(created_at)
    created = (
        f'<p class="created">Created <time>{stamp}</time></p>\n'
        if stamp else ""
    )
    # The page deliberately does not embed the (random) note ID: the rendered
    # body depends only on the note's content, mode and creation time, so it
    # is identical whichever storage backend serves it.
    return page(
        None,
        '<header><p><a href="/">TextDrop</a></p></header>\n'
        f"{created}"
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
        m = NOTE_RE.match(path) or NOTE_TEXT_RE.match(path)
        if m:
            try:
                note = self.store.get(m.group(1))
            except StoreError:
                return self._error(500, STORE_ERROR_MESSAGE)
            if note is None:
                return self._not_found()
            if NOTE_TEXT_RE.match(path):
                return self._send(200, note[0], "text/plain; charset=utf-8")
            return self._html(200, note_page(m.group(1), *note))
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
        try:
            note_id = self.store.create(content, mode, uid)
        except StoreError:
            return self._error(500, STORE_ERROR_MESSAGE)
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
    parser.add_argument(
        "--store", default=None,
        help="storage backend <type>:<config>, e.g. local:./data (env: TEXTDROP_STORE; default local:./)",
    )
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
    store = args.store if args.store is not None else os.environ.get("TEXTDROP_STORE", DEFAULT_STORE)
    return host, port, args.debug, ops_secret, id_seed, store


def main(argv=None):
    global RESOURCES
    host, port, debug, ops_secret, id_seed, store_spec = parse_args(
        sys.argv[1:] if argv is None else argv
    )
    try:
        store = open_store(store_spec)
    except ConfigError as exc:
        print(f"textdrop: storage configuration error: {exc}", file=sys.stderr, flush=True)
        sys.exit(2)
    RESOURCES = Resources(debug=debug)
    RESOURCES.prerender()
    Handler.ops_secret = ops_secret
    Handler.id_seed = id_seed
    Handler.drained = False
    Handler.store = store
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
