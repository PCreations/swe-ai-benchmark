#!/usr/bin/env python3
"""TextDrop - a self-hosted text sharing service."""

import argparse
import base64
import datetime
import hashlib
import hmac
import html
import json
import os
import re
import secrets
import sqlite3
import string
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlsplit

import markdown as _markdown

ID_ALPHABET = string.ascii_letters + string.digits
ID_LENGTH = 8
NOTE_ID_RE = re.compile(r"^[A-Za-z0-9]{4,12}$")
MAX_BODY = 10 * 1024 * 1024


class StorageError(Exception):
    """Raised when a storage backend operation fails."""


def utc_now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def normalize_timestamp(value):
    """Normalise a stored timestamp to YYYY-MM-DDTHH:MM:SSZ (UTC)."""
    if not isinstance(value, str) or not value:
        return ""
    v = value.strip()
    try:
        if v.endswith("Z") or v.endswith("z"):
            v = v[:-1] + "+00:00"
        v = v.replace(" ", "T", 1)
        v = re.sub(r"(\.\d+)", lambda m: (m.group(1) + "000000")[:7], v)
        dt = datetime.datetime.fromisoformat(v)
    except ValueError:
        return value
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return dt.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_note_id():
    return "".join(secrets.choice(ID_ALPHABET) for _ in range(ID_LENGTH))


