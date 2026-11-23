"""Acceptance tests for entry annotations (POST / PATCH / DELETE on detail pages)
and annotation-triggered auto-migration of legacy vaults."""

import html
import json
import re
from datetime import datetime

import pytest

from conftest import load_catalog
from test_cli_serve import (
    T1, T2, Viewer, legacy_entry, v1_catalog, v2_catalog, v3_catalog, v3_entry,
    write_vault,
)

REDIRECTS = (302, 303)
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")


@pytest.fixture
def viewer(tmp_path):
    started = []

    def _start(*args):
        v = Viewer(tmp_path, *args)
        started.append(v)
        return v

    yield _start
    for v in started:
        v.close()


def send(v, method, path, payload):
    body = payload if isinstance(payload, (bytes, str)) else json.dumps(payload)
    if isinstance(body, str):
        body = body.encode("utf-8")
    return v.request(method, path, body=body,
                     headers={"Content-Type": "application/json"})


def visible_text(body):
    body = re.sub(r"(?is)<title>.*?</title>", " ", body)
    body = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", body)
    body = re.sub(r"(?s)<[^>]*>", " ", body)
    return html.unescape(body)


def assert_clean_error(r, status):
    assert r.status == status, (r.status, r.body[:500])
    assert "Traceback" not in r.body
    assert 'File "' not in r.body


def assert_redirect_to(r, path, query=None):
    assert r.status in REDIRECTS, (r.status, r.body[:500])
    loc = r.location
    if query is None:
        assert r.location_path == path, loc
    else:
        assert loc == f"{path}?{query}", loc


def entry_of(catalog, category, id_):
    matches = [e for e in catalog[category] if e["id"] == id_]
    assert len(matches) == 1
    return matches[0]


def annotations(d, category, id_):
    return entry_of(load_catalog(d / "catalog.json"), category, id_)["annotations"]


def v3_vault(tmp_path, name="vv"):
    return write_vault(tmp_path, name, v3_catalog(
        episodes=[v3_entry("e1", "Entry One"), v3_entry("e2", "Entry Two")],
        streams=[v3_entry("s1", "Stream One")],
    ))


DETAIL = "/catalog/vv/episodes/e1"


# ---------------------------------------------------------------- create


def test_create_annotation_v3(viewer, tmp_path):
    d = v3_vault(tmp_path)
    v = viewer()
    r = send(v, "POST", DETAIL, {"title": "Intro ends", "timecode": "1:30",
                                 "body": "Main part starts here"})
    assert_redirect_to(r, DETAIL, "timecode=90")
    anns = annotations(d, "episodes", "e1")
    assert len(anns) == 1
    a = anns[0]
    assert isinstance(a["id"], str) and a["id"]
    assert a["timecode"] == 90 and isinstance(a["timecode"], int)
    assert a["title"] == "Intro ends"
    assert a["body"] == "Main part starts here"
    # other entries untouched
    cat = load_catalog(d / "catalog.json")
    assert entry_of(cat, "episodes", "e2")["annotations"] == []
    assert entry_of(cat, "streams", "s1")["annotations"] == []
    assert cat["version"] == 3


def test_create_annotation_body_defaults_to_null(viewer, tmp_path):
    d = v3_vault(tmp_path)
    v = viewer()
    r = send(v, "POST", DETAIL, {"title": "No body", "timecode": "7"})
    assert_redirect_to(r, DETAIL, "timecode=7")
    anns = annotations(d, "episodes", "e1")
    assert len(anns) == 1
    assert "body" in anns[0] and anns[0]["body"] is None
    assert anns[0]["title"] == "No body"
    assert anns[0]["timecode"] == 7


@pytest.mark.parametrize("timecode,seconds", [
    ("90", 90),
    ("1:30", 90),
    ("1:01:30", 3690),
    ("90:00", 5400),
    ("0", 0),
    ("007", 7),
    ("01:05", 65),
    ("00:00:07", 7),
    ("1:75", 135),
    ("2:00:00", 7200),
])
def test_timecode_parsing(viewer, tmp_path, timecode, seconds):
    d = v3_vault(tmp_path)
    v = viewer()
    r = send(v, "POST", DETAIL, {"title": "T", "timecode": timecode})
    assert_redirect_to(r, DETAIL, f"timecode={seconds}")
    anns = annotations(d, "episodes", "e1")
    assert [a["timecode"] for a in anns] == [seconds]
    assert isinstance(anns[0]["timecode"], int)


