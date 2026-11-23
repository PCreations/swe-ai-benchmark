"""Acceptance tests for entry annotations (POST/PATCH/DELETE on detail pages)
and annotation-triggered auto-migration of v1/v2 vaults to v3."""

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

from test_serve import (  # noqa: F401  (serve is a fixture)
    REQUEST_TIMEOUT,
    Client,
    assert_no_traceback,
    get,
    serve,
    write_vault,
)

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")

# v1 epoch keys
E1 = "1600000000"  # 2020-09-13T12:26:40
E2 = "1700000000"  # 2023-11-14T22:13:20
# v2/v3 keys
K1 = "2020-01-01T00:00:00"
K2 = "2021-06-01T12:00:00"


# ---------------------------------------------------------------- vault data


def v1_entry(id, title):
    return {
        "id": id,
        "published": "2019-05-17T09:00:00",
        "width": 1280,
        "height": 720,
        "title": {E1: f"Old {title}", E2: title},
        "description": {E1: f"Desc {title}"},
        "views": {E1: 5, E2: 50},
        "likes": {E1: 1},
        "preview": {E1: "p"},
    }


def v1_data():
    return {
        "version": 1,
        "source_id": "chan42",
        "entries": [v1_entry("vid-one", "Uno Title"), v1_entry("vid-two", "Dos Title")],
    }


def v2_entry(id, title):
    return {
        "id": id,
        "published": "2020-02-02T10:00:00",
        "width": 1920,
        "height": 1080,
        "title": {K1: f"Old {title}", K2: title},
        "description": {K1: f"Desc {title}"},
        "views": {K1: 100, K2: 200},
        "likes": {K1: 10},
        "preview": {K1: "p"},
    }


def v2_data():
    return {
        "version": 2,
        "source": "https://example.org/feed.json",
        "episodes": [v2_entry("ep-two", "Twoep")],
        "streams": [v2_entry("st-two", "Twostream")],
        "clips": [v2_entry("cl-two", "Twoclip")],
    }


def v3_entry(id, title, annotations=None):
    e = v2_entry(id, title)
    e["removed"] = {K1: False}
    e["annotations"] = list(annotations or [])
    return e


def v3_data():
    return {
        "version": 3,
        "source": "https://feeds.example.net/show",
        "episodes": [v3_entry("ep-a", "Able"), v3_entry("ep-b", "Baker")],
        "streams": [v3_entry("st-x", "Xray")],
        "clips": [v3_entry("cl-y", "Yankee")],
    }


# ---------------------------------------------------------------- helpers


