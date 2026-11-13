"""Acceptance tests: documentation pages, static assets, robots.txt, debug mode, 404 consistency."""

import html as htmllib
import re
import shutil
from pathlib import Path

import pytest

from conftest import ROOT, free_port

ROBOTS = (
    "User-agent: *\n"
    "Disallow: /n/\n"
    "Disallow: /submit\n"
    "Disallow: /render\n"
    "Disallow: /_health\n"
    "Disallow: /_ops/\n"
    "Allow: /"
)

TITLE_RE = re.compile(r"<title>(.*?)</title>", re.S | re.I)
H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", re.S | re.I)
TAG_RE = re.compile(r"<[^>]+>")


def meta(body, prop):
    for m in re.finditer(r"<meta\b[^>]*>", body, re.I):
        tag = m.group(0)
        if re.search(r'property\s*=\s*"%s"' % re.escape(prop), tag):
            c = re.search(r'content\s*=\s*"([^"]*)"', tag)
            return htmllib.unescape(c.group(1)) if c else None
    return None


def title_of(body):
    m = TITLE_RE.search(body)
    assert m, "no <title>"
    return htmllib.unescape(m.group(1)).strip()


def first_h1_text(body):
    m = H1_RE.search(body)
    assert m, "no <h1>"
    return htmllib.unescape(TAG_RE.sub("", m.group(1))).strip()


def assert_html_404(status, headers, body):
    assert status == 404
    assert headers.get("content-type", "").startswith("text/html")
    text = body.decode("utf-8")
    assert text.lstrip().lower().startswith("<!doctype html")
    assert "</html>" in text.lower()
    assert "404" in text
    return text


def ctype(headers):
    return headers.get("content-type", "").split(";")[0].strip().lower()


# ---------- documentation pages ----------

@pytest.mark.parametrize("path", ["/about", "/help/formatting"])
def test_doc_pages_rendered_with_metadata(server, path):
    status, headers, body = server.get(path)
    assert status == 200
    assert ctype(headers) == "text/html"
    text = body.decode("utf-8")
    assert text.lstrip().lower().startswith("<!doctype html")
    heading = first_h1_text(text)
    assert heading
    assert heading in title_of(text)
    assert meta(text, "og:title") == heading
    desc = meta(text, "og:description")
    assert desc is not None and desc.strip()


def test_doc_pages_are_distinct(server):
    _, _, a = server.get("/about")
    _, _, f = server.get("/help/formatting")
    assert first_h1_text(a.decode()) != first_h1_text(f.decode())


@pytest.mark.parametrize("path", ["/about.md", "/help", "/help/", "/help/formatting.md", "/docs/about"])
def test_doc_like_paths_not_registered(server, path):
    status, headers, body = server.get(path)
    assert_html_404(status, headers, body)


def test_cwd_docs_ignored_without_debug(launch, tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "about.md").write_text("# Cwd Override Marker\n\nShould not appear.\n")
    (tmp_path / "static").mkdir()
    (tmp_path / "static" / "style.css").write_text("/* cwd-override-marker */\n")
    port = free_port()
    s = launch(["--host", "127.0.0.1", "--port", str(port)], connect_port=port)
    status, _, body = s.get("/about")
    assert status == 200
    assert b"Cwd Override Marker" not in body
    status, _, body = s.get("/static/style.css")
    assert status == 200
    assert b"cwd-override-marker" not in body


# ---------- static assets ----------

def test_style_css(server):
    status, headers, body = server.get("/static/style.css")
    assert status == 200
    assert ctype(headers) == "text/css"
    assert body.strip()


def test_favicon(server):
    status, headers, body = server.get("/favicon.ico")
    assert status == 200
    assert ctype(headers) == "image/x-icon"
    assert len(body) > 0
    assert "location" not in headers
    s2, h2, b2 = server.get("/static/favicon.ico")
    assert s2 == 200
    assert b2 == body


@pytest.mark.parametrize("path", ["/static/", "/static", "/static/missing-file.css", "/static/nope.png"])
def test_static_missing_404(server, path):
    status, headers, body = server.get(path)
    assert_html_404(status, headers, body)


# ---------- robots.txt ----------

def test_robots_txt(server):
    status, headers, body = server.get("/robots.txt")
    assert status == 200
    assert ctype(headers) == "text/plain"
    assert body.decode("utf-8").rstrip("\n") == ROBOTS
    _, _, body2 = server.get("/robots.txt")
    assert body2 == body


# ---------- 404 consistency ----------

def test_404_pages_use_same_template(server):
    paths = ["/n/zzzzNOPE99", "/static/missing.css", "/static/", "/no/such/route"]
    titles = set()
    for p in paths:
        status, headers, body = server.get(p)
        text = assert_html_404(status, headers, body)
        titles.add(title_of(text))
    assert len(titles) == 1


# ---------- debug mode ----------

def _find_bundled_dir(name):
    for p in sorted(ROOT.rglob(name)):
        rel = p.relative_to(ROOT).parts
        if not p.is_dir() or "tests" in rel[:1]:
            continue
        if any(part.startswith(".") or part in ("venv", "site-packages", "__pycache__") for part in rel):
            continue
        return p
    return None


