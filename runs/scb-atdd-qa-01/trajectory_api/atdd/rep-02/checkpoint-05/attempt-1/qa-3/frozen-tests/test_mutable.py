"""Acceptance tests for Part 2: in-progress trajectories, append and finalize."""
import re

import pytest

from conftest import asst, make_doc, null_step

TS_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")
MISSING_ID = "7d3c2a5e-1b2c-4d3e-8f90-123456789abc"
REV_MSG = "rev mismatch; fetch latest trajectory and retry"


def im(rev):
    return {"If-Match": f'W/"{rev}"'}


def status_rev(server, rid):
    """Read status/rev from GET /trajectories/{id} (top level or inside record)."""
    r = server.get(f"/trajectories/{rid}")
    assert r.status == 200, (r.status, r.raw)
    b = r.json
    st = b.get("status", (b.get("record") or {}).get("status"))
    rev = b.get("rev", (b.get("record") or {}).get("rev"))
    return st, rev, b


def in_progress_doc(**kw):
    traj = kw.pop("trajectory", [
        null_step("system", "You are helpful."),
        null_step("user", "What is 2+2?"),
        asst("Thinking...", 12, 20, 0.0025),
    ])
    return make_doc(status="in_progress", trajectory=traj, **kw)


def create_ip(server, **kw):
    return server.create(in_progress_doc(**kw))


def append(server, rid, steps, rev):
    return server.post(f"/trajectories/{rid}/steps", {"steps": steps}, headers=im(rev))


def assert_err(r, status, code):
    assert r.status == status, (r.status, r.raw)
    assert r.content_type.lower().startswith("application/json")
    err = r.json["error"]
    assert err["code"] == code
    assert "message" in err
    assert "field_path" in err
    return err


# ------------------------------------------------------------ create / get

def test_default_status_is_finalized_with_rev_1(server):
    c = server.create(make_doc())
    st, rev, _ = status_rev(server, c["id"])
    assert st == "finalized"
    assert rev == 1


def test_create_in_progress_status_and_rev(server):
    c = create_ip(server)
    st, rev, b = status_rev(server, c["id"])
    assert st == "in_progress"
    assert rev == 1
    assert b["derived"] == {"steps": 3, "final_output_tokens": 20, "final_cost": 0.0025, "tool_calls": [], "tool_call_count": 0,
        # Part 5: derived includes wd and exec_log.
        "wd": {"step_states": [], "active_toolpack_version": None}, "exec_log": []}


def test_in_progress_create_allows_assistant_only_at_end(server):
    # The "assistant before the end" rule is only enforced at finalization.
    doc = in_progress_doc(trajectory=[null_step("user", "hi"), asst("a", 1, 5, 0.1)])
    r = server.post("/trajectories", doc)
    assert r.status == 201, (r.status, r.raw)


def test_finalized_create_still_enforces_assistant_before_end(server):
    # A lone assistant step is rejected; [user, assistant] is covered in
    # test_qa_cp3_round1.py (rejected, per cp3 QA round 1).
    doc = make_doc(trajectory=[asst("a", 1, 5, 0.1)])
    r = server.post("/trajectories", doc)
    assert r.status == 400
    assert r.json["error"]["code"] == "INVALID_INPUT"


# ------------------------------------------------------------------ append

def test_append_success_example(server):
    c = create_ip(server)
    rid = c["id"]
    r = append(server, rid, [
        asst("Continuing...", 7, 35, 0.0048),
        null_step("environment", "grader: partial"),
    ], 1)
    assert r.status == 200, (r.status, r.raw)
    assert r.content_type.lower().startswith("application/json")
    b = r.json
    assert b["id"] == rid
    assert b["status"] == "in_progress"
    assert b["rev"] == 2
    assert b["appended"] == 2
    assert b["steps"] == 5
    assert b["final_output_tokens"] == 35
    assert b["final_cost"] == 0.0048
    assert TS_Z.match(b["updated_at"])


