"""Acceptance tests: markdown rendering mode, JSON input, content-type and UTF-8 validation."""

import json
import re
from html.parser import HTMLParser
from urllib.parse import urlencode

import pytest

NOTE_PATH_RE = re.compile(r"^/n/([a-zA-Z0-9]{4,12})$")
VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
             "param", "source", "track", "wbr"}


# ---------- tiny DOM helper ----------

class Node:
    def __init__(self, tag, attrs, parent=None):
        self.tag = tag
        self.attrs = dict(attrs)
        self.parent = parent
        self.children = []  # Node or str

    def iter(self):
        for c in self.children:
            if isinstance(c, Node):
                yield c
                yield from c.iter()

    def find_all(self, tag):
        return [n for n in self.iter() if n.tag == tag]

    def text(self):
        out = []
        for c in self.children:
            out.append(c if isinstance(c, str) else c.text())
        return "".join(out)


class TreeBuilder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", [])
        self.cur = self.root

    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs, self.cur)
        self.cur.children.append(node)
        if tag not in VOID_TAGS:
            self.cur = node

    def handle_startendtag(self, tag, attrs):
        self.cur.children.append(Node(tag, attrs, self.cur))

    def handle_endtag(self, tag):
        n = self.cur
        while n is not None and n.tag != tag:
            n = n.parent
        if n is not None and n.parent is not None:
            self.cur = n.parent

    def handle_data(self, data):
        self.cur.children.append(data)


def parse(body):
    b = TreeBuilder()
    b.feed(body.decode("utf-8"))
    b.close()
    return b.root


def norm(s):
    return " ".join(s.split())


# ---------- request helpers ----------

def assert_html_document(headers, body):
    assert headers.get("content-type", "").lower().startswith("text/html")
    doc = body.decode("utf-8").lower()
    assert "<!doctype html" in doc
    assert "<html" in doc and "</html>" in doc
    assert "<body" in doc and "</body>" in doc


def post_json(server, payload, content_type="application/json"):
    data = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
    return server.request("POST", "/submit", body=data, headers={"Content-Type": content_type})


def post_form(server, fields):
    return server.post_form("/submit", urlencode(fields))


def note_id_from(resp):
    status, headers, _ = resp
    assert status == 302, status
    m = NOTE_PATH_RE.match(headers.get("location", ""))
    assert m, headers.get("location")
    return m.group(1)


def render_md(server, src):
    note_id = note_id_from(post_json(server, {"body": src, "mode": "markdown"}))
    status, headers, body = server.get(f"/n/{note_id}")
    assert status == 200
    assert_html_document(headers, body)
    return body.decode("utf-8"), parse(body)


# ---------- mode validation ----------

def test_form_markdown_mode_accepted(server):
    note_id = note_id_from(post_form(server, {"content": "# Title\n\nhello", "mode": "markdown"}))
    status, headers, body = server.get(f"/n/{note_id}")
    assert status == 200
    tree = parse(body)
    h1s = [h for h in tree.find_all("h1") if h.attrs.get("id") == "title"]
    assert h1s and norm(h1s[0].text()) == "Title"
    assert any(norm(p.text()) == "hello" for p in tree.find_all("p"))


@pytest.mark.parametrize("mode", ["code", "plain", "MARKDOWN", "md", "markdown2"])
def test_form_unsupported_mode_rejected(server, mode):
    status, headers, body = post_form(server, {"content": "text", "mode": mode})
    assert status == 400
    assert_html_document(headers, body)


@pytest.mark.parametrize("mode", ["code", "plain", "MARKDOWN", "md"])
def test_json_unsupported_mode_rejected(server, mode):
    status, headers, body = post_json(server, {"body": "text", "mode": mode})
    assert status == 400
    assert_html_document(headers, body)


def test_raw_text_of_markdown_note_is_source(server):
    src = "# Head\n\n**bold** and `code`\n"
    note_id = note_id_from(post_json(server, {"body": src, "mode": "markdown"}))
    status, headers, body = server.get(f"/n/{note_id}/text")
    assert status == 200
    assert headers.get("content-type", "").lower().replace(" ", "") == "text/plain;charset=utf-8"
    assert body == src.encode("utf-8")


def test_plain_mode_does_not_render_markdown(server):
    note_id = note_id_from(post_form(server, {"content": "# Not a heading **x**", "mode": ""}))
    status, _, body = server.get(f"/n/{note_id}")
    assert status == 200
    page = body.decode("utf-8")
    assert "<pre><code># Not a heading **x**</code></pre>" in page
    assert "<strong>" not in page


# ---------- JSON input ----------