ABOUT_V1 = "# Debug About Alpha\n\nAlpha first paragraph.\n\nMore text.\n"
ABOUT_V2 = "# Debug About Beta\n\nBeta first paragraph.\n"
FORMAT_DOC = "# Debug Formatting Guide\n\nFormatting intro paragraph.\n\n## Lists\n\n- one\n- two\n"
CSS_V1 = "body { color: #111111; } /* debug-css-v1 */\n"
CSS_V2 = "body { color: #222222; } /* debug-css-v2 */\n"
ICON = b"\x00\x00\x01\x00\x01\x00debug-icon-bytes"


@pytest.fixture
def debug_server(launch, tmp_path):
    # Copy templates (implementation-defined names) from the bundled sources if present.
    tpl = _find_bundled_dir("templates")
    if tpl is not None:
        shutil.copytree(tpl, tmp_path / "templates")
    else:
        (tmp_path / "templates").mkdir()
    docs = tmp_path / "docs"
    (docs / "help").mkdir(parents=True)
    (docs / "about.md").write_text(ABOUT_V1)
    (docs / "help" / "formatting.md").write_text(FORMAT_DOC)
    static = tmp_path / "static"
    static.mkdir()
    (static / "style.css").write_text(CSS_V1)
    (static / "favicon.ico").write_bytes(ICON)
    (static / "app.js").write_text("console.log('debug-js');\n")
    (static / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\nfakepng")
    port = free_port()
    s = launch(["--host", "127.0.0.1", "--port", str(port), "--debug"], connect_port=port)
    return s, tmp_path


def test_debug_serves_docs_from_filesystem(debug_server):
    s, _ = debug_server
    status, _, body = s.get("/about")
    assert status == 200
    text = body.decode("utf-8")
    assert first_h1_text(text) == "Debug About Alpha"
    assert "Debug About Alpha" in title_of(text)
    assert meta(text, "og:title") == "Debug About Alpha"
    assert meta(text, "og:description") == "Alpha first paragraph."
    status, _, body = s.get("/help/formatting")
    assert status == 200
    text = body.decode("utf-8")
    assert meta(text, "og:title") == "Debug Formatting Guide"
    assert "Debug Formatting Guide" in title_of(text)


def test_debug_doc_modification_reflected(debug_server):
    s, wd = debug_server
    s.get("/about")
    (wd / "docs" / "about.md").write_text(ABOUT_V2)
    status, _, body = s.get("/about")
    assert status == 200
    text = body.decode("utf-8")
    assert meta(text, "og:title") == "Debug About Beta"
    assert meta(text, "og:description") == "Beta first paragraph."
    assert "Alpha" not in text


def test_debug_doc_deleted_404(debug_server):
    s, wd = debug_server
    assert s.get("/help/formatting")[0] == 200
    (wd / "docs" / "help" / "formatting.md").unlink()
    status, headers, body = s.get("/help/formatting")
    assert_html_404(status, headers, body)


def test_debug_new_doc_after_startup_not_registered(debug_server):
    s, wd = debug_server
    (wd / "docs" / "newpage.md").write_text("# New Page\n\nHello.\n")
    status, headers, body = s.get("/newpage")
    assert_html_404(status, headers, body)


def test_debug_serves_static_from_filesystem(debug_server):
    s, _ = debug_server
    status, headers, body = s.get("/static/style.css")
    assert status == 200
    assert ctype(headers) == "text/css"
    assert body.decode("utf-8") == CSS_V1
    status, headers, body = s.get("/favicon.ico")
    assert status == 200
    assert ctype(headers) == "image/x-icon"
    assert body == ICON


def test_debug_static_mime_types(debug_server):
    s, _ = debug_server
    status, headers, body = s.get("/static/app.js")
    assert status == 200
    assert ctype(headers) == "application/javascript"
    assert b"debug-js" in body
    status, headers, body = s.get("/static/logo.png")
    assert status == 200
    assert ctype(headers) == "image/png"
    assert body == b"\x89PNG\r\n\x1a\nfakepng"


def test_debug_static_modification_reflected(debug_server):
    s, wd = debug_server
    assert s.get("/static/style.css")[2].decode() == CSS_V1
    (wd / "static" / "style.css").write_text(CSS_V2)
    status, _, body = s.get("/static/style.css")
    assert status == 200
    assert body.decode("utf-8") == CSS_V2


def test_debug_static_deleted_404_no_bundled_fallback(debug_server):
    s, wd = debug_server
    assert s.get("/static/style.css")[0] == 200
    (wd / "static" / "style.css").unlink()
    status, headers, body = s.get("/static/style.css")
    assert_html_404(status, headers, body)


def test_debug_favicon_deleted_404(debug_server):
    s, wd = debug_server
    (wd / "static" / "favicon.ico").unlink()
    status, headers, body = s.get("/favicon.ico")
    assert_html_404(status, headers, body)


def test_debug_robots_unchanged(debug_server):
    s, _ = debug_server
    status, headers, body = s.get("/robots.txt")
    assert status == 200
    assert body.decode("utf-8").rstrip("\n") == ROBOTS


def test_debug_notes_still_work(debug_server):
    s, _ = debug_server
    status, headers, _ = s.post_form("/submit", "content=hello+debug")
    assert status == 302
    loc = headers["location"]
    status, _, body = s.get(loc + "/text")
    assert status == 200
    assert body == b"hello debug"
