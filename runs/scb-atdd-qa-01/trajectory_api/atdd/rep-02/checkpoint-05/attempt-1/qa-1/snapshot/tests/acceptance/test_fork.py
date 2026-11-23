"""Acceptance tests for Part 3: forking trajectories and lineage."""
import re
import uuid

import pytest

from conftest import BASE_DOC, asst, make_doc, null_step

TS_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")
MISSING_ID = "7d3c2a5e-1b2c-4d3e-8f90-123456789abc"
ROOT_LINEAGE = {"parent_id": None, "parent_rev": None, "forked_from_step": None,
                "branch": None}


def im(rev):
    return {"If-Match": f'W/"{rev}"'}


def fork(server, pid, body, rev):
    return server.post(f"/trajectories/{pid}/fork", body, headers=im(rev))


def assert_err(r, status, code, field_path="__any__"):
    assert r.status == status, (r.status, r.raw)
    assert r.content_type.lower().startswith("application/json")
    err = r.json["error"]
    assert err["code"] == code, err
    assert isinstance(err.get("message"), str)
    assert "field_path" in err
    if field_path != "__any__":
        assert err["field_path"] == field_path, err
    return err


def get_full(server, rid):
    """Return (status, rev, lineage, trajectory, derived, body) from GET."""
    r = server.get(f"/trajectories/{rid}")
    assert r.status == 200, (r.status, r.raw)
    b = r.json
    rec = b.get("record") or {}

    def pick(name):
        if name in b:
            return b[name]
        return rec.get(name)

    return pick("status"), pick("rev"), pick("lineage"), rec.get("trajectory"), \
        b.get("derived"), b


def parent_ip(server):
    """In-progress parent with 5 steps (same steps as BASE_DOC)."""
    return server.create(make_doc(status="in_progress"))


def list_ids(server, **params):
    r = server.get("/trajectories", params=params)
    assert r.status == 200, (r.status, r.raw)
    return [i["id"] for i in r.json["items"]], r.json


# ------------------------------------------------------------ root lineage

def test_root_get_has_null_lineage(server):
    c = server.create(make_doc())
    _, _, lineage, _, _, _ = get_full(server, c["id"])
    assert lineage == ROOT_LINEAGE


def test_root_list_items_have_status_rev_lineage(server):
    c = server.create(make_doc(status="in_progress"))
    _, body = list_ids(server)
    item = body["items"][0]
    assert item["id"] == c["id"]
    assert item["status"] == "in_progress"
    assert item["rev"] == 1
    assert item["lineage"] == ROOT_LINEAGE


# ------------------------------------------------------------ basic fork

def test_fork_example_with_append(server):
    p = parent_ip(server)
    pid = p["id"]
    body = {
        "up_to_step": 2,
        "status": "in_progress",
        "branch": "retry-with-tool-use",
        "model": "gpt-x-pro-128k",
        "append": [
            asst("New branch reasoning...", 18, 64, 0.0072),
            null_step("environment", "grader: improved"),
        ],
    }
    r = fork(server, pid, body, 1)
    assert r.status == 201, (r.status, r.raw)
    assert r.content_type.lower().startswith("application/json")
    b = r.json
    uuid.UUID(b["id"])
    assert b["id"] != pid
    assert TS_Z.match(b["date"])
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
    assert TS_Z.match(b["created_at"])
    assert b["lineage"] == {"parent_id": pid, "parent_rev": 1, "forked_from_step": 2,
                            "branch": "retry-with-tool-use"}


def test_fork_copies_prefix_verbatim_and_appends(server):
    p = parent_ip(server)
    appended = [asst("New branch", 18, 64, 0.0072), null_step("environment", "improved")]
    r = fork(server, p["id"], {"up_to_step": 2, "append": appended}, 1)
    assert r.status == 201, (r.status, r.raw)
    st, rev, lineage, traj, derived, _ = get_full(server, r.json["id"])
    assert traj == BASE_DOC["trajectory"][:3] + appended
    assert st == "in_progress"
    assert rev == 1
    assert derived == {"steps": 5, "final_output_tokens": 64, "final_cost": 0.0072, "tool_calls": [], "tool_call_count": 0,
        # Part 5: derived includes wd and exec_log.
        "wd": {"step_states": [], "active_toolpack_version": None}, "exec_log": []}
    assert lineage["parent_id"] == p["id"]
    assert lineage["forked_from_step"] == 2


