import json
import re
from urllib.parse import urlencode

import pytest

NOTE_LOCATION = re.compile(r"^/n/([a-zA-Z0-9]{4,12})$")


def assert_html_document(headers, body):
    assert headers.get("content-type", "").lower().startswith("text/html")
    text = body.decode("utf-8").lower()
    assert "<!doctype html" in text
    assert "<html" in text
    assert "<body" in text
    assert "</html>" in text


def post_json(server, payload, content_type="application/json"):
    if isinstance(payload, (dict, list)):
        payload = json.dumps(payload)
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    return server.request(
        "POST", "/submit", body=payload, headers={"Content-Type": content_type}
    )


def post_form(server, content, mode=None):
    fields = {"content": content}
    if mode is not None:
        fields["mode"] = mode
    return server.post_form("/submit", urlencode(fields))


def note_id_from(status, headers):
    assert status == 302, f"expected 302, got {status}"
    m = NOTE_LOCATION.match(headers.get("location", ""))
    assert m, f"unexpected Location: {headers.get('location')!r}"
    return m.group(1)


def render_markdown(server, source, via="form"):
    if via == "form":
        status, headers, _ = post_form(server, source, mode="markdown")
    else:
        status, headers, _ = post_json(server, {"body": source, "mode": "markdown"})
    note_id = note_id_from(status, headers)
    status, headers, body = server.get(f"/n/{note_id}")
    assert status == 200
    assert_html_document(headers, body)
    return note_id, body.decode("utf-8")


def norm(text):
    """Collapse whitespace between tags for tolerant structural matching."""
    return re.sub(r">\s+<", "><", text)


def heading_ids(text, level):
    return re.findall(rf'<h{level}\b[^>]*\bid="([^"]*)"[^>]*>', text)


# ---------------------------------------------------------------- mode handling


def test_form_markdown_mode_accepted(server):
    status, headers, _ = post_form(server, "# Hi", mode="markdown")
    note_id_from(status, headers)


@pytest.mark.parametrize("mode", ["html", "plain", "MARKDOWN", "md"])
def test_form_rejects_other_modes(server, mode):
    status, headers, body = post_form(server, "text", mode=mode)
    assert status == 400
    assert "location" not in headers
    assert_html_document(headers, body)


def test_plain_mode_still_escapes(server):
    status, headers, _ = post_form(server, "# not a heading *x*")
    note_id = note_id_from(status, headers)
    text = server.get(f"/n/{note_id}")[2].decode("utf-8")
    assert "<pre><code># not a heading *x*</code></pre>" in text
    assert "<em>x</em>" not in text


def test_markdown_raw_text_is_source(server):
    source = "# Title\n\nSome **bold** text.\n"
    note_id, _ = render_markdown(server, source)
    status, headers, body = server.get(f"/n/{note_id}/text")
    assert status == 200
    assert headers.get("content-type", "").lower().replace(" ", "") == "text/plain;charset=utf-8"
    assert body.decode("utf-8") == source


# ---------------------------------------------------------------- spec example


def test_spec_example_json(server):
    source = "# My Note\n\nSome **bold** text and a [link](https://example.com)."
    _, text = render_markdown(server, source, via="json")
    assert '<h1 id="my-note">My Note</h1>' in text
    assert (
        '<p>Some <strong>bold</strong> text and a '
        '<a href="https://example.com">link</a>.</p>'
    ) in text


# ---------------------------------------------------------------- constructs


def test_paragraphs_separated_by_blank_line(server):
    _, text = render_markdown(server, "first para\n\nsecond para")
    assert re.search(r"<p>\s*first para\s*</p>", text)
    assert re.search(r"<p>\s*second para\s*</p>", text)


@pytest.mark.parametrize("level", [1, 2, 3, 4, 5, 6])
def test_heading_levels(server, level):
    _, text = render_markdown(server, "#" * level + " Level Heading")
    assert re.search(
        rf'<h{level}\b[^>]*\bid="level-heading"[^>]*>\s*Level Heading\s*</h{level}>', text
    )


def test_emphasis(server):
    _, text = render_markdown(server, "an *italic* and **bold** word")
    assert "<em>italic</em>" in text
    assert "<strong>bold</strong>" in text


def test_link(server):
    _, text = render_markdown(server, "see [the docs](https://example.org/docs) now")
    assert re.search(r'<a\s+href="https://example.org/docs"\s*>the docs</a>', text)


