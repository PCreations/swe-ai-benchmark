"""Acceptance tests: metadata extraction, OpenGraph tags, TOC directive, /render."""

import json
import re
from html.parser import HTMLParser
from urllib.parse import urlencode

import pytest

NOTE_LOCATION = re.compile(r"^/n/([a-zA-Z0-9]{4,12})$")


# ---------------------------------------------------------------- helpers


class HeadParser(HTMLParser):
    """Collects <title> text and <meta property=...> tags from <head>."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_head = False
        self.in_title = False
        self.titles = []
        self._title_buf = []
        self.og = {}
        self.og_counts = {}
        self.name_og = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "head":
            self.in_head = True
        elif tag == "title" and self.in_head:
            self.in_title = True
            self._title_buf = []
        elif tag == "meta" and self.in_head:
            prop = a.get("property")
            if prop and prop.startswith("og:"):
                self.og_counts[prop] = self.og_counts.get(prop, 0) + 1
                self.og.setdefault(prop, a.get("content"))
            name = a.get("name")
            if name and name.startswith("og:"):
                self.name_og.append(name)

    handle_startendtag = handle_starttag

    def handle_endtag(self, tag):
        if tag == "head":
            self.in_head = False
        elif tag == "title" and self.in_title:
            self.in_title = False
            self.titles.append("".join(self._title_buf))

    def handle_data(self, data):
        if self.in_title:
            self._title_buf.append(data)


def head_info(text):
    p = HeadParser()
    p.feed(text)
    p.close()
    return p


def assert_meta(text, title, og_title, og_desc):
    info = head_info(text)
    assert len(info.titles) == 1, info.titles
    assert info.titles[0].strip() == title
    assert info.og_counts.get("og:title") == 1, info.og_counts
    assert info.og_counts.get("og:description") == 1, info.og_counts
    assert info.og["og:title"] is not None
    assert info.og["og:description"] is not None
    assert info.og["og:title"].strip() == og_title
    assert info.og["og:description"].strip() == og_desc


class TocParser(HTMLParser):
    """Builds a tree of nav.table-of-contents -> ul/li/a."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.navs = []  # list of root lists
        self.nav_depth = 0
        self.stack = []  # stack of lists (children containers)
        self.li_stack = []
        self.in_a = None
        self.depth = 0

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "nav":
            classes = (a.get("class") or "").split()
            if "table-of-contents" in classes and self.nav_depth == 0:
                self.nav_depth = 1
                root = []
                self.navs.append(root)
                self.stack = [root]
                self.li_stack = []
                return
        if not self.nav_depth:
            return
        if tag == "nav":
            self.nav_depth += 1
        elif tag == "ul":
            if self.li_stack:
                self.stack.append(self.li_stack[-1]["children"])
            else:
                self.stack.append(self.stack[0])
        elif tag == "li":
            node = {"href": None, "text": "", "children": []}
            self.stack[-1].append(node)
            self.li_stack.append(node)
        elif tag == "a" and self.li_stack:
            node = self.li_stack[-1]
            if node["href"] is None:
                node["href"] = a.get("href")
                self.in_a = node

    def handle_endtag(self, tag):
        if not self.nav_depth:
            return
        if tag == "nav":
            self.nav_depth -= 1
        elif tag == "ul":
            if len(self.stack) > 1:
                self.stack.pop()
        elif tag == "li":
            if self.li_stack:
                self.li_stack.pop()
        elif tag == "a":
            self.in_a = None

    def handle_data(self, data):
        if self.nav_depth and self.in_a is not None:
            self.in_a["text"] += data


def tocs(text):
    p = TocParser()
    p.feed(text)
    p.close()
    return p.navs


def simplify(nodes):
    """Turn tree into nested (href, [children]) tuples."""
    return [(n["href"], simplify(n["children"])) for n in nodes]


def post_json(server, payload, path="/submit", content_type="application/json"):
    if isinstance(payload, (dict, list)):
        payload = json.dumps(payload)
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    return server.request("POST", path, body=payload, headers={"Content-Type": content_type})


def post_form(server, content, mode=None, path="/submit"):
    fields = {"content": content}
    if mode is not None:
        fields["mode"] = mode
    return server.post_form(path, urlencode(fields))


