"""Acceptance tests: documentation pages, static assets, robots.txt, debug mode, 404 consistency."""
import shutil
from html.parser import HTMLParser
from pathlib import Path

import pytest

from conftest import ROOT, free_port

ROBOTS_LINES = [
    "User-agent: *",
    "Disallow: /n/",
    "Disallow: /submit",
    "Disallow: /render",
    "Disallow: /_health",
    "Disallow: /_ops/",
    "Allow: /",
]


# ---------------------------------------------------------------- helpers

class HeadParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_head = False
        self.in_title = False
        self.title = ""
        self.og = {}

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "head":
            self.in_head = True
        elif tag == "title":
            self.in_title = True
        elif tag == "meta" and self.in_head:
            prop = a.get("property") or ""
            if prop.startswith("og:"):
                self.og[prop] = a.get("content")

    def handle_endtag(self, tag):
        if tag == "head":
            self.in_head = False
        elif tag == "title":
            self.in_title = False

    def handle_data(self, data):
        if self.in_title:
            self.title += data


def parse_head(text):
    p = HeadParser()
    p.feed(text)
    return p


def ctype(resp):
    return (resp.header("Content-Type") or "").split(";", 1)[0].strip().lower()


def is_html_document(text):
    t = text.lstrip().lower()
    return t.startswith("<!doctype html") and "</html>" in t


def assert_html_404(resp):
    assert resp.status == 404, (resp.status, resp.body[:200])
    assert ctype(resp) == "text/html"
    assert is_html_document(resp.text)
    assert "404" in resp.text


ABOUT_V1 = "# Debug About Title\n\nFirst debug paragraph about things.\n\nSecond paragraph.\n"
ABOUT_V2 = "# Changed About Title\n\nChanged first paragraph.\n"
FORMATTING_V1 = "# Debug Formatting Guide\n\nUse *emphasis* and **strong** text.\n"
CSS_V1 = "body { color: rgb(1, 2, 3); }\n"
CSS_V2 = "body { color: rgb(9, 8, 7); }\n"
FAVICON_BYTES = b"\x00\x00\x01\x00debug-favicon-bytes"


def _copy_templates(dest):
    """Copy the project's filesystem templates (if any) so debug mode can render pages."""
    src = ROOT / "templates"
    if src.is_dir():
        shutil.copytree(src, dest / "templates", dirs_exist_ok=True)
    else:
        (dest / "templates").mkdir(exist_ok=True)


def _populate_debug_fs(base, server_for_bundled=None):
    """Create ./docs, ./static and ./templates under base for --debug mode."""
    _copy_templates(base)
    # Start from the project's own static/docs trees so every asset exists.
    for name in ("static", "docs"):
        src = ROOT / name
        if src.is_dir():
            shutil.copytree(src, base / name, dirs_exist_ok=True)
    docs = base / "docs"
    (docs / "help").mkdir(parents=True, exist_ok=True)
    (docs / "about.md").write_text(ABOUT_V1, encoding="utf-8")
    (docs / "help" / "formatting.md").write_text(FORMATTING_V1, encoding="utf-8")
    static = base / "static"
    static.mkdir(exist_ok=True)
    (static / "style.css").write_text(CSS_V1, encoding="utf-8")
    (static / "favicon.ico").write_bytes(FAVICON_BYTES)
    (static / "app.js").write_text("console.log('debug');\n", encoding="utf-8")
    (static / "pixel.png").write_bytes(b"\x89PNG\r\n\x1a\nnot-really-a-png")


@pytest.fixture
def debug_server(tmp_path, make_server):
    _populate_debug_fs(tmp_path)
    port = free_port()
    srv = make_server(port, args=["--host", "127.0.0.1", "--port", str(port), "--debug"])
    srv.base = tmp_path
    return srv


# ---------------------------------------------------------------- docs (bundled)

