"""Acceptance tests for the read-only `digest` command."""

import json
import re

import pytest

from conftest import run_cli, snapshot

T1 = "2024-01-01T00:00:00"
T2 = "2024-02-01T00:00:00"
T3 = "2024-03-01T00:00:00"
URL = "http://example.invalid/my-feed.json"
HEADINGS = ("Episodes", "Streams", "Clips", "Entries")


def write_vault(base, catalog, name="v"):
    d = base / name
    d.mkdir()
    (d / "catalog.json").write_text(json.dumps(catalog, indent=2) + "\n", encoding="utf-8")
    return d


def digest(base, name="v"):
    return run_cli(["digest", name], base)


def body_lines(stdout):
    lines = [l for l in stdout.splitlines() if l.strip()]
    assert lines, "digest printed nothing"
    return lines[:-1], lines[-1]


def section_of(lines, needle):
    """Return the category heading most recently seen before the line holding needle."""
    current = None
    found = []
    for l in lines:
        stripped = l.strip().strip("#:=-*[]() ").strip()
        for h in HEADINGS:
            if stripped == h or stripped.startswith(h + " ") or stripped.startswith(h + ":") \
                    or stripped.startswith(h + " ("):
                current = h
        if needle in l:
            found.append(current)
    return found


def line_with(lines, needle):
    hits = [l for l in lines if needle in l]
    assert len(hits) == 1, (needle, lines)
    return hits[0]


def v3_entry(ident, label, published="2024-01-01T00:00:00", **over):
    e = {
        "id": ident, "published": published, "width": 1920, "height": 1080,
        "title": {T1: label}, "description": {T1: "D"}, "views": {T1: 1},
        "likes": {T1: 0}, "preview": {T1: "p0"}, "removed": {T1: False},
        "annotations": [],
    }
    e.update(over)
    return e


def V3():
    return {
        "version": 3,
        "source": URL,
        "episodes": [
            v3_entry("e1", "Fresh Arrival"),
            v3_entry("e2", "Gone Away", removed={T1: False, T2: True},
                     views={T1: 1, T2: 9}),
            v3_entry("e3", "Count Climber", views={T2: 5, T1: 1}),
            v3_entry("e4", "Renamed Now", title={T2: "Renamed Now", T1: "Former Label"}),
            v3_entry("e5", "Quiet One", views={T1: 3, T2: 3}),
            v3_entry("e6", "Returned Hero", removed={T1: False, T2: True, T3: False},
                     likes={T1: 0, T3: 4}),
        ],
        "streams": [
            v3_entry("s1", "Stable Stream", description={T1: "x", T2: "y", T3: "y"}),
        ],
        "clips": [
            v3_entry("c1", "Clip Newbie"),
            v3_entry("c2", "Clip Vanished", removed={T1: True}),
        ],
    }


def v1_entry(ident, label, **over):
    k = "1718444400"
    e = {"id": ident, "published": "2024-01-01T00:00:00", "width": 1920, "height": 1080,
         "title": {k: label}, "description": {k: "D"}, "views": {k: 5},
         "likes": {k: None}, "preview": {k: "p0"}}
    e.update(over)
    return e


def V1():
    return {
        "version": 1,
        "source_id": "chan42",
        "entries": [
            v1_entry("a", "Numeric Winner",
                     title={"999999999": "Lexical Loser", "1000000000": "Numeric Winner"}),
            v1_entry("b", "Steady Views", views={"9": 1, "10": 2, "11": 2}),
            v1_entry("c", "Brand New"),
        ],
    }


def v2_entry(ident, label, **over):
    e = {"id": ident, "published": "2024-01-01T00:00:00", "width": 1920, "height": 1080,
         "title": {T1: label}, "description": {T1: "D"}, "views": {T1: 0},
         "likes": {T1: 0}, "preview": {T1: "p0"}}
    e.update(over)
    return e


def V2():
    return {
        "version": 2,
        "source": URL,
        "episodes": [v2_entry("ep1", "Second Title", title={T2: "Second Title",
                                                            T1: "First Title"})],
        "streams": [],
        "clips": [v2_entry("cl1", "Clip Added"),
                  v2_entry("cl2", "Clip Unchanged", views={T1: 4, T2: 4})],
    }


# ---------------------------------------------------------------- v3


def test_digest_v3_classification_and_grouping(tmp_path):
    write_vault(tmp_path, V3())
    r = digest(tmp_path)
    assert r.returncode == 0, r.stderr
    lines, last = body_lines(r.stdout)
    text = "\n".join(lines)

    for title in ("Fresh Arrival", "Gone Away", "Count Climber", "Renamed Now",
                  "Returned Hero", "Clip Newbie", "Clip Vanished"):
        assert text.count(title) == 1, (title, r.stdout)
    for absent in ("Quiet One", "Former Label", "Stable Stream"):
        assert absent not in r.stdout, (absent, r.stdout)

    assert "Episodes" in text
    assert "Clips" in text
    assert "Streams" not in text  # nothing notable there: omitted

    for title in ("Fresh Arrival", "Gone Away", "Count Climber", "Renamed Now",
                  "Returned Hero"):
        assert section_of(lines, title) == ["Episodes"], title
    for title in ("Clip Newbie", "Clip Vanished"):
        assert section_of(lines, title) == ["Clips"], title

    assert re.search(r"Count Climber.*\(.*views.*\)", line_with(lines, "Count Climber"))
    assert re.search(r"Renamed Now.*\(.*title.*\)", line_with(lines, "Renamed Now"))
    hero = line_with(lines, "Returned Hero")
    assert re.search(r"Returned Hero.*\(.*likes.*\)", hero)
    # removal takes precedence: no field list for views
    assert "views" not in line_with(lines, "Gone Away")
    # additions carry no field-update suffix
    # (viewer links appended to the line are ignored for this check)
    tail = line_with(lines, "Fresh Arrival").split("Fresh Arrival", 1)[1]
    tail = re.sub(r"\(?\s*https?://\S+?\s*\)?(?=\s|$)", "", tail)
    assert "(" not in tail


