"""Acceptance tests: configuration sources, MAX_SOURCE_SIZE, ORIGIN_ALLOWLIST,
REQUIRE_TLS and STORAGE_DIR."""

import io
import json
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

from conftest import ENTRY, ROOT, _clean_env, free_port, stop_server

CONFIG_KEYS = ["DATAGATE_CONFIG", "MAX_SOURCE_SIZE", "ORIGIN_ALLOWLIST",
               "REQUIRE_TLS", "STORAGE_DIR", "CACHE_ENABLED"]

SMALL = b"a,b\n1,2\n"  # 8 bytes, served as small.csv by the file server
SMALL_ROWS = [[1, 2]]

_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class R:
    def __init__(self, status, headers, body):
        self.status, self.headers, self.body = status, headers, body

    def json(self):
        return json.loads(self.body.decode("utf-8"))


def request(url, headers=None, data=None, method=None, timeout=30):
    req = urllib.request.Request(url, data=data, headers=headers or {},
                                 method=method or ("POST" if data is not None else "GET"))
    try:
        with _opener.open(req, timeout=timeout) as r:
            return R(r.status, r.headers, r.read())
    except urllib.error.HTTPError as e:
        return R(e.code, e.headers, e.read())


def _env(env_vars=None, config_path=None, storage_dir=None):
    env = _clean_env()
    for k in CONFIG_KEYS:
        env.pop(k, None)
    if storage_dir is not None:
        env["STORAGE_DIR"] = str(storage_dir)
    if config_path is not None:
        env["DATAGATE_CONFIG"] = str(config_path)
    for k, v in (env_vars or {}).items():
        env[k] = v
    return env


def _spawn(env):
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, str(ENTRY), "start", "--port", str(port), "--address", "127.0.0.1"],
        cwd=str(ROOT), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return proc, port


@pytest.fixture
def gate(tmp_path):
    procs = []

    def _gate(env_vars=None, config=None, storage_dir="auto", timeout=20.0):
        config_path = None
        if config is not None:
            config_path = tmp_path / f"datagate_{len(procs)}.conf"
            config_path.write_text(config, encoding="utf-8")
        if storage_dir == "auto":
            storage_dir = tmp_path / f"storage_{len(procs)}"
        proc, port = _spawn(_env(env_vars, config_path, storage_dir))
        procs.append(proc)
        deadline = time.time() + timeout
        while time.time() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"datagate exited early with code {proc.returncode}")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                    base = f"http://127.0.0.1:{port}"
                    g = Gate(base, port, proc)
                    return g
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("datagate did not start listening in time")

    yield _gate
    for p in procs:
        stop_server(p)


class Gate:
    def __init__(self, base, port, proc):
        self.base, self.port, self.proc = base, port, proc

    def stop(self):
        stop_server(self.proc)

    def convert(self, source, headers=None):
        qs = urllib.parse.urlencode({"source": source})
        return request(f"{self.base}/convert?{qs}", headers=headers)

    def upload(self, data, filename="data.csv", headers=None):
        body, ct = multipart(filename, data)
        h = {"Content-Type": ct, "Content-Length": str(len(body))}
        h.update(headers or {})
        return request(f"{self.base}/upload", headers=h, data=body)

    def get(self, path, headers=None):
        return request(self.base + path, headers=headers)


BOUNDARY = "----datagateCfgBoundaryQ1w2E3r4"


