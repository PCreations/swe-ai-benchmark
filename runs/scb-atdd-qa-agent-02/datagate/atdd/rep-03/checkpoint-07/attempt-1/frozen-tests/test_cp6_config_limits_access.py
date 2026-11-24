"""Checkpoint 6: configuration, size limits, origin allowlist, TLS endpoints, storage."""
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import DATAGATE, ROOT, Datagate, free_port, stop_datagate

SETTINGS = ("DATAGATE_CONFIG", "MAX_SOURCE_SIZE", "ORIGIN_ALLOWLIST",
            "REQUIRE_TLS", "STORAGE_DIR", "CACHE_ENABLED")

# Exactly 30 bytes of CSV.
CSV30 = b"name,age\nalice,30\nbob,25\nc,10\n"
assert len(CSV30) == 30
CSV_BIG = b"n,label\n" + b"".join(f"{i},item{i}\n".encode() for i in range(1, 2001))

FILES = {
    "/thirty.csv": CSV30,
    "/big.csv": CSV_BIG,
    "/people.csv": b"name,age,city\nAlice,30,Portland\nBob,25,Seattle\n",
    "/small.csv": b"a,b\n1,2\n",
}

BOUNDARY = "----datagateCp6Boundary"


# ---------------------------------------------------------------- helpers

@pytest.fixture(scope="module")
def src():
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            path = urllib.parse.urlsplit(self.path).path
            body = FILES.get(path)
            if body is None:
                self.send_response(404)
                body = b"not found"
            else:
                self.send_response(200)
                self.send_header("Content-Type", "text/csv")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def make_env(tmp_path, env=None, config=None, storage=True):
    e = dict(os.environ)
    for k in SETTINGS:
        e.pop(k, None)
    if storage:
        e["STORAGE_DIR"] = str(tmp_path / "storage")
    if config is not None:
        cfg = tmp_path / "datagate.conf"
        cfg.write_text(config, encoding="utf-8")
        e["DATAGATE_CONFIG"] = str(cfg)
    for k, v in (env or {}).items():
        if v is None:
            e.pop(k, None)
        else:
            e[k] = v
    return e


def launch(env):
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
def server(tmp_path):
    procs = []

    def make(env=None, config=None, storage=True):
        proc, client = launch(make_env(tmp_path, env, config, storage))
        procs.append(proc)
        client.proc = proc
        return client

    yield make
    for p in procs:
        stop_datagate(p)


def expect_startup_failure(tmp_path, env=None, config=None):
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, str(DATAGATE), "start", "--port", str(port), "--address", "127.0.0.1"],
        cwd=str(ROOT), env=make_env(tmp_path, env, config),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
    )
    try:
        code = proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        stop_datagate(proc)
        pytest.fail("datagate kept running despite invalid configuration")
    assert code != 0


def convert(dg, source, headers=None):
    return dg.request("/convert?source=" + urllib.parse.quote(source, safe=""),
                      headers=headers)


def multipart(content, field="file", filename="data.csv"):
    out = f"--{BOUNDARY}\r\n".encode()
    out += f'Content-Disposition: form-data; name="{field}"; filename="{filename}"\r\n'.encode()
    out += b"Content-Type: application/octet-stream\r\n\r\n" + content + b"\r\n"
    out += f"--{BOUNDARY}--\r\n".encode()
    return out


def upload(dg, content, headers=None):
    import json
    import urllib.error
    import urllib.request
    h = {"Content-Type": f"multipart/form-data; boundary={BOUNDARY}"}
    h.update(headers or {})
    req = urllib.request.Request(dg.base + "/upload", data=multipart(content),
                                 method="POST", headers=h)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            status, body = resp.status, resp.read()
    except urllib.error.HTTPError as e:
        status, body = e.code, e.read()
    try:
        data = json.loads(body.decode("utf-8")) if body else None
    except ValueError:
        data = None
    return status, data


def assert_error(status, data, expected):
    assert status == expected, (status, data)
    assert isinstance(data, dict), data
    assert data.get("ok") is False, data
    assert isinstance(data.get("error"), str) and data["error"], data


def assert_ok_endpoint(status, data):
    assert status == 200, (status, data)
    assert data["ok"] is True
    return data["endpoint"]


