"""Acceptance tests: optional dataset enrichment on /convert (enrich=yes)."""

import http.server
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path

import pytest

from conftest import ENTRY, ROOT, _clean_env, free_port, http_get, stop_server
from test_export_upload import http_post, multipart

DATA = Path(__file__).resolve().parent / "data"

RICH = (
    b"name,age,score,city,note\n"
    b"alice,30,1.5,Paris,x\n"
    b"bob,25,2.25,Lyon,\n"
    b"carol,30,3.0,Paris,y\n"
    b"dave,41,4.75,Paris,\n"
)
V1 = b"name,qty\nalpha,1\nbeta,2\n"
V2 = b"name,qty,extra\ngamma,3,a\ndelta,4,b\nepsilon,5,c\n"
V1_ROWS = [["alpha", 1], ["beta", 2]]
V2_ROWS = [["gamma", 3, "a"], ["delta", 4, "b"], ["epsilon", 5, "c"]]
NOT_TABULAR = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
META = ("dataset_summary", "column_details")


# ---------------------------------------------------------------- origin

class _Origin:
    def __init__(self):
        self.lock = threading.Lock()
        self.content = {}
        self.hits = {}

    def set(self, path, body, status=200):
        with self.lock:
            self.content[path] = (status, body)

    def hit_count(self, path):
        with self.lock:
            return self.hits.get(path, 0)


def _make_handler(origin):
    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            with origin.lock:
                origin.hits[path] = origin.hits.get(path, 0) + 1
                status, body = origin.content.get(path, (404, b"missing"))
            self.send_response(status)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return H


@pytest.fixture(scope="module")
def origin():
    o = _Origin()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(o))
    srv.daemon_threads = True
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    o.base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield o
    srv.shutdown()
    srv.server_close()


def _start(cache_value=None, timeout=20.0):
    env = _clean_env()
    env.pop("CACHE_ENABLED", None)
    if cache_value is not None:
        env["CACHE_ENABLED"] = cache_value
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, str(ENTRY), "start", "--port", str(port), "--address", "127.0.0.1"],
        cwd=str(ROOT), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"datagate exited early with code {proc.returncode}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return proc, f"http://127.0.0.1:{port}"
        except OSError:
            time.sleep(0.1)
    stop_server(proc)
    raise RuntimeError("datagate did not start listening in time")


@pytest.fixture
def gate():
    procs = []

    def _gate(cache_value=None):
        proc, base = _start(cache_value)
        procs.append(proc)
        return base

    yield _gate
    for p in procs:
        stop_server(p)


def convert(base, source, extra=""):
    qs = "source=" + urllib.parse.quote(source, safe="") + extra
    return http_get(f"{base}/convert?{qs}")


def _ok(r):
    assert r.status == 200, r.body
    body = r.json()
    assert body["ok"] is True
    return body


def dataset(base, endpoint, qs=""):
    r = http_get(base + endpoint + qs)
    assert r.status == 200, r.body
    return r.json()


def _err(r, status):
    assert r.status == status, r.body
    assert "json" in (r.headers.get("Content-Type") or "")
    body = r.json()
    assert body["ok"] is False
    assert isinstance(body.get("error"), str) and body["error"]


def _assert_plain(d):
    for k in META:
        assert k not in d


# ---------------------------------------------------------------- trigger

def test_enrich_yes_response_shape(gate, origin):
    base = gate()
    origin.set("/shape.csv", RICH)
    src = origin.base + "/shape.csv"
    body = _ok(convert(base, src, "&enrich=yes"))
    assert set(body) == {"ok", "endpoint"}
    plain_base = gate()
    plain = _ok(convert(plain_base, src))
    assert body == plain


def test_enriched_csv_summary_and_details(gate, origin):
    base = gate()
    origin.set("/rich.csv", RICH)
    body = _ok(convert(base, origin.base + "/rich.csv", "&enrich=yes"))
    d = dataset(base, body["endpoint"])
    s = d["dataset_summary"]
    assert s["filetype"] == "csv"
    assert s["row_count"] == 4
    assert s["column_count"] == 5
    cd = d["column_details"]
    assert set(cd) == {"name", "age", "score", "city", "note"}
    for col in cd.values():
        assert {"type", "distinct_count", "missing_count"} <= set(col)
    assert cd["name"]["type"] == "text"
    assert cd["name"]["distinct_count"] == 4
    assert cd["name"]["missing_count"] == 0
    assert cd["age"]["type"] == "integer"
    assert cd["age"]["distinct_count"] == 3
    assert cd["age"]["missing_count"] == 0
    assert cd["score"]["type"] == "float"
    assert cd["score"]["distinct_count"] == 4
    assert cd["score"]["missing_count"] == 0
    assert cd["city"]["type"] == "text"
    assert cd["city"]["distinct_count"] == 2
    assert cd["city"]["missing_count"] == 0
    assert cd["note"]["missing_count"] == 2
    assert cd["note"]["type"] in ("text", "number", "integer", "float")


