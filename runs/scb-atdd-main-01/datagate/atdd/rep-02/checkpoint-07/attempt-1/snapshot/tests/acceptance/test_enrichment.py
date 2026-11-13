"""Acceptance tests: optional dataset enrichment on /convert (`enrich=yes`)."""

import io
import itertools
import json
import os
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import DATA_DIR, ENTRY, PROJECT_ROOT, _stop, _wait_ready, free_port

_counter = itertools.count(1)

# id: integer, price: float, name: text (3 distinct of 4), qty: integer with 1 missing,
# note: text with 2 missing
TYPED_CSV = (
    b"id,price,name,qty,note\n"
    b"1,1.5,alpha,5,x\n"
    b"2,2.25,beta,,\n"
    b"3,3.75,alpha,7,y\n"
    b"4,4.5,gamma,9,\n"
)
TYPED_ROWS = [
    [1, 1.5, "alpha", 5, "x"],
    [2, 2.25, "beta", "", ""],
    [3, 3.75, "alpha", 7, "y"],
    [4, 4.5, "gamma", 9, ""],
]
CSV_V1 = b"id,name\n1,alpha\n2,beta\n"
CSV_V2 = b"id,name,score\n10,gamma,1.5\n20,delta,2.5\n30,epsilon,3.5\n"
ROWS_V1 = [[1, "alpha"], [2, "beta"]]
ROWS_V2 = [[10, "gamma", 1.5], [20, "delta", 2.5], [30, "epsilon", 3.5]]
TYPE_LABELS = {"text", "number", "integer", "float"}
META_KEYS = ("dataset_summary", "column_details")


# ---------------------------------------------------------------- origin

class Origin:
    def __init__(self):
        self.content = {}
        self.hits = {}
        self.lock = threading.Lock()
        origin = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                path = urllib.parse.urlsplit(self.path).path
                with origin.lock:
                    origin.hits[path] = origin.hits.get(path, 0) + 1
                    status, body, ctype = origin.content.get(
                        path, (404, b"not found", "text/plain"))
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def new(self, body, status=200, ext="csv", ctype="text/csv"):
        path = f"/enrich_{next(_counter)}.{ext}"
        self.set(path, body, status, ctype)
        return path, self.base + path

    def set(self, path, body, status=200, ctype="text/csv"):
        with self.lock:
            self.content[path] = (status, body, ctype)

    def hit_count(self, path):
        with self.lock:
            return self.hits.get(path, 0)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(scope="module")
def origin():
    o = Origin()
    yield o
    o.close()


# ---------------------------------------------------------------- server

class DG:
    def __init__(self, proc, port):
        self.proc = proc
        self.base = f"http://127.0.0.1:{port}"

    def request(self, method, path, query="", body=None, headers=None, timeout=20):
        url = self.base + path + (("?" + query) if query else "")
        req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw, status = resp.read(), resp.status
        except urllib.error.HTTPError as e:
            raw, status = e.read(), e.code
        try:
            data = json.loads(raw.decode("utf-8")) if raw else None
        except (ValueError, UnicodeDecodeError):
            data = None
        return status, data

    def convert(self, source, extra=""):
        q = "source=" + urllib.parse.quote(source, safe="")
        if extra:
            q += "&" + extra
        return self.request("GET", "/convert", q)

    def convert_ok(self, source, extra=""):
        status, data = self.convert(source, extra)
        assert status == 200, data
        assert data == {"ok": True, "endpoint": data["endpoint"]}
        assert isinstance(data["endpoint"], str) and "/datasets/" in data["endpoint"]
        return data["endpoint"]

    def dataset(self, endpoint, params=None):
        q = urllib.parse.urlencode(params) if params else ""
        status, data = self.request("GET", endpoint, q)
        assert status == 200, data
        return data

    def upload(self, content, query=""):
        boundary = "----enrichBoundaryX81ka"
        out = io.BytesIO()
        out.write(f"--{boundary}\r\n".encode())
        out.write(b'Content-Disposition: form-data; name="file"; filename="d.csv"\r\n')
        out.write(b"Content-Type: text/csv\r\n\r\n")
        out.write(content)
        out.write(f"\r\n--{boundary}--\r\n".encode())
        body = out.getvalue()
        return self.request("POST", "/upload", query, body=body, headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "Content-Length": str(len(body))})


SETTINGS = ("MAX_SOURCE_SIZE", "ORIGIN_ALLOWLIST", "REQUIRE_TLS", "STORAGE_DIR",
            "CACHE_ENABLED", "DATAGATE_CONFIG")


