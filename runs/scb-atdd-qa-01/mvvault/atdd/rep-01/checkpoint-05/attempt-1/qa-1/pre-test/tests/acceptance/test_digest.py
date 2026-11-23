"""Acceptance tests for the `digest` command."""

import json
import re
from pathlib import Path

import pytest

from conftest import run_mvault

T1 = "2024-01-01T00:00:00"
T2 = "2024-02-01T00:00:00"
T3 = "2024-03-01T00:00:00"
SRC = "https://example.org/feed.json"


def v3_entry(id, title=None, removed=None, views=None, published="2024-01-01T00:00:00"):
    return {
        "id": id,
        "published": published,
        "width": 1920,
        "height": 1080,
        "title": title or {T1: f"Title {id}"},
        "description": {T1: f"Desc {id}"},
        "views": views or {T1: 1},
        "likes": {T1: 1},
        "preview": {T1: f"hash-{id}"},
        "removed": removed or {T1: False},
        "annotations": [],
    }


def write_vault(workdir, data, name="vault"):
    vault = Path(workdir) / name
    vault.mkdir()
    (vault / "catalog.json").write_text(json.dumps(data, indent=1), encoding="utf-8")
    return vault


def digest(workdir, name="vault"):
    return run_mvault("digest", name, cwd=workdir)


def digest_ok(workdir, name="vault"):
    r = digest(workdir, name)
    assert r.returncode == 0, f"stdout={r.stdout!r} stderr={r.stderr!r}"
    assert r.stdout.strip()
    return r.stdout


def lines_with(out, text):
    return [ln for ln in out.splitlines() if text in ln]


def last_line(out):
    return [ln for ln in out.splitlines() if ln.strip()][-1]


def v3_catalog():
    return {
        "version": 3,
        "source": SRC,
        "episodes": [
            # addition: only initial observations
            v3_entry("e-add", title={T1: "Brand New Show"}),
            # removal (latest removed true, prior false) and also a title change
            v3_entry("e-rem", title={T1: "Old Gone", T2: "Gone Show"},
                     removed={T1: False, T2: True}),
            # field update: title and views changed
            v3_entry("e-upd", title={T1: "Before Title", T2: "After Title"},
                     views={T1: 1, T3: 50}),
            # repeated identical values -> nothing notable
            v3_entry("e-same", title={T1: "Stable Show", T2: "Stable Show"}),
            # removed long ago and still removed -> nothing notable
            v3_entry("e-stillgone", title={T1: "Ancient Show"},
                     removed={T1: False, T2: True, T3: True}),
            # reappeared after removal, with title change
            v3_entry("e-back", title={T1: "Return Before", T3: "Return After"},
                     removed={T1: False, T2: True, T3: False}),
        ],
        "streams": [
            v3_entry("s-upd", title={T1: "Stream Old", T2: "Stream Current"},
                     views={T1: 5, T2: 6}),
        ],
        "clips": [
            v3_entry("c-same", title={T1: "Quiet Clip"}, views={T1: 3, T2: 3}),
        ],
    }


# ---------------------------------------------------------------- v3


def test_digest_v3_lists_notable_changes(workdir):
    write_vault(workdir, v3_catalog())
    out = digest_ok(workdir)
    assert "Brand New Show" in out
    assert "Gone Show" in out
    assert "After Title" in out
    assert "Return After" in out
    assert "Stream Current" in out


def test_digest_v3_uses_current_title(workdir):
    write_vault(workdir, v3_catalog())
    out = digest_ok(workdir)
    assert "Before Title" not in out
    assert "Stream Old" not in out
    assert "Return Before" not in out


def test_digest_v3_omits_non_notable_entries(workdir):
    write_vault(workdir, v3_catalog())
    out = digest_ok(workdir)
    assert "Stable Show" not in out
    assert "Ancient Show" not in out
    assert "Quiet Clip" not in out


