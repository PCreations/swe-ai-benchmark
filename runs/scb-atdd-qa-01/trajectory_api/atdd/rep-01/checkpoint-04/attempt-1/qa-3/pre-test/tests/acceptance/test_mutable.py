"""Checkpoint 2: in-progress trajectories, append, finalize, status filter."""
import json

import pytest

from helpers import TS_RE, assert_error, asst, clone, create, doc, qs, step

REV_CONFLICT_BODY = {
    "error": {
        "code": "REV_CONFLICT",
        "message": "rev mismatch; fetch latest trajectory and retry",
        "field_path": None,
    }
}


def ifm(rev):
    return {"If-Match": f'W/"{rev}"', "Content-Type": "application/json"}


def lookup(body, key):
    """status/rev on GET: accept top-level, then derived, then record."""
    if key in body:
        return body[key]
    for sect in ("derived", "record"):
        if isinstance(body.get(sect), dict) and key in body[sect]:
            return body[sect][key]
    raise AssertionError(f"{key} not found in GET response: {body}")


def get(client, tid):
    r = client.get(f"/trajectories/{tid}")
    assert r.status == 200, (r.status, r.json)
    return r.json


def state(client, tid):
    b = get(client, tid)
    return lookup(b, "status"), lookup(b, "rev")


def in_progress(task, trajectory=None, metrics=None):
    d = doc(task, metrics=metrics, trajectory=trajectory if trajectory is not None else [
        step("system", "sys"), step("user", "q"), asst(20, 0.0025, 12),
        step("environment", "env")])
    d["status"] = "in_progress"
    return d


def append(client, tid, steps, rev):
    return client.post(f"/trajectories/{tid}/steps", {"steps": steps}, headers=ifm(rev))


def finalize(client, tid, rev, body=None, headers=None):
    h = ifm(rev) if headers is None else headers
    if body is None:
        h = {k: v for k, v in h.items() if k != "Content-Type"}
    return client.post(f"/trajectories/{tid}/finalize", body, headers=h)


# ------------------------------------------------------------ create / read

def test_default_status_finalized_rev1(client):
    c = create(client, doc("mut_default"))
    assert state(client, c["id"]) == ("finalized", 1)


def test_create_in_progress(client):
    c = create(client, in_progress("mut_create_ip"))
    assert state(client, c["id"]) == ("in_progress", 1)


def test_create_explicit_finalized(client):
    d = doc("mut_create_fin")
    d["status"] = "finalized"
    c = create(client, d)
    assert state(client, c["id"]) == ("finalized", 1)


def test_create_invalid_status_rejected(client):
    d = doc("mut_bad_status")
    d["status"] = "done"
    r = client.post("/trajectories", d)
    assert r.status in (400, 422), (r.status, r.json)
    assert r.json["error"]["field_path"] == "status"
    assert client.get("/trajectories?" + qs(task="mut_bad_status")).json["items"] == []


def test_in_progress_create_allows_assistant_only_at_end(client):
    # cp3 QA round 2: a trajectory whose only assistant step is last is rejected
    # when finalized, but allowed in progress. Narrowed in cp3 QA round 3 to the
    # lone [assistant] trajectory ([user, assistant] must be accepted finalized).
    traj = [asst(5, 0.1)]
    c = create(client, in_progress("mut_ip_asst_end", trajectory=traj))
    assert state(client, c["id"]) == ("in_progress", 1)
    # still enforced for finalized (default) creation
    r = client.post("/trajectories", doc("mut_fin_asst_end", trajectory=traj))
    assert r.status in (400, 422)
    assert r.json["error"]["field_path"] == "trajectory"


# ------------------------------------------------------------ append

