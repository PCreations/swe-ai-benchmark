"""Acceptance tests reproducing QA round 1 failures (metadata / TOC / preview checkpoint).

QA scenario "toc nesting mirrors heading hierarchy": a deeper heading opens a
new nested <ul> *inside* the parent <li>, directly after the parent's link
(``Parent</a><ul>``), not separated by whitespace/newlines.
"""

import json
import re

NOTE_LOCATION_RE = re.compile(r"^/n/([A-Za-z0-9]{4,12})$")
NAV_RE = re.compile(
    r'<nav class="table-of-contents">.*?</nav>', re.DOTALL
)


def render_note(server, source):
    r = server.request(
        "POST",
        "/submit",
        body=json.dumps({"body": source, "mode": "markdown"}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    assert r.status == 302, (r.status, r.body[:500])
    m = NOTE_LOCATION_RE.match(r.header("Location") or "")
    assert m, r.header("Location")
    page = server.get(f"/n/{m.group(1)}")
    assert page.status == 200
    return page.text


def toc_nav(text):
    m = NAV_RE.search(text)
    assert m, text
    return m.group(0)


SRC = "{{ toc }}\n\n# Parent\n\n## Child\n\n### Grandchild\n\n## Sibling\n"


def test_toc_nested_ul_directly_follows_parent_link(server):
    nav = toc_nav(render_note(server, SRC))
    assert 'Parent</a><ul>' in nav, nav
    assert 'Child</a><ul>' in nav, nav


def test_toc_nested_ul_directly_follows_parent_link_in_preview(server):
    r = server.request(
        "POST",
        "/render",
        body=json.dumps({"body": SRC, "mode": "markdown"}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    assert r.status == 200, (r.status, r.body[:500])
    nav = toc_nav(r.text)
    assert 'Parent</a><ul>' in nav, nav
