import urllib.parse

import pytest

from conftest import make_doc, step
from test_create_and_get import TS_Z, UUID4, assert_error, assert_json

MISSING_ID = "2f6d1f7c-7a71-4d8e-a2ae-2b7a5b3d6c44"


def im(rev):
    return {"If-Match": 'W/"%d"' % rev}


def parent_steps():
    # 5 steps; assistant at 2 (20 / 0.0025) and 4 (28 / 0.0039)
    return [
        step("system", "You are helpful."),
        step("user", "What is 2+2?"),
        step("assistant", "Thinking... Answer: 4", 12, 20, 0.0025),
        step("environment", "graded: correct"),
        step("assistant", "Final answer: 4", 3, 28, 0.0039),
    ]


def create(client, status="in_progress", trajectory=None, **kw):
    doc = make_doc(status=status, trajectory=trajectory or parent_steps(), **kw)
    r = client.post("/trajectories", doc)
    assert r.status == 201, r.body
    return r.json()["id"]


def fork(client, tid, body, rev=1, headers=None):
    hdrs = dict(im(rev)) if rev is not None else {}
    hdrs.update(headers or {})
    return client.post("/trajectories/%s/fork" % tid, body, headers=hdrs)


def get(client, tid):
    r = client.get("/trajectories/" + tid)
    assert r.status == 200, r.body
    return r.json()


def lineage_of(body):
    for container in (body, body.get("record") or {}, body.get("derived") or {}):
        if isinstance(container, dict) and "lineage" in container:
            return container["lineage"]
    raise AssertionError("lineage not found in %r" % (body,))


def rev_of(body):
    for container in (body, body.get("record") or {}, body.get("derived") or {}):
        if "rev" in container:
            return container["rev"]
    raise AssertionError("rev not found")


def status_of(body):
    for container in (body, body.get("record") or {}, body.get("derived") or {}):
        if "status" in container:
            return container["status"]
    raise AssertionError("status not found")


ROOT_LINEAGE = {"parent_id": None, "parent_rev": None, "forked_from_step": None, "branch": None}


# ---------- lineage on roots ----------

def test_root_get_has_null_lineage(client):
    tid = create(client, status="finalized")
    assert lineage_of(get(client, tid)) == ROOT_LINEAGE


# ---------- successful forks ----------

def test_fork_with_append_example(client):
    pid = create(client)
    r = fork(client, pid, {
        "up_to_step": 2,
        "status": "in_progress",
        "branch": "retry-with-tool-use",
        "model": "gpt-x-pro-128k",
        "append": [
            step("assistant", "New branch reasoning...", 18, 64, 0.0072),
            step("environment", "grader: improved"),
        ],
    })
    assert r.status == 201, r.body
    assert_json(r)
    b = r.json()
    assert UUID4.match(b["id"])
    assert b["id"] != pid
    assert TS_Z.match(b["date"])
    assert TS_Z.match(b["created_at"])
    assert b["task"] == "cot_math_gsm8k"
    assert b["environment"] == "local-sim"
    assert b["model"] == "gpt-x-pro-128k"
    assert b["framework"] == "my-agent-v2"
    assert b["metrics"] == {}
    assert b["status"] == "in_progress"
    assert b["rev"] == 1
    assert b["steps"] == 5
    assert b["final_output_tokens"] == 64
    assert b["final_cost"] == 0.0072
    assert b["lineage"] == {"parent_id": pid, "parent_rev": 1, "forked_from_step": 2,
                            "branch": "retry-with-tool-use"}


def test_fork_finalized_no_append_example(client):
    pid = create(client)
    r = fork(client, pid, {"up_to_step": 3, "status": "finalized",
                           "metrics": {"pass": True, "note": "accepted earlier reasoning"}})
    assert r.status == 201, r.body
    b = r.json()
    assert b["status"] == "finalized"
    assert b["rev"] == 1
    assert b["steps"] == 4
    assert b["final_output_tokens"] == 20
    assert b["final_cost"] == 0.0025
    assert b["metrics"] == {"pass": True, "note": "accepted earlier reasoning"}
    assert b["model"] == "gpt-x-pro"
    assert b["lineage"] == {"parent_id": pid, "parent_rev": 1, "forked_from_step": 3,
                            "branch": None}


