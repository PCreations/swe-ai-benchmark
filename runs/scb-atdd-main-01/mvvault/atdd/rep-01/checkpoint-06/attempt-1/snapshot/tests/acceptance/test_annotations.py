"""Acceptance tests for entry annotations (POST/PATCH/DELETE on entry detail pages)
and auto-migration of v1/v2 vaults triggered by annotation writes."""

import json
import re
import urllib.parse
from datetime import datetime, timezone

import pytest

from test_serve import (  # noqa: F401  (serve is a fixture)
    SRC, T1, T2, no_traceback, serve, snapshot, v1, v1_entry, v2, v2_entry, v3, v3_entry,
    write,
)

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")
JSON_HDR = {"Content-Type": "application/json"}


# ---------------------------------------------------------------- helpers


def send(s, method, path, payload):
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")
    status, resp, text = s.raw(method, path, body=body, headers=dict(JSON_HDR))
    no_traceback(text)
    return status, resp, text


def loc(resp):
    loc_ = resp.getheader("Location")
    assert loc_, "redirect without Location header"
    return urllib.parse.urlparse(loc_)


def assert_redirect_to(status, resp, path):
    assert status in (301, 302, 303, 307, 308), status
    u = loc(resp)
    assert u.path == path, resp.getheader("Location")
    return u


def load(vault):
    return json.loads((vault / "catalog.json").read_text(encoding="utf-8"))


def load_bak(vault):
    return json.loads((vault / "catalog.bak").read_text(encoding="utf-8"))


def find(cat, category, id_):
    for e in cat[category]:
        if e["id"] == id_:
            return e
    raise AssertionError("entry %s not in %s" % (id_, category))


def get_text(s, path):
    status, resp, text = s.get(path)
    assert status == 200, status
    no_traceback(text)
    return text


def create(s, path, title, timecode, body=None, with_body=True):
    payload = {"title": title, "timecode": timecode}
    if with_body and body is not None:
        payload["body"] = body
    return send(s, "POST", path, payload)


