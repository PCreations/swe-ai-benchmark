"""Acceptance tests: /_health alias, /_ops/drain, --ops_secret, --id_seed user_id cookie."""
import json
import re
from http.cookies import SimpleCookie
from urllib.parse import urlencode

import pytest

from conftest import free_port

SECRET = "s3cretvalue"
SEED = "my-seed-value"
NOTE_LOCATION_RE = re.compile(r"^/n/([a-zA-Z0-9]{4,12})$")
URL_SAFE_RE = re.compile(r"^[A-Za-z0-9._~=%-]+$")


def start(make_server, args=None, env=None):
    port = free_port()
    return make_server(port, args=["--host", "127.0.0.1", "--port", str(port), *(args or [])], env=env)


def ctype(resp):
    return (resp.header("Content-Type") or "").split(";")[0].strip().lower()


def assert_json(resp, status, expected):
    assert resp.status == status, (resp.status, resp.body)
    assert ctype(resp) == "application/json"
    assert not resp.body.endswith(b"\n")
    assert json.loads(resp.text) == expected


def drain(srv, auth=None):
    headers = {} if auth is None else {"Authorization": auth}
    return srv.request("GET", "/_ops/drain", headers=headers)


def set_cookies(resp):
    jar = SimpleCookie()
    for k, v in resp.headers:
        if k.lower() == "set-cookie":
            jar.load(v)
    return jar


def user_id_from(resp):
    jar = set_cookies(resp)
    return jar["user_id"].value if "user_id" in jar else None


def submit(srv, content="hello world", cookie=None):
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    if cookie is not None:
        headers["Cookie"] = cookie
    r = srv.request("POST", "/submit", body=urlencode({"content": content, "mode": ""}).encode(), headers=headers)
    assert r.status == 302, (r.status, r.body)
    assert NOTE_LOCATION_RE.match(r.header("Location") or "")
    return r


# ---------------------------------------------------------------- /_health

def test_underscore_health_matches_health(server):
    a = server.get("/health")
    b = server.get("/_health")
    assert b.status == a.status == 200
    assert ctype(b) == ctype(a) == "application/json"
    assert b.body == a.body


def test_underscore_health_with_secrets_configured(make_server):
    srv = start(make_server, ["--ops_secret", SECRET, "--id_seed", SEED])
    a = srv.get("/health")
    b = srv.get("/_health")
    assert b.status == a.status == 200
    assert b.body == a.body


# ---------------------------------------------------------------- drain

def test_drain_success_and_health_drained(make_server):
    srv = start(make_server, ["--ops_secret", SECRET])
    assert_json(drain(srv, f"Bearer {SECRET}"), 200, {"status": "ok"})
    for path in ("/health", "/_health"):
        assert_json(srv.get(path), 404, {"status": "drained"})


def test_drain_is_idempotent(make_server):
    srv = start(make_server, ["--ops_secret", SECRET])
    assert_json(drain(srv, f"Bearer {SECRET}"), 200, {"status": "ok"})
    assert_json(drain(srv, f"Bearer {SECRET}"), 200, {"status": "ok"})
    assert_json(srv.get("/health"), 404, {"status": "drained"})
    assert_json(srv.get("/_health"), 404, {"status": "drained"})


def test_drain_secret_from_env(make_server):
    srv = start(make_server, env={"TEXTDROP_OPS_SECRET": SECRET})
    assert_json(drain(srv, "Bearer wrong"), 401, {"error": "unauthorized"})
    assert_json(drain(srv, f"Bearer {SECRET}"), 200, {"status": "ok"})
    assert_json(srv.get("/health"), 404, {"status": "drained"})


@pytest.mark.parametrize(
    "auth",
    [
        None,
        "",
        SECRET,
        "Bearer",
        "Bearer ",
        "Bearer wrong",
        f"Bearer {SECRET}x",
        f"Bearer {SECRET[:-1]}",
        f"bearer {SECRET}",
        f"Basic {SECRET}",
        f"Token {SECRET}",
    ],
)
def test_drain_unauthorized(make_server, auth):
    srv = start(make_server, ["--ops_secret", SECRET])
    assert_json(drain(srv, auth), 401, {"error": "unauthorized"})
    # Health stays active after a failed drain.
    h = srv.get("/health")
    assert h.status == 200
    assert json.loads(h.text) == {"status": "active"}
    assert srv.get("/_health").status == 200


@pytest.mark.parametrize("auth", [None, "", "Bearer", "Bearer ", "Bearer anything"])
def test_drain_without_configured_secret_always_401(make_server, auth):
    srv = start(make_server)
    assert_json(drain(srv, auth), 401, {"error": "unauthorized"})
    assert srv.get("/health").status == 200


@pytest.mark.parametrize("auth", [None, "", "Bearer", "Bearer "])
def test_drain_with_empty_secret_always_401(make_server, auth):
    srv = start(make_server, ["--ops_secret", ""])
    assert_json(drain(srv, auth), 401, {"error": "unauthorized"})
    assert srv.get("/health").status == 200


