"""Checkpoint 7: optional dataset enrichment on /convert (enrich=yes)."""
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import sheetgen
from conftest import DATAGATE, ROOT, Datagate, free_port, stop_datagate

# Columns: name (text), age (integer), score (float), note (text with a blank)
CSV_A = (
    b"name,age,score,note\n"
    b"alice,30,1.5,x\n"
    b"bob,25,2.25,\n"
    b"carol,30,1.5,y\n"
    b"dave,41,3.75,x\n"
)
CSV_B = b"city,pop\nParis,2148000\nLyon,513000\n"
SHEET = [["c1", "c2"], ["a", 1], ["b", 2], ["c", 3]]
XLSX = sheetgen.build_xlsx([("Sheet1", SHEET)])
XLS = sheetgen.build_xls([("Sheet1", SHEET)])

META_KEYS = ("dataset_summary", "column_details")
TYPE_LABELS = {"text", "number", "integer", "float"}


class MutableFiles:
    def __init__(self):
        self.lock = threading.Lock()
        self.content = {}
        self.hits = {}

    def set(self, path, body, status=200):
        with self.lock:
            self.content[path] = (status, body)

    def count(self, path):
        with self.lock:
            return self.hits.get(path, 0)


@pytest.fixture(scope="module")
def mfiles():
    store = MutableFiles()

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            with store.lock:
                store.hits[path] = store.hits.get(path, 0) + 1
                status, body = store.content.get(path, (404, b"not found"))
            self.send_response(status)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    store.base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield store
    srv.shutdown()
    srv.server_close()


def launch(cache_value=None):
    env = dict(os.environ)
    for k in ("CACHE_ENABLED",):
        env.pop(k, None)
    if cache_value is not None:
        env["CACHE_ENABLED"] = cache_value
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, str(DATAGATE), "start", "--port", str(port), "--address", "127.0.0.1"],
        cwd=str(ROOT), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"datagate exited early with code {proc.returncode}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return proc, Datagate(port)
        except OSError:
            time.sleep(0.1)
    stop_datagate(proc)
    raise RuntimeError("datagate did not start listening in time")


@pytest.fixture
def server_factory():
    procs = []

    def make(cache_value=None):
        proc, client = launch(cache_value)
        procs.append(proc)
        return client

    yield make
    for p in procs:
        stop_datagate(p)


@pytest.fixture
def dgs(server_factory):
    return server_factory()


def q(source, extra=""):
    s = "source=" + urllib.parse.quote(source, safe="")
    return s + ("&" + extra if extra else "")


def convert(dg, source, extra=""):
    return dg.request("/convert?" + q(source, extra))


def dataset(dg, endpoint, params=None):
    status, _, data = dg.request(endpoint, params)
    assert status == 200, (status, data)
    assert isinstance(data, dict), data
    return data


def assert_error(status, data, expected=None):
    if expected is None:
        assert status >= 400, (status, data)
    else:
        assert status == expected, (status, data)
    assert isinstance(data, dict), data
    assert data.get("ok") is False
    assert isinstance(data.get("error"), str) and data["error"]


def assert_plain(data):
    for k in META_KEYS:
        assert k not in data, data


def serve(mfiles, path, body, status=200):
    mfiles.set(path, body, status)
    return mfiles.base + path


# ---------------------------------------------------------------- trigger

def test_enrich_yes_convert_response_shape(dgs, mfiles):
    src = serve(mfiles, "/e_shape.csv", CSV_A)
    status, _, data = convert(dgs, src, "enrich=yes")
    assert status == 200, data
    assert set(data) == {"ok", "endpoint"}
    assert data["ok"] is True
    assert data["endpoint"].startswith("/datasets/")


def test_enrich_yes_same_endpoint_as_plain(server_factory, mfiles):
    src = serve(mfiles, "/e_same_ep.csv", CSV_A)
    _, _, d1 = convert(server_factory(), src)
    _, _, d2 = convert(server_factory(), src, "enrich=yes")
    assert d1["endpoint"] == d2["endpoint"]


