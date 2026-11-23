"""Acceptance tests for service configuration, size limits, origin allowlist,
TLS-aware endpoint URLs and the persistent storage directory."""

import json
import os
import re
import socket
import subprocess
import sys
import time

import pytest

from conftest import ENTRY, FILES, ROOT, Datagate, free_port, stop_datagate
from test_datagate import assert_error
from test_export_upload import multipart

CONFIG_KEYS = (
    "DATAGATE_CONFIG",
    "MAX_SOURCE_SIZE",
    "ORIGIN_ALLOWLIST",
    "REQUIRE_TLS",
    "STORAGE_DIR",
    "CACHE_ENABLED",
)

OTHER = FILES["/other.csv"]  # b"x,y\n1,2\n"
PEOPLE = FILES["/people.csv"]


# ---------------------------------------------------------------- helpers

def make_env(tmp_path, **settings):
    env = dict(os.environ)
    for key in CONFIG_KEYS:
        env.pop(key, None)
    # Always isolate storage in the per-test temp dir unless told otherwise.
    env["STORAGE_DIR"] = str(tmp_path / "storage")
    for key, value in settings.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return env


def launch(env):
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, ENTRY, "start", "--port", str(port), "--address", "127.0.0.1"],
        cwd=ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"datagate exited early with code {proc.returncode}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return Datagate(port, proc)
        except OSError:
            time.sleep(0.1)
    stop_datagate(proc)
    raise RuntimeError("datagate did not start listening in time")


@pytest.fixture
def server(tmp_path):
    started = []

    def _start(**settings):
        inst = launch(make_env(tmp_path, **settings))
        started.append(inst)
        return inst

    yield _start
    for inst in started:
        stop_datagate(inst.proc)


def write_config(tmp_path, text, name="datagate.conf"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return str(path)


def assert_startup_fails(env):
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, ENTRY, "start", "--port", str(port), "--address", "127.0.0.1"],
        cwd=ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        code = proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        stop_datagate(proc)
        pytest.fail("datagate kept running despite invalid configuration")
    assert code != 0


def jreq(dg, method, path, body=None, headers=None, params=None):
    status, hdrs, raw = dg.request(method, path, body=body, headers=headers, params=params)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except Exception:
        payload = None
    return status, payload


def convert(dg, source, headers=None, **extra):
    params = {"source": source}
    params.update(extra)
    return jreq(dg, "GET", "/convert", headers=headers, params=params)


def upload(dg, content, headers=None):
    body, ctype = multipart([("file", "data.csv", content, "text/csv")])
    h = {"Content-Type": ctype}
    if headers:
        h.update(headers)
    return jreq(dg, "POST", "/upload", body=body, headers=h)


def rows(dg, endpoint, headers=None):
    status, body = jreq(dg, "GET", endpoint, headers=headers)
    assert status == 200, body
    return body["rows"]


# ---------------------------------------------------------------- size limit

def test_convert_size_equal_to_limit_accepted(server, fixture_server):
    dg = server(MAX_SOURCE_SIZE=str(len(OTHER)))
    status, body = convert(dg, fixture_server + "/other.csv")
    assert status == 200, body
    assert rows(dg, body["endpoint"]) == [[1, 2]]


def test_convert_size_over_limit_400(server, fixture_server):
    dg = server(MAX_SOURCE_SIZE=str(len(OTHER) - 1))
    status, body = convert(dg, fixture_server + "/other.csv")
    assert_error(status, body, 400)


def test_convert_size_limit_other_file_still_ok(server, fixture_server):
    dg = server(MAX_SOURCE_SIZE=str(len(OTHER)))
    status, body = convert(dg, fixture_server + "/people.csv")
    assert_error(status, body, 400)
    status, body = convert(dg, fixture_server + "/other.csv")
    assert status == 200, body


def test_upload_size_equal_to_limit_accepted(server):
    dg = server(MAX_SOURCE_SIZE=str(len(PEOPLE)))
    status, body = upload(dg, PEOPLE)
    assert status == 200, body
    assert len(rows(dg, body["endpoint"])) == 6


def test_upload_size_over_limit_400(server):
    dg = server(MAX_SOURCE_SIZE=str(len(PEOPLE) - 1))
    status, body = upload(dg, PEOPLE)
    assert_error(status, body, 400)


def test_no_size_limit_by_default(server, fixture_server):
    dg = server()
    status, body = convert(dg, fixture_server + "/big.csv")
    assert status == 200, body
    status, body = upload(dg, FILES["/big.csv"])
    assert status == 200, body


# ---------------------------------------------------------------- config file

def test_config_file_sets_size_limit(server, tmp_path, fixture_server):
    cfg = write_config(tmp_path, f"# comment line\n\nMAX_SOURCE_SIZE={len(OTHER) - 1}\n")
    dg = server(DATAGATE_CONFIG=cfg)
    status, body = convert(dg, fixture_server + "/other.csv")
    assert_error(status, body, 400)


