"""Acceptance tests: markdown rendering mode, JSON input, UTF-8 validation."""

import html
import json
import re

import pytest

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


def assert_html_error(r, status=400):
    assert r.status == status, (r.status, r.body[:500])
    assert r.header("Content-Type").startswith("text/html")
    assert is_html_document(r.text)


def post_json(server, payload, content_type="application/json"):
    if isinstance(payload, (bytes, str)):
        body = payload.encode("utf-8") if isinstance(payload, str) else payload
    else:
        body = json.dumps(payload).encode("utf-8")
    return server.request(
        "POST", "/submit", body=body, headers={"Content-Type": content_type}
    )


def note_id_from(r):
    assert r.status == 302, (r.status, r.body[:500])
    m = NOTE_LOCATION_RE.match(r.header("Location") or "")
    assert m, r.header("Location")
    return m.group(1)


def render_markdown(server, source, via="json"):
    if via == "json":
        r = post_json(server, {"body": source, "mode": "markdown"})
    else:
        r = server.submit({"content": source, "mode": "markdown"})
    nid = note_id_from(r)
    page = server.get(f"/n/{nid}")
    assert page.status == 200
    assert page.header("Content-Type").startswith("text/html")
    assert is_html_document(page.text)
    return nid, page.text


def squash(s):
    """Remove whitespace between tags so layout newlines don't matter."""
    return re.sub(r">\s+<", "><", s)


def heading_ids(text, level=None):
    lv = str(level) if level else "[1-6]"
    return re.findall(rf'<h{lv}\b[^>]*\bid="([^"]*)"[^>]*>', text)


# ---------- Mode validation ----------

def test_form_markdown_mode_accepted(server):
    r = server.submit({"content": "# Title", "mode": "markdown"})
    note_id_from(r)


@pytest.mark.parametrize("mode", ["plain", "html", "MARKDOWN", "md", " markdown"])
def test_json_unsupported_mode_rejected(server, mode):
    r = post_json(server, {"body": "valid text", "mode": mode})
    assert_html_error(r)


# ---------- Spec example ----------

def test_example_markdown_via_json(server):
    src = "# My Note\n\nSome **bold** text and a [link](https://example.com)."
    _, text = render_markdown(server, src)
    assert re.search(r'<h1\b[^>]*\bid="my-note"[^>]*>My Note</h1>', text)
    assert (
        '<p>Some <strong>bold</strong> text and a '
        '<a href="https://example.com">link</a>.</p>'
    ) in text


def test_markdown_raw_text_returns_source(server):
    src = "# My Note\n\nSome **bold** text.\n"
    nid, _ = render_markdown(server, src)
    r = server.get(f"/n/{nid}/text")
    assert r.status == 200
    assert r.body.decode("utf-8") == src


def test_markdown_via_form_renders(server):
    _, text = render_markdown(server, "Some *it* here", via="form")
    assert "<p>Some <em>it</em> here</p>" in text


# ---------- Markdown constructs ----------

def test_paragraphs_separated_by_blank_line(server):
    _, text = render_markdown(server, "First para\n\nSecond para")
    assert "<p>First para</p>" in text
    assert "<p>Second para</p>" in text


@pytest.mark.parametrize("level", [1, 2, 3, 4, 5, 6])
def test_heading_levels(server, level):
    _, text = render_markdown(server, "#" * level + " Level Heading")
    assert re.search(
        rf'<h{level}\b[^>]*\bid="level-heading"[^>]*>Level Heading</h{level}>', text
    )


def test_emphasis_and_strong(server):
    _, text = render_markdown(server, "a *one* b **two** c")
    assert "<em>one</em>" in text
    assert "<strong>two</strong>" in text


def test_link(server):
    _, text = render_markdown(server, "see [docs](https://example.org/x) now")
    assert '<a href="https://example.org/x">docs</a>' in text


@pytest.mark.parametrize("marker", ["-", "*"])
def test_unordered_list(server, marker):
    _, text = render_markdown(server, f"{marker} alpha\n{marker} beta\n{marker} gamma")
    s = squash(text)
    m = re.search(r"<ul>(.*?)</ul>", s, re.S)
    assert m, text
    assert re.findall(r"<li>(.*?)</li>", m.group(1)) == ["alpha", "beta", "gamma"]


def test_ordered_list(server):
    _, text = render_markdown(server, "1. first\n2. second\n3. third")
    s = squash(text)
    m = re.search(r"<ol\b[^>]*>(.*?)</ol>", s, re.S)
    assert m, text
    assert re.findall(r"<li>(.*?)</li>", m.group(1)) == ["first", "second", "third"]


def test_blockquote(server):
    _, text = render_markdown(server, "> quoted words")
    s = squash(text)
    assert re.search(r"<blockquote>(<p>)?quoted words(</p>)?</blockquote>", s), text


def test_inline_code(server):
    _, text = render_markdown(server, "run `ls -la` here")
    assert "<code>ls -la</code>" in text


def test_inline_code_escapes_html(server):
    _, text = render_markdown(server, "tag `<b>` here")
    assert "<code>&lt;b&gt;</code>" in text


def test_fenced_code_block_without_language(server):
    src = "```\nx = 1 + 2\nprint(x)\n```"
    _, text = render_markdown(server, src)
    m = re.search(r"<pre\b[^>]*>(.*?)</pre>", text, re.S)
    assert m, text
    inner = m.group(1)
    assert "<code" in inner
    assert "<span" not in inner
    assert "x = 1 + 2\nprint(x)" in html.unescape(re.sub(r"<[^>]+>", "", inner))


