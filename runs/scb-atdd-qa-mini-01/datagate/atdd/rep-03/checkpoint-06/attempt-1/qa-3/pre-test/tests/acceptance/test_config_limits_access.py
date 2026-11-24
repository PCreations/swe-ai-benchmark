"""Acceptance tests: service configuration, source size limits, origin allowlist,
TLS-aware endpoint URLs and the persistent storage directory."""
import os
import re
import subprocess
import sys
import urllib.parse

import pytest

from conftest import DATA_DIR, ENTRY, REPO_ROOT, free_port, http_get, stop_server, wait_ready
from test_datagate import assert_error
from test_export_upload import BOUNDARY, http_request, multipart_body

CONFIG_KEYS = ("DATAGATE_CONFIG", "MAX_SOURCE_SIZE", "ORIGIN_ALLOWLIST",
               "REQUIRE_TLS", "STORAGE_DIR", "CACHE_ENABLED")

COMMA = DATA_DIR / "comma.csv"
COMMA_SIZE = COMMA.stat().st_size
COMMA_COLUMNS = ["name", "age", "score", "start"]
COMMA_ROWS = [
    ["Alice", 30, 88.5, "08:30"],
    ["Bob", 25, 92, "9:15"],
    ["Carol", 41, -3.25, "12:00"],
]


def _env(tmp_path, env=None, config=None):
    e = dict(os.environ, PYTHONUNBUFFERED="1")
    for k in CONFIG_KEYS:
        e.pop(k, None)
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


def _popen(port, env):
    return subprocess.Popen(
        [sys.executable, str(ENTRY), "start", "--port", str(port), "--address", "127.0.0.1"],
        cwd=str(REPO_ROOT), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, env=env,
    )


class Gate:
    def __init__(self, port, proc):
        self.port = port
        self.proc = proc
        self.base = "http://127.0.0.1:%d" % port

    def get(self, path, params=None, headers=None):
        url = self.base + path
        if params is not None:
            url += "?" + urllib.parse.urlencode(params)
        return http_get(url, headers=headers)

    def convert(self, src, headers=None):
        return self.get("/convert", {"source": src}, headers=headers)

    def upload(self, content, headers=None, filename="data.csv"):
        body = multipart_body([("file", filename, content, "application/octet-stream")])
        h = {"Content-Type": "multipart/form-data; boundary=%s" % BOUNDARY}
        h.update(headers or {})
        return http_request(self.base + "/upload", method="POST", data=body, headers=h)


@pytest.fixture
def launch(tmp_path):
    procs = []

    def _launch(env=None, config=None):
        port = free_port()
        proc = _popen(port, _env(tmp_path, env, config))
        procs.append(proc)
        if not wait_ready(port, proc):
            pytest.fail("datagate did not start (exit code %r)" % proc.poll())
        return Gate(port, proc)

    yield _launch
    for p in procs:
        stop_server(p)


def assert_startup_fails(tmp_path, env=None, config=None):
    port = free_port()
    proc = _popen(port, _env(tmp_path, env, config))
    try:
        try:
            code = proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            pytest.fail("datagate kept running with invalid configuration")
        assert code != 0
    finally:
        stop_server(proc)


def ok_endpoint(resp):
    assert resp.status == 200, resp.body
    data = resp.json()
    assert data["ok"] is True
    return data["endpoint"]


def relative_ok(resp):
    ep = ok_endpoint(resp)
    assert re.fullmatch(r"/datasets/[^/?#]+", ep), ep
    return ep


# ---------------------------------------------------------------- max source size

@pytest.mark.parametrize("delta", [0, 1, 1000])
def test_convert_size_at_or_under_limit_accepted(launch, files_base, delta):
    g = launch({"MAX_SOURCE_SIZE": str(COMMA_SIZE + delta)})
    ep = relative_ok(g.convert(files_base + "/comma.csv"))
    body = g.get(ep).json()
    assert body["rows"] == COMMA_ROWS


@pytest.mark.parametrize("delta", [1, 10])
def test_convert_size_over_limit_rejected(launch, files_base, delta):
    g = launch({"MAX_SOURCE_SIZE": str(COMMA_SIZE - delta)})
    assert_error(g.convert(files_base + "/comma.csv"), 400)


def test_upload_size_equal_limit_accepted(launch):
    content = COMMA.read_bytes()
    g = launch({"MAX_SOURCE_SIZE": str(len(content))})
    ep = relative_ok(g.upload(content))
    assert g.get(ep).json()["rows"] == COMMA_ROWS


def test_upload_size_over_limit_rejected(launch):
    content = COMMA.read_bytes()
    g = launch({"MAX_SOURCE_SIZE": str(len(content) - 1)})
    assert_error(g.upload(content), 400)


def test_unset_limit_accepts_large_source(launch):
    content = b"a,b\n" + b"".join(b"%d,xxxxxxxxxxxxxxxxxxxx\n" % i for i in range(20000))
    g = launch()
    ep = relative_ok(g.upload(content))
    assert g.get(ep, {"_size": "1"}).json()["ok"] is True


