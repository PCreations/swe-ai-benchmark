"""Checkpoint: configuration sources, MAX_SOURCE_SIZE, ORIGIN_ALLOWLIST,
REQUIRE_TLS endpoint URLs and STORAGE_DIR persistence."""
import itertools
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import ENTRY, REPO_ROOT, _free_port

CONFIG_KEYS = ("DATAGATE_CONFIG", "MAX_SOURCE_SIZE", "ORIGIN_ALLOWLIST",
               "REQUIRE_TLS", "STORAGE_DIR", "CACHE_ENABLED")

CSV = b"name,value\nalpha,1\nbeta,2\n"          # 26 bytes
CSV_ROWS = [["alpha", 1], ["beta", 2]]
CSV2 = b"name,value\ngamma,3\n"
CSV2_ROWS = [["gamma", 3]]
BOUNDARY = "----datagateCfgBoundary91a"

_counter = itertools.count()


# ------------------------------------------------------------ source server

class Source:
    def __init__(self):
        self.lock = threading.Lock()
        self.content = {}
        self.hits = {}
        src = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def do_GET(self):
                path = urllib.parse.urlsplit(self.path).path
                with src.lock:
                    src.hits[path] = src.hits.get(path, 0) + 1
                    body = src.content.get(path)
                if body is None:
                    self.send_response(404)
                    body = b"missing"
                else:
                    self.send_response(200)
                self.send_header("Content-Type", "text/csv")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = "http://127.0.0.1:%d" % self.server.server_address[1]

    def new_url(self, body=CSV):
        path = "/cfg%d.csv" % next(_counter)
        self.set(path, body)
        return path, self.base + path

    def set(self, path, body):
        with self.lock:
            self.content[path] = body

    def count(self, path):
        with self.lock:
            return self.hits.get(path, 0)

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(scope="module")
def source():
    s = Source()
    yield s
    s.close()


# ------------------------------------------------------------ http client

class Client:
    def __init__(self, port):
        self.port = port
        self.base = "http://127.0.0.1:%d" % port

    def request(self, method, path, params=None, body=None, headers=None):
        url = self.base + path
        if params is not None:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, data=body, method=method,
                                     headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                status, raw = resp.status, resp.read()
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except Exception:
            parsed = None
        return status, parsed

    def get(self, path, params=None, headers=None):
        return self.request("GET", path, params, headers=headers)

    def convert(self, url, headers=None):
        return self.get("/convert", {"source": url}, headers=headers)

    def upload(self, content, filename="data.csv", headers=None):
        body = ("--%s\r\nContent-Disposition: form-data; name=\"file\"; "
                "filename=\"%s\"\r\nContent-Type: application/octet-stream"
                "\r\n\r\n" % (BOUNDARY, filename)).encode("utf-8")
        body += content + ("\r\n--%s--\r\n" % BOUNDARY).encode("utf-8")
        hdrs = {"Content-Type": "multipart/form-data; boundary=%s" % BOUNDARY}
        hdrs.update(headers or {})
        return self.request("POST", "/upload", body=body, headers=hdrs)


def assert_error(status, body, expected):
    assert status == expected, (status, body)
    assert isinstance(body, dict), body
    assert body.get("ok") is False, body
    assert isinstance(body.get("error"), str) and body["error"], body


def rows_of(client, endpoint, headers=None):
    status, body = client.get(endpoint, headers=headers)
    assert status == 200, body
    assert body["ok"] is True
    return body["rows"]


# ------------------------------------------------------------ server control

def _launch(env_vars, config_text, tmp_path, storage=True):
    port = _free_port()
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    for key in CONFIG_KEYS:
        env.pop(key, None)
    if storage:
        env["STORAGE_DIR"] = str(tmp_path / "storage")
    if config_text is not None:
        cfg = tmp_path / ("datagate-%d.conf" % next(_counter))
        cfg.write_text(config_text, encoding="utf-8")
        env["DATAGATE_CONFIG"] = str(cfg)
    env.update(env_vars)
    proc = subprocess.Popen(
        [sys.executable, str(ENTRY), "start", "--port", str(port),
         "--address", "127.0.0.1"],
        cwd=str(REPO_ROOT), stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, env=env,
    )
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return proc, None
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return proc, Client(port)
        except OSError:
            time.sleep(0.1)
    return proc, None


def _stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)


@pytest.fixture
def server(tmp_path):
    procs = []

    def make(env=None, config=None, storage=True):
        proc, client = _launch(env or {}, config, tmp_path, storage)
        procs.append(proc)
        if client is None:
            pytest.fail("datagate did not start (env=%r, config=%r)"
                        % (env, config))
        client.proc = proc
        return client

    yield make
    for p in procs:
        _stop(p)


