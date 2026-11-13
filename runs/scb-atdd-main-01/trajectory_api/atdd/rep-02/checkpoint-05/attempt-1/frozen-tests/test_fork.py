"""Acceptance tests for Part 3: forking trajectories."""
import copy
import json
import urllib.parse

import pytest

from traj_helpers import UUID4_RE, ZTS_RE, asst, assert_error, simple_doc, step

UNKNOWN_ID = "3a6d1f7c-7a71-4d8e-a2ae-2b7a5b3d6c55"

NULL_LINEAGE = {"parent_id": None, "parent_rev": None, "forked_from_step": None, "branch": None}

PARENT_TRAJ = [
    step("system", "You are helpful."),
    step("user", "What is 2+2? é中"),
    asst("Thinking... Answer: 4", 12, 20, 0.0025),
    step("environment", "graded: correct"),
    asst("Final answer: 4", 3, 28, 0.0039),
]


def im(rev):
    return {"If-Match": 'W/"%d"' % rev}


def create(server, task, trajectory=None, status=None, metrics=None, **kw):
    doc = simple_doc(task, trajectory=copy.deepcopy(trajectory if trajectory is not None
                                                    else PARENT_TRAJ),
                     metrics=metrics, **kw)
    if status is not None:
        doc["status"] = status
    r = server.post("/trajectories", doc)
    assert r.status == 201, r.raw
    return r.json, doc


def fork(server, id_, rev, body):
    return server.post("/trajectories/%s/fork" % id_, body, headers=im(rev))


def get(server, id_):
    r = server.get("/trajectories/" + id_)
    assert r.status == 200, r.raw
    return r.json


def lineage_of(get_json):
    if "lineage" in get_json:
        return get_json["lineage"]
    return get_json["record"]["lineage"]


def search(server, **params):
    r = server.get("/trajectories?" + urllib.parse.urlencode(params))
    assert r.status == 200, r.raw
    return r.json


def ok_fork(server, id_, rev, body):
    r = fork(server, id_, rev, body)
    assert r.status == 201, r.raw
    return r.json


# ---------------------------------------------------------------- lineage on roots

def test_root_get_has_null_lineage(server):
    c, _ = create(server, "fork_root_lineage")
    assert lineage_of(get(server, c["id"])) == NULL_LINEAGE


def test_root_search_item_has_lineage_status_rev(server):
    create(server, "fork_root_search_item")
    items = search(server, task="fork_root_search_item")["items"]
    assert len(items) == 1
    it = items[0]
    assert it["lineage"] == NULL_LINEAGE
    assert it["status"] == "finalized"
    assert it["rev"] == 1


# ---------------------------------------------------------------- success

def test_fork_with_append_example_shape(server):
    c, doc = create(server, "fork_example1", status="in_progress",
                    framework="my-agent-v2", environment="local-sim", model="gpt-x-pro")
    body = {
        "up_to_step": 2,
        "status": "in_progress",
        "branch": "retry-with-tool-use",
        "model": "gpt-x-pro-128k",
        "append": [
            asst("New branch reasoning...", 18, 64, 0.0072),
            step("environment", "grader: improved"),
        ],
    }
    r = fork(server, c["id"], 1, body)
    assert r.status == 201, r.raw
    assert r.content_type.lower().startswith("application/json")
    b = r.json
    assert UUID4_RE.match(b["id"]) and b["id"] != c["id"]
    assert b["task"] == "fork_example1"
    assert b["environment"] == "local-sim"
    assert b["framework"] == "my-agent-v2"
    assert b["model"] == "gpt-x-pro-128k"
    assert b["metrics"] == {}
    assert b["status"] == "in_progress"
    assert b["rev"] == 1
    assert b["steps"] == 5
    assert b["final_output_tokens"] == 64
    assert b["final_cost"] == 0.0072
    assert ZTS_RE.match(b["date"]), b["date"]
    assert ZTS_RE.match(b["created_at"]), b["created_at"]
    assert b["lineage"] == {"parent_id": c["id"], "parent_rev": 1,
                            "forked_from_step": 2, "branch": "retry-with-tool-use"}


def test_fork_copies_prefix_verbatim_and_appends(server):
    c, doc = create(server, "fork_verbatim")
    appended = [asst("more", 1, 30, 0.004), step("user", "follow up")]
    b = ok_fork(server, c["id"], 1, {"up_to_step": 3, "append": appended})
    j = get(server, b["id"])
    assert j["record"]["trajectory"] == PARENT_TRAJ[:4] + appended
    assert {k: w for k, w in j["derived"].items() if k in ("steps", "final_output_tokens", "final_cost")} == {"steps": 6, "final_output_tokens": 30, "final_cost": 0.004}
    # Parent unchanged.
    pj = get(server, c["id"])
    assert pj["record"]["trajectory"] == PARENT_TRAJ
    assert pj["rev"] == 1