def spawn(env_settings=None):
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    for k in SETTINGS:
        env.pop(k, None)
    env.update(env_settings or {})
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, str(ENTRY), "start", "--port", str(port), "--address", "127.0.0.1"],
        cwd=str(PROJECT_ROOT), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, env=env)
    dg = DG(proc, port)
    if not _wait_ready(proc, dg.base):
        _stop(proc)
        pytest.fail("datagate did not start")
    return dg


@pytest.fixture(scope="module")
def dg():
    d = spawn()
    yield d
    _stop(d.proc)


@pytest.fixture
def run_server():
    procs = []

    def _run(env=None):
        d = spawn(env)
        procs.append(d.proc)
        return d

    yield _run
    for p in procs:
        _stop(p)


def assert_not_enriched(data):
    for k in META_KEYS:
        assert k not in data, f"non-enriched response must omit {k}: {data}"


def assert_error(status, data, low=400):
    assert status >= low, data
    assert isinstance(data, dict), "error body must be JSON"
    assert data.get("ok") is False
    assert isinstance(data.get("error"), str) and data["error"]


# ---------------------------------------------------------------- trigger

def test_enrich_yes_success_response_shape(dg, origin):
    _, src = origin.new(TYPED_CSV)
    status, data = dg.convert(src, "enrich=yes")
    assert status == 200, data
    assert set(data.keys()) == {"ok", "endpoint"}
    assert data["ok"] is True


def test_enriched_endpoint_same_as_plain(dg, origin):
    _, src = origin.new(TYPED_CSV)
    plain = dg.convert_ok(src)
    enriched = dg.convert_ok(src, "enrich=yes")
    assert plain == enriched


def test_enriched_csv_summary(dg, origin):
    _, src = origin.new(TYPED_CSV)
    data = dg.dataset(dg.convert_ok(src, "enrich=yes"))
    summary = data["dataset_summary"]
    assert isinstance(summary, dict)
    assert isinstance(summary["filetype"], str) and summary["filetype"]
    assert summary["filetype"] != "excel"
    assert summary["row_count"] == 4
    assert summary["column_count"] == 5


def test_enriched_csv_column_details(dg, origin):
    _, src = origin.new(TYPED_CSV)
    data = dg.dataset(dg.convert_ok(src, "enrich=yes"))
    details = data["column_details"]
    assert isinstance(details, dict)
    assert set(details.keys()) == {"id", "price", "name", "qty", "note"}
    for col, d in details.items():
        assert d["type"] in TYPE_LABELS, (col, d)
        assert isinstance(d["distinct_count"], int)
        assert isinstance(d["missing_count"], int)
    assert details["id"]["type"] == "integer"
    assert details["id"]["distinct_count"] == 4
    assert details["id"]["missing_count"] == 0
    assert details["price"]["type"] == "float"
    assert details["price"]["distinct_count"] == 4
    assert details["price"]["missing_count"] == 0
    assert details["name"]["type"] == "text"
    assert details["name"]["distinct_count"] == 3
    assert details["name"]["missing_count"] == 0
    assert details["qty"]["type"] == "integer"
    assert details["qty"]["missing_count"] == 1
    assert details["note"]["type"] == "text"
    assert details["note"]["missing_count"] == 2


def test_enriched_core_fields_unchanged(dg, origin):
    _, src_a = origin.new(TYPED_CSV)
    _, src_b = origin.new(TYPED_CSV)
    plain = dg.dataset(dg.convert_ok(src_a))
    rich = dg.dataset(dg.convert_ok(src_b, "enrich=yes"))
    assert rich["ok"] is True
    assert rich["columns"] == plain["columns"] == ["id", "price", "name", "qty", "note"]
    assert rich["rows"] == plain["rows"] == TYPED_ROWS
    assert rich["total"] == plain["total"] == 4
    assert isinstance(rich["query_ms"], (int, float))
    assert set(rich.keys()) == set(plain.keys()) | set(META_KEYS)


def test_enriched_query_controls_still_work(dg, origin):
    _, src = origin.new(TYPED_CSV)
    ep = dg.convert_ok(src, "enrich=yes")
    data = dg.dataset(ep, {"name__exact": "alpha", "_sort_desc": "id", "_size": "1"})
    assert data["rows"] == [[3, 3.75, "alpha", 7, "y"]]
    assert data["total"] == 2
    assert "dataset_summary" in data and "column_details" in data
    objs = dg.dataset(ep, {"_shape": "objects", "_size": "1"})
    assert objs["rows"] == [{"rowid": 1, "id": 1, "price": 1.5, "name": "alpha",
                             "qty": 5, "note": "x"}]
    assert "dataset_summary" in objs


