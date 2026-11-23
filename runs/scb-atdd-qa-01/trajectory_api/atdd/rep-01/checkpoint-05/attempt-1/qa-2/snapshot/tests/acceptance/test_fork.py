"""Checkpoint 3: forking trajectories, lineage, parent_id / has_parent filters."""
import json

import pytest

from helpers import base_derived
from helpers import (TS_RE, UUID4_RE, assert_error, asst, create, doc,
                     example_doc, qs, step)

MISSING = "00000000-0000-4000-8000-000000000000"
ROOT_LINEAGE = {"parent_id": None, "parent_rev": None, "forked_from_step": None,
                "branch": None}


def ifm(rev):
    return {"If-Match": f'W/"{rev}"', "Content-Type": "application/json"}


def fork(client, tid, body, rev=1, headers=None):
    return client.post(f"/trajectories/{tid}/fork", body,
                       headers=ifm(rev) if headers is None else headers)


def get(client, tid):
    r = client.get(f"/trajectories/{tid}")
    assert r.status == 200, (r.status, r.json)
    return r.json


def lookup(body, key):
    """Accept key at top level, then under derived, then under record."""
    if key in body:
        return body[key]
    for sect in ("derived", "record"):
        if isinstance(body.get(sect), dict) and key in body[sect]:
            return body[sect][key]
    raise AssertionError(f"{key} not found in GET response: {body}")


def in_progress(task, trajectory=None):
    d = example_doc(task) if trajectory is None else doc(task, trajectory=trajectory)
    d["status"] = "in_progress"
    return d


def search(client, **params):
    r = client.get("/trajectories?" + qs(**params))
    assert r.status == 200, (r.status, r.json)
    return r.json["items"]


def ok(r):
    assert r.status == 201, (r.status, r.json)
    return r.json


# ------------------------------------------------------------ lineage on roots

def test_root_get_has_null_lineage(client):
    c = create(client, example_doc("fork_root_lineage"))
    assert lookup(get(client, c["id"]), "lineage") == ROOT_LINEAGE


def test_root_search_item_has_lineage_status_rev(client):
    create(client, example_doc("fork_root_search"))
    items = search(client, task="fork_root_search")
    assert len(items) == 1
    it = items[0]
    assert it["lineage"] == ROOT_LINEAGE
    assert it["status"] == "finalized" and it["rev"] == 1


# ------------------------------------------------------------ success paths

def test_fork_example_with_append(client):
    parent = create(client, example_doc("fork_ex1"))
    pid = parent["id"]
    append = [asst(64, 0.0072, 18, "New branch reasoning..."),
              step("environment", "grader: improved")]
    r = fork(client, pid, {"up_to_step": 2, "status": "in_progress",
                           "branch": "retry-with-tool-use", "model": "gpt-x-pro-128k",
                           "append": append})
    b = ok(r)
    assert r.content_type.replace(" ", "").lower() == "application/json;charset=utf-8"
    assert UUID4_RE.match(b["id"]) and b["id"] != pid
    assert TS_RE.match(b["date"]) and TS_RE.match(b["created_at"])
    expected = {
        "id": b["id"], "date": b["date"], "created_at": b["created_at"],
        "task": "fork_ex1", "environment": "local-sim", "model": "gpt-x-pro-128k",
        "framework": "my-agent-v2", "metrics": {}, "status": "in_progress", "rev": 1,
        "steps": 5, "final_output_tokens": 64, "final_cost": 0.0072,
        "lineage": {"parent_id": pid, "parent_rev": 1, "forked_from_step": 2,
                    "branch": "retry-with-tool-use"},
    }
    # checkpoint 4: environment_version is always present (null: no grammar
    # for "local-sim"); tool_call_count may be added as a convenience field
    assert b.pop("environment_version") is None
    assert b.pop("tool_call_count", 0) == 0
    assert b == expected

    g = get(client, b["id"])
    assert lookup(g, "status") == "in_progress" and lookup(g, "rev") == 1
    assert lookup(g, "lineage") == expected["lineage"]
    assert g["record"]["trajectory"] == example_doc()["trajectory"][:3] + append
    assert g["record"]["model"] == "gpt-x-pro-128k"
    assert g["record"]["task"] == "fork_ex1"
    assert base_derived(g["derived"]) == {"steps": 5, "final_output_tokens": 64, "final_cost": 0.0072}