def assert_startup_fails(tmp_path, env=None, config=None):
    proc, client = _launch(env or {}, config, tmp_path)
    try:
        if client is not None:
            pytest.fail("server started with invalid config env=%r config=%r"
                        % (env, config))
        assert proc.wait(timeout=20) != 0
    finally:
        _stop(proc)


# ------------------------------------------------------------ MAX_SOURCE_SIZE

def test_convert_size_equal_to_limit_accepted(server, source):
    client = server({"MAX_SOURCE_SIZE": str(len(CSV))})
    _, url = source.new_url(CSV)
    status, body = client.convert(url)
    assert status == 200, body
    assert rows_of(client, body["endpoint"]) == CSV_ROWS


def test_convert_size_over_limit_is_400(server, source):
    client = server({"MAX_SOURCE_SIZE": str(len(CSV) - 1)})
    _, url = source.new_url(CSV)
    status, body = client.convert(url)
    assert_error(status, body, 400)


def test_convert_size_well_over_limit_is_400(server, source):
    client = server({"MAX_SOURCE_SIZE": "10"})
    big = b"a,b\n" + b"".join(b"%d,%d\n" % (i, i) for i in range(2000))
    _, url = source.new_url(big)
    status, body = client.convert(url)
    assert_error(status, body, 400)
    # small file still accepted on the same server
    _, small = source.new_url(b"a\n1\n")
    status, body = client.convert(small)
    assert status == 200, body


def test_upload_size_equal_to_limit_accepted(server):
    client = server({"MAX_SOURCE_SIZE": str(len(CSV))})
    status, body = client.upload(CSV)
    assert status == 200, body
    assert body["ok"] is True
    assert rows_of(client, body["endpoint"]) == CSV_ROWS


def test_upload_size_over_limit_is_400(server):
    client = server({"MAX_SOURCE_SIZE": str(len(CSV) - 1)})
    status, body = client.upload(CSV)
    assert_error(status, body, 400)


def test_unset_limit_allows_large_sources(server, source):
    client = server({})
    big = b"a,b\n" + b"".join(b"%d,%d\n" % (i, i) for i in range(50000))
    _, url = source.new_url(big)
    status, body = client.convert(url)
    assert status == 200, body
    status, body = client.upload(big)
    assert status == 200, body


def test_size_limit_from_config_file(server, source):
    client = server(config="MAX_SOURCE_SIZE=%d\n" % (len(CSV) - 1))
    _, url = source.new_url(CSV)
    status, body = client.convert(url)
    assert_error(status, body, 400)
    status, body = client.upload(CSV)
    assert_error(status, body, 400)
    _, small = source.new_url(b"a\n1\n")
    status, body = client.convert(small)
    assert status == 200, body


def test_env_overrides_config_file_size(server, source):
    client = server({"MAX_SOURCE_SIZE": str(len(CSV))},
                    config="MAX_SOURCE_SIZE=5\n")
    _, url = source.new_url(CSV)
    status, body = client.convert(url)
    assert status == 200, body
    status, body = client.upload(CSV)
    assert status == 200, body


# ------------------------------------------------------------ ORIGIN_ALLOWLIST

@pytest.fixture
def guarded(server):
    return server({"ORIGIN_ALLOWLIST": "example.com"})


def ref(url):
    return {"Referer": url}


@pytest.mark.parametrize("referer", [
    "https://example.com/",
    "http://example.com/page?x=1",
    "https://app.example.com/dash",
    "https://deep.sub.example.com/",
    "https://EXAMPLE.COM/",
    "https://App.Example.Com/x",
    "http://app.example.com:8080/page",
])
def test_allowed_referer_passes(guarded, source, referer):
    _, url = source.new_url(CSV)
    status, body = guarded.convert(url, headers=ref(referer))
    assert status == 200, body
    assert rows_of(guarded, body["endpoint"], headers=ref(referer)) == CSV_ROWS


@pytest.mark.parametrize("referer", [
    "https://badexample.com/",
    "https://example.com.evil.net/",
    "https://example.org/",
    "https://notexample.com/x",
    "https://evil.net/?r=https://example.com/",
    "https://com/",
])
def test_disallowed_referer_is_403(guarded, source, referer):
    path, url = source.new_url(CSV)
    status, body = guarded.convert(url, headers=ref(referer))
    assert_error(status, body, 403)
    assert source.count(path) == 0