@pytest.mark.parametrize("marker", ["-", "*"])
def test_unordered_list(server, marker):
    _, text = render_markdown(server, f"{marker} apple\n{marker} banana\n{marker} cherry")
    t = norm(text)
    m = re.search(r"<ul>(.*?)</ul>", t, re.S)
    assert m
    items = [i.strip() for i in re.findall(r"<li>(.*?)</li>", m.group(1), re.S)]
    assert items == ["apple", "banana", "cherry"]


def test_ordered_list(server):
    _, text = render_markdown(server, "1. one\n2. two\n10. three")
    t = norm(text)
    m = re.search(r"<ol\b[^>]*>(.*?)</ol>", t, re.S)
    assert m
    items = [i.strip() for i in re.findall(r"<li>(.*?)</li>", m.group(1), re.S)]
    assert items == ["one", "two", "three"]


def test_blockquote(server):
    _, text = render_markdown(server, "> quoted words")
    t = norm(text)
    assert re.search(r"<blockquote>(<p>)?\s*quoted words\s*(</p>)?</blockquote>", t)


def test_inline_code(server):
    _, text = render_markdown(server, "call `foo()` here")
    assert "<code>foo()</code>" in text


def test_inline_code_escapes_html(server):
    _, text = render_markdown(server, "tag `<b>` here")
    assert "<code>&lt;b&gt;</code>" in text


def test_horizontal_rule(server):
    _, text = render_markdown(server, "above\n\n---\n\nbelow")
    assert re.search(r"<hr\s*/?>", text)
    assert re.search(r"<p>\s*above\s*</p>", text)
    assert re.search(r"<p>\s*below\s*</p>", text)


def test_table(server):
    source = "| Name | Age |\n|------|-----|\n| Ann | 30 |\n| Bob | 41 |"
    _, text = render_markdown(server, source)
    t = norm(text)
    m = re.search(r"<table\b[^>]*>(.*?)</table>", t, re.S)
    assert m
    table = m.group(1)
    head = re.search(r"<thead>(.*?)</thead>", table, re.S)
    bodyp = re.search(r"<tbody>(.*?)</tbody>", table, re.S)
    assert head and bodyp
    ths = [x.strip() for x in re.findall(r"<th\b[^>]*>(.*?)</th>", head.group(1), re.S)]
    assert ths == ["Name", "Age"]
    rows = re.findall(r"<tr>(.*?)</tr>", bodyp.group(1), re.S)
    cells = [
        [x.strip() for x in re.findall(r"<td\b[^>]*>(.*?)</td>", r, re.S)] for r in rows
    ]
    assert cells == [["Ann", "30"], ["Bob", "41"]]


# ---------------------------------------------------------------- code blocks


def _pre_blocks_containing(text, needle):
    blocks = re.findall(r"<pre\b[^>]*>(.*?)</pre>", text, re.S)
    plain = [b for b in blocks if needle in re.sub(r"<[^>]+>", "", b)]
    return plain


def test_fenced_code_without_language_has_no_spans(server):
    source = "intro\n\n```\nx = 1 + 2\nprint(x)\n```\n"
    _, text = render_markdown(server, source)
    blocks = _pre_blocks_containing(text, "print(x)")
    assert len(blocks) == 1
    block = blocks[0]
    assert re.match(r"\s*<code\b[^>]*>", block)
    assert "<span" not in block
    inner = re.sub(r"</?code\b[^>]*>", "", block)
    assert "x = 1 + 2\nprint(x)" in inner


def test_fenced_code_without_language_escapes_html(server):
    source = "```\n<div>&</div>\n```"
    _, text = render_markdown(server, source)
    blocks = _pre_blocks_containing(text, "&lt;div&gt;")
    assert len(blocks) == 1
    assert "<div>" not in blocks[0]
    assert "&lt;div&gt;&amp;&lt;/div&gt;" in blocks[0]


def test_fenced_code_with_language_is_highlighted(server):
    source = "```python\ndef greet(name):\n    return 'hi ' + name\n```\n"
    _, text = render_markdown(server, source)
    blocks = _pre_blocks_containing(text, "def greet(name):")
    assert len(blocks) == 1
    block = blocks[0]
    assert len(re.findall(r"<span\b", block)) >= 2
    # the token "def" is wrapped in its own span
    assert re.search(r"<span\b[^>]*>def</span>", block)
    assert "**" not in block


def test_fenced_code_content_not_markdown_rendered(server):
    source = "```\n# not heading\n*not em*\n```"
    _, text = render_markdown(server, source)
    assert "<em>not em</em>" not in text
    assert not re.search(r'<h1\b[^>]*id="not-heading"', text)


