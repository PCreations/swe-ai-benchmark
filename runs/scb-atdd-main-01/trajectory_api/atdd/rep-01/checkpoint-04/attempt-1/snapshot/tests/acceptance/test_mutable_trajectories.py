import urllib.parse

import pytest

from conftest import make_doc, step
from test_create_and_get import TS_Z, assert_error, assert_json

MISSING_ID = "2f6d1f7c-7a71-4d8e-a2ae-2b7a5b3d6c44"


def im(rev):
    return {"If-Match": 'W/"%d"' % rev}


def status_rev(body):
    """Locate status/rev in a GET /trajectories/{id} body (top-level preferred)."""
    for container in (body, body.get("record") or {}, body.get("derived") or {}):
        if "status" in container and "rev" in container:
            return container["status"], container["rev"]
    raise AssertionError("status/rev not found in %r" % (body,))


def initial_steps():
    # 5 steps; last assistant cumulative totals 28 / 0.0039
    return [
        step("system", "You are helpful."),
        step("user", "What is 2+2?"),
        step("assistant", "Thinking... Answer: 4", 12, 20, 0.0025),
        step("environment", "graded: correct"),
        step("assistant", "Final answer: 4", 3, 28, 0.0039),
    ]


def create_in_progress(client, trajectory=None, **kw):
    doc = make_doc(status="in_progress", trajectory=trajectory or initial_steps(), **kw)
    r = client.post("/trajectories", doc)
    assert r.status == 201, r.body
    return r.json()["id"]


def append(client, tid, steps, rev):
    return client.post("/trajectories/%s/steps" % tid, {"steps": steps}, headers=im(rev))


def finalize(client, tid, rev, body=None, headers=None):
    hdrs = dict(im(rev))
    hdrs.update(headers or {})
    return client.post("/trajectories/%s/finalize" % tid, body, headers=hdrs)


def get(client, tid):
    r = client.get("/trajectories/" + tid)
    assert r.status == 200, r.body
    return r.json()


# ---------- status / rev on create & read ----------

def test_default_status_finalized_rev_1(client):
    r = client.post("/trajectories", make_doc())
    assert r.status == 201, r.body
    b = get(client, r.json()["id"])
    assert status_rev(b) == ("finalized", 1)


def test_create_in_progress_status(client):
    tid = create_in_progress(client)
    b = get(client, tid)
    assert status_rev(b) == ("in_progress", 1)
    assert b["derived"]["steps"] == 5


# ---------- append ----------

def test_append_success_example(client):
    tid = create_in_progress(client)
    r = append(client, tid, [
        step("assistant", "Continuing...", 7, 35, 0.0048),
        step("environment", "grader: partial"),
    ], 1)
    assert r.status == 200, r.body
    assert_json(r)
    b = r.json()
    assert b["id"] == tid
    assert b["status"] == "in_progress"
    assert b["rev"] == 2
    assert b["appended"] == 2
    assert b["steps"] == 7
    assert b["final_output_tokens"] == 35
    assert b["final_cost"] == 0.0048
    assert TS_Z.match(b["updated_at"])


def test_append_reflected_in_get(client):
    tid = create_in_progress(client)
    r = append(client, tid, [step("assistant", "Continuing...", 7, 35, 0.0048),
                             step("environment", "grader: partial")], 1)
    assert r.status == 200, r.body
    b = get(client, tid)
    assert status_rev(b) == ("in_progress", 2)
    assert b["derived"]["steps"] == 7
    assert b["derived"]["final_output_tokens"] == 35
    assert b["derived"]["final_cost"] == 0.0048


def test_append_reflected_in_totals(client):
    tid = create_in_progress(client)
    r = append(client, tid, [step("environment", "env"),
                             step("assistant", "more", 1, 40, 0.005)], 1)
    assert r.status == 200, r.body
    t = client.get("/trajectories/%s/totals" % tid)
    assert t.status == 200
    rt = t.json()["running_totals"]
    assert len(rt) == 7
    assert rt[5] == {"step_index": 5, "role": "environment",
                     "cumulative_output_tokens": 28, "cumulative_cost": 0.0039}
    assert rt[6] == {"step_index": 6, "role": "assistant",
                     "cumulative_output_tokens": 40, "cumulative_cost": 0.005}


def test_append_multiple_times_rev_increments(client):
    tid = create_in_progress(client)
    r1 = append(client, tid, [step("user", "go on")], 1)
    assert r1.status == 200, r1.body
    assert r1.json()["rev"] == 2
    r2 = append(client, tid, [step("assistant", "ok", 1, 30, 0.004)], 2)
    assert r2.status == 200, r2.body
    assert r2.json()["rev"] == 3
    assert r2.json()["steps"] == 7
    assert r2.json()["appended"] == 1
    assert r2.json()["final_output_tokens"] == 30