def test_drain_with_empty_env_secret_always_401(make_server):
    srv = start(make_server, env={"TEXTDROP_OPS_SECRET": ""})
    assert_json(drain(srv, "Bearer "), 401, {"error": "unauthorized"})
    assert_json(drain(srv, "Bearer"), 401, {"error": "unauthorized"})
    assert srv.get("/health").status == 200


def test_other_endpoints_work_after_drain(make_server):
    srv = start(make_server, ["--ops_secret", SECRET])
    assert drain(srv, f"Bearer {SECRET}").status == 200
    r = submit(srv, "after drain")
    note_id = NOTE_LOCATION_RE.match(r.header("Location")).group(1)
    v = srv.get(f"/n/{note_id}")
    assert v.status == 200
    assert "after drain" in v.text
    raw = srv.get(f"/n/{note_id}/text")
    assert raw.status == 200
    assert raw.text == "after drain"
    assert srv.get("/").status == 200
    assert srv.get("/robots.txt").status == 200


def test_failed_drain_after_drain_does_not_undrain(make_server):
    srv = start(make_server, ["--ops_secret", SECRET])
    assert drain(srv, f"Bearer {SECRET}").status == 200
    assert_json(drain(srv, "Bearer wrong"), 401, {"error": "unauthorized"})
    assert_json(srv.get("/health"), 404, {"status": "drained"})


# ---------------------------------------------------------------- user_id cookie

def test_no_cookie_without_id_seed(make_server):
    srv = start(make_server, ["--ops_secret", SECRET])
    r = submit(srv)
    assert user_id_from(r) is None


def test_no_cookie_without_id_seed_even_with_incoming_cookie(server):
    r = submit(server, cookie="user_id=whatever")
    assert user_id_from(r) is None


def test_cookie_set_on_submit_with_id_seed(make_server):
    srv = start(make_server, ["--id_seed", SEED])
    r = submit(srv)
    token = user_id_from(r)
    assert token
    assert URL_SAFE_RE.match(token), token


def test_cookie_set_with_id_seed_from_env(make_server):
    srv = start(make_server, env={"TEXTDROP_ID_SEED": SEED})
    token = user_id_from(submit(srv))
    assert token
    assert URL_SAFE_RE.match(token), token


def test_cookie_set_on_json_submit(make_server):
    srv = start(make_server, ["--id_seed", SEED])
    r = srv.request(
        "POST",
        "/submit",
        body=json.dumps({"content": "json note"}).encode(),
        headers={"Content-Type": "application/json"},
    )
    assert r.status == 302, r.body
    assert user_id_from(r)


def test_valid_cookie_is_preserved(make_server):
    srv = start(make_server, ["--id_seed", SEED])
    token = user_id_from(submit(srv))
    assert token
    for content in ("second", "third"):
        again = user_id_from(submit(srv, content, cookie=f"user_id={token}"))
        assert again is None or again == token


def test_valid_cookie_preserved_across_restart_same_seed(make_server):
    srv1 = start(make_server, ["--id_seed", SEED])
    token = user_id_from(submit(srv1))
    srv1.stop()
    srv2 = start(make_server, ["--id_seed", SEED])
    again = user_id_from(submit(srv2, cookie=f"user_id={token}"))
    assert again is None or again == token


def test_cookie_from_other_seed_is_replaced(make_server):
    srv_a = start(make_server, ["--id_seed", "seed-A"])
    token_a = user_id_from(submit(srv_a))
    srv_b = start(make_server, ["--id_seed", "seed-B"])
    new = user_id_from(submit(srv_b, cookie=f"user_id={token_a}"))
    assert new
    assert new != token_a
    # The replacement is valid for seed-B and preserved thereafter.
    again = user_id_from(submit(srv_b, "x", cookie=f"user_id={new}"))
    assert again is None or again == new


@pytest.mark.parametrize("bad", ["garbage", "abc.def", "0", "user"])
def test_invalid_cookie_is_replaced(make_server, bad):
    srv = start(make_server, ["--id_seed", SEED])
    new = user_id_from(submit(srv, cookie=f"user_id={bad}"))
    assert new
    assert new != bad
    assert URL_SAFE_RE.match(new)
    again = user_id_from(submit(srv, "y", cookie=f"user_id={new}"))
    assert again is None or again == new


def test_tampered_cookie_is_replaced(make_server):
    srv = start(make_server, ["--id_seed", SEED])
    token = user_id_from(submit(srv))
    assert token
    # Alter a middle character (all bits significant in base64/hex encodings).
    mid = len(token) // 2
    repl = "A" if token[mid] != "A" else "B"
    tampered = token[:mid] + repl + token[mid + 1:]
    assert tampered != token
    new = user_id_from(submit(srv, cookie=f"user_id={tampered}"))
    assert new
    assert new != tampered


def test_empty_cookie_value_is_replaced(make_server):
    srv = start(make_server, ["--id_seed", SEED])
    new = user_id_from(submit(srv, cookie="user_id="))
    assert new