def test_append_success_example(client):
    c = create(client, in_progress("mut_append_ex"))
    tid = c["id"]
    new = [asst(35, 0.0048, 7, "Continuing..."), step("environment", "grader: partial")]
    r = append(client, tid, new, 1)
    assert r.status == 200, (r.status, r.json)
    assert r.content_type.replace(" ", "").lower() == "application/json;charset=utf-8"
    b = r.json
    assert TS_RE.match(b["updated_at"])
    assert b == {"id": tid, "status": "in_progress", "rev": 2, "appended": 2, "steps": 6,
                 "final_output_tokens": 35, "final_cost": 0.0048,
                 "updated_at": b["updated_at"]}
    g = get(client, tid)
    assert lookup(g, "status") == "in_progress" and lookup(g, "rev") == 2
    assert {k: g["derived"][k] for k in ("steps", "final_output_tokens", "final_cost")} == \
        {"steps": 6, "final_output_tokens": 35, "final_cost": 0.0048}
    assert g["record"]["trajectory"] == in_progress("x")["trajectory"] + new


def test_append_multiple_increments_rev(client):
    c = create(client, in_progress("mut_append_multi"))
    tid = c["id"]
    r = append(client, tid, [step("user", "more")], 1)
    assert r.status == 200 and r.json["rev"] == 2 and r.json["steps"] == 5
    assert r.json["final_output_tokens"] == 20 and r.json["final_cost"] == 0.0025
    r = append(client, tid, [asst(20, 0.0025, 0)], 2)  # equal totals allowed
    assert r.status == 200, r.json
    assert r.json["rev"] == 3 and r.json["appended"] == 1 and r.json["steps"] == 6
    r = append(client, tid, [step("environment", "e"), asst(40, 0.01)], 3)
    assert r.status == 200 and r.json["rev"] == 4 and r.json["steps"] == 8
    assert r.json["final_output_tokens"] == 40 and r.json["final_cost"] == 0.01
    assert state(client, tid) == ("in_progress", 4)


def test_append_reflected_in_totals_and_search(client):
    c = create(client, in_progress("mut_append_totals"))
    tid = c["id"]
    assert append(client, tid, [asst(30, 0.004, 1)], 1).status == 200
    t = client.get(f"/trajectories/{tid}/totals").json["running_totals"]
    assert len(t) == 5
    assert t[-1] == {"step_index": 4, "role": "assistant",
                     "cumulative_output_tokens": 30, "cumulative_cost": 0.004}
    items = client.get("/trajectories?" + qs(task="mut_append_totals")).json["items"]
    assert len(items) == 1
    it = items[0]
    assert it["steps"] == 5 and it["final_output_tokens"] == 30 and it["final_cost"] == 0.004
    assert it["status"] == "in_progress" and it["rev"] == 2


def test_append_to_trajectory_without_assistant(client):
    c = create(client, in_progress("mut_append_noasst", trajectory=[step("user", "hi")]))
    r = append(client, c["id"], [asst(3, 0.5)], 1)
    assert r.status == 200
    assert r.json["final_output_tokens"] == 3 and r.json["final_cost"] == 0.5


def test_append_running_total_violation_output_tokens(client):
    c = create(client, in_progress("mut_rt_out"))
    tid = c["id"]
    r = append(client, tid, [asst(35, 0.0048, 7)], 1)
    assert r.status == 200
    r = append(client, tid, [asst(30, 0.0040, 1, "oops")], 2)
    assert r.status == 422
    assert r.json == {"error": {
        "code": "VALIDATION_FAILED",
        "message": "assistant.output_tokens must be cumulative and non-decreasing across assistant steps",
        "field_path": "steps[0].output_tokens"}}
    assert state(client, tid) == ("in_progress", 2)
    assert get(client, tid)["derived"]["steps"] == 5


def test_append_running_total_violation_vs_existing(client):
    c = create(client, in_progress("mut_rt_existing"))
    r = append(client, c["id"], [step("user", "u"), asst(19, 0.01)], 1)
    assert_error(r, 422, "VALIDATION_FAILED", "steps[1].output_tokens")


def test_append_cost_violation_within_batch(client):
    c = create(client, in_progress("mut_rt_cost"))
    r = append(client, c["id"], [asst(25, 0.003), step("user", "u"), asst(26, 0.002)], 1)
    assert_error(r, 422, "VALIDATION_FAILED", "steps[2].cost")
    assert state(client, c["id"]) == ("in_progress", 1)
    assert get(client, c["id"])["derived"]["steps"] == 4