@pytest.mark.parametrize("timecode", [
    "abc", "", "1:2:3:4", "-5", "1.5", "1:-30", "1::30", ":30", "30:", "1:3a", "1,30",
])
def test_invalid_timecode_rejected(viewer, tmp_path, timecode):
    d = v3_vault(tmp_path)
    before = (d / "catalog.json").read_bytes()
    v = viewer()
    r = send(v, "POST", DETAIL, {"title": "T", "timecode": timecode})
    assert_clean_error(r, 400)
    assert "timecode" in visible_text(r.body).lower()
    assert (d / "catalog.json").read_bytes() == before


@pytest.mark.parametrize("field", ["title", "timecode"])
def test_create_missing_field(viewer, tmp_path, field):
    d = v3_vault(tmp_path)
    before = (d / "catalog.json").read_bytes()
    v = viewer()
    payload = {"title": "T", "timecode": "10", "body": "b"}
    del payload[field]
    r = send(v, "POST", DETAIL, payload)
    assert_clean_error(r, 400)
    assert field in visible_text(r.body).lower()
    assert (d / "catalog.json").read_bytes() == before


@pytest.mark.parametrize("method", ["POST", "PATCH", "DELETE"])
def test_malformed_json_400(viewer, tmp_path, method):
    d = v3_vault(tmp_path)
    before = (d / "catalog.json").read_bytes()
    v = viewer()
    r = send(v, method, DETAIL, b'{"title": "x", "timecode": ')
    assert_clean_error(r, 400)
    assert (d / "catalog.json").read_bytes() == before


def test_multiple_annotations_creation_order_and_unique_ids(viewer, tmp_path):
    d = v3_vault(tmp_path)
    v = viewer()
    for title, tc in (("Zulu Late", "10:00"), ("Alpha Early", "5"), ("Mike Middle", "1:00")):
        r = send(v, "POST", DETAIL, {"title": title, "timecode": tc})
        assert r.status in REDIRECTS, r.status
    anns = annotations(d, "episodes", "e1")
    assert [a["title"] for a in anns] == ["Zulu Late", "Alpha Early", "Mike Middle"]
    assert [a["timecode"] for a in anns] == [600, 5, 60]
    ids = [a["id"] for a in anns]
    assert all(isinstance(i, str) and i for i in ids)
    assert len(set(ids)) == 3
    page = v.get(DETAIL)
    assert page.status == 200
    text = visible_text(page.body)
    positions = [text.find(t) for t in ("Zulu Late", "Alpha Early", "Mike Middle")]
    assert all(p >= 0 for p in positions), positions
    assert positions == sorted(positions)


def test_detail_page_renders_annotations(viewer, tmp_path):
    v3_vault(tmp_path)
    v = viewer()
    r = send(v, "POST", DETAIL, {"title": "Kilo Marker", "timecode": "1:01:30",
                                 "body": "Lima <b>body</b> text"})
    assert r.status in REDIRECTS
    page = v.get(DETAIL)
    assert page.status == 200
    text = visible_text(page.body)
    assert "Kilo Marker" in text
    assert "Lima <b>body</b> text" in text
    # the page reached by the create redirect also works
    page = v.get(r.location)
    assert page.status == 200
    assert "Kilo Marker" in visible_text(page.body)
    # other entries don't show it
    other = v.get("/catalog/vv/episodes/e2")
    assert other.status == 200
    assert "Kilo Marker" not in other.body


def test_detail_page_with_timecode_query(viewer, tmp_path):
    v3_vault(tmp_path)
    (tmp_path / "vv" / "media").mkdir()
    (tmp_path / "vv" / "media" / "show-e1.mp4").write_bytes(b"video")
    v = viewer()
    r = v.get(DETAIL + "?timecode=90")
    assert r.status == 200
    assert "Entry One" in r.body
    assert "/vault/vv/media/show-e1.mp4" in r.body
    assert "90" in r.body


def test_existing_annotations_rendered_from_catalog(viewer, tmp_path):
    e = v3_entry("e1", "Entry One", annotations=[
        {"id": "x1", "timecode": 12, "title": "Preexisting Oscar", "body": None},
        {"id": "x2", "timecode": 3, "title": "Preexisting Papa", "body": "Quebec note"},
    ])
    write_vault(tmp_path, "vv", v3_catalog(episodes=[e]))
    v = viewer()
    page = v.get(DETAIL)
    assert page.status == 200
    text = visible_text(page.body)
    assert "Preexisting Oscar" in text and "Preexisting Papa" in text
    assert "Quebec note" in text
    assert text.find("Preexisting Oscar") < text.find("Preexisting Papa")