def send(srv, method, path, payload=None, raw=None):
    """Send a JSON request without following redirects."""
    if raw is not None:
        data = raw
    else:
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(srv.base + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    try:
        with Client().raw.open(req, timeout=REQUEST_TIMEOUT) as resp:
            return resp.status, resp.headers, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace") if exc.fp else ""
        return exc.code, exc.headers, body


def catalog(workdir, name="vlt"):
    return json.loads((Path(workdir) / name / "catalog.json").read_text(encoding="utf-8"))


def raw_catalog(workdir, name="vlt"):
    return (Path(workdir) / name / "catalog.json").read_bytes()


def raw_backup(workdir, name="vlt"):
    return (Path(workdir) / name / "catalog.bak").read_bytes()


def entry(cat, category, id):
    for e in cat[category]:
        if e["id"] == id:
            return e
    raise AssertionError(f"{id} not in {category}")


def assert_redirect_to(status, headers, path):
    assert 300 <= status < 400, status
    loc = headers.get("Location")
    assert loc, "redirect without Location"
    parsed = urllib.parse.urlparse(loc)
    assert parsed.path == path, loc
    return urllib.parse.parse_qs(parsed.query)


def create(srv, path, title="Note", timecode="90", body=None, with_body=False):
    payload = {"title": title, "timecode": timecode}
    if with_body or body is not None:
        payload["body"] = body
    return send(srv, "POST", path, payload)


V3_PATH = "/catalog/vlt/episodes/ep-a"


# ---------------------------------------------------------------- create (v3)


@pytest.mark.parametrize(
    "timecode,seconds",
    [("90", 90), ("1:30", 90), ("1:01:30", 3690), ("90:00", 5400),
     ("01:05", 65), ("00:00:07", 7), ("0", 0)],
)
def test_create_parses_timecode_and_redirects_with_seconds(workdir, serve, timecode, seconds):
    write_vault(workdir, "vlt", v3_data())
    srv = serve()
    status, headers, body = create(srv, V3_PATH, title="Intro", timecode=timecode)
    assert_no_traceback(body)
    query = assert_redirect_to(status, headers, V3_PATH)
    assert query.get("timecode") == [str(seconds)]
    anns = entry(catalog(workdir), "episodes", "ep-a")["annotations"]
    assert len(anns) == 1
    assert anns[0]["timecode"] == seconds
    assert isinstance(anns[0]["timecode"], int) and not isinstance(anns[0]["timecode"], bool)


def test_create_stores_fields_and_body_defaults_to_null(workdir, serve):
    write_vault(workdir, "vlt", v3_data())
    srv = serve()
    status, headers, _ = create(srv, V3_PATH, title="No body", timecode="5")
    assert 300 <= status < 400
    status, headers, _ = create(srv, V3_PATH, title="With body", timecode="1:00",
                                body="Some details")
    assert 300 <= status < 400
    cat = catalog(workdir)
    assert cat["version"] == 3
    anns = entry(cat, "episodes", "ep-a")["annotations"]
    assert isinstance(anns, list) and len(anns) == 2
    a, b = anns
    assert a["title"] == "No body" and a["timecode"] == 5 and a["body"] is None
    assert "body" in a
    assert b["title"] == "With body" and b["timecode"] == 60 and b["body"] == "Some details"
    for ann in anns:
        assert isinstance(ann["id"], str) and ann["id"]
    assert a["id"] != b["id"]
    # other entries untouched
    assert entry(cat, "episodes", "ep-b")["annotations"] == []
    assert entry(cat, "streams", "st-x")["annotations"] == []


def test_create_preserves_creation_order_and_unique_ids(workdir, serve):
    write_vault(workdir, "vlt", v3_data())
    srv = serve()
    # later timecode first: order must be creation order, not timecode order
    for title, tc in [("Third-ish", "300"), ("First-ish", "10"), ("Dup", "10"), ("Dup", "10")]:
        status, _, _ = create(srv, V3_PATH, title=title, timecode=tc)
        assert 300 <= status < 400
    anns = entry(catalog(workdir), "episodes", "ep-a")["annotations"]
    assert [a["title"] for a in anns] == ["Third-ish", "First-ish", "Dup", "Dup"]
    assert [a["timecode"] for a in anns] == [300, 10, 10, 10]
    ids = [a["id"] for a in anns]
    assert len(set(ids)) == 4


def test_create_targets_entry_in_requested_category(workdir, serve):
    write_vault(workdir, "vlt", v3_data())
    srv = serve()
    status, headers, _ = create(srv, "/catalog/vlt/streams/st-x", title="Stream note",
                                timecode="2")
    query = assert_redirect_to(status, headers, "/catalog/vlt/streams/st-x")
    assert query.get("timecode") == ["2"]
    cat = catalog(workdir)
    assert [a["title"] for a in entry(cat, "streams", "st-x")["annotations"]] == ["Stream note"]
    assert entry(cat, "episodes", "ep-a")["annotations"] == []


def test_created_annotations_rendered_on_detail_page_in_order(workdir, serve):
    write_vault(workdir, "vlt", v3_data())
    srv = serve()
    create(srv, V3_PATH, title="Zeta Marker", timecode="200", body="Zeta body text")
    create(srv, V3_PATH, title="Alpha Marker", timecode="20")
    status, _, body, _ = get(srv, V3_PATH)
    assert status == 200
    assert "Zeta Marker" in body and "Alpha Marker" in body
    assert "Zeta body text" in body
    assert body.index("Zeta Marker") < body.index("Alpha Marker")
    # other entry does not show them
    status, _, body, _ = get(srv, "/catalog/vlt/episodes/ep-b")
    assert status == 200
    assert "Zeta Marker" not in body


def test_detail_page_with_timecode_query_still_renders(workdir, serve):
    write_vault(workdir, "vlt", v3_data())
    srv = serve()
    status, headers, _ = create(srv, V3_PATH, title="Seek here", timecode="1:30")
    loc = headers.get("Location")
    status, _, body, _ = Client().request(urllib.parse.urljoin(srv.base + V3_PATH, loc))
    assert status == 200
    assert "Seek here" in body
    assert "90" in body
    assert_no_traceback(body)


def test_create_writes_backup_of_previous_catalog(workdir, serve):
    write_vault(workdir, "vlt", v3_data())
    original = raw_catalog(workdir)
    srv = serve()
    status, _, _ = create(srv, V3_PATH, title="One", timecode="1")
    assert 300 <= status < 400
    assert raw_backup(workdir) == original
    after_first = raw_catalog(workdir)
    status, _, _ = create(srv, V3_PATH, title="Two", timecode="2")
    assert 300 <= status < 400
    assert raw_backup(workdir) == after_first


# ---------------------------------------------------------------- update / delete (v3)


def seeded_v3():
    data = v3_data()
    data["episodes"][0]["annotations"] = [
        {"id": "n1", "timecode": 10, "title": "First note", "body": "First body"},
        {"id": "n2", "timecode": 20, "title": "Second note", "body": None},
        {"id": "n3", "timecode": 30, "title": "Third note", "body": "Third body"},
    ]
    return data


def test_patch_title_only_keeps_body(workdir, serve):
    write_vault(workdir, "vlt", seeded_v3())
    original = raw_catalog(workdir)
    srv = serve()
    status, headers, body = send(srv, "PATCH", V3_PATH, {"id": "n1", "title": "Renamed"})
    assert_no_traceback(body)
    assert_redirect_to(status, headers, V3_PATH)
    anns = entry(catalog(workdir), "episodes", "ep-a")["annotations"]
    assert [a["id"] for a in anns] == ["n1", "n2", "n3"]
    assert anns[0] == {"id": "n1", "timecode": 10, "title": "Renamed", "body": "First body"}
    assert anns[1] == {"id": "n2", "timecode": 20, "title": "Second note", "body": None}
    assert raw_backup(workdir) == original


def test_patch_body_only_keeps_title(workdir, serve):
    write_vault(workdir, "vlt", seeded_v3())
    srv = serve()
    status, headers, _ = send(srv, "PATCH", V3_PATH, {"id": "n2", "body": "New body"})
    assert_redirect_to(status, headers, V3_PATH)
    anns = entry(catalog(workdir), "episodes", "ep-a")["annotations"]
    assert anns[1] == {"id": "n2", "timecode": 20, "title": "Second note", "body": "New body"}


def test_patch_title_and_body_rendered(workdir, serve):
    write_vault(workdir, "vlt", seeded_v3())
    srv = serve()
    status, headers, _ = send(srv, "PATCH", V3_PATH,
                              {"id": "n3", "title": "Updated Third", "body": "Updated Body"})
    assert_redirect_to(status, headers, V3_PATH)
    anns = entry(catalog(workdir), "episodes", "ep-a")["annotations"]
    assert anns[2] == {"id": "n3", "timecode": 30, "title": "Updated Third",
                       "body": "Updated Body"}
    status, _, body, _ = get(srv, V3_PATH)
    assert status == 200
    assert "Updated Third" in body and "Updated Body" in body
    assert "Third note" not in body


def test_delete_removes_annotation(workdir, serve):
    write_vault(workdir, "vlt", seeded_v3())
    original = raw_catalog(workdir)
    srv = serve()
    status, headers, body = send(srv, "DELETE", V3_PATH, {"id": "n2"})
    assert_no_traceback(body)
    assert_redirect_to(status, headers, V3_PATH)
    anns = entry(catalog(workdir), "episodes", "ep-a")["annotations"]
    assert [a["id"] for a in anns] == ["n1", "n3"]
    assert raw_backup(workdir) == original
    status, _, body, _ = get(srv, V3_PATH)
    assert status == 200
    assert "Second note" not in body
    assert "First note" in body and "Third note" in body


def test_create_update_delete_roundtrip(workdir, serve):
    write_vault(workdir, "vlt", v3_data())
    srv = serve()
    create(srv, V3_PATH, title="Roundtrip Note", timecode="42")
    (ann,) = entry(catalog(workdir), "episodes", "ep-a")["annotations"]
    status, headers, _ = send(srv, "PATCH", V3_PATH, {"id": ann["id"], "body": "Added text"})
    assert_redirect_to(status, headers, V3_PATH)
    (ann2,) = entry(catalog(workdir), "episodes", "ep-a")["annotations"]
    assert ann2 == {"id": ann["id"], "timecode": 42, "title": "Roundtrip Note",
                    "body": "Added text"}
    status, headers, _ = send(srv, "DELETE", V3_PATH, {"id": ann["id"]})
    assert_redirect_to(status, headers, V3_PATH)
    assert entry(catalog(workdir), "episodes", "ep-a")["annotations"] == []
    status, _, body, _ = get(srv, V3_PATH)
    assert status == 200
    assert "Roundtrip Note" not in body


# ---------------------------------------------------------------- errors


def _assert_error(status, body, code, mentions=None):
    assert status == code, (status, body)
    assert_no_traceback(body)
    if mentions is not None:
        assert mentions in body.lower(), body


@pytest.mark.parametrize(
    "payload,field",
    [({"timecode": "10"}, "title"), ({"title": "x"}, "timecode"),
     ({"body": "only body"}, None)],
    ids=["no-title", "no-timecode", "neither"],
)
def test_create_missing_required_field(workdir, serve, payload, field):
    write_vault(workdir, "vlt", v3_data())
    original = raw_catalog(workdir)
    srv = serve()
    status, _, body = send(srv, "POST", V3_PATH, payload)
    _assert_error(status, body, 400, field)
    assert raw_catalog(workdir) == original


@pytest.mark.parametrize("timecode", ["abc", "1:2:3:4", "-5", "1.5", "", "1:", ":30",
                                      "1::30", " ", "1:-1"])
def test_create_invalid_timecode(workdir, serve, timecode):
    write_vault(workdir, "vlt", v3_data())
    original = raw_catalog(workdir)
    srv = serve()
    status, _, body = create(srv, V3_PATH, title="Bad", timecode=timecode)
    _assert_error(status, body, 400)
    assert raw_catalog(workdir) == original


@pytest.mark.parametrize("method", ["PATCH", "DELETE"])
def test_update_delete_missing_id(workdir, serve, method):
    write_vault(workdir, "vlt", seeded_v3())
    original = raw_catalog(workdir)
    srv = serve()
    payload = {"title": "x"} if method == "PATCH" else {}
    status, _, body = send(srv, method, V3_PATH, payload)
    _assert_error(status, body, 400, "id")
    assert raw_catalog(workdir) == original


@pytest.mark.parametrize("method", ["PATCH", "DELETE"])
def test_update_delete_unknown_id(workdir, serve, method):
    write_vault(workdir, "vlt", seeded_v3())
    original = raw_catalog(workdir)
    srv = serve()
    status, _, body = send(srv, method, V3_PATH, {"id": "nope", "title": "x"})
    _assert_error(status, body, 404)
    assert raw_catalog(workdir) == original


def test_annotation_id_scoped_to_entry(workdir, serve):
    write_vault(workdir, "vlt", seeded_v3())
    original = raw_catalog(workdir)
    srv = serve()
    status, _, body = send(srv, "DELETE", "/catalog/vlt/episodes/ep-b", {"id": "n1"})
    _assert_error(status, body, 404)
    assert raw_catalog(workdir) == original


@pytest.mark.parametrize("method", ["POST", "PATCH", "DELETE"])
def test_malformed_json_body(workdir, serve, method):
    write_vault(workdir, "vlt", seeded_v3())
    original = raw_catalog(workdir)
    srv = serve()
    status, _, body = send(srv, method, V3_PATH, raw=b'{"title": "x", "timecode": ')
    _assert_error(status, body, 400)
    assert raw_catalog(workdir) == original


# ---------------------------------------------------------------- auto-migration v1


def test_v1_annotation_auto_migrates_and_redirects_to_episodes(workdir, serve):
    write_vault(workdir, "vlt", v1_data())
    original = raw_catalog(workdir)
    srv = serve()
    status, headers, body = create(srv, "/catalog/vlt/entries/vid-one",
                                   title="Legacy note", timecode="1:30", body="legacy body")
    assert_no_traceback(body)
    query = assert_redirect_to(status, headers, "/catalog/vlt/episodes/vid-one")
    assert query.get("timecode") == ["90"]
    assert raw_backup(workdir) == original
    cat = catalog(workdir)
    assert cat["version"] == 3
    assert cat["source"] == "https://media.example.com/channel/chan42"
    assert "source_id" not in cat and "entries" not in cat
    assert sorted(e["id"] for e in cat["episodes"]) == ["vid-one", "vid-two"]
    assert cat["streams"] == [] and cat["clips"] == []
    one = entry(cat, "episodes", "vid-one")
    assert one["views"] == {"2020-09-13T12:26:40": 5, "2023-11-14T22:13:20": 50}
    assert one["title"] == {"2020-09-13T12:26:40": "Old Uno Title",
                            "2023-11-14T22:13:20": "Uno Title"}
    (ann,) = one["annotations"]
    assert ann["title"] == "Legacy note" and ann["timecode"] == 90
    assert ann["body"] == "legacy body" and isinstance(ann["id"], str)
    assert entry(cat, "episodes", "vid-two")["annotations"] == []
    keys = set()
    for e in cat["episodes"]:
        assert len(e["removed"]) == 1
        (k, v), = e["removed"].items()
        assert TS_RE.match(k) and v is False
        keys.add(k)
    assert len(keys) == 1


def test_v1_after_auto_migration_routes_are_v3(workdir, serve):
    write_vault(workdir, "vlt", v1_data())
    srv = serve()
    status, _, _ = create(srv, "/catalog/vlt/entries/vid-one", title="Visible Legacy Note",
                          timecode="5")
    assert 300 <= status < 400
    status, _, body, _ = get(srv, "/catalog/vlt/episodes/vid-one")
    assert status == 200
    assert "Visible Legacy Note" in body
    assert "Uno Title" in body
    # default category is now episodes
    status, headers, _, _ = get(srv, "/catalog/vlt")
    assert 300 <= status < 400
    assert urllib.parse.urlparse(headers["Location"]).path == "/catalog/vlt/episodes"
    # retired entries route: 404 or redirect away from it
    status, headers, body, _ = get(srv, "/catalog/vlt/entries/vid-one")
    assert_no_traceback(body)
    if status != 404:
        assert 300 <= status < 400, status
        path = urllib.parse.urlparse(headers["Location"]).path
        assert not path.startswith("/catalog/vlt/entries")
    # subsequent mutations use episodes
    (ann,) = entry(catalog(workdir), "episodes", "vid-one")["annotations"]
    status, headers, _ = send(srv, "PATCH", "/catalog/vlt/episodes/vid-one",
                              {"id": ann["id"], "title": "Patched Legacy"})
    assert_redirect_to(status, headers, "/catalog/vlt/episodes/vid-one")
    status, headers, _ = create(srv, "/catalog/vlt/episodes/vid-one", title="Second legacy",
                                timecode="6")
    assert_redirect_to(status, headers, "/catalog/vlt/episodes/vid-one")
    anns = entry(catalog(workdir), "episodes", "vid-one")["annotations"]
    assert [a["title"] for a in anns] == ["Patched Legacy", "Second legacy"]
    status, headers, _ = send(srv, "DELETE", "/catalog/vlt/episodes/vid-one", {"id": ann["id"]})
    assert_redirect_to(status, headers, "/catalog/vlt/episodes/vid-one")
    anns = entry(catalog(workdir), "episodes", "vid-one")["annotations"]
    assert [a["title"] for a in anns] == ["Second legacy"]


def test_v1_migration_failure_returns_500_and_keeps_catalog(workdir, serve):
    data = v1_data()
    data["entries"][1]["views"] = {"not-an-epoch": 3}
    write_vault(workdir, "vlt", data)
    original = raw_catalog(workdir)
    srv = serve()
    status, _, body = create(srv, "/catalog/vlt/entries/vid-one", title="Fails", timecode="5")
    assert status == 500, (status, body)
    assert_no_traceback(body)
    assert body.strip()
    assert raw_catalog(workdir) == original


# ---------------------------------------------------------------- auto-migration v2


def test_v2_annotation_auto_migrates(workdir, serve):
    write_vault(workdir, "vlt", v2_data())
    original = raw_catalog(workdir)
    srv = serve()
    status, headers, body = create(srv, "/catalog/vlt/clips/cl-two", title="Clip note",
                                   timecode="01:01:01")
    assert_no_traceback(body)
    query = assert_redirect_to(status, headers, "/catalog/vlt/clips/cl-two")
    assert query.get("timecode") == ["3661"]
    assert raw_backup(workdir) == original
    cat = catalog(workdir)
    assert cat["version"] == 3
    assert cat["source"] == "https://example.org/feed.json"
    keys = set()
    for category, id in [("episodes", "ep-two"), ("streams", "st-two"), ("clips", "cl-two")]:
        e = entry(cat, category, id)
        assert e["views"] == {K1: 100, K2: 200}
        (k, v), = e["removed"].items()
        assert TS_RE.match(k) and v is False
        keys.add(k)
        if id == "cl-two":
            (ann,) = e["annotations"]
            assert ann["title"] == "Clip note" and ann["timecode"] == 3661
            assert ann["body"] is None
        else:
            assert e["annotations"] == []
    assert len(keys) == 1
    status, _, body, _ = get(srv, "/catalog/vlt/clips/cl-two")
    assert status == 200
    assert "Clip note" in body


def test_v2_invalid_request_reports_error_without_traceback(workdir, serve):
    write_vault(workdir, "vlt", v2_data())
    srv = serve()
    status, _, body = create(srv, "/catalog/vlt/episodes/ep-two", title="Bad", timecode="x:y")
    _assert_error(status, body, 400)
    assert catalog(workdir)["episodes"][0].get("annotations", []) == []
