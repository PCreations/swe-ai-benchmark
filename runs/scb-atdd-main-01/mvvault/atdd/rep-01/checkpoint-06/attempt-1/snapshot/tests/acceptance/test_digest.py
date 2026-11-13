"""Acceptance tests for the `digest` command."""

import json

import pytest

from conftest import run_mvault

T1 = "2024-06-01T10:00:00"
T2 = "2024-06-02T10:00:00"
T3 = "2024-06-03T10:00:00"
SRC = "https://src.example.org/feed/xyz"


def v3_entry(id_, published="2024-05-01T00:00:00", title=None, removed=None, **fields):
    e = {
        "id": id_,
        "published": published,
        "width": 1920,
        "height": 1080,
        "title": title if title is not None else {T1: "Title " + id_},
        "description": {T1: "Desc " + id_},
        "views": {T1: 100},
        "likes": {T1: 10},
        "preview": {T1: "hash-" + id_},
        "removed": removed if removed is not None else {T1: False},
        "annotations": [],
    }
    e.update(fields)
    return e


def v2_entry(id_, published="2024-05-01T00:00:00", title=None, **fields):
    e = v3_entry(id_, published, title, **fields)
    del e["removed"]
    del e["annotations"]
    return e


def v1_entry(id_, title=None, ts="1700000000", **fields):
    e = {
        "id": id_,
        "published": "2024-05-01T00:00:00",
        "width": 1280,
        "height": 720,
        "title": title if title is not None else {ts: "Title " + id_},
        "description": {ts: "Desc " + id_},
        "views": {ts: 100},
        "likes": {ts: 10},
        "preview": {ts: "hash-" + id_},
    }
    e.update(fields)
    return e


def write(tmp_path, cat, name="v"):
    vault = tmp_path / name
    vault.mkdir(exist_ok=True)
    (vault / "catalog.json").write_text(json.dumps(cat, indent=2), encoding="utf-8")
    return vault


def v3(episodes=(), streams=(), clips=(), source=SRC):
    return {"version": 3, "source": source, "episodes": list(episodes),
            "streams": list(streams), "clips": list(clips)}


def v2(episodes=(), streams=(), clips=(), source=SRC):
    return {"version": 2, "source": source, "episodes": list(episodes),
            "streams": list(streams), "clips": list(clips)}


def digest(tmp_path, name="v"):
    r = run_mvault(tmp_path, "digest", name)
    assert r.returncode == 0, r.stderr
    return r.stdout


def lines(out):
    return [ln for ln in out.splitlines() if ln.strip()]


def line_with(out, text):
    found = [ln for ln in out.splitlines() if text in ln]
    assert len(found) == 1, (text, out)
    return found[0]


def snapshot(vault):
    return {p.name: p.read_bytes() for p in vault.iterdir() if p.is_file()}


# ---------------------------------------------------------------- v3


def test_digest_v3_additions_updates_removals(tmp_path):
    write(tmp_path, v3(episodes=[
        v3_entry("e-add", title={T2: "Brand New"}),
        v3_entry("e-upd", title={T1: "Old Name", T2: "Fresh Name"}),
        v3_entry("e-rem", title={T1: "Going Away"}, removed={T1: False, T2: True}),
        v3_entry("e-same", title={T1: "Quiet", T2: "Quiet"}, views={T1: 5, T2: 5}),
    ]))
    out = digest(tmp_path)
    assert "Episodes" in out
    assert "Brand New" in out
    assert "Going Away" in out
    upd = line_with(out, "Fresh Name")
    assert "(" in upd and "title" in upd.split("Fresh Name", 1)[1]
    assert "Old Name" not in out
    assert "Quiet" not in out
    low = out.lower()
    assert "remov" in low
    assert "add" in low or "new" in low


def test_digest_update_lists_all_changed_fields(tmp_path):
    write(tmp_path, v3(episodes=[
        v3_entry("e1", title={T1: "Multi", T2: "Multi"},
                 views={T1: 1, T2: 2}, likes={T1: 1, T2: 3}, description={T1: "a"}),
    ]))
    out = digest(tmp_path)
    ln = line_with(out, "Multi")
    suffix = ln.split("Multi", 1)[1]
    assert "(" in suffix and ")" in suffix
    assert "views" in suffix and "likes" in suffix
    assert "title" not in suffix and "description" not in suffix


