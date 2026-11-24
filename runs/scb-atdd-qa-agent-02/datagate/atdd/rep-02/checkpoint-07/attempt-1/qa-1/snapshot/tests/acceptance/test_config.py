"""Checkpoint 6: configuration sources, MAX_SOURCE_SIZE, ORIGIN_ALLOWLIST,
REQUIRE_TLS, STORAGE_DIR persistence and startup validation.

Each test starts its own datagate process(es) with a controlled environment
(and optional DATAGATE_CONFIG file) and a per-test STORAGE_DIR.
"""

import os
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from conftest import DATAGATE, ROOT, http_get, upload

CONFIG_KEYS = ("MAX_SOURCE_SIZE", "ORIGIN_ALLOWLIST", "REQUIRE_TLS",
               "STORAGE_DIR", "CACHE_ENABLED", "DATAGATE_CONFIG")

CSV_BODY = b"name,n\nalpha,1\nbeta,2\n"          # 22 bytes
SIZE = len(CSV_BODY)
BIG_BODY = b"name,n\nalpha,1\nbeta,2\ngamma,3\n"   # larger than CSV_BODY


# ---------------------------------------------------------------- file server

class _Content:
    def __init__(self):
        self.lock = threading.Lock()
        self.files = {}
        self.hits = {}

    def set(self, path, body):
        with self.lock:
            self.files[path] = body

    def hit_count(self, path):
        with self.lock:
            return self.hits.get(path, 0)


CONTENT = _Content()
CONTENT.set("/small.csv", CSV_BODY)
CONTENT.set("/big.csv", BIG_BODY)


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        path = self.path.split("?", 1)[0]
        with CONTENT.lock:
            CONTENT.hits[path] = CONTENT.hits.get(path, 0) + 1
            body = CONTENT.files.get(path)
        if body is None:
            body = b"not found"
            self.send_response(404)
        else:
            self.send_response(200)
            self.send_header("Content-Type", "text/csv")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def files():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    server.daemon_threads = True
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


# ---------------------------------------------------------------- datagate processes

def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _env(overrides):
    env = dict(os.environ)
    for k in ("HTTP_PROXY", "http_proxy") + CONFIG_KEYS:
        env.pop(k, None)
    env["NO_PROXY"] = "127.0.0.1,localhost"
    env["no_proxy"] = "127.0.0.1,localhost"
    env.update(overrides)
    return env


def _spawn(overrides, port):
    return subprocess.Popen(
        [sys.executable, str(DATAGATE), "start", "--port", str(port),
         "--address", "127.0.0.1"],
        cwd=str(ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env=_env(overrides),
    )


def _stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)


class _Servers:
    def __init__(self, tmp_path):
        self.procs = []
        self.default_storage = str(tmp_path / "storage")

    def _with_storage(self, overrides, default_storage=True):
        overrides = dict(overrides)
        if default_storage:
            overrides.setdefault("STORAGE_DIR", self.default_storage)
        return overrides

    def start(self, default_storage=True, **overrides):
        port = _free_port()
        proc = _spawn(self._with_storage(overrides, default_storage), port)
        self.procs.append(proc)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                pytest.fail(f"datagate exited at startup with {overrides!r}")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                    return f"http://127.0.0.1:{port}"
            except OSError:
                time.sleep(0.1)
        pytest.fail("datagate server did not start")

    def expect_failure(self, **overrides):
        """Start datagate and assert it exits with a non-zero status."""
        port = _free_port()
        proc = _spawn(self._with_storage(overrides), port)
        self.procs.append(proc)
        try:
            code = proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            pytest.fail(f"datagate kept running with invalid config {overrides!r}")
        assert code != 0

    def stop_all(self):
        for p in self.procs:
            _stop(p)


@pytest.fixture
def servers(tmp_path):
    s = _Servers(tmp_path)
    yield s
    s.stop_all()


def write_config(tmp_path, text, name="datagate.conf"):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return str(p)


# ---------------------------------------------------------------- helpers

def convert(base, source, headers=None):
    qs = urllib.parse.urlencode({"source": source})
    return http_get(f"{base}/convert?{qs}", headers=headers)