def test_fork_get_reflects_lineage_status_rev(server):
    c, _ = create(server, "fork_get_lineage")
    b = ok_fork(server, c["id"], 1, {"up_to_step": 1, "branch": "b1"})
    j = get(server, b["id"])
    assert j["id"] == b["id"]
    assert j["status"] == "in_progress"
    assert j["rev"] == 1
    assert lineage_of(j) == {"parent_id": c["id"], "parent_rev": 1,
                             "forked_from_step": 1, "branch": "b1"}


def test_fork_defaults_inherit_parent_fields(server):
    c, doc = create(server, "fork_defaults", model="mX", environment="eX", framework="fX",
                    metrics={"pass": True})
    b = ok_fork(server, c["id"], 1, {"up_to_step": 4})
    assert (b["task"], b["model"], b["environment"], b["framework"]) == (
        "fork_defaults", "mX", "eX", "fX")
    assert b["status"] == "in_progress"
    assert b["steps"] == 5
    assert b["final_output_tokens"] == 28
    assert b["final_cost"] == 0.0039
    assert b["lineage"]["branch"] is None
    assert ZTS_RE.match(b["date"])


def test_fork_all_overrides(server):
    c, _ = create(server, "fork_overrides_parent")
    b = ok_fork(server, c["id"], 1, {
        "up_to_step": 0,
        "date": "2024-01-02T03:04:05Z",
        "task": "fork_overrides_child",
        "environment": "env-o",
        "model": "model-o",
        "framework": "fw-o",
        "metrics": {"score": 0.5, "note": "n", "pass": False},
    })
    assert b["date"] == "2024-01-02T03:04:05Z"
    assert (b["task"], b["environment"], b["model"], b["framework"]) == (
        "fork_overrides_child", "env-o", "model-o", "fw-o")
    assert b["metrics"] == {"score": 0.5, "note": "n", "pass": False}
    assert b["steps"] == 1
    assert b["final_output_tokens"] == 0
    assert b["final_cost"] == 0
    j = get(server, b["id"])
    assert j["record"]["task"] == "fork_overrides_child"
    assert j["record"]["date"] == "2024-01-02T03:04:05Z"
    assert j["record"]["trajectory"] == PARENT_TRAJ[:1]


def test_fork_finalized_no_append_example(server):
    c, _ = create(server, "fork_example3", status="in_progress")
    b = ok_fork(server, c["id"], 1, {
        "up_to_step": 4, "status": "finalized",
        "metrics": {"pass": True, "note": "accepted earlier reasoning"},
    })
    assert b["status"] == "finalized"
    assert b["rev"] == 1
    assert b["steps"] == 5
    assert b["final_output_tokens"] == 28
    assert b["final_cost"] == 0.0039
    assert b["metrics"] == {"pass": True, "note": "accepted earlier reasoning"}
    assert b["lineage"] == {"parent_id": c["id"], "parent_rev": 1,
                            "forked_from_step": 4, "branch": None}
    j = get(server, b["id"])
    assert j["status"] == "finalized"
    # Finalized fork cannot be appended to.
    r = server.post("/trajectories/%s/steps" % b["id"], {"steps": [step("user", "x")]},
                    headers=im(1))
    assert_error(r, 409, "ALREADY_FINALIZED")


def test_fork_finalized_with_empty_append_ok(server):
    c, _ = create(server, "fork_final_empty_append")
    b = ok_fork(server, c["id"], 1, {"up_to_step": 2, "status": "finalized", "append": []})
    assert b["status"] == "finalized"
    assert b["steps"] == 3


def test_fork_finalized_with_nonempty_append_rejected(server):
    c, _ = create(server, "fork_final_with_append")
    r = fork(server, c["id"], 1, {"up_to_step": 2, "status": "finalized",
                                  "append": [step("user", "x")]})
    assert r.status in (400, 409, 422), r.raw
    assert search(server, parent_id=c["id"])["items"] == []


def test_fork_parent_rev_unchanged_and_lineage_records_rev(server):
    c, _ = create(server, "fork_parent_rev", status="in_progress",
                  trajectory=[step("user", "q"), asst("a", 1, 5, 0.1)])
    r = server.post("/trajectories/%s/steps" % c["id"],
                    {"steps": [asst("b", 1, 6, 0.2), step("environment", "e")]}, headers=im(1))
    assert r.status == 200, r.raw
    b = ok_fork(server, c["id"], 2, {"up_to_step": 3})
    assert b["lineage"]["parent_rev"] == 2
    assert b["final_output_tokens"] == 6
    assert get(server, c["id"])["rev"] == 2
    # Can fork again with the same rev (unchanged by fork).
    b2 = ok_fork(server, c["id"], 2, {"up_to_step": 0})
    assert b2["id"] != b["id"]


