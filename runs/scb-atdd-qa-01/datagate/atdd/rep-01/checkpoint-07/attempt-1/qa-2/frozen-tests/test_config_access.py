"""Acceptance tests for checkpoint 6: configuration, size limits, access control.

Only the public interface is used: ``python datagate.py start`` launched with a
controlled environment (direct variables and/or a ``DATAGATE_CONFIG`` file),
plus HTTP requests.
"""

import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest

from conftest import (ENTRY, HTTP_TIMEOUT, ROOT, SOURCES, STARTUP_TIMEOUT,
                      Response, free_port)
from test_export_upload import multipart

SETTINGS = ("MAX_SOURCE_SIZE", "ORIGIN_ALLOWLIST", "REQUIRE_TLS",
            "STORAGE_DIR", "CACHE_ENABLED", "DATAGATE_CONFIG")


# --------------------------------------------------------------------------
# launcher
# --------------------------------------------------------------------------

def make_env(storage, settings=None, config=None):
    env = dict(os.environ)
    for k in SETTINGS:
        env.pop(k, None)
    env["STORAGE_DIR"] = str(storage)
    if config is not None:
        env["DATAGATE_CONFIG"] = str(config)
    for k, v in (settings or {}).items():
        if v is None:
            env.pop(k, None)
        else:
            env[k] = v
    return env


class Proc:
    def __init__(self, env):
        self.port = free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.proc = subprocess.Popen(
            [sys.executable, ENTRY, "start", "--port", str(self.port),
             "--address", "127.0.0.1"],
            cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        deadline = time.monotonic() + STARTUP_TIMEOUT
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(
                    f"datagate exited early with code {self.proc.returncode}")
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=0.5):
                    return
            except OSError:
                time.sleep(0.1)
        self.stop()
        raise RuntimeError("datagate did not start listening in time")

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=10)


@pytest.fixture
def launch(tmp_path):
    started = []
    default_storage = tmp_path / "storage"

    def _launch(settings=None, config=None, storage=None):
        p = Proc(make_env(storage or default_storage, settings, config))
        started.append(p)
        return p

    yield _launch
    for p in started:
        p.stop()


def assert_startup_fails(env):
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, ENTRY, "start", "--port", str(port),
         "--address", "127.0.0.1"],
        cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        code = proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)
        pytest.fail("datagate started despite invalid configuration")
    assert code != 0