def test_append_non_assistant_only_keeps_totals(client):
    tid = create_in_progress(client)
    r = append(client, tid, [step("user", "hello")], 1)
    assert r.status == 200, r.body
    assert r.json()["final_output_tokens"] == 28
    assert r.json()["final_cost"] == 0.0039


def test_append_to_trajectory_without_assistant(client):
    tid = create_in_progress(client, trajectory=[step("user", "hi")])
    r = append(client, tid, [step("assistant", "a", 1, 5, 0.1)], 1)
    assert r.status == 200, r.body
    assert r.json()["final_output_tokens"] == 5
    assert r.json()["final_cost"] == 0.1


def test_append_equal_totals_allowed(client):
    tid = create_in_progress(client)
    r = append(client, tid, [step("assistant", "same", 0, 28, 0.0039)], 1)
    assert r.status == 200, r.body


def test_append_running_total_tokens_violation(client):
    tid = create_in_progress(client)
    r = append(client, tid, [step("assistant", "oops", 1, 27, 0.004)], 1)
    assert_error(r, 422, "VALIDATION_FAILED", "steps[0].output_tokens")


def test_append_running_total_cost_violation(client):
    tid = create_in_progress(client)
    r = append(client, tid, [step("assistant", "oops", 1, 30, 0.003)], 1)
    assert_error(r, 422, "VALIDATION_FAILED", "steps[0].cost")


def test_append_running_total_violation_within_batch(client):
    tid = create_in_progress(client)
    r = append(client, tid, [
        step("assistant", "a", 1, 40, 0.005),
        step("user", "u"),
        step("assistant", "b", 1, 39, 0.006),
    ], 1)
    assert_error(r, 422, "VALIDATION_FAILED", "steps[2].output_tokens")


@pytest.mark.parametrize("bad_step,path", [
    (step("assistant", "a", None, 30, 0.004), "steps[1].input_tokens"),
    (step("assistant", "a", 1, -1, 0.004), "steps[1].output_tokens"),
    (step("assistant", "a", 1, 30, None), "steps[1].cost"),
    (step("user", "u", 1, None, None), "steps[1].input_tokens"),
    (step("environment", "e", None, None, 0.1), "steps[1].cost"),
    (step("robot", "r"), "steps[1].role"),
    (step("user", ""), "steps[1].content"),
])
def test_append_invalid_step_fields(client, bad_step, path):
    tid = create_in_progress(client)
    r = append(client, tid, [step("user", "fine"), bad_step], 1)
    assert_error(r, 422, "VALIDATION_FAILED", path)


def test_append_step_not_object(client):
    tid = create_in_progress(client)
    r = append(client, tid, [step("user", "fine"), "nope"], 1)
    assert_error(r, 422, "VALIDATION_FAILED", "steps[1]")


@pytest.mark.parametrize("body", [
    {"steps": []},
    {"steps": [step("user", "u") for _ in range(101)]},
    {"steps": "not-a-list"},
    {},
])
def test_append_invalid_steps_array(client, body):
    tid = create_in_progress(client)
    r = client.post("/trajectories/%s/steps" % tid, body, headers=im(1))
    assert_error(r, 422, "VALIDATION_FAILED")


def test_append_100_steps_ok(client):
    tid = create_in_progress(client)
    r = append(client, tid, [step("user", "u") for _ in range(100)], 1)
    assert r.status == 200, r.body
    assert r.json()["appended"] == 100
    assert r.json()["steps"] == 105


def test_append_failure_is_atomic_and_keeps_rev(client):
    tid = create_in_progress(client)
    r = append(client, tid, [step("user", "ok"), step("assistant", "bad", 1, 1, 0.0)], 1)
    assert r.status == 422
    b = get(client, tid)
    assert status_rev(b) == ("in_progress", 1)
    assert b["derived"]["steps"] == 5
    # rev 1 still valid
    r = append(client, tid, [step("user", "ok")], 1)
    assert r.status == 200, r.body
    assert r.json()["rev"] == 2
    assert r.json()["steps"] == 6


def test_append_not_found(client):
    r = append(client, MISSING_ID, [step("user", "u")], 1)
    assert_error(r, 404, "NOT_FOUND")


def test_append_missing_if_match(client):
    tid = create_in_progress(client)
    r = client.post("/trajectories/%s/steps" % tid, {"steps": [step("user", "u")]})
    assert_error(r, 409, "REV_CONFLICT", None)
    assert r.json()["error"]["message"] == "rev mismatch; fetch latest trajectory and retry"


