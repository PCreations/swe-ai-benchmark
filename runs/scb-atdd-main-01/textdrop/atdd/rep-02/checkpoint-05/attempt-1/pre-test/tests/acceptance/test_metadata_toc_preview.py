"""Acceptance tests: metadata extraction, OpenGraph tags, {{ toc }} directive, POST /render."""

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
        self.children = []

    def iter(self):
        for c in self.children:
            if isinstance(c, Node):
                yield c
                yield from c.iter()

    def find_all(self, tag):
        return [n for n in self.iter() if n.tag == tag]

    def child_nodes(self, tag=None):
        return [c for c in self.children if isinstance(c, Node) and (tag is None or c.tag == tag)]

    def text(self):
        return "".join(c if isinstance(c, str) else c.text() for c in self.children)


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


def assert_html_document(headers, body):
    assert headers.get("content-type", "").lower().startswith("text/html")
    doc = body.decode("utf-8").lower()
    assert "<!doctype html" in doc
    assert "<html" in doc and "</html>" in doc
    assert "<body" in doc and "</body>" in doc


# ---------- request helpers ----------

def post_json(server, payload, path="/submit", content_type="application/json"):
    data = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
    return server.request("POST", path, body=data, headers={"Content-Type": content_type})


def post_form(server, fields, path="/submit"):
    return server.post_form(path, urlencode(fields))


def note_id_from(resp):
    status, headers, _ = resp
    assert status == 302, status
    m = NOTE_PATH_RE.match(headers.get("location", ""))
    assert m, headers.get("location")
    return m.group(1)


def view_note(server, src, mode="markdown"):
    payload = {"body": src}
    if mode is not None:
        payload["mode"] = mode
    note_id = note_id_from(post_json(server, payload))
    status, headers, body = server.get(f"/n/{note_id}")
    assert status == 200
    assert_html_document(headers, body)
    return body.decode("utf-8"), parse(body)


def head_info(tree):
    """Return (title_text, og_title, og_description, og_tags) from the <head>."""
    heads = tree.find_all("head")
    assert heads, "no <head> element"
    head = heads[0]
    titles = head.find_all("title")
    assert len(titles) == 1, "expected exactly one <title> in <head>"
    og = {}
    counts = {}
    for meta in head.find_all("meta"):
        prop = meta.attrs.get("property")
        if prop in ("og:title", "og:description"):
            og[prop] = meta.attrs.get("content")
            counts[prop] = counts.get(prop, 0) + 1
    return titles[0].text().strip(), og.get("og:title"), og.get("og:description"), counts


def toc_navs(tree):
    return [n for n in tree.find_all("nav")
            if "table-of-contents" in (n.attrs.get("class") or "").split()]


def toc_structure(ul):
    """Convert a TOC <ul> into a nested list of (href, text, children)."""
    out = []
    for li in ul.child_nodes("li"):
        links = [a for a in li.iter() if a.tag == "a"]
        assert links, "TOC <li> without link"
        a = links[0]
        subs = li.child_nodes("ul")
        children = toc_structure(subs[0]) if subs else []
        out.append((a.attrs.get("href"), norm(a.text()), children))
    return out


def toc_of(tree):
    navs = toc_navs(tree)
    assert len(navs) == 1, f"expected one TOC nav, got {len(navs)}"
    uls = navs[0].child_nodes("ul")
    assert len(uls) == 1, "TOC nav must contain a single top-level <ul>"
    return toc_structure(uls[0])


# ---------- metadata on stored notes ----------

def test_spec_example_metadata_and_og(server):
    src = ("# Project Setup Guide\n\n"
           "This guide walks through initial configuration for new contributors.\n\n"
           "## Prerequisites\n\n"
           "Install the required tools before proceeding.\n")
    raw, tree = view_note(server, src)
    title, og_title, og_desc, counts = head_info(tree)
    assert title == "Project Setup Guide"
    assert og_title == "Project Setup Guide"
    assert og_desc == "This guide walks through initial configuration for new contributors."
    assert counts == {"og:title": 1, "og:description": 1}


def test_og_tags_use_property_attribute(server):
    raw, tree = view_note(server, "# Hello\n\nWorld text.\n")
    metas = [m for m in tree.find_all("meta")
             if m.attrs.get("property") in ("og:title", "og:description")]
    assert len(metas) == 2
    assert not any(m.attrs.get("name") in ("og:title", "og:description")
                   for m in tree.find_all("meta"))