def test_append_reflected_in_get_and_totals(server):
    c = create_ip(server)
    rid = c["id"]
    assert append(server, rid, [null_step("user", "more please")], 1).status == 200
    r = append(server, rid, [asst("next", 2, 40, 0.005), null_step("environment", "ok")], 2)
    assert r.status == 200
    assert r.json["rev"] == 3
    assert r.json["steps"] == 6
    st, rev, b = status_rev(server, rid)
    assert st == "in_progress"
    assert rev == 3
    assert b["derived"] == {"steps": 6, "final_output_tokens": 40, "final_cost": 0.005, "tool_calls": [], "tool_call_count": 0,
        # Part 5: derived includes wd and exec_log.
        "wd": {"step_states": [], "active_toolpack_version": None}, "exec_log": []}
    traj = b["record"]["trajectory"]
    assert len(traj) == 6
    assert traj[3]["content"] == "more please"
    assert traj[4]["content"] == "next"
    assert traj[5]["content"] == "ok"
    t = server.get(f"/trajectories/{rid}/totals").json
    assert [row["cumulative_output_tokens"] for row in t["running_totals"]] == [0, 0, 20, 20, 40, 40]
    assert [row["role"] for row in t["running_totals"]][-2:] == ["assistant", "environment"]


def test_append_non_assistant_only_keeps_finals(server):
    c = create_ip(server)
    r = append(server, c["id"], [null_step("user", "hello")], 1)
    assert r.status == 200
    assert r.json["appended"] == 1
    assert r.json["steps"] == 4
    assert r.json["final_output_tokens"] == 20
    assert r.json["final_cost"] == 0.0025


def test_append_equal_running_totals_allowed(server):
    c = create_ip(server)
    r = append(server, c["id"], [asst("same", 0, 20, 0.0025)], 1)
    assert r.status == 200
    assert r.json["final_output_tokens"] == 20


def test_append_running_total_violation_output_tokens(server):
    c = create_ip(server)
    rid = c["id"]
    r = append(server, rid, [asst("oops", 1, 19, 0.0040)], 1)
    err = assert_err(r, 422, "VALIDATION_FAILED")
    assert err["field_path"] == "steps[0].output_tokens"
    assert err["message"] == ("assistant.output_tokens must be cumulative and "
                              "non-decreasing across assistant steps")
    st, rev, b = status_rev(server, rid)
    assert rev == 1
    assert b["derived"]["steps"] == 3


def test_append_running_total_violation_cost(server):
    c = create_ip(server)
    r = append(server, c["id"], [asst("oops", 1, 30, 0.001)], 1)
    err = assert_err(r, 422, "VALIDATION_FAILED")
    assert err["field_path"] == "steps[0].cost"


def test_append_violation_within_batch_has_index(server):
    c = create_ip(server)
    rid = c["id"]
    r = append(server, rid, [
        null_step("user", "u"),
        asst("a", 1, 50, 0.01),
        null_step("environment", "e"),
        asst("b", 1, 40, 0.02),
    ], 1)
    err = assert_err(r, 422, "VALIDATION_FAILED")
    assert err["field_path"] == "steps[3].output_tokens"
    # Atomic: nothing appended.
    st, rev, b = status_rev(server, rid)
    assert rev == 1
    assert b["derived"]["steps"] == 3


def test_append_continues_from_previous_append(server):
    c = create_ip(server)
    rid = c["id"]
    assert append(server, rid, [asst("a", 1, 50, 0.01)], 1).status == 200
    r = append(server, rid, [asst("b", 1, 45, 0.02)], 2)
    err = assert_err(r, 422, "VALIDATION_FAILED")
    assert err["field_path"] == "steps[0].output_tokens"


@pytest.mark.parametrize("step,path", [
    ({"role": "robot", "content": "x", "input_tokens": None, "output_tokens": None,
      "cost": None}, "steps[0].role"),
    ({"role": "user", "content": "", "input_tokens": None, "output_tokens": None,
      "cost": None}, "steps[0].content"),
    ({"role": "user", "content": "x", "input_tokens": 3, "output_tokens": None,
      "cost": None}, "steps[0].input_tokens"),
    ({"role": "assistant", "content": "x", "input_tokens": -1, "output_tokens": 30,
      "cost": 0.01}, "steps[0].input_tokens"),
    ({"role": "assistant", "content": "x", "input_tokens": 1, "output_tokens": 30,
      "cost": None}, "steps[0].cost"),
])
def test_append_step_schema_violations(server, step, path):
    c = create_ip(server)
    r = append(server, c["id"], [step], 1)
    err = assert_err(r, 422, "VALIDATION_FAILED")
    assert err["field_path"] == path