@pytest.mark.parametrize("bad, path", [
    (step("robot", "x"), "steps[1].role"),
    (step("user", ""), "steps[1].content"),
    (step("user", "x", ot=3), "steps[1].output_tokens"),
    ({"role": "assistant", "content": "x", "input_tokens": 1, "output_tokens": -1, "cost": 0.1},
     "steps[1].output_tokens"),
    ({"role": "assistant", "content": "x", "input_tokens": 1.5, "output_tokens": 30, "cost": 0.1},
     "steps[1].input_tokens"),
    ({"role": "assistant", "content": "x", "input_tokens": 1, "output_tokens": 30, "cost": None},
     "steps[1].cost"),
])
def test_append_step_schema_violation(client, bad, path):
    c = create(client, in_progress("mut_schema"))
    r = append(client, c["id"], [step("user", "ok"), bad], 1)
    assert_error(r, 422, "VALIDATION_FAILED", path)
    assert state(client, c["id"]) == ("in_progress", 1)


@pytest.mark.parametrize("body", [
    {"steps": []},
    {"steps": [step("user", "x")] * 101},
    {},
    {"steps": "nope"},
    [step("user", "x")],
])
def test_append_bad_envelope(client, body):
    c = create(client, in_progress("mut_envelope"))
    r = client.post(f"/trajectories/{c['id']}/steps", body, headers=ifm(1))
    assert_error(r, 422, "VALIDATION_FAILED")
    assert state(client, c["id"]) == ("in_progress", 1)


def test_append_100_steps_ok(client):
    c = create(client, in_progress("mut_append_100"))
    r = append(client, c["id"], [step("user", f"m{i}") for i in range(100)], 1)
    assert r.status == 200
    assert r.json["appended"] == 100 and r.json["steps"] == 104


def test_append_missing_if_match(client):
    c = create(client, in_progress("mut_noifm"))
    r = client.post(f"/trajectories/{c['id']}/steps", {"steps": [step("user", "x")]},
                    headers={"Content-Type": "application/json"})
    assert r.status == 409
    assert r.json == REV_CONFLICT_BODY
    assert state(client, c["id"]) == ("in_progress", 1)


@pytest.mark.parametrize("rev", [0, 2, 99])
def test_append_wrong_rev(client, rev):
    c = create(client, in_progress("mut_wrongrev"))
    r = append(client, c["id"], [step("user", "x")], rev)
    assert r.status == 409
    assert r.json == REV_CONFLICT_BODY
    assert state(client, c["id"]) == ("in_progress", 1)


def test_append_stale_rev_after_mutation(client):
    c = create(client, in_progress("mut_stale"))
    assert append(client, c["id"], [step("user", "x")], 1).status == 200
    r = append(client, c["id"], [step("user", "y")], 1)
    assert r.status == 409 and r.json == REV_CONFLICT_BODY
    assert state(client, c["id"]) == ("in_progress", 2)


def test_append_not_found(client):
    r = append(client, "00000000-0000-4000-8000-000000000000", [step("user", "x")], 1)
    assert_error(r, 404, "NOT_FOUND")


def test_append_to_finalized_default(client):
    c = create(client, doc("mut_append_fin"))
    r = append(client, c["id"], [step("user", "Are we done?")], 1)
    assert r.status == 409
    assert r.json == {"error": {"code": "ALREADY_FINALIZED",
                                "message": "trajectory is finalized and cannot be mutated",
                                "field_path": None}}
    assert state(client, c["id"]) == ("finalized", 1)


def test_append_unsupported_media_type(client):
    c = create(client, in_progress("mut_append_415"))
    r = client.post(f"/trajectories/{c['id']}/steps",
                    raw=json.dumps({"steps": [step("user", "x")]}).encode(),
                    headers={"If-Match": 'W/"1"', "Content-Type": "text/plain"})
    assert_error(r, 415, "UNSUPPORTED_MEDIA_TYPE")
    assert state(client, c["id"]) == ("in_progress", 1)