def test_title_from_first_heading_any_level(server):
    src = "Intro paragraph first.\n\n### Deep Heading\n\n# Later Top\n"
    raw, tree = view_note(server, src)
    title, og_title, og_desc, _ = head_info(tree)
    assert title == "Deep Heading"
    assert og_title == "Deep Heading"
    assert og_desc == "Intro paragraph first."


def test_title_strips_inline_formatting(server):
    src = "# The **bold** and *italic* `code` [link](https://example.com) end\n\nBody.\n"
    raw, tree = view_note(server, src)
    title, og_title, _, _ = head_info(tree)
    assert title == "The bold and italic code link end"
    assert og_title == "The bold and italic code link end"


def test_preview_strips_inline_formatting(server):
    src = "# T\n\nSome **strong** text with _em_, `x = 1` and [a link](https://example.com/p).\n"
    raw, tree = view_note(server, src)
    _, _, og_desc, _ = head_info(tree)
    assert og_desc == "Some strong text with em, x = 1 and a link."


def test_heading_nested_in_blockquote_is_title(server):
    src = "> # Quoted Title\n>\n> Quoted paragraph.\n\n## Second\n"
    raw, tree = view_note(server, src)
    title, og_title, og_desc, _ = head_info(tree)
    assert title == "Quoted Title"
    assert og_title == "Quoted Title"
    assert og_desc == "Quoted paragraph."


def test_paragraph_nested_in_blockquote_is_preview(server):
    src = "# Title\n\n> Nested first paragraph.\n\nOuter paragraph.\n"
    raw, tree = view_note(server, src)
    _, _, og_desc, _ = head_info(tree)
    assert og_desc == "Nested first paragraph."


def test_markdown_without_heading(server):
    raw, tree = view_note(server, "Just a paragraph here.\n\nAnother one.\n")
    title, og_title, og_desc, _ = head_info(tree)
    assert title == "TextDrop"
    assert og_title == "TextDrop"
    assert og_desc == "Just a paragraph here."


def test_markdown_without_paragraph(server):
    raw, tree = view_note(server, "# Only Heading\n\n## Another\n")
    title, og_title, og_desc, counts = head_info(tree)
    assert title == "Only Heading"
    assert og_title == "Only Heading"
    assert og_desc == ""
    assert counts.get("og:description") == 1


@pytest.mark.parametrize("mode", [None, ""])
def test_plain_text_note_metadata(server, mode):
    raw, tree = view_note(server, "# Not a heading\n\nplain text\n", mode=mode)
    title, og_title, og_desc, counts = head_info(tree)
    assert title == "TextDrop"
    assert og_title == "TextDrop"
    assert og_desc == ""
    assert counts == {"og:title": 1, "og:description": 1}


def test_plain_text_form_note_metadata(server):
    note_id = note_id_from(post_form(server, {"content": "# hi\n\nthere"}))
    status, headers, body = server.get(f"/n/{note_id}")
    assert status == 200
    title, og_title, og_desc, _ = head_info(parse(body))
    assert (title, og_title, og_desc) == ("TextDrop", "TextDrop", "")


def test_metadata_html_escaped_in_head(server):
    src = '# Tom & "Jerry" <script>\n\nA < B & C > D "quoted".\n'
    raw, tree = view_note(server, src)
    title, og_title, og_desc, _ = head_info(tree)
    assert title == 'Tom & "Jerry" <script>'
    assert og_title == 'Tom & "Jerry" <script>'
    assert og_desc == 'A < B & C > D "quoted".'
    head = raw.split("</head>", 1)[0]
    assert "<script>" not in head


# ---------- table of contents ----------

def test_toc_basic_nested(server):
    src = ("{{ toc }}\n\n"
           "# Alpha\n\ntext\n\n"
           "## Beta\n\ntext\n\n"
           "### Gamma\n\ntext\n\n"
           "## Delta\n\ntext\n\n"
           "# Epsilon\n")
    raw, tree = view_note(server, src)
    assert toc_of(tree) == [
        ("#alpha", "Alpha", [
            ("#beta", "Beta", [("#gamma", "Gamma", [])]),
            ("#delta", "Delta", []),
        ]),
        ("#epsilon", "Epsilon", []),
    ]
    assert "{{ toc }}" not in raw
    assert "{{" not in raw