def test_append_schema_violation_second_step_index(server):
    c = create_ip(server)
    r = append(server, c["id"], [null_step("user", "ok"),
                                 {"role": "system", "content": "x", "input_tokens": None,
                                  "output_tokens": None, "cost": 0.5}], 1)
    err = assert_err(r, 422, "VALIDATION_FAILED")
    assert err["field_path"] == "steps[1].cost"


@pytest.mark.parametrize("body", [
    {"steps": []},
    {"steps": [null_step("user", "x")] * 101},
    {},
    {"steps": "nope"},
])
def test_append_bad_steps_array(server, body):
    c = create_ip(server)
    r = server.post(f"/trajectories/{c['id']}/steps", body, headers=im(1))
    assert_err(r, 422, "VALIDATION_FAILED")
    assert status_rev(server, c["id"])[1] == 1


def test_append_100_steps_allowed(server):
    c = create_ip(server)
    r = append(server, c["id"], [null_step("user", f"m{i}") for i in range(100)], 1)
    assert r.status == 200, (r.status, r.raw)
    assert r.json["appended"] == 100
    assert r.json["steps"] == 103


def test_append_missing_if_match_is_rev_conflict(server):
    c = create_ip(server)
    r = server.post(f"/trajectories/{c['id']}/steps", {"steps": [null_step("user", "x")]})
    err = assert_err(r, 409, "REV_CONFLICT")
    assert err["message"] == REV_MSG
    assert err["field_path"] is None
    assert status_rev(server, c["id"])[1] == 1


def test_append_stale_if_match_is_rev_conflict(server):
    c = create_ip(server)
    rid = c["id"]
    assert append(server, rid, [null_step("user", "x")], 1).status == 200
    r = append(server, rid, [null_step("user", "y")], 1)
    err = assert_err(r, 409, "REV_CONFLICT")
    assert err["message"] == REV_MSG
    assert err["field_path"] is None
    st, rev, b = status_rev(server, rid)
    assert rev == 2
    assert b["derived"]["steps"] == 4


def test_append_future_rev_is_conflict(server):
    c = create_ip(server)
    r = append(server, c["id"], [null_step("user", "x")], 2)
    assert_err(r, 409, "REV_CONFLICT")


def test_append_unknown_id_404(server):
    r = append(server, MISSING_ID, [null_step("user", "x")], 1)
    assert_err(r, 404, "NOT_FOUND")


def test_append_to_finalized_default_record(server):
    c = server.create(make_doc())
    r = append(server, c["id"], [null_step("user", "x")], 1)
    err = assert_err(r, 409, "ALREADY_FINALIZED")
    assert err["message"] == "trajectory is finalized and cannot be mutated"
    assert err["field_path"] is None
    st, rev, b = status_rev(server, c["id"])
    assert st == "finalized"
    assert rev == 1
    assert b["derived"]["steps"] == 5


def test_append_wrong_content_type_415(server):
    c = create_ip(server)
    r = server.post(f"/trajectories/{c['id']}/steps", b'{"steps": []}',
                    headers={**im(1), "Content-Type": "text/plain"})
    assert_err(r, 415, "UNSUPPORTED_MEDIA_TYPE")


def test_append_payload_too_large_413(server):
    c = create_ip(server)
    big = b'{"steps": [{"role": "user", "content": "' + b"a" * (5 * 1024 * 1024 + 10) + b'"}]}'
    r = server.post(f"/trajectories/{c['id']}/steps", big,
                    headers={**im(1), "Content-Type": "application/json"})
    assert_err(r, 413, "PAYLOAD_TOO_LARGE")


# ---------------------------------------------------------------- finalize

