"""Acceptance tests: documentation pages, static assets, robots.txt, debug mode."""

import shutil
import subprocess
import sys
from html.parser import HTMLParser

import pytest

from conftest import ROOT, SCRIPT, Server, free_port, wait_for_health

ROBOTS = (
    "User-agent: *\n"
    "Disallow: /n/\n"
    "Disallow: /submit\n"
    "Disallow: /render\n"
    "Disallow: /_health\n"
    "Disallow: /_ops/\n"
    "Allow: /\n"
)


# ---------------------------------------------------------------- helpers


class HeadParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_head = False
        self.in_title = False
        self.titles = []
        self._buf = []
        self.og = {}

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "head":
            self.in_head = True
        elif tag == "title" and self.in_head:
            self.in_title = True
            self._buf = []
        elif tag == "meta" and self.in_head:
            prop = a.get("property")
            if prop and prop.startswith("og:"):
                self.og.setdefault(prop, a.get("content"))

    handle_startendtag = handle_starttag

    def handle_endtag(self, tag):
        if tag == "head":
            self.in_head = False
        elif tag == "title" and self.in_title:
            self.in_title = False
            self.titles.append("".join(self._buf))

    def handle_data(self, data):
        if self.in_title:
            self._buf.append(data)


def head_info(text):
    p = HeadParser()
    p.feed(text)
    p.close()
    return p


def assert_html_404(status, headers, body):
    assert status == 404
    assert headers.get("content-type", "").lower().startswith("text/html")
    text = body.decode("utf-8").lower()
    assert text.lstrip().startswith("<!doctype html")
    assert "</html>" in text
    assert "<head" in text and "<body" in text
    assert "404" in text


def ctype(headers):
    return headers.get("content-type", "").split(";", 1)[0].strip().lower()


