"""Unit tests for the markdown renderer (no server needed)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import markdown_render as mr  # noqa: E402


def test_spec_example():
    out = mr.render_markdown("# My Note\n\nSome **bold** text and a [link](https://example.com).")
    assert '<h1 id="my-note">My Note</h1>' in out
    assert '<p>Some <strong>bold</strong> text and a <a href="https://example.com">link</a>.</p>' in out


def test_raw_html_is_escaped():
    out = mr.render_markdown("<script>x</script> `<i>`")
    assert "<script>" not in out and "<i>" not in out


def test_unsafe_link_scheme_neutralised():
    assert 'href="#"' in mr.render_markdown("[x](javascript:alert)")


def test_slugify():
    assert mr.slugify("C++ & Rust") == "c-rust"
    assert mr.slugify("Version 1.2.3") == "version-123"


def test_fallback_highlighter_wraps_tokens(monkeypatch):
    monkeypatch.setattr(mr, "_pyg_highlight", None)
    out = mr.render_markdown("```python\ndef f():\n    pass\n```")
    assert '<span class="tok-keyword">def</span>' in out


def test_unlabelled_fence_has_no_spans():
    out = mr.render_markdown("```\ndef f(): pass\n```")
    assert "<span" not in out and "<pre><code>" in out


# ---------------------------------------------------------------- metadata / toc

from markdown_render import render_markdown_doc  # noqa: E402


def test_doc_metadata_title_and_preview():
    _, title, preview = render_markdown_doc("> ## *Q* `t`\n\nPara **one**.\n\nTwo.\n")
    assert title == "Q t"
    assert preview == "Para one."


def test_doc_metadata_absent():
    _, title, preview = render_markdown_doc("- just a list\n")
    assert title is None and preview == ""


def test_toc_nesting_html():
    out, _, _ = render_markdown_doc("{{ toc }}\n\n# A\n\n## B\n\n# C\n")
    assert out.startswith(
        '<nav class="table-of-contents"><ul><li><a href="#a">A</a>'
        '<ul><li><a href="#b">B</a></li></ul></li><li><a href="#c">C</a></li></ul></nav>'
    )


def test_toc_literal_when_not_isolated():
    out, _, _ = render_markdown_doc("text\n{{ toc }}\n\n# A\n")
    assert "{{ toc }}" in out and "table-of-contents" not in out


def test_toc_invalid_range_is_literal():
    out, _, _ = render_markdown_doc("{{ toc 0 7 }}\n\n# A\n")
    assert "{{ toc 0 7 }}" in out