def assert_error(resp, status):
    assert resp.status == status, (resp.status, resp.body)
    data = resp.json()
    assert data["ok"] is False
    assert isinstance(data["error"], str) and data["error"]


def assert_relative_ok(resp):
    assert resp.status == 200, resp.body
    data = resp.json()
    assert data["ok"] is True
    assert data["endpoint"].startswith("/datasets/")
    assert len(data["endpoint"]) > len("/datasets/")
    return data["endpoint"]


def csv_file(body=CSV_BODY, name="data.csv"):
    return [("file", name, body, "text/csv")]


# ================================================================ MAX_SOURCE_SIZE

def test_convert_size_equal_to_limit_accepted(servers, files):
    base = servers.start(MAX_SOURCE_SIZE=str(SIZE))
    ep = assert_relative_ok(convert(base, files + "/small.csv"))
    r = http_get(base + ep)
    assert r.status == 200
    assert r.json()["rows"] == [["alpha", 1], ["beta", 2]]


def test_convert_size_over_limit_rejected(servers, files):
    base = servers.start(MAX_SOURCE_SIZE=str(SIZE - 1))
    assert_error(convert(base, files + "/small.csv"), 400)


def test_convert_larger_file_rejected_smaller_accepted(servers, files):
    base = servers.start(MAX_SOURCE_SIZE=str(SIZE))
    assert_error(convert(base, files + "/big.csv"), 400)
    assert_relative_ok(convert(base, files + "/small.csv"))


def test_upload_size_equal_to_limit_accepted(servers):
    base = servers.start(MAX_SOURCE_SIZE=str(SIZE))
    ep = assert_relative_ok(upload(base, csv_file()))
    r = http_get(base + ep)
    assert r.status == 200
    assert r.json()["rows"] == [["alpha", 1], ["beta", 2]]


def test_upload_size_over_limit_rejected(servers):
    base = servers.start(MAX_SOURCE_SIZE=str(SIZE))
    assert_error(upload(base, csv_file(BIG_BODY)), 400)


def test_no_size_limit_by_default(servers):
    base = servers.start()
    lines = ["idx,label"] + [f"{i},row{i}" for i in range(20000)]
    body = ("\n".join(lines) + "\n").encode()
    assert_relative_ok(upload(base, csv_file(body)))


def test_size_limit_from_config_file(servers, files, tmp_path):
    cfg = write_config(tmp_path, f"MAX_SOURCE_SIZE={SIZE - 1}\n")
    base = servers.start(DATAGATE_CONFIG=cfg)
    assert_error(convert(base, files + "/small.csv"), 400)
    assert_error(upload(base, csv_file()), 400)


# ================================================================ precedence

def test_env_overrides_config_file(servers, files, tmp_path):
    cfg = write_config(tmp_path, f"MAX_SOURCE_SIZE={SIZE - 1}\n")
    base = servers.start(DATAGATE_CONFIG=cfg, MAX_SOURCE_SIZE=str(SIZE))
    assert_relative_ok(convert(base, files + "/small.csv"))


def test_env_bool_overrides_config_file(servers, files, tmp_path):
    cfg = write_config(tmp_path, "REQUIRE_TLS=true\n")
    base = servers.start(DATAGATE_CONFIG=cfg, REQUIRE_TLS="false")
    assert_relative_ok(convert(base, files + "/small.csv"))


def test_config_file_comments_and_blank_lines(servers, files, tmp_path):
    cfg = write_config(
        tmp_path,
        "# datagate configuration\n"
        "\n"
        f"MAX_SOURCE_SIZE={SIZE - 1}\n"
        "   \n"
        "# REQUIRE_TLS=true\n",
    )
    base = servers.start(DATAGATE_CONFIG=cfg)
    assert_error(convert(base, files + "/small.csv"), 400)
    # The commented-out REQUIRE_TLS must not take effect.
    big = servers.start(DATAGATE_CONFIG=write_config(
        tmp_path, "# REQUIRE_TLS=true\n\nCACHE_ENABLED=true\n", name="b.conf"))
    assert_relative_ok(convert(big, files + "/small.csv"))