def test_spec_example_json_markdown(server):
    src = "# My Note\n\nSome **bold** text and a [link](https://example.com)."
    page, _ = render_md(server, src)
    assert '<h1 id="my-note">My Note</h1>' in page
    assert ('<p>Some <strong>bold</strong> text and a '
            '<a href="https://example.com">link</a>.</p>') in page


def test_json_plain_mode_absent(server):
    note_id = note_id_from(post_json(server, {"body": "Hello <json>"}))
    status, _, body = server.get(f"/n/{note_id}")
    assert status == 200
    assert "<pre><code>Hello &lt;json&gt;</code></pre>" in body.decode("utf-8")
    assert server.get(f"/n/{note_id}/text")[2] == b"Hello <json>"


def test_json_plain_mode_empty(server):
    note_id = note_id_from(post_json(server, {"body": "plain one", "mode": ""}))
    assert server.get(f"/n/{note_id}/text")[2] == b"plain one"


def test_json_with_charset_parameter(server):
    note_id = note_id_from(
        post_json(server, {"body": "charset ok", "mode": ""}, "application/json; charset=utf-8")
    )
    assert server.get(f"/n/{note_id}/text")[2] == b"charset ok"


def test_json_unicode_preserved(server):
    src = "ünïcødé ✓ 日本語\nline2\r\n"
    note_id = note_id_from(post_json(server, {"body": src}))
    assert server.get(f"/n/{note_id}/text")[2] == src.encode("utf-8")


@pytest.mark.parametrize("content", ["", "   ", "\n\t \r\n"])
def test_json_blank_body_rejected(server, content):
    status, headers, body = post_json(server, {"body": content, "mode": "markdown"})
    assert status == 400
    assert_html_document(headers, body)


def test_json_missing_body_rejected(server):
    status, headers, body = post_json(server, {"mode": ""})
    assert status == 400
    assert_html_document(headers, body)


def test_json_malformed_rejected(server):
    status, headers, body = post_json(server, b'{"body": "abc", ')
    assert status == 400
    assert_html_document(headers, body)


# ---------- content-type validation ----------

@pytest.mark.parametrize("ctype", ["text/plain", "multipart/form-data; boundary=xyz",
                                   "application/xml", "application/jsonx"])
def test_unsupported_content_type_rejected(server, ctype):
    status, headers, body = server.request(
        "POST", "/submit", body=b"content=hello", headers={"Content-Type": ctype}
    )
    assert status == 400
    assert_html_document(headers, body)


def test_missing_content_type_rejected(server):
    status, headers, body = server.request("POST", "/submit", body=b"content=hello")
    assert status == 400
    assert_html_document(headers, body)


def test_form_still_accepted(server):
    note_id = note_id_from(post_form(server, {"content": "form works"}))
    assert server.get(f"/n/{note_id}/text")[2] == b"form works"


# ---------- UTF-8 validation ----------

def test_form_invalid_utf8_percent_encoded_rejected(server):
    status, headers, body = server.post_form("/submit", b"content=abc%FF%FEdef")
    assert status == 400
    assert_html_document(headers, body)


def test_form_invalid_utf8_raw_bytes_rejected(server):
    status, headers, body = server.post_form("/submit", b"content=abc\xff\xfedef")
    assert status == 400
    assert_html_document(headers, body)


def test_json_invalid_utf8_rejected(server):
    status, headers, body = post_json(server, b'{"body": "abc\xff\xfe def", "mode": ""}')
    assert status == 400
    assert_html_document(headers, body)


def test_json_invalid_utf8_markdown_rejected(server):
    status, headers, body = post_json(server, b'{"body": "# T\xc3\x28", "mode": "markdown"}')
    assert status == 400
    assert_html_document(headers, body)


# ---------- markdown constructs ----------

def test_paragraphs_separated_by_blank_line(server):
    _, tree = render_md(server, "first para\nstill first\n\nsecond para")
    texts = [norm(p.text()) for p in tree.find_all("p")]
    assert "first para still first" in texts
    assert "second para" in texts


@pytest.mark.parametrize("level", [1, 2, 3, 4, 5, 6])
def test_heading_levels(server, level):
    _, tree = render_md(server, "#" * level + f" Level {level} Heading")
    hs = tree.find_all(f"h{level}")
    match = [h for h in hs if norm(h.text()) == f"Level {level} Heading"]
    assert match
    assert match[0].attrs.get("id") == f"level-{level}-heading"


def test_emphasis_and_strong(server):
    _, tree = render_md(server, "an *italic* and **bold** word")
    assert any(norm(e.text()) == "italic" for e in tree.find_all("em"))
    assert any(norm(s.text()) == "bold" for s in tree.find_all("strong"))


def test_link(server):
    _, tree = render_md(server, "see [the docs](https://example.org/docs) now")
    links = [a for a in tree.find_all("a") if a.attrs.get("href") == "https://example.org/docs"]
    assert links and norm(links[0].text()) == "the docs"