def test_digest_uses_latest_two_values_only(tmp_path):
    # title changed earlier but not at the latest observation -> not an update
    write(tmp_path, v3(episodes=[
        v3_entry("e1", title={T1: "A", T2: "Settled", T3: "Settled"}),
    ]))
    out = digest(tmp_path)
    assert "Settled" not in out
    assert "no notable changes" in out.lower()


def test_digest_current_title_is_lexicographically_latest(tmp_path):
    # dict order deliberately not chronological
    write(tmp_path, v3(episodes=[
        v3_entry("e1", title={T3: "Newest Title", T1: "Oldest Title", T2: "Middle Title"}),
    ]))
    out = digest(tmp_path)
    ln = line_with(out, "Newest Title")
    assert "title" in ln.split("Newest Title", 1)[1]
    assert "Oldest Title" not in out and "Middle Title" not in out


def test_digest_removal_takes_precedence(tmp_path):
    write(tmp_path, v3(episodes=[
        v3_entry("e1", title={T1: "Before", T2: "Vanished Show"}, removed={T1: False, T2: True}),
    ]))
    out = digest(tmp_path)
    assert out.count("Vanished Show") == 1
    assert "remov" in out.lower()


def test_digest_removal_with_single_removed_true(tmp_path):
    write(tmp_path, v3(episodes=[
        v3_entry("e1", title={T1: "Ghost"}, removed={T1: True}),
        v3_entry("e2", title={T1: "Ghost Two", T2: "Ghost Two"}, removed={T1: True, T2: True}),
    ]))
    out = digest(tmp_path)
    assert out.count("Ghost") == 1  # only e1 is a removal; e2 already removed before
    assert "remov" in out.lower()


def test_digest_reappearance_indicated_with_other_fields(tmp_path):
    write(tmp_path, v3(episodes=[
        v3_entry("e1", title={T1: "Was", T3: "Is Back"},
                 removed={T1: False, T2: True, T3: False}),
    ]))
    out = digest(tmp_path)
    ln = line_with(out, "Is Back")
    suffix = ln.split("Is Back", 1)[1].lower()
    assert "title" in suffix
    assert any(w in suffix for w in ("reappear", "restor", "return", "removed", "back")), ln


def test_digest_category_order_and_empty_omitted(tmp_path):
    write(tmp_path, v3(
        episodes=[v3_entry("e1", title={T1: "Ep Item"})],
        streams=[v3_entry("s1", title={T1: "Quiet Stream", T2: "Quiet Stream"},
                          views={T1: 1, T2: 1})],
        clips=[v3_entry("c1", title={T1: "Clip Item"})],
    ))
    out = digest(tmp_path)
    assert "Episodes" in out and "Clips" in out
    assert "Streams" not in out
    assert out.index("Episodes") < out.index("Ep Item") < out.index("Clips") < out.index("Clip Item")


def test_digest_all_categories_in_order(tmp_path):
    write(tmp_path, v3(
        episodes=[v3_entry("e1", title={T1: "Ep Item"})],
        streams=[v3_entry("s1", title={T1: "St Item"})],
        clips=[v3_entry("c1", title={T1: "Cl Item"})],
    ))
    out = digest(tmp_path)
    assert out.index("Episodes") < out.index("Streams") < out.index("Clips")
    assert out.index("Streams") < out.index("St Item") < out.index("Clips")


def test_digest_no_changes(tmp_path):
    write(tmp_path, v3(episodes=[
        v3_entry("e1", title={T1: "Same", T2: "Same"}, views={T1: 1, T2: 1}),
    ]))
    out = digest(tmp_path)
    assert "no notable changes" in out.lower()
    assert "Same" not in out
    assert "Episodes" not in out


def test_digest_empty_vault_no_changes(tmp_path):
    write(tmp_path, v3())
    out = digest(tmp_path)
    assert "no notable changes" in out.lower()
    assert SRC in lines(out)[-1]


def test_digest_trailing_line_has_source(tmp_path):
    write(tmp_path, v3(episodes=[v3_entry("e1", title={T1: "Thing"})]))
    out = digest(tmp_path)
    assert SRC in lines(out)[-1]
    assert "Thing" not in lines(out)[-1]