def test_fork_finalized_no_append_example(client):
    parent = create(client, example_doc("fork_ex3"))
    pid = parent["id"]
    metrics = {"pass": True, "note": "accepted earlier reasoning"}
    b = ok(fork(client, pid, {"up_to_step": 4, "status": "finalized", "metrics": metrics}))
    assert b["status"] == "finalized" and b["rev"] == 1
    assert b["steps"] == 5 and b["final_output_tokens"] == 28 and b["final_cost"] == 0.0039
    assert b["metrics"] == metrics
    assert b["model"] == "gpt-x-pro" and b["environment"] == "local-sim"
    assert b["lineage"] == {"parent_id": pid, "parent_rev": 1, "forked_from_step": 4,
                            "branch": None}
    g = get(client, b["id"])
    assert lookup(g, "status") == "finalized"
    assert g["record"]["metrics"] == metrics
    assert g["record"]["trajectory"] == example_doc()["trajectory"]
    # a finalized fork cannot be appended to
    r = client.post(f"/trajectories/{b['id']}/steps", {"steps": [step("user", "x")]},
                    headers=ifm(1))
    assert_error(r, 409, "ALREADY_FINALIZED")


def test_fork_defaults(client):
    parent = create(client, example_doc("fork_defaults"))
    b = ok(fork(client, parent["id"], {"up_to_step": 1}))
    assert b["status"] == "in_progress"
    assert b["metrics"] == {}
    assert b["task"] == "fork_defaults"
    assert (b["environment"], b["model"], b["framework"]) == \
        ("local-sim", "gpt-x-pro", "my-agent-v2")
    assert TS_RE.match(b["date"])
    assert b["steps"] == 2
    # no assistant step in prefix -> zero totals
    assert b["final_output_tokens"] == 0 and b["final_cost"] == 0
    assert b["lineage"]["branch"] is None and b["lineage"]["forked_from_step"] == 1


def test_fork_up_to_step_zero(client):
    parent = create(client, example_doc("fork_zero"))
    b = ok(fork(client, parent["id"], {"up_to_step": 0}))
    assert b["steps"] == 1
    g = get(client, b["id"])
    assert g["record"]["trajectory"] == example_doc()["trajectory"][:1]


def test_fork_explicit_date_and_overrides(client):
    parent = create(client, example_doc("fork_overrides"))
    b = ok(fork(client, parent["id"], {
        "up_to_step": 2, "date": "2025-10-12T18:45:10Z", "task": "fork_overrides_child",
        "environment": "env2", "model": "m2", "framework": "fw2",
        "metrics": {"score": 0.5}}))
    assert b["date"] == "2025-10-12T18:45:10Z"
    assert (b["task"], b["environment"], b["model"], b["framework"]) == \
        ("fork_overrides_child", "env2", "m2", "fw2")
    assert b["metrics"] == {"score": 0.5}
    g = get(client, b["id"])
    assert g["record"]["task"] == "fork_overrides_child"
    assert g["record"]["date"] == "2025-10-12T18:45:10Z"
    # parent untouched
    pg = get(client, parent["id"])
    assert pg["record"]["task"] == "fork_overrides"
    assert pg["record"]["model"] == "gpt-x-pro"


