"""Acceptance tests: /_health alias, authenticated drain, ops secret and user identity cookies."""

import http.client
import json
import re
from http.cookies import SimpleCookie

import pytest

from conftest import free_port

OK_BODY = b'{"status":"ok"}'
UNAUTH_BODY = b'{"error":"unauthorized"}'
DRAINED_BODY = b'{"status":"drained"}'
SECRET = "s3cretvalue"
TOKEN_RE = re.compile(r"^[A-Za-z0-9_.~=-]+$")


# ---------------------------------------------------------------- helpers


def start(make_server, *extra, env=None):
    port = free_port()
    return make_server(
        args=["--host", "127.0.0.1", "--port", str(port), *extra],
        env=env,
        probe_port=port,
    )


def raw_request(srv, method, path, body=None, headers=None):
    """Return (status, list of (name, value) headers, body) keeping duplicate headers."""
    conn = http.client.HTTPConnection(srv.host, srv.port, timeout=10)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, resp.getheaders(), data
    finally:
        conn.close()


def header(headers, name):
    for k, v in headers:
        if k.lower() == name.lower():
            return v
    return None


def drain(srv, auth=None):
    headers = {} if auth is None else {"Authorization": auth}
    return srv.request("GET", "/_ops/drain", headers=headers)


def user_id_cookies(headers):
    values = []
    for k, v in headers:
        if k.lower() != "set-cookie":
            continue
        c = SimpleCookie()
        c.load(v)
        if "user_id" in c:
            values.append(c["user_id"].value)
    return values


def submit(srv, content="hello world", cookie=None, json_body=False):
    if json_body:
        body = json.dumps({"body": content, "mode": ""}).encode("utf-8")
        headers = {"Content-Type": "application/json"}
    else:
        from urllib.parse import urlencode

        body = urlencode({"content": content, "mode": ""}).encode("utf-8")
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
    if cookie is not None:
        headers["Cookie"] = cookie
    return raw_request(srv, "POST", "/submit", body=body, headers=headers)


def new_token(srv, content="hello world"):
    status, headers, _ = submit(srv, content)
    assert status == 302
    cookies = user_id_cookies(headers)
    assert len(cookies) == 1, headers
    return cookies[0]


def assert_preserved(headers, token):
    cookies = user_id_cookies(headers)
    assert cookies in ([], [token]), (cookies, token)


def assert_replaced(headers, old):
    cookies = user_id_cookies(headers)
    assert len(cookies) == 1, headers
    assert cookies[0] != old
    assert cookies[0]
    assert TOKEN_RE.match(cookies[0]), cookies[0]
    return cookies[0]


def assert_json(headers, ctype_key="content-type"):
    ctype = headers[ctype_key] if isinstance(headers, dict) else header(headers, "content-type")
    assert ctype.split(";")[0].strip().lower() == "application/json"


# ---------------------------------------------------------------- /_health alias


def test_underscore_health_matches_health_when_active(server):
    s1, h1, b1 = server.get("/health")
    s2, h2, b2 = server.get("/_health")
    assert s2 == s1 == 200
    assert b2 == b1
    assert_json(h2)
    assert json.loads(b2) == {"status": "active"}


# ---------------------------------------------------------------- drain auth


def test_drain_success(make_server):
    srv = start(make_server, "--ops_secret", SECRET)
    status, headers, body = drain(srv, f"Bearer {SECRET}")
    assert status == 200
    assert_json(headers)
    assert body == OK_BODY


def test_drain_secret_from_env(make_server):
    srv = start(make_server, env={"TEXTDROP_OPS_SECRET": SECRET})
    status, headers, body = drain(srv, f"Bearer {SECRET}")
    assert status == 200
    assert body == OK_BODY
    assert srv.get("/health")[2] == DRAINED_BODY


def test_drain_cli_flag_overrides_env(make_server):
    srv = start(make_server, "--ops_secret", SECRET, env={"TEXTDROP_OPS_SECRET": "envsecret"})
    assert drain(srv, "Bearer envsecret")[0] == 401
    assert drain(srv, f"Bearer {SECRET}")[0] == 200


