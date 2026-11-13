import json
import re
from urllib.parse import urlencode

import pytest

from conftest import free_port, port_in_use

NOTE_PATH_RE = re.compile(r"^/n/([a-zA-Z0-9]{4,12})$")


def text(body):
    return body.decode("utf-8")


def assert_html_document(headers, body):
    assert headers.get("content-type", "").lower().startswith("text/html")
    doc = text(body).lower()
    assert "<!doctype html" in doc
    assert "<html" in doc and "</html>" in doc
    assert "<head" in doc and "</head>" in doc
    assert "<body" in doc and "</body>" in doc


def submit(server, content, **extra):
    fields = {"content": content}
    fields.update(extra)
    return server.post_form("/submit", urlencode(fields))


def create_note(server, content):
    status, headers, _ = submit(server, content)
    assert status == 302
    m = NOTE_PATH_RE.match(headers.get("location", ""))
    assert m, headers.get("location")
    return m.group(1)


# ---------- health ----------

def test_health(server):
    status, headers, body = server.get("/health")
    assert status == 200
    assert headers.get("content-type", "").lower().startswith("application/json")
    data = json.loads(text(body))
    assert isinstance(data, dict)
    assert data["status"] == "active"


# ---------- editor ----------

@pytest.mark.parametrize("path", ["/", "/submit"])
def test_editor_page(server, path):
    status, headers, body = server.get(path)
    assert status == 200
    assert_html_document(headers, body)
    doc = text(body).lower()
    assert "<form" in doc
    assert re.search(r"""action\s*=\s*["']?/submit["'\s>]""", doc)
    assert re.search(r"""method\s*=\s*["']?post""", doc)
    assert re.search(r"""name\s*=\s*["']?content["'\s>]""", doc)


# ---------- submit ----------

def test_submit_redirects_to_note(server):
    status, headers, _ = server.post_form("/submit", "content=Hello%2C+world!")
    assert status == 302
    assert NOTE_PATH_RE.match(headers.get("location", ""))


def test_submit_with_empty_mode_accepted(server):
    status, headers, _ = submit(server, "abc", mode="")
    assert status == 302
    assert NOTE_PATH_RE.match(headers.get("location", ""))


def test_submitted_note_view_and_raw(server):
    note_id = create_note(server, "Hello, world!")
    status, headers, body = server.get(f"/n/{note_id}")
    assert status == 200
    assert_html_document(headers, body)
    assert "<pre><code>Hello, world!</code></pre>" in text(body)

    status, headers, body = server.get(f"/n/{note_id}/text")
    assert status == 200
    assert headers.get("content-type", "").lower().replace(" ", "") == "text/plain;charset=utf-8"
    assert text(body) == "Hello, world!"


def test_note_view_escapes_html(server):
    src = '<div>"a & b"</div>'
    note_id = create_note(server, src)
    status, headers, body = server.get(f"/n/{note_id}")
    assert status == 200
    assert_html_document(headers, body)
    page = text(body)
    assert "<pre><code>&lt;div&gt;&quot;a &amp; b&quot;&lt;/div&gt;</code></pre>" in page
    assert "<div>\"a & b\"</div>" not in page

    status, _, body = server.get(f"/n/{note_id}/text")
    assert status == 200
    assert text(body) == src


def test_raw_text_preserves_exact_source(server):
    src = "  leading spaces\nline two\twith tab\n\nünïcødé ✓ 日本語\n<b>&amp;</b>  \n"
    note_id = create_note(server, src)
    status, headers, body = server.get(f"/n/{note_id}/text")
    assert status == 200
    assert headers.get("content-type", "").lower().replace(" ", "") == "text/plain;charset=utf-8"
    assert body == src.encode("utf-8")


def test_raw_text_preserves_crlf(server):
    src = "first\r\nsecond\r\n"
    note_id = create_note(server, src)
    status, _, body = server.get(f"/n/{note_id}/text")
    assert status == 200
    assert body == src.encode("utf-8")


def test_note_ids_unique_for_identical_content(server):
    ids = {create_note(server, "same content") for _ in range(5)}
    assert len(ids) == 5


def test_multiple_notes_keep_their_own_content(server):
    a = create_note(server, "note A")
    b = create_note(server, "note B")
    assert server.get(f"/n/{a}/text")[2] == b"note A"
    assert server.get(f"/n/{b}/text")[2] == b"note B"


@pytest.mark.parametrize("content", ["", "   ", "\n\t \r\n"])
def test_submit_blank_content_rejected(server, content):
    status, headers, body = submit(server, content)
    assert status == 400
    assert_html_document(headers, body)


def test_submit_missing_content_rejected(server):
    status, headers, body = server.post_form("/submit", "")
    assert status == 400
    assert_html_document(headers, body)


@pytest.mark.parametrize("mode", ["markdown", "code", "plain", "x"])
def test_submit_nonempty_mode_rejected(server, mode):
    status, headers, body = submit(server, "some text", mode=mode)
    assert status == 400
    assert_html_document(headers, body)


def test_rejected_submission_not_stored(server):
    status, headers, _ = submit(server, "secret", mode="markdown")
    assert status == 400
    assert "location" not in headers or not NOTE_PATH_RE.match(headers["location"])


# ---------- 404s ----------

def test_unknown_note_view_404(server):
    status, headers, body = server.get("/n/zzzzNOPE99")
    assert status == 404
    assert_html_document(headers, body)


def test_unknown_note_text_404(server):
    status, headers, body = server.get("/n/zzzzNOPE99/text")
    assert status == 404
    assert_html_document(headers, body)


@pytest.mark.parametrize("path", ["/nope", "/n", "/n/", "/health/extra", "/static/x.css", "/n/abcd/text/more"])
def test_unregistered_routes_404(server, path):
    status, headers, body = server.get(path)
    assert status == 404
    assert_html_document(headers, body)


# ---------- configuration ----------

def test_port_from_env(launch):
    port = free_port()
    s = launch(["--host", "127.0.0.1"], env={"TEXTDROP_PORT": str(port)}, connect_port=port)
    status, _, body = s.get("/health")
    assert status == 200
    assert json.loads(text(body))["status"] == "active"


def test_host_from_env(launch):
    port = free_port()
    s = launch(["--port", str(port)], env={"TEXTDROP_HOST": "127.0.0.1"}, connect_port=port)
    assert s.get("/health")[0] == 200


def test_cli_port_overrides_env(launch):
    cli_port = free_port()
    env_port = free_port()
    s = launch(
        ["--host", "127.0.0.1", "--port", str(cli_port)],
        env={"TEXTDROP_PORT": str(env_port)},
        connect_port=cli_port,
    )
    assert s.get("/health")[0] == 200
    assert not port_in_use(env_port)


def test_default_port_8080(launch):
    if port_in_use(8080):
        pytest.skip("port 8080 already in use on this machine")
    s = launch(["--host", "127.0.0.1"], connect_port=8080)
    assert s.get("/health")[0] == 200
