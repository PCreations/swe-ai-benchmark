"""Checkpoint: /_health alias, authenticated drain, ops/id secrets, user_id cookies."""

import json
import re
from http.cookies import SimpleCookie

import pytest

from conftest import HOST, free_port

SECRET = "s3cretvalue"
NOTE_LOCATION_RE = re.compile(r"^/n/([A-Za-z0-9]{4,12})$")
URL_SAFE_RE = re.compile(r"^[A-Za-z0-9\-_.~=]+$")


def start(launcher, *extra, env=None):
    port = free_port()
    return launcher(
        ["--host", HOST, "--port", str(port), *extra],
        env_extra=env,
        port_for_wait=port,
    )


def drain(server, auth=None):
    headers = {} if auth is None else {"Authorization": auth}
    return server.request("GET", "/_ops/drain", headers=headers)


def assert_json(r, status, body):
    assert r.status == status, (r.status, r.body)
    ct = r.header("Content-Type")
    assert ct is not None and ct.split(";")[0].strip().lower() == "application/json"
    assert r.body == body.encode("utf-8"), r.body
    assert not r.body.endswith(b"\n")


def assert_unauthorized(r):
    assert_json(r, 401, '{"error":"unauthorized"}')


def assert_active(server):
    for path in ("/health", "/_health"):
        r = server.get(path)
        assert r.status == 200, (path, r.status)
        assert json.loads(r.text)["status"] == "active"


def assert_drained(server):
    for path in ("/health", "/_health"):
        assert_json(server.get(path), 404, '{"status":"drained"}')
        assert json.loads(server.get(path).text) == {"status": "drained"}


def set_cookie_values(r, name="user_id"):
    values = []
    for k, v in r.headers:
        if k.lower() == "set-cookie":
            c = SimpleCookie()
            c.load(v)
            if name in c:
                values.append(c[name].value)
    return values


def submit(server, content, cookie=None):
    import urllib.parse

    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    if cookie is not None:
        headers["Cookie"] = cookie
    body = urllib.parse.urlencode({"content": content, "mode": ""}).encode()
    r = server.request("POST", "/submit", body=body, headers=headers)
    assert r.status == 302, (r.status, r.body)
    assert NOTE_LOCATION_RE.match(r.header("Location") or "")
    return r


def new_token(server, content="hello world", cookie=None):
    r = submit(server, content, cookie)
    vals = set_cookie_values(r)
    assert len(vals) == 1, r.headers
    tok = vals[0]
    assert tok and URL_SAFE_RE.match(tok), tok
    return tok


def assert_preserved(server, tok, cookie_header=None):
    r = submit(server, "again", cookie_header or f"user_id={tok}")
    vals = set_cookie_values(r)
    assert vals == [] or vals == [tok], (tok, vals)


# ---------- /_health alias ----------

def test_underscore_health_matches_health(server):
    a = server.get("/health")
    b = server.get("/_health")
    assert b.status == a.status == 200
    assert b.body == a.body
    assert b.header("Content-Type") == a.header("Content-Type")


def test_underscore_health_with_secrets_configured(launcher):
    s = start(launcher, "--ops_secret", SECRET, "--id_seed", "seed")
    assert_active(s)
    assert s.get("/_health").body == s.get("/health").body


# ---------- drain ----------

def test_drain_success_and_health_drained(launcher):
    s = start(launcher, "--ops_secret", SECRET)
    assert_active(s)
    assert_json(drain(s, f"Bearer {SECRET}"), 200, '{"status":"ok"}')
    assert_drained(s)


def test_drain_idempotent(launcher):
    s = start(launcher, "--ops_secret", SECRET)
    assert_json(drain(s, f"Bearer {SECRET}"), 200, '{"status":"ok"}')
    assert_json(drain(s, f"Bearer {SECRET}"), 200, '{"status":"ok"}')
    assert_drained(s)


def test_drain_secret_from_env(launcher):
    s = start(launcher, env={"TEXTDROP_OPS_SECRET": "envsecret42"})
    assert_unauthorized(drain(s, f"Bearer {SECRET}"))
    assert_active(s)
    assert_json(drain(s, "Bearer envsecret42"), 200, '{"status":"ok"}')
    assert_drained(s)


@pytest.mark.parametrize(
    "auth",
    [
        None,
        "",
        SECRET,
        f"bearer {SECRET}",
        f"Bearer  {SECRET}",
        f"Bearer {SECRET}x",
        f"Bearer {SECRET[:-1]}",
        "Bearer wrong",
        "Bearer ",
        f"Basic {SECRET}",
    ],
)
def test_drain_unauthorized_does_not_drain(launcher, auth):
    s = start(launcher, "--ops_secret", SECRET)
    assert_unauthorized(drain(s, auth))
    assert_active(s)