def test_fenced_code_block_with_language_has_spans(server):
    src = "```python\ndef foo(x):\n    return x + 1\n```"
    _, text = render_markdown(server, src)
    pres = re.findall(r"<pre\b[^>]*>(.*?)</pre>", text, re.S)
    assert pres, text
    inner = next((p for p in pres if "foo" in p), None)
    assert inner is not None, text
    assert re.search(r"<span\b[^>]*>[^<]*\S[^<]*</span>", inner), inner
    plain = html.unescape(re.sub(r"<[^>]+>", "", inner))
    assert "def foo(x):" in plain
    assert "return x + 1" in plain


def test_horizontal_rule(server):
    _, text = render_markdown(server, "above\n\n---\n\nbelow")
    assert re.search(r"<hr\s*/?>", text)
    assert "<p>above</p>" in text
    assert "<p>below</p>" in text


def test_table(server):
    src = "| Name | Age |\n|------|-----|\n| Ann | 30 |\n| Bob | 41 |"
    _, text = render_markdown(server, src)
    s = squash(text)
    t = re.search(r"<table\b[^>]*>(.*?)</table>", s, re.S)
    assert t, text
    body = t.group(1)
    thead = re.search(r"<thead\b[^>]*>(.*?)</thead>", body, re.S)
    tbody = re.search(r"<tbody\b[^>]*>(.*?)</tbody>", body, re.S)
    assert thead and tbody, body
    ths = [c.strip() for c in re.findall(r"<th\b[^>]*>(.*?)</th>", thead.group(1), re.S)]
    assert ths == ["Name", "Age"]
    rows = re.findall(r"<tr\b[^>]*>(.*?)</tr>", tbody.group(1), re.S)
    cells = [
        [c.strip() for c in re.findall(r"<td\b[^>]*>(.*?)</td>", row, re.S)]
        for row in rows
    ]
    assert cells == [["Ann", "30"], ["Bob", "41"]]


# ---------- Heading IDs ----------

@pytest.mark.parametrize(
    "heading,slug",
    [
        ("Hello World", "hello-world"),
        ("Hello, World! 2", "hello-world-2"),
        ("Foo -- Bar", "foo-bar"),
        ("C++ & Python!", "c-python"),
        ("-Intro-", "intro"),
        ("MiXeD CaSe 42", "mixed-case-42"),
    ],
)
def test_heading_slug(server, heading, slug):
    _, text = render_markdown(server, f"## {heading}")
    assert heading_ids(text, 2) == [slug]


def test_duplicate_heading_slugs_not_disambiguated(server):
    src = "# Setup\n\ntext\n\n## Setup\n\nmore\n\n### setup!"
    _, text = render_markdown(server, src)
    assert heading_ids(text) == ["setup", "setup", "setup"]


# ---------- Plain mode unchanged ----------

def test_json_plain_mode_renders_pre_code(server):
    r = post_json(server, {"body": "# not a heading **x**", "mode": ""})
    nid = note_id_from(r)
    page = server.get(f"/n/{nid}")
    assert "<pre><code># not a heading **x**</code></pre>" in page.text
    assert "<strong>" not in page.text


def test_json_absent_mode_is_plain(server):
    src = "line *one*\n<b>two</b>"
    r = post_json(server, {"body": src})
    nid = note_id_from(r)
    page = server.get(f"/n/{nid}")
    assert (
        "<pre><code>line *one*\n&lt;b&gt;two&lt;/b&gt;</code></pre>" in page.text
    )
    raw = server.get(f"/n/{nid}/text")
    assert raw.body.decode("utf-8") == src


def test_json_content_type_with_charset_accepted(server):
    r = post_json(
        server, {"body": "hi there", "mode": ""},
        content_type="application/json; charset=utf-8",
    )
    nid = note_id_from(r)
    assert server.get(f"/n/{nid}/text").body == b"hi there"


def test_json_unicode_roundtrip(server):
    src = "ünïcødé ✓ 日本"
    r = post_json(server, {"body": src})
    nid = note_id_from(r)
    assert server.get(f"/n/{nid}/text").body.decode("utf-8") == src


# ---------- JSON validation ----------

@pytest.mark.parametrize("body", ["", "   ", "\n\t \r\n"])
def test_json_blank_body_rejected(server, body):
    assert_html_error(post_json(server, {"body": body, "mode": ""}))


def test_json_blank_body_markdown_rejected(server):
    assert_html_error(post_json(server, {"body": "  \n", "mode": "markdown"}))


def test_json_missing_body_rejected(server):
    assert_html_error(post_json(server, {"mode": "markdown"}))


# ---------- Content-Type validation ----------

@pytest.mark.parametrize(
    "ctype", ["text/plain", "multipart/form-data; boundary=xyz", "application/xml"]
)
def test_unsupported_content_type_rejected(server, ctype):
    r = server.request(
        "POST", "/submit", body=b"content=hello", headers={"Content-Type": ctype}
    )
    assert_html_error(r)


# ---------- UTF-8 validation ----------

def test_json_invalid_utf8_rejected(server):
    r = post_json(server, b'{"body": "bad \xff\xfe bytes", "mode": ""}')
    assert_html_error(r)


def test_form_invalid_utf8_percent_encoded_rejected(server):
    assert_html_error(server.submit_raw(b"content=bad%FF%FEbytes&mode="))


def test_form_invalid_utf8_raw_bytes_rejected(server):
    assert_html_error(server.submit_raw(b"content=bad\xff\xfebytes&mode=markdown"))