def test_full_flow_example(server):
    c = create_ip(server)
    rid = c["id"]
    r = append(server, rid, [asst("Continuing...", 7, 35, 0.0048),
                             null_step("environment", "grader: partial")], 1)
    assert r.json["rev"] == 2
    r = server.post(f"/trajectories/{rid}/finalize",
                    {"metrics": {"pass": True, "score": 0.92}}, headers=im(2))
    assert r.status == 200, (r.status, r.raw)
    b = r.json
    assert b["id"] == rid
    assert b["status"] == "finalized"
    assert b["rev"] == 3
    assert b["steps"] == 5
    assert b["final_output_tokens"] == 35
    assert b["final_cost"] == 0.0048
    assert b["metrics"] == {"pass": True, "score": 0.92}
    assert b["metrics"]["pass"] is True
    assert TS_Z.match(b["finalized_at"])
    st, rev, g = status_rev(server, rid)
    assert st == "finalized"
    assert rev == 3
    assert g["record"]["metrics"] == {"pass": True, "score": 0.92}

    r = append(server, rid, [null_step("user", "Are we done?")], 3)
    err = assert_err(r, 409, "ALREADY_FINALIZED")
    assert err["message"] == "trajectory is finalized and cannot be mutated"
    assert status_rev(server, rid)[1] == 3


def test_finalize_without_metrics_keeps_existing(server):
    c = create_ip(server, metrics={"a": 1})
    rid = c["id"]
    assert append(server, rid, [null_step("environment", "done")], 1).status == 200
    r = server.post(f"/trajectories/{rid}/finalize", {}, headers=im(2))
    assert r.status == 200, (r.status, r.raw)
    assert r.json["metrics"] == {"a": 1}
    assert r.json["rev"] == 3


def test_finalize_without_body(server):
    c = create_ip(server, metrics={"a": 1})
    rid = c["id"]
    assert append(server, rid, [null_step("environment", "done")], 1).status == 200
    r = server.request("POST", f"/trajectories/{rid}/finalize", headers=im(2))
    assert r.status == 200, (r.status, r.raw)
    assert r.json["status"] == "finalized"
    assert r.json["metrics"] == {"a": 1}


def test_finalize_metrics_replaces_entirely(server):
    c = create_ip(server, metrics={"a": 1, "b": "x"})
    rid = c["id"]
    assert append(server, rid, [null_step("environment", "done")], 1).status == 200
    r = server.post(f"/trajectories/{rid}/finalize", {"metrics": {"c": False}}, headers=im(2))
    assert r.status == 200
    assert r.json["metrics"] == {"c": False}
    assert server.get(f"/trajectories/{rid}").json["record"]["metrics"] == {"c": False}


def test_finalize_rejects_assistant_only_at_end(server):
    # Lone assistant step; [.., user, assistant] is covered in
    # test_qa_cp2_round2.py (also rejected, per QA round 2).
    c = create_ip(server, trajectory=[asst("Thinking...", 12, 20, 0.0025)])
    rid = c["id"]
    r = server.post(f"/trajectories/{rid}/finalize", {}, headers=im(1))
    assert_err(r, 422, "VALIDATION_FAILED")
    st, rev, _ = status_rev(server, rid)
    assert st == "in_progress"
    assert rev == 1
    # After appending a trailing step it can be finalized.
    assert append(server, rid, [null_step("environment", "ok")], 1).status == 200
    r = server.post(f"/trajectories/{rid}/finalize", {}, headers=im(2))
    assert r.status == 200
    assert r.json["rev"] == 3


def test_finalize_without_assistant_steps_ok(server):
    c = create_ip(server, trajectory=[null_step("user", "hi")])
    r = server.post(f"/trajectories/{c['id']}/finalize", {}, headers=im(1))
    assert r.status == 200, (r.status, r.raw)
    assert r.json["final_output_tokens"] == 0
    assert r.json["final_cost"] == 0
    assert r.json["steps"] == 1


@pytest.mark.parametrize("metrics", [
    {"nested": {"a": 1}},
    {"arr": [1, 2]},
    {"n": None},
    {f"k{i}": i for i in range(51)},
    {"k" * 65: 1},
    "not-an-object",
])
def test_finalize_invalid_metrics(server, metrics):
    c = create_ip(server, trajectory=[null_step("user", "hi")])
    rid = c["id"]
    r = server.post(f"/trajectories/{rid}/finalize", {"metrics": metrics}, headers=im(1))
    assert_err(r, 422, "VALIDATION_FAILED")
    st, rev, _ = status_rev(server, rid)
    assert st == "in_progress"
    assert rev == 1


def test_finalize_50_metrics_ok(server):
    c = create_ip(server, trajectory=[null_step("user", "hi")])
    m = {f"k{i}": i for i in range(50)}
    r = server.post(f"/trajectories/{c['id']}/finalize", {"metrics": m}, headers=im(1))
    assert r.status == 200
    assert r.json["metrics"] == m