@pytest.mark.parametrize(
    "auth",
    [
        None,
        "",
        "Bearer",
        "Bearer ",
        "Bearer wrong",
        f"Bearer {SECRET}x",
        f"Bearer {SECRET[:-1]}",
        f"Basic {SECRET}",
        SECRET,
        f"Bearer  {SECRET}",
        f"Token {SECRET}",
    ],
)
def test_drain_unauthorized(make_server, auth):
    srv = start(make_server, "--ops_secret", SECRET)
    status, headers, body = drain(srv, auth)
    assert status == 401
    assert_json(headers)
    assert body == UNAUTH_BODY
    # failed drain leaves the service active
    status, _, body = srv.get("/health")
    assert status == 200
    assert json.loads(body) == {"status": "active"}
    status, _, body = srv.get("/_health")
    assert status == 200
    assert json.loads(body) == {"status": "active"}


@pytest.mark.parametrize("auth", [None, "Bearer ", "Bearer", "Bearer anything"])
def test_drain_without_configured_secret_always_unauthorized(make_server, auth):
    srv = start(make_server)
    status, headers, body = drain(srv, auth)
    assert status == 401
    assert_json(headers)
    assert body == UNAUTH_BODY
    assert srv.get("/health")[0] == 200


@pytest.mark.parametrize("auth", [None, "Bearer ", "Bearer", "Bearer x"])
def test_drain_with_empty_secret_always_unauthorized(make_server, auth):
    srv = start(make_server, "--ops_secret", "")
    status, headers, body = drain(srv, auth)
    assert status == 401
    assert body == UNAUTH_BODY
    assert srv.get("/health")[0] == 200


def test_drain_with_empty_env_secret_unauthorized(make_server):
    srv = start(make_server, env={"TEXTDROP_OPS_SECRET": ""})
    status, _, body = drain(srv, "Bearer ")
    assert status == 401
    assert body == UNAUTH_BODY
    assert srv.get("/health")[0] == 200


# ---------------------------------------------------------------- drained state


def test_health_after_drain(make_server):
    srv = start(make_server, "--ops_secret", SECRET)
    assert drain(srv, f"Bearer {SECRET}")[0] == 200
    for path in ("/health", "/_health"):
        status, headers, body = srv.get(path)
        assert status == 404
        assert_json(headers)
        assert body == DRAINED_BODY


def test_drain_is_idempotent(make_server):
    srv = start(make_server, "--ops_secret", SECRET)
    for _ in range(3):
        status, headers, body = drain(srv, f"Bearer {SECRET}")
        assert status == 200
        assert_json(headers)
        assert body == OK_BODY
    assert srv.get("/health")[2] == DRAINED_BODY


def test_unauthorized_drain_after_drain_still_401_and_stays_drained(make_server):
    srv = start(make_server, "--ops_secret", SECRET)
    assert drain(srv, f"Bearer {SECRET}")[0] == 200
    status, _, body = drain(srv, "Bearer nope")
    assert status == 401
    assert body == UNAUTH_BODY
    assert srv.get("/_health")[0] == 404


def test_other_endpoints_work_after_drain(make_server):
    srv = start(make_server, "--ops_secret", SECRET)
    assert drain(srv, f"Bearer {SECRET}")[0] == 200
    status, _, _ = srv.get("/")
    assert status == 200
    status, headers, _ = srv.post_form("/submit", "content=after+drain&mode=")
    assert status == 302
    loc = headers["location"]
    status, _, body = srv.get(loc + "/text")
    assert status == 200
    assert body == b"after drain"
    status, _, _ = srv.get(loc)
    assert status == 200
    assert srv.get("/robots.txt")[0] == 200
    assert srv.get("/nope")[0] == 404


# ---------------------------------------------------------------- user identity


def test_no_cookie_without_seed(make_server):
    srv = start(make_server)
    status, headers, _ = submit(srv)
    assert status == 302
    assert user_id_cookies(headers) == []


def test_cookie_set_on_note_creation(make_server):
    srv = start(make_server, "--id_seed", "my-seed-value")
    status, headers, _ = submit(srv)
    assert status == 302
    assert header(headers, "location").startswith("/n/")
    cookies = user_id_cookies(headers)
    assert len(cookies) == 1
    assert cookies[0]
    assert TOKEN_RE.match(cookies[0]), cookies[0]


