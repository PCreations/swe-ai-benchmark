"""Acceptance tests reproducing QA round 1 failures (static content / debug checkpoint)."""

import shutil
import tempfile
from pathlib import Path

import pytest

from conftest import HOST, Server, free_port, launch, stop

# A minimal placeholder-free template, as a developer might drop into ./templates/
# while working in debug mode.  Documentation content must still be served.
DUMMY_TEMPLATE = (
    "<!doctype html><html><head><title>Debug</title></head>"
    "<body>debug-template</body></html>"
)

FAVICON_BYTES = b"\x00\x00\x01\x00\x01\x00\x01\x01\x00\x00\x01\x00\x20\x00" + b"\x00" * 40


def _mime(r):
    return (r.header("Content-Type") or "").split(";")[0].strip().lower()


# ------------------------------------------------------------ 404 consistency

def test_404_body_identical_across_route_classes(server):
    pages = {
        "missing note": server.get("/n/zzzzzzzzzzzz"),
        "missing note text": server.get("/n/zzzzzzzzzzzz/text"),
        "missing static": server.get("/static/nope.css"),
        "bare static dir": server.get("/static/"),
        "bare static": server.get("/static"),
        "unmatched route": server.get("/no/such/route"),
    }
    for name, r in pages.items():
        assert r.status == 404, name
        assert _mime(r) == "text/html", name
        assert r.text.lstrip().lower().startswith("<!doctype html"), name
        assert "<title>404 Not Found - TextDrop</title>" in r.text, name
    reference = pages["unmatched route"].text
    for name, r in pages.items():
        assert r.text == reference, f"404 page for {name} differs from unmatched-route 404"


# ------------------------------------------------------------ debug docs reload

@pytest.fixture
def debug_dummy_template_server():
    tmp = Path(tempfile.mkdtemp(prefix="textdrop-debug-tpl-"))
    templates = tmp / "templates"
    templates.mkdir()
    for name in ("page.html", "base.html", "layout.html", "index.html"):
        (templates / name).write_text(DUMMY_TEMPLATE, encoding="utf-8")
    (tmp / "docs" / "help").mkdir(parents=True)
    (tmp / "docs" / "about.md").write_text(
        "# Debug About\n\nDebug about paragraph.\n", encoding="utf-8"
    )
    (tmp / "docs" / "help" / "formatting.md").write_text(
        "# Debug Formatting\n\nUse *emphasis*.\n", encoding="utf-8"
    )
    (tmp / "static").mkdir()
    (tmp / "static" / "style.css").write_text("body{}\n", encoding="utf-8")
    (tmp / "static" / "favicon.ico").write_bytes(FAVICON_BYTES)
    port = free_port()
    proc = launch(["--host", HOST, "--port", str(port), "--debug"], port_for_wait=port, cwd=tmp)
    s = Server(port, proc)
    s.base = tmp
    try:
        yield s
    finally:
        stop(proc)
        shutil.rmtree(tmp, ignore_errors=True)


def test_debug_docs_reload_from_filesystem_with_custom_templates(debug_dummy_template_server):
    s = debug_dummy_template_server
    r = s.get("/about")
    assert r.status == 200
    assert "Debug About" in r.text
    assert "Debug about paragraph." in r.text

    r2 = s.get("/help/formatting")
    assert r2.status == 200
    assert "Debug Formatting" in r2.text
    assert "<em>emphasis</em>" in r2.text

    (s.base / "docs" / "about.md").write_text(
        "# Reloaded About\n\nReloaded paragraph.\n", encoding="utf-8"
    )
    r3 = s.get("/about")
    assert r3.status == 200
    assert "Reloaded About" in r3.text
    assert "Reloaded paragraph." in r3.text
    assert "Debug about paragraph." not in r3.text
