"""Acceptance tests for entry detail pages, chart data and /vault static endpoints."""

import html as htmllib
import http.cookiejar
import json
import re
import urllib.parse

import pytest

from test_serve import (URL, Server, V1, V2, V3, hrefs, no_traceback, request, v1_entry,
                        v2_entry, v3_entry, write_vault)

T1 = "2024-01-01T00:00:00"
T2 = "2024-02-01T00:00:00"
T3 = "2024-03-01T00:00:00"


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


# ---------------------------------------------------------------- chart extraction

_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")


def _json_values(text):
    """Decode every JSON array/object found anywhere in the text."""
    dec = json.JSONDecoder()
    out = []
    for source in (text, htmllib.unescape(text)):
        i = 0
        n = len(source)
        while i < n:
            ch = source[i]
            if ch in "[{":
                try:
                    val, end = dec.raw_decode(source, i)
                except ValueError:
                    i += 1
                    continue
                if isinstance(val, (list, dict)) and end - i > 2:
                    out.append(val)
                    i = end
                    continue
            i += 1
    return out


def _is_ts(v):
    return isinstance(v, str) and bool(_TS_RE.match(v))


def _norm_ts(v):
    return v[:19]


def _point(p):
    if isinstance(p, list) and len(p) == 2 and _is_ts(p[0]):
        return (_norm_ts(p[0]), p[1])
    if isinstance(p, dict) and len(p) == 2:
        ts = [k for k, v in p.items() if _is_ts(v)]
        if len(ts) == 1:
            other = [v for k, v in p.items() if k != ts[0]][0]
            return (_norm_ts(p[ts[0]]), other)
    return None


def _sequences(obj, acc):
    """Collect every candidate point sequence [(ts, value), ...] found in obj."""
    if isinstance(obj, list):
        if obj:
            pts = [_point(p) for p in obj]
            if all(p is not None for p in pts):
                acc.append(pts)
        for x in obj:
            _sequences(x, acc)
    elif isinstance(obj, dict):
        lists = [v for v in obj.values() if isinstance(v, list)]
        tslists = [v for v in lists if v and all(_is_ts(x) for x in v)]
        for tl in tslists:
            for other in lists:
                if other is not tl and len(other) == len(tl) \
                        and not all(_is_ts(x) for x in other):
                    acc.append([(_norm_ts(t), v) for t, v in zip(tl, other)])
                # nested chart.js style: {"labels": [...], "datasets": [{"data": [...]}]}
                for ds in other if other is not tl else []:
                    if isinstance(ds, dict):
                        for dv in ds.values():
                            if isinstance(dv, list) and len(dv) == len(tl) \
                                    and not all(_is_ts(x) for x in dv):
                                acc.append([(_norm_ts(t), v) for t, v in zip(tl, dv)])
        for v in obj.values():
            _sequences(v, acc)
    return acc


def chart_sequences(text):
    acc = []
    for val in _json_values(text):
        _sequences(val, acc)
    return acc


def has_series(text, expected):
    expected = [(t, v) for t, v in expected]
    return any(seq == expected for seq in chart_sequences(text))


# ---------------------------------------------------------------- fixtures


def V3_detail():
    cat = V3()
    cat["episodes"].append(v3_entry(
        "dx", "Detail Title",
        published="2023-05-17T08:30:00", width=1280, height=720,
        title={T2: "Detail Title", T1: "Detail Old Title"},
        description={T1: "Old description text", T2: "Current description text"},
        views={T3: 30, T1: 10, T2: 20},
        likes={T2: 5, T1: None, T3: 7}))
    cat["streams"].append(v3_entry("gone", "Removed Thing",
                                   removed={T1: False, T2: True}))
    return cat


def V2_detail():
    cat = V2()
    cat["clips"].append(v2_entry(
        "cx", "Clip Detail",
        published="2022-11-03T12:00:00", width=640, height=360,
        title={T1: "Clip Old", T3: "Clip Detail"},
        description={T3: "Clip new desc", T1: "Clip old desc"},
        views={T2: 200, T1: 100},
        likes={T1: 3, T2: None}))
    return cat


def V1_detail():
    cat = V1()
    cat["entries"].append(v1_entry(
        "ox", "Epoch Winner",
        published="2021-07-04T00:00:00", width=854, height=480,
        title={"999999999": "Epoch Loser", "1000000000": "Epoch Winner"},
        description={"999999999": "Lexical desc", "1000000000": "Numeric desc"},
        views={"1718444400": 300, "999999999": 100, "1000000000": 200},
        likes={"999999999": None, "1000000000": 4, "1718444400": None}))
    return cat