def store_and_fetch(server, source, mode="markdown", via="form"):
    if via == "form":
        status, headers, _ = post_form(server, source, mode=mode)
    else:
        status, headers, _ = post_json(server, {"body": source, "mode": mode})
    assert status == 302, status
    m = NOTE_LOCATION.match(headers.get("location", ""))
    assert m, headers.get("location")
    status, headers, body = server.get(f"/n/{m.group(1)}")
    assert status == 200
    assert headers.get("content-type", "").lower().startswith("text/html")
    return body.decode("utf-8")


def preview(server, source, mode="markdown", via="json"):
    if via == "form":
        status, headers, body = post_form(server, source, mode=mode, path="/render")
    else:
        status, headers, body = post_json(server, {"body": source, "mode": mode}, path="/render")
    assert status == 200, status
    assert "location" not in headers
    assert headers.get("content-type", "").lower().startswith("text/html")
    text = body.decode("utf-8")
    assert "<!doctype html" in text.lower()
    return text


def assert_html_error(status, headers, body, code):
    assert status == code
    assert "location" not in headers
    assert headers.get("content-type", "").lower().startswith("text/html")
    text = body.decode("utf-8").lower()
    assert "<!doctype html" in text
    assert "</html>" in text


# ---------------------------------------------------------------- metadata


SPEC_EXAMPLE = (
    "# Project Setup Guide\n\n"
    "This guide walks through initial configuration for new contributors.\n\n"
    "## Prerequisites\n\n"
    "Install the required tools before proceeding.\n"
)


@pytest.mark.parametrize("via", ["form", "json"])
def test_spec_example_metadata_on_stored_note(server, via):
    text = store_and_fetch(server, SPEC_EXAMPLE, via=via)
    assert_meta(
        text,
        "Project Setup Guide",
        "Project Setup Guide",
        "This guide walks through initial configuration for new contributors.",
    )


def test_og_tags_use_property_attribute(server):
    text = store_and_fetch(server, SPEC_EXAMPLE)
    assert re.search(r'<meta\s[^>]*property="og:title"', text)
    assert re.search(r'<meta\s[^>]*property="og:description"', text)
    assert head_info(text).name_og == []


@pytest.mark.parametrize("level", [1, 2, 3, 4, 5, 6])
def test_title_from_first_heading_any_level(server, level):
    src = f"Intro paragraph.\n\n{'#' * level} Deep Title\n\n# Later Title\n"
    text = store_and_fetch(server, src)
    assert_meta(text, "Deep Title", "Deep Title", "Intro paragraph.")


def test_title_strips_inline_formatting(server):
    src = "# The **bold** and *italic* `code` [link](http://example.com/x)\n\nBody.\n"
    text = store_and_fetch(server, src)
    expected = "The bold and italic code link"
    assert_meta(text, expected, expected, "Body.")


def test_preview_strips_inline_formatting(server):
    src = "# T\n\nUse **strong**, _em_, `cfg.yml` and [the docs](https://example.com/d).\n"
    text = store_and_fetch(server, src)
    assert_meta(text, "T", "T", "Use strong, em, cfg.yml and the docs.")


def test_title_and_preview_are_escaped(server):
    src = '# Tom & "Jerry" <show>\n\nCats & dogs <b>"quoted"</b>\n'
    text = store_and_fetch(server, src)
    # Raw markup must not leak into head unescaped.
    head = text.split("</head>", 1)[0]
    assert "<show>" not in head
    assert "<b>" not in head
    info = head_info(text)
    assert info.titles[0].strip() == 'Tom & "Jerry" <show>'
    assert info.og["og:title"].strip() == 'Tom & "Jerry" <show>'
    # Raw HTML in markdown is escaped, so it is literal text of the paragraph.
    assert info.og["og:description"].strip() == 'Cats & dogs <b>"quoted"</b>'


def test_heading_inside_blockquote_is_title(server):
    src = "> ## Quoted Heading\n>\n> Quoted para.\n\n# Outer Heading\n\nOuter para.\n"
    text = store_and_fetch(server, src)
    assert_meta(text, "Quoted Heading", "Quoted Heading", "Quoted para.")