@pytest.mark.parametrize("auth", [None, "Bearer ", "Bearer", "Bearer None", "Bearer null"])
def test_drain_without_configured_secret_always_401(launcher, auth):
    s = start(launcher)
    assert_unauthorized(drain(s, auth))
    assert_active(s)


@pytest.mark.parametrize("auth", [None, "Bearer ", "Bearer"])
def test_drain_with_empty_configured_secret_always_401(launcher, auth):
    s = start(launcher, "--ops_secret", "")
    assert_unauthorized(drain(s, auth))
    assert_active(s)


def test_drain_with_empty_env_secret_always_401(launcher):
    s = start(launcher, env={"TEXTDROP_OPS_SECRET": ""})
    assert_unauthorized(drain(s, "Bearer "))
    assert_active(s)


def test_other_endpoints_work_after_drain(launcher):
    s = start(launcher, "--ops_secret", SECRET)
    before = submit(s, "before drain content")
    assert_json(drain(s, f"Bearer {SECRET}"), 200, '{"status":"ok"}')
    r = submit(s, "after drain content")
    note_id = NOTE_LOCATION_RE.match(r.header("Location")).group(1)
    assert s.get(f"/n/{note_id}").status == 200
    t = s.get(f"/n/{note_id}/text")
    assert t.status == 200 and t.text == "after drain content"
    old_id = NOTE_LOCATION_RE.match(before.header("Location")).group(1)
    assert s.get(f"/n/{old_id}/text").text == "before drain content"
    assert s.get("/").status == 200
    assert s.get("/robots.txt").status == 200
    assert_drained(s)


# ---------- user_id cookie ----------

def test_cookie_set_on_submit_with_seed(launcher):
    s = start(launcher, "--id_seed", "my-seed-value")
    new_token(s)


def test_cookie_set_with_seed_from_env(launcher):
    s = start(launcher, env={"TEXTDROP_ID_SEED": "env-seed"})
    tok = new_token(s)
    assert_preserved(s, tok)


def test_no_cookie_without_seed(launcher):
    s = start(launcher)
    r = submit(s, "hello world")
    assert set_cookie_values(r) == []
    r = submit(s, "hello world", "user_id=whatever")
    assert set_cookie_values(r) == []


def test_valid_cookie_preserved(launcher):
    s = start(launcher, "--id_seed", "my-seed-value")
    tok = new_token(s)
    assert_preserved(s, tok)
    assert_preserved(s, tok)


def test_valid_cookie_preserved_among_other_cookies(launcher):
    s = start(launcher, "--id_seed", "my-seed-value")
    tok = new_token(s)
    assert_preserved(s, tok, f"theme=dark; user_id={tok}; other=1")


def test_fresh_users_get_distinct_tokens(launcher):
    s = start(launcher, "--id_seed", "my-seed-value")
    assert new_token(s, "same") != new_token(s, "same")


@pytest.mark.parametrize("bad", ["garbage", "abc.def", "0", "user"])
def test_invalid_cookie_replaced(launcher, bad):
    s = start(launcher, "--id_seed", "my-seed-value")
    tok = new_token(s, cookie=f"user_id={bad}")
    assert tok != bad
    assert_preserved(s, tok)


def test_token_from_other_seed_replaced(launcher):
    a = start(launcher, "--id_seed", "seed-A")
    b = start(launcher, "--id_seed", "seed-B")
    tok_a = new_token(a)
    tok_b = new_token(b, cookie=f"user_id={tok_a}")
    assert tok_b != tok_a
    assert_preserved(b, tok_b)
    assert_preserved(a, tok_a)


def test_token_valid_across_restart_with_same_seed(launcher):
    a = start(launcher, "--id_seed", "stable-seed")
    tok = new_token(a)
    b = start(launcher, "--id_seed", "stable-seed")
    assert_preserved(b, tok)


def test_failed_submission_still_valid_flow(launcher):
    # Validation errors do not break subsequent cookie-tracked creations.
    s = start(launcher, "--id_seed", "my-seed-value")
    r = s.request(
        "POST", "/submit", body=b"content=",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert r.status != 302
    tok = new_token(s)
    assert_preserved(s, tok)


def test_notes_from_different_users_both_readable(launcher):
    s = start(launcher, "--id_seed", "my-seed-value")
    t1 = new_token(s, "shared content")
    t2 = new_token(s, "shared content")
    ids = []
    for t in (t1, t2):
        r = submit(s, "shared content", f"user_id={t}")
        ids.append(NOTE_LOCATION_RE.match(r.header("Location")).group(1))
    for nid in ids:
        r = s.get(f"/n/{nid}/text")
        assert r.status == 200 and r.text == "shared content"
