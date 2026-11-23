"""QA round 2: debug mode template reload without restart.

In debug mode, page layout templates are read from ./templates/ and changes on
disk must be reflected in subsequent responses without restarting the service.
QA observed that an edited template's content never shows up in responses
(a marker search returned None).  A developer editing a template in debug mode
will typically drop in arbitrary HTML, which must be visible in the next
response, while the page content (docs, editor, status pages) keeps being served.
"""

import re
import shutil
import tempfile
from pathlib import Path

import pytest

from conftest import HOST, Server, free_port, launch, stop

TEMPLATE_NAMES = ("page.html", "base.html", "layout.html", "index.html")
FAVICON_BYTES = b"\x00\x00\x01\x00\x01\x00\x01\x01\x00\x00\x01\x00\x20\x00" + b"\x00" * 40


def template(marker):
    return (
        "<!doctype html><html><head><title>Debug</title></head>"
        f"<body><div id=\"tpl\">{marker}</div></body></html>"
    )


def write_templates(base, marker):
    for name in TEMPLATE_NAMES:
        (base / "templates" / name).write_text(template(marker), encoding="utf-8")


@pytest.fixture
def debug_tpl_server():
    tmp = Path(tempfile.mkdtemp(prefix="textdrop-tpl-reload-"))
    (tmp / "templates").mkdir()
    write_templates(tmp, "TPLMARK-ALPHA")
    (tmp / "docs" / "help").mkdir(parents=True)
    (tmp / "docs" / "about.md").write_text(
        "# Reload About\n\nReload about paragraph.\n", encoding="utf-8"
    )
    (tmp / "docs" / "help" / "formatting.md").write_text(
        "# Reload Formatting\n\nUse *emphasis*.\n", encoding="utf-8"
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


@pytest.mark.parametrize("path", ["/", "/about"])
def test_debug_template_change_reflected_without_restart(debug_tpl_server, path):
    s = debug_tpl_server
    r1 = s.get(path)
    assert r1.status == 200
    assert re.search(r"TPLMARK-ALPHA", r1.text) is not None

    write_templates(s.base, "TPLMARK-BRAVO")
    r2 = s.get(path)
    assert r2.status == 200
    assert re.search(r"TPLMARK-BRAVO", r2.text) is not None
    assert "TPLMARK-ALPHA" not in r2.text


def test_debug_template_edit_keeps_doc_content(debug_tpl_server):
    s = debug_tpl_server
    write_templates(s.base, "TPLMARK-CHARLIE")
    r = s.get("/about")
    assert r.status == 200
    assert "TPLMARK-CHARLIE" in r.text
    assert "Reload about paragraph." in r.text


def test_debug_template_edit_applies_to_404_page(debug_tpl_server):
    s = debug_tpl_server
    write_templates(s.base, "TPLMARK-DELTA")
    r = s.get("/no/such/route")
    assert r.status == 404
    assert "TPLMARK-DELTA" in r.text
