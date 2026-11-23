"""Checkpoint 6 (persistent environments), QA round 1.

1. The spec says POST /v1/environment answers **404** when the request would
   create a duplicate environment ("404 when `environment` does not
   exist/creates duplicate environment"). The server answered 409.

2. Regression of the caching checkpoint: an identical request (here using
   `env` variables) must be served from the cache (`cached: true`) when it
   targets an environment created with the default concurrency mode. The
   server never cached executions on non-"base" environments.
"""
import uuid

import pytest


def _create(client, body):
    return client.create_environment(body)


@pytest.mark.parametrize("mode", [None, "never", "fork", "base"])
def test_duplicate_environment_name_returns_404(client, mode):
    name = f"qa6-dup-{mode or 'default'}"
    body = {"name": name, "files": {"a.txt": "first"}}
    if mode is not None:
        body["concurrency_mode"] = mode
    status, _, resp = _create(client, body)
    assert status == 201, (status, resp)

    status, _, resp = _create(client, dict(body, files={"a.txt": "second"}))
    assert status == 404, (status, resp)
    assert isinstance(resp, dict), resp
    assert isinstance(resp.get("error"), str) and resp["error"]
    assert isinstance(resp.get("code"), str) and resp["code"]

    # The original environment is untouched.
    status, _, resp = client.execute_raw(
        {"command": "cat a.txt", "environment": name, "timeout": 10}
    )
    assert status == 201, (status, resp)
    assert resp["stdout"] == "first"


def test_duplicate_environment_minimal_body_returns_404(client):
    status, _, resp = _create(client, {"name": "qa6-dup-minimal"})
    assert status == 201, (status, resp)
    status, _, resp = _create(client, {"name": "qa6-dup-minimal"})
    assert status == 404, (status, resp)


@pytest.mark.parametrize(
    "request_body",
    [
        {"command": "echo $GREETING", "env": {"GREETING": "hello"}},
        {"command": "echo hello"},
    ],
    ids=["with-env-vars", "plain"],
)
def test_identical_request_on_default_mode_environment_is_cache_hit(client, request_body):
    name = "qa6-cache-" + ("env" if "env" in request_body else "plain")
    status, _, resp = _create(client, {"name": name})
    assert status == 201, (status, resp)

    body = dict(request_body, environment=name)
    s1, _, r1 = client.execute_raw(body)
    s2, _, r2 = client.execute_raw(body)
    assert s1 == 201, r1
    assert s2 == 201, r2
    assert r1["stdout"] == "hello\n"
    assert r1["cached"] is False
    assert r2["cached"] is True
    assert r2["stdout"] == r1["stdout"]
    assert r2["exit_code"] == r1["exit_code"]
    assert uuid.UUID(r2["id"]).version == 4
    assert r2["id"] != r1["id"]