def test_fork_without_append_defaults(server):
    p = parent_ip(server)
    r = fork(server, p["id"], {"up_to_step": 3}, 1)
    assert r.status == 201, (r.status, r.raw)
    b = r.json
    assert b["status"] == "in_progress"
    assert b["rev"] == 1
    assert b["steps"] == 4
    assert b["final_output_tokens"] == 20
    assert b["final_cost"] == 0.0025
    assert TS_Z.match(b["date"])
    for f in ("task", "environment", "model", "framework"):
        assert b[f] == BASE_DOC[f]
    assert b["lineage"] == {"parent_id": p["id"], "parent_rev": 1,
                            "forked_from_step": 3, "branch": None}
    _, _, _, traj, _, _ = get_full(server, b["id"])
    assert traj == BASE_DOC["trajectory"][:4]


def test_fork_at_step_zero(server):
    p = parent_ip(server)
    r = fork(server, p["id"], {"up_to_step": 0}, 1)
    assert r.status == 201, (r.status, r.raw)
    assert r.json["steps"] == 1
    assert r.json["final_output_tokens"] == 0
    assert r.json["final_cost"] == 0
    assert r.json["lineage"]["forked_from_step"] == 0


def test_fork_at_last_step(server):
    p = parent_ip(server)
    r = fork(server, p["id"], {"up_to_step": 4}, 1)
    assert r.status == 201, (r.status, r.raw)
    assert r.json["steps"] == 5
    assert r.json["final_output_tokens"] == 28
    assert r.json["final_cost"] == 0.0039


def test_fork_with_explicit_date_and_overrides(server):
    p = parent_ip(server)
    body = {"up_to_step": 1, "date": "2025-06-01T10:20:30Z", "task": "t-new",
            "environment": "env-new", "model": "m-new", "framework": "fw-new",
            "metrics": {"pass": False, "score": 1, "note": "x"}}
    r = fork(server, p["id"], body, 1)
    assert r.status == 201, (r.status, r.raw)
    b = r.json
    assert b["date"] == "2025-06-01T10:20:30Z"
    assert (b["task"], b["environment"], b["model"], b["framework"]) == \
        ("t-new", "env-new", "m-new", "fw-new")
    assert b["metrics"] == {"pass": False, "score": 1, "note": "x"}
    _, _, _, _, _, g = get_full(server, b["id"])
    rec = g["record"]
    assert rec["date"] == "2025-06-01T10:20:30Z"
    assert rec["task"] == "t-new"
    assert rec["model"] == "m-new"
    assert rec["metrics"] == {"pass": False, "score": 1, "note": "x"}


def test_fork_finalized_on_create_example(server):
    p = parent_ip(server)
    body = {"up_to_step": 4, "status": "finalized",
            "metrics": {"pass": True, "note": "accepted earlier reasoning"}}
    r = fork(server, p["id"], body, 1)
    assert r.status == 201, (r.status, r.raw)
    b = r.json
    assert b["status"] == "finalized"
    assert b["rev"] == 1
    assert b["steps"] == 5
    assert b["final_output_tokens"] == 28
    assert b["final_cost"] == 0.0039
    assert b["metrics"] == {"pass": True, "note": "accepted earlier reasoning"}
    assert b["lineage"]["branch"] is None
    st, rev, _, _, _, _ = get_full(server, b["id"])
    assert (st, rev) == ("finalized", 1)
    # A finalized fork cannot be mutated.
    a = server.post(f"/trajectories/{b['id']}/steps",
                    {"steps": [null_step("user", "more")]}, headers=im(1))
    assert_err(a, 409, "ALREADY_FINALIZED")


def test_fork_finalized_with_empty_append_ok(server):
    p = parent_ip(server)
    r = fork(server, p["id"], {"up_to_step": 4, "status": "finalized", "append": []}, 1)
    assert r.status == 201, (r.status, r.raw)
    assert r.json["status"] == "finalized"
    assert r.json["steps"] == 5


def test_fork_finalized_with_nonempty_append_rejected(server):
    p = parent_ip(server)
    r = fork(server, p["id"], {"up_to_step": 4, "status": "finalized",
                               "append": [null_step("user", "x")]}, 1)
    assert r.status in (400, 422), (r.status, r.raw)
    assert "error" in r.json
    _, body = list_ids(server, has_parent="true")
    assert body["items"] == []