# ---------------------------------------------------------------- MAX_SOURCE_SIZE

def test_convert_size_equal_to_limit_accepted(server, src):
    dg = server({"MAX_SOURCE_SIZE": "30"})
    status, _, data = convert(dg, src + "/thirty.csv")
    ep = assert_ok_endpoint(status, data)
    status, _, rows = dg.request(ep)
    assert status == 200 and rows["total"] == 3


def test_convert_size_over_limit_rejected(server, src):
    dg = server({"MAX_SOURCE_SIZE": "29"})
    status, _, data = convert(dg, src + "/thirty.csv")
    assert_error(status, data, 400)


def test_upload_size_equal_to_limit_accepted(server):
    dg = server({"MAX_SOURCE_SIZE": "30"})
    status, data = upload(dg, CSV30)
    ep = assert_ok_endpoint(status, data)
    status, _, rows = dg.request(ep)
    assert status == 200 and rows["rows"][0] == ["alice", 30]


def test_upload_size_over_limit_rejected(server):
    dg = server({"MAX_SOURCE_SIZE": "29"})
    status, data = upload(dg, CSV30)
    assert_error(status, data, 400)


def test_size_unset_means_no_limit(server, src):
    dg = server()
    status, _, data = convert(dg, src + "/big.csv")
    assert_ok_endpoint(status, data)
    status, data = upload(dg, CSV_BIG)
    assert_ok_endpoint(status, data)


def test_size_limit_from_config_file(server, src):
    dg = server(config="# limits\n\nMAX_SOURCE_SIZE=29\n")
    status, _, data = convert(dg, src + "/thirty.csv")
    assert_error(status, data, 400)
    status, data = upload(dg, CSV30)
    assert_error(status, data, 400)


def test_env_overrides_config_file(server, src):
    dg = server({"MAX_SOURCE_SIZE": "30"}, config="MAX_SOURCE_SIZE=10\n")
    status, _, data = convert(dg, src + "/thirty.csv")
    assert_ok_endpoint(status, data)
    status, data = upload(dg, CSV30)
    assert_ok_endpoint(status, data)


def test_oversize_source_not_stored(server, src):
    dg = server({"MAX_SOURCE_SIZE": "29"})
    status, _, data = convert(dg, src + "/thirty.csv")
    assert_error(status, data, 400)
    # Server keeps working for sources within the limit afterwards
    # (people.csv is 47 bytes, so it would itself exceed the 29-byte limit).
    status, _, data = convert(dg, src + "/small.csv")
    ep = assert_ok_endpoint(status, data)
    status, _, rows = dg.request(ep)
    assert status == 200 and rows["rows"] == [[1, 2]]


# ---------------------------------------------------------------- startup config errors

def test_invalid_max_size_fails_startup(tmp_path):
    expect_startup_failure(tmp_path, env={"MAX_SOURCE_SIZE": "abc"})


def test_invalid_max_size_in_config_fails_startup(tmp_path):
    expect_startup_failure(tmp_path, config="MAX_SOURCE_SIZE=lots\n")


def test_invalid_require_tls_fails_startup(tmp_path):
    expect_startup_failure(tmp_path, env={"REQUIRE_TLS": "maybe"})


def test_invalid_boolean_in_config_fails_startup(tmp_path):
    expect_startup_failure(tmp_path, config="CACHE_ENABLED=sometimes\n")


def test_missing_config_file_fails_startup(tmp_path):
    expect_startup_failure(tmp_path, env={"DATAGATE_CONFIG": str(tmp_path / "nope.conf")})


def test_malformed_config_line_fails_startup(tmp_path):
    expect_startup_failure(tmp_path, config="this line has no equals sign\n")


# ---------------------------------------------------------------- ORIGIN_ALLOWLIST

ALLOW = {"ORIGIN_ALLOWLIST": "example.com,trusted.org"}


def test_allowlist_missing_referer_403(server, src):
    dg = server(ALLOW)
    status, _, data = convert(dg, src + "/people.csv")
    assert_error(status, data, 403)