def test_enriched_type_labels_valid(gate, origin):
    base = gate()
    data = b"i,f,m,t\n1,1.5,1,a\n2,2.5,2.5,3\n3,3.5,4,b\n"
    origin.set("/labels.csv", data)
    body = _ok(convert(base, origin.base + "/labels.csv", "&enrich=yes"))
    cd = dataset(base, body["endpoint"])["column_details"]
    assert cd["i"]["type"] == "integer"
    assert cd["f"]["type"] == "float"
    assert cd["m"]["type"] in ("number", "float")
    assert cd["t"]["type"] == "text"


def test_enriched_core_fields_unchanged(gate, origin):
    base = gate()
    origin.set("/core_e.csv", RICH)
    origin.set("/core_p.csv", RICH)
    e = _ok(convert(base, origin.base + "/core_e.csv", "&enrich=yes"))
    p = _ok(convert(base, origin.base + "/core_p.csv"))
    for qs in ("", "?_size=2&_offset=1", "?_shape=objects", "?city__exact=Paris&_sort_desc=age"):
        de = dataset(base, e["endpoint"], qs)
        dp = dataset(base, p["endpoint"], qs)
        _assert_plain(dp)
        assert "dataset_summary" in de and "column_details" in de
        for k in ("ok", "columns", "rows", "total"):
            assert de[k] == dp[k]
        assert isinstance(de["query_ms"], (int, float))
        assert set(de) - set(META) == set(dp)


def test_enriched_summary_independent_of_paging(gate, origin):
    base = gate()
    origin.set("/paging.csv", RICH)
    body = _ok(convert(base, origin.base + "/paging.csv", "&enrich=yes"))
    full = dataset(base, body["endpoint"])
    paged = dataset(base, body["endpoint"], "?_size=1&city__exact=Lyon")
    assert paged["total"] == 1
    assert paged["dataset_summary"] == full["dataset_summary"]
    assert paged["column_details"] == full["column_details"]
    assert paged["dataset_summary"]["row_count"] == 4


def test_non_enriched_omits_metadata(gate, origin):
    base = gate()
    origin.set("/plain.csv", RICH)
    body = _ok(convert(base, origin.base + "/plain.csv"))
    _assert_plain(dataset(base, body["endpoint"]))


@pytest.mark.parametrize("extra", [
    "&enrich", "&enrich=", "&enrich=Yes", "&enrich=YES", "&enrich=true",
    "&enrich=1", "&enrich=on", "&enrich=y", "&enrich=no", "&enrich=yes%20",
    "&Enrich=yes", "&enrich=%20yes",
])
def test_non_exact_enrich_is_off(gate, origin, extra):
    base = gate()
    path = "/off_" + "".join(c if c.isalnum() else "_" for c in extra) + ".csv"
    origin.set(path, RICH)
    body = _ok(convert(base, origin.base + path, extra))
    assert set(body) == {"ok", "endpoint"}
    _assert_plain(dataset(base, body["endpoint"]))


# ---------------------------------------------------------------- spreadsheets

@pytest.mark.parametrize("fname", ["people.xlsx", "people.xls"])
def test_enriched_spreadsheet_summary_only(gate, origin, fname):
    base = gate()
    data = (DATA / fname).read_bytes()
    origin.set("/e_" + fname, data)
    origin.set("/p_" + fname, data)
    e = _ok(convert(base, origin.base + "/e_" + fname, "&enrich=yes"))
    p = _ok(convert(base, origin.base + "/p_" + fname))
    de = dataset(base, e["endpoint"])
    dp = dataset(base, p["endpoint"])
    assert de["dataset_summary"]["filetype"] == "excel"
    assert "column_details" not in de
    _assert_plain(dp)
    for k in ("ok", "columns", "rows", "total"):
        assert de[k] == dp[k]


# ---------------------------------------------------------------- scope

def test_enrich_param_on_dataset_query_has_no_effect(gate, origin):
    base = gate()
    origin.set("/query_scope.csv", RICH)
    body = _ok(convert(base, origin.base + "/query_scope.csv"))
    _assert_plain(dataset(base, body["endpoint"], "?enrich=yes"))
    _assert_plain(dataset(base, body["endpoint"]))


def test_enrich_param_on_upload_has_no_effect(gate):
    base = gate()
    payload, ct = multipart([("file", "rich.csv", "text/csv", RICH)])
    r = http_post(base + "/upload?enrich=yes", payload, ct)
    assert r.status == 200, r.body
    _assert_plain(dataset(base, r.json()["endpoint"]))


# ---------------------------------------------------------------- cache

def test_enrich_upgrades_cached_plain_dataset(gate, origin):
    base = gate()
    path = "/upgrade.csv"
    origin.set(path, V1)
    src = origin.base + path
    first = _ok(convert(base, src))
    _assert_plain(dataset(base, first["endpoint"]))
    origin.set(path, V2)
    hits = origin.hit_count(path)
    up = _ok(convert(base, src, "&enrich=yes"))
    assert up["endpoint"] == first["endpoint"]
    assert origin.hit_count(path) == hits + 1
    d = dataset(base, up["endpoint"])
    assert d["rows"] == V2_ROWS
    assert d["dataset_summary"]["row_count"] == 3
    assert d["dataset_summary"]["column_count"] == 3
    assert set(d["column_details"]) == {"name", "qty", "extra"}
    # Stored state was upgraded: a plain cached request still sees metadata.
    origin.set(path, V1)
    again = _ok(convert(base, src))
    d2 = dataset(base, again["endpoint"])
    assert d2["rows"] == V2_ROWS
    assert d2["dataset_summary"]["row_count"] == 3


