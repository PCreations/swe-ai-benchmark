"""Acceptance tests: configuration sources, MAX_SOURCE_SIZE, ORIGIN_ALLOWLIST,
REQUIRE_TLS endpoint URLs and STORAGE_DIR persistence."""

import io
import itertools
import json
import os
import re
import subprocess
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import ENTRY, PROJECT_ROOT, _stop, _wait_ready, free_port

SETTINGS = ("DATAGATE_CONFIG", "MAX_SOURCE_SIZE", "ORIGIN_ALLOWLIST",
            "REQUIRE_TLS", "STORAGE_DIR", "CACHE_ENABLED")

CSV_SMALL = b"id,name\n1,alpha\n2,beta\n"
ROWS_SMALL = [[1, "alpha"], [2, "beta"]]
SIZE = len(CSV_SMALL)

_counter = itertools.count(1)


# ---------------------------------------------------------------- origin

class Origin:
    def __init__(self):
        self.content = {}
        self.lock = threading.Lock()
        origin = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                path = urllib.parse.urlsplit(self.path).path
                with origin.lock:
                    body = origin.content.get(path)
                status = 200 if body is not None else 404
                body = body if body is not None else b"not found"
                self.send_response(status)
                self.send_header("Content-Type", "text/csv")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def url(self, body):
        path = f"/cfg_{next(_counter)}.csv"
        with self.lock:
            self.content[path] = body
        return self.base + path

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture(scope="module")
def origin():
    o = Origin()
    yield o
    o.close()


# ---------------------------------------------------------------- server control

class DG:
    def __init__(self, proc, port):
        self.proc = proc
        self.port = port
        self.base = f"http://127.0.0.1:{port}"

    def request(self, method, path, params=None, body=None, headers=None, timeout=20):
        url = self.base + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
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

    def get(self, path, params=None, headers=None):
        return self.request("GET", path, params=params, headers=headers)

    def convert(self, source, headers=None):
        return self.get("/convert", {"source": source}, headers=headers)

    def upload(self, content, headers=None):
        body = multipart([("file", "data.csv", content)])
        h = {"Content-Type": f"multipart/form-data; boundary={BOUNDARY}",
             "Content-Length": str(len(body))}
        h.update(headers or {})
        return self.request("POST", "/upload", body=body, headers=h)


BOUNDARY = "----datagateCfgBoundary93kd02KxQ"


