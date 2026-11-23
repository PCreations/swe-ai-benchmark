import json
import re

import pytest

from conftest import free_port

NOTE_LOCATION_RE = re.compile(r"^/n/([A-Za-z0-9]{4,12})$")


def is_html_document(text):
    low = text.lower()
    return (
        "<!doctype html" in low
        and "<html" in low
        and "<head" in low
        and "<body" in low
        and "</html>" in low
    )


def create_note(server, content):
    r = server.submit({"content": content})
    assert r.status == 302, r.body
    loc = r.header("Location")
    assert loc is not None
    m = NOTE_LOCATION_RE.match(loc)
    assert m, f"unexpected Location: {loc!r}"
    return m.group(1)


# ---------- Health ----------

def test_health_returns_active_json(server):
    r = server.get("/health")
    assert r.status == 200
    assert r.header("Content-Type").startswith("application/json")
    data = json.loads(r.text)
    assert isinstance(data, dict)
    assert data["status"] == "active"


# ---------- Editor ----------

@pytest.mark.parametrize("path", ["/", "/submit"])
def test_editor_page_has_form_posting_to_submit(server, path):
    r = server.get(path)
    assert r.status == 200
    assert r.header("Content-Type").startswith("text/html")
    body = r.text
    assert is_html_document(body)
    low = body.lower()
    assert "<form" in low
    form_tag = re.search(r"<form[^>]*>", body, re.IGNORECASE).group(0)
    assert re.search(r"""method\s*=\s*["']?post""", form_tag, re.IGNORECASE)
    assert re.search(r"""action\s*=\s*["']?/submit["'\s>]""", form_tag, re.IGNORECASE)
    # form-urlencoded is the default; reject an explicit multipart encoding
    assert "multipart/form-data" not in form_tag.lower()
    assert re.search(r"""name\s*=\s*["']?content""", body, re.IGNORECASE)


# ---------- Submit ----------

def test_submit_redirects_to_note_url(server):
    r = server.submit({"content": "Hello, world!"})
    assert r.status == 302
    assert NOTE_LOCATION_RE.match(r.header("Location"))


def test_submit_example_raw_body(server):
    r = server.submit_raw("content=Hello%2C+world!")
    assert r.status == 302
    m = NOTE_LOCATION_RE.match(r.header("Location"))
    assert m
    raw = server.get(f"/n/{m.group(1)}/text")
    assert raw.status == 200
    assert raw.body == b"Hello, world!"


def test_submit_with_empty_mode_is_accepted(server):
    r = server.submit({"content": "some text", "mode": ""})
    assert r.status == 302
    assert NOTE_LOCATION_RE.match(r.header("Location"))


def test_submissions_get_unique_ids(server):
    ids = {create_note(server, "same content") for _ in range(20)}
    assert len(ids) == 20


@pytest.mark.parametrize("content", ["", "   ", "\n\t  \r\n"])
def test_submit_blank_content_rejected(server, content):
    r = server.submit({"content": content})
    assert r.status == 400
    assert r.header("Content-Type").startswith("text/html")
    assert is_html_document(r.text)


def test_submit_missing_content_rejected(server):
    r = server.submit_raw("mode=")
    assert r.status == 400
    assert r.header("Content-Type").startswith("text/html")
    assert is_html_document(r.text)


@pytest.mark.parametrize("mode", ["plain", "code", " x", "Markdown", "markdown "])
def test_submit_nonempty_mode_rejected(server, mode):
    r = server.submit({"content": "valid text", "mode": mode})
    assert r.status == 400
    assert r.header("Content-Type").startswith("text/html")
    assert is_html_document(r.text)


# ---------- Note view ----------

def test_note_view_is_html_document_with_content(server):
    nid = create_note(server, "Hello, world!")
    r = server.get(f"/n/{nid}")
    assert r.status == 200
    assert r.header("Content-Type").startswith("text/html")
    assert is_html_document(r.text)
    assert "<pre><code>Hello, world!</code></pre>" in r.text


def test_note_view_escapes_html(server):
    nid = create_note(server, '<div>"a & b"</div>')
    r = server.get(f"/n/{nid}")
    assert r.status == 200
    assert (
        "<pre><code>&lt;div&gt;&quot;a &amp; b&quot;&lt;/div&gt;</code></pre>"
        in r.text
    )
    assert '<div>"a & b"</div>' not in r.text


def test_note_view_unknown_id_404(server):
    r = server.get("/n/zzzzNOPE9999")
    assert r.status == 404
    assert r.header("Content-Type").startswith("text/html")
    assert is_html_document(r.text)


# ---------- Raw text ----------

def test_raw_text_returns_exact_source(server):
    content = '<div>"a & b"</div>\nline two\n\ttabbed  ünïcødé ✓ \'q\''
    nid = create_note(server, content)
    r = server.get(f"/n/{nid}/text")
    assert r.status == 200
    ct = r.header("Content-Type").replace(" ", "").lower()
    assert ct == "text/plain;charset=utf-8"
    assert r.body.decode("utf-8") == content


def test_raw_text_preserves_surrounding_whitespace(server):
    content = "  leading and trailing  \n\n"
    nid = create_note(server, content)
    r = server.get(f"/n/{nid}/text")
    assert r.status == 200
    assert r.body.decode("utf-8") == content


def test_raw_text_unknown_id_404(server):
    r = server.get("/n/zzzzNOPE9999/text")
    assert r.status == 404
    assert r.header("Content-Type").startswith("text/html")
    assert is_html_document(r.text)


# ---------- Unregistered routes ----------

@pytest.mark.parametrize(
    "path", ["/does-not-exist", "/n", "/n/", "/healthz", "/a/b/c", "/n/abcd/text/extra"]
)
def test_unknown_routes_return_html_404(server, path):
    r = server.get(path)
    assert r.status == 404
    assert r.header("Content-Type").startswith("text/html")
    assert is_html_document(r.text)


# ---------- Configuration ----------

def test_env_port_is_used(launcher):
    port = free_port()
    s = launcher(
        env_extra={"TEXTDROP_PORT": str(port), "TEXTDROP_HOST": "127.0.0.1"},
        port_for_wait=port,
    )
    r = s.get("/health")
    assert r.status == 200
    assert json.loads(r.text)["status"] == "active"


def test_cli_port_overrides_env(launcher):
    cli_port = free_port()
    env_port = free_port()
    while env_port == cli_port:
        env_port = free_port()
    s = launcher(
        args=["--host", "127.0.0.1", "--port", str(cli_port)],
        env_extra={"TEXTDROP_PORT": str(env_port)},
        port_for_wait=cli_port,
    )
    r = s.get("/health")
    assert r.status == 200


def test_cli_host_overrides_env(launcher):
    port = free_port()
    s = launcher(
        args=["--host", "127.0.0.1", "--port", str(port)],
        env_extra={"TEXTDROP_HOST": "203.0.113.1"},
        port_for_wait=port,
    )
    r = s.get("/health")
    assert r.status == 200


def test_default_host_binds_all_interfaces(launcher):
    port = free_port()
    s = launcher(args=["--port", str(port)], port_for_wait=port)
    r = s.get("/health")
    assert r.status == 200