def test_create_writes_backup_of_pre_annotation_catalog(viewer, tmp_path):
    d = v3_vault(tmp_path)
    original = load_catalog(d / "catalog.json")
    v = viewer()
    r = send(v, "POST", DETAIL, {"title": "First", "timecode": "1"})
    assert r.status in REDIRECTS
    assert load_catalog(d / "catalog.bak") == original
    after_first = load_catalog(d / "catalog.json")
    r = send(v, "POST", DETAIL, {"title": "Second", "timecode": "2"})
    assert r.status in REDIRECTS
    assert load_catalog(d / "catalog.bak") == after_first


# ---------------------------------------------------------------- update


def _seed(tmp_path):
    e = v3_entry("e1", "Entry One", annotations=[
        {"id": "a-1", "timecode": 10, "title": "Old Title A", "body": "Old Body A"},
        {"id": "a-2", "timecode": 20, "title": "Old Title B", "body": None},
    ])
    return write_vault(tmp_path, "vv", v3_catalog(episodes=[e, v3_entry("e2", "Entry Two")]))


def test_patch_title_only_keeps_body(viewer, tmp_path):
    d = _seed(tmp_path)
    original = load_catalog(d / "catalog.json")
    v = viewer()
    r = send(v, "PATCH", DETAIL, {"id": "a-1", "title": "New Title A"})
    assert_redirect_to(r, DETAIL)
    anns = annotations(d, "episodes", "e1")
    assert anns == [
        {"id": "a-1", "timecode": 10, "title": "New Title A", "body": "Old Body A"},
        {"id": "a-2", "timecode": 20, "title": "Old Title B", "body": None},
    ]
    assert load_catalog(d / "catalog.bak") == original
    page = v.get(DETAIL)
    text = visible_text(page.body)
    assert "New Title A" in text and "Old Title A" not in text


def test_patch_body_only_keeps_title(viewer, tmp_path):
    d = _seed(tmp_path)
    v = viewer()
    r = send(v, "PATCH", DETAIL, {"id": "a-2", "body": "Fresh Body B"})
    assert_redirect_to(r, DETAIL)
    anns = annotations(d, "episodes", "e1")
    assert anns[1] == {"id": "a-2", "timecode": 20, "title": "Old Title B",
                       "body": "Fresh Body B"}
    assert anns[0] == {"id": "a-1", "timecode": 10, "title": "Old Title A",
                       "body": "Old Body A"}
    assert "Fresh Body B" in visible_text(v.get(DETAIL).body)


def test_patch_title_and_body(viewer, tmp_path):
    d = _seed(tmp_path)
    v = viewer()
    r = send(v, "PATCH", DETAIL, {"id": "a-1", "title": "T2", "body": "B2"})
    assert_redirect_to(r, DETAIL)
    anns = annotations(d, "episodes", "e1")
    assert anns[0] == {"id": "a-1", "timecode": 10, "title": "T2", "body": "B2"}
    assert [a["id"] for a in anns] == ["a-1", "a-2"]


def test_patch_missing_id(viewer, tmp_path):
    d = _seed(tmp_path)
    before = (d / "catalog.json").read_bytes()
    v = viewer()
    r = send(v, "PATCH", DETAIL, {"title": "x"})
    assert_clean_error(r, 400)
    assert re.search(r"\bid\b", visible_text(r.body).lower())
    assert (d / "catalog.json").read_bytes() == before


def test_patch_unknown_id_404(viewer, tmp_path):
    d = _seed(tmp_path)
    before = (d / "catalog.json").read_bytes()
    v = viewer()
    r = send(v, "PATCH", DETAIL, {"id": "nope", "title": "x"})
    assert_clean_error(r, 404)
    assert (d / "catalog.json").read_bytes() == before


def test_patch_id_scoped_to_entry(viewer, tmp_path):
    d = _seed(tmp_path)
    before = (d / "catalog.json").read_bytes()
    v = viewer()
    r = send(v, "PATCH", "/catalog/vv/episodes/e2", {"id": "a-1", "title": "x"})
    assert_clean_error(r, 404)
    assert (d / "catalog.json").read_bytes() == before


# ---------------------------------------------------------------- delete


def test_delete_annotation(viewer, tmp_path):
    d = _seed(tmp_path)
    original = load_catalog(d / "catalog.json")
    v = viewer()
    r = send(v, "DELETE", DETAIL, {"id": "a-1"})
    assert_redirect_to(r, DETAIL)
    anns = annotations(d, "episodes", "e1")
    assert anns == [{"id": "a-2", "timecode": 20, "title": "Old Title B", "body": None}]
    assert load_catalog(d / "catalog.bak") == original
    text = visible_text(v.get(DETAIL).body)
    assert "Old Title A" not in text
    assert "Old Title B" in text


