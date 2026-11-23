"""Acceptance tests: metadata extraction, OpenGraph tags, {{ toc }} directive, POST /render."""
import json
import re
from html.parser import HTMLParser
from urllib.parse import urlencode

import pytest

NOTE_LOCATION_RE = re.compile(r"^/n/([a-zA-Z0-9]{4,12})$")


# ---------------------------------------------------------------- helpers

class PageParser(HTMLParser):
    """Collects <title>, OpenGraph metas in <head>, and TOC nav structure."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.in_head = False
        self.in_title = False
        self.titles = []
        self._title_buf = []
        self.og = {}  # property -> list of contents (only inside <head>)
        self.og_outside_head = []
        self.name_og = []  # og:* declared via name= instead of property=
        self.navs = []  # list of token lists
        self._nav_depth = 0  # >0 while inside a TOC nav
        self._cur = None
        self._nav_text = []
        self.nav_texts = []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "head":
            self.in_head = True
        elif tag == "title":
            self.in_title = True
            self._title_buf = []
        elif tag == "meta":
            prop = a.get("property")
            if prop and prop.startswith("og:"):
                if self.in_head:
                    self.og.setdefault(prop, []).append(a.get("content"))
                else:
                    self.og_outside_head.append(prop)
            name = a.get("name")
            if name and name.startswith("og:"):
                self.name_og.append(name)
        if tag == "nav":
            if self._nav_depth:
                self._nav_depth += 1
            elif "table-of-contents" in (a.get("class") or "").split():
                self._nav_depth = 1
                self._cur = []
                self._nav_text = []
            return
        if self._nav_depth:
            if tag in ("ul", "li"):
                self._cur.append(tag)
            elif tag == "a":
                self._cur.append("a:" + (a.get("href") or ""))

    def handle_endtag(self, tag):
        if tag == "head":
            self.in_head = False
        elif tag == "title" and self.in_title:
            self.in_title = False
            self.titles.append("".join(self._title_buf))
        if tag == "nav" and self._nav_depth:
            self._nav_depth -= 1
            if self._nav_depth == 0:
                self.navs.append(self._cur)
                self.nav_texts.append("".join(self._nav_text))
                self._cur = None
            return
        if self._nav_depth and tag in ("ul", "li"):
            self._cur.append("/" + tag)

    def handle_data(self, data):
        if self.in_title:
            self._title_buf.append(data)
        if self._nav_depth:
            self._nav_text.append(data)


def parse(text):
    p = PageParser()
    p.feed(text)
    p.close()
    return p


def is_html_document(text):
    lower = text.lower()
    return all(s in lower for s in ("<!doctype html", "<html", "<head", "<body", "</html>"))


def ctype(resp):
    return (resp.header("Content-Type") or "").lower()


def post_json(server, path, payload):
    return server.request(
        "POST", path, body=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )


def post_form(server, path, content, mode=None):
    fields = {"content": content}
    if mode is not None:
        fields["mode"] = mode
    return server.post_form(path, urlencode(fields))


def note_page(server, body, mode="markdown"):
    payload = {"body": body}
    if mode is not None:
        payload["mode"] = mode
    r = post_json(server, "/submit", payload)
    assert r.status == 302, (r.status, r.body)
    m = NOTE_LOCATION_RE.match(r.header("Location") or "")
    assert m, r.header("Location")
    page = server.get(f"/n/{m.group(1)}")
    assert page.status == 200
    assert is_html_document(page.text)
    return page.text


def head_meta(text):
    p = parse(text)
    assert len(p.titles) == 1, p.titles
    assert p.og_outside_head == [], p.og_outside_head
    assert len(p.og.get("og:title", [])) == 1, p.og
    assert len(p.og.get("og:description", [])) == 1, p.og
    return p.titles[0].strip(), p.og["og:title"][0], p.og["og:description"][0]


def toc_navs(text):
    return parse(text).navs


def files_under(path):
    return sorted(str(p.relative_to(path)) for p in path.rglob("*") if p.is_file())


# ---------------------------------------------------------------- metadata on notes

SPEC_EXAMPLE = (
    "# Project Setup Guide\n\n"
    "This guide walks through initial configuration for new contributors.\n\n"
    "## Prerequisites\n\n"
    "Install the required tools before proceeding.\n"
)


def test_spec_example_metadata_and_opengraph(server):
    page = note_page(server, SPEC_EXAMPLE)
    title, og_title, og_desc = head_meta(page)
    assert title == "Project Setup Guide"
    assert og_title == "Project Setup Guide"
    assert og_desc == "This guide walks through initial configuration for new contributors."


def test_spec_example_form_submission(server):
    r = post_form(server, "/submit", SPEC_EXAMPLE, "markdown")
    assert r.status == 302
    page = server.get(r.header("Location")).text
    assert "<title>Project Setup Guide</title>" in page
    assert re.search(r'<meta\s+property="og:title"\s+content="Project Setup Guide"\s*/?>', page), page
    assert re.search(
        r'<meta\s+property="og:description"\s+content="This guide walks through initial '
        r'configuration for new contributors\."\s*/?>', page)


def test_opengraph_uses_property_attribute_not_name(server):
    page = note_page(server, SPEC_EXAMPLE)
    p = parse(page)
    assert p.name_og == []
    assert "og:title" in p.og and "og:description" in p.og


def test_title_from_first_heading_any_level(server):
    page = note_page(server, "Intro paragraph.\n\n### Third Level\n\n# Later Top\n")
    title, og_title, og_desc = head_meta(page)
    assert title == "Third Level"
    assert og_title == "Third Level"
    assert og_desc == "Intro paragraph."


def test_title_strips_inline_formatting(server):
    src = "## Use **bold**, *italic*, `code` and [a link](https://example.com)\n\nBody.\n"
    title, og_title, _ = head_meta(note_page(server, src))
    assert title == "Use bold, italic, code and a link"
    assert og_title == "Use bold, italic, code and a link"


def test_preview_strips_inline_formatting(server):
    src = "# T\n\nSee **the** _docs_ at [the site](https://example.com) and run `make`.\n"
    _, _, og_desc = head_meta(note_page(server, src))
    assert og_desc == "See the docs at the site and run make."


def test_heading_nested_in_blockquote_is_title(server):
    src = "> ## Quoted Heading\n\nAfter the quote.\n\n# Later Heading\n"
    title, og_title, og_desc = head_meta(note_page(server, src))
    assert title == "Quoted Heading"
    assert og_title == "Quoted Heading"


def test_paragraph_nested_in_blockquote_is_preview(server):
    src = "# Heading\n\n> Quoted paragraph text.\n\nRegular paragraph.\n"
    _, _, og_desc = head_meta(note_page(server, src))
    assert og_desc == "Quoted paragraph text."


def test_no_heading_falls_back_to_textdrop(server):
    src = "Just a quick note about the deployment schedule.\n"
    title, og_title, og_desc = head_meta(note_page(server, src))
    assert title == "TextDrop"
    assert og_title == "TextDrop"
    assert og_desc == "Just a quick note about the deployment schedule."


def test_no_paragraph_gives_empty_description(server):
    src = "# Only Heading\n\n- item one\n- item two\n\n```\ncode\n```\n"
    title, og_title, og_desc = head_meta(note_page(server, src))
    assert title == "Only Heading"
    assert og_title == "Only Heading"
    assert og_desc == ""


@pytest.mark.parametrize("mode", [None, ""])
def test_plain_text_note_has_default_metadata(server, mode):
    src = "# Looks Like Heading\n\nAnd a paragraph.\n"
    title, og_title, og_desc = head_meta(note_page(server, src, mode=mode))
    assert title == "TextDrop"
    assert og_title == "TextDrop"
    assert og_desc == ""


def test_plain_text_form_note_has_default_metadata(server):
    r = post_form(server, "/submit", "# Heading\n\nText")
    assert r.status == 302
    title, og_title, og_desc = head_meta(server.get(r.header("Location")).text)
    assert (title, og_title, og_desc) == ("TextDrop", "TextDrop", "")


def test_metadata_special_characters_are_escaped(server):
    src = '# Tom & "Jerry" <b>\n\nFish & <chips> "here"\n'
    page = note_page(server, src)
    title, og_title, og_desc = head_meta(page)
    assert title == 'Tom & "Jerry" <b>'
    assert og_title == 'Tom & "Jerry" <b>'
    assert og_desc == 'Fish & <chips> "here"'
    head = page.split("</head>", 1)[0]
    assert "<b>" not in head and "<chips>" not in head


# ---------------------------------------------------------------- {{ toc }}

def test_toc_basic_nested_structure(server):
    src = (
        "# Alpha\n\n"
        "{{ toc }}\n\n"
        "## Beta\n\n"
        "## Gamma\n\n"
        "### Delta\n\n"
        "# Epsilon\n"
    )
    page = note_page(server, src)
    assert '<nav class="table-of-contents">' in page
    navs = toc_navs(page)
    assert len(navs) == 1
    assert navs[0] == [
        "ul",
        "li", "a:#alpha",
        "ul",
        "li", "a:#beta", "/li",
        "li", "a:#gamma",
        "ul", "li", "a:#delta", "/li", "/ul",
        "/li",
        "/ul",
        "/li",
        "li", "a:#epsilon", "/li",
        "/ul",
    ]
    for word in ("Alpha", "Beta", "Gamma", "Delta", "Epsilon"):
        assert word in parse(page).nav_texts[0]
    assert "{{" not in page and "toc }}" not in page


def test_toc_links_target_heading_ids(server):
    src = "{{ toc }}\n\n# First Part\n\n## Sub **Bold** Part\n"
    page = note_page(server, src)
    assert 'id="first-part"' in page
    assert 'id="sub-bold-part"' in page
    navs = toc_navs(page)
    assert len(navs) == 1
    hrefs = [t for t in navs[0] if t.startswith("a:")]
    assert hrefs == ["a:#first-part", "a:#sub-bold-part"]


def test_toc_at_document_start_and_end(server):
    page = note_page(server, "## One\n\n## Two\n\n{{ toc }}")
    navs = toc_navs(page)
    assert len(navs) == 1
    assert navs[0] == ["ul", "li", "a:#one", "/li", "li", "a:#two", "/li", "/ul"]
    assert "{{ toc }}" not in page


def test_toc_with_level_range(server):
    src = (
        "{{ toc 2 3 }}\n\n"
        "# Top\n\n"
        "## Mid A\n\n"
        "### Low\n\n"
        "#### Deeper\n\n"
        "## Mid B\n"
    )
    page = note_page(server, src)
    navs = toc_navs(page)
    assert len(navs) == 1
    assert navs[0] == [
        "ul",
        "li", "a:#mid-a",
        "ul", "li", "a:#low", "/li", "/ul",
        "/li",
        "li", "a:#mid-b", "/li",
        "/ul",
    ]
    assert "{{" not in page


def test_toc_single_level_range(server):
    page = note_page(server, "# A\n\n## B\n\n{{ toc 1 1 }}\n\n# C\n")
    navs = toc_navs(page)
    assert len(navs) == 1
    assert navs[0] == ["ul", "li", "a:#a", "/li", "li", "a:#c", "/li", "/ul"]


def test_toc_without_headings_emits_nothing(server):
    page = note_page(server, "Some text.\n\n{{ toc }}\n\nMore text.\n")
    assert toc_navs(page) == []
    assert "table-of-contents" not in page
    assert "{{" not in page and "toc }}" not in page
    assert "Some text." in page and "More text." in page


def test_toc_range_matching_no_headings_emits_nothing(server):
    page = note_page(server, "# Only Top\n\n{{ toc 3 6 }}\n\nText.\n")
    assert toc_navs(page) == []
    assert "table-of-contents" not in page
    assert "{{" not in page


def test_toc_inline_usage_is_literal(server):
    page = note_page(server, "# Head\n\nSee {{ toc }} for details\n")
    assert "table-of-contents" not in page
    assert "See {{ toc }} for details" in page


def test_toc_without_blank_line_separation_is_literal(server):
    page = note_page(server, "# Head\n\nIntro line\n{{ toc }}\n\n## Sub\n")
    assert "table-of-contents" not in page
    assert "{{ toc }}" in page


def test_toc_does_not_affect_metadata(server):
    src = "{{ toc }}\n\n# Guide Title\n\nFirst paragraph here.\n\n## Part\n"
    title, og_title, og_desc = head_meta(note_page(server, src))
    assert title == "Guide Title"
    assert og_title == "Guide Title"
    assert og_desc == "First paragraph here."


def test_toc_not_processed_in_plain_text(server):
    page = note_page(server, "# A\n\n{{ toc }}\n", mode=None)
    assert "table-of-contents" not in page
    assert "{{ toc }}" in page


# ---------------------------------------------------------------- POST /render

def test_render_json_markdown_with_heading(server, tmp_path):
    before = files_under(tmp_path)
    r = post_json(server, "/render", {"body": SPEC_EXAMPLE, "mode": "markdown"})
    assert r.status == 200, (r.status, r.body)
    assert "text/html" in ctype(r)
    assert r.header("Location") is None
    assert is_html_document(r.text)
    title, og_title, og_desc = head_meta(r.text)
    assert title == "Project Setup Guide - Preview"
    assert og_title == "Project Setup Guide"
    assert og_desc == "This guide walks through initial configuration for new contributors."
    assert '<h1 id="project-setup-guide">Project Setup Guide</h1>' in r.text
    assert files_under(tmp_path) == before


def test_render_spec_example_no_heading(server):
    r = post_json(server, "/render",
                  {"body": "Just a quick note about the deployment schedule.", "mode": "markdown"})
    assert r.status == 200
    title, og_title, og_desc = head_meta(r.text)
    assert title == "TextDrop - Preview"
    assert og_title == "TextDrop"
    assert og_desc == "Just a quick note about the deployment schedule."


def test_render_form_markdown(server, tmp_path):
    before = files_under(tmp_path)
    r = post_form(server, "/render", "# Form *Title*\n\nHello **world**.\n", "markdown")
    assert r.status == 200
    assert "text/html" in ctype(r)
    title, og_title, og_desc = head_meta(r.text)
    assert title == "Form Title - Preview"
    assert og_title == "Form Title"
    assert og_desc == "Hello world."
    assert "<strong>world</strong>" in r.text
    assert files_under(tmp_path) == before


@pytest.mark.parametrize("mode", [None, ""])
def test_render_plain_text(server, mode):
    payload = {"body": "# Not a heading\n\n<b>raw</b>"}
    if mode is not None:
        payload["mode"] = mode
    r = post_json(server, "/render", payload)
    assert r.status == 200
    title, og_title, og_desc = head_meta(r.text)
    assert title == "TextDrop - Preview"
    assert og_title == "TextDrop"
    assert og_desc == ""
    assert "<h1" not in r.text
    assert "&lt;b&gt;raw&lt;/b&gt;" in r.text


def test_render_supports_toc(server):
    r = post_json(server, "/render", {"body": "{{ toc }}\n\n# A\n\n## B\n", "mode": "markdown"})
    assert r.status == 200
    navs = toc_navs(r.text)
    assert navs == [["ul", "li", "a:#a", "ul", "li", "a:#b", "/li", "/ul", "/li", "/ul"]]


def test_render_does_not_create_notes(server, tmp_path):
    before = files_under(tmp_path)
    for i in range(3):
        r = post_json(server, "/render", {"body": f"# N{i}\n\ntext", "mode": "markdown"})
        assert r.status == 200
    assert files_under(tmp_path) == before
    # Submitting still persists as before.
    r = post_json(server, "/submit", {"body": "# Stored\n\ntext", "mode": "markdown"})
    assert r.status == 302
    assert files_under(tmp_path) != before


def assert_bad_request_page(r):
    assert r.status == 400, (r.status, r.body)
    assert "text/html" in ctype(r)
    assert is_html_document(r.text)


@pytest.mark.parametrize("body", ["", "   \n\t  "])
def test_render_empty_content_json(server, body):
    assert_bad_request_page(post_json(server, "/render", {"body": body, "mode": "markdown"}))


@pytest.mark.parametrize("body", ["", "   \n  "])
def test_render_empty_content_form(server, body):
    assert_bad_request_page(post_form(server, "/render", body))


def test_render_unsupported_mode(server):
    assert_bad_request_page(post_json(server, "/render", {"body": "x", "mode": "rst"}))
    assert_bad_request_page(post_form(server, "/render", "x", "html"))


def test_render_invalid_utf8(server):
    r = server.request("POST", "/render", body=b'{"body": "\xff\xfe", "mode": "markdown"}',
                       headers={"Content-Type": "application/json"})
    assert_bad_request_page(r)
    r = server.request("POST", "/render", body=b"content=%FF%FE&mode=markdown",
                       headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert_bad_request_page(r)


def test_render_unsupported_content_type(server):
    r = server.request("POST", "/render", body=b"# Hi", headers={"Content-Type": "text/plain"})
    assert_bad_request_page(r)


def test_render_errors_do_not_persist(server, tmp_path):
    before = files_under(tmp_path)
    post_json(server, "/render", {"body": "", "mode": "markdown"})
    post_json(server, "/render", {"body": "x", "mode": "bogus"})
    assert files_under(tmp_path) == before


def test_get_render_is_404_page(server):
    r = server.get("/render")
    assert r.status == 404
    assert "text/html" in ctype(r)
    assert is_html_document(r.text)