def test_digest_v3_groups_by_type_within_category(tmp_path):
    write_vault(tmp_path, V3())
    r = digest(tmp_path)
    assert r.returncode == 0, r.stderr
    lines, _ = body_lines(r.stdout)
    idx = {t: next(i for i, l in enumerate(lines) if t in l)
           for t in ("Gone Away", "Fresh Arrival", "Count Climber", "Renamed Now",
                     "Returned Hero")}
    # removals, additions and updates are separate contiguous groups
    updates = sorted(idx[t] for t in ("Count Climber", "Renamed Now", "Returned Hero"))
    assert not (updates[0] < idx["Fresh Arrival"] < updates[-1])
    assert not (updates[0] < idx["Gone Away"] < updates[-1])
    assert idx["Gone Away"] != idx["Fresh Arrival"]


def test_digest_trailing_line_has_source_url(tmp_path):
    write_vault(tmp_path, V3())
    r = digest(tmp_path)
    assert r.returncode == 0, r.stderr
    lines, last = body_lines(r.stdout)
    assert URL in last
    assert all(URL not in l for l in lines)


def test_digest_is_deterministic(tmp_path):
    write_vault(tmp_path, V3())
    r1 = digest(tmp_path)
    r2 = digest(tmp_path)
    assert r1.returncode == 0 and r2.returncode == 0
    assert body_lines(r1.stdout)[0] == body_lines(r2.stdout)[0]


def test_digest_no_notable_changes(tmp_path):
    cat = {"version": 3, "source": URL,
           "episodes": [v3_entry("e5", "Quiet One", views={T1: 3, T2: 3})],
           "streams": [], "clips": []}
    write_vault(tmp_path, cat)
    r = digest(tmp_path)
    assert r.returncode == 0, r.stderr
    lines, last = body_lines(r.stdout)
    assert "Quiet One" not in r.stdout
    assert lines, "expected a 'no notable changes' message before the trailing line"
    assert "no" in "\n".join(lines).lower()
    for h in HEADINGS:
        assert h not in "\n".join(lines)
    assert URL in last


def test_digest_empty_vault(tmp_path):
    r = run_cli(["init", "v", URL], tmp_path)
    assert r.returncode == 0, r.stderr
    r = digest(tmp_path)
    assert r.returncode == 0, r.stderr
    lines, last = body_lines(r.stdout)
    assert "no" in "\n".join(lines).lower()
    assert URL in last


@pytest.mark.parametrize("factory", [V1, V2, V3], ids=["v1", "v2", "v3"])
def test_digest_is_read_only(tmp_path, factory):
    d = write_vault(tmp_path, factory())
    before = snapshot(d)
    r = digest(tmp_path)
    assert r.returncode == 0, r.stderr
    assert snapshot(d) == before
    assert not (d / "catalog.bak").exists()


# ---------------------------------------------------------------- v1 / v2


def test_digest_v1_numeric_history_order_and_entries_group(tmp_path):
    write_vault(tmp_path, V1())
    r = digest(tmp_path)
    assert r.returncode == 0, r.stderr
    lines, last = body_lines(r.stdout)
    text = "\n".join(lines)
    assert "Entries" in text
    for h in ("Episodes", "Streams", "Clips"):
        assert h not in text
    assert "Lexical Loser" not in r.stdout
    assert re.search(r"Numeric Winner.*\(.*title.*\)", line_with(lines, "Numeric Winner"))
    # numeric order: views 1 -> 2 -> 2, latest two equal: not notable
    assert "Steady Views" not in r.stdout
    assert text.count("Brand New") == 1
    assert section_of(lines, "Brand New") == ["Entries"]
    assert section_of(lines, "Numeric Winner") == ["Entries"]
    assert "remov" not in text.lower()
    assert "https://media.example.com/channel/chan42" in last


def test_digest_v2_categories_without_removals(tmp_path):
    write_vault(tmp_path, V2())
    r = digest(tmp_path)
    assert r.returncode == 0, r.stderr
    lines, last = body_lines(r.stdout)
    text = "\n".join(lines)
    assert "First Title" not in r.stdout
    assert re.search(r"Second Title.*\(.*title.*\)", line_with(lines, "Second Title"))
    assert section_of(lines, "Second Title") == ["Episodes"]
    assert section_of(lines, "Clip Added") == ["Clips"]
    assert "Clip Unchanged" not in r.stdout
    assert "Streams" not in text
    assert "Entries" not in text
    assert "remov" not in text.lower()
    assert URL in last


# ---------------------------------------------------------------- errors


def test_digest_missing_vault(tmp_path):
    r = digest(tmp_path, "nosuchvault")
    assert r.returncode != 0
    assert "nosuchvault" in r.stderr
    assert not (tmp_path / "nosuchvault").exists()


def test_digest_unsupported_version(tmp_path):
    cat = V3()
    cat["version"] = 77
    d = write_vault(tmp_path, cat)
    before = snapshot(d)
    r = digest(tmp_path)
    assert r.returncode != 0
    assert "77" in r.stderr
    assert snapshot(d) == before


def test_help_lists_digest(tmp_path):
    r = run_cli(["--help"], tmp_path)
    assert r.returncode == 0
    assert "digest" in r.stdout
