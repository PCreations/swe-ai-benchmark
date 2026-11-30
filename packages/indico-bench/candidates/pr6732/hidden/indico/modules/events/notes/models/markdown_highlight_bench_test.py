import re

import pytest

from indico.modules.events.notes.models.notes import EventNote, RenderMode
from indico.util.string import render_markdown


def _assert_highlighted(html, word):
    __tracebackhide__ = True
    assert '==' not in html, html
    # the highlighted text must be wrapped in its own element (e.g. <mark>), whatever the tag/attributes
    assert re.search(rf'<(\w+)\b[^>]*>{word}</\1>', html), html


@pytest.fixture
def note(db, dummy_event):
    note = EventNote(object=dummy_event)
    db.session.expunge(note)
    return note


def test_markdown_minutes_highlight(note, dummy_user):
    note.create_revision(RenderMode.markdown, 'normal and ==highlighted== text', dummy_user)
    html = note.html
    assert 'normal and' in html
    assert 'text' in html
    _assert_highlighted(html, 'highlighted')
    assert not re.search(r'<(\w+)\b[^>]*>normal', html.replace('<p>', ''))


def test_render_markdown_highlight():
    html = render_markdown('normal and ==highlighted== text')
    _assert_highlighted(html, 'highlighted')
    assert 'normal and' in html


def test_render_markdown_highlight_multiple():
    html = render_markdown('==one== and ==two==')
    _assert_highlighted(html, 'one')
    _assert_highlighted(html, 'two')
