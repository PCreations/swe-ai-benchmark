"""Acceptance tests for entry annotations (POST/PATCH/DELETE on detail pages) and
automatic v1/v2 -> v3 migration triggered by annotation writes."""

import html as htmllib
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pytest

from test_serve import REQ_TIMEOUT, URL, Server, V1, V2, V3, no_traceback, write_vault

REDIRECTS = (301, 302, 303, 307, 308)


@pytest.fixture
def serve(tmp_path):
    servers = []

    def start(*extra_args, **kw):
        s = Server(tmp_path, extra_args, **kw)
        servers.append(s)
        return s

    yield start
    for s in servers:
        s.close()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


class Resp:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers
        self.body = body
        self.text = body.decode("utf-8", "replace")

    @property
    def location(self):
        loc = self.headers.get("Location")
        assert loc, "redirect without Location header"
        sp = urllib.parse.urlsplit(loc)
        return urllib.parse.unquote(sp.path), urllib.parse.parse_qs(sp.query)


def call(server, path, method="GET", payload=None, raw=None):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    data = None
    if raw is not None:
        data = raw if isinstance(raw, bytes) else raw.encode("utf-8")
    elif payload is not None:
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(server.base + path, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with opener.open(req, timeout=REQ_TIMEOUT) as r:
            return Resp(r.status, r.headers, r.read())
    except urllib.error.HTTPError as e:
        body = e.read() if e.fp is not None else b""
        return Resp(e.code, e.headers, body)


def catalog(base):
    return json.loads((Path(base) / "v" / "catalog.json").read_text(encoding="utf-8"))


def cat_bytes(base):
    return (Path(base) / "v" / "catalog.json").read_bytes()


def bak(base):
    return json.loads((Path(base) / "v" / "catalog.bak").read_text(encoding="utf-8"))


def entry(cat, category, ident):
    for e in cat[category]:
        if e["id"] == ident:
            return e
    raise AssertionError("entry %s/%s not found" % (category, ident))


def anns(base, category="episodes", ident="ea"):
    return entry(catalog(base), category, ident)["annotations"]


def assert_redirect_to(resp, path, timecode=None):
    assert resp.status in REDIRECTS, (resp.status, resp.text[:300])
    loc_path, query = resp.location
    assert loc_path == path, resp.headers.get("Location")
    if timecode is not None:
        assert query.get("timecode") == [str(timecode)], resp.headers.get("Location")


def assert_error(resp, status):
    assert resp.status == status, (resp.status, resp.text[:300])
    assert "Traceback" not in resp.text
    assert 'File "' not in resp.text


def create(s, title="Intro", timecode="90", body=None, path="/catalog/v/episodes/ea"):
    payload = {"title": title, "timecode": timecode}
    if body is not None:
        payload["body"] = body
    return call(s, path, "POST", payload)


# ---------------------------------------------------------------- create


def test_create_annotation_v3(tmp_path, serve):
    write_vault(tmp_path, V3())
    before = catalog(tmp_path)
    s = serve()
    r = create(s, title="Intro", timecode="90")
    assert_redirect_to(r, "/catalog/v/episodes/ea", 90)
    cat = catalog(tmp_path)
    assert cat["version"] == 3
    a = entry(cat, "episodes", "ea")["annotations"]
    assert len(a) == 1
    assert isinstance(a[0]["id"], str) and a[0]["id"]
    assert a[0]["timecode"] == 90 and type(a[0]["timecode"]) is int
    assert a[0]["title"] == "Intro"
    assert "body" in a[0] and a[0]["body"] is None
    # other entries untouched
    for c in ("episodes", "streams", "clips"):
        for e in before[c]:
            if e["id"] != "ea":
                assert entry(cat, c, e["id"]) == e
    # backup is the pre-annotation catalog
    assert bak(tmp_path) == before


def test_create_annotation_with_body(tmp_path, serve):
    write_vault(tmp_path, V3())
    s = serve()
    r = create(s, title="Chorus", timecode="1:05", body="Great part here")
    assert_redirect_to(r, "/catalog/v/episodes/ea", 65)
    a = anns(tmp_path)
    assert len(a) == 1
    assert a[0]["title"] == "Chorus"
    assert a[0]["body"] == "Great part here"
    assert a[0]["timecode"] == 65


def test_create_annotation_other_category(tmp_path, serve):
    write_vault(tmp_path, V3())
    s = serve()
    r = call(s, "/catalog/v/clips/c1", "POST", {"title": "Clip note", "timecode": "3"})
    assert_redirect_to(r, "/catalog/v/clips/c1", 3)
    a = anns(tmp_path, "clips", "c1")
    assert [x["title"] for x in a] == ["Clip note"]
    assert anns(tmp_path, "episodes", "ea") == []


@pytest.mark.parametrize("tc,seconds", [
    ("90", 90),
    ("1:30", 90),
    ("1:01:30", 3690),
    ("90:00", 5400),
    ("0", 0),
    ("007", 7),
    ("00:01:05", 65),
    ("01:00", 60),
    ("0:99", 99),
    ("2:75:80", 7200 + 75 * 60 + 80),
])
def test_timecode_parsing(tmp_path, serve, tc, seconds):
    write_vault(tmp_path, V3())
    s = serve()
    r = create(s, timecode=tc)
    assert_redirect_to(r, "/catalog/v/episodes/ea", seconds)
    a = anns(tmp_path)
    assert len(a) == 1
    assert a[0]["timecode"] == seconds and type(a[0]["timecode"]) is int


@pytest.mark.parametrize("tc", [
    "abc", "1:2:3:4", "-5", "1.5", "", "1::2", ":30", "1:30:", "1:-3", " ", "1h30", "+5",
])
def test_invalid_timecode(tmp_path, serve, tc):
    write_vault(tmp_path, V3())
    original = cat_bytes(tmp_path)
    s = serve()
    r = create(s, timecode=tc)
    assert_error(r, 400)
    low = r.text.lower()
    assert "timecode" in low or "format" in low, r.text[:300]
    assert cat_bytes(tmp_path) == original


@pytest.mark.parametrize("missing", ["title", "timecode"])
def test_create_missing_field(tmp_path, serve, missing):
    write_vault(tmp_path, V3())
    original = cat_bytes(tmp_path)
    s = serve()
    payload = {"title": "Intro", "timecode": "10", "body": "x"}
    del payload[missing]
    r = call(s, "/catalog/v/episodes/ea", "POST", payload)
    assert_error(r, 400)
    assert missing in r.text
    assert cat_bytes(tmp_path) == original


@pytest.mark.parametrize("method", ["POST", "PATCH", "DELETE"])
def test_malformed_json(tmp_path, serve, method):
    write_vault(tmp_path, V3())
    original = cat_bytes(tmp_path)
    s = serve()
    r = call(s, "/catalog/v/episodes/ea", method, raw=b'{"title": "x", "timecode": ')
    assert_error(r, 400)
    assert cat_bytes(tmp_path) == original


def test_multiple_annotations_creation_order_unique_ids(tmp_path, serve):
    write_vault(tmp_path, V3())
    s = serve()
    for title, tc in (("Late", "5:00"), ("Early", "10"), ("Middle", "1:00")):
        assert create(s, title=title, timecode=tc).status in REDIRECTS
    a = anns(tmp_path)
    assert [x["title"] for x in a] == ["Late", "Early", "Middle"]
    assert [x["timecode"] for x in a] == [300, 10, 60]
    ids = [x["id"] for x in a]
    assert all(isinstance(i, str) and i for i in ids)
    assert len(set(ids)) == 3


def test_detail_page_renders_annotations(tmp_path, serve):
    write_vault(tmp_path, V3())
    s = serve()
    create(s, title="Firstnote Alpha", timecode="10", body="Bodytext Uno")
    create(s, title="Secondnote Beta", timecode="20")
    r = call(s, "/catalog/v/episodes/ea")
    assert r.status == 200
    t = htmllib.unescape(r.text)
    for needle in ("Firstnote Alpha", "Bodytext Uno", "Secondnote Beta"):
        assert needle in t
    assert t.find("Firstnote Alpha") < t.find("Secondnote Beta")
    # still renders the entry itself
    assert "Alpha Ep" in t


def test_detail_page_escapes_annotation_text(tmp_path, serve):
    write_vault(tmp_path, V3())
    s = serve()
    create(s, title="<b>bold&co</b>", timecode="1", body="<script>x()</script>")
    r = call(s, "/catalog/v/episodes/ea")
    assert r.status == 200
    assert "<script>x()</script>" not in r.text
    assert "<b>bold&co</b>" in htmllib.unescape(r.text)


def test_detail_page_accepts_timecode_query(tmp_path, serve):
    write_vault(tmp_path, V3())
    media = tmp_path / "v" / "media"
    media.mkdir()
    (media / "ea.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42")
    s = serve()
    r = call(s, "/catalog/v/episodes/ea?timecode=4321")
    assert r.status == 200
    assert "Alpha Ep" in r.text
    assert "4321" in r.text


def test_create_on_missing_entry_does_not_crash(tmp_path, serve):
    write_vault(tmp_path, V3())
    original = cat_bytes(tmp_path)
    s = serve()
    r = create(s, path="/catalog/v/episodes/nope")
    assert r.status == 404 or r.status in REDIRECTS, r.status
    assert "Traceback" not in r.text
    assert cat_bytes(tmp_path) == original


# ---------------------------------------------------------------- update


def _seed(tmp_path, s):
    create(s, title="One", timecode="10", body="Body one")
    create(s, title="Two", timecode="20", body="Body two")
    return [x["id"] for x in anns(tmp_path)]


def test_patch_title_only(tmp_path, serve):
    write_vault(tmp_path, V3())
    s = serve()
    i1, i2 = _seed(tmp_path, s)
    before = catalog(tmp_path)
    r = call(s, "/catalog/v/episodes/ea", "PATCH", {"id": i1, "title": "One Renamed"})
    assert_redirect_to(r, "/catalog/v/episodes/ea")
    a = anns(tmp_path)
    assert [x["id"] for x in a] == [i1, i2]
    assert a[0] == {"id": i1, "timecode": 10, "title": "One Renamed", "body": "Body one"}
    assert a[1] == {"id": i2, "timecode": 20, "title": "Two", "body": "Body two"}
    assert bak(tmp_path) == before
    t = htmllib.unescape(call(s, "/catalog/v/episodes/ea").text)
    assert "One Renamed" in t


def test_patch_body_only(tmp_path, serve):
    write_vault(tmp_path, V3())
    s = serve()
    i1, i2 = _seed(tmp_path, s)
    r = call(s, "/catalog/v/episodes/ea", "PATCH", {"id": i2, "body": "Rewritten body"})
    assert_redirect_to(r, "/catalog/v/episodes/ea")
    a = anns(tmp_path)
    assert a[0] == {"id": i1, "timecode": 10, "title": "One", "body": "Body one"}
    assert a[1] == {"id": i2, "timecode": 20, "title": "Two", "body": "Rewritten body"}
    t = htmllib.unescape(call(s, "/catalog/v/episodes/ea").text)
    assert "Rewritten body" in t
    assert "Body two" not in t


def test_patch_title_and_body(tmp_path, serve):
    write_vault(tmp_path, V3())
    s = serve()
    i1, _ = _seed(tmp_path, s)
    r = call(s, "/catalog/v/episodes/ea", "PATCH",
             {"id": i1, "title": "New T", "body": "New B"})
    assert_redirect_to(r, "/catalog/v/episodes/ea")
    a = anns(tmp_path)
    assert a[0] == {"id": i1, "timecode": 10, "title": "New T", "body": "New B"}


def test_patch_missing_id(tmp_path, serve):
    write_vault(tmp_path, V3())
    s = serve()
    _seed(tmp_path, s)
    original = cat_bytes(tmp_path)
    r = call(s, "/catalog/v/episodes/ea", "PATCH", {"title": "X"})
    assert_error(r, 400)
    assert "id" in r.text
    assert cat_bytes(tmp_path) == original


def test_patch_unknown_id(tmp_path, serve):
    write_vault(tmp_path, V3())
    s = serve()
    _seed(tmp_path, s)
    original = cat_bytes(tmp_path)
    r = call(s, "/catalog/v/episodes/ea", "PATCH", {"id": "no-such-annotation", "title": "X"})
    assert_error(r, 404)
    assert cat_bytes(tmp_path) == original


def test_patch_id_from_other_entry_is_404(tmp_path, serve):
    write_vault(tmp_path, V3())
    s = serve()
    i1, _ = _seed(tmp_path, s)
    original = cat_bytes(tmp_path)
    r = call(s, "/catalog/v/episodes/eb", "PATCH", {"id": i1, "title": "X"})
    assert_error(r, 404)
    assert cat_bytes(tmp_path) == original


# ---------------------------------------------------------------- delete


def test_delete_annotation(tmp_path, serve):
    write_vault(tmp_path, V3())
    s = serve()
    i1, i2 = _seed(tmp_path, s)
    before = catalog(tmp_path)
    r = call(s, "/catalog/v/episodes/ea", "DELETE", {"id": i1})
    assert_redirect_to(r, "/catalog/v/episodes/ea")
    a = anns(tmp_path)
    assert a == [{"id": i2, "timecode": 20, "title": "Two", "body": "Body two"}]
    assert bak(tmp_path) == before
    t = htmllib.unescape(call(s, "/catalog/v/episodes/ea").text)
    assert "Body one" not in t
    assert "Body two" in t


def test_delete_missing_id(tmp_path, serve):
    write_vault(tmp_path, V3())
    s = serve()
    _seed(tmp_path, s)
    original = cat_bytes(tmp_path)
    r = call(s, "/catalog/v/episodes/ea", "DELETE", {})
    assert_error(r, 400)
    assert "id" in r.text
    assert cat_bytes(tmp_path) == original


def test_delete_unknown_id(tmp_path, serve):
    write_vault(tmp_path, V3())
    s = serve()
    _seed(tmp_path, s)
    original = cat_bytes(tmp_path)
    r = call(s, "/catalog/v/episodes/ea", "DELETE", {"id": "no-such-annotation"})
    assert_error(r, 404)
    assert cat_bytes(tmp_path) == original


def test_delete_twice_second_is_404(tmp_path, serve):
    write_vault(tmp_path, V3())
    s = serve()
    i1, _ = _seed(tmp_path, s)
    assert call(s, "/catalog/v/episodes/ea", "DELETE", {"id": i1}).status in REDIRECTS
    r = call(s, "/catalog/v/episodes/ea", "DELETE", {"id": i1})
    assert_error(r, 404)


def test_ids_unique_after_delete_and_create(tmp_path, serve):
    write_vault(tmp_path, V3())
    s = serve()
    i1, i2 = _seed(tmp_path, s)
    call(s, "/catalog/v/episodes/ea", "DELETE", {"id": i1})
    create(s, title="Three", timecode="30")
    a = anns(tmp_path)
    assert [x["title"] for x in a] == ["Two", "Three"]
    assert len({x["id"] for x in a}) == 2


# ---------------------------------------------------------------- auto-migration


def _is_iso(text):
    s = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        datetime.fromisoformat(s)
    except ValueError:
        return False
    return True


def _epoch_iso(seconds):
    return datetime.fromtimestamp(int(seconds), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def _removed_ts(cat):
    keys = set()
    for c in ("episodes", "streams", "clips"):
        for e in cat[c]:
            assert len(e["removed"]) == 1
            (k, v), = e["removed"].items()
            assert v is False
            assert _is_iso(k), k
            keys.add(k)
    return keys


def test_v2_auto_migrates_on_create(tmp_path, serve):
    orig = V2()
    write_vault(tmp_path, orig)
    original_bytes = cat_bytes(tmp_path)
    s = serve()
    r = call(s, "/catalog/v/streams/stq", "POST", {"title": "Stream note", "timecode": "2:00"})
    assert_redirect_to(r, "/catalog/v/streams/stq", 120)
    cat = catalog(tmp_path)
    assert cat["version"] == 3 and type(cat["version"]) is int
    assert cat["source"] == URL
    for c in ("episodes", "streams", "clips"):
        assert [e["id"] for e in cat[c]] == [e["id"] for e in orig[c]]
        for o in orig[c]:
            e = entry(cat, c, o["id"])
            for f, v in o.items():
                assert e[f] == v, (c, o["id"], f)
            if o["id"] != "stq":
                assert e["annotations"] == []
    assert len(_removed_ts(cat)) == 1
    a = entry(cat, "streams", "stq")["annotations"]
    assert len(a) == 1
    assert a[0]["title"] == "Stream note" and a[0]["timecode"] == 120 and a[0]["body"] is None
    # backup holds the original pre-migration catalog
    assert (tmp_path / "v" / "catalog.bak").read_bytes() == original_bytes
    # viewer now serves the vault as v3 with the annotation visible
    g = call(s, "/catalog/v/streams/stq")
    assert g.status == 200
    assert "Stream note" in htmllib.unescape(g.text)


def test_v1_auto_migrates_on_create(tmp_path, serve):
    orig = V1()
    write_vault(tmp_path, orig)
    original_bytes = cat_bytes(tmp_path)
    s = serve()
    r = call(s, "/catalog/v/entries/vone", "POST",
             {"title": "Legacy note", "timecode": "1:01:30", "body": "from v1"})
    assert_redirect_to(r, "/catalog/v/episodes/vone", 3690)
    cat = catalog(tmp_path)
    assert cat["version"] == 3
    assert cat["source"] == "https://media.example.com/channel/chan42"
    assert "source_id" not in cat
    assert "entries" not in cat
    assert cat["streams"] == [] and cat["clips"] == []
    assert sorted(e["id"] for e in cat["episodes"]) == ["vone", "vtwo"]
    for o in orig["entries"]:
        e = entry(cat, "episodes", o["id"])
        for f in ("id", "published", "width", "height"):
            assert e[f] == o[f]
        for f in ("title", "description", "views", "likes", "preview"):
            assert e[f] == {_epoch_iso(k): v for k, v in o[f].items()}, f
    assert len(_removed_ts(cat)) == 1
    assert entry(cat, "episodes", "vtwo")["annotations"] == []
    a = entry(cat, "episodes", "vone")["annotations"]
    assert len(a) == 1
    assert a[0]["title"] == "Legacy note"
    assert a[0]["timecode"] == 3690
    assert a[0]["body"] == "from v1"
    assert (tmp_path / "v" / "catalog.bak").read_bytes() == original_bytes

    g = call(s, "/catalog/v/episodes/vone")
    assert g.status == 200
    t = htmllib.unescape(g.text)
    assert "Legacy note" in t and "Numeric Winner" in t


def test_v1_entries_route_retired_after_auto_migration(tmp_path, serve):
    write_vault(tmp_path, V1())
    s = serve()
    r = call(s, "/catalog/v/entries/vone", "POST", {"title": "N", "timecode": "5"})
    assert r.status in REDIRECTS
    g = call(s, "/catalog/v/entries/vone")
    assert "Traceback" not in g.text
    if g.status in REDIRECTS:
        path, _ = g.location
        assert not path.startswith("/catalog/v/entries"), path
    else:
        assert g.status == 404, g.status
    lst = call(s, "/catalog/v/episodes")
    assert lst.status == 200


def test_v1_patch_and_delete_after_auto_migration(tmp_path, serve):
    write_vault(tmp_path, V1())
    s = serve()
    call(s, "/catalog/v/entries/vone", "POST", {"title": "First", "timecode": "5"})
    call(s, "/catalog/v/episodes/vone", "POST", {"title": "Second", "timecode": "6"})
    a = anns(tmp_path, "episodes", "vone")
    assert [x["title"] for x in a] == ["First", "Second"]
    i1, i2 = a[0]["id"], a[1]["id"]
    after_migration = catalog(tmp_path)
    r = call(s, "/catalog/v/episodes/vone", "PATCH", {"id": i2, "body": "added"})
    assert_redirect_to(r, "/catalog/v/episodes/vone")
    assert bak(tmp_path) == after_migration
    r = call(s, "/catalog/v/episodes/vone", "DELETE", {"id": i1})
    assert_redirect_to(r, "/catalog/v/episodes/vone")
    a = anns(tmp_path, "episodes", "vone")
    assert a == [{"id": i2, "timecode": 6, "title": "Second", "body": "added"}]
    # migration timestamp unchanged by later annotation writes
    assert entry(catalog(tmp_path), "episodes", "vone")["removed"] == \
        entry(after_migration, "episodes", "vone")["removed"]


def test_invalid_create_on_legacy_vault_does_not_migrate(tmp_path, serve):
    write_vault(tmp_path, V2())
    original = cat_bytes(tmp_path)
    s = serve()
    r = call(s, "/catalog/v/episodes/epa", "POST", {"title": "x", "timecode": "bad"})
    assert_error(r, 400)
    r = call(s, "/catalog/v/episodes/epa", "POST", {"timecode": "5"})
    assert_error(r, 400)
    assert cat_bytes(tmp_path) == original
    assert not (tmp_path / "v" / "catalog.bak").exists()


def test_v2_patch_unknown_id_on_pristine_vault(tmp_path, serve):
    write_vault(tmp_path, V2())
    s = serve()
    r = call(s, "/catalog/v/episodes/epa", "PATCH", {"id": "nope", "title": "x"})
    assert "Traceback" not in r.text
    assert r.status == 404, r.status
    r = call(s, "/catalog/v/episodes/epa", "DELETE", {"id": "nope"})
    assert "Traceback" not in r.text
    assert r.status == 404, r.status