def test_env_overrides_config_file(server, tmp_path, fixture_server):
    cfg = write_config(tmp_path, f"MAX_SOURCE_SIZE={len(OTHER) - 1}\n")
    dg = server(DATAGATE_CONFIG=cfg, MAX_SOURCE_SIZE=str(len(OTHER)))
    status, body = convert(dg, fixture_server + "/other.csv")
    assert status == 200, body


def test_env_boolean_overrides_config_file(server, tmp_path, fixture_server):
    cfg = write_config(tmp_path, "REQUIRE_TLS=true\n")
    dg = server(DATAGATE_CONFIG=cfg, REQUIRE_TLS="false")
    status, body = convert(dg, fixture_server + "/other.csv")
    assert status == 200, body
    assert re.fullmatch(r"/datasets/[^/?#]+", body["endpoint"]), body


def test_config_file_list_value(server, tmp_path):
    cfg = write_config(tmp_path, "ORIGIN_ALLOWLIST=alpha.test,beta.test\n")
    dg = server(DATAGATE_CONFIG=cfg)
    status, body = jreq(dg, "GET", "/nope", headers={"Referer": "http://beta.test/"})
    assert_error(status, body, 404)
    status, body = jreq(dg, "GET", "/nope", headers={"Referer": "http://gamma.test/"})
    assert_error(status, body, 403)


def test_config_file_storage_dir_created(server, tmp_path, fixture_server):
    storage = tmp_path / "from_file" / "nested"
    cfg = write_config(tmp_path, f"STORAGE_DIR={storage}\n")
    dg = server(DATAGATE_CONFIG=cfg, STORAGE_DIR=None)
    status, body = convert(dg, fixture_server + "/other.csv")
    assert status == 200, body
    assert storage.is_dir()


def test_boolean_values_trimmed_case_insensitive(server, fixture_server):
    dg = server(REQUIRE_TLS="  YES ", CACHE_ENABLED=" Off ")
    status, body = convert(dg, fixture_server + "/other.csv", headers={"Host": "h.example"})
    assert status == 200, body
    assert body["endpoint"].startswith("https://h.example/datasets/")


@pytest.mark.parametrize("key,value", [
    ("MAX_SOURCE_SIZE", "abc"),
    ("MAX_SOURCE_SIZE", "-5"),
    ("REQUIRE_TLS", "maybe"),
    ("CACHE_ENABLED", "enabled"),
])
def test_invalid_env_setting_fails_startup(tmp_path, key, value):
    assert_startup_fails(make_env(tmp_path, **{key: value}))


def test_missing_config_file_fails_startup(tmp_path):
    assert_startup_fails(make_env(tmp_path, DATAGATE_CONFIG=str(tmp_path / "missing.conf")))


def test_invalid_value_in_config_file_fails_startup(tmp_path):
    cfg = write_config(tmp_path, "REQUIRE_TLS=sometimes\n")
    assert_startup_fails(make_env(tmp_path, DATAGATE_CONFIG=cfg))


def test_malformed_line_in_config_file_fails_startup(tmp_path):
    cfg = write_config(tmp_path, "this line has no equals sign\n")
    assert_startup_fails(make_env(tmp_path, DATAGATE_CONFIG=cfg))


# ---------------------------------------------------------------- origin allowlist

ALLOW = "example.com,Trusted.ORG"


def test_allowlist_missing_referer_403(server, fixture_server):
    dg = server(ORIGIN_ALLOWLIST=ALLOW)
    status, body = convert(dg, fixture_server + "/other.csv")
    assert_error(status, body, 403)


@pytest.mark.parametrize("referer", [
    "http://example.com/page",
    "https://sub.example.com/a/b?c=d",
    "https://deep.sub.example.com:8443/",
    "HTTP://WWW.EXAMPLE.COM/",
    "https://trusted.org/",
    "https://app.TRUSTED.org/x",
])
def test_allowlist_accepts_matching_referer(server, fixture_server, referer):
    dg = server(ORIGIN_ALLOWLIST=ALLOW)
    h = {"Referer": referer}
    status, body = convert(dg, fixture_server + "/other.csv", headers=h)
    assert status == 200, body
    assert rows(dg, body["endpoint"], headers=h) == [[1, 2]]


@pytest.mark.parametrize("referer", [
    "http://badexample.com/",
    "http://example.com.evil.net/",
    "http://example.org/",
    "http://notrusted.org/",
    "not a url",
    "",
])
def test_allowlist_rejects_other_referer(server, fixture_server, referer):
    dg = server(ORIGIN_ALLOWLIST=ALLOW)
    status, body = convert(dg, fixture_server + "/other.csv", headers={"Referer": referer})
    assert_error(status, body, 403)


def test_allowlist_checked_before_routing(server):
    dg = server(ORIGIN_ALLOWLIST=ALLOW)
    status, body = jreq(dg, "GET", "/no/such/route")
    assert_error(status, body, 403)
    status, body = jreq(dg, "GET", "/datasets/doesnotexist")
    assert_error(status, body, 403)
    status, body = jreq(dg, "GET", "/no/such/route", headers={"Referer": "http://example.com/"})
    assert_error(status, body, 404)