def test_fork_copies_steps_verbatim(client):
    traj = [step("system", "sys é中 \n\t\"quoted\""),
            step("user", "q"),
            asst(7, 0.30000000000000004, 0, "a1"),
            step("environment", "e"),
            asst(7, 0.30000000000000004, 5, "a2"),
            step("user", "tail")]
    parent = create(client, doc("fork_verbatim", trajectory=traj))
    b = ok(fork(client, parent["id"], {"up_to_step": 4}))
    g = get(client, b["id"])
    assert g["record"]["trajectory"] == traj[:5]
    assert json.dumps(g["record"]["trajectory"], sort_keys=True) == \
        json.dumps(get(client, parent["id"])["record"]["trajectory"][:5], sort_keys=True)
    assert b["final_output_tokens"] == 7 and b["final_cost"] == 0.30000000000000004


def test_fork_parent_unchanged(client):
    parent = create(client, in_progress("fork_parent_unchanged"))
    pid = parent["id"]
    before = get(client, pid)
    ok(fork(client, pid, {"up_to_step": 2, "append": [asst(99, 1.0)]}))
    after = get(client, pid)
    assert after == before
    assert lookup(after, "rev") == 1 and lookup(after, "status") == "in_progress"
    # parent can still be appended at rev 1
    r = client.post(f"/trajectories/{pid}/steps", {"steps": [step("user", "more")]},
                    headers=ifm(1))
    assert r.status == 200 and r.json["rev"] == 2


def test_fork_records_current_parent_rev(client):
    parent = create(client, in_progress("fork_parent_rev"))
    pid = parent["id"]
    for rev in (1, 2):
        r = client.post(f"/trajectories/{pid}/steps", {"steps": [step("user", f"u{rev}")]},
                        headers=ifm(rev))
        assert r.status == 200
    b = ok(fork(client, pid, {"up_to_step": 6}, rev=3))
    assert b["lineage"]["parent_rev"] == 3
    assert b["steps"] == 7


def test_fork_of_in_progress_fork_is_mutable(client):
    parent = create(client, example_doc("fork_mutable"))
    b = ok(fork(client, parent["id"], {"up_to_step": 2}))
    fid = b["id"]
    r = client.post(f"/trajectories/{fid}/steps", {"steps": [asst(30, 0.01)]},
                    headers=ifm(1))
    assert r.status == 200, (r.status, r.json)
    assert r.json["rev"] == 2 and r.json["steps"] == 4
    r = client.post(f"/trajectories/{fid}/finalize", {}, headers=ifm(2))
    assert r.status == 200 and r.json["status"] == "finalized"
    assert lookup(get(client, fid), "lineage")["parent_id"] == parent["id"]


def test_fork_of_fork(client):
    root = create(client, example_doc("fork_grand"))
    child = ok(fork(client, root["id"], {"up_to_step": 3}))
    grand = ok(fork(client, child["id"], {"up_to_step": 2, "branch": "g"}))
    assert grand["lineage"] == {"parent_id": child["id"], "parent_rev": 1,
                                "forked_from_step": 2, "branch": "g"}
    assert grand["steps"] == 3


def test_fork_append_without_prior_assistant_starts_fresh(client):
    parent = create(client, example_doc("fork_fresh"))
    b = ok(fork(client, parent["id"], {"up_to_step": 1, "append": [asst(1, 0.0001)]}))
    assert b["steps"] == 3 and b["final_output_tokens"] == 1 and b["final_cost"] == 0.0001


def test_fork_append_equal_totals_allowed(client):
    parent = create(client, example_doc("fork_equal"))
    b = ok(fork(client, parent["id"], {"up_to_step": 2, "append": [asst(20, 0.0025)]}))
    assert b["final_output_tokens"] == 20 and b["final_cost"] == 0.0025


def test_fork_empty_append_with_finalized(client):
    parent = create(client, example_doc("fork_empty_append"))
    b = ok(fork(client, parent["id"], {"up_to_step": 4, "status": "finalized",
                                       "append": []}))
    assert b["status"] == "finalized" and b["steps"] == 5


def test_fork_append_100_steps_allowed(client):
    parent = create(client, example_doc("fork_append100"))
    b = ok(fork(client, parent["id"], {"up_to_step": 0,
                                       "append": [step("user", "u")] * 100}))
    assert b["steps"] == 101