@pytest.mark.parametrize("referer", [
    "http://example.com/page",
    "https://www.example.com/a/b?c=d",
    "http://deep.sub.example.com:8080/",
    "https://EXAMPLE.COM/",
    "https://app.Trusted.Org/x",
])
def test_allowlist_accepts_matching_referer(server, src, referer):
    dg = server(ALLOW)
    status, _, data = convert(dg, src + "/people.csv", headers={"Referer": referer})
    ep = assert_ok_endpoint(status, data)
    status, _, rows = dg.request(ep, headers={"Referer": referer})
    assert status == 200 and rows["ok"] is True


@pytest.mark.parametrize("referer", [
    "http://badexample.com/",
    "http://example.com.evil.net/",
    "http://example.org/",
    "http://nottrusted.org/",
    "not a url",
])
def test_allowlist_rejects_non_matching_referer(server, src, referer):
    dg = server(ALLOW)
    status, _, data = convert(dg, src + "/people.csv", headers={"Referer": referer})
    assert_error(status, data, 403)


def test_allowlist_checked_before_routing(server):
    dg = server(ALLOW)
    status, _, data = dg.request("/no/such/path")
    assert_error(status, data, 403)
    status, _, data = dg.request("/datasets/doesnotexist",
                                 headers={"Referer": "http://evil.net/"})
    assert_error(status, data, 403)
    # With an allowed referer routing proceeds normally.
    status, _, data = dg.request("/no/such/path", headers={"Referer": "http://example.com/"})
    assert_error(status, data, 404)


def test_allowlist_applies_to_upload(server):
    dg = server(ALLOW)
    status, data = upload(dg, CSV30)
    assert_error(status, data, 403)
    status, data = upload(dg, CSV30, headers={"Referer": "http://evil.net/"})
    assert_error(status, data, 403)
    status, data = upload(dg, CSV30, headers={"Referer": "https://example.com/"})
    assert_ok_endpoint(status, data)


def test_allowlist_from_config_file(server, src):
    dg = server(config="ORIGIN_ALLOWLIST=example.com\n")
    status, _, data = convert(dg, src + "/people.csv")
    assert_error(status, data, 403)
    status, _, data = convert(dg, src + "/people.csv",
                              headers={"Referer": "http://example.com/"})
    assert_ok_endpoint(status, data)


def test_no_allowlist_allows_all(server, src):
    dg = server()
    status, _, data = convert(dg, src + "/people.csv")
    assert_ok_endpoint(status, data)
    status, _, data = convert(dg, src + "/people.csv", headers={"Referer": "http://evil.net/"})
    assert_ok_endpoint(status, data)


# ---------------------------------------------------------------- REQUIRE_TLS

def test_require_tls_false_relative_endpoints(server, src):
    dg = server({"REQUIRE_TLS": "false"})
    status, _, data = convert(dg, src + "/people.csv")
    assert re.fullmatch(r"/datasets/[^/?#]+", assert_ok_endpoint(status, data))
    status, data = upload(dg, CSV30)
    assert re.fullmatch(r"/datasets/[^/?#]+", assert_ok_endpoint(status, data))


def test_require_tls_default_relative(server, src):
    dg = server()
    status, _, data = convert(dg, src + "/people.csv")
    assert assert_ok_endpoint(status, data).startswith("/datasets/")


HTTPS_RE = r"https://data\.example\.test/datasets/([^/?#]+)"


def test_require_tls_true_convert_absolute(server, src):
    dg = server({"REQUIRE_TLS": "true"})
    status, _, data = convert(dg, src + "/people.csv", headers={"Host": "data.example.test"})
    m = re.fullmatch(HTTPS_RE, assert_ok_endpoint(status, data))
    assert m, data
    status, _, rows = dg.request("/datasets/" + m.group(1))
    assert status == 200 and rows["columns"] == ["name", "age", "city"]


def test_require_tls_true_upload_absolute(server):
    dg = server({"REQUIRE_TLS": "true"})
    status, data = upload(dg, CSV30, headers={"Host": "data.example.test"})
    m = re.fullmatch(HTTPS_RE, assert_ok_endpoint(status, data))
    assert m, data
    status, _, rows = dg.request("/datasets/" + m.group(1))
    assert status == 200 and rows["total"] == 3


