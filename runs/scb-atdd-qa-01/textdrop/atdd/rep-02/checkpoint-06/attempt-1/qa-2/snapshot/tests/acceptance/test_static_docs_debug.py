"""Acceptance tests: documentation pages, static assets, robots.txt, debug mode, 404s."""

import re
import shutil
import tempfile
from html.parser import HTMLParser
from pathlib import Path

import pytest

from conftest import HOST, ROOT, Server, free_port, launch, stop

ROBOTS = (
    "User-agent: *\n"
    "Disallow: /n/\n"
    "Disallow: /submit\n"
    "Disallow: /render\n"
    "Disallow: /_health\n"
    "Disallow: /_ops/\n"
    "Allow: /"
)

FAVICON_BYTES = bytes(
    [0, 0, 1, 0, 1, 0, 1, 1, 0, 0, 1, 0, 32, 0, 48, 0, 0, 0, 22, 0, 0, 0]
) + b"\x28" + b"\x00" * 47

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + b"\x00" * 17


# ---------------------------------------------------------------- helpers

def is_html_document(text):
    low = text.lower()
    return (
        "<!doctype html" in low
        and "<html" in low
        and "<head" in low
        and "<body" in low
        and "</html>" in low
    )


def mime(r):
    return (r.header("Content-Type") or "").split(";")[0].strip().lower()


class HeadParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_head = False
        self.in_title = False
        self.titles = []
        self.og = {}
        self.headings = []
        self._hbuf = None
        self._buf = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "head":
            self.in_head = True
        elif tag == "title" and self.in_head:
            self.in_title = True
            self._buf = []
        elif tag == "meta" and self.in_head:
            prop = a.get("property") or ""
            if prop.startswith("og:"):
                self.og.setdefault(prop, []).append(a.get("content"))
        elif re.fullmatch(r"h[1-6]", tag) and not self.in_head:
            self._hbuf = []

    handle_startendtag = handle_starttag

    def handle_endtag(self, tag):
        if tag == "head":
            self.in_head = False
        elif tag == "title" and self.in_title:
            self.in_title = False
            self.titles.append("".join(self._buf))
        elif re.fullmatch(r"h[1-6]", tag) and self._hbuf is not None:
            self.headings.append("".join(self._hbuf).strip())
            self._hbuf = None

    def handle_data(self, data):
        if self.in_title:
            self._buf.append(data)
        if self._hbuf is not None:
            self._hbuf.append(data)


def parse(text):
    p = HeadParser()
    p.feed(text)
    p.close()
    return p


def assert_html_404(r):
    assert r.status == 404, (r.status, r.body[:300])
    assert mime(r) == "text/html"
    assert is_html_document(r.text)
    assert "404" in r.text


def title_of(r):
    titles = parse(r.text).titles
    assert len(titles) == 1, titles
    return titles[0].strip()


def find_bundled_templates():
    """Locate a bundled templates directory shipped with the program, if any."""
    skip = {".venv", "tests", "__pycache__", ".pytest_cache", ".git", ".claude"}
    for p in sorted(ROOT.rglob("templates")):
        rel = p.relative_to(ROOT)
        if any(part in skip for part in rel.parts):
            continue
        if p.is_dir():
            return p
    return None


ABOUT_MD = (
    "# Debug About Page\n\n"
    "This is the debug about paragraph with **bold** text.\n\n"
    "## Second section\n\n"
    "More text here.\n"
)

FORMATTING_MD = (
    "# Debug Formatting Guide\n\n"
    "Use *emphasis* and `code` in your notes.\n"
)


def make_debug_tree(base):
    templates = find_bundled_templates()
    if templates is not None:
        shutil.copytree(templates, base / "templates")
    else:
        (base / "templates").mkdir()
    (base / "docs" / "help").mkdir(parents=True)
    (base / "docs" / "about.md").write_text(ABOUT_MD, encoding="utf-8")
    (base / "docs" / "help" / "formatting.md").write_text(FORMATTING_MD, encoding="utf-8")
    static = base / "static"
    (static / "sub").mkdir(parents=True)
    (static / "style.css").write_text("body { color: #123456; } /* DEBUGCSS */\n", encoding="utf-8")
    (static / "favicon.ico").write_bytes(FAVICON_BYTES)
    (static / "app.js").write_text("console.log('DEBUGJS');\n", encoding="utf-8")
    (static / "pic.png").write_bytes(PNG_BYTES)
    (static / "sub" / "inner.css").write_text("p{}\n", encoding="utf-8")