@pytest.mark.parametrize("extra", [
    "", "enrich=", "enrich", "enrich=Yes", "enrich=YES", "enrich=true",
    "enrich=1", "enrich=no", "enrich=%20yes", "enrich=yes%20", "Enrich=yes",
])
def test_non_exact_enrich_values_do_not_enrich(dgs, mfiles, extra):
    path = "/e_off_" + urllib.parse.quote(extra, safe="").replace("%", "_") + ".csv"
    src = serve(mfiles, path, CSV_A)
    status, _, d = convert(dgs, src, extra)
    assert status == 200, d
    data = dataset(dgs, d["endpoint"])
    assert_plain(data)
    assert data["columns"] == ["name", "age", "score", "note"]


# ---------------------------------------------------------------- CSV metadata

def test_enriched_csv_summary(dgs, mfiles):
    src = serve(mfiles, "/e_summary.csv", CSV_A)
    _, _, d = convert(dgs, src, "enrich=yes")
    data = dataset(dgs, d["endpoint"])
    summary = data["dataset_summary"]
    assert isinstance(summary, dict)
    assert isinstance(summary["filetype"], str) and summary["filetype"]
    assert summary["filetype"] != "excel"
    assert summary["row_count"] == 4
    assert summary["column_count"] == 4


def test_enriched_csv_column_details(dgs, mfiles):
    src = serve(mfiles, "/e_details.csv", CSV_A)
    _, _, d = convert(dgs, src, "enrich=yes")
    data = dataset(dgs, d["endpoint"])
    details = data["column_details"]
    assert set(details) == {"name", "age", "score", "note"}
    for col, info in details.items():
        assert info["type"] in TYPE_LABELS, (col, info)
        assert isinstance(info["distinct_count"], int)
        assert isinstance(info["missing_count"], int)
    assert details["name"]["type"] == "text"
    assert details["age"]["type"] == "integer"
    assert details["score"]["type"] == "float"
    assert details["name"]["distinct_count"] == 4
    assert details["age"]["distinct_count"] == 3
    assert details["score"]["distinct_count"] == 3
    assert details["name"]["missing_count"] == 0
    assert details["age"]["missing_count"] == 0
    assert details["note"]["missing_count"] == 1


def test_enriched_rows_columns_total_unchanged(server_factory, mfiles):
    src = serve(mfiles, "/e_unchanged.csv", CSV_A)
    plain = server_factory()
    rich = server_factory()
    _, _, d1 = convert(plain, src)
    _, _, d2 = convert(rich, src, "enrich=yes")
    for params in (None, {"_size": "2", "_offset": "1"}, {"_shape": "objects"},
                   {"_sort": "age"}, {"age__exact": "30"}):
        a = dataset(plain, d1["endpoint"], params)
        b = dataset(rich, d2["endpoint"], params)
        assert_plain(a)
        assert "dataset_summary" in b and "column_details" in b
        for k in ("ok", "columns", "rows", "total"):
            assert a.get(k) == b.get(k), (k, params)
        assert ("total" in a) == ("total" in b)
        assert isinstance(b["query_ms"], (int, float))


def test_enriched_summary_describes_whole_dataset_not_page(dgs, mfiles):
    src = serve(mfiles, "/e_page.csv", CSV_A)
    _, _, d = convert(dgs, src, "enrich=yes")
    data = dataset(dgs, d["endpoint"], {"_size": "1"})
    assert len(data["rows"]) == 1
    assert data["dataset_summary"]["row_count"] == 4
    assert data["dataset_summary"]["column_count"] == 4


def test_enriched_metadata_is_stable_across_queries(dgs, mfiles):
    src = serve(mfiles, "/e_stable.csv", CSV_A)
    _, _, d = convert(dgs, src, "enrich=yes")
    a = dataset(dgs, d["endpoint"])
    b = dataset(dgs, d["endpoint"])
    assert a["dataset_summary"] == b["dataset_summary"]
    assert a["column_details"] == b["column_details"]


def test_non_enriched_csv_omits_metadata(dgs, mfiles):
    src = serve(mfiles, "/e_plain.csv", CSV_A)
    _, _, d = convert(dgs, src)
    assert_plain(dataset(dgs, d["endpoint"]))


# ---------------------------------------------------------------- spreadsheets