def test_append_payload_too_large(client):
    c = create(client, in_progress("mut_append_413"))
    big = {"steps": [step("user", "a" * (5 * 1024 * 1024 + 100))]}
    r = client.post(f"/trajectories/{c['id']}/steps", big, headers=ifm(1))
    assert_error(r, 413, "PAYLOAD_TOO_LARGE")
    assert state(client, c["id"]) == ("in_progress", 1)


# ------------------------------------------------------------ finalize

def test_finalize_with_metrics_example(client):
    c = create(client, in_progress("mut_fin_ex", metrics={"old": 1}))
    tid = c["id"]
    assert append(client, tid, [asst(35, 0.0048, 7), step("environment", "partial")], 1).status == 200
    r = finalize(client, tid, 2, {"metrics": {"pass": True, "score": 0.92}})
    assert r.status == 200, (r.status, r.json)
    assert r.content_type.replace(" ", "").lower() == "application/json;charset=utf-8"
    b = r.json
    assert TS_RE.match(b["finalized_at"])
    assert b == {"id": tid, "status": "finalized", "rev": 3, "steps": 6,
                 "final_output_tokens": 35, "final_cost": 0.0048,
                 "metrics": {"pass": True, "score": 0.92},
                 "finalized_at": b["finalized_at"]}
    g = get(client, tid)
    assert lookup(g, "status") == "finalized" and lookup(g, "rev") == 3
    assert g["record"]["metrics"] == {"pass": True, "score": 0.92}


def test_finalize_without_body_keeps_metrics(client):
    c = create(client, in_progress("mut_fin_nobody", metrics={"keep": "me"}))
    r = finalize(client, c["id"], 1)
    assert r.status == 200, (r.status, r.json)
    assert r.json["status"] == "finalized" and r.json["rev"] == 2
    assert r.json["metrics"] == {"keep": "me"}
    assert r.json["steps"] == 4 and r.json["final_output_tokens"] == 20
    assert state(client, c["id"]) == ("finalized", 2)


def test_finalize_empty_object_keeps_metrics(client):
    c = create(client, in_progress("mut_fin_empty", metrics={"keep": 2}))
    r = finalize(client, c["id"], 1, {})
    assert r.status == 200, (r.status, r.json)
    assert r.json["metrics"] == {"keep": 2}


def test_finalize_metrics_replaced_entirely(client):
    c = create(client, in_progress("mut_fin_replace", metrics={"a": 1, "b": 2}))
    r = finalize(client, c["id"], 1, {"metrics": {}})
    assert r.status == 200
    assert r.json["metrics"] == {}
    assert get(client, c["id"])["record"]["metrics"] == {}


@pytest.mark.parametrize("metrics", [
    {"nested": {"a": 1}},
    {"lst": [1]},
    {"n": None},
    {f"k{i}": i for i in range(51)},
    "notanobject",
])
def test_finalize_invalid_metrics(client, metrics):
    c = create(client, in_progress("mut_fin_badmetrics", metrics={"x": 1}))
    r = finalize(client, c["id"], 1, {"metrics": metrics})
    assert_error(r, 422, "VALIDATION_FAILED")
    assert state(client, c["id"]) == ("in_progress", 1)
    assert get(client, c["id"])["record"]["metrics"] == {"x": 1}


def test_finalize_metrics_50_entries_ok(client):
    c = create(client, in_progress("mut_fin_50"))
    m = {f"k{i}": i for i in range(50)}
    r = finalize(client, c["id"], 1, {"metrics": m})
    assert r.status == 200 and r.json["metrics"] == m