def test_delete_missing_id(viewer, tmp_path):
    d = _seed(tmp_path)
    before = (d / "catalog.json").read_bytes()
    v = viewer()
    r = send(v, "DELETE", DETAIL, {})
    assert_clean_error(r, 400)
    assert re.search(r"\bid\b", visible_text(r.body).lower())
    assert (d / "catalog.json").read_bytes() == before


def test_delete_unknown_id_404(viewer, tmp_path):
    d = _seed(tmp_path)
    before = (d / "catalog.json").read_bytes()
    v = viewer()
    r = send(v, "DELETE", DETAIL, {"id": "a-999"})
    assert_clean_error(r, 404)
    assert (d / "catalog.json").read_bytes() == before


def test_create_then_patch_then_delete_roundtrip(viewer, tmp_path):
    d = v3_vault(tmp_path)
    v = viewer()
    r = send(v, "POST", DETAIL, {"title": "Round Trip", "timecode": "45", "body": "rb"})
    assert r.status in REDIRECTS
    ann_id = annotations(d, "episodes", "e1")[0]["id"]
    r = send(v, "PATCH", DETAIL, {"id": ann_id, "title": "Round Trip Edited"})
    assert_redirect_to(r, DETAIL)
    assert annotations(d, "episodes", "e1") == [
        {"id": ann_id, "timecode": 45, "title": "Round Trip Edited", "body": "rb"}]
    assert "Round Trip Edited" in visible_text(v.get(DETAIL).body)
    r = send(v, "DELETE", DETAIL, {"id": ann_id})
    assert_redirect_to(r, DETAIL)
    assert annotations(d, "episodes", "e1") == []
    assert "Round Trip Edited" not in visible_text(v.get(DETAIL).body)


# ---------------------------------------------------------------- auto-migration


def _v1_vault(tmp_path):
    cat = v1_catalog([
        legacy_entry("a1", "Legacy One", key="1704067200",
                     views={"1704067200": 5, "1718444400": 100}),
        legacy_entry("a2", "Legacy Two", key="1000000000"),
    ])
    return write_vault(tmp_path, "old1", cat), cat


def test_v1_auto_migration_on_create(viewer, tmp_path):
    d, original = _v1_vault(tmp_path)
    v = viewer()
    r = send(v, "POST", "/catalog/old1/entries/a1",
             {"title": "Legacy Note", "timecode": "2:00", "body": "from v1"})
    assert_redirect_to(r, "/catalog/old1/episodes/a1", "timecode=120")

    cat = load_catalog(d / "catalog.json")
    assert cat["version"] == 3
    assert cat["source"] == "https://media.example.com/channel/chan7"
    assert "source_id" not in cat and "entries" not in cat
    assert cat["streams"] == [] and cat["clips"] == []
    assert [e["id"] for e in cat["episodes"]] == ["a1", "a2"]
    a1 = entry_of(cat, "episodes", "a1")
    assert a1["title"] == {"2024-01-01T00:00:00": "Legacy One"}
    assert a1["views"] == {"2024-01-01T00:00:00": 5, "2024-06-15T09:40:00": 100}
    a2 = entry_of(cat, "episodes", "a2")
    assert a2["title"] == {"2001-09-09T01:46:40": "Legacy Two"}
    assert a2["annotations"] == []
    anns = a1["annotations"]
    assert len(anns) == 1
    assert anns[0]["title"] == "Legacy Note"
    assert anns[0]["body"] == "from v1"
    assert anns[0]["timecode"] == 120
    assert isinstance(anns[0]["id"], str) and anns[0]["id"]

    removed_keys = set()
    for e in cat["episodes"]:
        assert len(e["removed"]) == 1
        (k, val), = e["removed"].items()
        assert TS_RE.match(k)
        datetime.strptime(k, "%Y-%m-%dT%H:%M:%S")
        assert val is False
        removed_keys.add(k)
    assert len(removed_keys) == 1

    assert load_catalog(d / "catalog.bak") == original