def test_fork_of_fork(server):
    c, _ = create(server, "fork_of_fork")
    f1 = ok_fork(server, c["id"], 1, {"up_to_step": 3})
    f2 = ok_fork(server, f1["id"], 1, {"up_to_step": 1, "branch": "grandchild"})
    assert f2["lineage"] == {"parent_id": f1["id"], "parent_rev": 1,
                             "forked_from_step": 1, "branch": "grandchild"}
    assert get(server, f2["id"])["record"]["trajectory"] == PARENT_TRAJ[:2]


def test_in_progress_fork_supports_append_and_finalize(server):
    c, _ = create(server, "fork_then_mutate")
    b = ok_fork(server, c["id"], 1, {"up_to_step": 2})
    r = server.post("/trajectories/%s/steps" % b["id"], {"steps": [asst("x", 1, 25, 0.003)]},
                    headers=im(1))
    assert r.status == 200, r.raw
    assert r.json["rev"] == 2
    assert r.json["steps"] == 4
    r = server.post("/trajectories/%s/finalize" % b["id"], {"metrics": {"pass": True}},
                    headers=im(2))
    assert r.status == 200, r.raw
    assert r.json["status"] == "finalized"
    assert lineage_of(get(server, b["id"]))["parent_id"] == c["id"]


def test_fork_totals_endpoint(server):
    c, _ = create(server, "fork_totals")
    b = ok_fork(server, c["id"], 1, {"up_to_step": 2,
                                     "append": [step("user", "u"), asst("z", 2, 40, 0.01)]})
    r = server.get("/trajectories/%s/totals" % b["id"])
    assert r.status == 200, r.raw
    totals = r.json["running_totals"]
    assert [t["cumulative_output_tokens"] for t in totals] == [0, 0, 20, 20, 40]
    assert [t["cumulative_cost"] for t in totals][2:] == [0.0025, 0.0025, 0.01]


# ---------------------------------------------------------------- branch label

def test_branch_trimmed(server):
    c, _ = create(server, "fork_branch_trim")
    b = ok_fork(server, c["id"], 1, {"up_to_step": 0, "branch": "  my-branch \t"})
    assert b["lineage"]["branch"] == "my-branch"
    assert lineage_of(get(server, b["id"]))["branch"] == "my-branch"


def test_branch_whitespace_only_becomes_null(server):
    c, _ = create(server, "fork_branch_blank")
    b = ok_fork(server, c["id"], 1, {"up_to_step": 0, "branch": "   "})
    assert b["lineage"]["branch"] is None


def test_branch_max_64_ok(server):
    c, _ = create(server, "fork_branch_64")
    b = ok_fork(server, c["id"], 1, {"up_to_step": 0, "branch": "b" * 64})
    assert b["lineage"]["branch"] == "b" * 64


def test_branch_too_long_rejected(server):
    c, _ = create(server, "fork_branch_65")
    r = fork(server, c["id"], 1, {"up_to_step": 0, "branch": "b" * 65})
    assert r.status in (400, 422), r.raw
    assert r.json["error"]["field_path"] == "branch"


# ---------------------------------------------------------------- running totals in append

def test_append_must_continue_prefix_totals(server):
    c, _ = create(server, "fork_rt_violation")
    # prefix [0..2] ends with assistant output_tokens=20, cost=0.0025
    r = fork(server, c["id"], 1, {"up_to_step": 2,
                                  "append": [asst("less", 1, 19, 0.003)]})
    assert_error(r, 422, "VALIDATION_FAILED", "append[0].output_tokens")


def test_append_cost_decrease_rejected_with_index(server):
    c, _ = create(server, "fork_rt_cost")
    r = fork(server, c["id"], 1, {"up_to_step": 2, "append": [
        step("user", "u"), asst("ok", 1, 20, 0.0025), asst("bad", 1, 21, 0.001)]})
    assert_error(r, 422, "VALIDATION_FAILED", "append[2].cost")


def test_append_totals_relative_to_prefix_not_full_parent(server):
    c, _ = create(server, "fork_rt_prefix_only")
    # Parent full final is 28, but prefix [0..2] ends at 20, so 21 is fine.
    b = ok_fork(server, c["id"], 1, {"up_to_step": 2, "append": [asst("ok", 1, 21, 0.003)]})
    assert b["final_output_tokens"] == 21
    assert b["final_cost"] == 0.003