def test_append_stale_if_match(client):
    tid = create_in_progress(client)
    assert append(client, tid, [step("user", "u")], 1).status == 200
    r = append(client, tid, [step("user", "u2")], 1)
    assert_error(r, 409, "REV_CONFLICT", None)
    assert r.json()["error"]["message"] == "rev mismatch; fetch latest trajectory and retry"
    b = get(client, tid)
    assert status_rev(b) == ("in_progress", 2)
    assert b["derived"]["steps"] == 6


def test_append_future_if_match(client):
    tid = create_in_progress(client)
    r = append(client, tid, [step("user", "u")], 5)
    assert_error(r, 409, "REV_CONFLICT", None)


def test_append_to_finalized_part1_record(client):
    r = client.post("/trajectories", make_doc())
    tid = r.json()["id"]
    r = append(client, tid, [step("user", "Are we done?")], 1)
    assert_error(r, 409, "ALREADY_FINALIZED", None)
    assert r.json()["error"]["message"] == "trajectory is finalized and cannot be mutated"
    assert status_rev(get(client, tid)) == ("finalized", 1)


def test_append_unsupported_media_type(client):
    tid = create_in_progress(client)
    hdrs = dict(im(1))
    hdrs["Content-Type"] = "text/plain"
    r = client.post("/trajectories/%s/steps" % tid, raw=b'{"steps": []}', headers=hdrs)
    assert_error(r, 415, "UNSUPPORTED_MEDIA_TYPE")


def test_append_payload_too_large(client):
    tid = create_in_progress(client)
    big = b'{"steps": [{"role": "user", "content": "' + b"a" * (5 * 1024 * 1024 + 10) + b'"}]}'
    hdrs = dict(im(1))
    hdrs["Content-Type"] = "application/json"
    r = client.post("/trajectories/%s/steps" % tid, raw=big, headers=hdrs)
    assert_error(r, 413, "PAYLOAD_TOO_LARGE")


# ---------- finalize ----------

def test_finalize_with_metrics_example(client):
    tid = create_in_progress(client)
    r = append(client, tid, [step("assistant", "Continuing...", 7, 35, 0.0048),
                             step("environment", "grader: partial")], 1)
    assert r.status == 200, r.body
    r = finalize(client, tid, 2, {"metrics": {"pass": True, "score": 0.92}})
    assert r.status == 200, r.body
    assert_json(r)
    b = r.json()
    assert b["id"] == tid
    assert b["status"] == "finalized"
    assert b["rev"] == 3
    assert b["steps"] == 7
    assert b["final_output_tokens"] == 35
    assert b["final_cost"] == 0.0048
    assert b["metrics"] == {"pass": True, "score": 0.92}
    assert b["metrics"]["pass"] is True
    assert TS_Z.match(b["finalized_at"])
    g = get(client, tid)
    assert status_rev(g) == ("finalized", 3)
    assert g["record"]["metrics"] == {"pass": True, "score": 0.92}


def test_finalize_without_body_keeps_metrics(client):
    tid = create_in_progress(client, metrics={"a": 1})
    r = client.post("/trajectories/%s/finalize" % tid, headers=im(1))
    assert r.status == 200, r.body
    b = r.json()
    assert b["status"] == "finalized"
    assert b["rev"] == 2
    assert b["metrics"] == {"a": 1}


def test_finalize_empty_object_keeps_metrics(client):
    tid = create_in_progress(client, metrics={"a": 1})
    r = finalize(client, tid, 1, {})
    assert r.status == 200, r.body
    assert r.json()["metrics"] == {"a": 1}


def test_finalize_metrics_replaced_entirely(client):
    tid = create_in_progress(client, metrics={"a": 1, "b": "x"})
    r = finalize(client, tid, 1, {"metrics": {"c": False}})
    assert r.status == 200, r.body
    assert r.json()["metrics"] == {"c": False}


def test_finalize_shows_in_search(client):
    tid = create_in_progress(client)
    assert finalize(client, tid, 1).status == 200
    items = client.get("/trajectories").json()["items"]
    assert len(items) == 1
    assert items[0]["status"] == "finalized"
    assert items[0]["rev"] == 2


@pytest.mark.parametrize("metrics", [
    {"nested": {"x": 1}},
    {"arr": [1, 2]},
    {"n": None},
    {"k%d" % i: i for i in range(51)},
    {"k" * 65: 1},
    "not-an-object",
])
def test_finalize_invalid_metrics(client, metrics):
    tid = create_in_progress(client, metrics={"a": 1})
    r = finalize(client, tid, 1, {"metrics": metrics})
    assert_error(r, 422, "VALIDATION_FAILED")
    b = get(client, tid)
    assert status_rev(b) == ("in_progress", 1)
    assert b["record"]["metrics"] == {"a": 1}


