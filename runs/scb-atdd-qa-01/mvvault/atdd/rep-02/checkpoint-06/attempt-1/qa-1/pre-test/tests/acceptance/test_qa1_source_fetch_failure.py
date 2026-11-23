"""QA round 1: malformed source entries must be reported as a
"Source metadata fetch failure" (spec, `mvault` Error Handling table)."""

import pytest

from conftest import make_entry

PHRASE = "source metadata fetch failure"


@pytest.fixture
def vault(mv, tmp_path, source):
    r = mv("init", "v", source.url)
    assert r.returncode == 0, r.stderr
    return tmp_path / "v"


def _assert_fetch_failure(r, vault, before):
    assert r.returncode != 0
    assert PHRASE in r.stderr.lower(), r.stderr
    assert (vault / "catalog.json").read_bytes() == before
    assert not (vault / "catalog.bak").exists()


@pytest.mark.parametrize("field", ["title", "description", "views", "likes", "preview"])
def test_sync_rejects_source_entry_missing_tracked_field(mv, vault, source, field):
    before = (vault / "catalog.json").read_bytes()
    bad = make_entry("bad")
    del bad[field]
    source.set_payload(episodes=[bad])
    r = mv("sync", "v")
    _assert_fetch_failure(r, vault, before)


@pytest.mark.parametrize(
    "overrides",
    [
        {"views": "100"},
        {"title": 3},
        {"likes": "10"},
        {"width": "1920"},
        {"preview": None},
    ],
    ids=["views-str", "title-int", "likes-str", "width-str", "preview-null"],
)
def test_sync_rejects_source_entry_with_wrong_field_type(mv, vault, source, overrides):
    before = (vault / "catalog.json").read_bytes()
    source.set_payload(episodes=[make_entry("bad", **overrides)])
    r = mv("sync", "v")
    _assert_fetch_failure(r, vault, before)