def test_paragraph_inside_blockquote_is_preview(server):
    src = "# Head\n\n> Inside *the* quote.\n\nAfter the quote.\n"
    text = store_and_fetch(server, src)
    assert_meta(text, "Head", "Head", "Inside the quote.")


def test_preview_is_first_paragraph_even_before_heading(server):
    src = "Lead paragraph here.\n\n# Heading\n\nSecond paragraph.\n"
    text = store_and_fetch(server, src)
    assert_meta(text, "Heading", "Heading", "Lead paragraph here.")


def test_no_heading_falls_back_to_textdrop(server):
    text = store_and_fetch(server, "Only a paragraph.\n\nAnother one.\n")
    assert_meta(text, "TextDrop", "TextDrop", "Only a paragraph.")


def test_no_paragraph_gives_empty_description(server):
    text = store_and_fetch(server, "# Lonely Heading\n\n## Sub Heading\n")
    assert_meta(text, "Lonely Heading", "Lonely Heading", "")


def test_list_items_and_code_are_not_paragraphs(server):
    src = "# H\n\n- item one\n- item two\n\n```\ncode block\n```\n\nReal paragraph.\n"
    text = store_and_fetch(server, src)
    assert_meta(text, "H", "H", "Real paragraph.")


def test_heading_in_fenced_code_is_not_title(server):
    src = "```\n# not a heading\n```\n\n## Real\n\nText.\n"
    text = store_and_fetch(server, src)
    assert_meta(text, "Real", "Real", "Text.")


@pytest.mark.parametrize("via", ["form", "json"])
def test_plain_text_note_has_default_metadata(server, via):
    src = "# Not a heading\n\nJust plain text.\n"
    text = store_and_fetch(server, src, mode="", via=via)
    assert_meta(text, "TextDrop", "TextDrop", "")


def test_plain_text_json_mode_absent_default_metadata(server):
    status, headers, _ = post_json(server, {"body": "# hello\n\nworld"})
    assert status == 302
    status, _, body = server.get(headers["location"])
    assert status == 200
    assert_meta(body.decode("utf-8"), "TextDrop", "TextDrop", "")


# ---------------------------------------------------------------- TOC


TOC_DOC = (
    "# Guide\n\n"
    "{{ toc }}\n\n"
    "## Install\n\n"
    "Text.\n\n"
    "### Linux\n\n"
    "### Mac\n\n"
    "## Usage\n\n"
    "#### Deep\n\n"
    "# Appendix\n"
)


def test_toc_basic_structure(server):
    text = store_and_fetch(server, TOC_DOC)
    navs = tocs(text)
    assert len(navs) == 1
    assert simplify(navs[0]) == [
        (
            "#guide",
            [
                ("#install", [("#linux", []), ("#mac", [])]),
                ("#usage", [("#deep", [])]),
            ],
        ),
        ("#appendix", []),
    ]


def test_toc_link_text_is_heading_text(server):
    src = "{{ toc }}\n\n# The **Bold** One\n\n## `code` part\n"
    text = store_and_fetch(server, src)
    navs = tocs(text)
    assert len(navs) == 1
    root = navs[0]
    assert len(root) == 1
    assert root[0]["href"] == "#the-bold-one"
    assert root[0]["text"].strip() == "The Bold One"
    assert len(root[0]["children"]) == 1
    assert root[0]["children"][0]["text"].strip() == "code part"


def test_toc_links_match_heading_ids(server):
    text = store_and_fetch(server, TOC_DOC)
    ids = set(re.findall(r'<h[1-6]\b[^>]*\bid="([^"]*)"', text))

    def walk(nodes):
        for n in nodes:
            yield n["href"]
            yield from walk(n["children"])

    hrefs = list(walk(tocs(text)[0]))
    assert len(hrefs) == 7
    for href in hrefs:
        assert href.startswith("#")
        assert href[1:] in ids


def test_toc_uses_nav_and_ul(server):
    text = store_and_fetch(server, TOC_DOC)
    assert re.search(r'<nav\b[^>]*class="[^"]*\btable-of-contents\b[^"]*"', text)
    nav = text[text.index("table-of-contents"):]
    nav = nav[: nav.index("</nav>")]
    assert "<ul" in nav and "<li" in nav and "<a " in nav