def test_finalize_assistant_only_at_end_rejected(client):
    tid = create_in_progress(client, trajectory=[step("user", "q"), step("assistant", "a", 1, 5, 0.1)])
    r = finalize(client, tid, 1)
    assert_error(r, 422, "VALIDATION_FAILED")
    assert status_rev(get(client, tid)) == ("in_progress", 1)
    # appending a trailing step makes it finalizable
    r = append(client, tid, [step("environment", "graded")], 1)
    assert r.status == 200, r.body
    r = finalize(client, tid, 2)
    assert r.status == 200, r.body
    assert r.json()["rev"] == 3


def test_create_in_progress_assistant_at_end_allowed(client):
    doc = make_doc(status="in_progress", trajectory=[step("user", "q"), step("assistant", "a", 1, 5, 0.1)])
    r = client.post("/trajectories", doc)
    assert r.status == 201, r.body


def test_append_assistant_at_end_allowed(client):
    tid = create_in_progress(client)
    r = append(client, tid, [step("assistant", "last", 1, 50, 0.01)], 1)
    assert r.status == 200, r.body


def test_finalize_twice(client):
    tid = create_in_progress(client)
    assert finalize(client, tid, 1).status == 200
    r = finalize(client, tid, 2)
    assert_error(r, 409, "ALREADY_FINALIZED", None)
    assert status_rev(get(client, tid)) == ("finalized", 2)


def test_finalize_part1_record(client):
    tid = client.post("/trajectories", make_doc()).json()["id"]
    r = finalize(client, tid, 1)
    assert_error(r, 409, "ALREADY_FINALIZED", None)


def test_append_after_finalize(client):
    tid = create_in_progress(client)
    assert finalize(client, tid, 1).status == 200
    r = append(client, tid, [step("user", "Are we done?")], 2)
    assert_error(r, 409, "ALREADY_FINALIZED", None)
    assert r.json()["error"]["message"] == "trajectory is finalized and cannot be mutated"
    assert get(client, tid)["derived"]["steps"] == 5


def test_finalize_not_found(client):
    r = finalize(client, MISSING_ID, 1)
    assert_error(r, 404, "NOT_FOUND")


def test_finalize_missing_if_match(client):
    tid = create_in_progress(client)
    r = client.post("/trajectories/%s/finalize" % tid, {})
    assert_error(r, 409, "REV_CONFLICT", None)
    assert r.json()["error"]["message"] == "rev mismatch; fetch latest trajectory and retry"
    assert status_rev(get(client, tid)) == ("in_progress", 1)


def test_finalize_stale_if_match(client):
    tid = create_in_progress(client)
    assert append(client, tid, [step("user", "u")], 1).status == 200
    r = finalize(client, tid, 1)
    assert_error(r, 409, "REV_CONFLICT", None)
    assert status_rev(get(client, tid)) == ("in_progress", 2)


def test_finalize_unsupported_media_type(client):
    tid = create_in_progress(client)
    hdrs = dict(im(1))
    hdrs["Content-Type"] = "text/plain"
    r = client.post("/trajectories/%s/finalize" % tid, raw=b"metrics", headers=hdrs)
    assert_error(r, 415, "UNSUPPORTED_MEDIA_TYPE")
    assert status_rev(get(client, tid)) == ("in_progress", 1)


# ---------- search status filter ----------

def test_search_status_filter(client):
    fin = client.post("/trajectories", make_doc()).json()["id"]
    ip = create_in_progress(client)
    r = client.get("/trajectories?" + urllib.parse.urlencode({"status": "in_progress"}))
    assert r.status == 200, r.body
    items = r.json()["items"]
    assert [i["id"] for i in items] == [ip]
    assert items[0]["status"] == "in_progress"
    assert items[0]["rev"] == 1
    r = client.get("/trajectories?status=finalized")
    items = r.json()["items"]
    assert [i["id"] for i in items] == [fin]
    assert items[0]["status"] == "finalized"
    assert items[0]["rev"] == 1
    r = client.get("/trajectories")
    assert sorted(i["id"] for i in r.json()["items"]) == sorted([fin, ip])


def test_search_items_reflect_appends(client):
    ip = create_in_progress(client)
    assert append(client, ip, [step("assistant", "more", 1, 40, 0.005)], 1).status == 200
    items = client.get("/trajectories?status=in_progress").json()["items"]
    assert len(items) == 1
    assert items[0]["rev"] == 2
    assert items[0]["steps"] == 6
    assert items[0]["final_output_tokens"] == 40
    assert items[0]["final_cost"] == 0.005