@pytest.mark.parametrize("ext,body", [("xlsx", XLSX), ("xls", XLS)])
def test_enriched_spreadsheet_only_summary(dgs, mfiles, ext, body):
    src = serve(mfiles, f"/e_sheet.{ext}", body)
    status, _, d = convert(dgs, src, "enrich=yes")
    assert status == 200, d
    assert set(d) == {"ok", "endpoint"}
    data = dataset(dgs, d["endpoint"])
    assert data["dataset_summary"]["filetype"] == "excel"
    assert "column_details" not in data
    assert data["columns"] == ["c1", "c2"]
    assert data["rows"] == [["a", 1], ["b", 2], ["c", 3]]


@pytest.mark.parametrize("ext,body", [("xlsx", XLSX), ("xls", XLS)])
def test_non_enriched_spreadsheet_omits_metadata(dgs, mfiles, ext, body):
    src = serve(mfiles, f"/e_sheet_plain.{ext}", body)
    _, _, d = convert(dgs, src)
    assert_plain(dataset(dgs, d["endpoint"]))


# ---------------------------------------------------------------- cache

def test_enrich_on_cached_plain_reingests_and_upgrades(dgs, mfiles):
    path = "/e_upgrade.csv"
    src = serve(mfiles, path, CSV_A)
    _, _, d1 = convert(dgs, src)
    assert mfiles.count(path) == 1
    assert_plain(dataset(dgs, d1["endpoint"]))
    mfiles.set(path, CSV_B)
    status, _, d2 = convert(dgs, src, "enrich=yes")
    assert status == 200, d2
    assert d2 == d1
    assert mfiles.count(path) == 2
    data = dataset(dgs, d2["endpoint"])
    assert data["columns"] == ["city", "pop"]
    assert data["rows"] == [["Paris", 2148000], ["Lyon", 513000]]
    # metadata computed from the current source bytes
    assert data["dataset_summary"]["row_count"] == 2
    assert data["dataset_summary"]["column_count"] == 2
    assert set(data["column_details"]) == {"city", "pop"}
    assert data["column_details"]["pop"]["type"] == "integer"


def test_plain_convert_after_enriched_keeps_enrichment(dgs, mfiles):
    path = "/e_keep.csv"
    src = serve(mfiles, path, CSV_A)
    _, _, d1 = convert(dgs, src, "enrich=yes")
    before = dataset(dgs, d1["endpoint"])
    assert "dataset_summary" in before
    status, _, d2 = convert(dgs, src)  # cached, no re-ingestion
    assert status == 200 and d2 == d1
    assert mfiles.count(path) == 1
    after = dataset(dgs, d1["endpoint"])
    assert after["dataset_summary"] == before["dataset_summary"]
    assert after["column_details"] == before["column_details"]


def test_plain_convert_after_plain_stays_plain(dgs, mfiles):
    path = "/e_stayplain.csv"
    src = serve(mfiles, path, CSV_A)
    _, _, d1 = convert(dgs, src)
    _, _, d2 = convert(dgs, src)
    assert d2 == d1
    assert_plain(dataset(dgs, d1["endpoint"]))


def test_enrich_on_cached_enriched_keeps_metadata(dgs, mfiles):
    path = "/e_rich_twice.csv"
    src = serve(mfiles, path, CSV_A)
    _, _, d1 = convert(dgs, src, "enrich=yes")
    status, _, d2 = convert(dgs, src, "enrich=yes")
    assert status == 200 and d2 == d1
    data = dataset(dgs, d1["endpoint"])
    assert data["dataset_summary"]["row_count"] == 4
    assert data["column_details"]["age"]["type"] == "integer"


def test_forced_enrich_recomputes_from_current_bytes(dgs, mfiles):
    path = "/e_force_recompute.csv"
    src = serve(mfiles, path, CSV_A)
    _, _, d1 = convert(dgs, src, "enrich=yes")
    mfiles.set(path, CSV_B)
    status, _, d2 = convert(dgs, src, "force&enrich=yes")
    assert status == 200 and d2 == d1
    assert mfiles.count(path) == 2
    data = dataset(dgs, d1["endpoint"])
    assert data["rows"] == [["Paris", 2148000], ["Lyon", 513000]]
    assert data["dataset_summary"]["row_count"] == 2
    assert data["dataset_summary"]["column_count"] == 2
    assert set(data["column_details"]) == {"city", "pop"}


