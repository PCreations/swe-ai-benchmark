"""Acceptance tests: service configuration (DATAGATE_CONFIG file + environment),
MAX_SOURCE_SIZE, ORIGIN_ALLOWLIST, REQUIRE_TLS and STORAGE_DIR."""
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

from conftest import DatagateServer, ENTRY, ROOT, Response, free_port
from test_cache import Upstream
from test_datagate import assert_error
from test_export_upload import multipart

CONFIG_KEYS = ("DATAGATE_CONFIG", "MAX_SOURCE_SIZE", "ORIGIN_ALLOWLIST",
               "REQUIRE_TLS", "STORAGE_DIR", "CACHE_ENABLED")

CSV = b"id,name\n1,alpha\n2,beta\n"  # 23 bytes
CSV_ROWS = [[1, "alpha"], [2, "beta"]]
CSV2 = b"id,name\n1,gamma\n2,delta\n3,epsilon\n"
CSV2_ROWS = [[1, "gamma"], [2, "delta"], [3, "epsilon"]]
REL_EP = re.compile(r"^/datasets/[^/?#\s]+$")


def base_env(tmp_path, **settings):
    env = dict(os.environ)
    for k in CONFIG_KEYS:
        env.pop(k, None)
    # Keep every server's persisted state inside the test's temp directory.
    env["STORAGE_DIR"] = str(tmp_path / "storage")
    for k, v in settings.items():
        if v is None:
            env.pop(k, None)
        else:
            env[k] = v
    return env


class ConfServer(DatagateServer):
    def __init__(self, port, env):
        super().__init__(port)
        self.env = env

    def start(self):
        self.proc = subprocess.Popen(
            [sys.executable, ENTRY, "start", "--port", str(self.port),
             "--address", "127.0.0.1"],
            cwd=ROOT, env=self.env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError("datagate exited early with code %s" % self.proc.returncode)
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.5):
                    return
            except OSError:
                time.sleep(0.1)
        self.stop()
        raise RuntimeError("datagate did not start listening in time")

    def send(self, path, method="GET", headers=None, data=None):
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return Response(r.status, r.headers, r.read())
        except urllib.error.HTTPError as e:
            return Response(e.code, e.headers, e.read())

    def convert_src(self, source, headers=None):
        return self.send("/convert?" + urllib.parse.urlencode({"source": source}),
                         headers=headers)

    def upload(self, data, headers=None):
        body, ctype = multipart([("file", "data.csv", data)])
        h = {"Content-Type": ctype}
        h.update(headers or {})
        return self.send("/upload", method="POST", headers=h, data=body)


@pytest.fixture
def launch():
    started = []

    def _launch(env):
        srv = ConfServer(free_port(), env)
        started.append(srv)
        srv.start()
        return srv

    yield _launch
    for s in started:
        s.stop()


@pytest.fixture(scope="module")
def upstream():
    u = Upstream()
    yield u
    u.close()


def assert_startup_fails(env):
    proc = subprocess.Popen(
        [sys.executable, ENTRY, "start", "--port", str(free_port()), "--address", "127.0.0.1"],
        cwd=ROOT, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
    )
    try:
        code = proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
        pytest.fail("datagate started despite invalid configuration")
    assert code != 0


def write_config(tmp_path, text, name="datagate.conf"):
    p = tmp_path / name
    p.write_text(text)
    return str(p)


def ok_endpoint(resp):
    assert resp.status == 200, (resp.status, resp.body)
    body = resp.json()
    assert body["ok"] is True
    return body["endpoint"]


def rows_at(srv, endpoint, headers=None):
    r = srv.send(endpoint, headers=headers)
    assert r.status == 200, (r.status, r.body)
    return r.json()["rows"]


# ================================================================ MAX_SOURCE_SIZE

def test_size_limit_equal_accepted_convert(launch, upstream, tmp_path):
    srv = launch(base_env(tmp_path, MAX_SOURCE_SIZE=str(len(CSV))))
    src = upstream.url(upstream.new_path(CSV))
    ep = ok_endpoint(srv.convert_src(src))
    assert rows_at(srv, ep) == CSV_ROWS


def test_size_limit_exceeded_convert(launch, upstream, tmp_path):
    srv = launch(base_env(tmp_path, MAX_SOURCE_SIZE=str(len(CSV) - 1)))
    src = upstream.url(upstream.new_path(CSV))
    assert_error(srv.convert_src(src), 400)