# ---------------------------------------------------------------- detail metadata


@pytest.mark.parametrize("factory,cat,ident,title,old_title,desc,old_desc,pub,w,h", [
    (V3_detail, "episodes", "dx", "Detail Title", "Detail Old Title",
     "Current description text", "Old description text", "2023-05-17", "1280", "720"),
    (V2_detail, "clips", "cx", "Clip Detail", "Clip Old",
     "Clip new desc", "Clip old desc", "2022-11-03", "640", "360"),
    (V1_detail, "entries", "ox", "Epoch Winner", "Epoch Loser",
     "Numeric desc", "Lexical desc", "2021-07-04", "854", "480"),
], ids=["v3", "v2", "v1"])
def test_detail_metadata(tmp_path, serve, factory, cat, ident, title, old_title, desc,
                         old_desc, pub, w, h):
    write_vault(tmp_path, factory())
    s = serve()
    r = request(s, "/catalog/v/%s/%s" % (cat, ident))
    assert r.status == 200, r.text[:300]
    assert "html" in r.headers.get("Content-Type", "").lower()
    t = r.text
    assert title in t
    assert desc in t
    # the current value is what the page presents first; older values may only
    # appear afterwards (e.g. in an optional history section)
    if old_title in t:
        assert t.find(title) < t.find(old_title)
    if old_desc in t:
        assert t.find(desc) < t.find(old_desc)
    assert pub in t
    assert re.search(r"\b%s\b" % w, t), "width missing"
    assert re.search(r"\b%s\b" % h, t), "height missing"


@pytest.mark.parametrize("factory,cat,ident,link", [
    (V3_detail, "episodes", "dx", URL + "/entry/dx"),
    (V2_detail, "clips", "cx", URL + "/entry/cx"),
    (V1_detail, "entries", "ox", "https://media.example.com/channel/chan42/entry/ox"),
], ids=["v3", "v2", "v1"])
def test_detail_source_link(tmp_path, serve, factory, cat, ident, link):
    write_vault(tmp_path, factory())
    s = serve()
    r = request(s, "/catalog/v/%s/%s" % (cat, ident))
    assert r.status == 200
    raw = [htmllib.unescape(h) for h in
           re.findall(r"""href\s*=\s*["']([^"']*)["']""", r.text, re.I)]
    assert link in raw, raw
    # deterministic across requests
    assert request(s, "/catalog/v/%s/%s" % (cat, ident)).text.count(link) == r.text.count(link)


@pytest.mark.parametrize("factory,cat,ident", [
    (V3_detail, "episodes", "dx"),
    (V2_detail, "clips", "cx"),
    (V1_detail, "entries", "ox"),
], ids=["v3", "v2", "v1"])
def test_detail_back_link(tmp_path, serve, factory, cat, ident):
    write_vault(tmp_path, factory())
    s = serve()
    r = request(s, "/catalog/v/%s/%s" % (cat, ident))
    assert r.status == 200
    assert "/catalog/v/" + cat in hrefs(r.text)


def test_detail_removed_entry_accessible(tmp_path, serve):
    write_vault(tmp_path, V3_detail())
    s = serve()
    r = request(s, "/catalog/v/streams/gone")
    assert r.status == 200
    assert "Removed Thing" in r.text
    assert URL + "/entry/gone" in htmllib.unescape(r.text)


# ---------------------------------------------------------------- lookup errors


def _assert_not_found_entry(resp, cat):
    no_traceback(resp)
    if resp.status in (302, 303):
        assert resp.location_path == "/catalog/v/" + cat
    else:
        assert resp.status == 404, resp.status


def test_cross_category_duplicate_id_not_found(tmp_path, serve):
    write_vault(tmp_path, V3_detail())
    s = serve()
    # "dx" exists only in episodes
    _assert_not_found_entry(request(s, "/catalog/v/streams/dx"), "streams")
    _assert_not_found_entry(request(s, "/catalog/v/clips/dx"), "clips")
    assert request(s, "/catalog/v/episodes/dx").status == 200


def test_cross_category_same_id_resolves_per_category(tmp_path, serve):
    cat = V3()
    cat["episodes"].append(v3_entry("same", "Episode Version"))
    cat["clips"].append(v3_entry("same", "Clip Version"))
    write_vault(tmp_path, cat)
    s = serve()
    e = request(s, "/catalog/v/episodes/same")
    c = request(s, "/catalog/v/clips/same")
    assert e.status == 200 and c.status == 200
    assert "Episode Version" in e.text and "Clip Version" not in e.text
    assert "Clip Version" in c.text and "Episode Version" not in c.text