def test_fork_from_finalized_parent_allowed(server):
    p = server.create(make_doc())  # finalized, rev 1
    r = fork(server, p["id"], {"up_to_step": 2}, 1)
    assert r.status == 201, (r.status, r.raw)
    assert r.json["status"] == "in_progress"
    assert r.json["lineage"]["parent_rev"] == 1


# ------------------------------------------------------------ concurrency / parent

def test_fork_parent_rev_reflects_current_parent_rev(server):
    p = parent_ip(server)
    pid = p["id"]
    a = server.post(f"/trajectories/{pid}/steps",
                    {"steps": [null_step("user", "again")]}, headers=im(1))
    assert a.status == 200
    a = server.post(f"/trajectories/{pid}/steps",
                    {"steps": [asst("more", 1, 30, 0.004)]}, headers=im(2))
    assert a.status == 200
    r = fork(server, pid, {"up_to_step": 6}, 3)
    assert r.status == 201, (r.status, r.raw)
    assert r.json["rev"] == 1
    assert r.json["steps"] == 7
    assert r.json["final_output_tokens"] == 30
    assert r.json["lineage"]["parent_rev"] == 3


def test_fork_does_not_change_parent(server):
    p = parent_ip(server)
    pid = p["id"]
    r = fork(server, pid, {"up_to_step": 2, "append": [asst("b", 1, 99, 0.5)]}, 1)
    assert r.status == 201
    st, rev, lineage, traj, derived, _ = get_full(server, pid)
    assert (st, rev) == ("in_progress", 1)
    assert lineage == ROOT_LINEAGE
    assert traj == BASE_DOC["trajectory"]
    assert derived == {"steps": 5, "final_output_tokens": 28, "final_cost": 0.0039, "tool_calls": [], "tool_call_count": 0,
        # Part 5: derived includes wd and exec_log.
        "wd": {"step_states": [], "active_toolpack_version": None}, "exec_log": []}


def test_fork_and_parent_are_independent_after_fork(server):
    p = parent_ip(server)
    pid = p["id"]
    r = fork(server, pid, {"up_to_step": 4}, 1)
    assert r.status == 201
    fid = r.json["id"]
    # Append to fork; parent unchanged.
    a = server.post(f"/trajectories/{fid}/steps",
                    {"steps": [null_step("user", "fork-only")]}, headers=im(1))
    assert a.status == 200, (a.status, a.raw)
    assert a.json["rev"] == 2
    assert a.json["steps"] == 6
    _, prev, _, ptraj, _, _ = get_full(server, pid)
    assert prev == 1
    assert ptraj == BASE_DOC["trajectory"]
    # Append to parent; fork unchanged.
    a = server.post(f"/trajectories/{pid}/steps",
                    {"steps": [null_step("user", "parent-only")]}, headers=im(1))
    assert a.status == 200
    _, frev, _, ftraj, _, _ = get_full(server, fid)
    assert frev == 2
    assert ftraj == BASE_DOC["trajectory"] + [null_step("user", "fork-only")]


def test_fork_missing_if_match_409(server):
    p = parent_ip(server)
    r = server.post(f"/trajectories/{p['id']}/fork", {"up_to_step": 1})
    assert_err(r, 409, "REV_CONFLICT")


def test_fork_wrong_if_match_409_and_no_fork_created(server):
    p = parent_ip(server)
    r = fork(server, p["id"], {"up_to_step": 1}, 2)
    assert_err(r, 409, "REV_CONFLICT")
    _, body = list_ids(server, has_parent="true")
    assert body["items"] == []


def test_fork_unknown_parent_404(server):
    r = fork(server, MISSING_ID, {"up_to_step": 0}, 1)
    assert_err(r, 404, "NOT_FOUND")


# ------------------------------------------------------------ fork point

@pytest.mark.parametrize("step", [5, 9999, -1])
def test_fork_invalid_fork_point(server, step):
    p = parent_ip(server)
    r = fork(server, p["id"], {"up_to_step": step}, 1)
    assert_err(r, 422, "INVALID_FORK_POINT", "up_to_step")


# ------------------------------------------------------------ append validation

def test_fork_append_running_total_must_not_decrease_vs_prefix(server):
    p = parent_ip(server)
    # Last assistant in prefix [0..2] has output_tokens 20, cost 0.0025.
    r = fork(server, p["id"], {"up_to_step": 2,
                               "append": [asst("x", 1, 10, 0.01)]}, 1)
    assert_err(r, 422, "VALIDATION_FAILED", "append[0].output_tokens")


