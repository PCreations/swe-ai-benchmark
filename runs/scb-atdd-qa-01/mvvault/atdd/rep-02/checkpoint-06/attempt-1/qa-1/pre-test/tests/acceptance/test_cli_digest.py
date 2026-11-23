"""Acceptance tests for the `digest` command."""

import json
import re

import pytest

T1 = "2024-01-01T00:00:00"
T2 = "2024-02-01T00:00:00"
T3 = "2024-03-01T00:00:00"


def write_vault(tmp_path, name, catalog):
    d = tmp_path / name
    d.mkdir()
    (d / "catalog.json").write_text(json.dumps(catalog, indent=2) + "\n", encoding="utf-8")
    return d


def hist(*pairs):
    return dict(pairs)


def v3_entry(id_, cur_title, published="2024-01-01T10:00:00", **fields):
    e = {
        "id": id_,
        "published": published,
        "width": 1920,
        "height": 1080,
        "title": {T1: cur_title},
        "description": {T1: f"desc {id_}"},
        "views": {T1: 100},
        "likes": {T1: 10},
        "preview": {T1: f"hash-{id_}"},
        "removed": {T1: False},
        "annotations": [],
    }
    e.update(fields)
    return e


def legacy_entry(id_, cur_title, key=T1, **fields):
    e = {
        "id": id_,
        "published": "2024-01-01T10:00:00",
        "width": 1920,
        "height": 1080,
        "title": {key: cur_title},
        "description": {key: f"desc {id_}"},
        "views": {key: 100},
        "likes": {key: 10},
        "preview": {key: f"hash-{id_}"},
    }
    e.update(fields)
    return e


SRC = "https://media.example.com/channel/digestsrc"


def v3_catalog():
    return {
        "version": 3,
        "source": SRC,
        "episodes": [
            # addition
            v3_entry("e-add", "Alpha Fresh Arrival"),
            # removal (also had title change -> removal takes precedence)
            v3_entry(
                "e-rem",
                "Bravo Gone Now",
                title={T1: "Bravo Old Name", T2: "Bravo Gone Now"},
                removed={T1: False, T2: True},
            ),
            # field update: views & likes changed
            v3_entry(
                "e-upd",
                "Charlie Popular",
                views={T1: 100, T2: 900},
                likes={T1: 10, T2: 90},
            ),
            # unchanged: second history entry but latest two equal
            v3_entry("e-same", "Delta Quiet", views={T1: 50, T2: 70, T3: 70}),
        ],
        "streams": [
            # reappearance after removal
            v3_entry(
                "s-back",
                "Echo Returned",
                removed={T1: False, T2: True, T3: False},
                description={T1: "a", T3: "b"},
            ),
            # already removed long ago and still removed: latest true, prior true -> not a removal
            v3_entry(
                "s-old-rem",
                "Foxtrot Long Gone",
                views={T1: 1, T2: 2},
                removed={T1: False, T2: True, T3: True},
            ),
        ],
        "clips": [
            # unchanged entry only -> category omitted
            v3_entry("c-same", "Golf Static", views={T1: 5, T2: 5}),
        ],
    }


def lines_of(out):
    return [l for l in out.splitlines() if l.strip()]


def body_of(out):
    """All non-empty output except the trailing metadata line."""
    return "\n".join(lines_of(out)[:-1])


def line_with(out, text):
    matches = [l for l in out.splitlines() if text in l]
    assert len(matches) == 1, f"{text!r} expected exactly once in:\n{out}"
    return matches[0]


def assert_readonly(d, before):
    assert (d / "catalog.json").read_bytes() == before
    assert not (d / "catalog.bak").exists()


# ---------------------------------------------------------------- errors


def test_digest_missing_vault(mv):
    r = mv("digest", "nosuchvault")
    assert r.returncode != 0
    assert "nosuchvault" in r.stderr


def test_digest_unsupported_version(mv, tmp_path):
    d = write_vault(tmp_path, "future", {"version": 7, "source": SRC, "episodes": [],
                                          "streams": [], "clips": []})
    before = (d / "catalog.json").read_bytes()
    r = mv("digest", "future")
    assert r.returncode != 0
    assert "7" in r.stderr
    assert_readonly(d, before)


# ---------------------------------------------------------------- v3