class CwdServer(Server):
    """Server started with a custom working directory."""

    def __init__(self, cwd, **kwargs):
        super().__init__(**kwargs)
        self.cwd = cwd

    def start(self):
        self.proc = subprocess.Popen(
            [sys.executable, str(SCRIPT), *self.args],
            cwd=str(self.cwd),
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            wait_for_health(self.host, self.port, self.proc)
        except Exception:
            self.stop()
            raise
        return self


ABOUT_MD = "# Debug About Page\n\nThis is the debug about paragraph.\n\nSecond paragraph.\n"
FORMATTING_MD = "# Debug Formatting Help\n\nUse *emphasis* and **strong** text.\n"
STYLE_CSS = "body { color: #123456; } /* debug-style-v1 */\n"
FAVICON = b"\x00\x00\x01\x00debug-favicon-bytes"
SCRIPT_JS = "console.log('debug-js');\n"
IMAGE_PNG = b"\x89PNG\r\n\x1a\ndebug-png"


def make_debug_tree(base):
    """Populate a working directory with docs/, static/ and templates/."""
    base.mkdir(parents=True, exist_ok=True)
    for name in ("static", "docs", "templates"):
        src = ROOT / name
        if src.is_dir():
            shutil.copytree(src, base / name)
        else:
            (base / name).mkdir()
    (base / "docs" / "help").mkdir(parents=True, exist_ok=True)
    (base / "docs" / "about.md").write_text(ABOUT_MD, encoding="utf-8")
    (base / "docs" / "help" / "formatting.md").write_text(FORMATTING_MD, encoding="utf-8")
    (base / "static" / "style.css").write_text(STYLE_CSS, encoding="utf-8")
    (base / "static" / "favicon.ico").write_bytes(FAVICON)
    (base / "static" / "app.js").write_text(SCRIPT_JS, encoding="utf-8")
    (base / "static" / "logo.png").write_bytes(IMAGE_PNG)
    return base


@pytest.fixture
def cwd_server():
    started = []

    def _make(cwd, debug):
        port = free_port()
        args = ["--host", "127.0.0.1", "--port", str(port)]
        if debug:
            args.append("--debug")
        srv = CwdServer(cwd, args=args, probe_port=port)
        started.append(srv)
        return srv.start()

    yield _make
    for s in started:
        s.stop()


@pytest.fixture
def debug_env(tmp_path, cwd_server):
    base = make_debug_tree(tmp_path / "work")
    srv = cwd_server(base, debug=True)
    return srv, base


# ---------------------------------------------------------------- docs (bundled)


@pytest.mark.parametrize("route", ["/about", "/help/formatting"])
def test_doc_page_served_as_html(server, route):
    status, headers, body = server.get(route)
    assert status == 200
    assert ctype(headers) == "text/html"
    text = body.decode("utf-8")
    assert text.lstrip().lower().startswith("<!doctype html")
    assert "</html>" in text.lower()


@pytest.mark.parametrize("route", ["/about", "/help/formatting"])
def test_doc_page_has_title_and_og_tags(server, route):
    status, _, body = server.get(route)
    assert status == 200
    info = head_info(body.decode("utf-8"))
    assert len(info.titles) == 1
    title = info.titles[0].strip()
    assert title
    assert info.og.get("og:title") is not None
    assert info.og["og:title"].strip() == title
    assert info.og.get("og:description") is not None
    assert info.og["og:description"].strip()


def test_doc_page_contains_rendered_heading(server):
    _, _, body = server.get("/about")
    info = head_info(body.decode("utf-8"))
    title = info.titles[0].strip()
    text = body.decode("utf-8")
    assert "<h1" in text
    assert title in text.split("</head>", 1)[1]


def test_doc_pages_are_stable(server):
    a = server.get("/help/formatting")
    b = server.get("/help/formatting")
    assert a[0] == b[0] == 200
    assert a[2] == b[2]


def test_doc_route_with_md_extension_not_served(server):
    status, headers, body = server.get("/about.md")
    assert_html_404(status, headers, body)


# ---------------------------------------------------------------- static (bundled)


def test_static_stylesheet(server):
    status, headers, body = server.get("/static/style.css")
    assert status == 200
    assert ctype(headers) == "text/css"
    assert len(body) > 0


def test_favicon_served_directly(server):
    status, headers, body = server.get("/favicon.ico")
    assert status == 200
    assert "location" not in headers
    assert ctype(headers) == "image/x-icon"
    assert len(body) > 0
    s2, h2, b2 = server.get("/static/favicon.ico")
    assert s2 == 200
    assert b2 == body


@pytest.mark.parametrize(
    "path",
    ["/static/does-not-exist.css", "/static/", "/static", "/static/nested/missing.js"],
)
def test_static_missing_is_html_404(server, path):
    status, headers, body = server.get(path)
    assert_html_404(status, headers, body)


@pytest.mark.parametrize(
    "path",
    ["/static/../textdrop.py", "/static/%2e%2e/textdrop.py", "/static/..%2ftextdrop.py"],
)
def test_static_path_traversal_rejected(server, path):
    status, headers, body = server.get(path)
    assert status == 404
    assert b"render_document" not in body


# ---------------------------------------------------------------- robots


def test_robots_txt(server):
    status, headers, body = server.get("/robots.txt")
    assert status == 200
    assert ctype(headers) == "text/plain"
    assert body.decode("utf-8") == ROBOTS
    _, _, body2 = server.get("/robots.txt")
    assert body2 == body


# ---------------------------------------------------------------- 404 consistency


@pytest.mark.parametrize(
    "path", ["/no/such/route", "/n/ZZZZZZZZ", "/static/missing.png", "/help", "/help/missing"]
)
def test_all_404s_are_html_status_pages(server, path):
    status, headers, body = server.get(path)
    assert_html_404(status, headers, body)


def test_404_pages_share_template(server):
    _, _, a = server.get("/no/such/route")
    _, _, b = server.get("/static/missing.png")
    ha = head_info(a.decode("utf-8"))
    hb = head_info(b.decode("utf-8"))
    assert ha.titles == hb.titles


# ---------------------------------------------------------------- bundled ignores cwd


def test_non_debug_ignores_cwd_files(tmp_path, cwd_server):
    base = make_debug_tree(tmp_path / "work")
    srv = cwd_server(base, debug=False)
    status, _, body = srv.get("/static/style.css")
    assert status == 200
    assert b"debug-style-v1" not in body
    status, _, body = srv.get("/about")
    assert status == 200
    assert b"Debug About Page" not in body
    (base / "static" / "style.css").unlink()
    status, _, _ = srv.get("/static/style.css")
    assert status == 200


# ---------------------------------------------------------------- debug mode


def test_debug_serves_filesystem_docs(debug_env):
    srv, _ = debug_env
    status, headers, body = srv.get("/about")
    assert status == 200
    assert ctype(headers) == "text/html"
    info = head_info(body.decode("utf-8"))
    assert [t.strip() for t in info.titles] == ["Debug About Page"]
    assert info.og["og:title"].strip() == "Debug About Page"
    assert info.og["og:description"].strip() == "This is the debug about paragraph."

    status, _, body = srv.get("/help/formatting")
    assert status == 200
    info = head_info(body.decode("utf-8"))
    assert [t.strip() for t in info.titles] == ["Debug Formatting Help"]
    assert "<strong>strong</strong>" in body.decode("utf-8")


def test_debug_serves_filesystem_static(debug_env):
    srv, _ = debug_env
    status, headers, body = srv.get("/static/style.css")
    assert status == 200
    assert ctype(headers) == "text/css"
    assert body == STYLE_CSS.encode("utf-8")

    status, headers, body = srv.get("/favicon.ico")
    assert status == 200
    assert ctype(headers) == "image/x-icon"
    assert body == FAVICON


def test_debug_static_mime_types(debug_env):
    srv, _ = debug_env
    status, headers, body = srv.get("/static/logo.png")
    assert status == 200
    assert ctype(headers) == "image/png"
    assert body == IMAGE_PNG
    status, headers, body = srv.get("/static/app.js")
    assert status == 200
    assert ctype(headers) in ("application/javascript", "text/javascript")
    assert body == SCRIPT_JS.encode("utf-8")


def test_debug_doc_modification_reflected(debug_env):
    srv, base = debug_env
    assert srv.get("/about")[0] == 200
    (base / "docs" / "about.md").write_text(
        "# Changed About Title\n\nChanged first paragraph.\n", encoding="utf-8"
    )
    status, _, body = srv.get("/about")
    assert status == 200
    info = head_info(body.decode("utf-8"))
    assert [t.strip() for t in info.titles] == ["Changed About Title"]
    assert info.og["og:description"].strip() == "Changed first paragraph."


def test_debug_static_modification_reflected(debug_env):
    srv, base = debug_env
    assert srv.get("/static/style.css")[2] == STYLE_CSS.encode("utf-8")
    (base / "static" / "style.css").write_text("/* debug-style-v2 */\n", encoding="utf-8")
    status, _, body = srv.get("/static/style.css")
    assert status == 200
    assert body == b"/* debug-style-v2 */\n"


def test_debug_deleted_static_is_404_without_fallback(debug_env):
    srv, base = debug_env
    assert srv.get("/static/style.css")[0] == 200
    (base / "static" / "style.css").unlink()
    status, headers, body = srv.get("/static/style.css")
    assert_html_404(status, headers, body)


def test_debug_deleted_favicon_is_404(debug_env):
    srv, base = debug_env
    assert srv.get("/favicon.ico")[0] == 200
    (base / "static" / "favicon.ico").unlink()
    status, headers, body = srv.get("/favicon.ico")
    assert_html_404(status, headers, body)


def test_debug_deleted_doc_is_404_without_fallback(debug_env):
    srv, base = debug_env
    assert srv.get("/help/formatting")[0] == 200
    (base / "docs" / "help" / "formatting.md").unlink()
    status, headers, body = srv.get("/help/formatting")
    assert_html_404(status, headers, body)
    # other doc still served
    assert srv.get("/about")[0] == 200


def test_debug_new_doc_after_startup_not_registered(debug_env):
    srv, base = debug_env
    (base / "docs" / "late.md").write_text("# Late\n\nLate paragraph.\n", encoding="utf-8")
    status, headers, body = srv.get("/late")
    assert_html_404(status, headers, body)


def test_debug_robots_and_notes_still_work(debug_env):
    srv, _ = debug_env
    status, _, body = srv.get("/robots.txt")
    assert status == 200
    assert body.decode("utf-8") == ROBOTS
    status, headers, _ = srv.post_form("/submit", "content=hello+debug")
    assert status == 302
    loc = headers["location"]
    status, _, body = srv.get(loc + "/text")
    assert status == 200
    assert body == b"hello debug"


def test_debug_missing_static_is_404(debug_env):
    srv, _ = debug_env
    status, headers, body = srv.get("/static/nope.css")
    assert_html_404(status, headers, body)
    status, headers, body = srv.get("/static/")
    assert_html_404(status, headers, body)
