"""Acceptance tests reproducing QA round 1 failures for the metadata/TOC/preview checkpoint."""
import json
import re

import pytest

NOTE_LOCATION_RE = re.compile(r"^/n/([a-zA-Z0-9]{4,12})$")


def _note_page(server, body, mode="markdown"):
    r = server.request(
        "POST",
        "/submit",
        body=json.dumps({"body": body, "mode": mode}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    assert r.status == 302, (r.status, r.body)
    m = NOTE_LOCATION_RE.match(r.header("Location") or "")
    assert m, r.header("Location")
    page = server.get(f"/n/{m.group(1)}")
    assert page.status == 200
    return page.text


def _preview_page(server, body, mode="markdown"):
    r = server.request(
        "POST",
        "/render",
        body=json.dumps({"body": body, "mode": mode}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    assert r.status == 200, (r.status, r.body)
    return r.text


# QA: "toc nesting mirrors heading hierarchy" expects a deeper heading's nested
# <ul> to open directly inside the parent <li>, right after the parent's link.
def test_toc_nested_list_opens_directly_after_parent_link(server):
    src = "{{ toc }}\n\n# Parent\n\n## Child\n\n### Grandchild\n"
    page = _note_page(server, src)
    assert '<nav class="table-of-contents">' in page, page
    nav = page[page.index('<nav class="table-of-contents">'):]
    nav = nav[: nav.index("</nav>")]
    assert 'Parent</a><ul>' in nav, nav
    assert 'Child</a><ul>' in nav, nav


def test_toc_nested_list_compact_in_preview(server):
    src = "{{ toc }}\n\n# Parent\n\n## Child\n"
    page = _preview_page(server, src)
    assert 'Parent</a><ul>' in page, page


# QA (checkpoint 2 regression): a fenced block without a language hint must not
# be tokenized, and QA checks the whole note page for '<span'. Page chrome must
# therefore not introduce any <span> element either.
@pytest.mark.parametrize("src", ["```\nprint('x')\n```"])
def test_unhinted_fenced_code_page_has_no_span(server, src):
    page = _note_page(server, src)
    assert "<pre><code>" in page, page
    assert "<span" not in page, page


def test_hinted_fenced_code_page_has_span(server):
    page = _note_page(server, "```python\nprint('x')\n```")
    assert "<span" in page, page