class Store:
    """SQLite-backed note storage (the local file-backed engine)."""

    def __init__(self, path):
        self.lock = threading.Lock()
        if path != ":memory:":
            d = os.path.dirname(os.path.abspath(path))
            os.makedirs(d, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        with self.lock:
            self.conn.execute(
                "CREATE TABLE IF NOT EXISTS notes ("
                "id TEXT PRIMARY KEY, content TEXT NOT NULL, mode TEXT NOT NULL DEFAULT '',"
                "created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
            )
            self.conn.commit()

    def create(self, content, mode=""):
        try:
            with self.lock:
                while True:
                    nid = new_note_id()
                    try:
                        self.conn.execute(
                            "INSERT INTO notes (id, content, mode, created_at) VALUES (?, ?, ?, ?)",
                            (nid, content, mode, utc_now_iso()),
                        )
                        self.conn.commit()
                        return nid
                    except sqlite3.IntegrityError:
                        continue
        except sqlite3.Error as e:
            raise StorageError(str(e)) from e

    def get(self, nid):
        row = self.get_note(nid)
        return row[0] if row else None

    def get_note(self, nid):
        rec = self.get_record(nid)
        return (rec[0], rec[1]) if rec else None

    def get_record(self, nid):
        """Return (content, mode, created_at) or None."""
        try:
            with self.lock:
                row = self.conn.execute(
                    "SELECT content, mode, created_at FROM notes WHERE id = ?", (nid,)
                ).fetchone()
        except sqlite3.Error as e:
            raise StorageError(str(e)) from e
        if not row:
            return None
        return row[0], row[1] or "", normalize_timestamp(row[2])


def _sha256_hex(data):
    return hashlib.sha256(data).hexdigest()


def _hmac_sha256(key, msg):
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class ObjectStore:
    """S3-compatible (path-style) object storage backend."""

    TIMEOUT = 15

    def __init__(self, url, key_id, key_secret, container):
        self.url = url.rstrip("/")
        self.key_id = key_id
        self.key_secret = key_secret
        self.container = container
        parts = urlsplit(self.url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise StorageError(f"invalid object storage url: {url!r}")
        if not container:
            raise StorageError("object storage container must not be empty")
        self.root = f"{parts.scheme}://{parts.netloc}"
        self.host = parts.netloc
        self.base_path = parts.path.rstrip("/")
        hostname = parts.hostname or ""
        self.region = self._guess_region(hostname)
        handlers = [_NoRedirect()]
        if hostname in ("localhost", "::1") or hostname.startswith("127."):
            handlers.append(urllib.request.ProxyHandler({}))
        self.opener = urllib.request.build_opener(*handlers)
        self.cache = {}
        self.cache_lock = threading.Lock()

    @staticmethod
    def _guess_region(hostname):
        m = re.match(r"^(?:.+\.)?s3[.-]([a-z0-9-]+)\.amazonaws\.com(?:\.cn)?$", hostname)
        if m and m.group(1) not in ("external-1", "accelerate", "dualstack"):
            return m.group(1)
        if hostname.endswith("storage.googleapis.com"):
            return "auto"
        return "us-east-1"

    def _object_path(self, key=None):
        p = self.base_path + "/" + quote(self.container, safe="-_.~")
        if key is not None:
            p += "/" + quote(key, safe="-_.~/")
        return p

    def _sign(self, method, path, payload, headers):
        now = datetime.datetime.now(datetime.timezone.utc)
        amz_date = now.strftime("%Y%m%dT%H%M%SZ")
        date = now.strftime("%Y%m%d")
        payload_hash = _sha256_hex(payload)
        headers["Host"] = self.host
        headers["x-amz-date"] = amz_date
        headers["x-amz-content-sha256"] = payload_hash
        canon = {k.lower(): " ".join(str(v).split()) for k, v in headers.items()}
        signed = ";".join(sorted(canon))
        canonical_headers = "".join(f"{k}:{canon[k]}\n" for k in sorted(canon))
        canonical_request = "\n".join(
            [method, path or "/", "", canonical_headers, signed, payload_hash]
        )
        scope = f"{date}/{self.region}/s3/aws4_request"
        to_sign = "\n".join(
            ["AWS4-HMAC-SHA256", amz_date, scope,
             _sha256_hex(canonical_request.encode("utf-8"))]
        )
        k = _hmac_sha256(("AWS4" + self.key_secret).encode("utf-8"), date)
        k = _hmac_sha256(k, self.region)
        k = _hmac_sha256(k, "s3")
        k = _hmac_sha256(k, "aws4_request")
        sig = hmac.new(k, to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
        headers["Authorization"] = (
            f"AWS4-HMAC-SHA256 Credential={self.key_id}/{scope}, "
            f"SignedHeaders={signed}, Signature={sig}"
        )

    def _request(self, method, path, payload=b"", headers=None):
        """Return (status, body bytes). Raises StorageError on connectivity errors."""
        headers = dict(headers or {})
        try:
            self._sign(method, path, payload, headers)
            req = urllib.request.Request(
                self.root + path, data=payload if method == "PUT" else None,
                method=method, headers=headers,
            )
            with self.opener.open(req, timeout=self.TIMEOUT) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            try:
                body = e.read()
            except Exception:
                body = b""
            return e.code, body
        except Exception as e:  # URLError, socket errors, timeouts, ...
            raise StorageError(f"object storage request failed: {e}") from e

    def check(self):
        status, _ = self._request("HEAD", self._object_path())
        if status != 200:
            raise StorageError(
                f"container {self.container!r} is not accessible (HTTP {status})"
            )

    def create(self, content, mode=""):
        nid = new_note_id()
        record = {"id": nid, "content": content, "mode": mode, "created_at": utc_now_iso()}
        payload = json.dumps(record, ensure_ascii=False).encode("utf-8")
        status, _ = self._request(
            "PUT", self._object_path(nid + ".json"), payload,
            {"Content-Type": "application/json", "Content-Length": str(len(payload))},
        )
        if not 200 <= status < 300:
            raise StorageError(f"object write failed (HTTP {status})")
        with self.cache_lock:
            self.cache[nid] = (content, mode, record["created_at"])
        return nid

    def get(self, nid):
        row = self.get_note(nid)
        return row[0] if row else None

    def get_note(self, nid):
        rec = self.get_record(nid)
        return (rec[0], rec[1]) if rec else None

    def get_record(self, nid):
        status, body = self._request("GET", self._object_path(nid + ".json"))
        if status == 404:
            # Read-after-write: a note this process just wrote may not be
            # visible yet on an eventually consistent backend.
            with self.cache_lock:
                return self.cache.get(nid)
        if status != 200:
            raise StorageError(f"object read failed (HTTP {status})")
        try:
            data = json.loads(body.decode("utf-8-sig"))
        except (UnicodeDecodeError, ValueError) as e:
            raise StorageError("stored object is not valid JSON") from e
        if not isinstance(data, dict) or not isinstance(data.get("content"), str):
            raise StorageError("stored object has an invalid format")
        mode = data.get("mode") or ""
        if not isinstance(mode, str):
            mode = ""
        return data["content"], mode, normalize_timestamp(data.get("created_at") or "")


OBJECT_KEYS = ("url", "key_id", "key_secret", "container")


class ConfigError(Exception):
    pass


def open_store(spec, db_override=None):
    """Parse a <type>:<config> storage spec and return a validated backend."""
    if ":" not in spec:
        raise ConfigError(f"malformed storage spec {spec!r}: expected <type>:<config>")
    kind, config = spec.split(":", 1)
    if kind == "local":
        path = db_override or os.path.join(config or ".", "textdrop.db")
        try:
            return Store(path)
        except (OSError, sqlite3.Error) as e:
            raise ConfigError(f"cannot open local storage at {config!r}: {e}") from e
    if kind == "object":
        try:
            data = json.loads(config)
        except ValueError as e:
            raise ConfigError(f"invalid JSON in object storage config: {e}") from e
        if not isinstance(data, dict):
            raise ConfigError("object storage config must be a JSON object")
        missing = [k for k in OBJECT_KEYS if k not in data]
        if missing:
            raise ConfigError("object storage config missing keys: " + ", ".join(missing))
        extra = [k for k in data if k not in OBJECT_KEYS]
        if extra:
            raise ConfigError("object storage config has unexpected keys: " + ", ".join(extra))
        bad = [k for k in OBJECT_KEYS if not isinstance(data[k], str)]
        if bad:
            raise ConfigError("object storage config values must be strings: " + ", ".join(bad))
        try:
            store = ObjectStore(**{k: data[k] for k in OBJECT_KEYS})
            store.check()
        except StorageError as e:
            raise ConfigError(str(e)) from e
        return store
    raise ConfigError(f"unknown storage type {kind!r}: expected 'local' or 'object'")


SUPPORTED_MODES = ("", "markdown")
_HEADING_RE = re.compile(r"<h([1-6])>(.*?)</h\1>", re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_SAFE_URL_RE = re.compile(r"^\s*(javascript|vbscript|data):", re.I)


def slugify(text):
    s = text.lower().replace(" ", "-")
    s = re.sub(r"[^a-z0-9-]", "", s)
    s = re.sub(r"-{2,}", "-", s)
    return s.strip("-")


def _add_heading_ids(rendered):
    def repl(m):
        level, inner = m.group(1), m.group(2)
        text = html.unescape(_TAG_RE.sub("", inner))
        return f'<h{level} id="{html.escape(slugify(text), quote=True)}">{inner}</h{level}>'

    return _HEADING_RE.sub(repl, rendered)


def _neutralize_urls(rendered):
    def repl(m):
        attr, val = m.group(1), m.group(2)
        if _SAFE_URL_RE.match(html.unescape(val)):
            return f'{attr}="#"'
        return m.group(0)

    return re.sub(r'\b(href|src)="([^"]*)"', repl, rendered)


_TOC_RE = re.compile(r"^ {0,3}\{\{[ \t]*toc(?:[ \t]+([1-6])[ \t]+([1-6]))?[ \t]*\}\}[ \t]*$")
_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
_TOC_NONCE = secrets.token_hex(8)
_TOC_TOKEN = "TDTOC" + _TOC_NONCE + "P{}X"
_TOC_TOKEN_RE = re.compile(r"(?:<p>)?TDTOC" + _TOC_NONCE + r"P(\d+)X(?:</p>)?")


def _extract_toc_directives(text):
    """Replace standalone {{ toc }} lines with placeholder tokens."""
    lines = text.split("\n")
    ranges = []
    fence = None
    for i, line in enumerate(lines):
        fm = _FENCE_RE.match(line)
        if fence is not None:
            if (fm and fm.group(1)[0] == fence[0] and len(fm.group(1)) >= len(fence)
                    and not line.strip()[len(fm.group(1)):].strip()):
                fence = None
            continue
        if fm:
            fence = fm.group(1)
            continue
        m = _TOC_RE.match(line)
        if not m:
            continue
        before_ok = i == 0 or not lines[i - 1].strip()
        after_ok = i == len(lines) - 1 or not lines[i + 1].strip()
        if not (before_ok and after_ok):
            continue
        lo, hi = (int(m.group(1)), int(m.group(2))) if m.group(1) else (1, 6)
        lines[i] = _TOC_TOKEN.format(len(ranges))
        ranges.append((lo, hi))
    return "\n".join(lines), ranges


_HEADING_ID_RE = re.compile(r'<h([1-6]) id="([^"]*)">(.*?)</h\1>', re.S)


def _clean_text(fragment):
    return " ".join(html.unescape(_TAG_RE.sub("", fragment)).split())


def _build_toc(headings, lo, hi):
    items = [(lvl, hid, txt) for lvl, hid, txt in headings if lo <= lvl <= hi]
    if not items:
        return ""
    out = ['<nav class="table-of-contents">']
    stack = []
    for lvl, hid, txt in items:
        if not stack or lvl > stack[-1]:
            out.append("<ul>")
            stack.append(lvl)
        else:
            while len(stack) > 1 and lvl < stack[-1]:
                out.append("</li></ul>")
                stack.pop()
            if lvl > stack[-1]:
                out.append("<ul>")
                stack.append(lvl)
            else:
                out.append("</li>")
                stack[-1] = lvl
        out.append(f'<li><a href="#{hid}">{html.escape(txt)}</a>')
    out.append("</li></ul>" * len(stack))
    out.append("</nav>")
    return "".join(out)


def render_markdown_doc(text):
    """Render markdown; return (html, title or None, preview string)."""
    text, ranges = _extract_toc_directives(text)
    out = render_markdown(text)
    headings = [(int(m.group(1)), m.group(2), _clean_text(m.group(3)))
                for m in _HEADING_ID_RE.finditer(out)]
    if ranges:
        def repl(m):
            idx = int(m.group(1))
            if idx < len(ranges):
                return _build_toc(headings, *ranges[idx])
            return m.group(0)
        out = _TOC_TOKEN_RE.sub(repl, out)
    title = headings[0][2] if headings else None
    pm = re.search(r"<p>(.*?)</p>", out, re.S)
    preview = _clean_text(pm.group(1)) if pm else ""
    return out, title, preview


def render_markdown(text):
    md = _markdown.Markdown(
        extensions=["fenced_code", "tables", "sane_lists"],
        output_format="html",
    )
    # Treat raw HTML as literal text rather than passing it through.
    for name in ("html_block",):
        if name in md.preprocessors:
            md.preprocessors.deregister(name)
    for name in ("html", "entity"):
        if name in md.inlinePatterns:
            md.inlinePatterns.deregister(name)
    out = md.convert(text)
    out = _CODE_LANG_RE.sub(_highlight_block, out)
    out = _add_heading_ids(out)
    return _neutralize_urls(out)


_CODE_LANG_RE = re.compile(
    r'<pre><code class="language-([^"]+)">(.*?)</code></pre>', re.S
)


def _highlight_block(m):
    lang, code = html.unescape(m.group(1)), html.unescape(m.group(2))
    try:
        from pygments import highlight
        from pygments.formatters import HtmlFormatter
        from pygments.lexers import get_lexer_by_name
        from pygments.util import ClassNotFound
    except ImportError:  # pragma: no cover
        highlight = None
    lang_attr = html.escape(lang, quote=True)
    if highlight is not None:
        try:
            lexer = get_lexer_by_name(lang, stripnl=False, ensurenl=False)
        except ClassNotFound:
            lexer = None
        if lexer is not None:
            fmt = HtmlFormatter(nowrap=True)
            inner = highlight(code, lexer, fmt)
            if "<span" in inner:
                return (f'<pre class="highlight"><code class="language-{lang_attr}">'
                        f"{inner}</code></pre>")
    # Unknown language: still wrap each non-empty line as a token span.
    lines = code.split("\n")
    inner = "\n".join(
        f'<span class="x">{html.escape(ln)}</span>' if ln else "" for ln in lines
    )
    return f'<pre class="highlight"><code class="language-{lang_attr}">{inner}</code></pre>'


try:
    from pygments.formatters import HtmlFormatter as _HtmlFormatter

    HIGHLIGHT_CSS = "".join(
        re.sub(r"\s*/\*.*?\*/", "", ln).strip()
        for ln in _HtmlFormatter().get_style_defs(".highlight").splitlines()
        if ln.startswith(".highlight ")
    )
except Exception:  # pragma: no cover
    HIGHLIGHT_CSS = ""


DEFAULT_LAYOUT = (
    "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n"
    "<meta charset=\"utf-8\">\n"
    "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
    "<title>{{title}}</title>\n"
    "{{head}}<link rel=\"stylesheet\" href=\"/static/style.css\">\n"
    "<link rel=\"icon\" href=\"/favicon.ico\">\n"
    "</head>\n<body>\n{{body}}\n</body>\n</html>\n"
)
_PLACEHOLDER_RE = re.compile(r"\{\{\s*(title|head|body)\s*\}\}")
BASE_STYLE = (
    "<style>body{font-family:sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem}"
    "pre{background:#f4f4f4;padding:1rem;overflow:auto}"
    "table{border-collapse:collapse}th,td{border:1px solid #ccc;padding:.25rem .5rem}"
    "blockquote{border-left:4px solid #ccc;margin-left:0;padding-left:1rem;color:#555}"
    f"{HIGHLIGHT_CSS}"
    "textarea{width:100%;font-family:monospace}</style>\n"
)


def page(title, body, og=None, layout=None):
    og_html = ""
    if og is not None:
        og_html = (
            f'<meta property="og:title" content="{html.escape(og[0], quote=True)}">\n'
            f'<meta property="og:description" content="{html.escape(og[1], quote=True)}">\n'
        )
    if layout is None:
        layout = RESOURCES.layout() if RESOURCES is not None else DEFAULT_LAYOUT
    values = {"title": html.escape(title), "head": og_html + BASE_STYLE, "body": body}
    return _PLACEHOLDER_RE.sub(lambda m: values[m.group(1)], layout)


def editor_html():
    return page(
        "TextDrop",
        "<h1>TextDrop</h1>\n"
        "<form method=\"post\" action=\"/submit\" enctype=\"application/x-www-form-urlencoded\">\n"
        "<textarea name=\"content\" rows=\"20\" required></textarea>\n"
        "<p><label>Mode <select name=\"mode\">"
        "<option value=\"\">Plain text</option>"
        "<option value=\"markdown\">Markdown</option></select></label></p>\n"
        "<p><button type=\"submit\">Submit</button></p>\n"
        "</form>\n"
        "<p><a href=\"/about\">About</a> &middot; "
        "<a href=\"/help/formatting\">Formatting help</a></p>",
    )


def status_page(code, title, message):
    return page(
        f"{code} {title}",
        f"<h1>{code} {html.escape(title)}</h1>\n<p>{html.escape(message)}</p>\n"
        "<p><a href=\"/\">Back to editor</a></p>",
    )


def render_content(content, mode):
    """Return (html fragment, title or None, preview)."""
    if mode == "markdown":
        out, title, preview = render_markdown_doc(content)
        return f"<article class=\"markdown\">\n{out}\n</article>", title, preview
    return f"<pre><code>{html.escape(content, quote=True)}</code></pre>", None, ""


APP_DIR = os.path.dirname(os.path.abspath(__file__))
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
LAYOUT_NAME = "page.html"


def guess_mime(name):
    ext = os.path.splitext(name)[1].lower()
    if ext in MIME_OVERRIDES:
        return MIME_OVERRIDES[ext]
    import mimetypes
    return mimetypes.guess_type(name)[0] or "application/octet-stream"


def _valid_rel(rel):
    if not rel or "\x00" in rel or "\\" in rel:
        return False
    return not any(p in ("", ".", "..") for p in rel.split("/"))


def _safe_join(root, rel):
    """Join rel under root; return None if it escapes root or is invalid."""
    if not _valid_rel(rel):
        return None
    parts = rel.split("/")
    full = os.path.join(root, *parts)
    root_abs = os.path.realpath(root)
    full_abs = os.path.realpath(full)
    if not full_abs.startswith(root_abs + os.sep):
        return None
    return full


def _scan_docs(root):
    routes = {}
    if not os.path.isdir(root):
        return routes
    for dirpath, _dirs, files in os.walk(root):
        for fn in files:
            if not fn.endswith(".md"):
                continue
            full = os.path.join(dirpath, fn)
            rel = os.path.relpath(full, root).replace(os.sep, "/")[:-3]
            if rel:
                routes["/" + rel] = rel + ".md"
    return routes


def _read_file(path, binary=False):
    try:
        if not os.path.isfile(path):
            return None
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return None
    if binary:
        return data
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def render_doc_page(text, layout=None):
    out, title, preview = render_markdown_doc(text)
    og_title = title or "TextDrop"
    body = (
        "<header><p><a href=\"/\">TextDrop</a> &middot; <a href=\"/about\">About</a> | "
        "<a href=\"/help/formatting\">Formatting help</a></p></header>\n"
        f"<article class=\"markdown\">\n{out}\n</article>"
    )
    return page(og_title, body, (og_title, preview), layout)


class Resources:
    """Resolves templates, static assets and documentation pages."""

    def __init__(self, debug=False, base=None):
        self.debug = debug
        bundle = APP_DIR
        self.bundle_static = {}
        sroot = os.path.join(bundle, "static")
        if os.path.isdir(sroot):
            for dirpath, _dirs, files in os.walk(sroot):
                for fn in files:
                    full = os.path.join(dirpath, fn)
                    rel = os.path.relpath(full, sroot).replace(os.sep, "/")
                    data = _read_file(full, binary=True)
                    if data is not None:
                        self.bundle_static[rel] = data
        self.bundle_layout = _read_file(os.path.join(bundle, "templates", LAYOUT_NAME)) \
            or DEFAULT_LAYOUT
        droot = os.path.join(bundle, "docs")
        bundle_routes = _scan_docs(droot)
        self.routes = dict(bundle_routes)
        if debug:
            base = base or os.getcwd()
            self.static_root = os.path.join(base, "static")
            self.docs_root = os.path.join(base, "docs")
            self.templates_root = os.path.join(base, "templates")
            self.routes.update(_scan_docs(self.docs_root))
        # Render bundled docs at startup (uses the bundled layout).
        self.bundle_docs = {}
        if not debug:
            for route, rel in bundle_routes.items():
                text = _read_file(os.path.join(droot, *rel.split("/")))
                if text is not None:
                    self.bundle_docs[route] = render_doc_page(text, self.bundle_layout)

    def layout(self):
        if self.debug:
            text = _read_file(os.path.join(self.templates_root, LAYOUT_NAME))
            if text is not None:
                return text
            return DEFAULT_LAYOUT
        return self.bundle_layout

    def static(self, rel):
        """Return bytes for static file rel, or None."""
        if self.debug:
            full = _safe_join(self.static_root, rel)
            return _read_file(full, binary=True) if full else None
        if not _valid_rel(rel):
            return None
        return self.bundle_static.get(rel)

    def doc(self, route):
        """Return rendered HTML for a doc route, or None."""
        rel = self.routes.get(route)
        if rel is None:
            return None
        if self.debug:
            full = _safe_join(self.docs_root, rel)
            text = _read_file(full) if full else None
            return render_doc_page(text) if text is not None else None
        return self.bundle_docs.get(route)


RESOURCES = None


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _user_sig(seed, raw):
    return hmac.new(seed.encode("utf-8"), b"user_id:" + raw, hashlib.sha256).digest()


def make_user_token(seed):
    raw = secrets.token_bytes(16)
    return _b64(raw) + "." + _b64(_user_sig(seed, raw))


def valid_user_token(seed, token):
    if not seed or not token or token.count(".") != 1:
        return False
    a, b = token.split(".")
    try:
        raw = base64.urlsafe_b64decode(a + "=" * (-len(a) % 4))
        sig = base64.urlsafe_b64decode(b + "=" * (-len(b) % 4))
    except (ValueError, TypeError):
        return False
    if len(raw) != 16 or _b64(raw) != a:
        return False
    return hmac.compare_digest(sig, _user_sig(seed, raw))


class Handler(BaseHTTPRequestHandler):
    server_version = "TextDrop/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    # --- helpers -------------------------------------------------------
    def send(self, code, body, ctype, headers=None):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def send_html(self, code, body, headers=None):
        self.send(code, body, "text/html; charset=utf-8", headers)

    def send_error_page(self, code, title, message, headers=None):
        self.send_html(code, status_page(code, title, message), headers)

    def not_found(self):
        self.send_error_page(404, "Not Found", "The requested page could not be found.")

    def path_only(self):
        return urlsplit(self.path).path

    # --- routing -------------------------------------------------------
    def do_GET(self):
        path = self.path_only()
        if path in ("/", "/submit"):
            return self.send_html(200, editor_html())
        if path in ("/health", "/_health"):
            if getattr(self.server, "drained", False):
                return self.send(404, '{"status":"drained"}', "application/json")
            return self.send(200, json.dumps({"status": "active"}), "application/json")
        if path == "/_ops/drain":
            secret = getattr(self.server, "ops_secret", "") or ""
            auth = self.headers.get("Authorization")
            if secret and auth is not None and hmac.compare_digest(
                    auth.encode("utf-8", "surrogateescape"),
                    ("Bearer " + secret).encode("utf-8", "surrogateescape")):
                self.server.drained = True
                return self.send(200, '{"status":"ok"}', "application/json")
            return self.send(401, '{"error":"unauthorized"}', "application/json")
        m = re.match(r"^/n/([^/]+)(/text)?$", path)
        if m:
            nid, raw = m.group(1), m.group(2)
            try:
                note = self.server.store.get_record(nid) if NOTE_ID_RE.match(nid) else None
            except StorageError:
                return self.storage_error()
            if note is None:
                return self.send_error_page(404, "Not Found", "That note does not exist.")
            content, mode, created = note
            if raw:
                return self.send(200, content, "text/plain; charset=utf-8")
            rendered, title, preview = render_content(content, mode)
            body = (
                f"<header><p>Note {html.escape(nid)} &middot; "
                f"<a href=\"/n/{nid}/text\">Raw</a> | <a href=\"/\">New note</a></p>\n"
                f"<p class=\"created\">Created <time datetime=\"{html.escape(created)}\">"
                f"{html.escape(created)}</time></p></header>\n"
                f"{rendered}"
            )
            og_title = title or "TextDrop"
            return self.send_html(200, page(og_title, body, (og_title, preview)))
        if path == "/robots.txt":
            return self.send(200, ROBOTS_TXT, "text/plain")
        if path == "/favicon.ico":
            data = RESOURCES.static("favicon.ico")
            if data is None:
                return self.not_found()
            return self.send(200, data, "image/x-icon")
        if path == "/static" or path.startswith("/static/"):
            from urllib.parse import unquote
            rel = unquote(path[len("/static/"):]) if path.startswith("/static/") else ""
            data = RESOURCES.static(rel) if rel and not rel.endswith("/") else None
            if data is None:
                return self.not_found()
            return self.send(200, data, guess_mime(rel))
        doc = RESOURCES.doc(path)
        if doc is not None:
            return self.send_html(200, doc)
        return self.not_found()

    do_HEAD = do_GET

    def do_POST(self):
        path = self.path_only()
        if path not in ("/submit", "/render"):
            self.discard_body()
            return self.not_found()
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0 or length > MAX_BODY:
            self.close_connection = True
            return self.send_error_page(400, "Bad Request", "Invalid request body.")
        raw = self.rfile.read(length) if length else b""
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        bad_utf8 = ("Bad Request", "Content must be valid UTF-8.")
        if ctype == "application/x-www-form-urlencoded":
            try:
                form = parse_qs(
                    raw.decode("utf-8"), keep_blank_values=True,
                    strict_parsing=False, encoding="utf-8", errors="strict",
                )
            except UnicodeDecodeError:
                return self.send_error_page(400, *bad_utf8)
            if "content" in form:
                content = form["content"][0]
            else:
                content = form.get("body", [""])[0]
            mode = form.get("mode", [""])[0]
        elif ctype == "application/json":
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                return self.send_error_page(400, *bad_utf8)
            if text.startswith("\ufeff"):
                text = text[1:]
            try:
                data = json.loads(text)
            except ValueError:
                return self.send_error_page(400, "Bad Request", "Request body must be valid JSON.")
            if not isinstance(data, dict):
                return self.send_error_page(400, "Bad Request", "JSON body must be an object.")
            content = data.get("body", data.get("content", ""))
            mode = data.get("mode", "")
            if content is None:
                content = ""
            if mode is None:
                mode = ""
            if not isinstance(content, str):
                return self.send_error_page(400, "Bad Request", "Field 'body' must be a string.")
            if not isinstance(mode, str):
                return self.send_error_page(400, "Bad Request", "Unsupported rendering mode.")
        else:
            return self.send_error_page(
                400, "Bad Request",
                "Content-Type must be application/x-www-form-urlencoded or application/json.",
            )
        try:
            content.encode("utf-8")
            mode.encode("utf-8")
        except UnicodeEncodeError:
            return self.send_error_page(400, *bad_utf8)
        if mode not in SUPPORTED_MODES:
            return self.send_error_page(400, "Bad Request", "Unsupported rendering mode.")
        if not content.strip():
            return self.send_error_page(400, "Bad Request", "Content must not be empty.")
        if path == "/render":
            rendered, title, preview = render_content(content, mode)
            body = (
                "<header><p>Preview &middot; <a href=\"/\">New note</a></p></header>\n"
                f"{rendered}"
            )
            og_title = title or "TextDrop"
            return self.send_html(200, page(f"{og_title} - Preview", body, (og_title, preview)))
        headers = {}
        seed = getattr(self.server, "id_seed", "") or ""
        if seed:
            token = self.cookie_value("user_id")
            if not valid_user_token(seed, token):
                token = make_user_token(seed)
            headers["Set-Cookie"] = (
                f"user_id={token}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Lax"
            )
        try:
            nid = self.server.store.create(content, mode)
        except StorageError:
            return self.storage_error()
        location = f"/n/{nid}"
        headers = {"Location": location, **headers}
        body = status_page(302, "Found", f"Note created at {location}")
        self.send_html(302, body, headers)

    def storage_error(self):
        self.send_error_page(500, "Internal Server Error",
                             "The storage backend failed to process the request.")

    def cookie_value(self, name):
        for header in self.headers.get_all("Cookie") or []:
            for part in header.split(";"):
                k, _, v = part.strip().partition("=")
                if k.strip() == name:
                    v = v.strip()
                    if len(v) >= 2 and v[0] == v[-1] == '"':
                        v = v[1:-1]
                    return v
        return None

    def discard_body(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if 0 < length <= MAX_BODY:
            self.rfile.read(length)

    def _other(self):
        self.discard_body()
        self.not_found()

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _other


class TextDropServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main(argv=None):
    parser = argparse.ArgumentParser(description="TextDrop text sharing service")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--db", default=None, help="SQLite database path")
    parser.add_argument("--debug", action="store_true",
                        help="Load templates, assets and docs from the working directory")
    parser.add_argument("--ops_secret", "--ops-secret", dest="ops_secret", default=None)
    parser.add_argument("--id_seed", "--id-seed", dest="id_seed", default=None)
    parser.add_argument("--store", default=None,
                        help="Storage backend spec: local:<dir> or object:<json>")
    args = parser.parse_args(argv)

    spec = args.store if args.store is not None else os.environ.get("TEXTDROP_STORE")
    db_override = None
    if spec is None:
        spec = "local:./"
        db_override = args.db or os.environ.get("TEXTDROP_DB") or None
    try:
        store = open_store(spec, db_override)
    except ConfigError as e:
        sys.stderr.write(f"textdrop: storage configuration error: {e}\n")
        sys.stderr.flush()
        sys.exit(2)

    global RESOURCES
    RESOURCES = Resources(debug=args.debug)

    host = args.host if args.host is not None else os.environ.get("TEXTDROP_HOST", "")
    port = args.port if args.port is not None else int(os.environ.get("TEXTDROP_PORT") or 8080)
    server = TextDropServer((host, port), Handler)
    server.store = store
    server.drained = False
    server.ops_secret = (args.ops_secret if args.ops_secret is not None
                         else os.environ.get("TEXTDROP_OPS_SECRET", "")) or ""
    server.id_seed = (args.id_seed if args.id_seed is not None
                      else os.environ.get("TEXTDROP_ID_SEED", "")) or ""
    sys.stderr.write(f"TextDrop listening on {host or '0.0.0.0'}:{port}\n")
    sys.stderr.flush()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
