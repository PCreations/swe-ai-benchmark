"""QA round 1: after creating an annotation, the entry detail page reached via
the create redirect (``?timecode=<seconds>``) must visibly show the timecode in
whole seconds, even when the entry's media is not downloaded."""

import re

import pytest

from test_cli_annotations import REDIRECTS, send, v3_vault, viewer  # noqa: F401

DETAIL = "/catalog/vv/episodes/e1"


def tag_stripped(body):
    return re.sub(r"\s+", " ", re.sub(r"(?s)<[^>]*>", " ", body))


@pytest.mark.parametrize("timecode", ["90", "1:30", "0:01:30"])
def test_create_redirect_page_shows_seconds(viewer, tmp_path, timecode):  # noqa: F811
    v3_vault(tmp_path)
    v = viewer()
    r = send(v, "POST", DETAIL, {"title": "Test Title", "timecode": timecode,
                                 "body": "Test body"})
    assert r.status in REDIRECTS, (r.status, r.body[:300])
    assert r.location == DETAIL + "?timecode=90"
    page = v.get(r.location)
    assert page.status == 200
    text = tag_stripped(page.body)
    assert "Test Title" in text
    assert re.search(r"(?<!\d)90(?!\d)", text), text[:800]


def test_detail_page_without_media_shows_timecode_query(viewer, tmp_path):  # noqa: F811
    v3_vault(tmp_path)
    v = viewer()
    page = v.get(DETAIL + "?timecode=5400")
    assert page.status == 200
    text = tag_stripped(page.body)
    assert re.search(r"(?<!\d)5400(?!\d)", text), text[:800]