def test_size_limit_equal_accepted_upload(launch, tmp_path):
    # The multipart body is larger than the limit; only the file size counts.
    srv = launch(base_env(tmp_path, MAX_SOURCE_SIZE=str(len(CSV))))
    ep = ok_endpoint(srv.upload(CSV))
    assert rows_at(srv, ep) == CSV_ROWS


def test_size_limit_exceeded_upload(launch, tmp_path):
    srv = launch(base_env(tmp_path, MAX_SOURCE_SIZE=str(len(CSV) - 1)))
    assert_error(srv.upload(CSV), 400)


def test_size_limit_unset_no_max(launch, upstream, tmp_path):
    big = b"id,name\n" + b"".join(b"%d,row%d\n" % (i, i) for i in range(5000))
    srv = launch(base_env(tmp_path))
    ep = ok_endpoint(srv.convert_src(upstream.url(upstream.new_path(big))))
    assert srv.send(ep).status == 200
    ok_endpoint(srv.upload(big))


@pytest.mark.parametrize("value", ["abc", "10KB", "1.5", "", "ten"])
def test_size_limit_invalid_fails_startup(tmp_path, value):
    assert_startup_fails(base_env(tmp_path, MAX_SOURCE_SIZE=value))


# ================================================================ config file

def test_config_file_sets_size_limit(launch, upstream, tmp_path):
    cfg = write_config(tmp_path, "# datagate config\n\nMAX_SOURCE_SIZE=%d\n" % (len(CSV) - 1))
    srv = launch(base_env(tmp_path, DATAGATE_CONFIG=cfg))
    assert_error(srv.convert_src(upstream.url(upstream.new_path(CSV))), 400)
    assert_error(srv.upload(CSV), 400)


def test_env_overrides_config_file(launch, upstream, tmp_path):
    cfg = write_config(tmp_path, "MAX_SOURCE_SIZE=%d\n" % (len(CSV) - 1))
    srv = launch(base_env(tmp_path, DATAGATE_CONFIG=cfg, MAX_SOURCE_SIZE=str(len(CSV))))
    ep = ok_endpoint(srv.convert_src(upstream.url(upstream.new_path(CSV))))
    assert rows_at(srv, ep) == CSV_ROWS


def test_env_overrides_config_file_allowlist(launch, tmp_path):
    cfg = write_config(tmp_path, "ORIGIN_ALLOWLIST=other.test\n")
    srv = launch(base_env(tmp_path, DATAGATE_CONFIG=cfg, ORIGIN_ALLOWLIST="example.com"))
    good = srv.upload(CSV, headers={"Referer": "https://example.com/page"})
    ok_endpoint(good)
    assert_error(srv.upload(CSV, headers={"Referer": "https://other.test/page"}), 403)


def test_config_file_cache_enabled_off(launch, upstream, tmp_path):
    cfg = write_config(tmp_path, "CACHE_ENABLED=off\n")
    srv = launch(base_env(tmp_path, DATAGATE_CONFIG=cfg))
    path = upstream.new_path(CSV)
    src = upstream.url(path)
    ok_endpoint(srv.convert_src(src))
    upstream.set(path, CSV2)
    ep = ok_endpoint(srv.convert_src(src))
    assert upstream.count(path) == 2
    assert rows_at(srv, ep) == CSV2_ROWS


def test_env_cache_enabled_overrides_config_file(launch, upstream, tmp_path):
    cfg = write_config(tmp_path, "CACHE_ENABLED=off\n")
    srv = launch(base_env(tmp_path, DATAGATE_CONFIG=cfg, CACHE_ENABLED="on"))
    path = upstream.new_path(CSV)
    src = upstream.url(path)
    ep1 = ok_endpoint(srv.convert_src(src))
    upstream.set(path, CSV2)
    ep2 = ok_endpoint(srv.convert_src(src))
    assert upstream.count(path) == 1
    assert ep2 == ep1
    assert rows_at(srv, ep2) == CSV_ROWS


def test_config_file_list_and_comments(launch, tmp_path):
    cfg = write_config(tmp_path, "# allowed origins\n\nORIGIN_ALLOWLIST=alpha.test,beta.test\n\n# end\n")
    srv = launch(base_env(tmp_path, DATAGATE_CONFIG=cfg))
    ok_endpoint(srv.upload(CSV, headers={"Referer": "https://alpha.test/"}))
    ok_endpoint(srv.upload(CSV, headers={"Referer": "https://www.beta.test/x"}))
    assert_error(srv.upload(CSV, headers={"Referer": "https://gamma.test/"}), 403)