def test_finalize_requires_assistant_before_end(client):
    # Narrowed in cp3 QA round 3: [user, assistant] must finalize fine
    # (finalize_metrics_exactly_50_entries); only a lone [assistant] is rejected.
    traj = [asst(5, 0.1)]  # see test_qa_cp2_round2.py
    c = create(client, in_progress("mut_fin_asst_end", trajectory=traj))
    tid = c["id"]
    r = finalize(client, tid, 1)
    assert_error(r, 422, "VALIDATION_FAILED")
    assert state(client, tid) == ("in_progress", 1)
    # cp4 QA round 2: a trajectory opening with an assistant step stays invalid
    # once later steps are appended.
    assert append(client, tid, [step("environment", "graded")], 1).status == 200
    assert_error(finalize(client, tid, 2), 422, "VALIDATION_FAILED")
    assert state(client, tid) == ("in_progress", 2)


def test_finalize_no_assistant_rejected(client):
    # Corrected in cp3 QA round 2 (finalize_with_empty_metrics): finalizing a
    # trajectory without any assistant step succeeds (name kept for history).
    c = create(client, in_progress("mut_fin_noasst", trajectory=[step("user", "hi")]))
    r = finalize(client, c["id"], 1)
    assert r.status == 200, (r.status, r.json)
    assert state(client, c["id"]) == ("finalized", 2)


def test_finalize_twice(client):
    c = create(client, in_progress("mut_fin_twice"))
    assert finalize(client, c["id"], 1).status == 200
    r = finalize(client, c["id"], 2)
    assert_error(r, 409, "ALREADY_FINALIZED", None)
    assert state(client, c["id"]) == ("finalized", 2)
    r = append(client, c["id"], [step("user", "Are we done?")], 2)
    assert r.status == 409
    assert r.json == {"error": {"code": "ALREADY_FINALIZED",
                                "message": "trajectory is finalized and cannot be mutated",
                                "field_path": None}}


def test_finalize_default_created(client):
    c = create(client, doc("mut_fin_default"))
    r = finalize(client, c["id"], 1, {"metrics": {"a": 1}})
    assert_error(r, 409, "ALREADY_FINALIZED", None)
    assert state(client, c["id"]) == ("finalized", 1)


def test_finalize_missing_if_match(client):
    c = create(client, in_progress("mut_fin_noifm"))
    r = client.post(f"/trajectories/{c['id']}/finalize", {"metrics": {"a": 1}},
                    headers={"Content-Type": "application/json"})
    assert r.status == 409 and r.json == REV_CONFLICT_BODY
    assert state(client, c["id"]) == ("in_progress", 1)


def test_finalize_wrong_rev(client):
    c = create(client, in_progress("mut_fin_wrongrev"))
    r = finalize(client, c["id"], 7, {"metrics": {"a": 1}})
    assert r.status == 409 and r.json == REV_CONFLICT_BODY
    assert state(client, c["id"]) == ("in_progress", 1)


def test_finalize_not_found(client):
    r = finalize(client, "00000000-0000-4000-8000-000000000000", 1, {})
    assert_error(r, 404, "NOT_FOUND")


def test_finalize_body_not_json_media_type(client):
    c = create(client, in_progress("mut_fin_415"))
    r = client.post(f"/trajectories/{c['id']}/finalize",
                    raw=json.dumps({"metrics": {"a": 1}}).encode(),
                    headers={"If-Match": 'W/"1"', "Content-Type": "text/plain"})
    assert_error(r, 415, "UNSUPPORTED_MEDIA_TYPE")
    assert state(client, c["id"]) == ("in_progress", 1)


# ------------------------------------------------------------ search status filter

def test_search_status_filter(client):
    t = "mut_search_status"
    fin = create(client, doc(t))
    ip = create(client, in_progress(t))
    ip2 = create(client, in_progress(t))
    assert finalize(client, ip2["id"], 1).status == 200

    def items(**kw):
        r = client.get("/trajectories?" + qs(task=t, **kw))
        assert r.status == 200, r.json
        return {i["id"]: (i["status"], i["rev"]) for i in r.json["items"]}

    assert items() == {fin["id"]: ("finalized", 1), ip["id"]: ("in_progress", 1),
                       ip2["id"]: ("finalized", 2)}
    assert items(status="in_progress") == {ip["id"]: ("in_progress", 1)}
    assert items(status="finalized") == {fin["id"]: ("finalized", 1),
                                         ip2["id"]: ("finalized", 2)}