def test_digest_v3_classification(mv, tmp_path):
    d = write_vault(tmp_path, "v", v3_catalog())
    before = (d / "catalog.json").read_bytes()
    r = mv("digest", "v")
    assert r.returncode == 0, r.stderr
    out = r.stdout

    # Each notable entry appears exactly once, with its current title.
    line_with(out, "Alpha Fresh Arrival")
    line_with(out, "Bravo Gone Now")
    assert "Bravo Old Name" not in out
    upd = line_with(out, "Charlie Popular")
    m = re.search(r"Charlie Popular\s*\(([^)]*)\)", upd)
    assert m, upd
    assert "views" in m.group(1) and "likes" in m.group(1)
    assert "title" not in m.group(1)
    back = line_with(out, "Echo Returned")
    assert "description" in back

    # Not notable.
    assert "Delta Quiet" not in out
    assert "Foxtrot Long Gone" in out  # views changed -> field update
    assert "Golf Static" not in out

    # Category grouping; empty category omitted.
    body = body_of(out)
    assert "Episodes" in body
    assert "Streams" in body
    assert "Clips" not in body
    assert out.index("Episodes") < out.index("Alpha Fresh Arrival")
    assert out.index("Streams") < out.index("Echo Returned")

    # Trailing line references the source.
    assert SRC in lines_of(out)[-1]
    assert_readonly(d, before)


def test_digest_v3_removal_takes_precedence(mv, tmp_path):
    cat = {
        "version": 3,
        "source": SRC,
        "episodes": [
            v3_entry("e-rem", "Hotel Removed", views={T1: 1, T2: 2},
                     removed={T1: False, T2: True}),
            v3_entry("e-add", "India Added"),
        ],
        "streams": [],
        "clips": [],
    }
    write_vault(tmp_path, "v", cat)
    r = mv("digest", "v")
    assert r.returncode == 0, r.stderr
    # Removal takes precedence: entry listed once.
    line_with(r.stdout, "Hotel Removed")
    line_with(r.stdout, "India Added")


def test_digest_v3_reappearance_indicated(mv, tmp_path):
    cat = {
        "version": 3,
        "source": SRC,
        "episodes": [
            v3_entry("e-back", "Juliet Back", removed={T1: False, T2: True, T3: False}),
            v3_entry("e-upd", "Kilo Changed", views={T1: 1, T2: 2}),
        ],
        "streams": [],
        "clips": [],
    }
    write_vault(tmp_path, "v", cat)
    r = mv("digest", "v")
    assert r.returncode == 0, r.stderr
    back = line_with(r.stdout, "Juliet Back")
    kilo = line_with(r.stdout, "Kilo Changed")
    suffix_back = back.split("Juliet Back", 1)[1].strip()
    suffix_kilo = kilo.split("Kilo Changed", 1)[1].strip()
    assert suffix_back, back
    assert "views" not in suffix_back
    assert "views" in suffix_kilo


def test_digest_no_changes(mv, tmp_path):
    cat = {
        "version": 3,
        "source": SRC,
        "episodes": [v3_entry("e1", "Lima Same", views={T1: 1, T2: 1})],
        "streams": [],
        "clips": [],
    }
    d = write_vault(tmp_path, "v", cat)
    before = (d / "catalog.json").read_bytes()
    r = mv("digest", "v")
    assert r.returncode == 0, r.stderr
    assert "Lima Same" not in r.stdout
    assert re.search(r"\bno\b.*\bchanges?\b", r.stdout, re.I), r.stdout
    for name in ("Episodes", "Streams", "Clips"):
        assert name not in body_of(r.stdout)
    assert SRC in lines_of(r.stdout)[-1]
    assert_readonly(d, before)


def test_digest_empty_vault(mv, tmp_path):
    assert mv("init", "v", SRC).returncode == 0
    r = mv("digest", "v")
    assert r.returncode == 0, r.stderr
    assert re.search(r"\bno\b.*\bchanges?\b", r.stdout, re.I), r.stdout
    assert SRC in lines_of(r.stdout)[-1]


def test_digest_deterministic(mv, tmp_path):
    write_vault(tmp_path, "v", v3_catalog())
    r1 = mv("digest", "v")
    r2 = mv("digest", "v")
    assert r1.returncode == 0 and r2.returncode == 0
    assert lines_of(r1.stdout)[:-1] == lines_of(r2.stdout)[:-1]
    assert lines_of(r1.stdout)[:-1]


def test_digest_order_independent_of_storage_order(mv, tmp_path):
    cat_a = v3_catalog()
    cat_b = v3_catalog()
    for c in ("episodes", "streams", "clips"):
        cat_b[c] = list(reversed(cat_b[c]))
    write_vault(tmp_path, "va", cat_a)
    write_vault(tmp_path, "vb", cat_b)
    ra = mv("digest", "va")
    rb = mv("digest", "vb")
    assert ra.returncode == 0 and rb.returncode == 0
    # Same set of lines (excluding trailing metadata) regardless of storage order.
    # Viewer links embed the vault name, so normalize it before comparing.
    a = [l.replace("/catalog/va/", "/catalog/X/") for l in lines_of(ra.stdout)[:-1]]
    b = [l.replace("/catalog/vb/", "/catalog/X/") for l in lines_of(rb.stdout)[:-1]]
    assert sorted(a) == sorted(b)