@pytest.mark.parametrize("factory,cat", [(V1_detail, "entries"), (V2_detail, "episodes"),
                                         (V3_detail, "episodes")], ids=["v1", "v2", "v3"])
def test_missing_entry(tmp_path, serve, factory, cat):
    write_vault(tmp_path, factory())
    s = serve()
    _assert_not_found_entry(request(s, "/catalog/v/%s/nosuchentry" % cat), cat)


def test_detail_invalid_category(tmp_path, serve):
    write_vault(tmp_path, V1_detail())
    s = serve()
    r = request(s, "/catalog/v/episodes/ox")
    no_traceback(r)
    if r.status in (302, 303):
        assert r.location_path == "/catalog/v/entries"
    else:
        assert r.status in (400, 404)


def _assert_vault_missing(s, path):
    r = request(s, path)
    no_traceback(r)
    assert r.status in (302, 303), r.status
    assert r.location_path == "/"
    r = request(s, path, jar=http.cookiejar.CookieJar(), follow=True)
    assert r.status == 200
    assert urllib.parse.urlsplit(r.url).path == "/"
    low = r.text.lower()
    assert any(k in low for k in ("not found", "not exist", "no such", "unknown", "missing"))


@pytest.mark.parametrize("path", ["/catalog/nope/episodes/dx", "/vault/nope/media/dx.mp4",
                                  "/vault/nope/preview/dx"])
def test_missing_vault_on_detail_and_static(tmp_path, serve, path):
    s = serve()
    _assert_vault_missing(s, path)


# ---------------------------------------------------------------- charts


def test_v3_chart_views_and_likes(tmp_path, serve):
    write_vault(tmp_path, V3_detail())
    s = serve()
    t = request(s, "/catalog/v/episodes/dx").text
    assert has_series(t, [(T1, 10), (T2, 20), (T3, 30)]), chart_sequences(t)
    assert has_series(t, [(T1, None), (T2, 5), (T3, 7)]), chart_sequences(t)


def test_v2_chart_views_and_likes(tmp_path, serve):
    write_vault(tmp_path, V2_detail())
    s = serve()
    t = request(s, "/catalog/v/clips/cx").text
    assert has_series(t, [(T1, 100), (T2, 200)]), chart_sequences(t)
    assert has_series(t, [(T1, 3), (T2, None)]), chart_sequences(t)


def test_v1_chart_iso_timestamps_numeric_order(tmp_path, serve):
    write_vault(tmp_path, V1_detail())
    s = serve()
    t = request(s, "/catalog/v/entries/ox").text
    a, b, c = "2001-09-09T01:46:39", "2001-09-09T01:46:40", "2024-06-15T09:40:00"
    assert has_series(t, [(a, 100), (b, 200), (c, 300)]), chart_sequences(t)
    assert has_series(t, [(a, None), (b, 4), (c, None)]), chart_sequences(t)


def test_chart_deterministic(tmp_path, serve):
    write_vault(tmp_path, V3_detail())
    s = serve()
    a = request(s, "/catalog/v/episodes/dx").text
    b = request(s, "/catalog/v/episodes/dx").text
    assert chart_sequences(a) == chart_sequences(b)


def test_single_point_history_still_renders_metadata(tmp_path, serve):
    cat = V3()
    cat["clips"].append(v3_entry("one", "Lonely Clip", published="2020-02-02T00:00:00",
                                 width=111, height=222, description={T1: "Lonely desc"}))
    write_vault(tmp_path, cat)
    s = serve()
    r = request(s, "/catalog/v/clips/one")
    assert r.status == 200
    t = r.text
    for needle in ("Lonely Clip", "Lonely desc", "2020-02-02", "111", "222"):
        assert needle in t, needle
    assert URL + "/entry/one" in htmllib.unescape(t)


# ---------------------------------------------------------------- media on detail page


def media_refs(text):
    return [u for u in re.findall(r"""(?:src|href|data)\s*=\s*["']([^"']*)["']""",
                                  htmllib.unescape(text), re.I)
            if "/vault/" in u]


@pytest.mark.parametrize("factory,cat,ident,fname", [
    (V3_detail, "episodes", "dx", "dx.mp4"),
    (V2_detail, "clips", "cx", "pre-cx-post.webm"),
    (V1_detail, "entries", "ox", "ox.mkv"),
], ids=["v3", "v2", "v1"])
def test_detail_references_downloaded_media(tmp_path, serve, factory, cat, ident, fname):
    d = write_vault(tmp_path, factory())
    (d / "media").mkdir()
    (d / "media" / fname).write_bytes(b"MEDIA")
    s = serve()
    r = request(s, "/catalog/v/%s/%s" % (cat, ident))
    assert r.status == 200
    paths = [urllib.parse.unquote(urllib.parse.urlsplit(u).path) for u in media_refs(r.text)]
    assert "/vault/v/media/" + fname in paths, paths