def test_fork_default_status_in_progress_and_date(client):
    pid = create(client)
    r = fork(client, pid, {"up_to_step": 0})
    assert r.status == 201, r.body
    b = r.json()
    assert b["status"] == "in_progress"
    assert b["rev"] == 1
    assert b["steps"] == 1
    assert b["final_output_tokens"] == 0
    assert b["final_cost"] == 0
    assert TS_Z.match(b["date"])
    assert b["lineage"]["branch"] is None
    assert b["lineage"]["forked_from_step"] == 0


def test_fork_explicit_date_and_overrides(client):
    pid = create(client)
    r = fork(client, pid, {"up_to_step": 4, "date": "2025-10-13T08:00:00Z",
                           "task": "t2", "environment": "e2", "model": "m2", "framework": "f2"})
    assert r.status == 201, r.body
    b = r.json()
    assert b["date"] == "2025-10-13T08:00:00Z"
    assert (b["task"], b["environment"], b["model"], b["framework"]) == ("t2", "e2", "m2", "f2")
    assert b["steps"] == 5
    assert b["final_output_tokens"] == 28
    assert b["final_cost"] == 0.0039
    g = get(client, b["id"])
    rec = g["record"]
    assert (rec["task"], rec["environment"], rec["model"], rec["framework"]) == ("t2", "e2", "m2", "f2")
    assert rec["date"] == "2025-10-13T08:00:00Z"


def test_fork_get_copies_prefix_verbatim(client):
    steps = parent_steps()
    pid = create(client, trajectory=steps)
    appended = [step("user", "try again"), step("assistant", "retry", 5, 30, 0.004)]
    r = fork(client, pid, {"up_to_step": 2, "append": appended})
    assert r.status == 201, r.body
    fid = r.json()["id"]
    g = get(client, fid)
    assert g["record"]["trajectory"] == steps[:3] + appended
    # Part 4 adds tool-call fields to derived (no grammar -> empty).
    assert g["derived"] == {"steps": 5, "final_output_tokens": 30, "final_cost": 0.004,
                            "tool_calls": [], "tool_call_count": 0,
                            # Part 5 adds WD state and exec log (no toolpack -> empty).
                            "wd": {"step_states": [], "active_toolpack_version": None},
                            "exec_log": []}
    assert status_of(g) == "in_progress"
    assert rev_of(g) == 1
    assert lineage_of(g) == {"parent_id": pid, "parent_rev": 1, "forked_from_step": 2,
                             "branch": None}
    # parent untouched
    pg = get(client, pid)
    assert pg["record"]["trajectory"] == steps
    assert rev_of(pg) == 1
    assert lineage_of(pg) == ROOT_LINEAGE


def test_fork_totals_endpoint(client):
    pid = create(client)
    r = fork(client, pid, {"up_to_step": 2, "append": [step("environment", "env"),
                                                      step("assistant", "b", 1, 22, 0.003)]})
    fid = r.json()["id"]
    t = client.get("/trajectories/%s/totals" % fid)
    assert t.status == 200
    rt = t.json()["running_totals"]
    assert len(rt) == 5
    assert rt[1] == {"step_index": 1, "role": "user",
                     "cumulative_output_tokens": 0, "cumulative_cost": 0}
    assert rt[2] == {"step_index": 2, "role": "assistant",
                     "cumulative_output_tokens": 20, "cumulative_cost": 0.0025}
    assert rt[3] == {"step_index": 3, "role": "environment",
                     "cumulative_output_tokens": 20, "cumulative_cost": 0.0025}
    assert rt[4] == {"step_index": 4, "role": "assistant",
                     "cumulative_output_tokens": 22, "cumulative_cost": 0.003}