def test_non_enriched_omits_metadata(dg, origin):
    _, src = origin.new(TYPED_CSV)
    data = dg.dataset(dg.convert_ok(src))
    assert_not_enriched(data)
    assert data["rows"] == TYPED_ROWS


@pytest.mark.parametrize("extra", [
    "enrich=no", "enrich=YES", "enrich=Yes", "enrich=true", "enrich=1", "enrich=on",
    "enrich=", "enrich", "enrich=yes%20", "enrich=%20yes", "enrich=y", "enrich=yess",
    "Enrich=yes", "ENRICH=yes",
])
def test_only_exact_yes_enables(dg, origin, extra):
    _, src = origin.new(TYPED_CSV)
    ep = dg.convert_ok(src, extra)
    data = dg.dataset(ep)
    assert_not_enriched(data)
    assert data["rows"] == TYPED_ROWS


# ---------------------------------------------------------------- spreadsheets

@pytest.mark.parametrize("name", ["people.xlsx", "people.xls"])
def test_enriched_spreadsheet_summary_only(dg, origin, name):
    body = (DATA_DIR / name).read_bytes()
    ext = name.rsplit(".", 1)[1]
    _, src = origin.new(body, ext=ext, ctype="application/octet-stream")
    data = dg.dataset(dg.convert_ok(src, "enrich=yes"))
    assert data["dataset_summary"]["filetype"] == "excel"
    assert "column_details" not in data
    assert data["columns"] == ["city", "name", "age"]
    assert data["rows"] == [["Paris", "Alice", 30], ["Lyon", "Bob", 25], ["Nice", "Carol", 41]]
    assert data["total"] == 3


@pytest.mark.parametrize("name", ["people.xlsx", "people.xls"])
def test_non_enriched_spreadsheet_omits_metadata(dg, origin, name):
    body = (DATA_DIR / name).read_bytes()
    ext = name.rsplit(".", 1)[1]
    _, src = origin.new(body, ext=ext, ctype="application/octet-stream")
    assert_not_enriched(dg.dataset(dg.convert_ok(src)))


# ---------------------------------------------------------------- cache interplay

def test_enrich_upgrades_cached_plain_dataset(dg, origin):
    path, src = origin.new(CSV_V1)
    ep = dg.convert_ok(src)
    assert origin.hit_count(path) == 1
    assert_not_enriched(dg.dataset(ep))
    origin.set(path, CSV_V2)
    assert dg.convert_ok(src, "enrich=yes") == ep
    assert origin.hit_count(path) == 2, "enrich=yes on plain cached dataset must re-ingest"
    data = dg.dataset(ep)
    assert data["rows"] == ROWS_V2
    assert data["dataset_summary"]["row_count"] == 3
    assert data["dataset_summary"]["column_count"] == 3
    assert set(data["column_details"]) == {"id", "name", "score"}
    assert data["column_details"]["score"]["type"] == "float"


def test_plain_convert_keeps_enriched_state(dg, origin):
    path, src = origin.new(CSV_V1)
    ep = dg.convert_ok(src, "enrich=yes")
    hits = origin.hit_count(path)
    assert dg.convert_ok(src) == ep
    assert origin.hit_count(path) == hits, "plain convert on cached dataset must use cache"
    data = dg.dataset(ep)
    assert data["rows"] == ROWS_V1
    assert data["dataset_summary"]["row_count"] == 2
    assert set(data["column_details"]) == {"id", "name"}


def test_enrich_on_enriched_cached_dataset_stays_enriched(dg, origin):
    path, src = origin.new(CSV_V1)
    ep = dg.convert_ok(src, "enrich=yes")
    assert dg.convert_ok(src, "enrich=yes") == ep
    data = dg.dataset(ep)
    assert data["rows"] == ROWS_V1
    assert data["dataset_summary"]["row_count"] == 2
    assert "column_details" in data