def write_config(tmp_path, text, name="datagate.conf"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


# --------------------------------------------------------------------------
# HTTP helpers
# --------------------------------------------------------------------------

def request(url, method="GET", body=None, headers=None):
    req = urllib.request.Request(url, data=body, headers=headers or {},
                                 method=method)
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
            return Response(r.status, r.headers, r.read())
    except urllib.error.HTTPError as e:
        try:
            raw = e.read()
        finally:
            e.close()
        return Response(e.code, e.headers, raw)


def convert(base, source, headers=None):
    qs = urllib.parse.urlencode({"source": source})
    return request(f"{base}/convert?{qs}", headers=headers)


def upload(base, data, filename="data.csv", headers=None):
    body, ctype = multipart([("file", filename, data)])
    h = {"Content-Type": ctype}
    h.update(headers or {})
    return request(f"{base}/upload", method="POST", body=body, headers=h)


def assert_error(resp, status):
    assert resp.status == status, (resp.status, resp.raw)
    body = resp.json()
    assert body.get("ok") is False, body
    assert isinstance(body.get("error"), str) and body["error"], body


def ok_endpoint(resp):
    assert resp.status == 200, (resp.status, resp.raw)
    body = resp.json()
    assert body["ok"] is True, body
    return body["endpoint"]


def dataset_rows(base, endpoint, headers=None):
    resp = request(base + endpoint, headers=headers)
    assert resp.status == 200, (resp.status, resp.raw)
    return resp.json()["rows"]


SAME = SOURCES["/same.csv"]          # b"a,b\n1,2\n"
OTHER = SOURCES["/other.csv"]        # b"a,b\n3,4\n"


# --------------------------------------------------------------------------
# MAX_SOURCE_SIZE
# --------------------------------------------------------------------------

def test_convert_size_equal_to_limit_accepted(launch, source_base):
    dg = launch({"MAX_SOURCE_SIZE": str(len(SAME))})
    ep = ok_endpoint(convert(dg.base, source_base + "/same.csv"))
    assert dataset_rows(dg.base, ep) == [[1, 2]]


def test_convert_size_over_limit_rejected(launch, source_base):
    dg = launch({"MAX_SOURCE_SIZE": str(len(SAME) - 1)})
    resp = convert(dg.base, source_base + "/same.csv")
    assert_error(resp, 400)
    assert set(resp.json()) == {"ok", "error"}


def test_convert_large_source_rejected_small_accepted(launch, source_base):
    dg = launch({"MAX_SOURCE_SIZE": "100"})
    assert len(SOURCES["/rows150.csv"]) > 100
    assert_error(convert(dg.base, source_base + "/rows150.csv"), 400)
    ok_endpoint(convert(dg.base, source_base + "/other.csv"))


def test_convert_unset_limit_no_max(launch, source_base):
    dg = launch()
    ep = ok_endpoint(convert(dg.base, source_base + "/rows150.csv"))
    resp = request(dg.base + ep)
    assert resp.status == 200


def test_upload_size_equal_to_limit_accepted(launch):
    dg = launch({"MAX_SOURCE_SIZE": str(len(OTHER))})
    ep = ok_endpoint(upload(dg.base, OTHER))
    assert dataset_rows(dg.base, ep) == [[3, 4]]


def test_upload_size_over_limit_rejected(launch):
    dg = launch({"MAX_SOURCE_SIZE": str(len(OTHER) - 1)})
    resp = upload(dg.base, OTHER)
    assert_error(resp, 400)
    assert set(resp.json()) == {"ok", "error"}


def test_upload_unset_limit_no_max(launch):
    dg = launch()
    ok_endpoint(upload(dg.base, SOURCES["/rows150.csv"]))


# --------------------------------------------------------------------------
# ORIGIN_ALLOWLIST
# --------------------------------------------------------------------------

@pytest.mark.parametrize("referer", [
    "https://example.com/page",
    "https://app.example.com/",
    "http://deep.sub.example.com:8080/x?y=1",
    "https://APP.Example.COM/",
    "https://other.org/",
])
def test_allowlist_accepts_matching_referer(launch, source_base, referer):
    dg = launch({"ORIGIN_ALLOWLIST": "example.com,other.org"})
    h = {"Referer": referer}
    ep = ok_endpoint(convert(dg.base, source_base + "/same.csv", headers=h))
    assert dataset_rows(dg.base, ep, headers=h) == [[1, 2]]


def test_allowlist_case_insensitive_suffix(launch, source_base):
    dg = launch({"ORIGIN_ALLOWLIST": "Example.COM"})
    ok_endpoint(convert(dg.base, source_base + "/same.csv",
                        headers={"Referer": "https://www.example.com/"}))


@pytest.mark.parametrize("referer", [
    "https://badexample.com/",
    "https://example.com.evil.net/",
    "https://example.org/",
    "https://notother.org/",
    "not a url",
])
def test_allowlist_rejects_non_matching_referer(launch, source_base, referer):
    dg = launch({"ORIGIN_ALLOWLIST": "example.com,other.org"})
    resp = convert(dg.base, source_base + "/same.csv",
                   headers={"Referer": referer})
    assert_error(resp, 403)
    assert set(resp.json()) == {"ok", "error"}


def test_allowlist_missing_referer_rejected(launch, source_base):
    dg = launch({"ORIGIN_ALLOWLIST": "example.com"})
    resp = convert(dg.base, source_base + "/same.csv")
    assert_error(resp, 403)
    assert set(resp.json()) == {"ok", "error"}


def test_allowlist_checked_before_routing(launch, source_base):
    dg = launch({"ORIGIN_ALLOWLIST": "example.com"})
    good = {"Referer": "https://example.com/"}
    ep = ok_endpoint(convert(dg.base, source_base + "/same.csv", headers=good))
    # Dataset, export and unknown routes are all rejected without Referer.
    assert_error(request(dg.base + ep), 403)
    assert_error(request(dg.base + ep + "/export"), 403)
    assert_error(request(dg.base + "/no/such/route"), 403)
    assert_error(request(dg.base + "/no/such/route",
                         headers={"Referer": "https://evil.net/"}), 403)
    # Unknown route with an allowed Referer reaches routing (404).
    assert_error(request(dg.base + "/no/such/route", headers=good), 404)


def test_allowlist_applies_to_upload(launch):
    dg = launch({"ORIGIN_ALLOWLIST": "example.com"})
    assert_error(upload(dg.base, SAME), 403)
    assert_error(upload(dg.base, SAME,
                        headers={"Referer": "https://evil.net/"}), 403)
    ok_endpoint(upload(dg.base, SAME,
                       headers={"Referer": "https://up.example.com/"}))


def test_no_allowlist_all_requests_pass(launch, source_base):
    dg = launch()
    ep = ok_endpoint(convert(dg.base, source_base + "/same.csv"))
    assert dataset_rows(dg.base, ep) == [[1, 2]]
    ok_endpoint(convert(dg.base, source_base + "/other.csv",
                        headers={"Referer": "https://anything.invalid/"}))


# --------------------------------------------------------------------------
# REQUIRE_TLS
# --------------------------------------------------------------------------

@pytest.mark.parametrize("value", [None, "false", "0", "no", "OFF"])
def test_tls_off_relative_endpoints(launch, source_base, value):
    dg = launch({"REQUIRE_TLS": value})
    ep = ok_endpoint(convert(dg.base, source_base + "/same.csv"))
    assert ep.startswith("/datasets/"), ep
    ep2 = ok_endpoint(upload(dg.base, OTHER))
    assert ep2.startswith("/datasets/"), ep2


@pytest.mark.parametrize("value", ["true", "1", "yes", "ON", " True "])
def test_tls_on_absolute_https_endpoints(launch, source_base, value):
    dg = launch({"REQUIRE_TLS": value})
    host = f"127.0.0.1:{dg.port}"
    prefix = f"https://{host}/datasets/"
    ep = ok_endpoint(convert(dg.base, source_base + "/same.csv"))
    assert ep.startswith(prefix), ep
    assert dataset_rows(dg.base, ep[len(f"https://{host}"):]) == [[1, 2]]
    ep2 = ok_endpoint(upload(dg.base, OTHER))
    assert ep2.startswith(prefix), ep2
    assert dataset_rows(dg.base, ep2[len(f"https://{host}"):]) == [[3, 4]]


def test_tls_on_uses_request_host_header(launch, source_base):
    dg = launch({"REQUIRE_TLS": "true"})
    ep = ok_endpoint(convert(dg.base, source_base + "/same.csv",
                             headers={"Host": "data.example.test"}))
    assert ep.startswith("https://data.example.test/datasets/"), ep


# --------------------------------------------------------------------------
# STORAGE_DIR
# --------------------------------------------------------------------------

def test_storage_dir_created_if_missing(launch, tmp_path):
    storage = tmp_path / "nested" / "deeper" / "store"
    assert not storage.exists()
    launch(storage=storage)
    assert storage.is_dir()


def test_converted_dataset_survives_restart(launch, source_base, tmp_path):
    storage = tmp_path / "persist"
    first = launch(storage=storage)
    ep = ok_endpoint(convert(first.base, source_base + "/restart.csv"))
    first.stop()
    second = launch(storage=storage)
    # Queried directly, without re-ingesting.
    assert dataset_rows(second.base, ep) == [[5, 6]]


def test_uploaded_dataset_survives_restart(launch, tmp_path):
    storage = tmp_path / "persist_up"
    first = launch(storage=storage)
    ep = ok_endpoint(upload(first.base, b"k,v\nx,9\n"))
    first.stop()
    second = launch(storage=storage)
    assert dataset_rows(second.base, ep) == [["x", 9]]


def test_fresh_storage_dir_does_not_have_dataset(launch, source_base, tmp_path):
    first = launch(storage=tmp_path / "s1")
    ep = ok_endpoint(upload(first.base, b"k,v\nonly,1\n"))
    first.stop()
    second = launch(storage=tmp_path / "s2")
    resp = request(second.base + ep)
    assert_error(resp, 404)


# --------------------------------------------------------------------------
# DATAGATE_CONFIG file and precedence
# --------------------------------------------------------------------------

def test_config_file_settings_applied(launch, source_base, tmp_path):
    cfg = write_config(tmp_path, (
        "# datagate configuration\n"
        "\n"
        f"MAX_SOURCE_SIZE={len(SAME)}\n"
        "  # indented comment\n"
        "REQUIRE_TLS=true\n"
        "ORIGIN_ALLOWLIST=example.com,other.org\n"
        "\n"
    ))
    dg = launch(config=cfg)
    good = {"Referer": "https://www.other.org/"}
    ep = ok_endpoint(convert(dg.base, source_base + "/same.csv", headers=good))
    assert ep.startswith(f"https://127.0.0.1:{dg.port}/datasets/"), ep
    assert_error(convert(dg.base, source_base + "/rows150.csv", headers=good), 400)
    assert_error(convert(dg.base, source_base + "/same.csv"), 403)
    ok_endpoint(convert(dg.base, source_base + "/other.csv",
                        headers={"Referer": "https://example.com/"}))


def test_config_file_storage_dir(launch, source_base, tmp_path):
    storage = tmp_path / "from_config"
    cfg = write_config(tmp_path, f"STORAGE_DIR={storage}\n")
    # No STORAGE_DIR in the environment: the file value applies.
    dg = launch({"STORAGE_DIR": None}, config=cfg)
    assert storage.is_dir()
    ep = ok_endpoint(upload(dg.base, b"p,q\nz,1\n"))
    dg.stop()
    dg2 = launch({"STORAGE_DIR": None}, config=cfg)
    assert dataset_rows(dg2.base, ep) == [["z", 1]]


def test_env_overrides_config_file(launch, source_base, tmp_path):
    cfg = write_config(tmp_path, (
        "MAX_SOURCE_SIZE=1\n"
        "REQUIRE_TLS=true\n"
        "ORIGIN_ALLOWLIST=example.com\n"
    ))
    dg = launch({"MAX_SOURCE_SIZE": "100000", "REQUIRE_TLS": "false",
                 "ORIGIN_ALLOWLIST": "other.org"}, config=cfg)
    h = {"Referer": "https://other.org/"}
    ep = ok_endpoint(convert(dg.base, source_base + "/same.csv", headers=h))
    assert ep.startswith("/datasets/"), ep
    assert_error(convert(dg.base, source_base + "/same.csv",
                         headers={"Referer": "https://example.com/"}), 403)


def test_config_file_cache_enabled_false(launch, tmp_path):
    cfg = write_config(tmp_path, "CACHE_ENABLED=false\n")
    dg = launch(config=cfg)
    # Service starts and works with the setting from the file.
    ok_endpoint(upload(dg.base, SAME))


@pytest.mark.parametrize("text", [
    "MAX_SOURCE_SIZE=abc\n",
    "MAX_SOURCE_SIZE=12.5\n",
    "REQUIRE_TLS=maybe\n",
    "CACHE_ENABLED=2\n",
])
def test_invalid_config_file_fails_startup(tmp_path, text):
    cfg = write_config(tmp_path, text)
    assert_startup_fails(make_env(tmp_path / "st", config=cfg))


def test_missing_config_file_fails_startup(tmp_path):
    assert_startup_fails(make_env(tmp_path / "st",
                                  config=tmp_path / "does_not_exist.conf"))


@pytest.mark.parametrize("key,value", [
    ("MAX_SOURCE_SIZE", "lots"),
    ("REQUIRE_TLS", "sure"),
    ("REQUIRE_TLS", "2"),
])
def test_invalid_env_setting_fails_startup(tmp_path, key, value):
    assert_startup_fails(make_env(tmp_path / "st", {key: value}))


def test_env_false_overrides_file_true(launch, source_base, tmp_path):
    cfg = write_config(tmp_path, "REQUIRE_TLS=true\n")
    dg = launch({"REQUIRE_TLS": "false"}, config=cfg)
    ep = ok_endpoint(convert(dg.base, source_base + "/same.csv"))
    assert ep.startswith("/datasets/")
