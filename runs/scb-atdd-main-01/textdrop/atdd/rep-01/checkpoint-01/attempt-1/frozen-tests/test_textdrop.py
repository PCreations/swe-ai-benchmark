import json
import re
from urllib.parse import urlencode

import pytest

from conftest import free_port

NOTE_LOCATION = re.compile(r"^/n/([a-zA-Z0-9]{4,12})$")


def submit(server, content, mode=None):
    fields = {"content": content}
    if mode is not None:
        fields["mode"] = mode
    return server.post_form("/submit", urlencode(fields))


def create_note(server, content):
    status, headers, _ = submit(server, content)
    assert status == 302
    location = headers.get("location", "")
    m = NOTE_LOCATION.match(location)
    assert m, f"unexpected Location header: {location!r}"
    return m.group(1)


def assert_html_document(headers, body):
    assert headers.get("content-type", "").lower().startswith("text/html")
    text = body.decode("utf-8").lower()
    assert "<!doctype html" in text
    assert "<html" in text
    assert "<head" in text
    assert "<body" in text
    assert "</html>" in text


# ---------------------------------------------------------------- health


def test_health_returns_active_json(server):
    status, headers, body = server.get("/health")
    assert status == 200
    assert headers.get("content-type", "").lower().startswith("application/json")
    data = json.loads(body.decode("utf-8"))
    assert isinstance(data, dict)
    assert data["status"] == "active"


# ---------------------------------------------------------------- editor


@pytest.mark.parametrize("path", ["/", "/submit"])
def test_editor_serves_form(server, path):
    status, headers, body = server.get(path)
    assert status == 200
    assert_html_document(headers, body)
    text = body.decode("utf-8").lower()
    assert "<form" in text
    form_tag = re.search(r"<form[^>]*>", text).group(0)
    assert re.search(r"action\s*=\s*[\"']?/submit", form_tag)
    assert re.search(r"method\s*=\s*[\"']?post", form_tag)
    enctype = re.search(r"enctype\s*=\s*[\"']?([^\"'\s>]+)", form_tag)
    if enctype:
        assert enctype.group(1) == "application/x-www-form-urlencoded"
    assert re.search(r"name\s*=\s*[\"']?content", text)


# ---------------------------------------------------------------- submit


def test_submit_redirects_to_note(server):
    status, headers, _ = server.post_form("/submit", "content=Hello%2C+world!")
    assert status == 302
    assert NOTE_LOCATION.match(headers.get("location", ""))


def test_submit_with_empty_mode_accepted(server):
    status, headers, _ = server.post_form("/submit", "content=abc&mode=")
    assert status == 302
    assert NOTE_LOCATION.match(headers.get("location", ""))


def test_submitted_note_roundtrip(server):
    note_id = create_note(server, "Hello, world!")
    status, headers, body = server.get(f"/n/{note_id}")
    assert status == 200
    assert_html_document(headers, body)
    assert "Hello, world!" in body.decode("utf-8")

    status, headers, body = server.get(f"/n/{note_id}/text")
    assert status == 200
    assert headers.get("content-type", "").lower().replace(" ", "") == "text/plain;charset=utf-8"
    assert body == b"Hello, world!"


def test_note_ids_are_unique(server):
    ids = {create_note(server, f"note number {i}") for i in range(20)}
    assert len(ids) == 20


def test_identical_content_gets_distinct_ids(server):
    a = create_note(server, "same content")
    b = create_note(server, "same content")
    assert a != b
    assert server.get(f"/n/{a}/text")[2] == b"same content"
    assert server.get(f"/n/{b}/text")[2] == b"same content"


def test_distinct_notes_keep_own_content(server):
    a = create_note(server, "alpha")
    b = create_note(server, "beta")
    assert server.get(f"/n/{a}/text")[2] == b"alpha"
    assert server.get(f"/n/{b}/text")[2] == b"beta"


@pytest.mark.parametrize(
    "body",
    ["content=", "content=+++", "content=%0A%09%0D%0A++", "", "mode="],
    ids=["empty", "spaces", "mixed-whitespace", "missing-body", "missing-content"],
)
def test_submit_rejects_blank_content(server, body):
    status, headers, resp_body = server.post_form("/submit", body)
    assert status == 400
    assert "location" not in headers
    assert_html_document(headers, resp_body)


@pytest.mark.parametrize("mode", ["markdown", "code", "plain", " x"])
def test_submit_rejects_nonempty_mode(server, mode):
    status, headers, resp_body = submit(server, "valid content", mode=mode)
    assert status == 400
    assert "location" not in headers
    assert_html_document(headers, resp_body)