def test_v1_after_auto_migration_routing(viewer, tmp_path):
    d, _ = _v1_vault(tmp_path)
    v = viewer()
    r = send(v, "POST", "/catalog/old1/entries/a1", {"title": "Routed Note", "timecode": "3"})
    assert r.status in REDIRECTS
    page = v.get("/catalog/old1/episodes/a1")
    assert page.status == 200
    assert "Routed Note" in visible_text(page.body)
    assert "Legacy One" in page.body
    listing = v.get("/catalog/old1/episodes")
    assert listing.status == 200
    assert "Legacy Two" in listing.body
    for cat in ("streams", "clips"):
        assert v.get(f"/catalog/old1/{cat}").status == 200
    retired = v.get("/catalog/old1/entries/a1")
    assert "Traceback" not in retired.body
    if retired.status in REDIRECTS:
        assert retired.location_path.startswith("/catalog/old1/episodes")
    else:
        assert retired.status == 404, retired.status
    old_listing = v.get("/catalog/old1/entries")
    assert old_listing.status in REDIRECTS + (404,)
    if old_listing.status in REDIRECTS:
        assert old_listing.location_path.startswith("/catalog/old1/episodes")


def test_v1_after_auto_migration_patch_and_delete(viewer, tmp_path):
    d, _ = _v1_vault(tmp_path)
    v = viewer()
    r = send(v, "POST", "/catalog/old1/entries/a1", {"title": "Mig Note", "timecode": "3"})
    assert r.status in REDIRECTS
    migrated = load_catalog(d / "catalog.json")
    ann_id = entry_of(migrated, "episodes", "a1")["annotations"][0]["id"]
    r = send(v, "PATCH", "/catalog/old1/episodes/a1", {"id": ann_id, "body": "added"})
    assert_redirect_to(r, "/catalog/old1/episodes/a1")
    assert annotations(d, "episodes", "a1") == [
        {"id": ann_id, "timecode": 3, "title": "Mig Note", "body": "added"}]
    assert load_catalog(d / "catalog.bak") == migrated
    r = send(v, "DELETE", "/catalog/old1/episodes/a1", {"id": ann_id})
    assert_redirect_to(r, "/catalog/old1/episodes/a1")
    assert annotations(d, "episodes", "a1") == []


def test_v2_auto_migration_on_create(viewer, tmp_path):
    original = v2_catalog(
        episodes=[legacy_entry("e1", "V2 Ep", title={T1: "V2 Ep Old", T2: "V2 Ep"})],
        streams=[legacy_entry("s1", "V2 Stream")],
        clips=[legacy_entry("c1", "V2 Clip")],
    )
    d = write_vault(tmp_path, "old2", original)
    v = viewer()
    r = send(v, "POST", "/catalog/old2/streams/s1", {"title": "V2 Note", "timecode": "01:00:00"})
    assert_redirect_to(r, "/catalog/old2/streams/s1", "timecode=3600")
    cat = load_catalog(d / "catalog.json")
    assert cat["version"] == 3
    assert cat["source"] == original["source"]
    for category, id_ in (("episodes", "e1"), ("streams", "s1"), ("clips", "c1")):
        e = entry_of(cat, category, id_)
        orig = entry_of(original, category, id_)
        for f in ("published", "width", "height", "title", "description",
                  "views", "likes", "preview"):
            assert e[f] == orig[f], f
        assert len(e["removed"]) == 1 and list(e["removed"].values()) == [False]
    assert len({k for c in ("episodes", "streams", "clips")
                for e in cat[c] for k in e["removed"]}) == 1
    assert entry_of(cat, "episodes", "e1")["annotations"] == []
    assert entry_of(cat, "clips", "c1")["annotations"] == []
    anns = entry_of(cat, "streams", "s1")["annotations"]
    assert len(anns) == 1
    assert anns[0]["title"] == "V2 Note" and anns[0]["timecode"] == 3600
    assert anns[0]["body"] is None
    assert load_catalog(d / "catalog.bak") == original
    page = v.get("/catalog/old2/streams/s1")
    assert page.status == 200
    assert "V2 Note" in visible_text(page.body)


def test_auto_migration_failure_500_catalog_unchanged(viewer, tmp_path):
    cat = v1_catalog([
        legacy_entry("a1", "Good Entry", key="1704067200"),
        legacy_entry("a2", "Bad Entry", key="1704067200", title={"not-an-epoch": "x"}),
    ])
    d = write_vault(tmp_path, "old1", cat)
    before = (d / "catalog.json").read_bytes()
    v = viewer()
    r = send(v, "POST", "/catalog/old1/entries/a1", {"title": "Doomed", "timecode": "5"})
    assert_clean_error(r, 500)
    assert visible_text(r.body).strip()
    assert (d / "catalog.json").read_bytes() == before

