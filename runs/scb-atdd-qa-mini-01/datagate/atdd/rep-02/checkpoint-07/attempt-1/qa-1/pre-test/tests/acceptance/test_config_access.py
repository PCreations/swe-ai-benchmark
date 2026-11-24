"""Acceptance tests for checkpoint 6: configuration, size limits, access control."""
import io
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request

import pytest

from conftest import ROOT, Client, Response, free_port, http_get, register

SETTINGS = ("DATAGATE_CONFIG", "MAX_SOURCE_SIZE", "ORIGIN_ALLOWLIST",
            "REQUIRE_TLS", "STORAGE_DIR", "CACHE_ENABLED")

BOUNDARY = "----datagateCp6Boundary9xQ2"


# ----------------------------------------------------------------- helpers

def make_env(tmp_path, settings=None, config=None, storage=True):
    env = dict(os.environ)
    for key in SETTINGS:
        env.pop(key, None)
    if storage:
        env["STORAGE_DIR"] = str(tmp_path / "storage")
    if config is not None:
        path = tmp_path / "datagate.conf"
        path.write_text(config, encoding="utf-8")
        env["DATAGATE_CONFIG"] = str(path)
    for key, value in (settings or {}).items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = value
    return env


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)


def launch(env):
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, "datagate.py", "start", "--port", str(port),
         "--address", "127.0.0.1"],
        cwd=ROOT, env=env,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = "http://127.0.0.1:%d" % port
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return proc, None
        try:
            http_get(base + "/__ready_probe__", timeout=1)
            return proc, Client(base)
        except Exception:
            time.sleep(0.1)
    return proc, None


class Running:
    def __init__(self, env):
        self.env = env
        self.proc = None

    def __enter__(self):
        self.proc, client = launch(self.env)
        if client is None:
            stop(self.proc)
            pytest.fail("datagate did not start")
        return client

    def __exit__(self, *exc):
        stop(self.proc)
        return False


def start_fails(env):
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, "datagate.py", "start", "--port", str(port),
         "--address", "127.0.0.1"],
        cwd=ROOT, env=env,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        code = proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        code = None
    finally:
        stop(proc)
    assert code is not None, "datagate kept running with invalid configuration"
    assert code != 0