def test_digest_each_entry_appears_once(workdir):
    write_vault(workdir, v3_catalog())
    out = digest_ok(workdir)
    for title in ("Brand New Show", "Gone Show", "After Title", "Return After", "Stream Current"):
        assert len(lines_with(out, title)) == 1, (title, out)


def test_digest_field_update_suffix_lists_changed_fields(workdir):
    write_vault(workdir, v3_catalog())
    out = digest_ok(workdir)
    (line,) = lines_with(out, "After Title")
    m = re.search(r"After Title.*\((.*)\)", line)
    assert m, line
    inside = m.group(1)
    assert "title" in inside and "views" in inside, line
    assert "description" not in inside and "likes" not in inside, line
    (line,) = lines_with(out, "Return After")
    assert re.search(r"Return After.*\(.*title.*\)", line), line


def test_digest_removal_line_differs_from_update_and_addition(workdir):
    write_vault(workdir, v3_catalog())
    out = digest_ok(workdir)
    # The removed entry belongs to the removal group only (no field-update suffix).
    (line,) = lines_with(out, "Gone Show")
    assert "(title" not in line, line
    (line,) = lines_with(out, "Brand New Show")
    assert "(" not in line.split("Brand New Show", 1)[1], line


def test_digest_groups_by_category_and_omits_empty(workdir):
    write_vault(workdir, v3_catalog())
    out = digest_ok(workdir)
    assert "Episodes" in out
    assert "Streams" in out
    assert "Clips" not in out
    assert "Entries" not in out
    assert out.index("Episodes") < out.index("Brand New Show")
    assert out.index("Streams") < out.index("Stream Current")
    # Episodes changes are all listed before the Streams section.
    ep_titles = ["Brand New Show", "Gone Show", "After Title", "Return After"]
    assert max(out.index(t) for t in ep_titles) < out.index("Streams")


def test_digest_trailing_line_includes_source(workdir):
    write_vault(workdir, v3_catalog())
    out = digest_ok(workdir)
    assert SRC in last_line(out)


def test_digest_is_read_only(workdir):
    vault = write_vault(workdir, v3_catalog())
    before = (vault / "catalog.json").read_bytes()
    digest_ok(workdir)
    assert (vault / "catalog.json").read_bytes() == before
    assert not (vault / "catalog.bak").exists()
    assert sorted(p.name for p in vault.iterdir()) == ["catalog.json"]


def test_digest_output_is_deterministic(workdir):
    write_vault(workdir, v3_catalog())
    a = digest_ok(workdir).splitlines()
    b = digest_ok(workdir).splitlines()
    assert a[:-1] == b[:-1]


def test_digest_no_notable_changes(workdir):
    write_vault(workdir, {
        "version": 3, "source": SRC,
        "episodes": [v3_entry("x", title={T1: "Same", T2: "Same"})],
        "streams": [], "clips": [],
    })
    out = digest_ok(workdir)
    assert re.search(r"\bno\b.*\bchanges?\b", out, re.IGNORECASE), out
    assert "Episodes" not in out
    assert SRC in last_line(out)


def test_digest_v3_removal_without_prior_value(workdir):
    write_vault(workdir, {
        "version": 3, "source": SRC,
        "episodes": [v3_entry("x", title={T1: "Lonely Gone"}, removed={T1: True})],
        "streams": [], "clips": [],
    })
    out = digest_ok(workdir)
    assert len(lines_with(out, "Lonely Gone")) == 1


# ---------------------------------------------------------------- v2


def v2_entry(id, title, views=None):
    return {
        "id": id, "published": "2020-01-01T00:00:00", "width": 1, "height": 1,
        "title": title, "description": {T1: "d"}, "views": views or {T1: 1},
        "likes": {T1: 1}, "preview": {T1: "h"},
    }