def test_cache_disabled_from_config_file(servers, files, tmp_path):
    path = "/cfg_nocache.csv"
    CONTENT.set(path, CSV_BODY)
    cfg = write_config(tmp_path, "CACHE_ENABLED=off\n")
    base = servers.start(DATAGATE_CONFIG=cfg)
    assert_relative_ok(convert(base, files + path))
    assert_relative_ok(convert(base, files + path))
    assert CONTENT.hit_count(path) == 2


def test_cache_enabled_env_overrides_config_file(servers, files, tmp_path):
    path = "/cfg_cache_env.csv"
    CONTENT.set(path, CSV_BODY)
    cfg = write_config(tmp_path, "CACHE_ENABLED=false\n")
    base = servers.start(DATAGATE_CONFIG=cfg, CACHE_ENABLED="true")
    assert_relative_ok(convert(base, files + path))
    assert_relative_ok(convert(base, files + path))
    assert CONTENT.hit_count(path) == 1


# ================================================================ startup validation

def test_missing_config_file_fails_startup(servers, tmp_path):
    servers.expect_failure(DATAGATE_CONFIG=str(tmp_path / "does-not-exist.conf"))


def test_invalid_bool_in_config_file_fails_startup(servers, tmp_path):
    cfg = write_config(tmp_path, "REQUIRE_TLS=maybe\n")
    servers.expect_failure(DATAGATE_CONFIG=cfg)


def test_invalid_size_in_config_file_fails_startup(servers, tmp_path):
    cfg = write_config(tmp_path, "MAX_SOURCE_SIZE=lots\n")
    servers.expect_failure(DATAGATE_CONFIG=cfg)


def test_invalid_size_env_fails_startup(servers):
    servers.expect_failure(MAX_SOURCE_SIZE="ten")


def test_invalid_require_tls_env_fails_startup(servers):
    servers.expect_failure(REQUIRE_TLS="sometimes")


def test_invalid_cache_enabled_in_config_file_fails_startup(servers, tmp_path):
    cfg = write_config(tmp_path, "CACHE_ENABLED=2\n")
    servers.expect_failure(DATAGATE_CONFIG=cfg)


def test_malformed_config_line_fails_startup(servers, tmp_path):
    cfg = write_config(tmp_path, "MAX_SOURCE_SIZE=100\nthis line has no separator\n")
    servers.expect_failure(DATAGATE_CONFIG=cfg)


# ================================================================ REQUIRE_TLS

def test_require_tls_default_relative_endpoints(servers, files):
    base = servers.start()
    assert_relative_ok(convert(base, files + "/small.csv"))
    assert_relative_ok(upload(base, csv_file()))


def test_require_tls_convert_absolute_https(servers, files):
    base = servers.start(REQUIRE_TLS="true")
    r = convert(base, files + "/small.csv", headers={"Host": "data.example.org"})
    assert r.status == 200, r.body
    data = r.json()
    assert data["ok"] is True
    prefix = "https://data.example.org/datasets/"
    assert data["endpoint"].startswith(prefix)
    ds_path = data["endpoint"][len("https://data.example.org"):]
    q = http_get(base + ds_path)
    assert q.status == 200, q.body
    assert q.json()["rows"] == [["alpha", 1], ["beta", 2]]


def test_require_tls_upload_absolute_https(servers):
    base = servers.start(REQUIRE_TLS="TRUE")
    from conftest import multipart_body, BOUNDARY
    body = multipart_body(csv_file())
    r = http_get(base + "/upload", method="POST", data=body, headers={
        "Content-Type": f"multipart/form-data; boundary={BOUNDARY}",
        "Content-Length": str(len(body)),
        "Host": "uploads.example.net",
    })
    assert r.status == 200, r.body
    data = r.json()
    assert data["ok"] is True
    assert data["endpoint"].startswith("https://uploads.example.net/datasets/")
    ds_path = data["endpoint"][len("https://uploads.example.net"):]
    assert http_get(base + ds_path).status == 200