def test_toc_links_match_heading_ids(server):
    src = "# Getting Started\n\n{{ toc }}\n\n## Install the Tool\n\n## Run It!\n"
    raw, tree = view_note(server, src)
    nav = toc_navs(tree)[0]
    hrefs = [a.attrs.get("href") for a in nav.find_all("a")]
    assert hrefs == ["#getting-started", "#install-the-tool", "#run-it"]
    heading_ids = {h.attrs.get("id") for lvl in range(1, 7) for h in tree.find_all(f"h{lvl}")}
    for href in hrefs:
        assert href[1:] in heading_ids


def test_toc_with_range(server):
    src = ("{{ toc 2 3 }}\n\n"
           "# Top\n\n## Two A\n\n### Three\n\n#### Four\n\n## Two B\n")
    raw, tree = view_note(server, src)
    assert toc_of(tree) == [
        ("#two-a", "Two A", [("#three", "Three", [])]),
        ("#two-b", "Two B", []),
    ]
    assert "{{" not in raw


def test_toc_single_level_range(server):
    src = "# One\n\n## Sub\n\n# Two\n\n{{ toc 1 1 }}\n"
    raw, tree = view_note(server, src)
    assert toc_of(tree) == [("#one", "One", []), ("#two", "Two", [])]


def test_toc_shallower_after_deep(server):
    src = "{{ toc }}\n\n### Deep\n\n# Shallow\n\n## Mid\n"
    raw, tree = view_note(server, src)
    toc = toc_of(tree)
    flat = []

    def walk(items):
        for href, text, kids in items:
            flat.append(href)
            walk(kids)
    walk(toc)
    assert flat == ["#deep", "#shallow", "#mid"]
    # "Mid" is nested beneath "Shallow".
    shallow = [i for i in toc if i[0] == "#shallow"]
    assert shallow and shallow[0][2] == [("#mid", "Mid", [])]


def test_toc_strips_heading_formatting(server):
    src = "{{ toc }}\n\n# The **Bold** `Code`\n"
    raw, tree = view_note(server, src)
    toc = toc_of(tree)
    assert len(toc) == 1
    assert toc[0][1] == "The Bold Code"


def test_toc_no_headings_emits_nothing(server):
    src = "Some text.\n\n{{ toc }}\n\nMore text.\n"
    raw, tree = view_note(server, src)
    assert toc_navs(tree) == []
    assert "{{ toc }}" not in raw
    texts = [norm(p.text()) for p in tree.find_all("p")]
    assert "Some text." in texts and "More text." in texts


def test_toc_range_no_matching_headings(server):
    src = "{{ toc 4 6 }}\n\n# A\n\n## B\n"
    raw, tree = view_note(server, src)
    assert toc_navs(tree) == []
    assert "{{" not in raw


def test_toc_inline_is_literal(server):
    src = "# Head\n\nSee {{ toc }} for details\n"
    raw, tree = view_note(server, src)
    assert toc_navs(tree) == []
    assert any("See {{ toc }} for details" in norm(p.text()) for p in tree.find_all("p"))


def test_toc_without_blank_line_is_literal(server):
    src = "# Head\n\nline before\n{{ toc }}\n"
    raw, tree = view_note(server, src)
    assert toc_navs(tree) == []
    assert "{{ toc }}" in tree.text()


def test_toc_in_plain_text_note_is_literal(server):
    raw, tree = view_note(server, "# Head\n\n{{ toc }}\n", mode="")
    assert toc_navs(tree) == []
    assert "{{ toc }}" in tree.text()


def test_toc_does_not_affect_preview(server):
    src = "{{ toc }}\n\n# Title\n\nFirst para.\n"
    raw, tree = view_note(server, src)
    title, og_title, og_desc, _ = head_info(tree)
    assert title == "Title"
    assert og_desc == "First para."


# ---------- POST /render ----------

def test_render_spec_example_no_heading(server):
    status, headers, body = post_json(
        server, {"body": "Just a quick note about the deployment schedule.", "mode": "markdown"},
        path="/render")
    assert status == 200
    assert_html_document(headers, body)
    title, og_title, og_desc, _ = head_info(parse(body))
    assert title == "TextDrop - Preview"
    assert og_title == "TextDrop"
    assert og_desc == "Just a quick note about the deployment schedule."