def v2_catalog():
    return {
        "version": 2,
        "source": "https://legacy.example.net/v2feed",
        "episodes": [
            v2_entry("a", {T1: "V2 Added"}),
            v2_entry("b", {T1: "V2 Old", T2: "V2 Renamed"}),
            v2_entry("c", {T1: "V2 Same", T2: "V2 Same"}),
        ],
        "streams": [],
        "clips": [v2_entry("d", {T1: "V2 Clip"}, views={T1: 1, T2: 2})],
    }


def test_digest_v2_without_migration(workdir):
    vault = write_vault(workdir, v2_catalog())
    before = (vault / "catalog.json").read_bytes()
    out = digest_ok(workdir)
    assert "V2 Added" in out
    (line,) = lines_with(out, "V2 Renamed")
    assert re.search(r"\(.*title.*\)", line), line
    (line,) = lines_with(out, "V2 Clip")
    assert re.search(r"\(.*views.*\)", line), line
    assert "V2 Old" not in out
    assert "V2 Same" not in out
    assert "Episodes" in out and "Clips" in out and "Streams" not in out
    assert "https://legacy.example.net/v2feed" in last_line(out)
    assert (vault / "catalog.json").read_bytes() == before
    assert not (vault / "catalog.bak").exists()


def test_digest_v2_current_value_lexicographic(workdir):
    data = v2_catalog()
    data["episodes"] = [v2_entry("z", {"2024-01-05T00:00:00": "Lex Later", "2023-12-31T00:00:00": "Lex Earlier"})]
    data["clips"] = []
    write_vault(workdir, data)
    out = digest_ok(workdir)
    assert "Lex Later" in out
    assert "Lex Earlier" not in out


# ---------------------------------------------------------------- v1


def v1_entry(id, title, views=None):
    return {
        "id": id, "published": "2020-01-01T00:00:00", "width": 1, "height": 1,
        "title": title, "description": {"1600000000": "d"},
        "views": views or {"1600000000": 1}, "likes": {"1600000000": None},
        "preview": {"1600000000": "h"},
    }


def v1_catalog():
    return {
        "version": 1,
        "source_id": "chan42",
        "entries": [
            v1_entry("a", {"1600000000": "V1 Added"}),
            # numeric order: 999999999 < 1000000000 (lexicographic would invert)
            v1_entry("b", {"999999999": "V1 Older", "1000000000": "V1 Newer"}),
            v1_entry("c", {"1600000000": "V1 Same", "1700000000": "V1 Same"}),
        ],
    }


def test_digest_v1_without_migration(workdir):
    vault = write_vault(workdir, v1_catalog())
    before = (vault / "catalog.json").read_bytes()
    out = digest_ok(workdir)
    assert "Entries" in out
    for cat in ("Episodes", "Streams", "Clips"):
        assert cat not in out
    assert "V1 Added" in out
    assert "V1 Same" not in out
    assert (vault / "catalog.json").read_bytes() == before
    assert not (vault / "catalog.bak").exists()


def test_digest_v1_uses_numeric_key_order(workdir):
    write_vault(workdir, v1_catalog())
    out = digest_ok(workdir)
    (line,) = lines_with(out, "V1 Newer")
    assert re.search(r"\(.*title.*\)", line), line
    assert "V1 Older" not in out


def test_digest_v1_source_url(workdir):
    write_vault(workdir, v1_catalog())
    out = digest_ok(workdir)
    assert "https://media.example.com/channel/chan42" in last_line(out)


# ---------------------------------------------------------------- errors


def test_digest_missing_vault(workdir):
    r = digest(workdir, "nosuchvault")
    assert r.returncode != 0
    assert "nosuchvault" in r.stderr


@pytest.mark.parametrize("version", [7, 0])
def test_digest_unsupported_version(workdir, version):
    vault = write_vault(workdir, {"version": version, "source": SRC,
                                  "episodes": [], "streams": [], "clips": []})
    before = (vault / "catalog.json").read_bytes()
    r = digest(workdir)
    assert r.returncode != 0
    assert str(version) in r.stderr
    assert (vault / "catalog.json").read_bytes() == before
