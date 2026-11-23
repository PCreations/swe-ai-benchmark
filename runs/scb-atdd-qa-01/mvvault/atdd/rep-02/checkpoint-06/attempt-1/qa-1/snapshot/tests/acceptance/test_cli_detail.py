"""Acceptance tests for entry detail pages, chart data and /vault static files."""

import html
import http.client
import json
import re
from datetime import datetime, timezone

import pytest

from test_cli_serve import (
    SRC, T1, T2, T3, CookieJar, Viewer, legacy_entry, v1_catalog, v2_catalog,
    v3_catalog, v3_entry, write_vault,
)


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


def raw_get(v, path):
    conn = http.client.HTTPConnection("127.0.0.1", v.port, timeout=15)
    try:
        conn.putrequest("GET", path, skip_accept_encoding=True)
        conn.endheaders()
        resp = conn.getresponse()
        return resp.status, resp.msg, resp.read()
    finally:
        conn.close()


def iso(epoch):
    return datetime.fromtimestamp(int(epoch), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


# ---------------------------------------------------------------- chart extraction

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$")


def _json_values(text):
    dec = json.JSONDecoder()
    found = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch in "{[":
            try:
                obj, end = dec.raw_decode(text, i)
            except ValueError:
                i += 1
                continue
            found.append(obj)
            i = end
        else:
            i += 1
    return found


def _is_ts(x):
    return isinstance(x, str) and bool(TS_RE.match(x))


def _series_from(obj, out):
    """Collect every list of (timestamp, value) pairs found anywhere in obj."""
    if isinstance(obj, list):
        if obj and all(isinstance(p, list) and len(p) == 2 and _is_ts(p[0]) for p in obj):
            out.append([(p[0], p[1]) for p in obj])
        if obj and all(isinstance(p, dict) and len(p) == 2 for p in obj):
            pts = []
            for p in obj:
                ts = [v for v in p.values() if _is_ts(v)]
                other = [v for v in p.values() if not _is_ts(v)]
                if len(ts) != 1 or len(other) != 1:
                    pts = None
                    break
                pts.append((ts[0], other[0]))
            if pts:
                out.append(pts)
        for x in obj:
            _series_from(x, out)
    elif isinstance(obj, dict):
        lists = [v for v in obj.values() if isinstance(v, list)]
        ts_lists = [l for l in lists if l and all(_is_ts(x) for x in l)]
        for tl in ts_lists:
            for other in lists:
                if other is not tl and len(other) == len(tl) and not all(
                        _is_ts(x) for x in other):
                    out.append(list(zip(tl, other)))
        for v in obj.values():
            _series_from(v, out)


def chart_series(body):
    out = []
    for text in (body, html.unescape(body)):
        for obj in _json_values(text):
            _series_from(obj, out)
    return out


def assert_series(body, expected):
    series = chart_series(body)
    assert expected in series, f"expected series {expected} not in {series}"


# ---------------------------------------------------------------- detail content


def test_v3_detail_page_metadata(viewer, tmp_path):
    e = v3_entry(
        "ep-x", "x",
        title={T1: "Old Title", T3: "Current Title Zed", T2: "Mid Title"},
        description={T2: "Current Description Yak", T1: "Old Description"},
        published="2023-07-14T08:30:00", width=1234, height=567,
    )
    write_vault(tmp_path, "vv", v3_catalog(episodes=[e]))
    v = viewer()
    r = v.get("/catalog/vv/episodes/ep-x")
    assert r.status == 200
    assert "html" in r.headers.get("Content-Type", "").lower()
    b = r.body
    assert "Current Title Zed" in b
    assert "Current Description Yak" in b
    assert "2023-07-14" in b
    assert "1234" in b and "567" in b
    assert f"{SRC}/entry/ep-x" in b
    assert 'href="/catalog/vv/episodes"' in b


def test_v2_detail_page_metadata(viewer, tmp_path):
    e = legacy_entry(
        "cl-2", "x",
        title={"2024-12-01T00:00:00": "Quebec Latest", "2024-02-01T00:00:00": "Quebec Old"},
        description={"2024-12-01T00:00:00": "Latest Desc Two",
                     "2024-02-01T00:00:00": "Old Desc"},
        width=640, height=360,
    )
    src = "https://media.example.com/channel/v2src"
    write_vault(tmp_path, "old2", v2_catalog(clips=[e], source=src))
    v = viewer()
    r = v.get("/catalog/old2/clips/cl-2")
    assert r.status == 200
    b = r.body
    assert "Quebec Latest" in b
    assert "Latest Desc Two" in b
    assert "2024-01-01" in b
    assert "640" in b and "360" in b
    assert f"{src}/entry/cl-2" in b
    assert 'href="/catalog/old2/clips"' in b


def test_v1_detail_page_metadata(viewer, tmp_path):
    e = legacy_entry(
        "a-1", "x", key="1704067200",
        title={"999999999": "Sierra Stale", "1000000000": "Sierra Fresh"},
        description={"1000000000": "Fresh Legacy Desc", "999999999": "Stale Legacy Desc"},
        width=800, height=600,
    )
    d = write_vault(tmp_path, "old1", v1_catalog([e]))
    before = (d / "catalog.json").read_bytes()
    v = viewer()
    r = v.get("/catalog/old1/entries/a-1")
    assert r.status == 200
    b = r.body
    assert "Sierra Fresh" in b
    assert "Fresh Legacy Desc" in b
    assert "2024-01-01" in b
    assert "800" in b and "600" in b
    assert "https://media.example.com/channel/chan7/entry/a-1" in b
    assert 'href="/catalog/old1/entries"' in b
    assert (d / "catalog.json").read_bytes() == before


def test_v3_removed_entry_accessible(viewer, tmp_path):
    e = v3_entry("gone", "Removed But Visible", removed={T1: False, T2: True})
    write_vault(tmp_path, "vv", v3_catalog(streams=[e]))
    v = viewer()
    r = v.get("/catalog/vv/streams/gone")
    assert r.status == 200
    assert "Removed But Visible" in r.body


def test_lookup_scoped_to_category(viewer, tmp_path):
    write_vault(tmp_path, "vv", v3_catalog(
        episodes=[v3_entry("dup", "Episode Dup Title")],
        streams=[v3_entry("dup", "Stream Dup Title")],
        clips=[v3_entry("only-clip", "Clip Only")],
    ))
    v = viewer()
    r = v.get("/catalog/vv/streams/dup")
    assert r.status == 200
    assert "Stream Dup Title" in r.body
    assert "Episode Dup Title" not in r.body
    r = v.get("/catalog/vv/episodes/dup")
    assert r.status == 200
    assert "Episode Dup Title" in r.body
    assert "Stream Dup Title" not in r.body
    # an id existing only in another category does not satisfy lookup
    r = v.get("/catalog/vv/episodes/only-clip")
    assert "Traceback" not in r.body
    if r.status in (302, 303):
        assert r.location_path == "/catalog/vv/episodes"
    else:
        assert r.status == 404, r.status
        assert "Clip Only" not in r.body


@pytest.mark.parametrize("version", [1, 2, 3])
def test_missing_entry_404_or_redirect(viewer, tmp_path, version):
    if version == 1:
        cat, category = v1_catalog([legacy_entry("a1", "A", key="1704067200")]), "entries"
    elif version == 2:
        cat, category = v2_catalog([legacy_entry("e1", "E")]), "episodes"
    else:
        cat, category = v3_catalog([v3_entry("e1", "E")]), "episodes"
    write_vault(tmp_path, "vv", cat)
    v = viewer()
    r = v.get(f"/catalog/vv/{category}/nope")
    assert "Traceback" not in r.body
    if r.status in (302, 303):
        assert r.location_path == f"/catalog/vv/{category}"
    else:
        assert r.status == 404, r.status


def test_invalid_category_on_detail_route(viewer, tmp_path):
    write_vault(tmp_path, "vv", v3_catalog([v3_entry("e1", "E")]))
    write_vault(tmp_path, "old1", v1_catalog([legacy_entry("a1", "A", key="1704067200")]))
    v = viewer()
    for path, default in (("/catalog/vv/entries/e1", "/catalog/vv/episodes"),
                          ("/catalog/vv/bogus/e1", "/catalog/vv/episodes"),
                          ("/catalog/old1/episodes/a1", "/catalog/old1/entries")):
        r = v.get(path)
        assert r.status != 500 and "Traceback" not in r.body
        if r.status in (302, 303):
            assert r.location_path == default
        else:
            assert r.status in (400, 404), (path, r.status)


# ---------------------------------------------------------------- chart data


def test_v3_chart_data_ordered_with_null_likes(viewer, tmp_path):
    e = v3_entry("e1", "Chart Entry",
                 views={T3: 300, T1: 100, T2: 200},
                 likes={T2: None, T3: 7, T1: 5})
    write_vault(tmp_path, "vv", v3_catalog(episodes=[e]))
    v = viewer()
    r = v.get("/catalog/vv/episodes/e1")
    assert r.status == 200
    assert_series(r.body, [(T1, 100), (T2, 200), (T3, 300)])
    assert_series(r.body, [(T1, 5), (T2, None), (T3, 7)])


def test_v2_chart_data_lexicographic(viewer, tmp_path):
    e = legacy_entry("c1", "V2 Chart",
                     views={"2024-11-05T00:00:00": 33, "2024-03-01T12:00:00": 11,
                            "2024-09-30T23:59:59": 22},
                     likes={"2024-09-30T23:59:59": None, "2024-03-01T12:00:00": 1})
    write_vault(tmp_path, "old2", v2_catalog(clips=[e]))
    v = viewer()
    r = v.get("/catalog/old2/clips/c1")
    assert r.status == 200
    assert_series(r.body, [("2024-03-01T12:00:00", 11), ("2024-09-30T23:59:59", 22),
                           ("2024-11-05T00:00:00", 33)])
    assert_series(r.body, [("2024-03-01T12:00:00", 1), ("2024-09-30T23:59:59", None)])


def test_v1_chart_data_numeric_order_iso_timestamps(viewer, tmp_path):
    e = legacy_entry("a1", "V1 Chart", key="1704067200",
                     views={"1718444400": 30, "999999999": 10, "1000000000": 20},
                     likes={"1000000000": None, "999999999": 4, "1718444400": 6})
    write_vault(tmp_path, "old1", v1_catalog([e]))
    v = viewer()
    r = v.get("/catalog/old1/entries/a1")
    assert r.status == 200
    assert iso("1718444400") == "2024-06-15T09:40:00"
    assert_series(r.body, [("2001-09-09T01:46:39", 10), ("2001-09-09T01:46:40", 20),
                           ("2024-06-15T09:40:00", 30)])
    assert_series(r.body, [("2001-09-09T01:46:39", 4), ("2001-09-09T01:46:40", None),
                           ("2024-06-15T09:40:00", 6)])
    # raw epoch keys are not used as chart timestamps
    for s in chart_series(r.body):
        for ts, _ in s:
            assert TS_RE.match(ts)


def test_single_point_history_still_renders_metadata(viewer, tmp_path):
    e = v3_entry("solo", "Solo Title", description={T1: "Solo Desc"}, width=111, height=222)
    write_vault(tmp_path, "vv", v3_catalog(episodes=[e]))
    v = viewer()
    r = v.get("/catalog/vv/episodes/solo")
    assert r.status == 200
    for s in ("Solo Title", "Solo Desc", "2024-01-01", "111", "222", f"{SRC}/entry/solo"):
        assert s in r.body, s


# ---------------------------------------------------------------- media reference


def test_detail_media_reference_when_downloaded(viewer, tmp_path):
    e = v3_entry("e1", "Has Media", views={T1: 1, T2: 2})
    d = write_vault(tmp_path, "vv", v3_catalog(episodes=[e, v3_entry("e2", "Other")]))
    (d / "media").mkdir()
    (d / "media" / "show-e2.mp4").write_bytes(b"other")
    v = viewer()
    r = v.get("/catalog/vv/episodes/e1")
    assert r.status == 200
    assert "/vault/vv/media/" not in r.body
    assert "Has Media" in r.body
    assert_series(r.body, [(T1, 1), (T2, 2)])
    (d / "media" / "my-show-e1.mp4").write_bytes(b"video-bytes")
    r = v.get("/catalog/vv/episodes/e1")
    assert r.status == 200
    assert "/vault/vv/media/my-show-e1.mp4" in r.body
    assert "/vault/vv/media/show-e2.mp4" not in r.body
    assert_series(r.body, [(T1, 1), (T2, 2)])


@pytest.mark.parametrize("version", [1, 2])
def test_detail_media_reference_legacy(viewer, tmp_path, version):
    if version == 1:
        cat, category = v1_catalog([legacy_entry("leg1", "L", key="1704067200")]), "entries"
    else:
        cat, category = v2_catalog(streams=[legacy_entry("leg1", "L")]), "streams"
        category = "streams"
    d = write_vault(tmp_path, "lv", cat)
    (d / "media").mkdir()
    (d / "media" / "leg1.webm").write_bytes(b"w")
    v = viewer()
    r = v.get(f"/catalog/lv/{category}/leg1")
    assert r.status == 200
    assert "/vault/lv/media/leg1.webm" in r.body


# ---------------------------------------------------------------- /vault static files


def _vault_with_assets(tmp_path):
    d = write_vault(tmp_path, "vv", v3_catalog(episodes=[v3_entry("e1", "E")]))
    (d / "media").mkdir()
    (d / "previews").mkdir()
    (d / "media" / "show-e1.mp4").write_bytes(b"MP4DATA-e1")
    (d / "previews" / "thumb-e1.jpg").write_bytes(b"JPEGDATA-e1")
    (d / "previews" / "thumb-e2.png").write_bytes(b"PNGDATA-e2")
    (tmp_path / "secret.txt").write_bytes(b"TOPSECRET")
    return d


def test_serve_media_file(viewer, tmp_path):
    _vault_with_assets(tmp_path)
    v = viewer()
    status, headers, body = raw_get(v, "/vault/vv/media/show-e1.mp4")
    assert status == 200
    assert body == b"MP4DATA-e1"
    assert headers.get("Content-Type", "").lower().startswith("video/")


def test_serve_preview_by_id(viewer, tmp_path):
    _vault_with_assets(tmp_path)
    v = viewer()
    status, headers, body = raw_get(v, "/vault/vv/preview/e1")
    assert status == 200
    assert body == b"JPEGDATA-e1"
    assert headers.get("Content-Type", "").lower().startswith("image/jpeg")
    status, headers, body = raw_get(v, "/vault/vv/preview/e2")
    assert status == 200
    assert body == b"PNGDATA-e2"
    assert headers.get("Content-Type", "").lower().startswith("image/png")


def test_missing_media_and_preview_404(viewer, tmp_path):
    _vault_with_assets(tmp_path)
    write_vault(tmp_path, "bare", v3_catalog())
    v = viewer()
    for path in ("/vault/vv/media/nothing.mp4", "/vault/vv/preview/zzz",
                 "/vault/bare/media/x.mp4", "/vault/bare/preview/e1"):
        status, _, body = raw_get(v, path)
        assert status == 404, (path, status)
        assert b"Traceback" not in body


@pytest.mark.parametrize("path", [
    "/vault/vv/media/../catalog.json",
    "/vault/vv/media/..%2Fcatalog.json",
    "/vault/vv/media/..%2F..%2Fsecret.txt",
    "/vault/vv/media/%2e%2e/%2e%2e/secret.txt",
    "/vault/vv/preview/..%2F..%2Fsecret.txt",
    "/vault/vv/preview/..",
])
def test_path_traversal_blocked(viewer, tmp_path, path):
    _vault_with_assets(tmp_path)
    v = viewer()
    status, _, body = raw_get(v, path)
    assert status in (403, 404), (path, status)
    assert b"TOPSECRET" not in body
    assert b'"version"' not in body
    assert b"Traceback" not in body


@pytest.mark.parametrize("path", ["/vault/ghost/media/x.mp4", "/vault/ghost/preview/e1"])
def test_static_nonexistent_vault_redirects_home(viewer, path):
    v = viewer()
    jar = CookieJar()
    r = v.get(path, jar=jar)
    assert r.status in (302, 303), r.status
    assert r.location_path == "/"
    home = v.get(r.location, jar=jar)
    assert home.status == 200
    assert re.search(r"not\s+(be\s+)?found|does\s*n[o']t\s+exist|no\s+such", home.body, re.I)