# ---------------------------------------------------------------- v2


def test_digest_v2_without_migration(mv, tmp_path):
    src = "https://media.example.com/channel/v2src"
    cat = {
        "version": 2,
        "source": src,
        "episodes": [
            legacy_entry("e-add", "Mike Brand New"),
            legacy_entry("e-upd", "November Updated",
                         title={T1: "November Original", T2: "November Updated"}),
        ],
        "streams": [legacy_entry("s-same", "Oscar Same", views={T1: 3, T2: 3})],
        "clips": [legacy_entry("c-upd", "Papa Clip", likes={T1: 1, T2: 5})],
    }
    d = write_vault(tmp_path, "old", cat)
    before = (d / "catalog.json").read_bytes()
    r = mv("digest", "old")
    assert r.returncode == 0, r.stderr
    out = r.stdout
    line_with(out, "Mike Brand New")
    upd = line_with(out, "November Updated")
    assert "title" in upd.split("November Updated", 1)[1]
    assert "November Original" not in out
    clip = line_with(out, "Papa Clip")
    assert "likes" in clip.split("Papa Clip", 1)[1]
    assert "Oscar Same" not in out
    body = body_of(out)
    assert "Episodes" in body and "Clips" in body
    assert "Streams" not in body
    assert "Entries" not in body
    assert src in lines_of(out)[-1]
    assert_readonly(d, before)


def test_digest_v2_lexicographic_latest_title(mv, tmp_path):
    cat = {
        "version": 2,
        "source": SRC,
        "episodes": [
            legacy_entry("e1", "x", title={"2024-12-01T00:00:00": "Quebec Latest",
                                           "2024-02-01T00:00:00": "Quebec Earlier"}),
        ],
        "streams": [],
        "clips": [],
    }
    write_vault(tmp_path, "old", cat)
    r = mv("digest", "old")
    assert r.returncode == 0, r.stderr
    line_with(r.stdout, "Quebec Latest")
    assert "Quebec Earlier" not in r.stdout


# ---------------------------------------------------------------- v1


def test_digest_v1_without_migration(mv, tmp_path):
    cat = {
        "version": 1,
        "source_id": "chan42",
        "entries": [
            legacy_entry("a-add", "Romeo Newcomer", key="1704067200"),
            # numeric ordering: 1000000000 > 999999999 (lexicographically smaller)
            legacy_entry("a-upd", "x", key="1704067200",
                         title={"999999999": "Sierra Old", "1000000000": "Sierra New"}),
            legacy_entry("a-same", "Tango Same", key="1704067200",
                         views={"1704067200": 4, "1704067300": 4}),
        ],
    }
    d = write_vault(tmp_path, "old", cat)
    before = (d / "catalog.json").read_bytes()
    r = mv("digest", "old")
    assert r.returncode == 0, r.stderr
    out = r.stdout
    line_with(out, "Romeo Newcomer")
    upd = line_with(out, "Sierra New")
    assert "title" in upd.split("Sierra New", 1)[1]
    assert "Sierra Old" not in out
    assert "Tango Same" not in out
    body = body_of(out)
    assert "Entries" in body
    for name in ("Episodes", "Streams", "Clips"):
        assert name not in body
    assert "https://media.example.com/channel/chan42" in lines_of(out)[-1]
    assert_readonly(d, before)


def test_digest_v1_numeric_change_detection(mv, tmp_path):
    # Latest two by numeric order are 99999 -> 100000 (values 1 -> 2): changed.
    # Lexicographic order would make "99999" latest and compare against "100000".
    cat = {
        "version": 1,
        "source_id": "c9",
        "entries": [
            legacy_entry("a1", "Uniform Entry", key="5000",
                         views={"5000": 1, "99999": 1, "100000": 2}),
            # numerically latest two equal (2, 2) -> not notable; lexicographic would see change.
            legacy_entry("a2", "Victor Entry", key="5000",
                         views={"5000": 9, "99999": 2, "100000": 2}),
        ],
    }
    write_vault(tmp_path, "old", cat)
    r = mv("digest", "old")
    assert r.returncode == 0, r.stderr
    line_with(r.stdout, "Uniform Entry")
    assert "Victor Entry" not in r.stdout