def test_finalize_missing_if_match(server):
    c = create_ip(server, trajectory=[null_step("user", "hi")])
    r = server.post(f"/trajectories/{c['id']}/finalize", {})
    err = assert_err(r, 409, "REV_CONFLICT")
    assert err["message"] == REV_MSG
    assert err["field_path"] is None
    assert status_rev(server, c["id"])[0] == "in_progress"


def test_finalize_stale_if_match(server):
    c = create_ip(server)
    rid = c["id"]
    assert append(server, rid, [null_step("environment", "x")], 1).status == 200
    r = server.post(f"/trajectories/{rid}/finalize", {}, headers=im(1))
    assert_err(r, 409, "REV_CONFLICT")
    st, rev, _ = status_rev(server, rid)
    assert st == "in_progress"
    assert rev == 2


def test_finalize_twice_already_finalized(server):
    c = create_ip(server, trajectory=[null_step("user", "hi")])
    rid = c["id"]
    assert server.post(f"/trajectories/{rid}/finalize", {}, headers=im(1)).status == 200
    r = server.post(f"/trajectories/{rid}/finalize", {}, headers=im(2))
    err = assert_err(r, 409, "ALREADY_FINALIZED")
    assert err["field_path"] is None
    assert status_rev(server, rid)[1] == 2


def test_finalize_default_finalized_record(server):
    c = server.create(make_doc())
    r = server.post(f"/trajectories/{c['id']}/finalize", {}, headers=im(1))
    assert_err(r, 409, "ALREADY_FINALIZED")


def test_finalize_unknown_id_404(server):
    r = server.post(f"/trajectories/{MISSING_ID}/finalize", {}, headers=im(1))
    assert_err(r, 404, "NOT_FOUND")


def test_finalize_non_json_body_415(server):
    c = create_ip(server, trajectory=[null_step("user", "hi")])
    r = server.post(f"/trajectories/{c['id']}/finalize", b"metrics=1",
                    headers={**im(1), "Content-Type": "text/plain"})
    assert_err(r, 415, "UNSUPPORTED_MEDIA_TYPE")
    assert status_rev(server, c["id"])[0] == "in_progress"


# ------------------------------------------------------------------ search

def test_search_items_include_status_and_rev(server):
    fin = server.create(make_doc(task="t-fin"))
    ip = create_ip(server, task="t-ip")
    assert append(server, ip["id"], [null_step("user", "x")], 1).status == 200
    items = {i["id"]: i for i in server.get("/trajectories").json["items"]}
    assert items[fin["id"]]["status"] == "finalized"
    assert items[fin["id"]]["rev"] == 1
    assert items[ip["id"]]["status"] == "in_progress"
    assert items[ip["id"]]["rev"] == 2
    assert items[ip["id"]]["steps"] == 4


def test_search_status_filter(server):
    fin = server.create(make_doc())
    ip1 = create_ip(server)
    ip2 = create_ip(server, trajectory=[null_step("user", "hi")])
    r = server.get("/trajectories", params={"status": "in_progress"})
    assert r.status == 200
    assert {i["id"] for i in r.json["items"]} == {ip1["id"], ip2["id"]}
    assert all(i["status"] == "in_progress" for i in r.json["items"])
    r = server.get("/trajectories", params={"status": "finalized"})
    assert {i["id"] for i in r.json["items"]} == {fin["id"]}
    # Finalizing moves it between filters.
    assert server.post(f"/trajectories/{ip2['id']}/finalize", {}, headers=im(1)).status == 200
    r = server.get("/trajectories", params={"status": "finalized"})
    assert {i["id"] for i in r.json["items"]} == {fin["id"], ip2["id"]}
    r = server.get("/trajectories", params={"status": "in_progress"})
    assert {i["id"] for i in r.json["items"]} == {ip1["id"]}


def test_search_reflects_appended_content(server):
    ip = create_ip(server)
    r = server.get("/trajectories", params={"q": "zebracorn"})
    assert r.json["items"] == []
    assert append(server, ip["id"], [null_step("user", "a ZebraCorn appears")], 1).status == 200
    r = server.get("/trajectories", params={"q": "zebracorn"})
    assert [i["id"] for i in r.json["items"]] == [ip["id"]]