def test_missing_referer_is_403(guarded, source):
    path, url = source.new_url(CSV)
    status, body = guarded.convert(url)
    assert_error(status, body, 403)
    assert source.count(path) == 0


def test_allowlist_checked_before_routing(guarded, source):
    ok = ref("https://app.example.com/")
    _, url = source.new_url(CSV)
    status, body = guarded.convert(url, headers=ok)
    assert status == 200, body
    endpoint = body["endpoint"]
    # dataset read and export without Referer are rejected
    status, body = guarded.get(endpoint)
    assert_error(status, body, 403)
    status, body = guarded.get(endpoint + "/export")
    assert_error(status, body, 403)
    # unknown routes are rejected with 403 rather than 404
    status, body = guarded.get("/no/such/route")
    assert_error(status, body, 403)
    status, body = guarded.get("/no/such/route",
                               headers=ref("https://evil.net/"))
    assert_error(status, body, 403)
    # with an allowed referer, routing proceeds normally
    status, body = guarded.get("/no/such/route", headers=ok)
    assert_error(status, body, 404)


def test_allowlist_applies_to_upload(guarded):
    status, body = guarded.upload(CSV)
    assert_error(status, body, 403)
    status, body = guarded.upload(CSV, headers=ref("https://bad.org/"))
    assert_error(status, body, 403)
    status, body = guarded.upload(CSV, headers=ref("https://www.example.com/"))
    assert status == 200, body
    assert rows_of(guarded, body["endpoint"],
                   headers=ref("https://example.com/")) == CSV_ROWS


def test_allowlist_multiple_suffixes_from_config(server, source):
    client = server(config="# allowed origins\n\nORIGIN_ALLOWLIST=Example.COM,other.org\n")
    for referer in ("https://a.example.com/", "https://other.org/",
                    "https://x.OTHER.org/p"):
        _, url = source.new_url(CSV)
        status, body = client.convert(url, headers=ref(referer))
        assert status == 200, (referer, body)
    for referer in ("https://another.org/", "https://example.net/"):
        _, url = source.new_url(CSV)
        status, body = client.convert(url, headers=ref(referer))
        assert_error(status, body, 403)


def test_no_allowlist_allows_any_or_no_referer(server, source):
    client = server({})
    _, url = source.new_url(CSV)
    status, body = client.convert(url)
    assert status == 200, body
    status, body = client.convert(url, headers=ref("https://anything.test/"))
    assert status == 200, body


# ------------------------------------------------------------ REQUIRE_TLS

def test_require_tls_false_gives_relative_endpoints(server, source):
    client = server({"REQUIRE_TLS": "false"})
    _, url = source.new_url(CSV)
    status, body = client.convert(url)
    assert status == 200, body
    assert re.match(r"^/datasets/[^/?#]+$", body["endpoint"]), body
    status, body = client.upload(CSV)
    assert status == 200, body
    assert re.match(r"^/datasets/[^/?#]+$", body["endpoint"]), body


def test_require_tls_default_is_relative(server, source):
    client = server({})
    _, url = source.new_url(CSV)
    status, body = client.convert(url)
    assert status == 200, body
    assert body["endpoint"].startswith("/datasets/"), body


@pytest.mark.parametrize("value", ["true", "1", "YES", " on "])
def test_require_tls_true_gives_absolute_https(server, source, value):
    client = server({"REQUIRE_TLS": value})
    prefix = "https://127.0.0.1:%d/datasets/" % client.port
    _, url = source.new_url(CSV)
    status, body = client.convert(url)
    assert status == 200, body
    assert body["endpoint"].startswith(prefix), body
    path = urllib.parse.urlsplit(body["endpoint"]).path
    assert re.match(r"^/datasets/[^/?#]+$", path), body
    assert rows_of(client, path) == CSV_ROWS
    status, body = client.upload(CSV2)
    assert status == 200, body
    assert body["endpoint"].startswith(prefix), body
    assert rows_of(client, urllib.parse.urlsplit(body["endpoint"]).path) == CSV2_ROWS


def test_require_tls_uses_request_host_header(server, source):
    client = server({"REQUIRE_TLS": "true"})
    _, url = source.new_url(CSV)
    status, body = client.convert(url, headers={"Host": "data.example.org"})
    assert status == 200, body
    assert body["endpoint"].startswith("https://data.example.org/datasets/"), body
    status, body = client.upload(CSV, headers={"Host": "gw.example.net:9443"})
    assert status == 200, body
    assert body["endpoint"].startswith("https://gw.example.net:9443/datasets/"), body