def test_config_file_missing_fails_startup(tmp_path):
    missing = str(tmp_path / "does-not-exist.conf")
    assert_startup_fails(base_env(tmp_path, DATAGATE_CONFIG=missing))


def test_config_file_malformed_line_fails_startup(tmp_path):
    cfg = write_config(tmp_path, "MAX_SOURCE_SIZE=100\nthis line has no separator\n")
    assert_startup_fails(base_env(tmp_path, DATAGATE_CONFIG=cfg))


def test_config_file_invalid_value_fails_startup(tmp_path):
    cfg = write_config(tmp_path, "MAX_SOURCE_SIZE=lots\n")
    assert_startup_fails(base_env(tmp_path, DATAGATE_CONFIG=cfg))


def test_config_file_invalid_boolean_fails_startup(tmp_path):
    cfg = write_config(tmp_path, "REQUIRE_TLS=maybe\n")
    assert_startup_fails(base_env(tmp_path, DATAGATE_CONFIG=cfg))


# ================================================================ booleans

@pytest.mark.parametrize("value", ["maybe", "2", "enabled", "y", "truee"])
def test_require_tls_invalid_fails_startup(tmp_path, value):
    assert_startup_fails(base_env(tmp_path, REQUIRE_TLS=value))


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "Yes", "on", " true "])
def test_require_tls_true_values(launch, tmp_path, value):
    srv = launch(base_env(tmp_path, REQUIRE_TLS=value))
    ep = ok_endpoint(srv.upload(CSV, headers={"Host": "gate.example.org"}))
    assert ep.startswith("https://gate.example.org/datasets/"), ep


@pytest.mark.parametrize("value", ["0", "false", "FALSE", "No", "off", " off "])
def test_require_tls_false_values(launch, tmp_path, value):
    srv = launch(base_env(tmp_path, REQUIRE_TLS=value))
    ep = ok_endpoint(srv.upload(CSV, headers={"Host": "gate.example.org"}))
    assert REL_EP.match(ep), ep


def test_cache_enabled_trimmed(launch, upstream, tmp_path):
    srv = launch(base_env(tmp_path, CACHE_ENABLED="  OFF  "))
    path = upstream.new_path(CSV)
    src = upstream.url(path)
    ok_endpoint(srv.convert_src(src))
    ok_endpoint(srv.convert_src(src))
    assert upstream.count(path) == 2


# ================================================================ REQUIRE_TLS

def test_tls_default_relative_endpoints(launch, upstream, tmp_path):
    srv = launch(base_env(tmp_path))
    assert REL_EP.match(ok_endpoint(srv.convert_src(upstream.url(upstream.new_path(CSV)))))
    assert REL_EP.match(ok_endpoint(srv.upload(CSV)))


def test_tls_convert_absolute_https(launch, upstream, tmp_path):
    srv = launch(base_env(tmp_path, REQUIRE_TLS="true"))
    src = upstream.url(upstream.new_path(CSV))
    ep = ok_endpoint(srv.convert_src(src, headers={"Host": "gate.example.org"}))
    m = re.match(r"^https://gate\.example\.org(/datasets/[^/?#\s]+)$", ep)
    assert m, ep
    assert rows_at(srv, m.group(1)) == CSV_ROWS


def test_tls_upload_absolute_https(launch, tmp_path):
    srv = launch(base_env(tmp_path, REQUIRE_TLS="true"))
    ep = ok_endpoint(srv.upload(CSV, headers={"Host": "gate.example.org"}))
    m = re.match(r"^https://gate\.example\.org(/datasets/[^/?#\s]+)$", ep)
    assert m, ep
    assert rows_at(srv, m.group(1)) == CSV_ROWS


def test_tls_uses_default_request_host(launch, tmp_path):
    srv = launch(base_env(tmp_path, REQUIRE_TLS="1"))
    ep = ok_endpoint(srv.upload(CSV))
    parsed = urllib.parse.urlsplit(ep)
    assert parsed.scheme == "https"
    assert parsed.hostname == "127.0.0.1"
    assert REL_EP.match(parsed.path), ep


# ================================================================ ORIGIN_ALLOWLIST

@pytest.mark.parametrize("referer", [
    "https://example.com/",
    "http://example.com/some/page?x=1",
    "https://sub.example.com/page",
    "https://a.b.example.com:8443/page",
    "https://EXAMPLE.COM/page",
    "https://Sub.Example.Com/",
])
def test_allowlist_accepts(launch, upstream, tmp_path, referer):
    srv = launch(base_env(tmp_path, ORIGIN_ALLOWLIST="example.com"))
    h = {"Referer": referer}
    ep = ok_endpoint(srv.convert_src(upstream.url(upstream.new_path(CSV)), headers=h))
    assert rows_at(srv, ep, headers=h) == CSV_ROWS