def test_fork_append_cost_must_not_decrease_vs_prefix(server):
    p = parent_ip(server)
    r = fork(server, p["id"], {"up_to_step": 2,
                               "append": [null_step("user", "u"),
                                          asst("x", 1, 25, 0.001)]}, 1)
    assert_err(r, 422, "VALIDATION_FAILED", "append[1].cost")


def test_fork_append_only_compares_with_copied_prefix(server):
    p = parent_ip(server)
    # Parent step 4 has 28 / 0.0039, but it is not in the prefix [0..2].
    r = fork(server, p["id"], {"up_to_step": 2,
                               "append": [asst("x", 1, 21, 0.003)]}, 1)
    assert r.status == 201, (r.status, r.raw)
    assert r.json["final_output_tokens"] == 21
    assert r.json["final_cost"] == 0.003


def test_fork_append_starts_fresh_without_prefix_assistant(server):
    p = parent_ip(server)
    r = fork(server, p["id"], {"up_to_step": 1,
                               "append": [asst("x", 0, 0, 0)]}, 1)
    assert r.status == 201, (r.status, r.raw)
    assert r.json["steps"] == 3
    assert r.json["final_output_tokens"] == 0


def test_fork_append_within_append_non_decreasing(server):
    p = parent_ip(server)
    r = fork(server, p["id"], {"up_to_step": 1,
                               "append": [asst("a", 1, 50, 0.5),
                                          asst("b", 1, 40, 0.6)]}, 1)
    assert_err(r, 422, "VALIDATION_FAILED", "append[1].output_tokens")


def test_fork_append_schema_violation_field_path(server):
    p = parent_ip(server)
    bad = {"role": "user", "content": "u", "input_tokens": None,
           "output_tokens": None, "cost": 0.1}
    r = fork(server, p["id"], {"up_to_step": 1,
                               "append": [null_step("user", "ok"), null_step("user", "ok"), bad]}, 1)
    assert_err(r, 422, "VALIDATION_FAILED", "append[2].cost")


def test_fork_append_bad_role(server):
    p = parent_ip(server)
    r = fork(server, p["id"], {"up_to_step": 1,
                               "append": [{"role": "robot", "content": "x"}]}, 1)
    assert_err(r, 422, "VALIDATION_FAILED", "append[0].role")


def test_fork_append_more_than_100_rejected(server):
    p = parent_ip(server)
    steps = [null_step("user", f"s{i}") for i in range(101)]
    r = fork(server, p["id"], {"up_to_step": 1, "append": steps}, 1)
    assert r.status == 422, (r.status, r.raw)
    assert r.json["error"]["code"] == "VALIDATION_FAILED"


def test_fork_append_exactly_100_ok(server):
    p = parent_ip(server)
    steps = [null_step("user", f"s{i}") for i in range(100)]
    r = fork(server, p["id"], {"up_to_step": 1, "append": steps}, 1)
    assert r.status == 201, (r.status, r.raw)
    assert r.json["steps"] == 102


# ------------------------------------------------------------ other validation

@pytest.mark.parametrize("field,value", [
    ("task", ""), ("model", "x" * 201), ("environment", 5), ("framework", None),
])
def test_fork_bad_string_override_rejected(server, field, value):
    p = parent_ip(server)
    r = fork(server, p["id"], {"up_to_step": 1, field: value}, 1)
    assert r.status in (400, 422), (r.status, r.raw)
    assert r.json["error"]["field_path"] == field
    _, body = list_ids(server, has_parent="true")
    assert body["items"] == []


def test_fork_bad_metrics_rejected(server):
    p = parent_ip(server)
    r = fork(server, p["id"], {"up_to_step": 1, "metrics": {"k": [1, 2]}}, 1)
    assert r.status in (400, 422), (r.status, r.raw)
    assert r.json["error"]["field_path"] == "metrics.k"


def test_fork_bad_status_rejected(server):
    p = parent_ip(server)
    r = fork(server, p["id"], {"up_to_step": 1, "status": "done"}, 1)
    assert r.status in (400, 422), (r.status, r.raw)
    assert r.json["error"]["field_path"] == "status"


def test_fork_branch_trimmed(server):
    p = parent_ip(server)
    r = fork(server, p["id"], {"up_to_step": 1, "branch": "  exp-a  "}, 1)
    assert r.status == 201, (r.status, r.raw)
    assert r.json["lineage"]["branch"] == "exp-a"
    _, _, lineage, _, _, _ = get_full(server, r.json["id"])
    assert lineage["branch"] == "exp-a"