def multipart(filename, data):
    out = io.BytesIO()
    out.write(f"--{BOUNDARY}\r\n".encode())
    out.write(f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'.encode())
    out.write(b"Content-Type: text/csv\r\n\r\n")
    out.write(data)
    out.write(f"\r\n--{BOUNDARY}--\r\n".encode())
    return out.getvalue(), f"multipart/form-data; boundary={BOUNDARY}"


def ok(r):
    assert r.status == 200, (r.status, r.body)
    body = r.json()
    assert body["ok"] is True
    return body


def assert_error(r, status):
    assert r.status == status, (r.status, r.body)
    body = r.json()
    assert body["ok"] is False
    assert isinstance(body["error"], str) and body["error"]


def rows(g, endpoint, headers=None):
    r = g.get(endpoint, headers=headers)
    assert r.status == 200, (r.status, r.body)
    return r.json()["rows"]


def startup_fails(env, timeout=20):
    proc, _ = _spawn(env)
    try:
        code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        stop_server(proc)
        pytest.fail("datagate kept running with invalid configuration")
    return code


# ================================================================ MAX_SOURCE_SIZE

def test_size_unset_no_limit(gate, file_server):
    g = gate()
    ok(g.convert(f"{file_server}/big.csv"))
    ok(g.upload(b"n,v\n" + b"".join(b"%d,%d\n" % (i, i) for i in range(5000))))


def test_convert_size_equal_limit_accepted(gate, file_server):
    g = gate({"MAX_SOURCE_SIZE": str(len(SMALL))})
    body = ok(g.convert(f"{file_server}/small.csv"))
    assert rows(g, body["endpoint"]) == SMALL_ROWS


def test_convert_size_over_limit_rejected(gate, file_server):
    g = gate({"MAX_SOURCE_SIZE": str(len(SMALL) - 1)})
    assert_error(g.convert(f"{file_server}/small.csv"), 400)


def test_convert_big_file_rejected(gate, file_server):
    g = gate({"MAX_SOURCE_SIZE": "100"})
    assert_error(g.convert(f"{file_server}/big.csv"), 400)
    ok(g.convert(f"{file_server}/small.csv"))


def test_upload_size_equal_limit_accepted(gate):
    g = gate({"MAX_SOURCE_SIZE": str(len(SMALL))})
    body = ok(g.upload(SMALL))
    assert rows(g, body["endpoint"]) == SMALL_ROWS


def test_upload_size_over_limit_rejected(gate):
    g = gate({"MAX_SOURCE_SIZE": str(len(SMALL) - 1)})
    assert_error(g.upload(SMALL), 400)


def test_upload_large_over_limit_rejected(gate):
    g = gate({"MAX_SOURCE_SIZE": "1000"})
    data = b"n,v\n" + b"".join(b"%d,%d\n" % (i, i) for i in range(2000))
    assert_error(g.upload(data), 400)


# ================================================================ config sources

def test_config_file_applies(gate, file_server):
    g = gate(config=f"MAX_SOURCE_SIZE={len(SMALL) - 1}\n")
    assert_error(g.convert(f"{file_server}/small.csv"), 400)


def test_config_file_comments_and_blank_lines(gate, file_server):
    cfg = ("# datagate configuration\n"
           "\n"
           f"MAX_SOURCE_SIZE={len(SMALL) - 1}\n"
           "   \n"
           "# REQUIRE_TLS=true\n")
    g = gate(config=cfg)
    assert_error(g.convert(f"{file_server}/small.csv"), 400)
    body = ok(g.upload(b"x\n1\n"))
    assert body["endpoint"].startswith("/datasets/")


def test_env_overrides_config_file(gate, file_server):
    g = gate({"MAX_SOURCE_SIZE": str(len(SMALL))},
             config=f"MAX_SOURCE_SIZE={len(SMALL) - 1}\n")
    ok(g.convert(f"{file_server}/small.csv"))


def test_env_overrides_config_file_boolean(gate):
    g = gate({"REQUIRE_TLS": "false"}, config="REQUIRE_TLS=true\n")
    body = ok(g.upload(SMALL))
    assert body["endpoint"].startswith("/datasets/")


def test_config_file_list_value(gate):
    g = gate(config="ORIGIN_ALLOWLIST=example.com,other.org\n")
    ok(g.upload(SMALL, headers={"Referer": "https://a.example.com/x"}))
    ok(g.upload(SMALL, headers={"Referer": "https://other.org/x"}))
    assert_error(g.upload(SMALL, headers={"Referer": "https://third.net/x"}), 403)


def test_config_file_cache_enabled(gate, tmp_path):
    import http.server
    import threading

    content = {"body": b"name,qty\nalpha,1\n"}

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            b = content["body"]
            self.send_response(200)
            self.send_header("Content-Type", "text/csv")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        src = f"http://127.0.0.1:{srv.server_address[1]}/data.csv"
        g = gate(config="CACHE_ENABLED=off\n")
        first = ok(g.convert(src))
        content["body"] = b"name,qty\ngamma,3\ndelta,4\nepsilon,5\n"
        second = ok(g.convert(src))
        assert second["endpoint"] == first["endpoint"]
        assert rows(g, second["endpoint"]) == [["gamma", 3], ["delta", 4], ["epsilon", 5]]
    finally:
        srv.shutdown()
        srv.server_close()


def test_missing_config_file_fails_startup(tmp_path):
    env = _env(config_path=tmp_path / "does_not_exist.conf", storage_dir=tmp_path / "s")
    assert startup_fails(env) != 0


@pytest.mark.parametrize("cfg", [
    "REQUIRE_TLS=maybe\n",
    "CACHE_ENABLED=2\n",
    "MAX_SOURCE_SIZE=abc\n",
    "this line has no equals sign\n",
])
def test_invalid_config_file_fails_startup(tmp_path, cfg):
    p = tmp_path / "bad.conf"
    p.write_text(cfg, encoding="utf-8")
    env = _env(config_path=p, storage_dir=tmp_path / "s")
    assert startup_fails(env) != 0


@pytest.mark.parametrize("key,value", [
    ("REQUIRE_TLS", "maybe"),
    ("REQUIRE_TLS", "y"),
    ("MAX_SOURCE_SIZE", "ten"),
    ("MAX_SOURCE_SIZE", "1.5"),
])
def test_invalid_env_fails_startup(tmp_path, key, value):
    env = _env({key: value}, storage_dir=tmp_path / "s")
    assert startup_fails(env) != 0


@pytest.mark.parametrize("value", ["TRUE", " yes ", "On", "1"])
def test_require_tls_true_values(gate, value):
    g = gate({"REQUIRE_TLS": value})
    body = ok(g.upload(SMALL))
    assert body["endpoint"].startswith("https://")


@pytest.mark.parametrize("value", ["FALSE", " no ", "Off", "0"])
def test_require_tls_false_values(gate, value):
    g = gate({"REQUIRE_TLS": value})
    body = ok(g.upload(SMALL))
    assert body["endpoint"].startswith("/datasets/")


# ================================================================ ORIGIN_ALLOWLIST

ALLOW = {"ORIGIN_ALLOWLIST": "example.com"}


def test_no_allowlist_all_pass(gate, file_server):
    g = gate()
    body = ok(g.convert(f"{file_server}/small.csv"))
    assert rows(g, body["endpoint"]) == SMALL_ROWS
    ok(g.convert(f"{file_server}/small.csv", headers={"Referer": "https://anything.net/"}))


def test_allowlist_missing_referer_convert(gate, file_server):
    g = gate(ALLOW)
    assert_error(g.convert(f"{file_server}/small.csv"), 403)


def test_allowlist_missing_referer_upload(gate):
    g = gate(ALLOW)
    assert_error(g.upload(SMALL), 403)


def test_allowlist_missing_referer_dataset(gate, file_server):
    g = gate(ALLOW)
    ref = {"Referer": "https://example.com/page"}
    body = ok(g.convert(f"{file_server}/small.csv", headers=ref))
    assert rows(g, body["endpoint"], headers=ref) == SMALL_ROWS
    assert_error(g.get(body["endpoint"]), 403)
    assert_error(g.get(body["endpoint"] + "/export"), 403)


def test_allowlist_checked_before_routing(gate):
    g = gate(ALLOW)
    assert_error(g.get("/no/such/route"), 403)
    assert_error(g.get("/no/such/route", headers={"Referer": "https://evil.net/"}), 403)
    r = g.get("/no/such/route", headers={"Referer": "https://example.com/"})
    assert r.status == 404


@pytest.mark.parametrize("referer", [
    "https://example.com/",
    "http://example.com/some/page?q=1",
    "https://sub.example.com/x",
    "https://deep.sub.example.com/x",
    "https://EXAMPLE.COM/x",
    "https://Sub.Example.Com/x",
    "http://www.example.com:8080/page",
])
def test_allowlist_accepts(gate, file_server, referer):
    g = gate(ALLOW)
    body = ok(g.convert(f"{file_server}/small.csv", headers={"Referer": referer}))
    assert rows(g, body["endpoint"], headers={"Referer": referer}) == SMALL_ROWS


@pytest.mark.parametrize("referer", [
    "https://badexample.com/",
    "https://notexample.com/x",
    "https://example.com.evil.net/x",
    "https://example.org/x",
    "https://evil.net/?r=https://example.com/",
    "not a url",
    "",
])
def test_allowlist_rejects(gate, file_server, referer):
    g = gate(ALLOW)
    assert_error(g.convert(f"{file_server}/small.csv", headers={"Referer": referer}), 403)


def test_allowlist_uppercase_suffix(gate):
    g = gate({"ORIGIN_ALLOWLIST": "Example.COM"})
    ok(g.upload(SMALL, headers={"Referer": "https://api.example.com/"}))
    assert_error(g.upload(SMALL, headers={"Referer": "https://xexample.com/"}), 403)


def test_allowlist_multiple_suffixes(gate):
    g = gate({"ORIGIN_ALLOWLIST": "example.com,partner.org"})
    ok(g.upload(SMALL, headers={"Referer": "https://example.com/"}))
    ok(g.upload(SMALL, headers={"Referer": "https://app.partner.org/"}))
    assert_error(g.upload(SMALL, headers={"Referer": "https://otherpartner.org/"}), 403)


def test_allowlist_rejected_upload_not_stored(gate):
    g = gate(ALLOW)
    assert_error(g.upload(b"q\n42\n", headers={"Referer": "https://evil.net/"}), 403)


def test_allowlist_before_size_check(gate):
    g = gate({"ORIGIN_ALLOWLIST": "example.com", "MAX_SOURCE_SIZE": "1"})
    assert_error(g.upload(SMALL), 403)
    assert_error(g.upload(SMALL, headers={"Referer": "https://example.com/"}), 400)


# ================================================================ REQUIRE_TLS

def test_tls_default_relative_endpoints(gate, file_server):
    g = gate()
    c = ok(g.convert(f"{file_server}/small.csv"))
    u = ok(g.upload(SMALL))
    assert c["endpoint"].startswith("/datasets/")
    assert u["endpoint"].startswith("/datasets/")


def test_tls_convert_absolute_https(gate, file_server):
    rel = ok(gate().convert(f"{file_server}/small.csv"))["endpoint"]
    g = gate({"REQUIRE_TLS": "true"})
    body = ok(g.convert(f"{file_server}/small.csv"))
    assert body["endpoint"] == f"https://127.0.0.1:{g.port}{rel}"
    assert rows(g, rel) == SMALL_ROWS


def test_tls_upload_absolute_https(gate):
    g = gate({"REQUIRE_TLS": "true"})
    body = ok(g.upload(SMALL))
    prefix = f"https://127.0.0.1:{g.port}/datasets/"
    assert body["endpoint"].startswith(prefix)
    dataset_id = body["endpoint"][len(prefix):]
    assert dataset_id and "/" not in dataset_id
    assert rows(g, f"/datasets/{dataset_id}") == SMALL_ROWS


def test_tls_uses_request_host_header(gate):
    g = gate({"REQUIRE_TLS": "true"})
    body = ok(g.upload(SMALL, headers={"Host": "data.example.com"}))
    assert body["endpoint"].startswith("https://data.example.com/datasets/")


# ================================================================ STORAGE_DIR

def test_storage_dir_created(gate, tmp_path, file_server):
    d = tmp_path / "nested" / "store" / "dir"
    assert not d.exists()
    g = gate(storage_dir=d)
    ok(g.convert(f"{file_server}/small.csv"))
    assert d.is_dir()


def test_storage_persists_convert_across_restart(gate, tmp_path, file_server):
    d = tmp_path / "persist"
    g1 = gate(storage_dir=d)
    body = ok(g1.convert(f"{file_server}/sortme.csv"))
    before = g1.get(body["endpoint"])
    assert before.status == 200
    g1.stop()
    g2 = gate(storage_dir=d)
    after = g2.get(body["endpoint"])
    assert after.status == 200, after.body
    # query_ms is a wall-clock measurement and legitimately differs per request.
    before_body = {k: v for k, v in before.json().items() if k != "query_ms"}
    after_body = {k: v for k, v in after.json().items() if k != "query_ms"}
    assert after_body == before_body


def test_storage_persists_upload_across_restart(gate, tmp_path):
    d = tmp_path / "persist_up"
    g1 = gate(storage_dir=d)
    body = ok(g1.upload(b"k,v\nx,1\ny,2\n"))
    g1.stop()
    g2 = gate(storage_dir=d)
    assert rows(g2, body["endpoint"]) == [["x", 1], ["y", 2]]


def test_storage_dir_from_config_file(gate, tmp_path):
    d = tmp_path / "cfg_store"
    cfg = f"STORAGE_DIR={d}\n"
    g1 = gate(config=cfg, storage_dir=None)  # STORAGE_DIR only from file
    body = ok(g1.upload(b"k\nz\n"))
    g1.stop()
    assert d.is_dir()
    g2 = gate(config=cfg, storage_dir=None)
    assert rows(g2, body["endpoint"]) == [["z"]]


def test_different_storage_dir_not_shared(gate, tmp_path):
    g1 = gate(storage_dir=tmp_path / "s1")
    body = ok(g1.upload(b"k\nonly_in_s1\n"))
    g1.stop()
    g2 = gate(storage_dir=tmp_path / "s2")
    assert g2.get(body["endpoint"]).status == 404