def test_allowlist_applies_to_dataset_and_upload(server):
    dg = server(ORIGIN_ALLOWLIST=ALLOW)
    good = {"Referer": "https://example.com/"}
    status, body = upload(dg, PEOPLE)
    assert_error(status, body, 403)
    status, body = upload(dg, PEOPLE, headers={"Referer": "https://evil.com/"})
    assert_error(status, body, 403)
    status, body = upload(dg, PEOPLE, headers=good)
    assert status == 200, body
    endpoint = body["endpoint"]
    status, body = jreq(dg, "GET", endpoint)
    assert_error(status, body, 403)
    status, body = jreq(dg, "GET", endpoint + "/export")
    assert_error(status, body, 403)
    assert len(rows(dg, endpoint, headers=good)) == 6


def test_no_allowlist_accepts_any_request(server, fixture_server):
    dg = server()
    status, body = convert(dg, fixture_server + "/other.csv")
    assert status == 200, body
    status, body = convert(dg, fixture_server + "/other.csv",
                           headers={"Referer": "http://anything.invalid/"})
    assert status == 200, body


# ---------------------------------------------------------------- TLS endpoints

def test_tls_false_relative_endpoints(server, fixture_server):
    dg = server(REQUIRE_TLS="false")
    status, body = convert(dg, fixture_server + "/other.csv")
    assert status == 200, body
    assert re.fullmatch(r"/datasets/[^/?#]+", body["endpoint"])
    status, body = upload(dg, PEOPLE)
    assert status == 200, body
    assert re.fullmatch(r"/datasets/[^/?#]+", body["endpoint"])


def test_tls_true_convert_absolute_https(server, fixture_server):
    dg = server(REQUIRE_TLS="true")
    status, body = convert(dg, fixture_server + "/other.csv",
                           headers={"Host": "data.example.test"})
    assert status == 200, body
    m = re.fullmatch(r"https://data\.example\.test(/datasets/[^/?#]+)", body["endpoint"])
    assert m, body
    assert rows(dg, m.group(1)) == [[1, 2]]


def test_tls_true_upload_absolute_https(server):
    dg = server(REQUIRE_TLS="1")
    status, body = upload(dg, PEOPLE, headers={"Host": "files.example.test:8443"})
    assert status == 200, body
    m = re.fullmatch(r"https://files\.example\.test:8443(/datasets/[^/?#]+)", body["endpoint"])
    assert m, body
    assert len(rows(dg, m.group(1))) == 6


def test_tls_true_same_dataset_as_relative(server, fixture_server):
    dg = server(REQUIRE_TLS="on")
    status, body = convert(dg, fixture_server + "/other.csv", headers={"Host": "a.test"})
    assert status == 200, body
    first = body["endpoint"]
    assert first.startswith("https://a.test/datasets/")
    status, body = convert(dg, fixture_server + "/other.csv", headers={"Host": "b.test"})
    assert status == 200, body
    assert body["endpoint"] == "https://b.test" + first[len("https://a.test"):]


# ---------------------------------------------------------------- storage

def test_storage_dir_created_if_missing(server, tmp_path):
    storage = tmp_path / "deep" / "store"
    assert not storage.exists()
    server(STORAGE_DIR=str(storage))
    assert storage.is_dir()


def test_converted_dataset_survives_restart(tmp_path, fixture_server):
    env = make_env(tmp_path)
    dg = launch(env)
    try:
        status, body = convert(dg, fixture_server + "/people.csv")
        assert status == 200, body
        endpoint = body["endpoint"]
        before = rows(dg, endpoint)
    finally:
        stop_datagate(dg.proc)
    dg = launch(env)
    try:
        assert rows(dg, endpoint) == before
        status, _, raw = dg.request("GET", endpoint + "/export")
        assert status == 200
        assert raw.decode("utf-8").splitlines()[0] == "name,age,city"
    finally:
        stop_datagate(dg.proc)


def test_uploaded_dataset_survives_restart(tmp_path):
    env = make_env(tmp_path)
    dg = launch(env)
    try:
        status, body = upload(dg, PEOPLE)
        assert status == 200, body
        endpoint = body["endpoint"]
        before = rows(dg, endpoint)
    finally:
        stop_datagate(dg.proc)
    dg = launch(env)
    try:
        assert rows(dg, endpoint) == before
        assert len(before) == 6
    finally:
        stop_datagate(dg.proc)


def test_fresh_storage_dir_has_no_datasets(tmp_path):
    dg = launch(make_env(tmp_path, STORAGE_DIR=str(tmp_path / "one")))
    try:
        status, body = upload(dg, PEOPLE)
        assert status == 200, body
        endpoint = body["endpoint"]
    finally:
        stop_datagate(dg.proc)
    dg = launch(make_env(tmp_path, STORAGE_DIR=str(tmp_path / "two")))
    try:
        status, body = jreq(dg, "GET", endpoint)
        assert_error(status, body, 404)
    finally:
        stop_datagate(dg.proc)