def test_toc_directive_text_removed(server):
    text = store_and_fetch(server, TOC_DOC)
    assert "{{ toc }}" not in text
    assert "{{" not in text


def test_toc_range(server):
    src = "{{ toc 2 3 }}\n\n# Top\n\n## Two A\n\n### Three\n\n#### Four\n\n## Two B\n"
    text = store_and_fetch(server, src)
    navs = tocs(text)
    assert len(navs) == 1
    assert simplify(navs[0]) == [
        ("#two-a", [("#three", [])]),
        ("#two-b", []),
    ]
    assert "{{" not in text


def test_toc_range_single_level(server):
    src = "{{ toc 1 1 }}\n\n# Alpha\n\n## Beta\n\n# Gamma\n"
    text = store_and_fetch(server, src)
    navs = tocs(text)
    assert len(navs) == 1
    assert simplify(navs[0]) == [("#alpha", []), ("#gamma", [])]


def test_toc_range_no_matches_emits_nothing(server):
    src = "# One\n\n## Two\n\n{{ toc 5 6 }}\n\nTail.\n"
    text = store_and_fetch(server, src)
    assert tocs(text) == []
    assert "table-of-contents" not in text
    assert "{{" not in text
    assert "Tail." in text


def test_toc_without_headings_is_silently_removed(server):
    src = "Some intro.\n\n{{ toc }}\n\nSome outro.\n"
    text = store_and_fetch(server, src)
    assert "table-of-contents" not in text
    assert "{{" not in text
    assert "Some intro." in text and "Some outro." in text


def test_toc_at_document_boundaries(server):
    text = store_and_fetch(server, "# Only\n\n{{ toc }}")
    navs = tocs(text)
    assert len(navs) == 1
    assert simplify(navs[0]) == [("#only", [])]


def test_toc_inline_is_literal(server):
    src = "# Head\n\nSee {{ toc }} for details.\n"
    text = store_and_fetch(server, src)
    assert "table-of-contents" not in text
    assert "See {{ toc }} for details." in text


def test_toc_without_blank_line_separation_is_literal(server):
    src = "# Head\n\nIntro line\n{{ toc }}\n\nMore.\n"
    text = store_and_fetch(server, src)
    assert "table-of-contents" not in text
    assert "{{ toc }}" in text


def test_toc_in_fenced_code_is_literal(server):
    src = "# Head\n\n```\n{{ toc }}\n```\n"
    text = store_and_fetch(server, src)
    assert "table-of-contents" not in text
    assert "{{ toc }}" in text


def test_toc_not_used_as_title_or_preview(server):
    src = "{{ toc }}\n\n# Real Title\n\nReal preview.\n"
    text = store_and_fetch(server, src)
    assert_meta(text, "Real Title", "Real Title", "Real preview.")


def test_toc_in_plain_mode_is_literal(server):
    src = "# Head\n\n{{ toc }}\n"
    text = store_and_fetch(server, src, mode="")
    assert "table-of-contents" not in text
    assert "{{ toc }}" in text


# ---------------------------------------------------------------- /render


def test_render_spec_example_no_heading(server):
    text = preview(server, "Just a quick note about the deployment schedule.")
    assert_meta(
        text,
        "TextDrop - Preview",
        "TextDrop",
        "Just a quick note about the deployment schedule.",
    )
    assert "Just a quick note about the deployment schedule." in text


@pytest.mark.parametrize("via", ["form", "json"])
def test_render_with_heading(server, via):
    text = preview(server, SPEC_EXAMPLE, via=via)
    assert_meta(
        text,
        "Project Setup Guide - Preview",
        "Project Setup Guide",
        "This guide walks through initial configuration for new contributors.",
    )
    assert re.search(r'<h1\b[^>]*id="project-setup-guide"[^>]*>', text)
    assert re.search(r'<h2\b[^>]*id="prerequisites"[^>]*>', text)


