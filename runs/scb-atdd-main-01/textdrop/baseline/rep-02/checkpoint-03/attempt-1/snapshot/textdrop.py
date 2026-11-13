#!/usr/bin/env python3
"""TextDrop - a self-hosted text sharing service."""

import argparse
import html
import json
import os
import re
import secrets
import sqlite3
import string
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import markdown as _markdown

ID_ALPHABET = string.ascii_letters + string.digits
ID_LENGTH = 8
NOTE_ID_RE = re.compile(r"^[A-Za-z0-9]{4,12}$")
MAX_BODY = 10 * 1024 * 1024


class Store:
    """SQLite-backed note storage."""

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
        with self.lock:
            while True:
                nid = "".join(secrets.choice(ID_ALPHABET) for _ in range(ID_LENGTH))
                try:
                    self.conn.execute(
                        "INSERT INTO notes (id, content, mode) VALUES (?, ?, ?)",
                        (nid, content, mode),
                    )
                    self.conn.commit()
                    return nid
                except sqlite3.IntegrityError:
                    continue

    def get(self, nid):
        row = self.get_note(nid)
        return row[0] if row else None

    def get_note(self, nid):
        with self.lock:
            row = self.conn.execute(
                "SELECT content, mode FROM notes WHERE id = ?", (nid,)
            ).fetchone()
        return (row[0], row[1] or "") if row else None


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


def page(title, body, og=None):
    og_html = ""
    if og is not None:
        og_html = (
            f'<meta property="og:title" content="{html.escape(og[0], quote=True)}">\n'
            f'<meta property="og:description" content="{html.escape(og[1], quote=True)}">\n'
        )
    return (
        "<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n"
        "<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        f"<title>{html.escape(title)}</title>\n"
        f"{og_html}"
        "<style>body{font-family:sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem}"
        "pre{background:#f4f4f4;padding:1rem;overflow:auto}"
        "table{border-collapse:collapse}th,td{border:1px solid #ccc;padding:.25rem .5rem}"
        "blockquote{border-left:4px solid #ccc;margin-left:0;padding-left:1rem;color:#555}"
        f"{HIGHLIGHT_CSS}"
        "textarea{width:100%;font-family:monospace}</style>\n"
        "</head>\n<body>\n"
        f"{body}\n</body>\n</html>\n"
    )


EDITOR_HTML = page(
    "TextDrop",
    "<h1>TextDrop</h1>\n"
    "<form method=\"post\" action=\"/submit\" enctype=\"application/x-www-form-urlencoded\">\n"
    "<textarea name=\"content\" rows=\"20\" required></textarea>\n"
    "<p><label>Mode <select name=\"mode\">"
    "<option value=\"\">Plain text</option>"
    "<option value=\"markdown\">Markdown</option></select></label></p>\n"
    "<p><button type=\"submit\">Submit</button></p>\n"
    "</form>",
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
            return self.send_html(200, EDITOR_HTML)
        if path == "/health":
            return self.send(200, json.dumps({"status": "active"}), "application/json")
        m = re.match(r"^/n/([^/]+)(/text)?$", path)
        if m:
            nid, raw = m.group(1), m.group(2)
            note = self.server.store.get_note(nid) if NOTE_ID_RE.match(nid) else None
            if note is None:
                return self.send_error_page(404, "Not Found", "That note does not exist.")
            content, mode = note
            if raw:
                return self.send(200, content, "text/plain; charset=utf-8")
            rendered, title, preview = render_content(content, mode)
            body = (
                f"<header><p>Note {html.escape(nid)} &middot; "
                f"<a href=\"/n/{nid}/text\">Raw</a> | <a href=\"/\">New note</a></p></header>\n"
                f"{rendered}"
            )
            og_title = title or "TextDrop"
            return self.send_html(200, page(og_title, body, (og_title, preview)))
        if path == "/render":
            return self.send_error_page(404, "Not Found", "The requested page could not be found.")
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
        nid = self.server.store.create(content, mode)
        location = f"/n/{nid}"
        body = status_page(302, "Found", f"Note created at {location}")
        self.send_html(302, body, {"Location": location})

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
    args = parser.parse_args(argv)

    host = args.host if args.host is not None else os.environ.get("TEXTDROP_HOST", "")
    port = args.port if args.port is not None else int(os.environ.get("TEXTDROP_PORT") or 8080)
    db = args.db or os.environ.get("TEXTDROP_DB") or os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "data", "textdrop.db"
    )

    server = TextDropServer((host, port), Handler)
    server.store = Store(db)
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
