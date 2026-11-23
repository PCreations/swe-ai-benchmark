"""Acceptance tests reproducing QA round 1 failures for the markdown/JSON checkpoint."""
import json
import re

import pytest

NOTE_LOCATION_RE = re.compile(r"^/n/([a-zA-Z0-9]{4,12})$")


def _post_json(server, payload):
    return server.request(
        "POST",
        "/submit",
        body=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )


def _view(server, payload):
    r = _post_json(server, payload)
    assert r.status == 302, (r.status, r.body)
    m = NOTE_LOCATION_RE.match(r.header("Location") or "")
    assert m, r.header("Location")
    page = server.get(f"/n/{m.group(1)}")
    assert page.status == 200
    return page.text


# Spec: "Fenced code blocks: triple-backtick fences produce <pre><code> blocks".
# Highlighting only adds token-level <span> wrappers; with or without a language
# hint the block is still a <pre><code> block.
@pytest.mark.parametrize(
    "src,has_span",
    [
        ("```python\nprint('x')\n```", True),
        ("```\nprint('x')\n```", False),
    ],
)
def test_fenced_code_tokenization_depends_on_language_hint(server, src, has_span):
    page = _view(server, {"body": src, "mode": "markdown"})
    assert "<pre><code>" in page, page
    start = page.index("<pre><code>")
    end = page.index("</code></pre>", start)
    block = page[start:end]
    assert "print" in block
    assert ("<span" in block) is has_span, block


# Spec: empty or absent mode selects plain-text rendering, so markdown syntax
# in the body must not produce any heading element on the note page.
@pytest.mark.parametrize(
    "payload",
    [
        {"body": "# Title\n\nSome **bold** text"},
        {"body": "# Title\n\nSome **bold** text", "mode": ""},
    ],
)
def test_json_submission_defaults_to_plain_text(server, payload):
    page = _view(server, payload)
    assert "<h1" not in page, page
    assert "<strong>" not in page
    assert "# Title" in page
