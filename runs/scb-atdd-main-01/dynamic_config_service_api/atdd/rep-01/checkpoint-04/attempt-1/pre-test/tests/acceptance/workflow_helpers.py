"""Shared helpers: drive a draft version through the proposal workflow
(propose -> two approvals under the default policy -> merge)."""

HELPER_AUTHOR = "helper-author"
HELPER_REVIEWERS = ("helper-rev-a", "helper-rev-b")


def current_active(api, name, scope):
    r = api.post(f"/v1/configs/{name}:active", {"scope": scope})
    if r.status == 200:
        return r.json["version"]
    return None


def promote(api, name, scope, version):
    """Activate an existing draft version via propose/review/merge."""
    base = current_active(api, name, scope)
    p = api.post(
        f"/v1/configs/{name}/{version}:propose",
        {"scope": scope, "author": HELPER_AUTHOR, "base_version": base},
    )
    assert p.status == 201, p
    pid = p.json["proposal_id"]
    for actor in HELPER_REVIEWERS:
        r = api.post(f"/v1/proposals/{pid}:review", {"actor": actor, "decision": "approve"})
        assert r.status == 200, r
    assert r.json["status"] == "approved", r
    m = api.post(f"/v1/proposals/{pid}:merge", {})
    assert m.status == 200, m
    assert current_active(api, name, scope) == version
    return m.json


def publish(api, name, body):
    """Create a draft version from `body` and promote it to active."""
    r = api.post(f"/v1/configs/{name}", body)
    assert r.status == 201, r
    promote(api, name, body.get("scope", {}), r.json["version"])
    return r.json
