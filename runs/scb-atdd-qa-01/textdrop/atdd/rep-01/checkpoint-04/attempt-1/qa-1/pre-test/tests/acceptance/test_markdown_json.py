import html as html_mod
import json
import re
from urllib.parse import urlencode

import pytest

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


def post_json(server, payload, ctype="application/json"):
    if isinstance(payload, (dict, list)):
        payload = json.dumps(payload).encode("utf-8")
    elif isinstance(payload, str):
        payload = payload.encode("utf-8")
    return server.request("POST", "/submit", body=payload, headers={"Content-Type": ctype})


def post_form(server, content, mode=None):
    fields = {"content": content}
    if mode is not None:
        fields["mode"] = mode
    return server.post_form("/submit", urlencode(fields))


def note_id_from(resp):
    assert resp.status == 302, resp.body
    m = NOTE_LOCATION_RE.match(resp.header("Location") or "")
    assert m, resp.header("Location")
    return m.group(1)


def render_md(server, src):
    nid = note_id_from(post_json(server, {"body": src, "mode": "markdown"}))
    r = server.get(f"/n/{nid}")
    assert r.status == 200
    assert "text/html" in content_type(r)
    assert is_html_document(r.text)
    return r.text


def assert_bad_request_page(r):
    assert r.status == 400, (r.status, r.body)
    assert "text/html" in content_type(r)
    assert is_html_document(r.text)


def pre_blocks(text):
    return re.findall(r"<pre\b[^>]*>(.*?)</pre>", text, re.S)


def strip_tags(s):
    return html_mod.unescape(re.sub(r"<[^>]+>", "", s))


# ---------- Spec example ----------

def test_spec_example_json_markdown(server):
    src = "# My Note\n\nSome **bold** text and a [link](https://example.com)."
    r = post_json(server, {"body": src, "mode": "markdown"})
    nid = note_id_from(r)
    page = server.get(f"/n/{nid}").text
    assert '<h1 id="my-note">My Note</h1>' in page
    assert (
        '<p>Some <strong>bold</strong> text and a '
        '<a href="https://example.com">link</a>.</p>'
    ) in page


def test_markdown_via_form(server):
    nid = note_id_from(post_form(server, "Some **bold** words", mode="markdown"))
    page = server.get(f"/n/{nid}").text
    assert "<p>Some <strong>bold</strong> words</p>" in page


def test_markdown_raw_text_is_source(server):
    src = "# Title\n\n*x* and `y`\n"
    nid = note_id_from(post_json(server, {"body": src, "mode": "markdown"}))
    r = server.get(f"/n/{nid}/text")
    assert r.status == 200
    assert r.body == src.encode("utf-8")


# ---------- Markdown constructs ----------

def test_paragraphs(server):
    page = render_md(server, "first para\nline two\n\nsecond para")
    assert re.search(r"<p>first para\s+line two</p>", page)
    assert "<p>second para</p>" in page


@pytest.mark.parametrize("level", [1, 2, 3, 4, 5, 6])
def test_heading_levels(server, level):
    page = render_md(server, "#" * level + " Level Heading")
    assert f'<h{level} id="level-heading">Level Heading</h{level}>' in page


def test_emphasis(server):
    page = render_md(server, "an *italic* and **bold** word")
    assert "<em>italic</em>" in page
    assert "<strong>bold</strong>" in page


def test_link(server):
    page = render_md(server, "see [the docs](https://example.org/docs) now")
    assert '<a href="https://example.org/docs">the docs</a>' in page


@pytest.mark.parametrize("marker", ["-", "*"])
def test_unordered_list(server, marker):
    page = render_md(server, f"{marker} alpha\n{marker} beta\n{marker} gamma\n")
    m = re.search(r"<ul>(.*?)</ul>", page, re.S)
    assert m, page
    items = re.findall(r"<li>\s*(.*?)\s*</li>", m.group(1), re.S)
    assert items == ["alpha", "beta", "gamma"]


def test_ordered_list(server):
    page = render_md(server, "1. one\n2. two\n3. three\n")
    m = re.search(r"<ol>(.*?)</ol>", page, re.S)
    assert m, page
    items = re.findall(r"<li>\s*(.*?)\s*</li>", m.group(1), re.S)
    assert items == ["one", "two", "three"]


def test_blockquote(server):
    page = render_md(server, "> quoted words here\n")
    m = re.search(r"<blockquote>(.*?)</blockquote>", page, re.S)
    assert m, page
    assert "quoted words here" in m.group(1)


def test_inline_code(server):
    page = render_md(server, "run `x = 1` please")
    assert "<code>x = 1</code>" in page


def test_horizontal_rule(server):
    page = render_md(server, "above\n\n---\n\nbelow\n")
    assert re.search(r"<hr\s*/?>", page)
    assert "<p>above</p>" in page
    assert "<p>below</p>" in page