def test_detail_without_media_keeps_metadata_and_chart(tmp_path, serve):
    write_vault(tmp_path, V3_detail())
    s = serve()
    r = request(s, "/catalog/v/episodes/dx")
    assert r.status == 200
    assert not any("/vault/v/media/" in u for u in media_refs(r.text))
    assert "Detail Title" in r.text and "Current description text" in r.text
    assert has_series(r.text, [(T1, 10), (T2, 20), (T3, 30)])


# ---------------------------------------------------------------- static endpoints


@pytest.mark.parametrize("fname,mime", [("dx.mp4", "video/"), ("pre-cx.webm", "video/"),
                                        ("song.mp3", "audio/")])
def test_media_static_serves_file(tmp_path, serve, fname, mime):
    d = write_vault(tmp_path, V3_detail())
    (d / "media").mkdir()
    payload = b"\x00\x01binary-media-" + fname.encode()
    (d / "media" / fname).write_bytes(payload)
    s = serve()
    r = request(s, "/vault/v/media/" + fname)
    assert r.status == 200
    assert r.body == payload
    assert r.headers.get("Content-Type", "").lower().startswith(mime)


@pytest.mark.parametrize("fname,mime", [("dx.jpg", "image/jpeg"), ("prev-dx.png", "image/png")])
def test_preview_static_serves_image(tmp_path, serve, fname, mime):
    d = write_vault(tmp_path, V3_detail())
    (d / "previews").mkdir()
    payload = b"IMG-" + fname.encode()
    (d / "previews" / fname).write_bytes(payload)
    s = serve()
    r = request(s, "/vault/v/preview/dx")
    assert r.status == 200
    assert r.body == payload
    assert r.headers.get("Content-Type", "").lower().startswith(mime)


def test_preview_lookup_picks_matching_id(tmp_path, serve):
    d = write_vault(tmp_path, V3_detail())
    (d / "previews").mkdir()
    (d / "previews" / "ea.jpg").write_bytes(b"EA")
    (d / "previews" / "eb.png").write_bytes(b"EB")
    s = serve()
    a = request(s, "/vault/v/preview/ea")
    b = request(s, "/vault/v/preview/eb")
    assert a.status == 200 and a.body == b"EA"
    assert b.status == 200 and b.body == b"EB"


def test_missing_media_404(tmp_path, serve):
    d = write_vault(tmp_path, V3_detail())
    (d / "media").mkdir()
    (d / "media" / "ea.mp4").write_bytes(b"x")
    s = serve()
    r = request(s, "/vault/v/media/nothere.mp4")
    no_traceback(r)
    assert r.status == 404


def test_missing_media_dir_404(tmp_path, serve):
    write_vault(tmp_path, V3_detail())
    s = serve()
    r = request(s, "/vault/v/media/ea.mp4")
    no_traceback(r)
    assert r.status == 404


def test_missing_preview_404(tmp_path, serve):
    d = write_vault(tmp_path, V3_detail())
    (d / "previews").mkdir()
    (d / "previews" / "ea.jpg").write_bytes(b"x")
    s = serve()
    for path in ("/vault/v/preview/zz", "/vault/v/preview/dx"):
        r = request(s, path)
        no_traceback(r)
        assert r.status == 404


@pytest.mark.parametrize("path", [
    "/vault/v/media/..%2Fcatalog.json",
    "/vault/v/media/%2e%2e%2fcatalog.json",
    "/vault/v/media/..%2F..%2Fsecret.txt",
    "/vault/v/media/../catalog.json",
    "/vault/v/media/..%5Ccatalog.json",
    "/vault/v/preview/..%2Fcatalog.json",
    "/vault/v/preview/..%2F..%2Fsecret",
    "/vault/v/preview/%2e%2e",
])
def test_static_path_traversal_blocked(tmp_path, serve, path):
    d = write_vault(tmp_path, V3_detail())
    (d / "media").mkdir()
    (d / "media" / "ea.mp4").write_bytes(b"x")
    (d / "previews").mkdir()
    (d / "previews" / "ea.jpg").write_bytes(b"x")
    (tmp_path / "secret.txt").write_text("TOPSECRET", encoding="utf-8")
    s = serve()
    r = request(s, path)
    no_traceback(r)
    assert r.status in (403, 404), r.status
    assert "TOPSECRET" not in r.text
    assert '"version"' not in r.text