def test_fork_running_totals_relative_to_prefix_not_parent(client):
    # parent's later assistant step reaches 28; fork at step 2 (20) may go to 21
    pid = create(client)
    r = fork(client, pid, {"up_to_step": 2, "append": [step("assistant", "b", 1, 21, 0.0026)]})
    assert r.status == 201, r.body
    assert r.json()["final_output_tokens"] == 21


def test_fork_append_equal_totals_allowed(client):
    pid = create(client)
    r = fork(client, pid, {"up_to_step": 2, "append": [step("assistant", "b", 1, 20, 0.0025)]})
    assert r.status == 201, r.body


def test_fork_append_fresh_totals_without_prefix_assistant(client):
    pid = create(client)
    r = fork(client, pid, {"up_to_step": 1, "append": [step("assistant", "b", 1, 1, 0.0001)]})
    assert r.status == 201, r.body
    b = r.json()
    assert b["steps"] == 3
    assert b["final_output_tokens"] == 1
    assert b["final_cost"] == 0.0001


def test_fork_empty_append_finalized_allowed(client):
    pid = create(client)
    r = fork(client, pid, {"up_to_step": 3, "status": "finalized", "append": []})
    assert r.status == 201, r.body
    assert r.json()["status"] == "finalized"
    assert r.json()["steps"] == 4


def test_fork_last_step_allowed(client):
    pid = create(client)
    r = fork(client, pid, {"up_to_step": 4})
    assert r.status == 201, r.body
    assert r.json()["steps"] == 5


def test_fork_from_finalized_parent(client):
    pid = create(client, status="finalized")
    r = fork(client, pid, {"up_to_step": 1})
    assert r.status == 201, r.body
    assert r.json()["lineage"]["parent_id"] == pid
    assert status_of(get(client, pid)) == "finalized"


def test_fork_parent_rev_recorded_after_parent_appends(client):
    pid = create(client)
    r = client.post("/trajectories/%s/steps" % pid, {"steps": [step("user", "more")]}, headers=im(1))
    assert r.status == 200, r.body
    r = fork(client, pid, {"up_to_step": 5}, rev=2)
    assert r.status == 201, r.body
    b = r.json()
    assert b["lineage"]["parent_rev"] == 2
    assert b["lineage"]["forked_from_step"] == 5
    assert b["steps"] == 6
    assert b["rev"] == 1
    # parent rev unchanged by forking
    assert rev_of(get(client, pid)) == 2


def test_fork_does_not_change_parent_rev(client):
    pid = create(client)
    assert fork(client, pid, {"up_to_step": 1}).status == 201
    assert fork(client, pid, {"up_to_step": 2}).status == 201  # rev 1 still valid
    assert rev_of(get(client, pid)) == 1
    r = client.post("/trajectories/%s/steps" % pid, {"steps": [step("user", "u")]}, headers=im(1))
    assert r.status == 200, r.body
    assert r.json()["rev"] == 2


def test_fork_is_mutable_independently(client):
    pid = create(client)
    fid = fork(client, pid, {"up_to_step": 2}).json()["id"]
    r = client.post("/trajectories/%s/steps" % fid,
                    {"steps": [step("assistant", "x", 1, 25, 0.003), step("environment", "ok")]},
                    headers=im(1))
    assert r.status == 200, r.body
    assert r.json()["rev"] == 2
    assert r.json()["steps"] == 5
    r = client.post("/trajectories/%s/finalize" % fid, None, headers=im(2))
    assert r.status == 200, r.body
    assert r.json()["status"] == "finalized"
    pg = get(client, pid)
    assert pg["derived"]["steps"] == 5
    assert rev_of(pg) == 1
    assert status_of(pg) == "in_progress"
    # fork lineage persists after mutation
    assert lineage_of(get(client, fid))["parent_id"] == pid