def test_size_limit_from_config_file(launch, files_base):
    g = launch(config="# limits\n\nMAX_SOURCE_SIZE=%d\n" % (COMMA_SIZE - 1))
    assert_error(g.convert(files_base + "/comma.csv"), 400)


def test_env_overrides_config_file(launch, files_base):
    g = launch({"MAX_SOURCE_SIZE": str(COMMA_SIZE)},
               config="MAX_SOURCE_SIZE=%d\n" % (COMMA_SIZE - 1))
    relative_ok(g.convert(files_base + "/comma.csv"))


def test_config_file_overrides_default(launch, files_base):
    g = launch(config="MAX_SOURCE_SIZE=10\n")
    assert_error(g.convert(files_base + "/comma.csv"), 400)


# ---------------------------------------------------------------- origin allowlist

@pytest.mark.parametrize("referer", [
    "https://example.com/page",
    "http://example.com",
    "https://sub.example.com/x?y=1",
    "https://a.b.example.com/",
    "https://SUB.Example.COM/",
    "https://example.com:8443/path",
    "https://other.org/",
])
def test_allowlist_accepts_matching_referer(launch, files_base, referer):
    g = launch({"ORIGIN_ALLOWLIST": "example.com,other.org"})
    relative_ok(g.convert(files_base + "/comma.csv", headers={"Referer": referer}))


@pytest.mark.parametrize("referer", [
    "https://badexample.com/",
    "https://example.com.evil.net/",
    "https://evil.net/?next=example.com",
    "https://notother.org/",
    "not a url",
    "",
])
def test_allowlist_rejects_non_matching_referer(launch, files_base, referer):
    g = launch({"ORIGIN_ALLOWLIST": "example.com,other.org"})
    assert_error(g.convert(files_base + "/comma.csv", headers={"Referer": referer}), 403)


def test_allowlist_missing_referer_is_403(launch, files_base):
    g = launch({"ORIGIN_ALLOWLIST": "example.com"})
    assert_error(g.convert(files_base + "/comma.csv"), 403)


def test_allowlist_case_insensitive_suffix(launch, files_base):
    g = launch({"ORIGIN_ALLOWLIST": "Example.COM"})
    relative_ok(g.convert(files_base + "/comma.csv",
                          headers={"Referer": "https://www.example.com/"}))


def test_allowlist_checked_before_routing(launch):
    g = launch({"ORIGIN_ALLOWLIST": "example.com"})
    assert_error(g.get("/no/such/path"), 403)
    assert_error(g.get("/datasets/unknown"), 403)
    assert_error(g.get("/convert"), 403)
    # with an allowed referer, routing proceeds normally
    ok = {"Referer": "https://example.com/"}
    assert_error(g.get("/no/such/path", headers=ok), 404)
    assert_error(g.get("/convert", headers=ok), 400)


def test_allowlist_applies_to_upload(launch):
    g = launch({"ORIGIN_ALLOWLIST": "example.com"})
    content = COMMA.read_bytes()
    assert_error(g.upload(content), 403)
    assert_error(g.upload(content, headers={"Referer": "https://evil.com/"}), 403)
    relative_ok(g.upload(content, headers={"Referer": "https://example.com/"}))


def test_allowlist_applies_to_dataset_queries(launch, files_base):
    g = launch({"ORIGIN_ALLOWLIST": "example.com"})
    ok = {"Referer": "https://example.com/"}
    ep = relative_ok(g.convert(files_base + "/comma.csv", headers=ok))
    assert g.get(ep, headers=ok).status == 200
    assert_error(g.get(ep), 403)
    assert_error(g.get(ep + "/export"), 403)


def test_allowlist_from_config_file(launch, files_base):
    g = launch(config="ORIGIN_ALLOWLIST=example.com, other.org\n")
    assert_error(g.convert(files_base + "/comma.csv"), 403)
    relative_ok(g.convert(files_base + "/comma.csv",
                          headers={"Referer": "https://x.other.org/"}))


def test_no_allowlist_all_requests_pass(launch, files_base):
    g = launch()
    relative_ok(g.convert(files_base + "/comma.csv"))
    relative_ok(g.convert(files_base + "/comma.csv",
                          headers={"Referer": "https://anything.invalid/"}))


# ---------------------------------------------------------------- TLS endpoint URLs

def test_require_tls_false_relative_endpoints(launch, files_base):
    g = launch({"REQUIRE_TLS": "false"})
    relative_ok(g.convert(files_base + "/comma.csv"))
    relative_ok(g.upload(COMMA.read_bytes()))


def test_require_tls_default_relative(launch, files_base):
    g = launch()
    relative_ok(g.convert(files_base + "/comma.csv"))


@pytest.mark.parametrize("value", ["true", "1", "YES", " On "])
def test_require_tls_true_absolute_https_convert(launch, files_base, value):
    g = launch({"REQUIRE_TLS": value})
    ep = ok_endpoint(g.convert(files_base + "/comma.csv"))
    prefix = "https://127.0.0.1:%d" % g.port
    assert ep.startswith(prefix + "/datasets/"), ep
    rel = ep[len(prefix):]
    assert re.fullmatch(r"/datasets/[^/?#]+", rel), ep
    body = g.get(rel).json()
    assert body["rows"] == COMMA_ROWS