def test_cookie_set_from_env_seed(make_server):
    srv = start(make_server, env={"TEXTDROP_ID_SEED": "my-seed-value"})
    token = new_token(srv)
    assert TOKEN_RE.match(token)


def test_cookie_set_on_json_submission(make_server):
    srv = start(make_server, "--id_seed", "my-seed-value")
    status, headers, _ = submit(srv, json_body=True)
    assert status == 302
    assert len(user_id_cookies(headers)) == 1


def test_valid_cookie_is_preserved(make_server):
    srv = start(make_server, "--id_seed", "my-seed-value")
    token = new_token(srv)
    for content in ("second note", "third note"):
        status, headers, _ = submit(srv, content, cookie=f"user_id={token}")
        assert status == 302
        assert_preserved(headers, token)


def test_valid_cookie_preserved_among_other_cookies(make_server):
    srv = start(make_server, "--id_seed", "my-seed-value")
    token = new_token(srv)
    status, headers, _ = submit(srv, "x", cookie=f"theme=dark; user_id={token}; other=1")
    assert status == 302
    assert_preserved(headers, token)


def test_token_valid_across_restart_with_same_seed(make_server):
    srv1 = start(make_server, "--id_seed", "stable-seed")
    token = new_token(srv1)
    srv1.stop()
    srv2 = start(make_server, "--id_seed", "stable-seed")
    status, headers, _ = submit(srv2, "again", cookie=f"user_id={token}")
    assert status == 302
    assert_preserved(headers, token)


def test_token_from_other_seed_is_replaced(make_server):
    srv_a = start(make_server, "--id_seed", "seed-a")
    srv_b = start(make_server, "--id_seed", "seed-b")
    token_a = new_token(srv_a)
    status, headers, _ = submit(srv_b, "hello", cookie=f"user_id={token_a}")
    assert status == 302
    token_b = assert_replaced(headers, token_a)
    # the replacement is valid for seed-b
    status, headers, _ = submit(srv_b, "hello again", cookie=f"user_id={token_b}")
    assert status == 302
    assert_preserved(headers, token_b)


@pytest.mark.parametrize("bad", ["garbage", "abc.def", "0", "-", "AAAAAAAAAAAAAAAAAAAAAAAA"])
def test_invalid_cookie_is_replaced(make_server, bad):
    srv = start(make_server, "--id_seed", "my-seed-value")
    status, headers, _ = submit(srv, cookie=f"user_id={bad}")
    assert status == 302
    assert_replaced(headers, bad)


def test_empty_cookie_is_replaced(make_server):
    srv = start(make_server, "--id_seed", "my-seed-value")
    status, headers, _ = submit(srv, cookie="user_id=")
    assert status == 302
    assert_replaced(headers, "")


def test_tampered_cookie_is_replaced(make_server):
    srv = start(make_server, "--id_seed", "my-seed-value")
    token = new_token(srv)
    for tampered in {
        token[:-1] + ("A" if token[-1] != "A" else "B"),
        ("A" if token[0] != "A" else "B") + token[1:],
        token[:-1],
        token + "x",
    }:
        status, headers, _ = submit(srv, "t", cookie=f"user_id={tampered}")
        assert status == 302
        assert_replaced(headers, tampered)


def test_failed_submission_does_not_error_with_cookie(make_server):
    srv = start(make_server, "--id_seed", "my-seed-value")
    status, _, _ = submit(srv, "   ", cookie="user_id=garbage")
    assert status == 400


def test_notes_readable_with_identity(make_server):
    srv = start(make_server, "--id_seed", "my-seed-value")
    t1 = new_token(srv, "first")
    status, h1, _ = submit(srv, "same content", cookie=f"user_id={t1}")
    status2, h2, _ = submit(srv, "same content")
    assert status == status2 == 302
    for h in (h1, h2):
        loc = header(h, "location")
        s, _, body = srv.get(loc + "/text")
        assert s == 200
        assert body == b"same content"