def test_append_fresh_totals_when_prefix_has_no_assistant(server):
    c, _ = create(server, "fork_rt_fresh")
    b = ok_fork(server, c["id"], 1, {"up_to_step": 1, "append": [asst("ok", 0, 0, 0)]})
    assert b["final_output_tokens"] == 0
    assert b["final_cost"] == 0
    assert b["steps"] == 3


@pytest.mark.parametrize("bad_step,path", [
    ({"role": "robot", "content": "x", "input_tokens": None, "output_tokens": None, "cost": None},
     "append[1].role"),
    (step("user", ""), "append[1].content"),
    (step("user", "x", cost=0.1), "append[1].cost"),
    ({"role": "assistant", "content": "x", "input_tokens": 1, "output_tokens": 50},
     "append[1].cost"),
    (asst("x", 1, 50, -1), "append[1].cost"),
])
def test_append_schema_violations(server, bad_step, path):
    c, _ = create(server, "fork_append_schema")
    r = fork(server, c["id"], 1, {"up_to_step": 4, "append": [step("user", "ok"), bad_step]})
    assert_error(r, 422, "VALIDATION_FAILED", path)


def test_append_more_than_100_rejected(server):
    c, _ = create(server, "fork_append_101")
    r = fork(server, c["id"], 1, {"up_to_step": 0,
                                  "append": [step("user", "s%d" % i) for i in range(101)]})
    assert r.status in (400, 422), r.raw


def test_append_exactly_100_ok(server):
    c, _ = create(server, "fork_append_100")
    b = ok_fork(server, c["id"], 1, {"up_to_step": 0,
                                     "append": [step("user", "s%d" % i) for i in range(100)]})
    assert b["steps"] == 101


def test_failed_fork_creates_nothing(server):
    c, _ = create(server, "fork_failed_nothing")
    r = fork(server, c["id"], 1, {"up_to_step": 2, "append": [asst("less", 1, 1, 0.0)]})
    assert r.status == 422, r.raw
    assert search(server, parent_id=c["id"])["items"] == []
    assert search(server, task="fork_failed_nothing")["items"][0]["id"] == c["id"]
    assert len(search(server, task="fork_failed_nothing")["items"]) == 1


# ---------------------------------------------------------------- fork point

@pytest.mark.parametrize("up", [9999, 5, -1])
def test_invalid_fork_point(server, up):
    c, _ = create(server, "fork_bad_point")
    r = fork(server, c["id"], 1, {"up_to_step": up})
    assert_error(r, 422, "INVALID_FORK_POINT", "up_to_step")


def test_fork_point_last_index_ok(server):
    c, _ = create(server, "fork_last_point")
    b = ok_fork(server, c["id"], 1, {"up_to_step": 4})
    assert b["lineage"]["forked_from_step"] == 4


@pytest.mark.parametrize("body", [{}, {"up_to_step": "2"}, {"up_to_step": 1.5},
                                  {"up_to_step": True}])
def test_missing_or_non_integer_fork_point_rejected(server, body):
    c, _ = create(server, "fork_bad_type_point")
    r = fork(server, c["id"], 1, body)
    assert r.status in (400, 422), r.raw
    assert r.json["error"]["field_path"] == "up_to_step"


# ---------------------------------------------------------------- top-level validation

@pytest.mark.parametrize("field,value", [
    ("task", ""), ("model", "x" * 201), ("environment", 5), ("framework", ""),
])
def test_invalid_top_level_override(server, field, value):
    c, _ = create(server, "fork_bad_override")
    r = fork(server, c["id"], 1, {"up_to_step": 0, field: value})
    assert r.status in (400, 422), r.raw
    assert r.json["error"]["field_path"] == field


def test_invalid_metrics_rejected(server):
    c, _ = create(server, "fork_bad_metrics")
    r = fork(server, c["id"], 1, {"up_to_step": 0, "metrics": {"k": [1, 2]}})
    assert r.status in (400, 422), r.raw


def test_invalid_status_rejected(server):
    c, _ = create(server, "fork_bad_status")
    r = fork(server, c["id"], 1, {"up_to_step": 0, "status": "done"})
    assert r.status in (400, 422), r.raw
    assert r.json["error"]["field_path"] == "status"


def test_invalid_date_rejected(server):
    c, _ = create(server, "fork_bad_date")
    r = fork(server, c["id"], 1, {"up_to_step": 0, "date": "2024-01-02 03:04:05"})
    assert r.status in (400, 422), r.raw
    assert r.json["error"]["field_path"] == "date"