def test_require_tls_uses_request_host_with_port(server, src):
    dg = server({"REQUIRE_TLS": "yes"})
    status, _, data = convert(dg, src + "/people.csv")
    ep = assert_ok_endpoint(status, data)
    m = re.fullmatch(rf"https://127\.0\.0\.1:{dg.port}/datasets/([^/?#]+)", ep)
    assert m, ep


@pytest.mark.parametrize("value", [" TRUE ", "On", "1", "Yes"])
def test_require_tls_boolean_parsing(server, src, value):
    dg = server({"REQUIRE_TLS": value})
    status, _, data = convert(dg, src + "/people.csv", headers={"Host": "data.example.test"})
    assert re.fullmatch(HTTPS_RE, assert_ok_endpoint(status, data)), data


@pytest.mark.parametrize("value", [" off ", "NO", "0", "False"])
def test_require_tls_false_values(server, src, value):
    dg = server({"REQUIRE_TLS": value})
    status, _, data = convert(dg, src + "/people.csv", headers={"Host": "data.example.test"})
    assert assert_ok_endpoint(status, data).startswith("/datasets/")


def test_require_tls_from_config_file(server, src):
    dg = server(config="# tls\nREQUIRE_TLS=on\n")
    status, _, data = convert(dg, src + "/people.csv", headers={"Host": "data.example.test"})
    assert re.fullmatch(HTTPS_RE, assert_ok_endpoint(status, data)), data


def test_env_require_tls_overrides_config(server, src):
    dg = server({"REQUIRE_TLS": "off"}, config="REQUIRE_TLS=on\n")
    status, _, data = convert(dg, src + "/people.csv", headers={"Host": "data.example.test"})
    assert assert_ok_endpoint(status, data).startswith("/datasets/")


# ---------------------------------------------------------------- STORAGE_DIR

def test_storage_dir_created_if_missing(server, tmp_path):
    target = tmp_path / "nested" / "store"
    assert not target.exists()
    server({"STORAGE_DIR": str(target)})
    assert target.is_dir()


def test_storage_dir_from_config_file(server, tmp_path):
    target = tmp_path / "cfgstore"
    server(config=f"STORAGE_DIR={target}\n", storage=False)
    assert target.is_dir()


def test_converted_dataset_survives_restart(server, src, tmp_path):
    store = str(tmp_path / "persist")
    dg = server({"STORAGE_DIR": store})
    status, _, data = convert(dg, src + "/people.csv")
    ep = assert_ok_endpoint(status, data)
    status, _, before = dg.request(ep, {"_shape": "objects"})
    assert status == 200
    stop_datagate(dg.proc)

    dg2 = server({"STORAGE_DIR": store})
    status, _, after = dg2.request(ep, {"_shape": "objects"})
    assert status == 200, after
    assert after["columns"] == before["columns"]
    assert after["rows"] == before["rows"]
    assert after["total"] == before["total"]


def test_uploaded_dataset_survives_restart(server, tmp_path):
    store = str(tmp_path / "persist")
    dg = server({"STORAGE_DIR": store})
    status, data = upload(dg, CSV30)
    ep = assert_ok_endpoint(status, data)
    stop_datagate(dg.proc)

    dg2 = server({"STORAGE_DIR": store})
    status, _, rows = dg2.request(ep)
    assert status == 200, rows
    assert rows["rows"] == [["alice", 30], ["bob", 25], ["c", 10]]
    status, _, hdrs_csv = dg2.request(ep + "/export")
    assert status == 200


def test_different_storage_dir_does_not_share(server, src, tmp_path):
    dg = server({"STORAGE_DIR": str(tmp_path / "one")})
    status, data = upload(dg, CSV30)
    ep = assert_ok_endpoint(status, data)
    stop_datagate(dg.proc)

    dg2 = server({"STORAGE_DIR": str(tmp_path / "two")})
    status, _, data = dg2.request(ep)
    assert_error(status, data, 404)


# ---------------------------------------------------------------- CACHE_ENABLED via config

def test_cache_enabled_trimmed_value_accepted(server, src):
    dg = server({"CACHE_ENABLED": " Off "})
    status, _, data = convert(dg, src + "/people.csv")
    assert_ok_endpoint(status, data)
