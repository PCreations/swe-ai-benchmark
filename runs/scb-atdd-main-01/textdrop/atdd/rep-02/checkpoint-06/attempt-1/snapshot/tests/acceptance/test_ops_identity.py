import http.client
import json
import re
from http.cookies import SimpleCookie
from urllib.parse import urlencode

import pytest

from conftest import REQUEST_TIMEOUT, free_port

NOTE_PATH_RE = re.compile(r"^/n/([a-zA-Z0-9]{4,12})$")
TOKEN_RE = re.compile(r"^[A-Za-z0-9_.~=\-]+$")
SECRET = "s3cretvalue"
OK_BODY = b'{"status":"ok"}'
UNAUTH_BODY = b'{"error":"unauthorized"}'
DRAINED_BODY = b'{"status":"drained"}'


def raw_request(server, method, path, body=None, headers=None):
    """Like server.request but keeps all headers as a list (multiple Set-Cookie)."""
    conn = http.client.HTTPConnection(server.host, server.port, timeout=REQUEST_TIMEOUT)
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


def user_id_cookies(headers):
    vals = []
    for k, v in headers:
        if k.lower() == "set-cookie":
            c = SimpleCookie()
            c.load(v)
            if "user_id" in c:
                vals.append(c["user_id"].value)
    return vals


def submit(server, content="hello world", cookie=None):
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    if cookie is not None:
        headers["Cookie"] = f"user_id={cookie}"
    status, hdrs, body = raw_request(
        server, "POST", "/submit",
        body=urlencode({"content": content, "mode": ""}).encode(), headers=headers,
    )
    assert status == 302
    assert NOTE_PATH_RE.match(header(hdrs, "location") or "")
    return hdrs


def new_token(server, content="hello world", cookie=None):
    vals = user_id_cookies(submit(server, content, cookie))
    assert len(vals) == 1, vals
    tok = vals[0]
    assert tok and TOKEN_RE.match(tok), tok
    return tok


def drain(server, auth=None):
    headers = {} if auth is None else {"Authorization": auth}
    return raw_request(server, "GET", "/_ops/drain", headers=headers)


def assert_json(headers, body, expected):
    ct = (header(headers, "content-type") or "").lower()
    assert ct.startswith("application/json")
    assert body == expected


@pytest.fixture
def start(launch):
    def _start(*extra, env=None):
        port = free_port()
        return launch(["--host", "127.0.0.1", "--port", str(port), *extra],
                      env=env, connect_port=port)
    return _start


@pytest.fixture
def ops_server(start):
    return start("--ops_secret", SECRET)


# ---------- /_health alias ----------

def test_underscore_health_matches_health(server):
    s1, h1, b1 = raw_request(server, "GET", "/health")
    s2, h2, b2 = raw_request(server, "GET", "/_health")
    assert s1 == s2 == 200
    assert (header(h2, "content-type") or "").lower().startswith("application/json")
    assert b1 == b2
    assert json.loads(b2)["status"] == "active"


def test_health_no_trailing_newline(server):
    for path in ("/health", "/_health"):
        _, _, body = raw_request(server, "GET", path)
        assert not body.endswith(b"\n")


# ---------- drain ----------

def test_drain_success(ops_server):
    status, headers, body = drain(ops_server, f"Bearer {SECRET}")
    assert status == 200
    assert_json(headers, body, OK_BODY)


def test_health_after_drain(ops_server):
    assert drain(ops_server, f"Bearer {SECRET}")[0] == 200
    for path in ("/health", "/_health"):
        status, headers, body = raw_request(ops_server, "GET", path)
        assert status == 404
        assert_json(headers, body, DRAINED_BODY)


def test_drain_idempotent(ops_server):
    for _ in range(3):
        status, headers, body = drain(ops_server, f"Bearer {SECRET}")
        assert status == 200
        assert_json(headers, body, OK_BODY)
    status, headers, body = raw_request(ops_server, "GET", "/_health")
    assert status == 404
    assert_json(headers, body, DRAINED_BODY)


@pytest.mark.parametrize("auth", [
    None,
    "",
    SECRET,
    f"bearer {SECRET}",
    f"BEARER {SECRET}",
    f"Basic {SECRET}",
    f"Bearer  {SECRET}",
    f"Bearer{SECRET}",
    "Bearer wrong",
    "Bearer s3cret",
    f"Bearer {SECRET}x",
    f"Bearer {SECRET.upper()}",
    "Bearer",
])
def test_drain_unauthorized(ops_server, auth):
    status, headers, body = drain(ops_server, auth)
    assert status == 401
    assert_json(headers, body, UNAUTH_BODY)
    # failed drain leaves the service active
    status, _, body = raw_request(ops_server, "GET", "/health")
    assert status == 200
    assert json.loads(body)["status"] == "active"
    status, _, body = raw_request(ops_server, "GET", "/_health")
    assert status == 200


