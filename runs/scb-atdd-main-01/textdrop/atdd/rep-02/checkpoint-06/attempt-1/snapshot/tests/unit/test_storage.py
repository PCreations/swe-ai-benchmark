"""Unit tests for storage spec parsing, local storage and timestamp formatting."""
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))
import textdrop  # noqa: E402

CFG = {"url": "http://127.0.0.1:1", "key_id": "a", "key_secret": "b", "container": "c"}


@pytest.mark.parametrize("spec", [
    "", "nocolon", "s3:x", "Local:./d", "OBJECT:{}", "object:", "object:{", "object:[]",
    "object:null", "object:" + json.dumps({**CFG, "extra": "x"}),
    "object:" + json.dumps({**CFG, "url": 5}),
    "object:" + json.dumps({k: v for k, v in CFG.items() if k != "container"}),
])
def test_invalid_specs_rejected_before_network(spec):
    with pytest.raises(textdrop.ConfigError):
        textdrop.open_store(spec)


def test_local_store_roundtrip_with_timestamp(tmp_path):
    store = textdrop.open_store(f"local:{tmp_path}/a:b")
    nid = store.create("hello", "")
    content, mode, created = store.get(nid)
    assert (content, mode) == ("hello", "")
    assert textdrop.format_timestamp(created) == created
    assert store.get("missing") is None
    assert (tmp_path / "a:b" / "textdrop.db").is_file()


@pytest.mark.parametrize("raw,expected", [
    ("2024-03-15T09:42:17Z", "2024-03-15T09:42:17Z"),
    ("2023-01-02T03:04:05.250Z", "2023-01-02T03:04:05Z"),
    ("2023-01-02T05:04:05+02:00", "2023-01-02T03:04:05Z"),
    ("", ""),
    ("garbage", ""),
])
def test_format_timestamp(raw, expected):
    assert textdrop.format_timestamp(raw) == expected