# ---------------------------------------------------------------- view


def test_view_escapes_html(server):
    note_id = create_note(server, '<div>"a & b"</div>')
    status, headers, body = server.get(f"/n/{note_id}")
    assert status == 200
    assert_html_document(headers, body)
    text = body.decode("utf-8")
    assert (
        "<pre><code>&lt;div&gt;&quot;a &amp; b&quot;&lt;/div&gt;</code></pre>" in text
    )
    assert '<div>"a & b"</div>' not in text


def test_view_wraps_in_pre_code(server):
    note_id = create_note(server, "line one\nline two")
    _, _, body = server.get(f"/n/{note_id}")
    text = body.decode("utf-8")
    m = re.search(r"<pre><code>(.*?)</code></pre>", text, re.S)
    assert m
    assert m.group(1).replace("\r\n", "\n") == "line one\nline two"


def test_view_escapes_script_tag(server):
    note_id = create_note(server, "<script>alert(1)</script>")
    _, _, body = server.get(f"/n/{note_id}")
    text = body.decode("utf-8")
    assert "<script>alert(1)</script>" not in text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in text


# ---------------------------------------------------------------- raw text


def test_raw_text_is_exact_source(server):
    source = '<div>"a & b"</div>\n  indented\ttab\n\ntrailing  \nünïcødé ✓ 日本語'
    note_id = create_note(server, source)
    status, headers, body = server.get(f"/n/{note_id}/text")
    assert status == 200
    assert headers.get("content-type", "").lower().replace(" ", "") == "text/plain;charset=utf-8"
    assert body.decode("utf-8") == source


def test_raw_text_preserves_leading_and_trailing_whitespace(server):
    source = "   padded content   \n"
    note_id = create_note(server, source)
    _, _, body = server.get(f"/n/{note_id}/text")
    assert body.decode("utf-8") == source


def test_raw_text_preserves_crlf(server):
    source = "a\r\nb\r\n"
    note_id = create_note(server, source)
    _, _, body = server.get(f"/n/{note_id}/text")
    assert body == source.encode("utf-8")


def test_unicode_in_view(server):
    note_id = create_note(server, "héllo ✓ 日本語")
    _, _, body = server.get(f"/n/{note_id}")
    assert "héllo ✓ 日本語" in body.decode("utf-8")


# ---------------------------------------------------------------- 404s


@pytest.mark.parametrize("path", ["/n/zzzzNOPE99", "/n/zzzzNOPE99/text"])
def test_missing_note_returns_404_html(server, path):
    status, headers, body = server.get(path)
    assert status == 404
    assert_html_document(headers, body)


@pytest.mark.parametrize(
    "path", ["/nope", "/n", "/n/", "/health/extra", "/some/deep/path", "/n/abcd/text/more"]
)
def test_unregistered_route_returns_404_html(server, path):
    status, headers, body = server.get(path)
    assert status == 404
    assert_html_document(headers, body)


# ---------------------------------------------------------------- config


def test_env_port(make_server):
    port = free_port()
    srv = make_server(env={"TEXTDROP_PORT": str(port)}, probe_port=port)
    status, _, body = srv.get("/health")
    assert status == 200
    assert json.loads(body)["status"] == "active"


def test_env_host_and_port(make_server):
    port = free_port()
    srv = make_server(
        env={"TEXTDROP_HOST": "127.0.0.1", "TEXTDROP_PORT": str(port)}, probe_port=port
    )
    assert srv.get("/health")[0] == 200


def test_cli_port_overrides_env(make_server):
    cli_port = free_port()
    env_port = free_port()
    while env_port == cli_port:
        env_port = free_port()
    srv = make_server(
        args=["--port", str(cli_port)],
        env={"TEXTDROP_PORT": str(env_port)},
        probe_port=cli_port,
    )
    assert srv.get("/health")[0] == 200


def test_cli_host_overrides_env(make_server):
    port = free_port()
    srv = make_server(
        args=["--host", "127.0.0.1", "--port", str(port)],
        env={"TEXTDROP_HOST": "203.0.113.1"},
        probe_port=port,
    )
    assert srv.get("/health")[0] == 200


def test_default_host_binds_all_interfaces(make_server):
    port = free_port()
    srv = make_server(args=["--port", str(port)], probe_port=port)
    assert srv.get("/health")[0] == 200