def iso(epoch):
    return datetime.fromtimestamp(int(epoch), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


# ---------------------------------------------------------------- create on v3


def test_create_annotation_v3_redirect_and_storage(serve):
    vault = write(serve.root, v3(episodes=[v3_entry("e1"), v3_entry("e2")]))
    s = serve()
    status, resp, _ = create(s, "/catalog/v/episodes/e1", "Intro", "1:30", "Some body")
    u = assert_redirect_to(status, resp, "/catalog/v/episodes/e1")
    assert urllib.parse.parse_qs(u.query) == {"timecode": ["90"]}
    cat = load(vault)
    assert cat["version"] == 3
    anns = find(cat, "episodes", "e1")["annotations"]
    assert len(anns) == 1
    a = anns[0]
    assert isinstance(a["id"], str) and a["id"]
    assert a["timecode"] == 90 and isinstance(a["timecode"], int) \
        and not isinstance(a["timecode"], bool)
    assert a["title"] == "Intro"
    assert a["body"] == "Some body"
    assert find(cat, "episodes", "e2")["annotations"] == []


def test_create_annotation_body_defaults_to_null(serve):
    vault = write(serve.root, v3(clips=[v3_entry("c1")]))
    s = serve()
    status, resp, _ = create(s, "/catalog/v/clips/c1", "No body", "5")
    u = assert_redirect_to(status, resp, "/catalog/v/clips/c1")
    assert urllib.parse.parse_qs(u.query) == {"timecode": ["5"]}
    (a,) = find(load(vault), "clips", "c1")["annotations"]
    assert "body" in a and a["body"] is None
    assert a["title"] == "No body"
    assert a["timecode"] == 5


@pytest.mark.parametrize("timecode,seconds", [
    ("90", 90),
    ("1:30", 90),
    ("1:01:30", 3690),
    ("90:00", 5400),
    ("0", 0),
    ("00090", 90),
    ("01:05", 65),
    ("0:00:07", 7),
    ("2:75:99", 2 * 3600 + 75 * 60 + 99),
])
def test_timecode_parsing(serve, timecode, seconds):
    vault = write(serve.root, v3(streams=[v3_entry("s1")]))
    s = serve()
    status, resp, _ = create(s, "/catalog/v/streams/s1", "T", timecode)
    u = assert_redirect_to(status, resp, "/catalog/v/streams/s1")
    assert urllib.parse.parse_qs(u.query) == {"timecode": [str(seconds)]}
    (a,) = find(load(vault), "streams", "s1")["annotations"]
    assert a["timecode"] == seconds


@pytest.mark.parametrize("timecode", [
    "abc", "", "1:2:3:4", "-5", "1.5", "1::30", ":30", "1:", "1:-1", "1:3a",
])
def test_invalid_timecode_400_and_unchanged(serve, timecode):
    vault = write(serve.root, v3(episodes=[v3_entry("e1")]))
    before = snapshot(vault)
    s = serve()
    status, _, text = create(s, "/catalog/v/episodes/e1", "T", timecode)
    assert status == 400, status
    low = text.lower()
    assert "timecode" in low or "format" in low
    assert snapshot(vault) == before


def test_create_writes_backup_of_pre_annotation_catalog(serve):
    original = v3(episodes=[v3_entry("e1")])
    vault = write(serve.root, original)
    (vault / "catalog.bak").write_text("stale", encoding="utf-8")
    s = serve()
    status, resp, _ = create(s, "/catalog/v/episodes/e1", "First", "10")
    assert_redirect_to(status, resp, "/catalog/v/episodes/e1")
    assert load_bak(vault) == original
    after_first = load(vault)
    status, resp, _ = create(s, "/catalog/v/episodes/e1", "Second", "20")
    assert_redirect_to(status, resp, "/catalog/v/episodes/e1")
    assert load_bak(vault) == after_first


def test_annotations_creation_order_and_unique_ids(serve):
    vault = write(serve.root, v3(episodes=[v3_entry("e1")]))
    s = serve()
    for title, tc in [("Zeta", "300"), ("Alpha", "10"), ("Mid", "1:00"), ("Alpha", "10")]:
        status, resp, _ = create(s, "/catalog/v/episodes/e1", title, tc)
        assert_redirect_to(status, resp, "/catalog/v/episodes/e1")
    anns = find(load(vault), "episodes", "e1")["annotations"]
    assert [a["title"] for a in anns] == ["Zeta", "Alpha", "Mid", "Alpha"]
    assert [a["timecode"] for a in anns] == [300, 10, 60, 10]
    ids = [a["id"] for a in anns]
    assert all(isinstance(i, str) and i for i in ids)
    assert len(set(ids)) == len(ids)


def test_annotations_rendered_on_detail_page(serve):
    write(serve.root, v3(episodes=[v3_entry("e1"), v3_entry("e2")]))
    s = serve()
    create(s, "/catalog/v/episodes/e1", "Chapter Kappa", "42", "Body Lambda")
    create(s, "/catalog/v/episodes/e1", "Chapter Omega", "7")
    text = get_text(s, "/catalog/v/episodes/e1")
    assert "Chapter Kappa" in text and "Body Lambda" in text
    assert "Chapter Omega" in text
    assert text.index("Chapter Kappa") < text.index("Chapter Omega")
    other = get_text(s, "/catalog/v/episodes/e2")
    assert "Chapter Kappa" not in other


def test_annotation_title_html_escaped(serve):
    write(serve.root, v3(episodes=[v3_entry("e1")]))
    s = serve()
    create(s, "/catalog/v/episodes/e1", "<b>Bold & Co</b>", "3", "<script>x</script>")
    text = get_text(s, "/catalog/v/episodes/e1")
    assert "<b>Bold & Co</b>" not in text
    assert "<script>x</script>" not in text
    assert "Bold &amp; Co" in text


def test_preexisting_annotations_rendered_in_stored_order(serve):
    anns = [
        {"id": "n2", "timecode": 500, "title": "Stored Second Title", "body": None},
        {"id": "n1", "timecode": 5, "title": "Stored First Title", "body": "Stored Body"},
    ]
    write(serve.root, v3(streams=[v3_entry("s1", annotations=anns)]))
    s = serve()
    text = get_text(s, "/catalog/v/streams/s1")
    assert "Stored Second Title" in text and "Stored First Title" in text
    assert "Stored Body" in text
    assert text.index("Stored Second Title") < text.index("Stored First Title")


def test_detail_page_with_timecode_query_seeks(serve):
    vault = write(serve.root, v3(episodes=[v3_entry("e1")]))
    (vault / "media").mkdir()
    (vault / "media" / "e1.mp4").write_bytes(b"video")
    s = serve()
    plain = get_text(s, "/catalog/v/episodes/e1")
    assert "/vault/v/media/e1.mp4" in plain
    text = get_text(s, "/catalog/v/episodes/e1?timecode=4321")
    assert "/vault/v/media/e1.mp4" in text
    assert "4321" in text
    assert "4321" not in plain


# ---------------------------------------------------------------- create errors


@pytest.mark.parametrize("missing", ["title", "timecode"])
def test_create_missing_field_400(serve, missing):
    vault = write(serve.root, v3(episodes=[v3_entry("e1")]))
    before = snapshot(vault)
    s = serve()
    payload = {"title": "T", "timecode": "10", "body": "B"}
    del payload[missing]
    status, _, text = send(s, "POST", "/catalog/v/episodes/e1", payload)
    assert status == 400, status
    assert missing in text
    assert snapshot(vault) == before


@pytest.mark.parametrize("method", ["POST", "PATCH", "DELETE"])
def test_malformed_json_400(serve, method):
    vault = write(serve.root, v3(episodes=[v3_entry("e1")]))
    before = snapshot(vault)
    s = serve()
    status, _, _ = send(s, method, "/catalog/v/episodes/e1", b'{"title": "x", ')
    assert status == 400, status
    assert snapshot(vault) == before


# ---------------------------------------------------------------- update


def _seed(s, vault, path, category, id_):
    create(s, path, "First Title", "10", "First Body")
    create(s, path, "Second Title", "20", "Second Body")
    return [a["id"] for a in find(load(vault), category, id_)["annotations"]]


def test_patch_title_only_keeps_body(serve):
    vault = write(serve.root, v3(episodes=[v3_entry("e1")]))
    s = serve()
    ids = _seed(s, vault, "/catalog/v/episodes/e1", "episodes", "e1")
    before = load(vault)
    status, resp, _ = send(s, "PATCH", "/catalog/v/episodes/e1",
                           {"id": ids[1], "title": "Renamed Title"})
    assert_redirect_to(status, resp, "/catalog/v/episodes/e1")
    anns = find(load(vault), "episodes", "e1")["annotations"]
    assert [a["id"] for a in anns] == ids
    assert anns[0] == find(before, "episodes", "e1")["annotations"][0]
    assert anns[1] == {"id": ids[1], "timecode": 20, "title": "Renamed Title",
                       "body": "Second Body"}
    assert load_bak(vault) == before
    text = get_text(s, "/catalog/v/episodes/e1")
    assert "Renamed Title" in text and "Second Title" not in text


def test_patch_body_only_keeps_title(serve):
    vault = write(serve.root, v3(clips=[v3_entry("c1")]))
    s = serve()
    ids = _seed(s, vault, "/catalog/v/clips/c1", "clips", "c1")
    status, resp, _ = send(s, "PATCH", "/catalog/v/clips/c1",
                           {"id": ids[0], "body": "Replaced Body"})
    assert_redirect_to(status, resp, "/catalog/v/clips/c1")
    anns = find(load(vault), "clips", "c1")["annotations"]
    assert anns[0] == {"id": ids[0], "timecode": 10, "title": "First Title",
                       "body": "Replaced Body"}
    assert anns[1]["body"] == "Second Body"
    text = get_text(s, "/catalog/v/clips/c1")
    assert "Replaced Body" in text and "First Body" not in text


def test_patch_title_and_body(serve):
    vault = write(serve.root, v3(streams=[v3_entry("s1")]))
    s = serve()
    ids = _seed(s, vault, "/catalog/v/streams/s1", "streams", "s1")
    status, resp, _ = send(s, "PATCH", "/catalog/v/streams/s1",
                           {"id": ids[0], "title": "New T", "body": "New B"})
    assert_redirect_to(status, resp, "/catalog/v/streams/s1")
    a = find(load(vault), "streams", "s1")["annotations"][0]
    assert (a["id"], a["timecode"], a["title"], a["body"]) == (ids[0], 10, "New T", "New B")


def test_patch_missing_id_400(serve):
    vault = write(serve.root, v3(episodes=[v3_entry("e1")]))
    s = serve()
    _seed(s, vault, "/catalog/v/episodes/e1", "episodes", "e1")
    before = snapshot(vault)
    status, _, text = send(s, "PATCH", "/catalog/v/episodes/e1", {"title": "X"})
    assert status == 400, status
    assert "id" in text
    assert snapshot(vault) == before


def test_patch_unknown_id_404(serve):
    vault = write(serve.root, v3(episodes=[v3_entry("e1")]))
    s = serve()
    _seed(s, vault, "/catalog/v/episodes/e1", "episodes", "e1")
    before = snapshot(vault)
    status, _, _ = send(s, "PATCH", "/catalog/v/episodes/e1",
                        {"id": "no-such-annotation", "title": "X"})
    assert status == 404, status
    assert snapshot(vault) == before


def test_patch_id_from_other_entry_404(serve):
    vault = write(serve.root, v3(episodes=[v3_entry("e1"), v3_entry("e2")]))
    s = serve()
    ids = _seed(s, vault, "/catalog/v/episodes/e1", "episodes", "e1")
    before = snapshot(vault)
    status, _, _ = send(s, "PATCH", "/catalog/v/episodes/e2", {"id": ids[0], "title": "X"})
    assert status == 404, status
    assert snapshot(vault) == before


# ---------------------------------------------------------------- delete


def test_delete_annotation(serve):
    vault = write(serve.root, v3(episodes=[v3_entry("e1")]))
    s = serve()
    ids = _seed(s, vault, "/catalog/v/episodes/e1", "episodes", "e1")
    before = load(vault)
    status, resp, _ = send(s, "DELETE", "/catalog/v/episodes/e1", {"id": ids[0]})
    assert_redirect_to(status, resp, "/catalog/v/episodes/e1")
    anns = find(load(vault), "episodes", "e1")["annotations"]
    assert anns == [find(before, "episodes", "e1")["annotations"][1]]
    assert load_bak(vault) == before
    text = get_text(s, "/catalog/v/episodes/e1")
    assert "First Title" not in text and "Second Title" in text


def test_delete_missing_id_400(serve):
    vault = write(serve.root, v3(episodes=[v3_entry("e1")]))
    s = serve()
    _seed(s, vault, "/catalog/v/episodes/e1", "episodes", "e1")
    before = snapshot(vault)
    status, _, text = send(s, "DELETE", "/catalog/v/episodes/e1", {})
    assert status == 400, status
    assert "id" in text
    assert snapshot(vault) == before


def test_delete_unknown_id_404(serve):
    vault = write(serve.root, v3(episodes=[v3_entry("e1")]))
    s = serve()
    _seed(s, vault, "/catalog/v/episodes/e1", "episodes", "e1")
    before = snapshot(vault)
    status, _, _ = send(s, "DELETE", "/catalog/v/episodes/e1", {"id": "ghost"})
    assert status == 404, status
    assert snapshot(vault) == before


def test_delete_twice_second_404(serve):
    vault = write(serve.root, v3(episodes=[v3_entry("e1")]))
    s = serve()
    ids = _seed(s, vault, "/catalog/v/episodes/e1", "episodes", "e1")
    status, resp, _ = send(s, "DELETE", "/catalog/v/episodes/e1", {"id": ids[1]})
    assert_redirect_to(status, resp, "/catalog/v/episodes/e1")
    status, _, _ = send(s, "DELETE", "/catalog/v/episodes/e1", {"id": ids[1]})
    assert status == 404, status


# ---------------------------------------------------------------- auto-migration v2


def test_v2_annotation_auto_migrates(serve):
    original = v2(episodes=[v2_entry("e1")], streams=[v2_entry("s1")],
                  clips=[v2_entry("c1"), v2_entry("c2")])
    vault = write(serve.root, original)
    s = serve()
    status, resp, _ = create(s, "/catalog/v/clips/c2", "Migrated Note", "1:00", "B")
    u = assert_redirect_to(status, resp, "/catalog/v/clips/c2")
    assert urllib.parse.parse_qs(u.query) == {"timecode": ["60"]}
    cat = load(vault)
    assert cat["version"] == 3
    assert cat["source"] == SRC
    assert load_bak(vault) == original
    stamps = set()
    for c in ("episodes", "streams", "clips"):
        assert [e["id"] for e in cat[c]] == [e["id"] for e in original[c]]
        for orig in original[c]:
            m = find(cat, c, orig["id"])
            for f, v in orig.items():
                assert m[f] == v, (c, orig["id"], f)
            assert len(m["removed"]) == 1
            (k,) = m["removed"]
            assert TS_RE.match(k) and m["removed"][k] is False
            stamps.add(k)
            if orig["id"] != "c2":
                assert m["annotations"] == []
    assert len(stamps) == 1
    (a,) = find(cat, "clips", "c2")["annotations"]
    assert (a["timecode"], a["title"], a["body"]) == (60, "Migrated Note", "B")
    assert "Migrated Note" in get_text(s, "/catalog/v/clips/c2")


def test_v2_auto_migrated_then_patch_and_delete(serve):
    vault = write(serve.root, v2(streams=[v2_entry("s1")]))
    s = serve()
    create(s, "/catalog/v/streams/s1", "One", "1")
    create(s, "/catalog/v/streams/s1", "Two", "2")
    migrated = load(vault)
    ids = [a["id"] for a in find(migrated, "streams", "s1")["annotations"]]
    assert len(ids) == 2
    status, resp, _ = send(s, "PATCH", "/catalog/v/streams/s1", {"id": ids[0], "title": "Uno"})
    assert_redirect_to(status, resp, "/catalog/v/streams/s1")
    status, resp, _ = send(s, "DELETE", "/catalog/v/streams/s1", {"id": ids[1]})
    assert_redirect_to(status, resp, "/catalog/v/streams/s1")
    anns = find(load(vault), "streams", "s1")["annotations"]
    assert [(a["id"], a["title"]) for a in anns] == [(ids[0], "Uno")]


# ---------------------------------------------------------------- auto-migration v1


def test_v1_annotation_auto_migrates_to_episodes(serve):
    a = v1_entry("a", title={"999999999": "Old A", "1000000000": "New A"})
    b = v1_entry("b")
    original = v1([a, b])
    vault = write(serve.root, original)
    s = serve()
    status, resp, _ = create(s, "/catalog/v/entries/a", "V1 Note", "1:01:30", "V1 Body")
    u = assert_redirect_to(status, resp, "/catalog/v/episodes/a")
    assert urllib.parse.parse_qs(u.query) == {"timecode": ["3690"]}
    cat = load(vault)
    assert cat["version"] == 3
    assert cat["source"] == "https://media.example.com/channel/chan"
    assert "source_id" not in cat and "entries" not in cat
    assert [e["id"] for e in cat["episodes"]] == ["a", "b"]
    assert cat["streams"] == [] and cat["clips"] == []
    ma = find(cat, "episodes", "a")
    assert ma["title"] == {"2001-09-09T01:46:39": "Old A", "2001-09-09T01:46:40": "New A"}
    for f in ("description", "views", "likes", "preview"):
        assert ma[f] == {iso(k): v for k, v in a[f].items()}, f
    for f in ("published", "width", "height"):
        assert ma[f] == a[f]
    mb = find(cat, "episodes", "b")
    assert mb["annotations"] == []
    assert ma["removed"].keys() == mb["removed"].keys()
    (k,) = ma["removed"]
    assert TS_RE.match(k) and ma["removed"][k] is False and mb["removed"][k] is False
    (ann,) = ma["annotations"]
    assert (ann["timecode"], ann["title"], ann["body"]) == (3690, "V1 Note", "V1 Body")
    assert load_bak(vault) == original


def test_v1_auto_migrated_vault_routes_as_v3(serve):
    write(serve.root, v1([v1_entry("a")]))
    s = serve()
    status, resp, _ = create(s, "/catalog/v/entries/a", "Routed Note", "5")
    assert_redirect_to(status, resp, "/catalog/v/episodes/a")
    text = get_text(s, "/catalog/v/episodes/a")
    assert "Routed Note" in text
    for c in ("episodes", "streams", "clips"):
        status, _, body = s.get("/catalog/v/%s" % c)
        assert status == 200, (c, status)
        no_traceback(body)
    status, resp, body = s.get("/catalog/v/entries/a")
    no_traceback(body)
    assert status != 200
    if status in (301, 302, 303, 307, 308):
        assert "/entries" not in loc(resp).path
    else:
        assert status == 404, status
    status, resp, body = s.get("/catalog/v/entries")
    no_traceback(body)
    if status in (301, 302, 303, 307, 308):
        assert "/entries" not in loc(resp).path
    else:
        assert status == 404, status


def test_v1_auto_migrated_then_patch_and_delete_via_episodes(serve):
    vault = write(serve.root, v1([v1_entry("a")]))
    s = serve()
    create(s, "/catalog/v/entries/a", "Keep Me", "1")
    status, resp, _ = create(s, "/catalog/v/episodes/a", "Drop Me", "2")
    assert_redirect_to(status, resp, "/catalog/v/episodes/a")
    ids = [x["id"] for x in find(load(vault), "episodes", "a")["annotations"]]
    assert len(ids) == 2
    before = load(vault)
    status, resp, _ = send(s, "PATCH", "/catalog/v/episodes/a", {"id": ids[0], "body": "Kept"})
    assert_redirect_to(status, resp, "/catalog/v/episodes/a")
    assert load_bak(vault) == before
    status, resp, _ = send(s, "DELETE", "/catalog/v/episodes/a", {"id": ids[1]})
    assert_redirect_to(status, resp, "/catalog/v/episodes/a")
    anns = find(load(vault), "episodes", "a")["annotations"]
    assert [(x["id"], x["title"], x["body"]) for x in anns] == [(ids[0], "Keep Me", "Kept")]


# ---------------------------------------------------------------- auto-migration failure


@pytest.mark.parametrize("version", [1, 2])
def test_auto_migration_failure_500_and_unchanged(serve, version):
    if version == 1:
        cat, path = v1([v1_entry("a")]), "/catalog/v/entries/a"
    else:
        cat, path = v2(episodes=[v2_entry("a")]), "/catalog/v/episodes/a"
    vault = write(serve.root, cat)
    blocker = vault / "catalog.bak"
    blocker.mkdir()
    (blocker / "keep.txt").write_text("x", encoding="utf-8")
    before = (vault / "catalog.json").read_bytes()
    s = serve()
    status, resp, text = create(s, path, "Fails", "10")
    assert status == 500, status
    assert text.strip() != ""
    assert (vault / "catalog.json").read_bytes() == before
    assert blocker.is_dir()