def test_render_with_heading_json(server):
    src = "# Release Notes\n\nVersion two is **out**.\n\n## Changes\n"
    status, headers, body = post_json(server, {"body": src, "mode": "markdown"}, path="/render")
    assert status == 200
    assert_html_document(headers, body)
    tree = parse(body)
    title, og_title, og_desc, _ = head_info(tree)
    assert title == "Release Notes - Preview"
    assert og_title == "Release Notes"
    assert og_desc == "Version two is out."
    h1 = [h for h in tree.find_all("h1") if h.attrs.get("id") == "release-notes"]
    assert h1 and norm(h1[0].text()) == "Release Notes"
    assert any(s.tag == "strong" and s.text() == "out" for s in tree.iter())


def test_render_form_markdown(server):
    status, headers, body = post_form(
        server, {"content": "# Form Title\n\n{{ toc }}\n\n## Part\n", "mode": "markdown"},
        path="/render")
    assert status == 200
    assert_html_document(headers, body)
    tree = parse(body)
    title, og_title, og_desc, _ = head_info(tree)
    assert title == "Form Title - Preview"
    assert og_title == "Form Title"
    assert og_desc == ""
    assert toc_of(tree) == [("#form-title", "Form Title", [("#part", "Part", [])])]


def test_render_plain_text(server):
    src = "# not heading <b>x</b>"
    status, headers, body = post_form(server, {"content": src}, path="/render")
    assert status == 200
    assert_html_document(headers, body)
    tree = parse(body)
    title, og_title, og_desc, _ = head_info(tree)
    assert title == "TextDrop - Preview"
    assert og_title == "TextDrop"
    assert og_desc == ""
    assert "# not heading <b>x</b>" in tree.text()
    assert not tree.find_all("b")


def test_render_does_not_redirect_or_persist(server):
    status, headers, body = post_json(
        server, {"body": "# Ephemeral\n\ncontent", "mode": "markdown"}, path="/render")
    assert status == 200
    assert "location" not in headers
    # A stored note still works normally and gets its own ID.
    note_id = note_id_from(post_json(server, {"body": "stored", "mode": ""}))
    status, _, raw = server.get(f"/n/{note_id}/text")
    assert status == 200 and raw == b"stored"


@pytest.mark.parametrize("content", ["", "   ", "\n\t \n"])
def test_render_blank_content_rejected(server, content):
    status, headers, body = post_json(server, {"body": content, "mode": "markdown"}, path="/render")
    assert status == 400
    assert_html_document(headers, body)
    status, headers, body = post_form(server, {"content": content}, path="/render")
    assert status == 400
    assert_html_document(headers, body)


def test_render_missing_body_rejected(server):
    status, headers, body = post_json(server, {"mode": "markdown"}, path="/render")
    assert status == 400
    assert_html_document(headers, body)


@pytest.mark.parametrize("mode", ["code", "MARKDOWN", "md"])
def test_render_unsupported_mode_rejected(server, mode):
    status, headers, body = post_json(server, {"body": "x", "mode": mode}, path="/render")
    assert status == 400
    assert_html_document(headers, body)
    status, headers, body = post_form(server, {"content": "x", "mode": mode}, path="/render")
    assert status == 400
    assert_html_document(headers, body)


def test_render_invalid_utf8_rejected(server):
    status, headers, body = server.request(
        "POST", "/render", body=b'{"body": "\xff\xfe bad", "mode": "markdown"}',
        headers={"Content-Type": "application/json"})
    assert status == 400
    assert_html_document(headers, body)
    status, headers, body = server.post_form("/render", b"content=%FF%FE&mode=markdown")
    assert status == 400
    assert_html_document(headers, body)


@pytest.mark.parametrize("ctype", ["text/plain", "multipart/form-data; boundary=x", "application/xml"])
def test_render_unsupported_content_type_rejected(server, ctype):
    status, headers, body = server.request(
        "POST", "/render", body=b"content=hello", headers={"Content-Type": ctype})
    assert status == 400
    assert_html_document(headers, body)


def test_render_missing_content_type_rejected(server):
    status, headers, body = server.request("POST", "/render", body=b"content=hello")
    assert status == 400
    assert_html_document(headers, body)


def test_get_render_is_404(server):
    status, headers, body = server.get("/render")
    assert status == 404
    assert_html_document(headers, body)
