import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import mvault  # noqa: E402


@pytest.mark.parametrize("text,seconds", [
    ("90", 90), ("1:30", 90), ("1:01:30", 3690), ("90:00", 5400), ("007", 7),
])
def test_parse_timecode_valid(text, seconds):
    assert mvault.parse_timecode(text) == seconds


@pytest.mark.parametrize("text", ["", "a", "1:2:3:4", "-1", "1.5", ":1", "1:", "1::2", 90, None])
def test_parse_timecode_invalid(text):
    with pytest.raises(ValueError):
        mvault.parse_timecode(text)


def test_request_validation():
    with pytest.raises(mvault.HttpError) as exc:
        mvault.parse_annotation_request("POST", b'{"timecode": "1"}')
    assert exc.value.status == 400 and "title" in exc.value.message
    with pytest.raises(mvault.HttpError):
        mvault.parse_annotation_request("PATCH", b'{"id": "x"}')
    assert mvault.parse_annotation_request("POST", b'{"title": "t", "timecode": "1:00"}') == \
        {"title": "t", "timecode": 60, "body": None}