def test_fork_blank_branch_becomes_null(server):
    p = parent_ip(server)
    r = fork(server, p["id"], {"up_to_step": 1, "branch": "    "}, 1)
    assert r.status == 201, (r.status, r.raw)
    assert r.json["lineage"]["branch"] is None


def test_fork_branch_max_length(server):
    p = parent_ip(server)
    ok = fork(server, p["id"], {"up_to_step": 1, "branch": "b" * 64}, 1)
    assert ok.status == 201, (ok.status, ok.raw)
    assert ok.json["lineage"]["branch"] == "b" * 64
    bad = fork(server, p["id"], {"up_to_step": 1, "branch": "b" * 65}, 1)
    assert bad.status in (400, 422), (bad.status, bad.raw)
    assert bad.json["error"]["field_path"] == "branch"


def test_fork_wrong_content_type_415(server):
    p = parent_ip(server)
    r = server.post(f"/trajectories/{p['id']}/fork", b'{"up_to_step": 1}',
                    headers={**im(1), "Content-Type": "text/plain"})
    assert_err(r, 415, "UNSUPPORTED_MEDIA_TYPE")


def test_fork_payload_too_large_413(server):
    p = parent_ip(server)
    big = (b'{"up_to_step": 1, "append": [{"role": "user", "content": "'
           + b"a" * (5 * 1024 * 1024 + 10) + b'"}]}')
    r = server.post(f"/trajectories/{p['id']}/fork", big,
                    headers={**im(1), "Content-Type": "application/json"})
    assert_err(r, 413, "PAYLOAD_TOO_LARGE")


# ------------------------------------------------------------ fork of fork / search

def _tree(server):
    root = server.create(make_doc(date="2025-01-01T00:00:00Z", status="in_progress"))
    other = server.create(make_doc(date="2025-01-02T00:00:00Z"))
    c1 = fork(server, root["id"], {"up_to_step": 2, "date": "2025-02-01T00:00:00Z"}, 1)
    c2 = fork(server, root["id"], {"up_to_step": 4, "date": "2025-03-01T00:00:00Z",
                                   "branch": "b2"}, 1)
    assert c1.status == 201 and c2.status == 201, (c1.raw, c2.raw)
    g = fork(server, c1.json["id"], {"up_to_step": 1, "date": "2025-04-01T00:00:00Z"}, 1)
    assert g.status == 201, (g.status, g.raw)
    return root, other, c1.json, c2.json, g.json


def test_fork_of_fork_lineage(server):
    root, _, c1, _, g = _tree(server)
    assert g["lineage"] == {"parent_id": c1["id"], "parent_rev": 1,
                            "forked_from_step": 1, "branch": None}
    _, _, lineage, traj, _, _ = get_full(server, g["id"])
    assert lineage["parent_id"] == c1["id"]
    assert traj == BASE_DOC["trajectory"][:2]


def test_search_parent_id_direct_children_only(server):
    root, _, c1, c2, g = _tree(server)
    ids, body = list_ids(server, parent_id=root["id"])
    assert ids == [c2["id"], c1["id"]]  # date desc
    for item in body["items"]:
        assert item["lineage"]["parent_id"] == root["id"]
        assert item["status"] == "in_progress"
        assert item["rev"] == 1
    assert body["items"][0]["lineage"] == {"parent_id": root["id"], "parent_rev": 1,
                                           "forked_from_step": 4, "branch": "b2"}
    ids, _ = list_ids(server, parent_id=c1["id"])
    assert ids == [g["id"]]
    ids, _ = list_ids(server, parent_id=MISSING_ID)
    assert ids == []


def test_search_has_parent_filter(server):
    root, other, c1, c2, g = _tree(server)
    ids, _ = list_ids(server, has_parent="true")
    assert ids == [g["id"], c2["id"], c1["id"]]
    ids, body = list_ids(server, has_parent="false")
    assert ids == [other["id"], root["id"]]
    for item in body["items"]:
        assert item["lineage"] == ROOT_LINEAGE
    ids, _ = list_ids(server)
    assert ids == [g["id"], c2["id"], c1["id"], other["id"], root["id"]]


def test_search_parent_filters_combine_with_others(server):
    root, _, c1, c2, g = _tree(server)
    ids, _ = list_ids(server, parent_id=root["id"], start="2025-02-15T00:00:00Z")
    assert ids == [c2["id"]]
    ids, _ = list_ids(server, has_parent="true", status="finalized")
    assert ids == []