# ---------------------------------------------------------------- errors: 404/409/415/413

def test_fork_unknown_parent_404(server):
    r = fork(server, UNKNOWN_ID, 1, {"up_to_step": 0})
    assert_error(r, 404, "NOT_FOUND")


def test_fork_rev_mismatch(server):
    c, _ = create(server, "fork_rev_mismatch")
    r = fork(server, c["id"], 2, {"up_to_step": 0})
    assert_error(r, 409, "REV_CONFLICT")


@pytest.mark.parametrize("hdr", [None, "1", '"1"', 'W/"x"'])
def test_fork_missing_or_malformed_if_match(server, hdr):
    c, _ = create(server, "fork_if_match_bad")
    headers = {} if hdr is None else {"If-Match": hdr}
    r = server.post("/trajectories/%s/fork" % c["id"], {"up_to_step": 0}, headers=headers)
    assert_error(r, 409, "REV_CONFLICT")
    assert search(server, parent_id=c["id"])["items"] == []


def test_fork_unsupported_media_type(server):
    c, _ = create(server, "fork_415")
    r = server.post("/trajectories/%s/fork" % c["id"], raw=json.dumps({"up_to_step": 0}).encode(),
                    headers=dict(im(1), **{"Content-Type": "text/plain"}))
    assert_error(r, 415, "UNSUPPORTED_MEDIA_TYPE")


def test_fork_payload_too_large(server):
    c, _ = create(server, "fork_413")
    big = json.dumps({"up_to_step": 0,
                      "append": [step("user", "x" * (5 * 1024 * 1024 + 10))]}).encode()
    r = server.post("/trajectories/%s/fork" % c["id"], raw=big,
                    headers=dict(im(1), **{"Content-Type": "application/json"}))
    assert_error(r, 413, "PAYLOAD_TOO_LARGE")


# ---------------------------------------------------------------- search filters

def test_search_parent_id_direct_children_only(server):
    c, _ = create(server, "fork_search_parent")
    f1 = ok_fork(server, c["id"], 1, {"up_to_step": 1, "date": "2025-01-01T00:00:00Z"})
    f2 = ok_fork(server, c["id"], 1, {"up_to_step": 2, "date": "2025-02-01T00:00:00Z",
                                      "branch": "two"})
    g = ok_fork(server, f1["id"], 1, {"up_to_step": 0})
    items = search(server, parent_id=c["id"])["items"]
    # Default ordering: date descending.
    assert [it["id"] for it in items] == [f2["id"], f1["id"]]
    assert items[0]["lineage"] == {"parent_id": c["id"], "parent_rev": 1,
                                   "forked_from_step": 2, "branch": "two"}
    assert items[0]["status"] == "in_progress"
    assert items[0]["rev"] == 1
    assert [it["id"] for it in search(server, parent_id=f1["id"])["items"]] == [g["id"]]


def test_search_parent_id_unknown_empty(server):
    assert search(server, parent_id=UNKNOWN_ID)["items"] == []


def test_search_has_parent(server):
    c, _ = create(server, "fork_has_parent")
    f = ok_fork(server, c["id"], 1, {"up_to_step": 0})
    assert [it["id"] for it in search(server, task="fork_has_parent", has_parent="true")["items"]] \
        == [f["id"]]
    assert [it["id"] for it in search(server, task="fork_has_parent", has_parent="false")["items"]] \
        == [c["id"]]
    both = {it["id"] for it in search(server, task="fork_has_parent")["items"]}
    assert both == {c["id"], f["id"]}


def test_search_has_parent_combined_with_parent_id_and_status(server):
    c, _ = create(server, "fork_combo")
    f_ip = ok_fork(server, c["id"], 1, {"up_to_step": 4})
    f_fin = ok_fork(server, c["id"], 1, {"up_to_step": 4, "status": "finalized"})
    ids = [it["id"] for it in search(server, parent_id=c["id"], status="finalized")["items"]]
    assert ids == [f_fin["id"]]
    ids = {it["id"] for it in search(server, parent_id=c["id"], has_parent="true")["items"]}
    assert ids == {f_ip["id"], f_fin["id"]}
    assert search(server, parent_id=c["id"], has_parent="false")["items"] == []


def test_fork_task_override_affects_search(server):
    c, _ = create(server, "fork_task_src")
    f = ok_fork(server, c["id"], 1, {"up_to_step": 0, "task": "fork_task_dst"})
    assert [it["id"] for it in search(server, task="fork_task_dst")["items"]] == [f["id"]]
    assert [it["id"] for it in search(server, task="fork_task_src")["items"]] == [c["id"]]