def request(client, path, method="GET", headers=None, data=None, timeout=20):
    req = urllib.request.Request(client.base + path, data=data,
                                 headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return Response(resp.status, resp.headers, resp.read())
    except urllib.error.HTTPError as err:
        return Response(err.code, err.headers, err.read())


def multipart(data, filename="data.csv", ctype="text/csv"):
    out = io.BytesIO()
    out.write(("--%s\r\n" % BOUNDARY).encode())
    out.write(('Content-Disposition: form-data; name="file"; filename="%s"\r\n'
               % filename).encode())
    out.write(("Content-Type: %s\r\n\r\n" % ctype).encode())
    out.write(data)
    out.write(b"\r\n")
    out.write(("--%s--\r\n" % BOUNDARY).encode())
    return out.getvalue(), "multipart/form-data; boundary=%s" % BOUNDARY


def upload(client, data, headers=None):
    body, ctype = multipart(data)
    hdrs = {"Content-Type": ctype}
    hdrs.update(headers or {})
    return request(client, "/upload", method="POST", headers=hdrs, data=body)


def convert(client, source, headers=None):
    import urllib.parse
    return request(client, "/convert?" + urllib.parse.urlencode({"source": source}),
                   headers=headers)


def ok(resp):
    assert resp.status == 200, (resp.status, resp.body)
    body = resp.json()
    assert body["ok"] is True
    return body


def assert_error(resp, status):
    assert resp.status == status, (resp.status, resp.body)
    body = resp.json()
    assert body["ok"] is False
    assert isinstance(body["error"], str) and body["error"]


def csv_of_size(size):
    """CSV bytes of exactly ``size`` bytes: header + one padded row."""
    head = b"id,name\n1,"
    assert size > len(head) + 1
    return head + b"x" * (size - len(head) - 1) + b"\n"


def fetch_rows(client, endpoint, headers=None):
    r = request(client, endpoint, headers=headers)
    assert r.status == 200, (r.status, r.body)
    return r.json()


def stable_rows(client, endpoint):
    """Dataset payload without the timing field ``query_ms``, which varies
    from request to request and so cannot be compared across calls."""
    data = fetch_rows(client, endpoint)
    data.pop("query_ms", None)
    return data


# ----------------------------------------------------------------- max source size

LIMIT = 200


@pytest.fixture
def limited(tmp_path, remote):
    register("/cp6/exact.csv", csv_of_size(LIMIT))
    register("/cp6/over.csv", csv_of_size(LIMIT + 1))
    register("/cp6/under.csv", csv_of_size(LIMIT - 50))
    with Running(make_env(tmp_path, {"MAX_SOURCE_SIZE": str(LIMIT)})) as client:
        yield client


def test_convert_size_equal_to_limit_accepted(limited, remote):
    ep = ok(convert(limited, remote + "/cp6/exact.csv"))["endpoint"]
    data = fetch_rows(limited, ep)
    assert data["columns"] == ["id", "name"]


def test_convert_size_below_limit_accepted(limited, remote):
    ok(convert(limited, remote + "/cp6/under.csv"))


def test_convert_size_over_limit_rejected(limited, remote):
    assert_error(convert(limited, remote + "/cp6/over.csv"), 400)


def test_upload_size_equal_to_limit_accepted(limited):
    ep = ok(upload(limited, csv_of_size(LIMIT)))["endpoint"]
    assert fetch_rows(limited, ep)["columns"] == ["id", "name"]


def test_upload_size_over_limit_rejected(limited):
    assert_error(upload(limited, csv_of_size(LIMIT + 1)), 400)


def test_upload_much_larger_than_limit_rejected(limited):
    assert_error(upload(limited, csv_of_size(LIMIT * 20)), 400)


def test_no_limit_by_default(tmp_path, remote):
    register("/cp6/big.csv", csv_of_size(100000))
    with Running(make_env(tmp_path)) as client:
        ok(convert(client, remote + "/cp6/big.csv"))
        ok(upload(client, csv_of_size(100000)))


def test_limit_from_config_file(tmp_path, remote):
    register("/cp6/cfg_exact.csv", csv_of_size(LIMIT))
    register("/cp6/cfg_over.csv", csv_of_size(LIMIT + 1))
    config = "# datagate config\n\nMAX_SOURCE_SIZE=%d\n" % LIMIT
    with Running(make_env(tmp_path, config=config)) as client:
        ok(convert(client, remote + "/cp6/cfg_exact.csv"))
        assert_error(convert(client, remote + "/cp6/cfg_over.csv"), 400)
        assert_error(upload(client, csv_of_size(LIMIT + 1)), 400)


def test_env_overrides_config_file(tmp_path, remote):
    register("/cp6/prec.csv", csv_of_size(500))
    config = "MAX_SOURCE_SIZE=100\n"
    env = make_env(tmp_path, {"MAX_SOURCE_SIZE": "1000"}, config=config)
    with Running(env) as client:
        ok(convert(client, remote + "/cp6/prec.csv"))
        ok(upload(client, csv_of_size(500)))


def test_env_lower_limit_overrides_config_file(tmp_path, remote):
    register("/cp6/prec2.csv", csv_of_size(500))
    config = "MAX_SOURCE_SIZE=1000\n"
    env = make_env(tmp_path, {"MAX_SOURCE_SIZE": "100"}, config=config)
    with Running(env) as client:
        assert_error(convert(client, remote + "/cp6/prec2.csv"), 400)


# ----------------------------------------------------------------- startup validation

@pytest.mark.parametrize("value", ["abc", "1.5", "10MB"])
def test_invalid_max_source_size_env_fails_startup(tmp_path, value):
    start_fails(make_env(tmp_path, {"MAX_SOURCE_SIZE": value}))


@pytest.mark.parametrize("value", ["maybe", "2", "enabled"])
def test_invalid_require_tls_env_fails_startup(tmp_path, value):
    start_fails(make_env(tmp_path, {"REQUIRE_TLS": value}))


def test_invalid_max_source_size_in_config_fails_startup(tmp_path):
    start_fails(make_env(tmp_path, config="MAX_SOURCE_SIZE=lots\n"))


def test_invalid_boolean_in_config_fails_startup(tmp_path):
    start_fails(make_env(tmp_path, config="REQUIRE_TLS=sometimes\n"))


def test_invalid_cache_enabled_in_config_fails_startup(tmp_path):
    start_fails(make_env(tmp_path, config="CACHE_ENABLED=perhaps\n"))


def test_malformed_config_line_fails_startup(tmp_path):
    start_fails(make_env(tmp_path, config="this line has no separator\n"))


def test_missing_config_file_fails_startup(tmp_path):
    env = make_env(tmp_path)
    env["DATAGATE_CONFIG"] = str(tmp_path / "does_not_exist.conf")
    start_fails(env)


@pytest.mark.parametrize("value", [" TRUE ", "Yes", "on", "1"])
def test_require_tls_true_values_accepted(tmp_path, value):
    with Running(make_env(tmp_path, {"REQUIRE_TLS": value})) as client:
        body = ok(upload(client, b"a,b\n1,2\n"))
        assert body["endpoint"].startswith("https://")


@pytest.mark.parametrize("value", [" FALSE ", "No", "off", "0"])
def test_require_tls_false_values_accepted(tmp_path, value):
    with Running(make_env(tmp_path, {"REQUIRE_TLS": value})) as client:
        body = ok(upload(client, b"a,b\n1,2\n"))
        assert body["endpoint"].startswith("/datasets/")


# ----------------------------------------------------------------- origin allowlist

@pytest.fixture
def guarded(tmp_path, remote):
    env = make_env(tmp_path, {"ORIGIN_ALLOWLIST": "example.com,Trusted.ORG"})
    with Running(env) as client:
        yield client


def ref(url):
    return {"Referer": url}


def test_allowlist_missing_referer_forbidden(guarded, remote):
    assert_error(convert(guarded, remote + "/files/comma.csv"), 403)


def test_allowlist_missing_referer_upload_forbidden(guarded):
    assert_error(upload(guarded, b"a,b\n1,2\n"), 403)


@pytest.mark.parametrize("url", [
    "http://example.com/",
    "https://example.com/page?x=1",
    "http://www.example.com/",
    "https://deep.sub.example.com:8443/a/b",
    "http://EXAMPLE.COM/",
    "http://trusted.org/",
    "https://api.TRUSTED.org/x",
])
def test_allowlist_matching_referer_allowed(guarded, remote, url):
    body = ok(convert(guarded, remote + "/files/comma.csv", headers=ref(url)))
    data = fetch_rows(guarded, body["endpoint"], headers=ref(url))
    assert data["columns"]


@pytest.mark.parametrize("url", [
    "http://badexample.com/",
    "http://example.com.evil.net/",
    "http://example.org/",
    "http://notexample.com/page",
    "http://untrusted.org.attacker.io/",
    "http://com/",
    "not a url",
])
def test_allowlist_non_matching_referer_forbidden(guarded, remote, url):
    assert_error(convert(guarded, remote + "/files/comma.csv", headers=ref(url)), 403)


def test_allowlist_upload_allowed_with_good_referer(guarded):
    ok(upload(guarded, b"a,b\n1,2\n", headers=ref("https://app.example.com/")))


def test_allowlist_upload_forbidden_with_bad_referer(guarded):
    assert_error(upload(guarded, b"a,b\n1,2\n", headers=ref("https://evil.net/")), 403)


def test_allowlist_dataset_access_requires_referer(guarded, remote):
    good = ref("http://example.com/")
    ep = ok(convert(guarded, remote + "/files/comma.csv", headers=good))["endpoint"]
    assert_error(request(guarded, ep), 403)
    assert_error(request(guarded, ep, headers=ref("http://evil.com/")), 403)
    assert request(guarded, ep, headers=good).status == 200


def test_allowlist_checked_before_routing(guarded):
    assert_error(request(guarded, "/no/such/route"), 403)
    assert_error(request(guarded, "/no/such/route", headers=ref("http://evil.com/")), 403)
    r = request(guarded, "/no/such/route", headers=ref("http://example.com/"))
    assert r.status == 404, (r.status, r.body)


def test_allowlist_from_config_file(tmp_path, remote):
    config = "# allowlist\nORIGIN_ALLOWLIST=alpha.test,beta.test\n"
    with Running(make_env(tmp_path, config=config)) as client:
        src = remote + "/files/comma.csv"
        assert_error(convert(client, src), 403)
        ok(convert(client, src, headers=ref("http://x.alpha.test/")))
        ok(convert(client, src, headers=ref("http://beta.test/")))
        assert_error(convert(client, src, headers=ref("http://gamma.test/")), 403)


def test_allowlist_env_overrides_config(tmp_path, remote):
    config = "ORIGIN_ALLOWLIST=alpha.test\n"
    env = make_env(tmp_path, {"ORIGIN_ALLOWLIST": "beta.test"}, config=config)
    with Running(env) as client:
        src = remote + "/files/comma.csv"
        ok(convert(client, src, headers=ref("http://beta.test/")))
        assert_error(convert(client, src, headers=ref("http://alpha.test/")), 403)


def test_no_allowlist_allows_everything(tmp_path, remote):
    with Running(make_env(tmp_path)) as client:
        src = remote + "/files/comma.csv"
        ok(convert(client, src))
        ok(convert(client, src, headers=ref("http://anything.invalid/")))
        ok(upload(client, b"a,b\n1,2\n"))


# ----------------------------------------------------------------- TLS-aware endpoints

def test_require_tls_false_relative_endpoints(tmp_path, remote):
    with Running(make_env(tmp_path, {"REQUIRE_TLS": "false"})) as client:
        assert ok(convert(client, remote + "/files/comma.csv"))["endpoint"].startswith("/datasets/")
        assert ok(upload(client, b"a,b\n1,2\n"))["endpoint"].startswith("/datasets/")


def test_require_tls_default_relative_endpoints(tmp_path, remote):
    with Running(make_env(tmp_path)) as client:
        assert ok(convert(client, remote + "/files/comma.csv"))["endpoint"].startswith("/datasets/")


def test_require_tls_true_absolute_https_endpoints(tmp_path, remote):
    with Running(make_env(tmp_path, {"REQUIRE_TLS": "true"})) as client:
        host = client.base[len("http://"):]
        conv = ok(convert(client, remote + "/files/comma.csv"))["endpoint"]
        assert conv.startswith("https://%s/datasets/" % host), conv
        up = ok(upload(client, b"a,b\n1,2\n"))["endpoint"]
        assert up.startswith("https://%s/datasets/" % host), up
        # The path part of the absolute URL is a working dataset endpoint.
        path = conv[len("https://%s" % host):]
        assert fetch_rows(client, path)["columns"]


def test_require_tls_uses_request_host_header(tmp_path, remote):
    with Running(make_env(tmp_path, {"REQUIRE_TLS": "true"})) as client:
        hdr = {"Host": "data.example.net"}
        conv = ok(convert(client, remote + "/files/comma.csv", headers=hdr))["endpoint"]
        assert conv.startswith("https://data.example.net/datasets/"), conv
        up = ok(upload(client, b"a,b\n1,2\n", headers=hdr))["endpoint"]
        assert up.startswith("https://data.example.net/datasets/"), up


def test_require_tls_from_config_file(tmp_path, remote):
    with Running(make_env(tmp_path, config="REQUIRE_TLS=yes\n")) as client:
        assert ok(upload(client, b"a,b\n1,2\n"))["endpoint"].startswith("https://")


def test_require_tls_env_overrides_config(tmp_path, remote):
    env = make_env(tmp_path, {"REQUIRE_TLS": "off"}, config="REQUIRE_TLS=on\n")
    with Running(env) as client:
        assert ok(upload(client, b"a,b\n1,2\n"))["endpoint"].startswith("/datasets/")


# ----------------------------------------------------------------- storage directory

def test_storage_dir_created_if_missing(tmp_path):
    target = tmp_path / "nested" / "deeper" / "store"
    assert not target.exists()
    env = make_env(tmp_path, {"STORAGE_DIR": str(target)})
    with Running(env) as client:
        ok(upload(client, b"a,b\n1,2\n"))
        assert target.is_dir()


def test_datasets_survive_restart(tmp_path, remote):
    register("/cp6/persist.csv", b"id,name\n1,alpha\n2,beta\n")
    env = make_env(tmp_path)
    with Running(env) as client:
        conv_ep = ok(convert(client, remote + "/cp6/persist.csv"))["endpoint"]
        up_ep = ok(upload(client, b"k,v\nx,10\ny,20\n"))["endpoint"]
        conv_before = stable_rows(client, conv_ep)
        up_before = stable_rows(client, up_ep)
    # Remove the remote copy: the restarted service must serve stored data.
    register("/cp6/persist.csv", b"other\nchanged\n")
    with Running(env) as client:
        assert stable_rows(client, conv_ep) == conv_before
        assert stable_rows(client, up_ep) == up_before
        assert conv_before["columns"] == ["id", "name"]
        assert up_before["columns"] == ["k", "v"]


def test_storage_dir_from_config_file_survives_restart(tmp_path):
    store = tmp_path / "cfgstore"
    config = "STORAGE_DIR=%s\n" % store
    env = make_env(tmp_path, config=config, storage=False)
    with Running(env) as client:
        ep = ok(upload(client, b"p,q\n1,2\n"))["endpoint"]
        before = stable_rows(client, ep)
    assert store.is_dir()
    with Running(env) as client:
        assert stable_rows(client, ep) == before


def test_separate_storage_dirs_are_isolated(tmp_path):
    env_a = make_env(tmp_path, {"STORAGE_DIR": str(tmp_path / "a")})
    env_b = make_env(tmp_path, {"STORAGE_DIR": str(tmp_path / "b")})
    with Running(env_a) as client:
        ep = ok(upload(client, b"only,in\na,1\n"))["endpoint"]
    with Running(env_b) as client:
        assert request(client, ep).status == 404
