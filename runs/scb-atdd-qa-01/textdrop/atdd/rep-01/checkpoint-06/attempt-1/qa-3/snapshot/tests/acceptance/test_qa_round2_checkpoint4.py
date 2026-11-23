"""QA round 2 (checkpoint 4): debug mode template reload without restart.

In --debug mode the page layout templates are read from ./templates/ and
"changes to files on disk are reflected in subsequent responses without
restarting the service". QA overwrites the ./templates/ files with minimal
stand-in templates carrying a marker, then rewrites them with a new marker,
and looks for the marker in the next response: it found nothing
("assert None is not None"), i.e. the on-disk template text never reached the
response.

These tests use the same placeholder-free stand-in templates as QA round 1
(where the document content must still be served), and check that the template
text itself is reflected, and that editing it changes the next response.
"""
import re

import pytest

from conftest import free_port
from test_static_docs_robots import _populate_debug_fs, assert_html_404

TEMPLATE_NAMES = ("page.html", "base.html", "layout.html", "index.html", "doc.html")
MARKER_RE = re.compile(r"debug-template-v(\d+)")


def _template(version):
    return (
        "<!doctype html><html><head><title>Debug</title></head>"
        f"<body>debug-template-v{version}</body></html>"
    )


def _write_templates(base, version):
    tdir = base / "templates"
    tdir.mkdir(exist_ok=True)
    for p in tdir.rglob("*"):
        if p.is_file():
            p.write_text(_template(version), encoding="utf-8")
    for name in TEMPLATE_NAMES:
        (tdir / name).write_text(_template(version), encoding="utf-8")


@pytest.fixture
def marker_template_debug_server(tmp_path, make_server):
    _populate_debug_fs(tmp_path)
    _write_templates(tmp_path, 1)
    port = free_port()
    srv = make_server(port, args=["--host", "127.0.0.1", "--port", str(port), "--debug"])
    srv.base = tmp_path
    return srv


def _marker(text):
    m = MARKER_RE.search(text)
    assert m is not None, text[:500]
    return m.group(1)


def test_debug_template_text_used_for_doc_page(marker_template_debug_server):
    r = marker_template_debug_server.get("/about")
    assert r.status == 200
    assert _marker(r.text) == "1"
    # Document content still reaches the response (QA round 1).
    assert "Debug About" in r.text


@pytest.mark.parametrize("path", ["/about", "/help/formatting", "/"])
def test_debug_template_reload_without_restart(marker_template_debug_server, path):
    srv = marker_template_debug_server
    first = srv.get(path)
    assert first.status == 200
    assert _marker(first.text) == "1"
    _write_templates(srv.base, 2)
    second = srv.get(path)
    assert second.status == 200
    assert _marker(second.text) == "2"
    assert "debug-template-v1" not in second.text


def test_debug_template_reload_applies_to_404_page(marker_template_debug_server):
    srv = marker_template_debug_server
    _write_templates(srv.base, 3)
    r = srv.get("/no-such-route-here")
    assert_html_404(r)
    assert _marker(r.text) == "3"