def test_fork_unaffected_by_later_parent_append(client):
    pid = create(client)
    fid = fork(client, pid, {"up_to_step": 4}).json()["id"]
    r = client.post("/trajectories/%s/steps" % pid, {"steps": [step("user", "more")]}, headers=im(1))
    assert r.status == 200
    assert get(client, fid)["derived"]["steps"] == 5


def test_fork_of_fork(client):
    pid = create(client)
    f1 = fork(client, pid, {"up_to_step": 3, "branch": "a"}).json()["id"]
    r = fork(client, f1, {"up_to_step": 1, "branch": "b"})
    assert r.status == 201, r.body
    assert r.json()["lineage"] == {"parent_id": f1, "parent_rev": 1, "forked_from_step": 1,
                                   "branch": "b"}
    assert r.json()["steps"] == 2


def test_fork_branch_trimmed(client):
    pid = create(client)
    r = fork(client, pid, {"up_to_step": 0, "branch": "  exp-1  "})
    assert r.status == 201, r.body
    assert r.json()["lineage"]["branch"] == "exp-1"
    assert lineage_of(get(client, r.json()["id"]))["branch"] == "exp-1"


def test_fork_branch_whitespace_becomes_null(client):
    pid = create(client)
    r = fork(client, pid, {"up_to_step": 0, "branch": "   "})
    assert r.status == 201, r.body
    assert r.json()["lineage"]["branch"] is None


def test_fork_branch_max_length_ok(client):
    pid = create(client)
    r = fork(client, pid, {"up_to_step": 0, "branch": "b" * 64})
    assert r.status == 201, r.body
    assert r.json()["lineage"]["branch"] == "b" * 64


def test_fork_append_100_steps_ok(client):
    pid = create(client)
    r = fork(client, pid, {"up_to_step": 0, "append": [step("user", "u") for _ in range(100)]})
    assert r.status == 201, r.body
    assert r.json()["steps"] == 101


# ---------- errors ----------

def test_fork_parent_not_found(client):
    r = fork(client, MISSING_ID, {"up_to_step": 0})
    assert_error(r, 404, "NOT_FOUND")


def test_fork_missing_if_match(client):
    pid = create(client)
    r = fork(client, pid, {"up_to_step": 0}, rev=None)
    assert_error(r, 409, "REV_CONFLICT")


def test_fork_stale_if_match(client):
    pid = create(client)
    assert client.post("/trajectories/%s/steps" % pid, {"steps": [step("user", "u")]},
                       headers=im(1)).status == 200
    r = fork(client, pid, {"up_to_step": 0}, rev=1)
    assert_error(r, 409, "REV_CONFLICT")


def test_fork_future_if_match(client):
    pid = create(client)
    r = fork(client, pid, {"up_to_step": 0}, rev=9)
    assert_error(r, 409, "REV_CONFLICT")


@pytest.mark.parametrize("up_to", [5, 9999, -1])
def test_fork_invalid_fork_point(client, up_to):
    pid = create(client)
    r = fork(client, pid, {"up_to_step": up_to})
    assert_error(r, 422, "INVALID_FORK_POINT", "up_to_step")


def test_fork_invalid_fork_point_example_message(client):
    pid = create(client)
    r = fork(client, pid, {"up_to_step": 9999})
    assert_error(r, 422, "INVALID_FORK_POINT", "up_to_step")
    assert r.json()["error"]["message"] == "up_to_step must be within [0, parent.steps-1]"


def test_fork_missing_up_to_step(client):
    pid = create(client)
    r = fork(client, pid, {})
    assert r.status == 422, r.body
    assert r.json()["error"]["code"] in ("VALIDATION_FAILED", "INVALID_FORK_POINT")


def test_fork_append_running_total_tokens_violation(client):
    pid = create(client)
    r = fork(client, pid, {"up_to_step": 2, "append": [step("assistant", "b", 1, 19, 0.003)]})
    assert_error(r, 422, "VALIDATION_FAILED", "append[0].output_tokens")