def test_fork_from_in_progress_parent(client):
    parent = create(client, in_progress("fork_from_ip"))
    b = ok(fork(client, parent["id"], {"up_to_step": 3}))
    assert b["steps"] == 4 and b["final_output_tokens"] == 20


# ------------------------------------------------------------ branch label

@pytest.mark.parametrize("raw,expected", [
    ("  spaced  ", "spaced"), ("   ", None), ("", None), ("b" * 64, "b" * 64),
])
def test_fork_branch_normalization(client, raw, expected):
    parent = create(client, example_doc("fork_branch_norm"))
    b = ok(fork(client, parent["id"], {"up_to_step": 0, "branch": raw}))
    assert b["lineage"]["branch"] == expected
    assert lookup(get(client, b["id"]), "lineage")["branch"] == expected


def test_fork_branch_too_long(client):
    parent = create(client, example_doc("fork_branch_long"))
    r = fork(client, parent["id"], {"up_to_step": 0, "branch": "b" * 65})
    assert r.status in (400, 422), (r.status, r.json)
    assert r.json["error"]["field_path"] == "branch"
    assert search(client, task="fork_branch_long", has_parent="true") == []


# ------------------------------------------------------------ errors

def test_fork_not_found(client):
    r = fork(client, MISSING, {"up_to_step": 0})
    assert_error(r, 404, "NOT_FOUND")


def test_fork_missing_if_match(client):
    parent = create(client, example_doc("fork_no_ifm"))
    r = fork(client, parent["id"], {"up_to_step": 0},
             headers={"Content-Type": "application/json"})
    assert_error(r, 409, "REV_CONFLICT")


def test_fork_stale_if_match(client):
    parent = create(client, example_doc("fork_stale_ifm"))
    r = fork(client, parent["id"], {"up_to_step": 0}, rev=2)
    assert_error(r, 409, "REV_CONFLICT")
    assert search(client, task="fork_stale_ifm", has_parent="true") == []


@pytest.mark.parametrize("n", [5, 9999, -1])
def test_fork_invalid_fork_point(client, n):
    parent = create(client, example_doc("fork_bad_point"))
    r = fork(client, parent["id"], {"up_to_step": n})
    assert_error(r, 422, "INVALID_FORK_POINT", "up_to_step")
    assert search(client, task="fork_bad_point", has_parent="true") == []


def test_fork_missing_up_to_step(client):
    parent = create(client, example_doc("fork_missing_point"))
    r = fork(client, parent["id"], {})
    assert r.status in (400, 422), (r.status, r.json)
    assert r.json["error"]["field_path"] == "up_to_step"


@pytest.mark.parametrize("append_steps,path", [
    ([asst(19, 0.01)], "append[0].output_tokens"),
    ([asst(25, 0.001)], "append[0].cost"),
    ([step("user", "u"), step("environment", "e"), asst(30, 0.01), asst(31, 0.009)],
     "append[3].cost"),
    ([step("user", "u"), {"role": "assistant", "content": "x", "input_tokens": 1,
                          "output_tokens": 30, "cost": -1}], "append[1].cost"),
    ([step("user", "")], "append[0].content"),
    ([step("robot", "x")], "append[0].role"),
    ([{"role": "user", "content": "x", "input_tokens": 3, "output_tokens": None,
       "cost": None}], "append[0].input_tokens"),
])
def test_fork_append_validation(client, append_steps, path):
    parent = create(client, example_doc("fork_append_invalid"))
    r = fork(client, parent["id"], {"up_to_step": 2, "append": append_steps})
    assert_error(r, 422, "VALIDATION_FAILED", path)
    assert search(client, task="fork_append_invalid", has_parent="true") == []