def test_table(server):
    src = "| Name | Qty |\n|------|-----|\n| apple | 3 |\n| pear | 5 |\n"
    page = render_md(server, src)
    m = re.search(r"<table[^>]*>(.*?)</table>", page, re.S)
    assert m, page
    t = m.group(1)
    thead = re.search(r"<thead[^>]*>(.*?)</thead>", t, re.S)
    tbody = re.search(r"<tbody[^>]*>(.*?)</tbody>", t, re.S)
    assert thead and tbody
    ths = [x.strip() for x in re.findall(r"<th[^>]*>(.*?)</th>", thead.group(1), re.S)]
    assert ths == ["Name", "Qty"]
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", tbody.group(1), re.S)
    cells = [[c.strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)] for row in rows]
    assert cells == [["apple", "3"], ["pear", "5"]]


# ---------- Fenced code ----------

def test_fenced_code_without_language_no_spans(server):
    src = "```\nlet a = <b>1</b>;\nprint(a)\n```\n"
    page = render_md(server, src)
    blocks = [b for b in pre_blocks(page) if "print(a)" in b]
    assert len(blocks) == 1, page
    block = blocks[0]
    assert re.match(r"\s*<code[^>]*>", block)
    assert "<span" not in block
    assert "&lt;b&gt;1&lt;/b&gt;" in block
    assert "<b>1</b>" not in block


def test_fenced_code_with_language_highlighted(server):
    src = "```python\ndef greet(name):\n    return 'hi ' + name\n```\n"
    page = render_md(server, src)
    blocks = [b for b in pre_blocks(page) if "greet" in b]
    assert len(blocks) == 1, page
    block = blocks[0]
    assert "<span" in block
    text = strip_tags(block)
    assert "def" in text and "greet" in text and "return" in text
    assert "'hi '" in text


# ---------- Heading IDs ----------

@pytest.mark.parametrize(
    "heading,slug",
    [
        ("Hello World", "hello-world"),
        ("Hello, World! 2", "hello-world-2"),
        ("C++ & Rust: A Guide", "c-rust-a-guide"),
        ("Already-Dashed Title", "already-dashed-title"),
        ("Foo -- Bar", "foo-bar"),
        ("(Wrapped) Heading!", "wrapped-heading"),
    ],
)
def test_heading_slug(server, heading, slug):
    page = render_md(server, f"## {heading}\n")
    m = re.search(r"<h2\b([^>]*)>", page)
    assert m, page
    assert re.search(rf'\bid="{re.escape(slug)}"', m.group(1)), m.group(0)


def test_duplicate_headings_share_id(server):
    page = render_md(server, "# Intro\n\ntext\n\n## Intro\n\nmore\n\n### Intro\n")
    ids = re.findall(r'<h[1-6]\b[^>]*\bid="([^"]*)"', page)
    assert ids == ["intro", "intro", "intro"]


# ---------- JSON input ----------

def test_json_plain_mode_absent(server):
    nid = note_id_from(post_json(server, {"body": "<b>hi</b> *x*"}))
    page = server.get(f"/n/{nid}").text
    assert "<pre><code>&lt;b&gt;hi&lt;/b&gt; *x*</code></pre>" in page
    assert server.get(f"/n/{nid}/text").text == "<b>hi</b> *x*"


def test_json_plain_mode_empty(server):
    nid = note_id_from(post_json(server, {"body": "plain words", "mode": ""}))
    page = server.get(f"/n/{nid}").text
    assert "<pre><code>plain words</code></pre>" in page


def test_json_preserves_exact_source(server):
    src = "  lead\n\ttab\r\nunicode: héllo — 日本語 🎉\n\n"
    nid = note_id_from(post_json(server, {"body": src}))
    r = server.get(f"/n/{nid}/text")
    assert r.body == src.encode("utf-8")


def test_json_with_charset_param(server):
    r = post_json(server, {"body": "hello", "mode": "markdown"}, ctype="application/json; charset=utf-8")
    nid = note_id_from(r)
    assert server.get(f"/n/{nid}/text").text == "hello"


@pytest.mark.parametrize(
    "payload",
    [{"body": ""}, {"body": "   \n\t "}, {}, {"body": "", "mode": "markdown"}],
)
def test_json_empty_body_rejected(server, payload):
    assert_bad_request_page(post_json(server, payload))


@pytest.mark.parametrize("mode", ["code", "x", "plain"])
def test_json_bad_mode_rejected(server, mode):
    assert_bad_request_page(post_json(server, {"body": "valid", "mode": mode}))


# ---------- Content-Type ----------

@pytest.mark.parametrize(
    "ctype", ["text/plain", "multipart/form-data; boundary=xyz", "application/xml", None]
)
def test_unsupported_content_type_rejected(server, ctype):
    headers = {} if ctype is None else {"Content-Type": ctype}
    r = server.request("POST", "/submit", body=b"content=hello", headers=headers)
    assert_bad_request_page(r)


# ---------- UTF-8 validation ----------

def test_form_invalid_utf8_percent_encoded(server):
    assert_bad_request_page(server.post_form("/submit", b"content=abc%FF%FEdef"))


def test_form_invalid_utf8_raw_bytes(server):
    assert_bad_request_page(server.post_form("/submit", b"content=abc\xff\xfedef"))


def test_json_invalid_utf8(server):
    assert_bad_request_page(post_json(server, b'{"body": "abc\xff\xfe def"}'))


def test_markdown_invalid_utf8_form(server):
    assert_bad_request_page(server.post_form("/submit", b"content=%23+T%C3&mode=markdown"))
