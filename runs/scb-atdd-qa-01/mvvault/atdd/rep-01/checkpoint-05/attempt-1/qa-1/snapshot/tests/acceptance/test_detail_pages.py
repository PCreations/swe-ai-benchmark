"""Acceptance tests for entry detail pages, chart data and /vault static files."""

import html
import json
import re
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path

import pytest

from test_serve import (  # noqa: F401  (serve is a fixture)
    Client,
    assert_no_traceback,
    get,
    location_path,
    serve,
    write_vault,
)

# v1 epoch keys: lexicographic order differs from numeric order.
E1 = "999999999"
E2 = "1000000000"
E3 = "1000000500"
# v2/v3 ISO keys
K1 = "2020-01-01T00:00:00"
K2 = "2021-06-01T12:00:00"
K3 = "2022-03-15T08:30:00"


def iso(epoch):
    return datetime.fromtimestamp(int(epoch), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


# ---------------------------------------------------------------- vault data


def v1_data():
    return {
        "version": 1,
        "source_id": "chan42",
        "entries": [
            {
                "id": "vid-one",
                "published": "2019-05-17T09:00:00",
                "width": 1280,
                "height": 720,
                # insertion order deliberately scrambled
                "title": {E3: "Uno Latest", E1: "Uno Oldest", E2: "Uno Middle"},
                "description": {E1: "Desc Uno Oldest", E3: "Desc Uno Latest"},
                "views": {E3: 3333, E1: 1111, E2: 2222},
                "likes": {E2: 77, E3: 88, E1: None},
                "preview": {E1: "p"},
            },
            {
                "id": "vid-two",
                "published": "2019-05-18T09:00:00",
                "width": 640,
                "height": 360,
                "title": {E1: "Dos Title"},
                "description": {E1: "Dos Desc"},
                "views": {E1: 5},
                "likes": {E1: 1},
                "preview": {E1: "p"},
            },
        ],
    }


def iso_entry(id, title, published="2020-02-02T10:00:00", width=1920, height=1080):
    return {
        "id": id,
        "published": published,
        "width": width,
        "height": height,
        "title": {K3: f"{title} Latest", K1: f"{title} Oldest", K2: f"{title} Middle"},
        "description": {K2: f"Desc {title} Latest", K1: f"Desc {title} Oldest"},
        "views": {K3: 4444, K1: 4040, K2: 4242},
        "likes": {K2: None, K1: 61, K3: 63},
        "preview": {K1: "p"},
    }


def v2_data():
    return {
        "version": 2,
        "source": "https://example.org/feed.json",
        "episodes": [iso_entry("ep-two", "Twoep", published="2018-03-04T05:06:07",
                               width=3840, height=2160)],
        "streams": [iso_entry("dup", "StreamDup")],
        "clips": [iso_entry("cl-two", "Twoclip")],
    }


def v3_entry(id, title, removed=False, **kw):
    e = iso_entry(id, title, **kw)
    e["removed"] = {K1: False, K2: True} if removed else {K1: False}
    e["annotations"] = []
    return e


def v3_data():
    return {
        "version": 3,
        "source": "https://feeds.example.net/show",
        "episodes": [
            v3_entry("ep-a", "Able", published="2021-07-08T09:10:11", width=1024, height=576),
            v3_entry("ep-gone", "Gone", removed=True),
            v3_entry("shared", "EpShared"),
        ],
        "streams": [v3_entry("st-only", "Streamy"), v3_entry("shared", "StShared")],
        "clips": [v3_entry("cl-y", "Yankee")],
    }


# ---------------------------------------------------------------- chart extraction

ISO_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")


def _is_ts(v):
    return isinstance(v, str) and ISO_RE.match(v) is not None


def _is_val(v):
    return v is None or (isinstance(v, (int, float)) and not isinstance(v, bool))


def _norm(ts):
    return ts[:19]


def _json_candidates(body):
    """All JSON values embedded in <script> blocks or attribute values."""
    found = []
    dec = json.JSONDecoder()

    def scan(text):
        i = 0
        while i < len(text):
            if text[i] in "{[":
                try:
                    obj, end = dec.raw_decode(text, i)
                except ValueError:
                    i += 1
                    continue
                found.append(obj)
                i = end
            else:
                i += 1

    for m in re.finditer(r"<script\b[^>]*>(.*?)</script>", body, re.S | re.I):
        scan(m.group(1))
    for m in re.finditer(r"""=\s*(?:"([^"]*)"|'([^']*)')""", body):
        val = html.unescape(m.group(1) if m.group(1) is not None else m.group(2))
        if val.strip()[:1] in ("{", "["):
            scan(val)
    return found


def _series_from(node):
    out = []
    if isinstance(node, list) and node:
        # [[ts, v], ...]
        if all(isinstance(p, list) and len(p) == 2 and _is_ts(p[0]) and _is_val(p[1])
               for p in node):
            out.append([(_norm(p[0]), p[1]) for p in node])
        # [{"t": ts, "v": v}, ...]
        elif all(isinstance(p, dict) and len(p) >= 2 for p in node):
            pts = []
            for p in node:
                tss = [v for v in p.values() if _is_ts(v)]
                vals = [v for k, v in p.items() if not _is_ts(v) and _is_val(v)]
                if len(tss) != 1 or len(vals) != 1:
                    pts = None
                    break
                pts.append((_norm(tss[0]), vals[0]))
            if pts:
                out.append(pts)
    if isinstance(node, dict) and node:
        # {ts: v, ...}
        if all(_is_ts(k) and _is_val(v) for k, v in node.items()):
            out.append([(_norm(k), v) for k, v in node.items()])
        # {"labels": [ts...], "values": [v...]}
        lists = [v for v in node.values() if isinstance(v, list) and v]
        ts_lists = [l for l in lists if all(_is_ts(x) for x in l)]
        val_lists = [l for l in lists if all(_is_val(x) for x in l)]
        for tl in ts_lists:
            for vl in val_lists:
                if len(tl) == len(vl):
                    out.append([(_norm(t), v) for t, v in zip(tl, vl)])
    return out


def chart_series(body):
    series = []

    def walk(node):
        series.extend(_series_from(node))
        if isinstance(node, dict):
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    for obj in _json_candidates(body):
        walk(obj)
    return series


def assert_series(body, expected):
    series = chart_series(body)
    assert expected in series, f"expected series {expected!r} not found in {series!r}"


# ---------------------------------------------------------------- helpers


def hrefs(body):
    return [html.unescape(m.group(2))
            for m in re.finditer(r"""href\s*=\s*(["'])(.*?)\1""", body, re.S | re.I)]


def href_paths(body, base):
    return [urllib.parse.urlparse(urllib.parse.urljoin(base, h)).path for h in hrefs(body)]


def add_file(vault, sub, filename, data=b"media-bytes"):
    d = Path(vault) / sub
    d.mkdir(exist_ok=True)
    (d / filename).write_bytes(data)


# ---------------------------------------------------------------- detail content


def test_v1_detail_metadata(workdir, serve):
    write_vault(workdir, "vlt", v1_data())
    srv = serve()
    status, headers, body, _ = get(srv, "/catalog/vlt/entries/vid-one")
    assert status == 200
    assert "html" in headers.get("Content-Type", "").lower()
    assert "Uno Latest" in body
    assert "Uno Oldest" not in body and "Uno Middle" not in body
    assert "Desc Uno Latest" in body
    assert "Desc Uno Oldest" not in body
    assert "2019-05-17" in body
    assert "1280" in body and "720" in body
    assert "https://media.example.com/channel/chan42/entry/vid-one" in hrefs(body)
    assert "Dos Title" not in body
    assert_no_traceback(body)


def test_v2_detail_metadata(workdir, serve):
    write_vault(workdir, "vlt", v2_data())
    srv = serve()
    status, _, body, _ = get(srv, "/catalog/vlt/episodes/ep-two")
    assert status == 200
    assert "Twoep Latest" in body
    assert "Twoep Oldest" not in body and "Twoep Middle" not in body
    assert "Desc Twoep Latest" in body and "Desc Twoep Oldest" not in body
    assert "2018-03-04" in body
    assert "3840" in body and "2160" in body
    assert "https://example.org/feed.json/entry/ep-two" in hrefs(body)


def test_v3_detail_metadata(workdir, serve):
    write_vault(workdir, "vlt", v3_data())
    srv = serve()
    status, _, body, _ = get(srv, "/catalog/vlt/episodes/ep-a")
    assert status == 200
    assert "Able Latest" in body
    assert "Able Oldest" not in body and "Able Middle" not in body
    assert "Desc Able Latest" in body and "Desc Able Oldest" not in body
    assert "2021-07-08" in body
    assert "1024" in body and "576" in body
    assert "https://feeds.example.net/show/entry/ep-a" in hrefs(body)
    assert "Gone Latest" not in body


@pytest.mark.parametrize(
    "data,path,back",
    [
        (v1_data, "/catalog/vlt/entries/vid-one", "/catalog/vlt/entries"),
        (v2_data, "/catalog/vlt/clips/cl-two", "/catalog/vlt/clips"),
        (v3_data, "/catalog/vlt/streams/st-only", "/catalog/vlt/streams"),
    ],
    ids=["v1", "v2", "v3"],
)
def test_detail_back_link_to_category_listing(workdir, serve, data, path, back):
    write_vault(workdir, "vlt", data())
    srv = serve()
    status, _, body, _ = get(srv, path)
    assert status == 200
    assert back in href_paths(body, srv.base + path)


def test_v3_removed_entry_detail_accessible(workdir, serve):
    write_vault(workdir, "vlt", v3_data())
    srv = serve()
    status, _, body, _ = get(srv, "/catalog/vlt/episodes/ep-gone")
    assert status == 200
    assert "Gone Latest" in body
    assert "https://feeds.example.net/show/entry/ep-gone" in hrefs(body)


def test_v3_same_id_in_two_categories_resolves_within_category(workdir, serve):
    write_vault(workdir, "vlt", v3_data())
    srv = serve()
    status, _, body, _ = get(srv, "/catalog/vlt/streams/shared")
    assert status == 200
    assert "StShared Latest" in body
    assert "EpShared Latest" not in body
    status, _, body, _ = get(srv, "/catalog/vlt/episodes/shared")
    assert status == 200
    assert "EpShared Latest" in body
    assert "StShared Latest" not in body


def _assert_entry_not_found(srv, path, listing):
    status, headers, body, _ = get(srv, path)
    assert_no_traceback(body)
    if status == 404:
        return
    assert status in (302, 303), status
    assert location_path(headers) == listing
    status, _, body, _ = get(srv, path, follow=True)
    assert status == 200
    assert_no_traceback(body)


@pytest.mark.parametrize(
    "data,path,listing",
    [
        (v1_data, "/catalog/vlt/entries/nope", "/catalog/vlt/entries"),
        (v2_data, "/catalog/vlt/episodes/nope", "/catalog/vlt/episodes"),
        (v3_data, "/catalog/vlt/clips/nope", "/catalog/vlt/clips"),
    ],
    ids=["v1", "v2", "v3"],
)
def test_missing_entry_not_found(workdir, serve, data, path, listing):
    write_vault(workdir, "vlt", data())
    srv = serve()
    _assert_entry_not_found(srv, path, listing)


def test_v2_cross_category_id_does_not_satisfy_lookup(workdir, serve):
    write_vault(workdir, "vlt", v2_data())
    srv = serve()
    # "dup" lives only in streams
    _assert_entry_not_found(srv, "/catalog/vlt/episodes/dup", "/catalog/vlt/episodes")
    _, _, body, _ = get(srv, "/catalog/vlt/episodes/dup", follow=True)
    assert "Desc StreamDup Latest" not in body


def test_v3_cross_category_id_does_not_satisfy_lookup(workdir, serve):
    write_vault(workdir, "vlt", v3_data())
    srv = serve()
    _assert_entry_not_found(srv, "/catalog/vlt/clips/st-only", "/catalog/vlt/clips")
    _, _, body, _ = get(srv, "/catalog/vlt/clips/st-only", follow=True)
    assert "Desc Streamy Latest" not in body


@pytest.mark.parametrize(
    "data,path,default",
    [(v1_data, "/catalog/vlt/episodes/vid-one", "entries"),
     (v3_data, "/catalog/vlt/entries/ep-a", "episodes")],
    ids=["v1", "v3"],
)
def test_detail_invalid_category(workdir, serve, data, path, default):
    write_vault(workdir, "vlt", data())
    srv = serve()
    status, headers, body, _ = get(srv, path)
    assert status in (302, 303, 400, 404), status
    if status in (302, 303):
        assert location_path(headers) == f"/catalog/vlt/{default}"
    assert_no_traceback(body)


def test_detail_missing_vault_redirects_home(workdir, serve):
    srv = serve()
    client = Client()
    status, headers, _, _ = client.request(srv.base + "/catalog/ghost/episodes/x")
    assert status in (302, 303)
    assert location_path(headers) == "/"
    status, _, body, _ = client.request(srv.base + "/catalog/ghost/episodes/x", follow=True)
    assert status == 200
    assert "not found" in body.lower() or "not exist" in body.lower() or "no such" in body.lower()


# ---------------------------------------------------------------- chart data


def test_v1_chart_iso_timestamps_numeric_order(workdir, serve):
    write_vault(workdir, "vlt", v1_data())
    srv = serve()
    status, _, body, _ = get(srv, "/catalog/vlt/entries/vid-one")
    assert status == 200
    assert_series(body, [(iso(E1), 1111), (iso(E2), 2222), (iso(E3), 3333)])
    assert_series(body, [(iso(E1), None), (iso(E2), 77), (iso(E3), 88)])


@pytest.mark.parametrize(
    "data,path",
    [(v2_data, "/catalog/vlt/episodes/ep-two"),
     (v3_data, "/catalog/vlt/episodes/ep-a")],
    ids=["v2", "v3"],
)
def test_iso_chart_chronological_with_null_likes(workdir, serve, data, path):
    write_vault(workdir, "vlt", data())
    srv = serve()
    status, _, body, _ = get(srv, path)
    assert status == 200
    assert_series(body, [(K1, 4040), (K2, 4242), (K3, 4444)])
    assert_series(body, [(K1, 61), (K2, None), (K3, 63)])


def test_single_point_history_still_renders_metadata(workdir, serve):
    write_vault(workdir, "vlt", v1_data())
    srv = serve()
    status, _, body, _ = get(srv, "/catalog/vlt/entries/vid-two")
    assert status == 200
    assert "Dos Title" in body and "Dos Desc" in body
    assert "2019-05-18" in body
    assert "640" in body and "360" in body
    assert "https://media.example.com/channel/chan42/entry/vid-two" in hrefs(body)


# ---------------------------------------------------------------- media on detail page


@pytest.mark.parametrize(
    "data,path,eid",
    [(v1_data, "/catalog/vlt/entries/vid-one", "vid-one"),
     (v2_data, "/catalog/vlt/clips/cl-two", "cl-two"),
     (v3_data, "/catalog/vlt/episodes/ep-a", "ep-a")],
    ids=["v1", "v2", "v3"],
)
def test_detail_references_downloaded_media(workdir, serve, data, path, eid):
    vault = write_vault(workdir, "vlt", data())
    fname = f"2024-{eid}-best.mp4"
    add_file(vault, "media", fname)
    add_file(vault, "media", "unrelated-file.mp4")
    srv = serve()
    status, _, body, _ = get(srv, path)
    assert status == 200
    assert f"/vault/vlt/media/{fname}" in body
    assert "/vault/vlt/media/unrelated-file.mp4" not in body


def test_detail_without_media_keeps_metadata_and_chart(workdir, serve):
    write_vault(workdir, "vlt", v3_data())
    srv = serve()
    status, _, body, _ = get(srv, "/catalog/vlt/episodes/ep-a")
    assert status == 200
    assert "/vault/vlt/media/" not in body
    assert "Able Latest" in body and "Desc Able Latest" in body
    assert "https://feeds.example.net/show/entry/ep-a" in hrefs(body)
    assert_series(body, [(K1, 4040), (K2, 4242), (K3, 4444)])


# ---------------------------------------------------------------- static endpoints


def raw_get(srv, path):
    client = Client()
    req_url = srv.base + path
    import urllib.request
    import urllib.error

    try:
        with client.raw.open(urllib.request.Request(req_url), timeout=10) as resp:
            return resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, (exc.read() if exc.fp else b"")


def test_media_file_served(workdir, serve):
    vault = write_vault(workdir, "vlt", v3_data())
    payload = b"\x00\x00\x00\x18ftypmp42-fake-media-payload"
    add_file(vault, "media", "2024-ep-a-best.mp4", payload)
    srv = serve()
    status, headers, body = raw_get(srv, "/vault/vlt/media/2024-ep-a-best.mp4")
    assert status == 200
    assert body == payload
    assert headers.get("Content-Type", "").lower().startswith("video/")


def test_preview_served_by_id(workdir, serve):
    vault = write_vault(workdir, "vlt", v3_data())
    payload = b"\xff\xd8\xff\xe0fake-jpeg-preview"
    add_file(vault, "previews", "ep-a.jpg", payload)
    add_file(vault, "previews", "cl-y.png", b"\x89PNGother")
    srv = serve()
    status, headers, body = raw_get(srv, "/vault/vlt/preview/ep-a")
    assert status == 200
    assert body == payload
    assert headers.get("Content-Type", "").lower().startswith("image/")
    status, headers, body = raw_get(srv, "/vault/vlt/preview/cl-y")
    assert status == 200
    assert body == b"\x89PNGother"
    assert headers.get("Content-Type", "").lower().startswith("image/")


def test_missing_media_file_404(workdir, serve):
    vault = write_vault(workdir, "vlt", v3_data())
    add_file(vault, "media", "other.mp4")
    srv = serve()
    status, _, body = raw_get(srv, "/vault/vlt/media/absent.mp4")
    assert status == 404
    assert b"Traceback" not in body


def test_missing_media_dir_404(workdir, serve):
    write_vault(workdir, "vlt", v3_data())
    srv = serve()
    status, _, body = raw_get(srv, "/vault/vlt/media/absent.mp4")
    assert status == 404
    assert b"Traceback" not in body


def test_missing_preview_404(workdir, serve):
    vault = write_vault(workdir, "vlt", v3_data())
    add_file(vault, "previews", "cl-y.png", b"x")
    srv = serve()
    status, _, body = raw_get(srv, "/vault/vlt/preview/ep-a")
    assert status == 404
    assert b"Traceback" not in body


@pytest.mark.parametrize(
    "path",
    [
        "/vault/vlt/media/../catalog.json",
        "/vault/vlt/media/..%2Fcatalog.json",
        "/vault/vlt/media/%2E%2E%2Fcatalog.json",
        "/vault/vlt/media/..%2F..%2Fsecret.txt",
        "/vault/vlt/preview/..%2Fcatalog.json",
        "/vault/vlt/preview/..%2F..%2Fsecret",
    ],
)
def test_path_traversal_rejected(workdir, serve, path):
    vault = write_vault(workdir, "vlt", v3_data())
    add_file(vault, "media", "ok.mp4")
    add_file(vault, "previews", "ep-a.jpg", b"img")
    (Path(workdir) / "secret.txt").write_text("TOP-SECRET-CONTENT", encoding="utf-8")
    srv = serve()
    status, _, body = raw_get(srv, path)
    assert status in (403, 404), status
    assert b"TOP-SECRET-CONTENT" not in body
    assert b"\"version\"" not in body
    assert b"Traceback" not in body


@pytest.mark.parametrize("path", ["/vault/ghost/media/a.mp4", "/vault/ghost/preview/a"])
def test_static_missing_vault_redirects_home(workdir, serve, path):
    srv = serve()
    client = Client()
    status, headers, _, _ = client.request(srv.base + path)
    assert status in (302, 303), status
    assert location_path(headers) == "/"
    status, _, body, url = client.request(srv.base + path, follow=True)
    assert status == 200
    assert urllib.parse.urlparse(url).path == "/"
    low = body.lower()
    assert "not found" in low or "not exist" in low or "no such" in low
