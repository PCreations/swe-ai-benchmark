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