def test_fork_append_running_total_cost_violation(client):
    pid = create(client)
    r = fork(client, pid, {"up_to_step": 2,
                           "append": [step("user", "u"), step("environment", "e"),
                                      step("assistant", "b", 1, 30, 0.002)]})
    assert_error(r, 422, "VALIDATION_FAILED", "append[2].cost")


def test_fork_append_violation_within_batch(client):
    pid = create(client)
    r = fork(client, pid, {"up_to_step": 1, "append": [
        step("assistant", "a", 1, 40, 0.005),
        step("user", "u"),
        step("assistant", "b", 1, 39, 0.006),
    ]})
    assert_error(r, 422, "VALIDATION_FAILED", "append[2].output_tokens")


@pytest.mark.parametrize("bad_step,path", [
    (step("assistant", "a", None, 30, 0.004), "append[1].input_tokens"),
    (step("assistant", "a", 1, -1, 0.004), "append[1].output_tokens"),
    (step("assistant", "a", 1, 30, None), "append[1].cost"),
    (step("user", "u", 1, None, None), "append[1].input_tokens"),
    (step("environment", "e", None, None, 0.1), "append[1].cost"),
    (step("robot", "r"), "append[1].role"),
    (step("user", ""), "append[1].content"),
    ("nope", "append[1]"),
])
def test_fork_append_invalid_step_fields(client, bad_step, path):
    pid = create(client)
    r = fork(client, pid, {"up_to_step": 4, "append": [step("user", "fine"), bad_step]})
    assert_error(r, 422, "VALIDATION_FAILED", path)


@pytest.mark.parametrize("append", [
    [step("user", "u") for _ in range(101)],
    "not-a-list",
])
def test_fork_append_invalid_array(client, append):
    pid = create(client)
    r = fork(client, pid, {"up_to_step": 0, "append": append})
    assert_error(r, 422, "VALIDATION_FAILED")


def test_fork_finalized_with_append_rejected(client):
    pid = create(client)
    r = fork(client, pid, {"up_to_step": 3, "status": "finalized",
                           "append": [step("environment", "e")]})
    assert r.status == 422, r.body
    assert r.json()["error"]["code"] == "VALIDATION_FAILED"


def test_fork_branch_too_long(client):
    pid = create(client)
    r = fork(client, pid, {"up_to_step": 0, "branch": "b" * 65})
    assert r.status in (400, 422), r.body
    assert r.json()["error"]["code"] in ("VALIDATION_FAILED", "INVALID_INPUT")


@pytest.mark.parametrize("override", [
    {"task": ""},
    {"model": "m" * 201},
    {"environment": 5},
    {"status": "done"},
    {"date": "2025-10-12 00:00:00"},
    {"metrics": {"k": [1]}},
    {"metrics": {"k%d" % i: i for i in range(51)}},
])
def test_fork_invalid_top_level_fields(client, override):
    pid = create(client)
    body = {"up_to_step": 0}
    body.update(override)
    r = fork(client, pid, body)
    assert r.status in (400, 422), r.body
    assert r.json()["error"]["code"] in ("VALIDATION_FAILED", "INVALID_INPUT")


def test_failed_fork_creates_nothing(client):
    pid = create(client)
    r = fork(client, pid, {"up_to_step": 2, "append": [step("assistant", "b", 1, 1, 0.0)]})
    assert r.status == 422
    r = fork(client, pid, {"up_to_step": 99})
    assert r.status == 422
    items = client.get("/trajectories").json()["items"]
    assert [i["id"] for i in items] == [pid]
    assert rev_of(get(client, pid)) == 1


def test_fork_unsupported_media_type(client):
    pid = create(client)
    r = client.request("POST", "/trajectories/%s/fork" % pid, raw=b'{"up_to_step": 0}',
                       headers={"If-Match": 'W/"1"', "Content-Type": "text/plain"})
    assert_error(r, 415, "UNSUPPORTED_MEDIA_TYPE")