def test_forced_enriched_reingestion_recomputes_metadata(dg, origin):
    path, src = origin.new(CSV_V1)
    ep = dg.convert_ok(src, "enrich=yes")
    first = dg.dataset(ep)
    assert first["dataset_summary"]["row_count"] == 2
    origin.set(path, CSV_V2)
    assert dg.convert_ok(src, "enrich=yes&force") == ep
    data = dg.dataset(ep)
    assert data["rows"] == ROWS_V2
    assert data["dataset_summary"]["row_count"] == 3
    assert data["dataset_summary"]["column_count"] == 3
    assert set(data["column_details"]) == {"id", "name", "score"}
    assert data["column_details"]["name"]["type"] == "text"
    assert data["column_details"]["name"]["distinct_count"] == 3


def test_cache_disabled_enrich_reflects_current_source(run_server, origin):
    d = run_server({"CACHE_ENABLED": "false"})
    path, src = origin.new(CSV_V1)
    ep = d.convert_ok(src, "enrich=yes")
    assert d.dataset(ep)["dataset_summary"]["row_count"] == 2
    origin.set(path, CSV_V2)
    assert d.convert_ok(src, "enrich=yes") == ep
    data = d.dataset(ep)
    assert data["rows"] == ROWS_V2
    assert data["dataset_summary"]["row_count"] == 3


# ---------------------------------------------------------------- scope of `enrich`

def test_enrich_param_on_dataset_query_has_no_effect(dg, origin):
    _, src = origin.new(CSV_V1)
    ep = dg.convert_ok(src)
    status, data = dg.request("GET", ep, "enrich=yes")
    if status == 200:
        assert_not_enriched(data)
        assert data["rows"] == ROWS_V1
    else:
        assert_error(status, data)
    # stored state is not upgraded by the query
    assert_not_enriched(dg.dataset(ep))


def test_enrich_param_on_upload_has_no_effect(dg):
    content = b"k,v\nenrich_up_a,1\nenrich_up_b,2\n"
    status, data = dg.upload(content, "enrich=yes")
    assert status == 200, data
    assert set(data.keys()) == {"ok", "endpoint"}
    assert_not_enriched(dg.dataset(data["endpoint"]))


# ---------------------------------------------------------------- errors

def test_enrich_fetch_failure_returns_json_error(dg, origin):
    _, src = origin.new(b"missing", status=404, ctype="text/plain")
    status, data = dg.convert(src, "enrich=yes")
    assert_error(status, data)


def test_enrich_non_tabular_returns_json_error(dg, origin):
    _, src = origin.new(b'{"a": 1}', ctype="application/json")
    status, data = dg.convert(src, "enrich=yes")
    assert_error(status, data, low=400)
    assert status < 500


def test_failed_enrich_upgrade_keeps_previous_dataset(dg, origin):
    path, src = origin.new(CSV_V1)
    ep = dg.convert_ok(src)
    origin.set(path, b"gone", status=404, ctype="text/plain")
    status, data = dg.convert(src, "enrich=yes")
    assert_error(status, data)
    after = dg.dataset(ep)
    assert after["rows"] == ROWS_V1
    assert_not_enriched(after)


def test_failed_enrich_refresh_keeps_enriched_dataset(dg, origin):
    path, src = origin.new(CSV_V1)
    ep = dg.convert_ok(src, "enrich=yes")
    origin.set(path, b"gone", status=404, ctype="text/plain")
    status, data = dg.convert(src, "enrich=yes&force")
    assert_error(status, data)
    after = dg.dataset(ep)
    assert after["rows"] == ROWS_V1
    assert after["dataset_summary"]["row_count"] == 2
    assert "column_details" in after


# ---------------------------------------------------------------- persistence

def test_enriched_state_survives_restart(run_server, origin, tmp_path):
    store = tmp_path / "enrich_store"
    _, src = origin.new(TYPED_CSV)
    d1 = run_server({"STORAGE_DIR": str(store)})
    ep = d1.convert_ok(src, "enrich=yes")
    before = d1.dataset(ep)
    _stop(d1.proc)
    d2 = run_server({"STORAGE_DIR": str(store)})
    after = d2.dataset(ep)
    assert after["rows"] == TYPED_ROWS
    assert after["dataset_summary"] == before["dataset_summary"]
    assert after["column_details"] == before["column_details"]


def test_plain_state_survives_restart_without_metadata(run_server, origin, tmp_path):
    store = tmp_path / "plain_store"
    _, src = origin.new(TYPED_CSV)
    d1 = run_server({"STORAGE_DIR": str(store)})
    ep = d1.convert_ok(src)
    _stop(d1.proc)
    d2 = run_server({"STORAGE_DIR": str(store)})
    after = d2.dataset(ep)
    assert after["rows"] == TYPED_ROWS
    assert_not_enriched(after)
