"""QA round 1 (checkpoint 4): debug-mode docs must be reloaded from ./docs and
their rendered content must reach the response, even when the debug
./templates/ files are minimal stand-ins that do not use the bundled layout's
placeholders.

QA observed GET /about in --debug mode returning only the debug template text
('<!doctype html>...<body>debug-template</body></html>') without the document
content ('Debug About ...') read from ./docs/about.md.
"""
import pytest

from conftest import free_port
from test_static_docs_robots import (
    ABOUT_V1,
    ABOUT_V2,
    _populate_debug_fs,
    assert_html_404,
    ctype,
)

DUMMY_TEMPLATE = (
    "<!doctype html><html><head><title>Debug</title></head>"
    "<body>debug-template</body></html>"
)
TEMPLATE_NAMES = ("page.html", "base.html", "layout.html", "index.html", "doc.html")


def _overwrite_templates(base):
    tdir = base / "templates"
    tdir.mkdir(exist_ok=True)
    for p in tdir.rglob("*"):
        if p.is_file():
            p.write_text(DUMMY_TEMPLATE, encoding="utf-8")
    for name in TEMPLATE_NAMES:
        (tdir / name).write_text(DUMMY_TEMPLATE, encoding="utf-8")


@pytest.fixture
def dummy_template_debug_server(tmp_path, make_server):
    _populate_debug_fs(tmp_path)
    _overwrite_templates(tmp_path)
    port = free_port()
    srv = make_server(port, args=["--host", "127.0.0.1", "--port", str(port), "--debug"])
    srv.base = tmp_path
    return srv


def test_debug_doc_content_served_with_placeholderless_templates(dummy_template_debug_server):
    r = dummy_template_debug_server.get("/about")
    assert r.status == 200
    assert ctype(r) == "text/html"
    assert "Debug About" in r.text
    assert "First debug paragraph about things." in r.text
    f = dummy_template_debug_server.get("/help/formatting")
    assert f.status == 200
    assert "Debug Formatting Guide" in f.text


def test_debug_doc_reload_with_placeholderless_templates(dummy_template_debug_server):
    srv = dummy_template_debug_server
    assert "Debug About" in srv.get("/about").text
    (srv.base / "docs" / "about.md").write_text(ABOUT_V2, encoding="utf-8")
    r = srv.get("/about")
    assert r.status == 200
    assert "Changed About Title" in r.text
    assert "Debug About Title" not in r.text
    (srv.base / "docs" / "about.md").unlink()
    assert_html_404(srv.get("/about"))