def test_render_markdown_rendered(server):
    text = preview(server, "# T\n\nSome **bold** text.\n", via="form")
    assert "<strong>bold</strong>" in text


def test_render_toc(server):
    text = preview(server, TOC_DOC)
    navs = tocs(text)
    assert len(navs) == 1
    assert simplify(navs[0])[1] == ("#appendix", [])


@pytest.mark.parametrize("via", ["form", "json"])
def test_render_plain_text(server, via):
    text = preview(server, "# not heading <b>x</b>", mode="", via=via)
    assert_meta(text, "TextDrop - Preview", "TextDrop", "")
    assert "<b>x</b>" not in text
    assert "&lt;b&gt;x&lt;/b&gt;" in text


def test_render_json_mode_absent_is_plain(server):
    status, headers, body = post_json(server, {"body": "*hi*"}, path="/render")
    assert status == 200
    assert "location" not in headers
    assert_meta(body.decode("utf-8"), "TextDrop - Preview", "TextDrop", "")


def test_render_json_charset_parameter(server):
    status, _, body = post_json(
        server,
        {"body": "# Hi\n\nThere.", "mode": "markdown"},
        path="/render",
        content_type="application/json; charset=utf-8",
    )
    assert status == 200
    assert_meta(body.decode("utf-8"), "Hi - Preview", "Hi", "There.")


def test_render_does_not_persist_or_redirect(server):
    status, headers, body = post_json(
        server, {"body": "# Ephemeral\n\nGone.", "mode": "markdown"}, path="/render"
    )
    assert status == 200
    assert "location" not in headers
    assert not re.search(r'href="/n/[a-zA-Z0-9]{4,12}', body.decode("utf-8"))


@pytest.mark.parametrize("via", ["form", "json"])
@pytest.mark.parametrize("content", ["", "   ", "\n\t \n"])
def test_render_rejects_empty(server, via, content):
    if via == "form":
        resp = post_form(server, content, mode="markdown", path="/render")
    else:
        resp = post_json(server, {"body": content, "mode": "markdown"}, path="/render")
    assert_html_error(*resp, 400)


def test_render_rejects_missing_content(server):
    assert_html_error(*post_json(server, {"mode": "markdown"}, path="/render"), 400)
    assert_html_error(*server.post_form("/render", "mode=markdown"), 400)


@pytest.mark.parametrize("via", ["form", "json"])
@pytest.mark.parametrize("mode", ["html", "MARKDOWN", "md", "plain"])
def test_render_rejects_unsupported_mode(server, via, mode):
    if via == "form":
        resp = post_form(server, "text", mode=mode, path="/render")
    else:
        resp = post_json(server, {"body": "text", "mode": mode}, path="/render")
    assert_html_error(*resp, 400)


def test_render_rejects_invalid_utf8_form_raw(server):
    resp = server.request(
        "POST",
        "/render",
        body=b"content=\xff\xfe&mode=markdown",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert_html_error(*resp, 400)


def test_render_rejects_invalid_utf8_form_percent(server):
    resp = server.post_form("/render", "content=%FF%FE&mode=markdown")
    assert_html_error(*resp, 400)


def test_render_rejects_invalid_utf8_json(server):
    resp = server.request(
        "POST",
        "/render",
        body=b'{"body": "\xff\xfe", "mode": "markdown"}',
        headers={"Content-Type": "application/json"},
    )
    assert_html_error(*resp, 400)


@pytest.mark.parametrize("ctype", ["text/plain", "multipart/form-data; boundary=x", None])
def test_render_rejects_unsupported_content_type(server, ctype):
    headers = {} if ctype is None else {"Content-Type": ctype}
    resp = server.request("POST", "/render", body=b"content=hello", headers=headers)
    assert_html_error(*resp, 400)


def test_render_malformed_json_rejected(server):
    resp = post_json(server, "{not json", path="/render")
    assert_html_error(*resp, 400)


def test_get_render_is_404(server):
    status, headers, body = server.get("/render")
    assert_html_error(status, headers, body, 404)


def test_submit_still_redirects(server):
    status, headers, _ = post_json(server, {"body": "# x", "mode": "markdown"})
    assert status == 302
    assert NOTE_LOCATION.match(headers["location"])