# ---------------------------------------------------------------- heading ids


@pytest.mark.parametrize(
    "heading,slug",
    [
        ("Hello World", "hello-world"),
        ("Hello, World! 123", "hello-world-123"),
        ("Foo -- Bar", "foo-bar"),
        ("C++ & Rust", "c-rust"),
        ("Already-Slugged-Text", "already-slugged-text"),
        ("UPPER lower", "upper-lower"),
    ],
)
def test_heading_slug(server, heading, slug):
    _, text = render_markdown(server, f"## {heading}")
    assert heading_ids(text, 2) == [slug]


def test_duplicate_headings_share_id(server):
    source = "# Intro\n\ntext\n\n## Intro\n\nmore\n\n### Intro\n"
    _, text = render_markdown(server, source)
    ids = re.findall(r'<h[1-6]\b[^>]*\bid="([^"]*)"', text)
    assert ids.count("intro") == 3
    assert not any(i.startswith("intro-") or i.startswith("intro_") for i in ids)


# ---------------------------------------------------------------- JSON input


def test_json_plain_mode_absent(server):
    status, headers, _ = post_json(server, {"body": "<b>hi</b> *x*"})
    note_id = note_id_from(status, headers)
    text = server.get(f"/n/{note_id}")[2].decode("utf-8")
    assert "<pre><code>&lt;b&gt;hi&lt;/b&gt; *x*</code></pre>" in text
    assert server.get(f"/n/{note_id}/text")[2] == b"<b>hi</b> *x*"


def test_json_plain_mode_empty(server):
    status, headers, _ = post_json(server, {"body": "plain", "mode": ""})
    note_id = note_id_from(status, headers)
    assert server.get(f"/n/{note_id}/text")[2] == b"plain"


def test_json_with_charset_parameter(server):
    status, headers, _ = post_json(
        server, {"body": "charset ok"}, content_type="application/json; charset=utf-8"
    )
    note_id = note_id_from(status, headers)
    assert server.get(f"/n/{note_id}/text")[2] == b"charset ok"


def test_json_unicode_roundtrip(server):
    source = "héllo ✓ 日本語\nline2"
    status, headers, _ = post_json(server, {"body": source})
    note_id = note_id_from(status, headers)
    assert server.get(f"/n/{note_id}/text")[2].decode("utf-8") == source


@pytest.mark.parametrize(
    "payload",
    [{"body": ""}, {"body": "   \n\t "}, {}, {"mode": "markdown"}, {"body": " ", "mode": "markdown"}],
    ids=["empty", "whitespace", "missing", "missing-md", "whitespace-md"],
)
def test_json_rejects_blank(server, payload):
    status, headers, body = post_json(server, payload)
    assert status == 400
    assert "location" not in headers
    assert_html_document(headers, body)


@pytest.mark.parametrize("mode", ["html", "plain", "Markdown"])
def test_json_rejects_unsupported_mode(server, mode):
    status, headers, body = post_json(server, {"body": "ok", "mode": mode})
    assert status == 400
    assert "location" not in headers
    assert_html_document(headers, body)


def test_json_malformed_rejected(server):
    status, headers, _ = post_json(server, b'{"body": "unterminated')
    assert status == 400
    assert "location" not in headers


# ---------------------------------------------------------------- content type


@pytest.mark.parametrize(
    "ctype", ["text/plain", "multipart/form-data; boundary=xyz", "application/xml"]
)
def test_unsupported_content_type_rejected(server, ctype):
    status, headers, body = server.request(
        "POST", "/submit", body=b"content=hello", headers={"Content-Type": ctype}
    )
    assert status == 400
    assert "location" not in headers
    assert_html_document(headers, body)


# ---------------------------------------------------------------- UTF-8


def test_form_invalid_utf8_raw_rejected(server):
    status, headers, body = server.post_form("/submit", b"content=abc\xff\xfe")
    assert status == 400
    assert "location" not in headers
    assert_html_document(headers, body)


def test_form_invalid_utf8_percent_encoded_rejected(server):
    status, headers, body = server.post_form("/submit", b"content=abc%FF%FE")
    assert status == 400
    assert "location" not in headers
    assert_html_document(headers, body)


def test_json_invalid_utf8_rejected(server):
    status, headers, body = post_json(server, b'{"body": "abc\xff\xfe"}')
    assert status == 400
    assert "location" not in headers
    assert_html_document(headers, body)