def test_digest_is_deterministic(tmp_path):
    write(tmp_path, v3(
        episodes=[v3_entry("e%d" % i, title={T1: "Item %d" % i}) for i in range(5)]
        + [v3_entry("u%d" % i, title={T1: "x", T2: "Upd %d" % i}) for i in range(5)],
        clips=[v3_entry("c%d" % i, removed={T1: False, T2: True}) for i in range(3)],
    ))
    a = lines(digest(tmp_path))
    b = lines(digest(tmp_path))
    assert a[:-1] == b[:-1]
    assert len(a) > 1


def test_digest_is_read_only(tmp_path):
    vault = write(tmp_path, v3(episodes=[v3_entry("e1", title={T1: "Thing"})]))
    before = snapshot(vault)
    digest(tmp_path)
    assert snapshot(vault) == before
    assert not (vault / "catalog.bak").exists()


# ---------------------------------------------------------------- v2


def test_digest_v2_works_without_migrating(tmp_path):
    vault = write(tmp_path, v2(
        episodes=[v2_entry("e1", title={T1: "Old V2", T2: "New V2"})],
        streams=[v2_entry("s1", title={T1: "Stream Add"})],
    ))
    before = snapshot(vault)
    out = digest(tmp_path)
    assert snapshot(vault) == before
    assert json.loads((vault / "catalog.json").read_text())["version"] == 2
    assert "Episodes" in out and "Streams" in out and "Clips" not in out
    assert out.index("Episodes") < out.index("Streams")
    ln = line_with(out, "New V2")
    assert "title" in ln.split("New V2", 1)[1]
    assert "Stream Add" in out
    assert "Old V2" not in out
    assert SRC in lines(out)[-1]


def test_digest_v2_no_removals_group(tmp_path):
    write(tmp_path, v2(episodes=[v2_entry("e1", title={T1: "Only Add"})]))
    out = digest(tmp_path)
    assert "Only Add" in out
    body = "\n".join(lines(out)[:-1]).lower()
    assert "remov" not in body


# ---------------------------------------------------------------- v1


def test_digest_v1_single_entries_group_and_numeric_order(tmp_path):
    vault = write(tmp_path, {"version": 1, "source_id": "chan42", "entries": [
        # numeric: 1000000000 > 999999999, lexicographic would say otherwise
        v1_entry("e1", title={"999999999": "Older Epoch", "1000000000": "Newer Epoch"}),
        v1_entry("e2", title={"1700000000": "Fresh V1"}),
    ]})
    before = snapshot(vault)
    out = digest(tmp_path)
    assert snapshot(vault) == before
    assert "Entries" in out
    assert "Episodes" not in out and "Streams" not in out and "Clips" not in out
    ln = line_with(out, "Newer Epoch")
    assert "title" in ln.split("Newer Epoch", 1)[1]
    assert "Older Epoch" not in out
    assert "Fresh V1" in out
    assert "https://media.example.com/channel/chan42" in lines(out)[-1]


def test_digest_v1_numeric_order_for_update_detection(tmp_path):
    # latest two by numeric order are equal -> no update, though lexicographic differs
    write(tmp_path, {"version": 1, "source_id": "c", "entries": [
        v1_entry("e1", title={"999999999": "Stable", "1000000000": "Stable", "99999999": "Ancient"}),
    ]})
    out = digest(tmp_path)
    assert "no notable changes" in out.lower()
    assert "Stable" not in out.replace("no notable changes", "")


# ---------------------------------------------------------------- errors


def test_digest_missing_vault(tmp_path):
    r = run_mvault(tmp_path, "digest", "nosuchvault")
    assert r.returncode != 0
    assert "nosuchvault" in r.stderr
    assert not (tmp_path / "nosuchvault").exists()


@pytest.mark.parametrize("version", [4, 99])
def test_digest_unsupported_version(tmp_path, version):
    vault = write(tmp_path, {"version": version, "source": SRC, "episodes": [],
                             "streams": [], "clips": []})
    before = snapshot(vault)
    r = run_mvault(tmp_path, "digest", "v")
    assert r.returncode != 0
    assert str(version) in r.stderr
    assert snapshot(vault) == before