def test_plain_request_keeps_enriched_state(gate, origin):
    base = gate()
    path = "/keep_enriched.csv"
    origin.set(path, V1)
    src = origin.base + path
    first = _ok(convert(base, src, "&enrich=yes"))
    origin.set(path, V2)
    hits = origin.hit_count(path)
    plain = _ok(convert(base, src))
    assert plain["endpoint"] == first["endpoint"]
    assert origin.hit_count(path) == hits
    d = dataset(base, plain["endpoint"])
    assert d["rows"] == V1_ROWS
    assert d["dataset_summary"]["row_count"] == 2
    assert d["dataset_summary"]["column_count"] == 2
    assert d["column_details"]["qty"]["type"] == "integer"


def test_enrich_on_cached_enriched_dataset(gate, origin):
    base = gate()
    path = "/enriched_twice.csv"
    origin.set(path, V1)
    src = origin.base + path
    first = _ok(convert(base, src, "&enrich=yes"))
    second = _ok(convert(base, src, "&enrich=yes"))
    assert first == second
    d = dataset(base, second["endpoint"])
    assert d["rows"] == V1_ROWS
    assert d["dataset_summary"]["row_count"] == 2


def test_force_enrich_recomputes_metadata(gate, origin):
    base = gate()
    path = "/force_recompute.csv"
    origin.set(path, V1)
    src = origin.base + path
    first = _ok(convert(base, src, "&enrich=yes"))
    origin.set(path, V2)
    forced = _ok(convert(base, src, "&enrich=yes&force"))
    assert forced["endpoint"] == first["endpoint"]
    d = dataset(base, forced["endpoint"])
    assert d["rows"] == V2_ROWS
    assert d["dataset_summary"]["row_count"] == 3
    assert d["dataset_summary"]["column_count"] == 3
    assert d["column_details"]["extra"]["type"] == "text"
    assert d["column_details"]["qty"]["distinct_count"] == 3


def test_cache_disabled_enrich_recomputes(gate, origin):
    base = gate("false")
    path = "/nocache_enrich.csv"
    origin.set(path, V1)
    src = origin.base + path
    _ok(convert(base, src, "&enrich=yes"))
    origin.set(path, V2)
    body = _ok(convert(base, src, "&enrich=yes"))
    d = dataset(base, body["endpoint"])
    assert d["rows"] == V2_ROWS
    assert d["dataset_summary"]["row_count"] == 3


# ---------------------------------------------------------------- errors

def test_enrich_not_tabular_is_json_error(gate, origin):
    base = gate()
    origin.set("/bad_enrich.png", NOT_TABULAR)
    _err(convert(base, origin.base + "/bad_enrich.png", "&enrich=yes"), 400)


def test_enrich_http_error_is_json_error(gate, origin):
    base = gate()
    origin.set("/err500_enrich.csv", b"boom", status=500)
    _err(convert(base, origin.base + "/err500_enrich.csv", "&enrich=yes"), 404)


def test_enrich_missing_source_is_400(gate):
    base = gate()
    _err(http_get(f"{base}/convert?enrich=yes"), 400)


def test_failed_upgrade_keeps_prior_plain_data(gate, origin):
    base = gate()
    path = "/fail_upgrade.csv"
    origin.set(path, V1)
    src = origin.base + path
    first = _ok(convert(base, src))
    origin.set(path, NOT_TABULAR)
    _err(convert(base, src, "&enrich=yes"), 400)
    d = dataset(base, first["endpoint"])
    assert d["rows"] == V1_ROWS
    # A later successful enrich still upgrades.
    origin.set(path, V2)
    _ok(convert(base, src, "&enrich=yes"))
    d = dataset(base, first["endpoint"])
    assert d["rows"] == V2_ROWS
    assert d["dataset_summary"]["row_count"] == 3


@pytest.mark.parametrize("extra", ["&enrich=yes&force", "&force"])
def test_failed_reingest_keeps_enriched_state(gate, origin, extra):
    base = gate()
    path = "/fail_keep_" + ("e" if "enrich" in extra else "p") + ".csv"
    origin.set(path, V1)
    src = origin.base + path
    first = _ok(convert(base, src, "&enrich=yes"))
    origin.set(path, b"boom", status=500)
    _err(convert(base, src, extra), 404)
    origin.set(path, NOT_TABULAR)
    _err(convert(base, src, extra), 400)
    d = dataset(base, first["endpoint"])
    assert d["rows"] == V1_ROWS
    assert d["dataset_summary"]["row_count"] == 2
    assert "column_details" in d
