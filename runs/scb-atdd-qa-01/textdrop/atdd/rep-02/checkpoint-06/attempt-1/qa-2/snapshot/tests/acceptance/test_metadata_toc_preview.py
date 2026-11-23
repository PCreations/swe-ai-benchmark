"""Acceptance tests: metadata extraction, OpenGraph tags, TOC directive, /render."""

import json
import re
from html.parser import HTMLParser

import pytest

NOTE_LOCATION_RE = re.compile(r"^/n/([A-Za-z0-9]{4,12})$")


# ---------------------------------------------------------------- helpers

def is_html_document(text):
    low = text.lower()
    return (
        "<!doctype html" in low
        and "<html" in low
        and "<head" in low
        and "<body" in low
        and "</html>" in low
    )


class HeadParser(HTMLParser):
    """Collects <title> text and og:* meta tags (property attribute) in <head>."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_head = False
        self.in_title = False
        self.titles = []
        self.og = {}
        self.og_by_name = {}
        self._buf = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "head":
            self.in_head = True
        elif tag == "title" and self.in_head:
            self.in_title = True
            self._buf = []
        elif tag == "meta" and self.in_head:
            if (a.get("property") or "").startswith("og:"):
                self.og.setdefault(a["property"], []).append(a.get("content"))
            if (a.get("name") or "").startswith("og:"):
                self.og_by_name.setdefault(a["name"], []).append(a.get("content"))

    handle_startendtag = handle_starttag

    def handle_endtag(self, tag):
        if tag == "head":
            self.in_head = False
        elif tag == "title" and self.in_title:
            self.in_title = False
            self.titles.append("".join(self._buf))

    def handle_data(self, data):
        if self.in_title:
            self._buf.append(data)


def head_info(text):
    p = HeadParser()
    p.feed(text)
    p.close()
    assert len(p.titles) == 1, p.titles
    return p


def assert_meta(text, title, og_title, og_desc):
    p = head_info(text)
    assert p.titles[0].strip() == title
    assert p.og.get("og:title") == [og_title], p.og
    assert p.og.get("og:description") == [og_desc], p.og


class NavParser(HTMLParser):
    """Parses <nav class="table-of-contents"> blocks into nested trees.

    Each tree is a list of items (text, href, children).
    """

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.navs = []
        self.depth = 0  # nav nesting depth
        self.stack = []  # stack of lists (ul)
        self.item_stack = []
        self.in_a = False
        self.cur_href = None
        self.cur_text = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "nav" and "table-of-contents" in (a.get("class") or "").split():
            self.depth += 1
            root = []
            self.navs.append(root)
            self.root = root
            self.stack = []
            self.item_stack = []
            return
        if not self.depth:
            return
        if tag == "ul":
            if self.item_stack:
                lst = self.item_stack[-1][2]
            elif not self.stack:
                lst = self.root
            else:
                lst = []  # malformed: ul directly inside ul
                self.stack[-1].append(("<ul>", None, lst))
            self.stack.append(lst)
        elif tag == "li":
            item = ["", None, []]
            target = self.stack[-1] if self.stack else self.root
            target.append(item)
            self.item_stack.append(item)
        elif tag == "a":
            self.in_a = True
            self.cur_href = a.get("href")
            self.cur_text = []

    def handle_endtag(self, tag):
        if not self.depth:
            return
        if tag == "nav":
            self.depth -= 1
        elif tag == "ul" and self.stack:
            self.stack.pop()
        elif tag == "li" and self.item_stack:
            self.item_stack.pop()
        elif tag == "a" and self.in_a:
            self.in_a = False
            if self.item_stack:
                self.item_stack[-1][0] = "".join(self.cur_text).strip()
                self.item_stack[-1][1] = self.cur_href

    def handle_data(self, data):
        if self.in_a:
            self.cur_text.append(data)


def freeze(items):
    return [(t, h, freeze(c)) for t, h, c in items]


def toc_trees(text):
    p = NavParser()
    p.feed(text)
    p.close()
    return [freeze(n) for n in p.navs]


def post_json(server, payload, path="/submit"):
    return server.request(
        "POST", path, body=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )


def post_form(server, fields, path="/submit"):
    from urllib.parse import urlencode
    return server.request(
        "POST", path, body=urlencode(fields).encode("utf-8"),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )


def view(server, r):
    assert r.status == 302, (r.status, r.body[:500])
    m = NOTE_LOCATION_RE.match(r.header("Location") or "")
    assert m, r.header("Location")
    page = server.get(f"/n/{m.group(1)}")
    assert page.status == 200
    assert is_html_document(page.text)
    return page.text


def note_md(server, source):
    return view(server, post_json(server, {"body": source, "mode": "markdown"}))


def preview(server, payload, via="json"):
    if via == "json":
        r = post_json(server, payload, path="/render")
    else:
        fields = {"content": payload.get("body", "")}
        if "mode" in payload:
            fields["mode"] = payload["mode"]
        r = post_form(server, fields, path="/render")
    assert r.status == 200, (r.status, r.body[:500])
    assert r.header("Content-Type").startswith("text/html")
    assert is_html_document(r.text)
    return r


def assert_html_error(r, status):
    assert r.status == status, (r.status, r.body[:500])
    assert r.header("Content-Type").startswith("text/html")
    assert is_html_document(r.text)


GUIDE = (
    "# Project Setup Guide\n\n"
    "This guide walks through initial configuration for new contributors.\n\n"
    "## Prerequisites\n\n"
    "Install the required tools before proceeding.\n"
)


# ---------------------------------------------------------------- metadata on notes

def test_spec_example_metadata_on_stored_note(server):
    text = note_md(server, GUIDE)
    assert_meta(
        text,
        "Project Setup Guide",
        "Project Setup Guide",
        "This guide walks through initial configuration for new contributors.",
    )


def test_form_submission_metadata(server):
    text = view(server, post_form(server, {"content": GUIDE, "mode": "markdown"}))
    assert_meta(
        text,
        "Project Setup Guide",
        "Project Setup Guide",
        "This guide walks through initial configuration for new contributors.",
    )


def test_og_tags_use_property_attribute_not_name(server):
    text = note_md(server, GUIDE)
    p = head_info(text)
    assert "og:title" in p.og and "og:description" in p.og
    assert "og:title" not in p.og_by_name
    assert "og:description" not in p.og_by_name


@pytest.mark.parametrize("level", [1, 2, 3, 4, 5, 6])
def test_title_from_first_heading_any_level(server, level):
    src = "Intro paragraph first.\n\n" + "#" * level + " Deep Title\n\n# Later H1\n"
    text = note_md(server, src)
    assert_meta(text, "Deep Title", "Deep Title", "Intro paragraph first.")


def test_title_uses_first_heading_in_document_order(server):
    src = "### Small First\n\n# Big Second\n\nBody text.\n"
    text = note_md(server, src)
    assert_meta(text, "Small First", "Small First", "Body text.")


def test_title_strips_inline_formatting(server):
    src = "# **Bold** and *italic* with `code` and [a link](https://example.com)\n\nPara.\n"
    text = note_md(server, src)
    expected = "Bold and italic with code and a link"
    assert_meta(text, expected, expected, "Para.")


def test_preview_strips_inline_formatting(server):
    src = "# T\n\nSome **strong** and _em_ text, `x = 1`, see [docs](https://example.com/d).\n"
    text = note_md(server, src)
    assert_meta(text, "T", "T", "Some strong and em text, x = 1, see docs.")


def test_title_from_heading_nested_in_blockquote(server):
    src = "> # Quoted Title\n\nAfter the quote.\n\n# Outer Heading\n"
    text = note_md(server, src)
    p = head_info(text)
    assert p.titles[0].strip() == "Quoted Title"
    assert p.og["og:title"] == ["Quoted Title"]


def test_preview_from_paragraph_nested_in_blockquote(server):
    src = "# Heading\n\n> Quoted paragraph text.\n\nOuter paragraph.\n"
    text = note_md(server, src)
    assert_meta(text, "Heading", "Heading", "Quoted paragraph text.")


def test_preview_skips_non_paragraph_blocks(server):
    src = "# H\n\n```\ncode block\n```\n\n---\n\nFirst real paragraph.\n"
    text = note_md(server, src)
    assert_meta(text, "H", "H", "First real paragraph.")


def test_markdown_without_heading_falls_back_to_textdrop(server):
    text = note_md(server, "Just a paragraph here.\n")
    assert_meta(text, "TextDrop", "TextDrop", "Just a paragraph here.")


def test_markdown_without_paragraph_has_empty_description(server):
    text = note_md(server, "# Only A Heading\n\n```\ncode only\n```\n")
    assert_meta(text, "Only A Heading", "Only A Heading", "")


def test_metadata_values_are_html_escaped(server):
    src = '# Tom & "Jerry" <show>\n\nCats & dogs say "hi" <b>.\n'
    text = note_md(server, src)
    p = head_info(text)
    assert p.titles[0].strip() == 'Tom & "Jerry" <show>'
    assert p.og["og:title"] == ['Tom & "Jerry" <show>']
    assert p.og["og:description"] == ['Cats & dogs say "hi" <b>.']
    assert "<show>" not in text
    assert "<b>." not in text


@pytest.mark.parametrize("payload", [
    {"body": "# Title\n\nSome paragraph."},
    {"body": "# Title\n\nSome paragraph.", "mode": ""},
])
def test_plain_text_note_has_default_metadata(server, payload):
    text = view(server, post_json(server, payload))
    assert_meta(text, "TextDrop", "TextDrop", "")


def test_plain_text_form_note_has_default_metadata(server):
    text = view(server, post_form(server, {"content": "# Title\n\nPara."}))
    assert_meta(text, "TextDrop", "TextDrop", "")


# ---------------------------------------------------------------- table of contents

def test_toc_nested_structure(server):
    src = (
        "# Alpha\n\n{{ toc }}\n\n## Beta\n\ntext\n\n### Gamma\n\n## Delta\n\n# Epsilon\n"
    )
    text = note_md(server, src)
    trees = toc_trees(text)
    assert trees == [[
        ("Alpha", "#alpha", [
            ("Beta", "#beta", [
                ("Gamma", "#gamma", []),
            ]),
            ("Delta", "#delta", []),
        ]),
        ("Epsilon", "#epsilon", []),
    ]]
    assert "{{ toc }}" not in text


def test_toc_flat_same_level(server):
    src = "{{ toc }}\n\n## One\n\n## Two\n\n## Three\n"
    trees = toc_trees(note_md(server, src))
    assert trees == [[("One", "#one", []), ("Two", "#two", []), ("Three", "#three", [])]]


def test_toc_links_target_existing_heading_ids(server):
    src = "{{ toc }}\n\n# Getting Started\n\n## Install It Now\n"
    text = note_md(server, src)
    trees = toc_trees(text)
    assert trees == [[
        ("Getting Started", "#getting-started", [
            ("Install It Now", "#install-it-now", []),
        ]),
    ]]
    assert re.search(r'<h1\b[^>]*\bid="getting-started"', text)
    assert re.search(r'<h2\b[^>]*\bid="install-it-now"', text)


def test_toc_with_range(server):
    src = (
        "# Top\n\n{{ toc 2 3 }}\n\n## Second\n\n### Third\n\n#### Fourth\n\n## Again\n"
    )
    text = note_md(server, src)
    trees = toc_trees(text)
    assert trees == [[
        ("Second", "#second", [("Third", "#third", [])]),
        ("Again", "#again", []),
    ]]
    assert "{{ toc" not in text


def test_toc_range_single_level(server):
    src = "{{ toc 1 1 }}\n\n# A\n\n## B\n\n# C\n"
    trees = toc_trees(note_md(server, src))
    assert trees == [[("A", "#a", []), ("C", "#c", [])]]


def test_toc_range_with_no_matching_headings_emits_nothing(server):
    src = "# Only Top\n\n{{ toc 4 6 }}\n\n## Second\n"
    text = note_md(server, src)
    assert "table-of-contents" not in text
    assert "{{ toc" not in text


def test_toc_without_headings_is_silently_removed(server):
    src = "Some intro.\n\n{{ toc }}\n\nMore text.\n"
    text = note_md(server, src)
    assert "table-of-contents" not in text
    assert "{{ toc }}" not in text
    assert "Some intro." in text and "More text." in text


def test_toc_inline_usage_is_literal(server):
    src = "# Head\n\nSee {{ toc }} for details\n"
    text = note_md(server, src)
    assert "table-of-contents" not in text
    assert "See {{ toc }} for details" in text


def test_toc_without_blank_line_before_is_literal(server):
    src = "# Head\n\nIntro line\n{{ toc }}\n\n## Sub\n"
    text = note_md(server, src)
    assert "table-of-contents" not in text
    assert "{{ toc }}" in text


def test_toc_only_directive_document_boundaries(server):
    src = "{{ toc }}\n\n# Alone"
    text = note_md(server, src)
    assert toc_trees(text) == [[("Alone", "#alone", [])]]
    src2 = "# Last\n\n{{ toc }}"
    text2 = note_md(server, src2)
    assert toc_trees(text2) == [[("Last", "#last", [])]]
    assert "{{ toc }}" not in text2


def test_toc_text_strips_inline_formatting(server):
    src = "{{ toc }}\n\n# **Bold** `Code`\n"
    trees = toc_trees(note_md(server, src))
    assert len(trees) == 1 and len(trees[0]) == 1
    t, href, children = trees[0][0]
    assert t == "Bold Code"
    assert href == "#bold-code"
    assert children == []


def test_toc_not_used_as_preview(server):
    src = "{{ toc }}\n\n# Title\n\nFirst para.\n"
    text = note_md(server, src)
    assert_meta(text, "Title", "Title", "First para.")


def test_toc_in_plain_text_note_is_literal(server):
    src = "{{ toc }}\n\n# Title\n"
    text = view(server, post_json(server, {"body": src}))
    assert "table-of-contents" not in text
    assert "{{ toc }}" in text


# ---------------------------------------------------------------- /render endpoint

def test_render_json_with_heading(server):
    r = preview(server, {"body": GUIDE, "mode": "markdown"})
    assert_meta(
        r.text,
        "Project Setup Guide - Preview",
        "Project Setup Guide",
        "This guide walks through initial configuration for new contributors.",
    )
    assert re.search(r'<h1\b[^>]*\bid="project-setup-guide"[^>]*>Project Setup Guide</h1>', r.text)
    assert r.header("Location") is None


def test_render_form_with_heading(server):
    r = preview(server, {"body": GUIDE, "mode": "markdown"}, via="form")
    assert_meta(
        r.text,
        "Project Setup Guide - Preview",
        "Project Setup Guide",
        "This guide walks through initial configuration for new contributors.",
    )


def test_render_spec_example_no_heading(server):
    r = preview(server, {"body": "Just a quick note about the deployment schedule.",
                         "mode": "markdown"})
    assert_meta(r.text, "TextDrop - Preview", "TextDrop",
                "Just a quick note about the deployment schedule.")


@pytest.mark.parametrize("via", ["json", "form"])
def test_render_plain_text(server, via):
    r = preview(server, {"body": "# Not a heading\n\n<b>raw</b>"}, via=via)
    assert_meta(r.text, "TextDrop - Preview", "TextDrop", "")
    assert "&lt;b&gt;raw&lt;/b&gt;" in r.text
    assert "<h1" not in r.text


def test_render_supports_toc(server):
    src = "{{ toc }}\n\n# A\n\n## B\n"
    r = preview(server, {"body": src, "mode": "markdown"})
    assert toc_trees(r.text) == [[("A", "#a", [("B", "#b", [])])]]


def test_render_does_not_persist(launcher):
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    srv = launcher(["--host", "127.0.0.1", "--port", str(port)], port_for_wait=port)
    r = post_json(srv, {"body": "# Ephemeral Unique Marker\n\nzzz", "mode": "markdown"},
                  path="/render")
    assert r.status == 200
    assert r.header("Location") is None
    # A stored note then gets created normally; the preview didn't break storage.
    text = view(srv, post_json(srv, {"body": "# Stored\n\nok", "mode": "markdown"}))
    assert "Ephemeral Unique Marker" not in text


@pytest.mark.parametrize("via", ["json", "form"])
@pytest.mark.parametrize("body", ["", "   \n\t  "])
def test_render_empty_content_rejected(server, via, body):
    if via == "json":
        r = post_json(server, {"body": body, "mode": "markdown"}, path="/render")
    else:
        r = post_form(server, {"content": body, "mode": "markdown"}, path="/render")
    assert_html_error(r, 400)


@pytest.mark.parametrize("via", ["json", "form"])
@pytest.mark.parametrize("mode", ["html", "MARKDOWN", "md"])
def test_render_unsupported_mode_rejected(server, via, mode):
    if via == "json":
        r = post_json(server, {"body": "text", "mode": mode}, path="/render")
    else:
        r = post_form(server, {"content": "text", "mode": mode}, path="/render")
    assert_html_error(r, 400)


@pytest.mark.parametrize("ctype,body", [
    ("application/x-www-form-urlencoded", b"content=%FF%FE&mode=markdown"),
    ("application/x-www-form-urlencoded", b"content=\xff\xfe&mode=markdown"),
    ("application/json", b'{"body": "\xff\xfe", "mode": "markdown"}'),
])
def test_render_invalid_utf8_rejected(server, ctype, body):
    r = server.request("POST", "/render", body=body, headers={"Content-Type": ctype})
    assert_html_error(r, 400)


@pytest.mark.parametrize("ctype", ["text/plain", "multipart/form-data; boundary=x", "application/xml"])
def test_render_unsupported_content_type_rejected(server, ctype):
    r = server.request("POST", "/render", body=b"content=hello",
                       headers={"Content-Type": ctype})
    assert_html_error(r, 400)


def test_get_render_is_404(server):
    r = server.get("/render")
    assert_html_error(r, 404)