@pytest.mark.parametrize("path", ["/about", "/help/formatting"])
def test_doc_page_served_as_html(server, path):
    r = server.get(path)
    assert r.status == 200, (r.status, r.body[:200])
    assert ctype(r) == "text/html"
    assert is_html_document(r.text)


@pytest.mark.parametrize("path", ["/about", "/help/formatting"])
def test_doc_page_has_title_and_opengraph(server, path):
    r = server.get(path)
    assert r.status == 200
    head = parse_head(r.text)
    assert head.title.strip(), "doc page must have a non-empty <title>"
    assert "og:title" in head.og and head.og["og:title"].strip()
    assert "og:description" in head.og and head.og["og:description"].strip()
    # <title> comes from the document's first heading, which is also og:title
    assert head.og["og:title"].strip() in head.title


@pytest.mark.parametrize("path", ["/about", "/help/formatting"])
def test_doc_page_rendered_through_markdown(server, path):
    r = server.get(path)
    assert r.status == 200
    head = parse_head(r.text)
    # The title (first heading) appears as a rendered heading element in the body.
    body = r.text.split("</head>", 1)[1]
    assert "<h1" in body or "<h2" in body
    assert head.og["og:title"].strip().split()[0] in body


def test_bundled_docs_ignore_cwd_files_without_debug(tmp_path, make_server):
    (tmp_path / "docs" / "help").mkdir(parents=True)
    (tmp_path / "docs" / "about.md").write_text("# Cwd Hijack Title\n\nhijack\n", encoding="utf-8")
    (tmp_path / "docs" / "extra.md").write_text("# Extra\n\nextra\n", encoding="utf-8")
    (tmp_path / "static").mkdir()
    (tmp_path / "static" / "style.css").write_text("/* cwd hijack css */\n", encoding="utf-8")
    port = free_port()
    srv = make_server(port, args=["--host", "127.0.0.1", "--port", str(port)])
    r = srv.get("/about")
    assert r.status == 200
    assert "Cwd Hijack Title" not in r.text
    assert_html_404(srv.get("/extra"))
    css = srv.get("/static/style.css")
    assert css.status == 200
    assert b"cwd hijack css" not in css.body


def test_doc_md_extension_route_not_registered(server):
    assert_html_404(server.get("/help/formatting.md"))


# ---------------------------------------------------------------- static assets (bundled)

def test_stylesheet_served(server):
    r = server.get("/static/style.css")
    assert r.status == 200
    assert ctype(r) == "text/css"
    assert len(r.body) > 0


def test_favicon_served_directly(server):
    r = server.get("/favicon.ico")
    assert r.status == 200, r.status
    assert r.header("Location") is None
    assert ctype(r) == "image/x-icon"
    assert len(r.body) > 0


def test_favicon_matches_static_asset(server):
    fav = server.get("/favicon.ico")
    static = server.get("/static/favicon.ico")
    assert fav.status == 200
    assert static.status == 200
    assert fav.body == static.body


@pytest.mark.parametrize(
    "path",
    ["/static/does-not-exist.css", "/static/nope.png", "/static/", "/static"],
)
def test_static_missing_or_directory_404(server, path):
    assert_html_404(server.get(path))


# ---------------------------------------------------------------- robots.txt

def test_robots_txt_content(server):
    r = server.get("/robots.txt")
    assert r.status == 200
    assert ctype(r) == "text/plain"
    assert r.text.splitlines() == ROBOTS_LINES


def test_robots_txt_stable(server):
    bodies = {server.get("/robots.txt").body for _ in range(3)}
    assert len(bodies) == 1


# ---------------------------------------------------------------- 404 consistency

@pytest.mark.parametrize(
    "path",
    ["/no/such/route", "/n/zzzzzzzz", "/static/missing.js", "/static/", "/aboutx", "/help"],
)
def test_all_404s_are_full_html_pages(server, path):
    assert_html_404(server.get(path))