def test_require_tls_uses_request_host_with_port(servers, files):
    base = servers.start(REQUIRE_TLS="yes")
    host = base[len("http://"):]
    r = convert(base, files + "/small.csv")
    assert r.status == 200, r.body
    assert r.json()["endpoint"].startswith(f"https://{host}/datasets/")


def test_require_tls_bool_trimmed_case_insensitive(servers, files):
    base = servers.start(REQUIRE_TLS="  On ")
    r = convert(base, files + "/small.csv", headers={"Host": "h.example.org"})
    assert r.status == 200, r.body
    assert r.json()["endpoint"].startswith("https://h.example.org/datasets/")


def test_require_tls_false_values(servers, files):
    for value in ("0", "no", "OFF", " False "):
        base = servers.start(REQUIRE_TLS=value)
        assert_relative_ok(convert(base, files + "/small.csv"))


def test_require_tls_from_config_file(servers, files, tmp_path):
    cfg = write_config(tmp_path, "REQUIRE_TLS=1\n")
    base = servers.start(DATAGATE_CONFIG=cfg)
    r = convert(base, files + "/small.csv", headers={"Host": "cfg.example.org"})
    assert r.status == 200, r.body
    assert r.json()["endpoint"].startswith("https://cfg.example.org/datasets/")


# ================================================================ ORIGIN_ALLOWLIST

ALLOW = "example.com"


def test_allowlist_missing_referer_forbidden(servers, files):
    base = servers.start(ORIGIN_ALLOWLIST=ALLOW)
    assert_error(convert(base, files + "/small.csv"), 403)


def test_allowlist_exact_domain_allowed(servers, files):
    base = servers.start(ORIGIN_ALLOWLIST=ALLOW)
    assert_relative_ok(convert(base, files + "/small.csv",
                               headers={"Referer": "https://example.com/page"}))


def test_allowlist_subdomain_allowed(servers, files):
    base = servers.start(ORIGIN_ALLOWLIST=ALLOW)
    assert_relative_ok(convert(base, files + "/small.csv",
                               headers={"Referer": "http://app.sub.example.com:8080/x?y=1"}))


def test_allowlist_case_insensitive(servers, files):
    base = servers.start(ORIGIN_ALLOWLIST="Example.COM")
    assert_relative_ok(convert(base, files + "/small.csv",
                               headers={"Referer": "https://WWW.EXAMPLE.com/"}))


def test_allowlist_domain_boundary_enforced(servers, files):
    base = servers.start(ORIGIN_ALLOWLIST=ALLOW)
    for ref in ("https://badexample.com/", "https://example.com.evil.net/",
                "https://notexample.com/page", "https://example.org/"):
        assert_error(convert(base, files + "/small.csv", headers={"Referer": ref}), 403)


def test_allowlist_unparseable_referer_forbidden(servers, files):
    base = servers.start(ORIGIN_ALLOWLIST=ALLOW)
    assert_error(convert(base, files + "/small.csv",
                         headers={"Referer": "not a url"}), 403)


def test_allowlist_multiple_entries(servers, files):
    base = servers.start(ORIGIN_ALLOWLIST="example.com,trusted.org")
    for ref in ("https://example.com/", "https://a.trusted.org/b"):
        assert_relative_ok(convert(base, files + "/small.csv", headers={"Referer": ref}))
    assert_error(convert(base, files + "/small.csv",
                         headers={"Referer": "https://other.net/"}), 403)


def test_allowlist_checked_before_routing(servers):
    base = servers.start(ORIGIN_ALLOWLIST=ALLOW)
    # Unknown path and unknown dataset: allowlist wins over 404.
    assert_error(http_get(base + "/no/such/path"), 403)
    assert_error(http_get(base + "/datasets/doesnotexist"), 403)
    # With an allowed referer, normal routing applies.
    r = http_get(base + "/datasets/doesnotexist",
                 headers={"Referer": "https://example.com/"})
    assert_error(r, 404)