def test_fork_append_too_many(client):
    parent = create(client, example_doc("fork_append_101"))
    r = fork(client, parent["id"], {"up_to_step": 0, "append": [step("user", "u")] * 101})
    assert r.status == 422, (r.status, r.json)
    assert r.json["error"]["field_path"] == "append"


def test_fork_finalized_with_append_rejected(client):
    parent = create(client, example_doc("fork_fin_append"))
    r = fork(client, parent["id"], {"up_to_step": 2, "status": "finalized",
                                    "append": [asst(30, 0.01)]})
    assert r.status in (400, 422), (r.status, r.json)
    assert search(client, task="fork_fin_append", has_parent="true") == []


@pytest.mark.parametrize("field,value", [
    ("task", ""), ("model", "m" * 201), ("environment", 5), ("framework", None),
    ("status", "done"), ("metrics", {"k": [1]}), ("date", "2025-10-12"),
])
def test_fork_top_level_validation(client, field, value):
    parent = create(client, example_doc("fork_top_invalid"))
    r = fork(client, parent["id"], {"up_to_step": 0, field: value})
    assert r.status in (400, 422), (r.status, r.json)
    fp = r.json["error"]["field_path"]
    assert fp == field or (fp or "").startswith(field + "."), r.json
    assert search(client, task="fork_top_invalid", has_parent="true") == []


def test_fork_unsupported_media_type(client):
    parent = create(client, example_doc("fork_415"))
    r = client.post(f"/trajectories/{parent['id']}/fork",
                    raw=json.dumps({"up_to_step": 0}).encode(),
                    headers={"If-Match": 'W/"1"', "Content-Type": "text/plain"})
    assert_error(r, 415, "UNSUPPORTED_MEDIA_TYPE")


def test_fork_payload_too_large(client):
    parent = create(client, example_doc("fork_413"))
    big = {"up_to_step": 0, "append": [step("user", "a" * (5 * 1024 * 1024 + 100))]}
    r = fork(client, parent["id"], big)
    assert_error(r, 413, "PAYLOAD_TOO_LARGE")
    assert search(client, task="fork_413", has_parent="true") == []


# ------------------------------------------------------------ search filters

def test_search_parent_id_and_has_parent(client):
    root = create(client, example_doc("fork_search_tree"))
    c1 = ok(fork(client, root["id"], {"up_to_step": 1, "branch": "one"}))
    c2 = ok(fork(client, root["id"], {"up_to_step": 2}))
    g = ok(fork(client, c1["id"], {"up_to_step": 0}))
    other = create(client, example_doc("fork_search_tree_other"))
    ok(fork(client, other["id"], {"up_to_step": 0}))

    kids = search(client, parent_id=root["id"])
    assert sorted(i["id"] for i in kids) == sorted([c1["id"], c2["id"]])
    for it in kids:
        assert it["lineage"]["parent_id"] == root["id"]
        assert it["status"] == "in_progress" and it["rev"] == 1
    by_id = {i["id"]: i for i in kids}
    assert by_id[c1["id"]]["lineage"] == {"parent_id": root["id"], "parent_rev": 1,
                                         "forked_from_step": 1, "branch": "one"}

    assert [i["id"] for i in search(client, parent_id=c1["id"])] == [g["id"]]
    assert search(client, parent_id=g["id"]) == []

    forks = search(client, task="fork_search_tree", has_parent="true")
    assert sorted(i["id"] for i in forks) == sorted([c1["id"], c2["id"], g["id"]])
    roots = search(client, task="fork_search_tree", has_parent="false")
    assert [i["id"] for i in roots] == [root["id"]]
    assert roots[0]["lineage"] == ROOT_LINEAGE

    # combined with another filter
    both = search(client, parent_id=root["id"], has_parent="true", task="fork_search_tree")
    assert sorted(i["id"] for i in both) == sorted([c1["id"], c2["id"]])
    assert search(client, parent_id=root["id"], has_parent="false") == []


def test_search_parent_id_unknown_returns_empty(client):
    assert search(client, parent_id=MISSING) == []