def test_cache_disabled_enrich_reingests_with_metadata(server_factory, mfiles):
    dg = server_factory("false")
    path = "/e_nocache.csv"
    src = serve(mfiles, path, CSV_A)
    _, _, d1 = convert(dg, src, "enrich=yes")
    mfiles.set(path, CSV_B)
    _, _, d2 = convert(dg, src, "enrich=yes")
    assert d2 == d1
    assert mfiles.count(path) == 2
    data = dataset(dg, d1["endpoint"])
    assert data["dataset_summary"]["row_count"] == 2
    assert set(data["column_details"]) == {"city", "pop"}


def test_enrich_upgrade_csv_to_spreadsheet_drops_column_details(dgs, mfiles):
    path = "/e_switch.bin"
    src = serve(mfiles, path, CSV_A)
    _, _, d1 = convert(dgs, src, "enrich=yes")
    assert "column_details" in dataset(dgs, d1["endpoint"])
    mfiles.set(path, XLSX)
    status, _, d2 = convert(dgs, src, "force&enrich=yes")
    assert status == 200, d2
    data = dataset(dgs, d1["endpoint"])
    assert data["dataset_summary"]["filetype"] == "excel"
    assert "column_details" not in data


# ---------------------------------------------------------------- errors

@pytest.mark.parametrize("status_code,body,expected", [
    (500, b"boom", 404),
    (200, b"", 400),
    (200, b"a,b,c\n", 400),
])
def test_enrich_failure_returns_standard_error(dgs, mfiles, status_code, body, expected):
    src = serve(mfiles, f"/e_fail_{status_code}_{len(body)}.csv", body, status_code)
    status, _, data = convert(dgs, src, "enrich=yes")
    assert_error(status, data, expected)


def test_enrich_failure_on_cached_plain_keeps_prior_dataset(dgs, mfiles):
    path = "/e_fail_upgrade.csv"
    src = serve(mfiles, path, CSV_A)
    _, _, d1 = convert(dgs, src)
    mfiles.set(path, b"boom", status=500)
    status, _, data = convert(dgs, src, "enrich=yes")
    assert_error(status, data, 404)
    after = dataset(dgs, d1["endpoint"])
    assert after["columns"] == ["name", "age", "score", "note"]
    assert len(after["rows"]) == 4
    # After the source recovers, enrichment still upgrades the dataset.
    mfiles.set(path, CSV_B)
    status, _, d3 = convert(dgs, src, "enrich=yes")
    assert status == 200, d3
    data = dataset(dgs, d1["endpoint"])
    assert data["dataset_summary"]["row_count"] == 2


def test_forced_enrich_failure_keeps_enriched_dataset(dgs, mfiles):
    path = "/e_fail_keep_rich.csv"
    src = serve(mfiles, path, CSV_A)
    _, _, d1 = convert(dgs, src, "enrich=yes")
    before = dataset(dgs, d1["endpoint"])
    mfiles.set(path, b"a,b,c\n")
    status, _, data = convert(dgs, src, "force&enrich=yes")
    assert_error(status, data, 400)
    after = dataset(dgs, d1["endpoint"])
    assert after["rows"] == before["rows"]
    assert after["dataset_summary"] == before["dataset_summary"]
    assert after["column_details"] == before["column_details"]


def test_failed_enrich_is_not_cached(dgs, mfiles):
    path = "/e_fail_first.csv"
    src = serve(mfiles, path, b"boom", 500)
    status, _, data = convert(dgs, src, "enrich=yes")
    assert_error(status, data, 404)
    mfiles.set(path, CSV_A)
    status, _, d2 = convert(dgs, src, "enrich=yes")
    assert status == 200, d2
    data = dataset(dgs, d2["endpoint"])
    assert data["dataset_summary"]["row_count"] == 4


# ---------------------------------------------------------------- scope

def test_upload_is_not_enriched(dgs):
    boundary = "----dgboundary7"
    body = (
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="enrich"\r\n\r\n'
        "yes\r\n"
        f"--{boundary}\r\n"
        'Content-Disposition: form-data; name="file"; filename="u.csv"\r\n'
        "Content-Type: text/csv\r\n\r\n"
    ).encode() + CSV_A + f"\r\n--{boundary}--\r\n".encode()
    import urllib.request
    req = urllib.request.Request(
        dgs.base + "/upload", data=body, method="POST",
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    import json
    d = json.loads(raw.decode("utf-8"))
    assert status == 200, d
    assert_plain(dataset(dgs, d["endpoint"]))
