"""Acceptance tests for entry detail pages, chart data and /vault static endpoints."""

import html
import json
import re
import urllib.parse
from datetime import datetime, timezone

import pytest

from test_serve import (  # noqa: F401  (serve is a fixture)
    SRC, T1, T2, T3, assert_html, location_path, no_traceback, serve, v1, v1_entry, v2,
    v2_entry, v3, v3_entry, write,
)

V1_SRC = "https://media.example.com/channel/chan"


def iso(epoch):
    return datetime.fromtimestamp(int(epoch), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


# ---------------------------------------------------------------- chart extraction


def _json_values(text):
    """Every strictly valid JSON array/object embedded anywhere in the page."""
    found = []
    dec = json.JSONDecoder()
    for src in (text, html.unescape(text)):
        for m in re.finditer(r"[\[{]", src):
            try:
                val, _ = dec.raw_decode(src, m.start())
            except ValueError:
                continue
            if isinstance(val, (list, dict)):
                found.append(val)
    return found


TS_RE = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d")


def _is_ts(v):
    return isinstance(v, str) and (TS_RE.match(v) is not None or v.isdigit())


def _series_from(obj):
    out = []
    if isinstance(obj, list) and obj:
        if all(isinstance(p, list) and len(p) == 2 and _is_ts(p[0]) for p in obj):
            out.append([(p[0], p[1]) for p in obj])
        if all(isinstance(p, dict) for p in obj):
            pts = []
            for p in obj:
                ts_keys = [k for k, v in p.items() if _is_ts(v)]
                others = [k for k in p if k not in ts_keys]
                if len(ts_keys) != 1 or len(others) != 1:
                    pts = None
                    break
                pts.append((p[ts_keys[0]], p[others[0]]))
            if pts:
                out.append(pts)
    if isinstance(obj, dict) and obj:
        if all(_is_ts(k) for k in obj):
            out.append(list(obj.items()))
        lists = [v for v in obj.values() if isinstance(v, list)]
        for a in lists:
            if a and all(_is_ts(x) for x in a):
                for b in lists:
                    if b is not a and len(b) == len(a):
                        out.append(list(zip(a, b)))
    children = obj.values() if isinstance(obj, dict) else obj if isinstance(obj, list) else []
    for c in children:
        if isinstance(c, (list, dict)):
            out.extend(_series_from(c))
    return out


def all_series(text):
    out = []
    for v in _json_values(text):
        out.extend(_series_from(v))
    return out


def assert_series(text, expected):
    series = all_series(text)
    assert [tuple(p) for p in expected] in [[tuple(p) for p in s] for s in series], \
        (expected, series[:20])


def get_ok(s, path):
    status, resp, text = s.get(path)
    assert_html(resp, 200, status)
    no_traceback(text)
    return text


# ---------------------------------------------------------------- metadata


@pytest.mark.parametrize("category", ["episodes", "streams", "clips"])
def test_v3_detail_metadata(serve, category):
    entry = v3_entry("d-1", title={T2: "Current Title", T1: "Old Title"},
                     description={T1: "Old Desc", T3: "Newest Desc", T2: "Mid Desc"},
                     published="2023-03-14T15:09:26", width=3840, height=2160)
    write(serve.root, v3(**{category: [entry]}), name="dv")
    s = serve()
    text = get_ok(s, "/catalog/dv/%s/d-1" % category)
    assert "Current Title" in text and "Old Title" not in text
    assert "Newest Desc" in text and "Old Desc" not in text and "Mid Desc" not in text
    assert "2023-03-14" in text
    assert "3840" in text and "2160" in text
    assert SRC + "/entry/d-1" in text
    assert 'href="/catalog/dv/%s"' % category in text or \
        "href='/catalog/dv/%s'" % category in text


def test_v2_detail_metadata(serve):
    entry = v2_entry("d-2", title={T1: "Old Two", T3: "Latest Two"},
                     description={T3: "Desc Latest", T1: "Desc Early"},
                     published="2022-07-04T00:00:00", width=1234, height=567)
    write(serve.root, v2(clips=[entry]), name="dv2")
    s = serve()
    text = get_ok(s, "/catalog/dv2/clips/d-2")
    assert "Latest Two" in text and "Old Two" not in text
    assert "Desc Latest" in text and "Desc Early" not in text
    assert "2022-07-04" in text
    assert "1234" in text and "567" in text
    assert SRC + "/entry/d-2" in text
    assert "/catalog/dv2/clips" in text


def test_v1_detail_metadata_numeric_latest(serve):
    e = v1_entry("d-3", title={"1000000000": "Newer Epoch Title",
                               "999999999": "Older Epoch Title"})
    e["description"] = {"999999999": "Older Epoch Desc", "1000000000": "Newer Epoch Desc"}
    e["published"] = "2021-01-02T03:04:05"
    e["width"], e["height"] = 640, 480
    write(serve.root, v1([e]), name="dv1")
    s = serve()
    text = get_ok(s, "/catalog/dv1/entries/d-3")
    assert "Newer Epoch Title" in text and "Older Epoch Title" not in text
    assert "Newer Epoch Desc" in text and "Older Epoch Desc" not in text
    assert "2021-01-02" in text
    assert "640" in text and "480" in text
    assert V1_SRC + "/entry/d-3" in text
    assert "/catalog/dv1/entries" in text


def test_v3_removed_entry_accessible(serve):
    write(serve.root, v3(streams=[v3_entry("gone-1", title={T1: "Removed But Visible"},
                                           removed={T1: False, T2: True})]), name="rv")
    s = serve()
    text = get_ok(s, "/catalog/rv/streams/gone-1")
    assert "Removed But Visible" in text
    assert SRC + "/entry/gone-1" in text


def test_detail_does_not_modify_vault(serve):
    from test_serve import snapshot
    vault = write(serve.root, v1([v1_entry("m1")]), name="ro")
    (vault / "media").mkdir()
    (vault / "media" / "m1.mp4").write_bytes(b"vid")
    before = snapshot(vault)
    s = serve()
    get_ok(s, "/catalog/ro/entries/m1")
    s.get("/vault/ro/media/m1.mp4")
    assert snapshot(vault) == before
    assert json.loads((vault / "catalog.json").read_text())["version"] == 1


# ---------------------------------------------------------------- lookup errors


def _assert_missing(s, path, listing):
    status, resp, text = s.get(path)
    no_traceback(text)
    if status in (302, 303):
        assert location_path(resp) == listing
    else:
        assert status == 404, status


def test_missing_entry_in_category(serve):
    write(serve.root, v3(episodes=[v3_entry("e1")]), name="mv")
    s = serve()
    _assert_missing(s, "/catalog/mv/episodes/nope", "/catalog/mv/episodes")


@pytest.mark.parametrize("cat,present,asked", [
    (v3(streams=[v3_entry("dup", title={T1: "In Streams"})]), "streams", "episodes"),
    (v3(episodes=[v3_entry("dup", title={T1: "In Episodes"})]), "episodes", "clips"),
    (v2(clips=[v2_entry("dup", title={T1: "In Clips"})]), "clips", "streams"),
])
def test_cross_category_id_does_not_match(serve, cat, present, asked):
    write(serve.root, cat, name="xv")
    s = serve()
    get_ok(s, "/catalog/xv/%s/dup" % present)
    _assert_missing(s, "/catalog/xv/%s/dup" % asked, "/catalog/xv/" + asked)


def test_same_id_in_two_categories_resolves_per_category(serve):
    write(serve.root, v3(episodes=[v3_entry("same", title={T1: "Episode Version"})],
                         clips=[v3_entry("same", title={T1: "Clip Version"})]), name="sv")
    s = serve()
    text = get_ok(s, "/catalog/sv/episodes/same")
    assert "Episode Version" in text and "Clip Version" not in text
    text = get_ok(s, "/catalog/sv/clips/same")
    assert "Clip Version" in text and "Episode Version" not in text


@pytest.mark.parametrize("cat,bad,default", [
    (v1([v1_entry("a")]), "episodes", "entries"),
    (v3(episodes=[v3_entry("a")]), "entries", "episodes"),
    (v3(episodes=[v3_entry("a")]), "bogus", "episodes"),
])
def test_invalid_category_on_detail(serve, cat, bad, default):
    write(serve.root, cat, name="ic")
    s = serve()
    status, resp, text = s.get("/catalog/ic/%s/a" % bad)
    no_traceback(text)
    if status in (302, 303):
        assert location_path(resp) == "/catalog/ic/" + default
    else:
        assert status in (400, 404), status


@pytest.mark.parametrize("path", [
    "/catalog/ghost/episodes/e1",
    "/vault/ghost/media/e1.mp4",
    "/vault/ghost/preview/e1",
])
def test_missing_vault_redirects_home(serve, path):
    s = serve()
    status, resp, text = s.get(path)
    no_traceback(text)
    assert status in (302, 303), status
    assert location_path(resp) == "/"
    b = s.browser()
    status, url, home = b.open(path)
    assert status == 200
    assert urllib.parse.urlparse(url).path == "/"
    low = home.lower()
    assert "not found" in low or "not exist" in low or "no such" in low, home


# ---------------------------------------------------------------- charts


def test_v3_chart_data_order_and_nulls(serve):
    e = v3_entry("ch3", views={T3: 333, T1: 111, T2: 222},
                 likes={T2: None, T3: 9, T1: 7})
    write(serve.root, v3(episodes=[e]), name="cv")
    s = serve()
    text = get_ok(s, "/catalog/cv/episodes/ch3")
    assert_series(text, [(T1, 111), (T2, 222), (T3, 333)])
    assert_series(text, [(T1, 7), (T2, None), (T3, 9)])


def test_v2_chart_data_lexicographic_order(serve):
    a, b, c = "2023-12-31T23:59:59", "2024-01-01T00:00:00", "2024-01-10T08:00:00"
    e = v2_entry("ch2", views={c: 30, a: 10, b: 20}, likes={b: 2, c: 3, a: None})
    write(serve.root, v2(streams=[e]), name="cv2")
    s = serve()
    text = get_ok(s, "/catalog/cv2/streams/ch2")
    assert_series(text, [(a, 10), (b, 20), (c, 30)])
    assert_series(text, [(a, None), (b, 2), (c, 3)])


def test_v1_chart_data_iso_and_numeric_order(serve):
    # lexicographic order would put "1000000000" before "999999999"
    e = v1_entry("ch1")
    e["views"] = {"1718444400": 3000, "999999999": 1000, "1000000000": 2000}
    e["likes"] = {"1000000000": None, "1718444400": 30, "999999999": 10}
    write(serve.root, v1([e]), name="cv1")
    s = serve()
    text = get_ok(s, "/catalog/cv1/entries/ch1")
    t1, t2, t3 = iso("999999999"), iso("1000000000"), iso("1718444400")
    assert (t1, t2, t3) == ("2001-09-09T01:46:39", "2001-09-09T01:46:40",
                            "2024-06-15T09:40:00")
    assert_series(text, [(t1, 1000), (t2, 2000), (t3, 3000)])
    assert_series(text, [(t1, 10), (t2, None), (t3, 30)])


def test_single_point_history_still_renders_metadata(serve):
    e = v3_entry("one", title={T1: "Single Point Entry"}, views={T1: 5}, likes={T1: None},
                 published="2020-02-02T00:00:00", width=111, height=222)
    write(serve.root, v3(clips=[e]), name="sp")
    s = serve()
    text = get_ok(s, "/catalog/sp/clips/one")
    assert "Single Point Entry" in text
    assert "Desc one" in text
    assert "2020-02-02" in text and "111" in text and "222" in text
    assert SRC + "/entry/one" in text


# ---------------------------------------------------------------- media reference


@pytest.mark.parametrize("version", [1, 2, 3])
def test_detail_references_downloaded_media(serve, version):
    if version == 1:
        cat, category = v1([v1_entry("vid-7"), v1_entry("other")]), "entries"
    elif version == 2:
        cat, category = v2(episodes=[v2_entry("vid-7"), v2_entry("other")]), "episodes"
    else:
        cat, category = v3(episodes=[v3_entry("vid-7"), v3_entry("other")]), "episodes"
    vault = write(serve.root, cat, name="mr")
    (vault / "media").mkdir()
    (vault / "media" / "pre-vid-7-hd.mp4").write_bytes(b"video-bytes")
    s = serve()
    text = get_ok(s, "/catalog/mr/%s/vid-7" % category)
    assert "/vault/mr/media/pre-vid-7-hd.mp4" in text
    status, resp, body = s.get("/vault/mr/media/pre-vid-7-hd.mp4")
    assert status == 200
    other = get_ok(s, "/catalog/mr/%s/other" % category)
    assert "/vault/mr/media/" not in other


def test_detail_without_media_keeps_metadata_and_chart(serve):
    e = v3_entry("nomedia", title={T1: "No Media Here"}, views={T1: 41, T2: 42})
    write(serve.root, v3(episodes=[e]), name="nm")
    s = serve()
    text = get_ok(s, "/catalog/nm/episodes/nomedia")
    assert "No Media Here" in text
    assert SRC + "/entry/nomedia" in text
    assert "/vault/nm/media/" not in text
    assert_series(text, [(T1, 41), (T2, 42)])


# ---------------------------------------------------------------- static endpoints


def test_media_endpoint_serves_file(serve):
    vault = write(serve.root, v3(episodes=[v3_entry("e1")]), name="st")
    (vault / "media").mkdir()
    payload = bytes(range(256)) * 8
    (vault / "media" / "e1.mp4").write_bytes(payload)
    (vault / "media" / "e1-alt.webm").write_bytes(b"webm-data")
    s = serve()
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", s.port, timeout=10)
    try:
        conn.request("GET", "/vault/st/media/e1.mp4")
        resp = conn.getresponse()
        data = resp.read()
    finally:
        conn.close()
    assert resp.status == 200
    assert data == payload
    assert (resp.getheader("Content-Type") or "").lower().startswith("video/mp4")
    status, resp, _ = s.get("/vault/st/media/e1-alt.webm")
    assert status == 200
    assert (resp.getheader("Content-Type") or "").lower().startswith("video/webm")


def test_preview_endpoint_serves_matching_image(serve):
    vault = write(serve.root, v3(episodes=[v3_entry("pv-1"), v3_entry("pv-2")]), name="pv")
    (vault / "previews").mkdir()
    jpg = b"\xff\xd8\xff\xe0JPEGDATA-1"
    png = b"\x89PNG\r\n\x1a\nPNGDATA-2"
    (vault / "previews" / "pv-1.jpg").write_bytes(jpg)
    (vault / "previews" / "pv-2.png").write_bytes(png)
    s = serve()
    import http.client
    for path, body, ctype in (("/vault/pv/preview/pv-1", jpg, "image/jpeg"),
                              ("/vault/pv/preview/pv-2", png, "image/png")):
        conn = http.client.HTTPConnection("127.0.0.1", s.port, timeout=10)
        try:
            conn.request("GET", path)
            resp = conn.getresponse()
            data = resp.read()
        finally:
            conn.close()
        assert resp.status == 200, path
        assert data == body
        assert (resp.getheader("Content-Type") or "").lower().startswith(ctype)


@pytest.mark.parametrize("path", [
    "/vault/nf/media/missing.mp4",
    "/vault/nf/preview/missing",
])
def test_missing_static_file_404(serve, path):
    vault = write(serve.root, v3(episodes=[v3_entry("e1")]), name="nf")
    (vault / "media").mkdir()
    (vault / "previews").mkdir()
    (vault / "media" / "e1.mp4").write_bytes(b"x")
    (vault / "previews" / "e1.jpg").write_bytes(b"x")
    s = serve()
    status, resp, text = s.get(path)
    assert status == 404
    no_traceback(text)


def test_missing_static_dirs_404(serve):
    write(serve.root, v3(episodes=[v3_entry("e1")]), name="nd")
    s = serve()
    for path in ("/vault/nd/media/e1.mp4", "/vault/nd/preview/e1"):
        status, resp, text = s.get(path)
        assert status == 404, path
        no_traceback(text)


@pytest.mark.parametrize("path", [
    "/vault/tv/media/../catalog.json",
    "/vault/tv/media/..%2Fcatalog.json",
    "/vault/tv/media/%2e%2e%2fcatalog.json",
    "/vault/tv/media/..%2F..%2Fsecret.txt",
    "/vault/tv/media/%2e%2e/%2e%2e/secret.txt",
    "/vault/tv/media/..%5Ccatalog.json",
    "/vault/tv/preview/..%2Fcatalog.json",
    "/vault/tv/preview/..%2F..%2Fsecret.txt",
    "/vault/tv/preview/..",
])
def test_path_traversal_blocked(serve, path):
    vault = write(serve.root, v3(episodes=[v3_entry("e1", title={T1: "SECRETCATALOG"})]),
                  name="tv")
    (vault / "media").mkdir()
    (vault / "previews").mkdir()
    (vault / "media" / "e1.mp4").write_bytes(b"x")
    (vault / "previews" / "e1.jpg").write_bytes(b"x")
    (serve.root / "secret.txt").write_text("TOPSECRETDATA", encoding="utf-8")
    s = serve()
    status, resp, text = s.get(path)
    no_traceback(text)
    assert "SECRETCATALOG" not in text
    assert "TOPSECRETDATA" not in text
    assert status in (403, 404), status
