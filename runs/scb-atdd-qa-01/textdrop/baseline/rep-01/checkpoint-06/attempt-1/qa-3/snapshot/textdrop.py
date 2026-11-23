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
NOTE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")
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


class StoreError(Exception):
    """A storage backend operation failed (maps to HTTP 500)."""


class ConfigError(Exception):
    """Invalid storage configuration (startup failure)."""


def format_ts(ts):
    """Format a POSIX timestamp as ISO 8601 UTC without fractional seconds."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(ts)))


def parse_ts(value):
    """Normalise a stored timestamp (number or date string) to the display
    format; returns "" when the value cannot be interpreted."""
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, (int, float)):
        try:
            ts = float(value)
            if ts > 1e11:  # milliseconds since the epoch
                ts /= 1000.0
            return format_ts(ts)
        except (ValueError, OverflowError, OSError):
            return ""
    if not isinstance(value, str) or not value.strip():
        return ""
    from datetime import datetime, timedelta, timezone
    v = value.strip()
    v2 = re.sub(r"\s*(?:UTC|GMT|UT)$", "Z", v, flags=re.I)
    m = _ISO_RE.match(v2)
    if m:
        try:
            dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                          int(m.group(4)), int(m.group(5)),
                          int(m.group(6) or 0), tzinfo=timezone.utc)
            tz = m.group(7)
            if tz and tz.upper() != "Z":
                sign = -1 if tz[0] == "-" else 1
                digits = tz[1:].replace(":", "")
                hh, mm = digits[:2], digits[2:] or "0"
                dt -= sign * timedelta(hours=int(hh), minutes=int(mm))
            return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        except (ValueError, OverflowError):
            pass
    try:
        return parse_ts(float(v))
    except ValueError:
        pass
    try:
        from email.utils import parsedate_to_datetime
        dt = parsedate_to_datetime(v)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError, IndexError, OverflowError):
        pass
    return ""


_ISO_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})[Tt ](\d{2}):(\d{2})(?::(\d{2})(?:[.,]\d+)?)?"
    r"\s*([Zz]|[+-]\d{2}(?::?\d{2})?)?$")


class Note:
    __slots__ = ("content", "mode", "created_at")

    def __init__(self, content, mode, created_at):
        self.content = content
        self.mode = mode
        self.created_at = created_at

    # Backwards-compatible tuple-style access.
    def __getitem__(self, i):
        return (self.content, self.mode, self.created_at)[i]


class Store:
    """SQLite-backed note store (the ``local`` backend)."""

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
        try:
            with self.lock:
                while True:
                    nid = _gen_note_id(content, user)
                    try:
                        self.conn.execute(
                            "INSERT INTO notes (id, content, mode, created) "
                            "VALUES (?, ?, ?, ?)",
                            (nid, content, mode, float(int(time.time()))),
                        )
                        self.conn.commit()
                        return nid
                    except sqlite3.IntegrityError:
                        continue
        except sqlite3.Error as e:
            raise StoreError(str(e))

    def get(self, nid):
        try:
            with self.lock:
                row = self.conn.execute(
                    "SELECT content, mode, created FROM notes WHERE id = ?", (nid,)
                ).fetchone()
        except sqlite3.Error as e:
            raise StoreError(str(e))
        if row is None:
            return None
        return Note(row[0], row[1], format_ts(row[2]))

    def count(self):
        with self.lock:
            return self.conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0]


LOCAL_DB_NAME = "textdrop.db"


def _sha256_hex(data):
    return hashlib.sha256(data).hexdigest()


def _hmac_sha256(key, msg):
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


_LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1", "[::1]")


class ObjectStore:
    """S3-compatible object storage backend (path-style, SigV4 signed)."""

    TIMEOUT = 15

    def __init__(self, url, key_id, key_secret, container):
        self.url = url.rstrip("/")
        self.key_id = key_id
        self.key_secret = key_secret
        self.container = container
        parts = urlsplit(self.url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ConfigError("object storage url must be an http(s) URL: %r" % url)
        self.scheme = parts.scheme
        self.netloc = parts.netloc
        self.base_path = parts.path.rstrip("/")
        self.region = self._region(parts.hostname)
        self.lock = threading.Lock()
        self._written = {}  # note records written by this process
        self._tls = threading.local()
        self._first_seen = {}  # fallback timestamps for records lacking one
        import urllib.request
        handlers = []
        host = (parts.hostname or "").lower()
        if host in _LOOPBACK_HOSTS or host.startswith("127."):
            handlers.append(urllib.request.ProxyHandler({}))
        self._opener = urllib.request.build_opener(*handlers)

    @staticmethod
    def _region(host):
        host = host.lower()
        m = re.match(r"^s3[.-]([a-z0-9-]+)\.amazonaws\.com$", host)
        if m and m.group(1) not in ("external-1",):
            return m.group(1)
        m = re.match(r"^s3\.dualstack\.([a-z0-9-]+)\.amazonaws\.com$", host)
        if m:
            return m.group(1)
        if host == "storage.googleapis.com":
            return "auto"
        return "us-east-1"

    def _path(self, key=None):
        from urllib.parse import quote
        p = self.base_path + "/" + quote(self.container, safe="-_.~")
        if key is not None:
            p += "/" + quote(key, safe="-_.~")
        return p

    def _sign(self, method, path, headers, payload):
        now = time.gmtime()
        amz_date = time.strftime("%Y%m%dT%H%M%SZ", now)
        datestamp = time.strftime("%Y%m%d", now)
        payload_hash = _sha256_hex(payload)
        headers["Host"] = self.netloc
        headers["x-amz-date"] = amz_date
        headers["x-amz-content-sha256"] = payload_hash
        canon = sorted((k.lower().strip(), " ".join(str(v).split()))
                       for k, v in headers.items())
        canonical_headers = "".join("%s:%s\n" % kv for kv in canon)
        signed_headers = ";".join(k for k, _ in canon)
        canonical_request = "\n".join([method, path, "", canonical_headers,
                                       signed_headers, payload_hash])
        scope = "%s/%s/s3/aws4_request" % (datestamp, self.region)
        to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope,
                             _sha256_hex(canonical_request.encode("utf-8"))])
        k = _hmac_sha256(("AWS4" + self.key_secret).encode("utf-8"), datestamp)
        k = _hmac_sha256(k, self.region)
        k = _hmac_sha256(k, "s3")
        k = _hmac_sha256(k, "aws4_request")
        sig = hmac.new(k, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
        headers["Authorization"] = (
            "AWS4-HMAC-SHA256 Credential=%s/%s, SignedHeaders=%s, Signature=%s"
            % (self.key_id, scope, signed_headers, sig))
        return headers

    def _request(self, method, key=None, body=b"", content_type=None):
        """Perform a request; return (status, body). Raises OSError on I/O failure."""
        import urllib.error
        import urllib.request
        path = self._path(key)
        self._tls.headers = None
        headers = {}
        if content_type:
            headers["Content-Type"] = content_type
        headers = self._sign(method, path, headers, body)
        url = "%s://%s%s" % (self.scheme, self.netloc, path)
        data = body if method in ("PUT", "POST") else None
        req = urllib.request.Request(url, data=data, method=method)
        for k, v in headers.items():
            if k != "Host":
                req.add_header(k, v)
        try:
            with self._opener.open(req, timeout=self.TIMEOUT) as resp:
                self._tls.headers = resp.headers
                return resp.status, (resp.read() if method != "HEAD" else b"")
        except urllib.error.HTTPError as e:
            try:
                payload = e.read()
            except Exception:
                payload = b""
            return e.code, payload

    def check(self):
        try:
            status, _ = self._request("HEAD")
        except Exception as e:  # connectivity / TLS / timeout
            raise ConfigError("cannot reach object storage container %r at %s: %s"
                              % (self.container, self.url, e))
        if status != 200:
            raise ConfigError("object storage container %r at %s is not accessible "
                              "(HTTP %d)" % (self.container, self.url, status))

    def create(self, content, mode="", user=""):
        nid = _gen_note_id(content, user)
        record = {
            "id": nid,
            "content": content,
            "mode": mode,
            "created_at": format_ts(time.time()),
        }
        body = json.dumps(record, ensure_ascii=False).encode("utf-8")
        try:
            status, _ = self._request("PUT", nid + ".json", body, "application/json")
        except Exception as e:
            raise StoreError("object write failed: %s" % e)
        if not 200 <= status < 300:
            raise StoreError("object write failed: HTTP %d" % status)
        with self.lock:
            self._written[nid] = record
        return nid

    def get(self, nid):
        try:
            status, body = self._request("GET", nid + ".json")
            resp_headers = getattr(self._tls, "headers", None)
        except Exception as e:
            raise StoreError("object read failed: %s" % e)
        if status == 404:
            # Read-after-write: a note this process just wrote must be visible
            # even if the backend is only eventually consistent.
            with self.lock:
                record = self._written.get(nid)
            if record is None:
                return None
        elif status == 200:
            try:
                record = json.loads(body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as e:
                raise StoreError("object read returned invalid JSON: %s" % e)
        else:
            raise StoreError("object read failed: HTTP %d" % status)
        if not isinstance(record, dict):
            raise StoreError("object record is malformed")
        content = record.get("content")
        if not isinstance(content, str):
            for alt in ("body", "text"):
                if isinstance(record.get(alt), str):
                    content = record[alt]
                    break
            else:
                raise StoreError("object record is malformed")
        mode = record.get("mode") or ""
        if not isinstance(mode, str):
            mode = ""
        mode = "markdown" if mode.strip().lower() in ("markdown", "md") else ""
        created = parse_ts(record.get("created_at"))
        if not created:
            with self.lock:
                cached = self._written.get(nid)
            if cached is not None:
                created = cached["created_at"]
        if not created and resp_headers is not None:
            created = parse_ts(resp_headers.get("Last-Modified"))
        if not created:
            with self.lock:
                created = self._first_seen.setdefault(nid, format_ts(time.time()))
        return Note(content, mode, created)

    def count(self):
        with self.lock:
            return len(self._written)


OBJECT_KEYS = ("url", "key_id", "key_secret", "container")


def parse_store_spec(spec):
    """Parse a ``<type>:<config>`` spec; return ("local", dir) or ("object", cfg)."""
    if not isinstance(spec, str) or ":" not in spec:
        raise ConfigError("malformed store spec %r: expected <type>:<config>" % spec)
    kind, config = spec.split(":", 1)
    if kind == "local":
        if not config:
            raise ConfigError("local store requires a directory path")
        return kind, config
    if kind == "object":
        try:
            cfg = json.loads(config)
        except ValueError as e:
            raise ConfigError("object store config is not valid JSON: %s" % e)
        if not isinstance(cfg, dict):
            raise ConfigError("object store config must be a JSON object")
        missing = [k for k in OBJECT_KEYS if k not in cfg]
        if missing:
            raise ConfigError("object store config missing keys: %s" % ", ".join(missing))
        extra = sorted(k for k in cfg if k not in OBJECT_KEYS)
        if extra:
            raise ConfigError("object store config has unexpected keys: %s"
                              % ", ".join(extra))
        for k in OBJECT_KEYS:
            if not isinstance(cfg[k], str):
                raise ConfigError("object store config key %r must be a string" % k)
        return kind, cfg
    raise ConfigError("unknown store type %r (expected 'local' or 'object')" % kind)


def open_store(spec, db_override=None):
    """Create and validate the storage backend for a spec string."""
    kind, config = parse_store_spec(spec)
    if kind == "local":
        path = db_override or os.path.join(config, LOCAL_DB_NAME)
        try:
            if os.path.exists(config) and not os.path.isdir(config):
                raise ConfigError("local store path %r is not a directory" % config)
            return Store(path)
        except (OSError, sqlite3.Error) as e:
            raise ConfigError("cannot open local store %r: %s" % (config, e))
    store = ObjectStore(config["url"], config["key_id"], config["key_secret"],
                        config["container"])
    store.check()
    return store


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


def render_page(content, mode, nid=None, created_at=None):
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
        created = ""
        if created_at:
            created = ("Created <time>%s</time> &middot; "
                       % html.escape(created_at, quote=True))
        meta = ('<p class="note-meta">%s<a href="/n/%s/text">Raw text</a></p>\n'
                % (created, nid))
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

    def server_error(self, exc=None, head_only=False):
        if exc is not None:
            sys.stderr.write("storage error: %s\n" % exc)
        self.send_error_page(500, "Internal Server Error",
                             "The note storage backend failed. Please try again later.",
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
            try:
                count = store.count()
            except Exception:
                count = 0
            body = json.dumps({"status": "active", "notes": count})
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
            try:
                note = store.get(nid) if NOTE_ID_RE.fullmatch(nid) else None
            except Exception as e:
                return self.server_error(e, head_only)
            if note is None:
                return self.not_found(head_only)
            if raw:
                return self.send(200, note.content, "text/plain; charset=utf-8",
                                 head_only=head_only)
            return self.send_html(200, render_page(note.content, note.mode, nid,
                                                   note.created_at),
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
        try:
            nid = self.server.store.create(content, mode, user)
        except Exception as e:
            headers.pop("Location", None)
            return self.server_error(e)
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
    p.add_argument("--db", default=None,
                   help="SQLite database path (local store only; legacy)")
    p.add_argument("--store", default=None,
                   help="storage backend: local:<dir> or object:<json>")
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
    store = a.store if a.store is not None else os.environ.get("TEXTDROP_STORE")
    db = a.db or os.environ.get("TEXTDROP_DB") or None
    if store is None:
        store = "local:./"
    else:
        db = None  # an explicit store spec takes precedence over --db
    ops_secret = a.ops_secret if a.ops_secret is not None else os.environ.get(
        "TEXTDROP_OPS_SECRET", "")
    id_seed = a.id_seed if a.id_seed is not None else os.environ.get(
        "TEXTDROP_ID_SEED", "")
    return host, port, store, db, a.debug, ops_secret, id_seed


def main(argv=None):
    global RESOURCES
    host, port, store_spec, db, debug, ops_secret, id_seed = parse_args(argv)
    try:
        store = open_store(store_spec, db)
    except ConfigError as e:
        sys.stderr.write("textdrop: storage configuration error: %s\n" % e)
        sys.stderr.flush()
        sys.exit(2)
    RESOURCES = Resources(debug)
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    server.store = store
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