@pytest.fixture
def debug_server():
    tmp = Path(tempfile.mkdtemp(prefix="textdrop-debug-"))
    make_debug_tree(tmp)
    port = free_port()
    proc = launch(["--host", HOST, "--port", str(port), "--debug"], port_for_wait=port, cwd=tmp)
    s = Server(port, proc)
    s.base = tmp
    try:
        yield s
    finally:
        stop(proc)
        shutil.rmtree(tmp, ignore_errors=True)


@pytest.fixture
def nondebug_server_in_decoy_cwd():
    tmp = Path(tempfile.mkdtemp(prefix="textdrop-decoy-"))
    make_debug_tree(tmp)
    port = free_port()
    proc = launch(["--host", HOST, "--port", str(port)], port_for_wait=port, cwd=tmp)
    s = Server(port, proc)
    try:
        yield s
    finally:
        stop(proc)
        shutil.rmtree(tmp, ignore_errors=True)


# ---------------------------------------------------------------- robots.txt

def test_robots_txt_exact_content(server):
    r = server.get("/robots.txt")
    assert r.status == 200
    assert mime(r) == "text/plain"
    assert r.text.replace("\r\n", "\n").rstrip("\n") == ROBOTS


def test_robots_txt_identical_across_requests(server):
    bodies = {server.get("/robots.txt").body for _ in range(3)}
    assert len(bodies) == 1


# ---------------------------------------------------------------- docs (bundled)

@pytest.mark.parametrize("route", ["/about", "/help/formatting"])
def test_doc_pages_served_as_html(server, route):
    r = server.get(route)
    assert r.status == 200, r.body[:300]
    assert mime(r) == "text/html"
    assert is_html_document(r.text)


@pytest.mark.parametrize("route", ["/about", "/help/formatting"])
def test_doc_pages_title_from_first_heading_and_og_tags(server, route):
    r = server.get(route)
    assert r.status == 200
    p = parse(r.text)
    assert len(p.titles) == 1
    title = p.titles[0].strip()
    assert title
    assert p.headings, "doc page should contain rendered headings"
    assert title == p.headings[0]
    assert p.og.get("og:title") == [title]
    desc = p.og.get("og:description")
    assert desc and len(desc) == 1 and desc[0].strip()


@pytest.mark.parametrize("route", ["/about.md", "/help/formatting.md", "/help", "/help/"])
def test_doc_related_unregistered_paths_404(server, route):
    assert_html_404(server.get(route))


# ---------------------------------------------------------------- static (bundled)

def test_static_style_css(server):
    r = server.get("/static/style.css")
    assert r.status == 200
    assert mime(r) == "text/css"
    assert len(r.body) > 0


def test_favicon_served_directly(server):
    r = server.get("/favicon.ico")
    assert r.status == 200
    assert r.header("Location") is None
    assert mime(r) == "image/x-icon"
    assert len(r.body) > 0


@pytest.mark.parametrize("path", ["/static/does-not-exist.css", "/static/", "/static"])
def test_static_missing_or_bare_is_html_404(server, path):
    assert_html_404(server.get(path))


def test_404_pages_share_same_template(server):
    pages = [
        server.get("/n/zzzzzzzzzzzz"),
        server.get("/static/nope.css"),
        server.get("/static/"),
        server.get("/no/such/route"),
    ]
    for r in pages:
        assert_html_404(r)
    titles = {title_of(r) for r in pages}
    assert len(titles) == 1, titles


def test_bundled_mode_ignores_cwd_files(nondebug_server_in_decoy_cwd):
    s = nondebug_server_in_decoy_cwd
    css = s.get("/static/style.css")
    assert css.status == 200
    assert b"DEBUGCSS" not in css.body
    about = s.get("/about")
    assert about.status == 200
    assert "Debug About Page" not in about.text
    assert s.get("/static/app.js").status == 404