def test_allowlist_applies_to_dataset_and_upload(servers):
    base = servers.start(ORIGIN_ALLOWLIST=ALLOW)
    from conftest import multipart_body, BOUNDARY
    body = multipart_body(csv_file())
    ct = f"multipart/form-data; boundary={BOUNDARY}"
    r = http_get(base + "/upload", method="POST", data=body,
                 headers={"Content-Type": ct, "Content-Length": str(len(body))})
    assert_error(r, 403)
    r = http_get(base + "/upload", method="POST", data=body,
                 headers={"Content-Type": ct, "Content-Length": str(len(body)),
                          "Referer": "https://example.com/form"})
    ep = assert_relative_ok(r)
    assert_error(http_get(base + ep), 403)
    assert_error(http_get(base + ep, headers={"Referer": "https://evil.com/"}), 403)
    ok = http_get(base + ep, headers={"Referer": "https://x.example.com/"})
    assert ok.status == 200, ok.body
    assert ok.json()["rows"] == [["alpha", 1], ["beta", 2]]


def test_allowlist_from_config_file_list(servers, files, tmp_path):
    cfg = write_config(tmp_path, "ORIGIN_ALLOWLIST=alpha.test,beta.test\n")
    base = servers.start(DATAGATE_CONFIG=cfg)
    assert_relative_ok(convert(base, files + "/small.csv",
                               headers={"Referer": "https://www.beta.test/"}))
    assert_error(convert(base, files + "/small.csv",
                         headers={"Referer": "https://gamma.test/"}), 403)


def test_no_allowlist_all_requests_pass(servers, files):
    base = servers.start()
    assert_relative_ok(convert(base, files + "/small.csv"))
    assert_relative_ok(convert(base, files + "/small.csv",
                               headers={"Referer": "https://anything.invalid/"}))


# ================================================================ STORAGE_DIR

def test_storage_dir_created_if_missing(servers, tmp_path, files):
    storage = tmp_path / "nested" / "store"
    assert not storage.exists()
    base = servers.start(STORAGE_DIR=str(storage))
    assert storage.is_dir()
    assert_relative_ok(convert(base, files + "/small.csv"))


def test_converted_dataset_survives_restart(servers, tmp_path, files):
    storage = str(tmp_path / "persist")
    base = servers.start(STORAGE_DIR=storage)
    ep = assert_relative_ok(convert(base, files + "/small.csv"))
    servers.stop_all()
    base2 = servers.start(STORAGE_DIR=storage)
    r = http_get(base2 + ep)
    assert r.status == 200, r.body
    data = r.json()
    assert data["ok"] is True
    assert data["columns"] == ["name", "n"]
    assert data["rows"] == [["alpha", 1], ["beta", 2]]


def test_uploaded_dataset_survives_restart(servers, tmp_path):
    storage = str(tmp_path / "persist_up")
    base = servers.start(STORAGE_DIR=storage)
    ep = assert_relative_ok(upload(base, csv_file(BIG_BODY)))
    servers.stop_all()
    base2 = servers.start(STORAGE_DIR=storage)
    r = http_get(base2 + ep)
    assert r.status == 200, r.body
    assert r.json()["rows"] == [["alpha", 1], ["beta", 2], ["gamma", 3]]
    exp = http_get(base2 + ep + "/export")
    assert exp.status == 200
    assert exp.body.decode("utf-8-sig").splitlines()[0] == "name,n"


def test_storage_dir_from_config_file(servers, tmp_path, files):
    storage = tmp_path / "from_cfg"
    cfg = write_config(tmp_path, f"STORAGE_DIR={storage}\n")
    # No STORAGE_DIR env var, so the config file decides.
    base = servers.start(default_storage=False, DATAGATE_CONFIG=cfg)
    assert storage.is_dir()
    assert_relative_ok(convert(base, files + "/small.csv"))


def test_different_storage_dir_does_not_share_datasets(servers, tmp_path):
    base = servers.start(STORAGE_DIR=str(tmp_path / "one"))
    ep = assert_relative_ok(upload(base, csv_file(b"solo,x\nq,9\n")))
    servers.stop_all()
    base2 = servers.start(STORAGE_DIR=str(tmp_path / "two"))
    assert_error(http_get(base2 + ep), 404)
