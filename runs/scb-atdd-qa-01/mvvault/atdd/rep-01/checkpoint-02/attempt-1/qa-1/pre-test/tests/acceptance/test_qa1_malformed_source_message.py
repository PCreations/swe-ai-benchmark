"""QA round 1: malformed source entries must be reported as a
"source metadata fetch failure" (spec: Error Handling table, sync Source
Entry Schema), leaving the vault unchanged."""

import pytest

from conftest import make_entry, run_mvault

PHRASE = "source metadata fetch failure"


def _snapshot(path):
    return {p.name: p.read_bytes() for p in sorted(path.iterdir()) if p.is_file()}


def _prepared_vault(workdir, source):
    r = run_mvault("init", "vault", source.url, cwd=workdir)
    assert r.returncode == 0, r.stderr
    source.set(episodes=[make_entry("e1")])
    r = run_mvault("sync", "vault", cwd=workdir)
    assert r.returncode == 0, r.stderr
    return workdir / "vault"


def _assert_reported_as_fetch_failure(workdir, vault, before):
    r = run_mvault("sync", "vault", cwd=workdir)
    assert r.returncode != 0
    assert PHRASE in r.stderr.lower(), r.stderr
    assert _snapshot(vault) == before


@pytest.mark.parametrize("field", ["title", "views", "id"])
def test_missing_field_reported_as_source_metadata_fetch_failure(workdir, source, field):
    vault = _prepared_vault(workdir, source)
    before = _snapshot(vault)
    bad = make_entry("e1")
    del bad[field]
    source.set(episodes=[bad])
    _assert_reported_as_fetch_failure(workdir, vault, before)


@pytest.mark.parametrize("field,value", [("views", "10"), ("likes", "3"), ("width", 1.5)])
def test_wrong_type_reported_as_source_metadata_fetch_failure(workdir, source, field, value):
    vault = _prepared_vault(workdir, source)
    before = _snapshot(vault)
    bad = make_entry("e1")
    bad[field] = value
    source.set(episodes=[bad])
    _assert_reported_as_fetch_failure(workdir, vault, before)
