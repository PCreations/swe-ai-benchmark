import json
import re
from urllib.parse import urlencode

import pytest

from conftest import free_port

NOTE_LOCATION_RE = re.compile(r"^/n/([a-zA-Z0-9]{4,12})$")


def is_html_document(text):
    lower = text.lower()
    return (
        "<!doctype html" in lower
        and "<html" in lower
        and "<head" in lower
        and "<body" in lower
        and "</html>" in lower
    )


def content_type(resp):
    return (resp.header("Content-Type") or "").lower()


def submit(server, content, mode=None):
    fields = {"content": content}
    if mode is not None:
        fields["mode"] = mode
    return server.post_form("/submit", urlencode(fields))


def submit_ok(server, content):
    r = submit(server, content)
    assert r.status == 302, r.body
    loc = r.header("Location")
    assert loc is not None
    m = NOTE_LOCATION_RE.match(loc)
    assert m, f"unexpected Location {loc!r}"
    return m.group(1)


# ---------- Editor ----------

@pytest.mark.parametrize("path", ["/", "/submit"])
def test_editor_serves_html_form(server, path):
    r = server.get(path)
    assert r.status == 200
    assert "text/html" in content_type(r)
    body = r.text
    lower = body.lower()
    assert is_html_document(body)
    assert "<form" in lower
    assert re.search(r"""action\s*=\s*["']?/submit""", lower)
    assert re.search(r"""method\s*=\s*["']?post""", lower)
    assert re.search(r"""name\s*=\s*["']?content""", lower)


# ---------- Submit ----------

def test_submit_redirects_to_note(server):
    r = server.post_form("/submit", "content=Hello%2C+world!")
    assert r.status == 302
    assert NOTE_LOCATION_RE.match(r.header("Location") or "")


def test_submit_and_retrieve_raw_text(server):
    note_id = submit_ok(server, "Hello, world!")
    r = server.get(f"/n/{note_id}/text")
    assert r.status == 200
    assert content_type(r).startswith("text/plain")
    assert "charset=utf-8" in content_type(r).replace(" ", "")
    assert r.text == "Hello, world!"


def test_note_view_is_full_html_page(server):
    note_id = submit_ok(server, "Hello, world!")
    r = server.get(f"/n/{note_id}")
    assert r.status == 200
    assert "text/html" in content_type(r)
    assert is_html_document(r.text)
    assert "<pre><code>Hello, world!</code></pre>" in r.text


def test_note_view_escapes_html(server):
    note_id = submit_ok(server, '<div>"a & b"</div>')
    r = server.get(f"/n/{note_id}")
    assert r.status == 200
    assert "<pre><code>&lt;div&gt;&quot;a &amp; b&quot;&lt;/div&gt;</code></pre>" in r.text
    assert '<div>"a & b"</div>' not in r.text


def test_raw_text_is_not_escaped(server):
    src = '<div>"a & b"</div>'
    note_id = submit_ok(server, src)
    r = server.get(f"/n/{note_id}/text")
    assert r.status == 200
    assert r.text == src


def test_raw_text_preserves_exact_source(server):
    src = "  leading spaces\n\ttabbed line\r\nunicode: héllo — 日本語 🎉\n\ntrailing  \n"
    note_id = submit_ok(server, src)
    r = server.get(f"/n/{note_id}/text")
    assert r.status == 200
    assert r.body == src.encode("utf-8")


def test_empty_mode_accepted(server):
    r = submit(server, "some text", mode="")
    assert r.status == 302
    assert NOTE_LOCATION_RE.match(r.header("Location") or "")


def test_each_submission_gets_unique_id(server):
    ids = [submit_ok(server, "same content") for _ in range(10)]
    assert len(set(ids)) == 10
    for i in ids:
        assert server.get(f"/n/{i}/text").text == "same content"


def test_distinct_notes_keep_their_own_content(server):
    a = submit_ok(server, "first note")
    b = submit_ok(server, "second note")
    assert a != b
    assert server.get(f"/n/{a}/text").text == "first note"
    assert server.get(f"/n/{b}/text").text == "second note"


@pytest.mark.parametrize("body", ["content=", "", "content=+++", "content=%0A%09%20%0D%0A"])
def test_empty_content_rejected(server, body):
    r = server.post_form("/submit", body)
    assert r.status == 400
    assert "text/html" in content_type(r)
    assert is_html_document(r.text)


@pytest.mark.parametrize("mode", ["markdown", "code", "x"])
def test_non_empty_mode_rejected(server, mode):
    r = submit(server, "valid content", mode=mode)
    assert r.status == 400
    assert "text/html" in content_type(r)
    assert is_html_document(r.text)


# ---------- Not found ----------

@pytest.mark.parametrize("suffix", ["", "/text"])
def test_unknown_note_404(server, suffix):
    r = server.get(f"/n/zzzzZZZZ9999{suffix}")
    assert r.status == 404
    assert "text/html" in content_type(r)
    assert is_html_document(r.text)


@pytest.mark.parametrize("path", ["/nope", "/n", "/n/", "/health/x", "/static/app.js"])
def test_unregistered_route_404_html(server, path):
    r = server.get(path)
    assert r.status == 404
    assert "text/html" in content_type(r)
    assert is_html_document(r.text)


# ---------- Health ----------

def test_health(server):
    r = server.get("/health")
    assert r.status == 200
    assert content_type(r).startswith("application/json")
    data = json.loads(r.text)
    assert isinstance(data, dict)
    assert data["status"] == "active"


# ---------- Configuration ----------

def test_port_from_env(make_server):
    port = free_port()
    srv = make_server(port, args=["--host", "127.0.0.1"], env={"TEXTDROP_PORT": str(port)})
    assert srv.get("/health").status == 200


def test_host_from_env(make_server):
    port = free_port()
    srv = make_server(port, args=["--port", str(port)], env={"TEXTDROP_HOST": "127.0.0.1"})
    assert srv.get("/health").status == 200


def test_cli_port_overrides_env(make_server):
    port = free_port()
    other = free_port()
    while other == port:
        other = free_port()
    srv = make_server(
        port,
        args=["--host", "127.0.0.1", "--port", str(port)],
        env={"TEXTDROP_PORT": str(other)},
    )
    assert srv.get("/health").status == 200


def test_default_host_all_interfaces(make_server):
    port = free_port()
    srv = make_server(port, args=["--port", str(port)])
    assert srv.get("/health").status == 200