def test_drain_without_secret_configured(start):
    s = start(env={"TEXTDROP_OPS_SECRET": ""})
    for auth in (None, "Bearer", "Bearer ", "Bearer None", "Bearer null", f"Bearer {SECRET}"):
        status, headers, body = drain(s, auth)
        assert status == 401
        assert_json(headers, body, UNAUTH_BODY)
    assert raw_request(s, "GET", "/health")[0] == 200


def test_drain_with_empty_secret_flag(start):
    s = start("--ops_secret", "", env={"TEXTDROP_OPS_SECRET": ""})
    for auth in (None, "Bearer", "Bearer ", "Bearer x"):
        status, headers, body = drain(s, auth)
        assert status == 401
        assert_json(headers, body, UNAUTH_BODY)
    assert raw_request(s, "GET", "/health")[0] == 200


def test_ops_secret_from_env(start):
    s = start(env={"TEXTDROP_OPS_SECRET": "envsecret"})
    assert drain(s, "Bearer wrong")[0] == 401
    status, headers, body = drain(s, "Bearer envsecret")
    assert status == 200
    assert_json(headers, body, OK_BODY)
    assert raw_request(s, "GET", "/health")[0] == 404


def test_other_endpoints_work_after_drain(ops_server):
    assert drain(ops_server, f"Bearer {SECRET}")[0] == 200
    status, hdrs, _ = raw_request(ops_server, "GET", "/")
    assert status == 200
    assert (header(hdrs, "content-type") or "").lower().startswith("text/html")
    hdrs = submit(ops_server, "after drain")
    note_id = NOTE_PATH_RE.match(header(hdrs, "location")).group(1)
    status, _, body = raw_request(ops_server, "GET", f"/n/{note_id}/text")
    assert status == 200
    assert body == b"after drain"
    assert raw_request(ops_server, "GET", f"/n/{note_id}")[0] == 200
    assert raw_request(ops_server, "GET", "/nope")[0] == 404


# ---------- user identity ----------

def test_no_cookie_without_seed(start):
    s = start(env={"TEXTDROP_ID_SEED": ""})
    hdrs = submit(s)
    assert user_id_cookies(hdrs) == []
    hdrs = submit(s, cookie="sometoken")
    assert user_id_cookies(hdrs) == []


def test_cookie_set_on_submit_with_seed(start):
    s = start("--id_seed", "my-seed-value")
    new_token(s)


def test_cookie_set_with_seed_from_env(start):
    s = start(env={"TEXTDROP_ID_SEED": "env-seed"})
    new_token(s)


def test_fresh_users_get_distinct_tokens(start):
    s = start("--id_seed", "my-seed-value")
    toks = {new_token(s, f"content {i}") for i in range(3)}
    assert len(toks) == 3


def test_valid_cookie_preserved(start):
    s = start("--id_seed", "my-seed-value")
    tok = new_token(s)
    for i in range(3):
        vals = user_id_cookies(submit(s, f"again {i}", cookie=tok))
        assert vals in ([], [tok])


def test_valid_cookie_preserved_across_restart_same_seed(start):
    s1 = start("--id_seed", "stable-seed")
    tok = new_token(s1)
    s1.stop()
    s2 = start("--id_seed", "stable-seed")
    vals = user_id_cookies(submit(s2, cookie=tok))
    assert vals in ([], [tok])


@pytest.mark.parametrize("bad", ["garbage", "abc123", "x", "AAAAAAAAAAAAAAAAAAAAAAAA"])
def test_invalid_cookie_replaced(start, bad):
    s = start("--id_seed", "my-seed-value")
    tok = new_token(s, cookie=bad)
    assert tok != bad
    # replacement token is itself valid
    vals = user_id_cookies(submit(s, cookie=tok))
    assert vals in ([], [tok])


def test_tampered_cookie_replaced(start):
    s = start("--id_seed", "my-seed-value")
    tok = new_token(s)
    last = tok[-1]
    tampered = tok[:-1] + ("A" if last != "A" else "B")
    new = new_token(s, cookie=tampered)
    assert new != tampered
    tampered2 = ("A" if tok[0] != "A" else "B") + tok[1:]
    new2 = new_token(s, cookie=tampered2)
    assert new2 != tampered2


def test_cookie_from_other_seed_replaced(start):
    a = start("--id_seed", "seed-one")
    b = start("--id_seed", "seed-two")
    tok_a = new_token(a)
    tok_b = new_token(b, cookie=tok_a)
    assert tok_b != tok_a
    # token from seed-two is valid on seed-two, invalid on seed-one
    assert user_id_cookies(submit(b, cookie=tok_b)) in ([], [tok_b])
    tok_a2 = new_token(a, cookie=tok_b)
    assert tok_a2 != tok_b


def test_notes_readable_with_identity(start):
    s = start("--id_seed", "my-seed-value")
    tok = new_token(s, "first")
    ids = set()
    for cookie in (None, tok, "garbage"):
        hdrs = submit(s, "same content", cookie=cookie)
        note_id = NOTE_PATH_RE.match(header(hdrs, "location")).group(1)
        ids.add(note_id)
        status, _, body = raw_request(s, "GET", f"/n/{note_id}/text")
        assert status == 200
        assert body == b"same content"
    assert len(ids) == 3