def multipart(fields):
    out = io.BytesIO()
    for name, filename, content in fields:
        out.write(f"--{BOUNDARY}\r\n".encode())
        out.write(f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'.encode())
        out.write(b"Content-Type: application/octet-stream\r\n\r\n")
        out.write(content)
        out.write(b"\r\n")
    out.write(f"--{BOUNDARY}--\r\n".encode())
    return out.getvalue()


def make_env(env_settings, storage):
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    for k in SETTINGS:
        env.pop(k, None)
    if storage is not None:
        env["STORAGE_DIR"] = str(storage)
    for k, v in (env_settings or {}).items():
        if v is None:
            env.pop(k, None)
        else:
            env[k] = v
    return env


def spawn(env_settings, storage, port=None):
    port = port or free_port()
    proc = subprocess.Popen(
        [sys.executable, str(ENTRY), "start", "--port", str(port), "--address", "127.0.0.1"],
        cwd=str(PROJECT_ROOT),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=make_env(env_settings, storage),
    )
    return proc, port


@pytest.fixture
def server(tmp_path):
    """server(env_dict, config_text=None, storage=default) -> running DG."""
    procs = []

    def _run(env=None, config=None, storage="default"):
        env = dict(env or {})
        if config is not None:
            cfg = tmp_path / f"datagate_{next(_counter)}.conf"
            cfg.write_text(config, encoding="utf-8")
            env["DATAGATE_CONFIG"] = str(cfg)
        if storage == "default":
            storage = tmp_path / "storage"
        proc, port = spawn(env, storage)
        procs.append(proc)
        dg = DG(proc, port)
        if not _wait_ready(proc, dg.base):
            pytest.fail(f"datagate did not start (env={env!r}, config={config!r})")
        return dg

    yield _run
    for p in procs:
        _stop(p)


@pytest.fixture
def failing(tmp_path):
    """failing(env_dict, config_text=None) -> exit code (asserts the process exits)."""
    procs = []

    def _run(env=None, config=None):
        env = dict(env or {})
        if config is not None:
            cfg = tmp_path / f"bad_{next(_counter)}.conf"
            cfg.write_text(config, encoding="utf-8")
            env["DATAGATE_CONFIG"] = str(cfg)
        proc, _port = spawn(env, tmp_path / "storage")
        procs.append(proc)
        try:
            return proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            pytest.fail(f"datagate kept running with invalid config (env={env!r}, config={config!r})")

    yield _run
    for p in procs:
        _stop(p)


def assert_error(status, data, expected):
    assert status == expected, data
    assert isinstance(data, dict), "error body must be JSON"
    assert data.get("ok") is False
    assert isinstance(data.get("error"), str) and data["error"]


def assert_endpoint(status, data):
    assert status == 200, data
    assert data["ok"] is True
    return data["endpoint"]


def rows_of(dg, endpoint, headers=None):
    path = urllib.parse.urlsplit(endpoint).path
    status, data = dg.get(path, headers=headers)
    assert status == 200, data
    return data["rows"]


# ---------------------------------------------------------------- MAX_SOURCE_SIZE

def test_convert_size_equal_to_limit_accepted(server, origin):
    dg = server({"MAX_SOURCE_SIZE": str(SIZE)})
    ep = assert_endpoint(*dg.convert(origin.url(CSV_SMALL)))
    assert rows_of(dg, ep) == ROWS_SMALL


def test_convert_size_over_limit_rejected(server, origin):
    dg = server({"MAX_SOURCE_SIZE": str(SIZE - 1)})
    assert_error(*dg.convert(origin.url(CSV_SMALL)), 400)


def test_upload_size_equal_to_limit_accepted(server):
    dg = server({"MAX_SOURCE_SIZE": str(SIZE)})
    ep = assert_endpoint(*dg.upload(CSV_SMALL))
    assert rows_of(dg, ep) == ROWS_SMALL


def test_upload_size_over_limit_rejected(server):
    dg = server({"MAX_SOURCE_SIZE": str(SIZE - 1)})
    assert_error(*dg.upload(CSV_SMALL), 400)


def test_no_limit_accepts_large_sources(server, origin):
    big = b"id,text\n" + b"".join(b"%d,%s\n" % (i, b"x" * 100) for i in range(3000))
    dg = server()
    assert_endpoint(*dg.convert(origin.url(big)))
    assert_endpoint(*dg.upload(big))


def test_limit_from_config_file(server, origin):
    dg = server(config=f"# limits\n\nMAX_SOURCE_SIZE={SIZE - 1}\n")
    assert_error(*dg.convert(origin.url(CSV_SMALL)), 400)
    assert_error(*dg.upload(CSV_SMALL), 400)


def test_env_overrides_config_file(server, origin):
    dg = server({"MAX_SOURCE_SIZE": str(SIZE)}, config=f"MAX_SOURCE_SIZE={SIZE - 1}\n")
    assert_endpoint(*dg.convert(origin.url(CSV_SMALL)))
    assert_endpoint(*dg.upload(CSV_SMALL))


def test_env_overrides_config_file_stricter(server, origin):
    dg = server({"MAX_SOURCE_SIZE": str(SIZE - 1)}, config=f"MAX_SOURCE_SIZE={SIZE * 10}\n")
    assert_error(*dg.convert(origin.url(CSV_SMALL)), 400)


# ---------------------------------------------------------------- ORIGIN_ALLOWLIST

ALLOW = {"ORIGIN_ALLOWLIST": "example.com,trusted.org"}


def ref(host):
    return {"Referer": f"http://{host}/some/page?x=1"}


def test_allowlist_missing_referer_forbidden(server, origin):
    dg = server(ALLOW)
    assert_error(*dg.convert(origin.url(CSV_SMALL)), 403)
    assert_error(*dg.get("/datasets/doesnotexist"), 403)
    assert_error(*dg.upload(CSV_SMALL), 403)


@pytest.mark.parametrize("host", ["example.com", "app.example.com", "a.b.example.com",
                                  "EXAMPLE.COM", "Sub.Example.Com", "trusted.org",
                                  "example.com:8080", "www.trusted.org"])
def test_allowlist_allowed_referer(server, origin, host):
    dg = server(ALLOW)
    ep = assert_endpoint(*dg.convert(origin.url(CSV_SMALL), headers=ref(host)))
    assert rows_of(dg, ep, headers=ref(host)) == ROWS_SMALL


@pytest.mark.parametrize("host", ["badexample.com", "example.com.evil.net", "example.org",
                                  "evil.net", "notexample.com", "trusted.org.example.net"])
def test_allowlist_rejected_referer(server, origin, host):
    dg = server(ALLOW)
    assert_error(*dg.convert(origin.url(CSV_SMALL), headers=ref(host)), 403)


def test_allowlist_rejects_before_routing(server):
    dg = server(ALLOW)
    # unknown route / unknown dataset still blocked with 403 for bad referer
    assert_error(*dg.get("/no/such/route", headers=ref("evil.net")), 403)
    assert_error(*dg.get("/datasets/doesnotexist", headers=ref("evil.net")), 403)
    # allowed referer reaches normal routing
    assert_error(*dg.get("/datasets/doesnotexist", headers=ref("example.com")), 404)


def test_allowlist_upload(server):
    dg = server(ALLOW)
    assert_error(*dg.upload(CSV_SMALL, headers=ref("evil.net")), 403)
    ep = assert_endpoint(*dg.upload(CSV_SMALL, headers=ref("app.example.com")))
    assert rows_of(dg, ep, headers=ref("app.example.com")) == ROWS_SMALL


def test_allowlist_from_config_file(server, origin):
    dg = server(config="ORIGIN_ALLOWLIST=example.com,trusted.org\n")
    assert_error(*dg.convert(origin.url(CSV_SMALL)), 403)
    assert_error(*dg.convert(origin.url(CSV_SMALL), headers=ref("evil.net")), 403)
    assert_endpoint(*dg.convert(origin.url(CSV_SMALL), headers=ref("x.trusted.org")))


def test_allowlist_env_overrides_config(server, origin):
    dg = server({"ORIGIN_ALLOWLIST": "other.net"}, config="ORIGIN_ALLOWLIST=example.com\n")
    assert_error(*dg.convert(origin.url(CSV_SMALL), headers=ref("example.com")), 403)
    assert_endpoint(*dg.convert(origin.url(CSV_SMALL), headers=ref("other.net")))


def test_no_allowlist_all_requests_pass(server, origin):
    dg = server()
    assert_endpoint(*dg.convert(origin.url(CSV_SMALL)))
    assert_endpoint(*dg.convert(origin.url(CSV_SMALL), headers=ref("evil.net")))
    assert_endpoint(*dg.upload(CSV_SMALL))


# ---------------------------------------------------------------- REQUIRE_TLS

def test_tls_false_relative_endpoints(server, origin):
    dg = server({"REQUIRE_TLS": "false"})
    ep = assert_endpoint(*dg.convert(origin.url(CSV_SMALL)))
    assert re.fullmatch(r"/datasets/[^/?#]+", ep), ep
    ep = assert_endpoint(*dg.upload(CSV_SMALL))
    assert re.fullmatch(r"/datasets/[^/?#]+", ep), ep


def test_tls_default_relative_endpoints(server, origin):
    dg = server()
    ep = assert_endpoint(*dg.convert(origin.url(CSV_SMALL)))
    assert ep.startswith("/datasets/")


def test_tls_true_absolute_https_endpoints(server, origin):
    dg = server({"REQUIRE_TLS": "true"})
    prefix = re.escape(f"https://127.0.0.1:{dg.port}/datasets/")
    ep = assert_endpoint(*dg.convert(origin.url(CSV_SMALL)))
    assert re.fullmatch(prefix + r"[^/?#]+", ep), ep
    assert rows_of(dg, ep) == ROWS_SMALL
    ep = assert_endpoint(*dg.upload(CSV_SMALL))
    assert re.fullmatch(prefix + r"[^/?#]+", ep), ep
    assert rows_of(dg, ep) == ROWS_SMALL


def test_tls_true_uses_request_host(server, origin):
    dg = server({"REQUIRE_TLS": "on"})
    ep = assert_endpoint(*dg.convert(origin.url(CSV_SMALL), headers={"Host": "data.example.org"}))
    assert re.fullmatch(r"https://data\.example\.org/datasets/[^/?#]+", ep), ep


def test_tls_same_dataset_id_as_relative(server, origin, tmp_path):
    src = origin.url(CSV_SMALL)
    rel = assert_endpoint(*server(storage=tmp_path / "s1").convert(src))
    dg = server({"REQUIRE_TLS": "1"}, storage=tmp_path / "s2")
    ab = assert_endpoint(*dg.convert(src))
    assert ab == f"https://127.0.0.1:{dg.port}{rel}"


def test_tls_from_config_file(server, origin):
    dg = server(config="REQUIRE_TLS=yes\n")
    ep = assert_endpoint(*dg.convert(origin.url(CSV_SMALL)))
    assert ep.startswith(f"https://127.0.0.1:{dg.port}/datasets/")


def test_tls_env_overrides_config(server, origin):
    dg = server({"REQUIRE_TLS": "off"}, config="REQUIRE_TLS=true\n")
    ep = assert_endpoint(*dg.convert(origin.url(CSV_SMALL)))
    assert ep.startswith("/datasets/")


@pytest.mark.parametrize("value", [" TRUE ", "Yes", "ON", "1"])
def test_tls_boolean_values_true(server, origin, value):
    dg = server({"REQUIRE_TLS": value})
    ep = assert_endpoint(*dg.convert(origin.url(CSV_SMALL)))
    assert ep.startswith("https://")


@pytest.mark.parametrize("value", [" FALSE ", "No", "OFF", "0"])
def test_tls_boolean_values_false(server, origin, value):
    dg = server({"REQUIRE_TLS": value})
    ep = assert_endpoint(*dg.convert(origin.url(CSV_SMALL)))
    assert ep.startswith("/datasets/")


def test_cache_enabled_from_config_file(server, origin):
    # CACHE_ENABLED=false via config: re-convert refetches new content
    dg = server(config="CACHE_ENABLED=false\n")
    src = origin.url(CSV_SMALL)
    ep = assert_endpoint(*dg.convert(src))
    with origin.lock:
        origin.content[urllib.parse.urlsplit(src).path] = b"id,name\n9,zeta\n"
    ep2 = assert_endpoint(*dg.convert(src))
    assert ep2 == ep
    assert rows_of(dg, ep) == [[9, "zeta"]]


# ---------------------------------------------------------------- STORAGE_DIR

def test_storage_dir_created(server, tmp_path):
    target = tmp_path / "nested" / "store"
    assert not target.exists()
    server(storage=target)
    assert target.is_dir()


def test_storage_dir_created_from_config(server, tmp_path):
    target = tmp_path / "cfgstore" / "deep"
    server(config=f"STORAGE_DIR={target}\n", storage=None)
    assert target.is_dir()


def test_converted_dataset_survives_restart(server, origin, tmp_path):
    store = tmp_path / "persist"
    src = origin.url(b"id,name\n7,seven\n8,eight\n")
    dg1 = server(storage=store)
    ep = assert_endpoint(*dg1.convert(src))
    _stop(dg1.proc)
    dg2 = server(storage=store)
    assert rows_of(dg2, ep) == [[7, "seven"], [8, "eight"]]


def test_uploaded_dataset_survives_restart(server, tmp_path):
    store = tmp_path / "persist_up"
    dg1 = server(storage=store)
    ep = assert_endpoint(*dg1.upload(b"k,v\na,1\nb,2\n"))
    _stop(dg1.proc)
    dg2 = server(storage=store)
    assert rows_of(dg2, ep) == [["a", 1], ["b", 2]]
    status, data = dg2.get(ep, params={"_sort_desc": "v"})
    assert status == 200 and data["rows"] == [["b", 2], ["a", 1]]


def test_different_storage_dir_does_not_share(server, origin, tmp_path):
    dg1 = server(storage=tmp_path / "one")
    ep = assert_endpoint(*dg1.upload(b"q,w\nunique_upload_value,3\n"))
    _stop(dg1.proc)
    dg2 = server(storage=tmp_path / "two")
    assert_error(*dg2.get(ep), 404)


# ---------------------------------------------------------------- invalid startup config

def test_missing_config_file_fails(failing, tmp_path):
    assert failing({"DATAGATE_CONFIG": str(tmp_path / "nope.conf")}) != 0


@pytest.mark.parametrize("config", [
    "REQUIRE_TLS=maybe\n",
    "CACHE_ENABLED=enabled\n",
    "MAX_SOURCE_SIZE=abc\n",
    "MAX_SOURCE_SIZE=10KB\n",
    "this line has no equals sign\n",
])
def test_invalid_config_file_fails(failing, config):
    assert failing(config=config) != 0


@pytest.mark.parametrize("env", [
    {"REQUIRE_TLS": "maybe"},
    {"REQUIRE_TLS": "2"},
    {"MAX_SOURCE_SIZE": "abc"},
    {"MAX_SOURCE_SIZE": "1.5"},
])
def test_invalid_env_fails(failing, env):
    assert failing(env) != 0


def test_config_file_with_comments_and_blank_lines(server, origin):
    dg = server(config="# a comment\n\n   \n# another\nREQUIRE_TLS=true\n\n")
    ep = assert_endpoint(*dg.convert(origin.url(CSV_SMALL)))
    assert ep.startswith("https://")