@pytest.mark.parametrize("referer", [
    "https://badexample.com/",
    "https://example.com.evil.org/",
    "https://example.org/",
    "https://evil.org/?ref=example.com",
    "https://com/",
    "not a url",
])
def test_allowlist_rejects(launch, upstream, tmp_path, referer):
    srv = launch(base_env(tmp_path, ORIGIN_ALLOWLIST="example.com"))
    r = srv.convert_src(upstream.url(upstream.new_path(CSV)), headers={"Referer": referer})
    assert_error(r, 403)


def test_allowlist_case_insensitive_suffix(launch, tmp_path):
    srv = launch(base_env(tmp_path, ORIGIN_ALLOWLIST="Example.COM"))
    ok_endpoint(srv.upload(CSV, headers={"Referer": "https://www.example.com/"}))


def test_allowlist_missing_referer(launch, upstream, tmp_path):
    srv = launch(base_env(tmp_path, ORIGIN_ALLOWLIST="example.com"))
    assert_error(srv.convert_src(upstream.url(upstream.new_path(CSV))), 403)
    assert_error(srv.upload(CSV), 403)


def test_allowlist_checks_every_route(launch, tmp_path):
    srv = launch(base_env(tmp_path, ORIGIN_ALLOWLIST="example.com"))
    good = {"Referer": "https://example.com/"}
    ep = ok_endpoint(srv.upload(CSV, headers=good))
    assert rows_at(srv, ep, headers=good) == CSV_ROWS
    assert srv.send(ep + "/export", headers=good).status == 200
    bad = {"Referer": "https://evil.org/"}
    assert_error(srv.send(ep), 403)
    assert_error(srv.send(ep, headers=bad), 403)
    assert_error(srv.send(ep + "/export", headers=bad), 403)
    assert_error(srv.upload(CSV, headers=bad), 403)
    # checked before routing: unknown paths are rejected, not 404
    assert_error(srv.send("/no/such/route", headers=bad), 403)
    assert_error(srv.send("/convert", headers=bad), 403)


def test_allowlist_multiple_suffixes(launch, tmp_path):
    srv = launch(base_env(tmp_path, ORIGIN_ALLOWLIST="alpha.test,beta.test"))
    ok_endpoint(srv.upload(CSV, headers={"Referer": "https://alpha.test/"}))
    ok_endpoint(srv.upload(CSV, headers={"Referer": "https://x.beta.test/"}))
    assert_error(srv.upload(CSV, headers={"Referer": "https://gamma.test/"}), 403)


def test_no_allowlist_all_pass(launch, tmp_path):
    srv = launch(base_env(tmp_path))
    ok_endpoint(srv.upload(CSV))
    ok_endpoint(srv.upload(CSV, headers={"Referer": "https://anything.evil.org/"}))


# ================================================================ STORAGE_DIR

def test_storage_dir_created(launch, tmp_path):
    target = tmp_path / "nested" / "deeper" / "store"
    assert not target.exists()
    launch(base_env(tmp_path, STORAGE_DIR=str(target)))
    assert target.is_dir()


def test_storage_persists_convert_across_restart(launch, upstream, tmp_path):
    env = base_env(tmp_path)
    srv = launch(env)
    path = upstream.new_path(CSV)
    ep = ok_endpoint(srv.convert_src(upstream.url(path)))
    srv.stop()
    upstream.set(path, b"gone", status=404)
    srv2 = launch(env)
    assert rows_at(srv2, ep) == CSV_ROWS


def test_storage_persists_upload_across_restart(launch, tmp_path):
    env = base_env(tmp_path)
    srv = launch(env)
    ep = ok_endpoint(srv.upload(CSV2))
    srv.stop()
    srv2 = launch(env)
    assert rows_at(srv2, ep) == CSV2_ROWS
    r = srv2.send(ep + "/export")
    assert r.status == 200


def test_storage_separate_dirs_isolated(launch, tmp_path):
    srv = launch(base_env(tmp_path, STORAGE_DIR=str(tmp_path / "a")))
    ep = ok_endpoint(srv.upload(CSV2))
    srv.stop()
    srv2 = launch(base_env(tmp_path, STORAGE_DIR=str(tmp_path / "b")))
    assert_error(srv2.send(ep), 404)