@pytest.mark.parametrize("marker", ["-", "*"])
def test_unordered_list(server, marker):
    _, tree = render_md(server, f"{marker} apple\n{marker} banana\n{marker} cherry")
    uls = tree.find_all("ul")
    assert len(uls) == 1
    items = [norm(li.text()) for li in uls[0].find_all("li")]
    assert items == ["apple", "banana", "cherry"]


def test_ordered_list(server):
    _, tree = render_md(server, "1. first\n2. second\n10. third")
    ols = tree.find_all("ol")
    assert len(ols) == 1
    items = [norm(li.text()) for li in ols[0].find_all("li")]
    assert items == ["first", "second", "third"]
    assert not tree.find_all("ul")


def test_blockquote(server):
    _, tree = render_md(server, "> quoted words\n\nafter")
    bqs = tree.find_all("blockquote")
    assert len(bqs) == 1
    assert norm(bqs[0].text()) == "quoted words"


def test_inline_code(server):
    _, tree = render_md(server, "run `x = 1 < 2` here")
    codes = [norm(c.text()) for c in tree.find_all("code")]
    assert "x = 1 < 2" in codes


def test_fenced_code_block_plain(server):
    src = "```\nline one <b>&\n  indented\n```"
    page, tree = render_md(server, src)
    pres = [p for p in tree.find_all("pre") if "line one" in p.text()]
    assert len(pres) == 1
    pre = pres[0]
    codes = pre.find_all("code")
    assert codes
    assert "line one <b>&\n  indented" in codes[0].text()
    assert not pre.find_all("span")
    assert not pre.find_all("b")
    assert "&lt;b&gt;" in page


def test_fenced_code_block_with_language_highlighted(server):
    src = "```python\ndef greet(name):\n    return \"hi \" + name\n```"
    _, tree = render_md(server, src)
    pres = [p for p in tree.find_all("pre") if "greet" in p.text()]
    assert len(pres) == 1
    pre = pres[0]
    spans = pre.find_all("span")
    assert len(spans) >= 2
    assert "def greet(name):" in pre.text()
    assert 'return "hi " + name' in pre.text()
    # tokens are wrapped individually: the keyword gets its own span
    assert any(norm(s.text()) == "def" for s in spans)


def test_highlighted_code_escapes_html(server):
    src = "```html\n<script>alert(1)</script>\n```"
    page, tree = render_md(server, src)
    assert "<script>alert(1)</script>" not in page
    pres = [p for p in tree.find_all("pre") if "alert(1)" in p.text()]
    assert len(pres) == 1
    assert "<script>alert(1)</script>" in pres[0].text()
    assert pres[0].find_all("span")


def test_horizontal_rule(server):
    _, tree = render_md(server, "above\n\n---\n\nbelow")
    assert len(tree.find_all("hr")) == 1
    texts = [norm(p.text()) for p in tree.find_all("p")]
    assert "above" in texts and "below" in texts


def test_table(server):
    src = "| Name | Age |\n|------|-----|\n| Ann | 31 |\n| Bob | 42 |"
    _, tree = render_md(server, src)
    tables = tree.find_all("table")
    assert len(tables) == 1
    t = tables[0]
    theads = t.find_all("thead")
    tbodies = t.find_all("tbody")
    assert len(theads) == 1 and len(tbodies) == 1
    assert [norm(th.text()) for th in theads[0].find_all("th")] == ["Name", "Age"]
    rows = tbodies[0].find_all("tr")
    assert [[norm(td.text()) for td in r.find_all("td")] for r in rows] == [
        ["Ann", "31"], ["Bob", "42"]
    ]


# ---------- heading ids ----------

@pytest.mark.parametrize("heading,slug", [
    ("Hello World", "hello-world"),
    ("Hello, World! 2", "hello-world-2"),
    ("C++ & Rust", "c-rust"),
    ("Already-Hyphenated  Title", "already-hyphenated-title"),
    ("Version 1.2.3", "version-123"),
    ("!Bang Start?", "bang-start"),
])
def test_heading_slug(server, heading, slug):
    _, tree = render_md(server, f"## {heading}")
    h2s = [h for h in tree.find_all("h2") if norm(h.text()) == norm(heading)]
    assert h2s
    assert h2s[0].attrs.get("id") == slug


def test_duplicate_heading_slugs_not_disambiguated(server):
    src = "# Intro\n\ntext\n\n## Intro\n\nmore\n\n### Intro\n"
    _, tree = render_md(server, src)
    ids = []
    for tag in ("h1", "h2", "h3"):
        for h in tree.find_all(tag):
            if norm(h.text()) == "Intro":
                ids.append(h.attrs.get("id"))
    assert ids == ["intro", "intro", "intro"]