def test_fork_payload_too_large(client):
    pid = create(client)
    big = (b'{"up_to_step": 0, "append": [{"role": "user", "content": "'
           + b"a" * (5 * 1024 * 1024 + 10) + b'"}]}')
    r = client.request("POST", "/trajectories/%s/fork" % pid, raw=big,
                       headers={"If-Match": 'W/"1"', "Content-Type": "application/json"})
    assert_error(r, 413, "PAYLOAD_TOO_LARGE")


# ---------- search ----------

def _search(client, **params):
    r = client.get("/trajectories?" + urllib.parse.urlencode(params))
    assert r.status == 200, r.body
    return r.json()["items"]


def _setup_tree(client):
    root_a = create(client, date="2025-10-01T00:00:00Z")
    root_b = create(client, status="finalized", date="2025-10-02T00:00:00Z")
    fa1 = fork(client, root_a, {"up_to_step": 1, "date": "2025-10-03T00:00:00Z",
                                "branch": "x"}).json()["id"]
    fa2 = fork(client, root_a, {"up_to_step": 2, "date": "2025-10-04T00:00:00Z"}).json()["id"]
    fb1 = fork(client, root_b, {"up_to_step": 0, "date": "2025-10-05T00:00:00Z"}).json()["id"]
    gfa = fork(client, fa1, {"up_to_step": 0, "date": "2025-10-06T00:00:00Z"}).json()["id"]
    return root_a, root_b, fa1, fa2, fb1, gfa


def test_search_parent_id_direct_children_only(client):
    root_a, root_b, fa1, fa2, fb1, gfa = _setup_tree(client)
    items = _search(client, parent_id=root_a)
    assert [i["id"] for i in items] == [fa2, fa1]
    for i in items:
        assert i["lineage"]["parent_id"] == root_a
    assert [i["id"] for i in _search(client, parent_id=fa1)] == [gfa]
    assert [i["id"] for i in _search(client, parent_id=root_b)] == [fb1]
    assert _search(client, parent_id=MISSING_ID) == []


def test_search_has_parent(client):
    root_a, root_b, fa1, fa2, fb1, gfa = _setup_tree(client)
    assert [i["id"] for i in _search(client, has_parent="true")] == [gfa, fb1, fa2, fa1]
    assert [i["id"] for i in _search(client, has_parent="false")] == [root_b, root_a]


def test_search_has_parent_combined_with_status(client):
    root_a, root_b, fa1, fa2, fb1, gfa = _setup_tree(client)
    assert [i["id"] for i in _search(client, has_parent="false", status="finalized")] == [root_b]
    assert [i["id"] for i in _search(client, parent_id=root_a, has_parent="true")] == [fa2, fa1]


def test_search_items_include_lineage(client):
    root_a, root_b, fa1, fa2, fb1, gfa = _setup_tree(client)
    items = {i["id"]: i for i in _search(client)}
    assert len(items) == 6
    assert items[root_a]["lineage"] == ROOT_LINEAGE
    assert items[fa1]["lineage"] == {"parent_id": root_a, "parent_rev": 1,
                                     "forked_from_step": 1, "branch": "x"}
    assert items[fa1]["status"] == "in_progress"
    assert items[fa1]["rev"] == 1
    assert items[fa1]["steps"] == 2


def test_search_forks_pagination(client):
    root_a, root_b, fa1, fa2, fb1, gfa = _setup_tree(client)
    r = client.get("/trajectories?has_parent=true&limit=3")
    assert r.status == 200
    b = r.json()
    assert [i["id"] for i in b["items"]] == [gfa, fb1, fa2]
    assert b["next_cursor"]
    r = client.get("/trajectories?" + urllib.parse.urlencode(
        {"has_parent": "true", "limit": 3, "cursor": b["next_cursor"]}))
    assert [i["id"] for i in r.json()["items"]] == [fa1]
    assert r.json()["next_cursor"] is None