# ---------------------------------------------------------------- debug mode

def test_debug_serves_docs_from_filesystem(debug_server):
    r = debug_server.get("/about")
    assert r.status == 200
    p = parse(r.text)
    assert [t.strip() for t in p.titles] == ["Debug About Page"]
    assert p.og.get("og:title") == ["Debug About Page"]
    desc = p.og.get("og:description")
    assert desc and "debug about paragraph" in desc[0]
    assert "<strong>bold</strong>" in r.text

    r2 = debug_server.get("/help/formatting")
    assert r2.status == 200
    assert title_of(r2) == "Debug Formatting Guide"
    assert "<em>emphasis</em>" in r2.text


def test_debug_serves_static_from_filesystem(debug_server):
    r = debug_server.get("/static/style.css")
    assert r.status == 200
    assert mime(r) == "text/css"
    assert b"DEBUGCSS" in r.body


@pytest.mark.parametrize(
    "path,ctype,attr",
    [
        ("/static/app.js", "application/javascript", None),
        ("/static/pic.png", "image/png", PNG_BYTES),
        ("/static/favicon.ico", "image/x-icon", FAVICON_BYTES),
    ],
)
def test_debug_static_mime_types(debug_server, path, ctype, attr):
    r = debug_server.get(path)
    assert r.status == 200
    assert mime(r) == ctype
    if attr is not None:
        assert r.body == attr


def test_debug_favicon_is_static_file(debug_server):
    r = debug_server.get("/favicon.ico")
    assert r.status == 200
    assert mime(r) == "image/x-icon"
    assert r.body == FAVICON_BYTES


def test_debug_static_directory_path_is_404(debug_server):
    assert_html_404(debug_server.get("/static/sub"))
    assert_html_404(debug_server.get("/static/sub/"))


def test_debug_static_modification_reflected(debug_server):
    f = debug_server.base / "static" / "style.css"
    f.write_text("body{} /* CHANGED-ONE */\n", encoding="utf-8")
    assert b"CHANGED-ONE" in debug_server.get("/static/style.css").body
    f.write_text("body{} /* CHANGED-TWO */\n", encoding="utf-8")
    r = debug_server.get("/static/style.css")
    assert b"CHANGED-TWO" in r.body
    assert b"CHANGED-ONE" not in r.body


def test_debug_doc_modification_reflected(debug_server):
    f = debug_server.base / "docs" / "about.md"
    assert title_of(debug_server.get("/about")) == "Debug About Page"
    f.write_text("# Edited Heading\n\nEdited paragraph.\n", encoding="utf-8")
    r = debug_server.get("/about")
    assert r.status == 200
    assert title_of(r) == "Edited Heading"
    assert parse(r.text).og.get("og:description") == ["Edited paragraph."]


def test_debug_deleted_static_is_404_without_fallback(debug_server):
    assert debug_server.get("/static/style.css").status == 200
    (debug_server.base / "static" / "style.css").unlink()
    assert_html_404(debug_server.get("/static/style.css"))


def test_debug_deleted_favicon_is_404(debug_server):
    (debug_server.base / "static" / "favicon.ico").unlink()
    assert_html_404(debug_server.get("/favicon.ico"))


def test_debug_deleted_doc_is_404_without_fallback(debug_server):
    assert debug_server.get("/help/formatting").status == 200
    (debug_server.base / "docs" / "help" / "formatting.md").unlink()
    assert_html_404(debug_server.get("/help/formatting"))


def test_debug_new_doc_after_startup_not_registered(debug_server):
    (debug_server.base / "docs" / "newpage.md").write_text("# New\n\nHello.\n", encoding="utf-8")
    assert_html_404(debug_server.get("/newpage"))


def test_debug_robots_unchanged(debug_server):
    r = debug_server.get("/robots.txt")
    assert r.status == 200
    assert r.text.replace("\r\n", "\n").rstrip("\n") == ROBOTS


def test_debug_notes_still_work(debug_server):
    r = debug_server.submit({"content": "# Hi\n\nThere.", "mode": "markdown"})
    assert r.status == 302
    loc = r.header("Location")
    v = debug_server.get(loc)
    assert v.status == 200
    assert title_of(v) == "Hi"