def test_require_tls_true_absolute_https_upload(launch):
    g = launch({"REQUIRE_TLS": "true"})
    ep = ok_endpoint(g.upload(COMMA.read_bytes()))
    prefix = "https://127.0.0.1:%d" % g.port
    assert ep.startswith(prefix + "/datasets/"), ep
    assert g.get(ep[len(prefix):]).json()["rows"] == COMMA_ROWS


def test_require_tls_from_config_file(launch, files_base):
    g = launch(config="REQUIRE_TLS=on\n")
    ep = ok_endpoint(g.convert(files_base + "/comma.csv"))
    assert ep.startswith("https://127.0.0.1:%d/datasets/" % g.port), ep


def test_require_tls_env_overrides_file(launch, files_base):
    g = launch({"REQUIRE_TLS": "off"}, config="REQUIRE_TLS=on\n")
    relative_ok(g.convert(files_base + "/comma.csv"))


# ---------------------------------------------------------------- storage directory

def test_storage_dir_created_if_missing(launch, tmp_path, files_base):
    target = tmp_path / "nested" / "deeper" / "store"
    assert not target.exists()
    g = launch({"STORAGE_DIR": str(target)})
    relative_ok(g.convert(files_base + "/comma.csv"))
    assert target.is_dir()


def test_uploaded_dataset_survives_restart(launch, tmp_path):
    store = str(tmp_path / "persist")
    g1 = launch({"STORAGE_DIR": store})
    ep = relative_ok(g1.upload(COMMA.read_bytes()))
    before = g1.get(ep).json()
    stop_server(g1.proc)
    g2 = launch({"STORAGE_DIR": store})
    r = g2.get(ep)
    assert r.status == 200, r.body
    after = r.json()
    assert after["columns"] == before["columns"] == COMMA_COLUMNS
    assert after["rows"] == before["rows"] == COMMA_ROWS


def test_converted_dataset_survives_restart(launch, tmp_path, files_base):
    store = str(tmp_path / "persist2")
    g1 = launch({"STORAGE_DIR": store})
    ep = relative_ok(g1.convert(files_base + "/sortable.csv"))
    before = g1.get(ep, {"_sort": "name"}).json()
    stop_server(g1.proc)
    g2 = launch({"STORAGE_DIR": store})
    r = g2.get(ep, {"_sort": "name"})
    assert r.status == 200, r.body
    assert r.json()["rows"] == before["rows"]
    exp = g2.get(ep + "/export")
    assert exp.status == 200


def test_storage_dir_from_config_file(launch, tmp_path):
    store = tmp_path / "from_config"
    g1 = launch({"STORAGE_DIR": None}, config="STORAGE_DIR=%s\n" % store)
    ep = relative_ok(g1.upload(COMMA.read_bytes()))
    stop_server(g1.proc)
    assert store.is_dir()
    g2 = launch({"STORAGE_DIR": None}, config="STORAGE_DIR=%s\n" % store)
    assert g2.get(ep).status == 200


def test_different_storage_dir_does_not_share(launch, tmp_path):
    g1 = launch({"STORAGE_DIR": str(tmp_path / "s1")})
    ep = relative_ok(g1.upload(COMMA.read_bytes()))
    stop_server(g1.proc)
    g2 = launch({"STORAGE_DIR": str(tmp_path / "s2")})
    assert_error(g2.get(ep), 404)


# ---------------------------------------------------------------- config parsing

def test_config_file_comments_blank_lines_and_cache(launch, files_base):
    cfg = "\n# comment line\n   \nCACHE_ENABLED=false\n\n# another\nREQUIRE_TLS=true\n"
    g = launch(config=cfg)
    ep = ok_endpoint(g.convert(files_base + "/comma.csv"))
    assert ep.startswith("https://")


@pytest.mark.parametrize("config", [
    "MAX_SOURCE_SIZE=abc\n",
    "MAX_SOURCE_SIZE=12.5\n",
    "REQUIRE_TLS=maybe\n",
    "CACHE_ENABLED=enabled\n",
])
def test_invalid_config_file_fails_startup(tmp_path, config):
    assert_startup_fails(tmp_path, config=config)


def test_missing_config_file_fails_startup(tmp_path):
    assert_startup_fails(tmp_path, env={"DATAGATE_CONFIG": str(tmp_path / "nope.conf")})


@pytest.mark.parametrize("env", [
    {"MAX_SOURCE_SIZE": "lots"},
    {"REQUIRE_TLS": "2"},
    {"REQUIRE_TLS": "y"},
])
def test_invalid_env_fails_startup(tmp_path, env):
    assert_startup_fails(tmp_path, env=env)


def test_invalid_env_fails_even_if_file_valid(tmp_path):
    assert_startup_fails(tmp_path, env={"REQUIRE_TLS": "nah"}, config="REQUIRE_TLS=true\n")