def test_require_tls_from_config_and_env_override(server, source):
    client = server(config="REQUIRE_TLS=true\n")
    _, url = source.new_url(CSV)
    status, body = client.convert(url)
    assert status == 200, body
    assert body["endpoint"].startswith("https://"), body

    client = server({"REQUIRE_TLS": "off"}, config="REQUIRE_TLS=true\n")
    status, body = client.convert(url)
    assert status == 200, body
    assert body["endpoint"].startswith("/datasets/"), body


# ------------------------------------------------------------ STORAGE_DIR

def test_storage_dir_created_if_missing(server, tmp_path):
    target = tmp_path / "nested" / "deeper" / "store"
    assert not target.exists()
    server({"STORAGE_DIR": str(target)})
    assert target.is_dir()


def test_datasets_survive_restart(server, source, tmp_path):
    storage = tmp_path / "persist"
    env = {"STORAGE_DIR": str(storage)}
    client = server(env)
    path, url = source.new_url(CSV)
    status, body = client.convert(url)
    assert status == 200, body
    converted = body["endpoint"]
    status, body = client.upload(CSV2)
    assert status == 200, body
    uploaded = body["endpoint"]
    _stop(client.proc)

    client2 = server(env)
    assert rows_of(client2, converted) == CSV_ROWS
    assert rows_of(client2, uploaded) == CSV2_ROWS
    status, body = client2.get(converted, {"_shape": "objects"})
    assert status == 200, body
    assert body["rows"] == [{"rowid": 2, "name": "alpha", "value": 1},
                            {"rowid": 3, "name": "beta", "value": 2}]


def test_storage_dir_from_config_file(server, source, tmp_path):
    storage = tmp_path / "from-config"
    config = "STORAGE_DIR=%s\n" % storage
    client = server(config=config, storage=False)
    assert storage.is_dir()
    _, url = source.new_url(CSV)
    status, body = client.convert(url)
    assert status == 200, body
    endpoint = body["endpoint"]
    _stop(client.proc)
    client2 = server(config=config, storage=False)
    assert rows_of(client2, endpoint) == CSV_ROWS


def test_different_storage_dir_does_not_share_datasets(server, tmp_path):
    client = server({"STORAGE_DIR": str(tmp_path / "one")})
    status, body = client.upload(CSV)
    assert status == 200, body
    endpoint = body["endpoint"]
    _stop(client.proc)
    client2 = server({"STORAGE_DIR": str(tmp_path / "two")})
    status, body = client2.get(endpoint)
    assert_error(status, body, 404)


# ------------------------------------------------------------ CACHE_ENABLED via config

def test_cache_enabled_from_config_file(server, source):
    client = server(config="CACHE_ENABLED=false\n")
    path, url = source.new_url(CSV)
    status, body = client.convert(url)
    assert status == 200, body
    source.set(path, CSV2)
    status, body = client.convert(url)
    assert status == 200, body
    assert source.count(path) == 2
    assert rows_of(client, body["endpoint"]) == CSV2_ROWS


def test_cache_env_overrides_config_file(server, source):
    client = server({"CACHE_ENABLED": "true"}, config="CACHE_ENABLED=false\n")
    path, url = source.new_url(CSV)
    status, _ = client.convert(url)
    assert status == 200
    status, _ = client.convert(url)
    assert status == 200
    assert source.count(path) == 1


# ------------------------------------------------------------ invalid config

def test_missing_config_file_fails_startup(tmp_path):
    assert_startup_fails(
        tmp_path, env={"DATAGATE_CONFIG": str(tmp_path / "does-not-exist.conf")})


@pytest.mark.parametrize("config", [
    "MAX_SOURCE_SIZE=abc\n",
    "MAX_SOURCE_SIZE=12.5\n",
    "REQUIRE_TLS=maybe\n",
    "CACHE_ENABLED=enabled\n",
])
def test_invalid_config_file_values_fail_startup(tmp_path, config):
    assert_startup_fails(tmp_path, config=config)


@pytest.mark.parametrize("env", [
    {"MAX_SOURCE_SIZE": "lots"},
    {"REQUIRE_TLS": "2"},
    {"REQUIRE_TLS": "truee"},
])
def test_invalid_env_values_fail_startup(tmp_path, env):
    assert_startup_fails(tmp_path, env=env)


def test_config_file_comments_and_blank_lines_ignored(server, source):
    client = server(config="# a comment\n\n   \n# REQUIRE_TLS=true\n"
                           "REQUIRE_TLS=false\n")
    _, url = source.new_url(CSV)
    status, body = client.convert(url)
    assert status == 200, body
    assert body["endpoint"].startswith("/datasets/"), body