def test_404_pages_share_template(server):
    a = server.get("/no/such/route")
    b = server.get("/static/missing.css")
    c = server.get("/n/zzzzzzzz")
    for r in (a, b, c):
        assert_html_404(r)
    heads = {parse_head(r.text).title for r in (a, b, c)}
    assert len(heads) == 1, heads


# ---------------------------------------------------------------- debug mode

def test_debug_serves_docs_from_filesystem(debug_server):
    r = debug_server.get("/about")
    assert r.status == 200
    head = parse_head(r.text)
    assert "Debug About Title" in head.title
    assert head.og.get("og:title") == "Debug About Title"
    assert head.og.get("og:description") == "First debug paragraph about things."
    f = debug_server.get("/help/formatting")
    assert f.status == 200
    assert "Debug Formatting Guide" in parse_head(f.text).title
    assert "<em>emphasis</em>" in f.text
    assert "<strong>strong</strong>" in f.text


def test_debug_doc_modification_reflected(debug_server):
    assert "Debug About Title" in debug_server.get("/about").text
    (debug_server.base / "docs" / "about.md").write_text(ABOUT_V2, encoding="utf-8")
    r = debug_server.get("/about")
    assert r.status == 200
    assert "Changed About Title" in parse_head(r.text).title
    assert "Debug About Title" not in r.text


def test_debug_doc_deleted_returns_404_without_fallback(debug_server):
    assert debug_server.get("/help/formatting").status == 200
    (debug_server.base / "docs" / "help" / "formatting.md").unlink()
    assert_html_404(debug_server.get("/help/formatting"))
    # other docs still work
    assert debug_server.get("/about").status == 200


def test_debug_new_doc_after_startup_not_registered(debug_server):
    (debug_server.base / "docs" / "late.md").write_text("# Late\n\nlate\n", encoding="utf-8")
    assert_html_404(debug_server.get("/late"))


def test_debug_serves_static_from_filesystem(debug_server):
    r = debug_server.get("/static/style.css")
    assert r.status == 200
    assert ctype(r) == "text/css"
    assert r.text == CSS_V1


def test_debug_static_modification_reflected(debug_server):
    assert debug_server.get("/static/style.css").text == CSS_V1
    (debug_server.base / "static" / "style.css").write_text(CSS_V2, encoding="utf-8")
    assert debug_server.get("/static/style.css").text == CSS_V2


def test_debug_static_deleted_returns_404_without_fallback(debug_server):
    assert debug_server.get("/static/style.css").status == 200
    (debug_server.base / "static" / "style.css").unlink()
    assert_html_404(debug_server.get("/static/style.css"))


def test_debug_favicon_from_filesystem(debug_server):
    r = debug_server.get("/favicon.ico")
    assert r.status == 200
    assert ctype(r) == "image/x-icon"
    assert r.body == FAVICON_BYTES


def test_debug_favicon_deleted_returns_404(debug_server):
    (debug_server.base / "static" / "favicon.ico").unlink()
    assert_html_404(debug_server.get("/favicon.ico"))


@pytest.mark.parametrize(
    "name,expected",
    [("app.js", "application/javascript"), ("pixel.png", "image/png"), ("style.css", "text/css")],
)
def test_debug_static_mime_types(debug_server, name, expected):
    r = debug_server.get(f"/static/{name}")
    assert r.status == 200
    assert ctype(r) == expected
    assert r.body == (debug_server.base / "static" / name).read_bytes()


def test_debug_robots_unchanged(debug_server):
    r = debug_server.get("/robots.txt")
    assert r.status == 200
    assert ctype(r) == "text/plain"
    assert r.text.splitlines() == ROBOTS_LINES


def test_debug_notes_still_work(debug_server):
    r = debug_server.post_form("/submit", "content=hello+debug")
    assert r.status == 302
    loc = r.header("Location")
    page = debug_server.get(loc)
    assert page.status == 200
    assert "hello debug" in page.text
    assert debug_server.get(loc + "/text").text == "hello debug"
