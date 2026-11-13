"""Acceptance tests for in-progress (mutable) trajectories: append, finalize, status filter."""
import json
import urllib.parse

import pytest

from traj_helpers import UUID4_RE, ZTS_RE, asst, assert_error, example_doc, simple_doc, step

UNKNOWN_ID = "2f6d1f7c-7a71-4d8e-a2ae-2b7a5b3d6c44"


def im(rev):
    return {"If-Match": 'W/"%d"' % rev}


def create(server, doc):
    r = server.post("/trajectories", doc)
    assert r.status == 201, r.raw
    return r.json


def create_in_progress(server, task, trajectory=None, metrics=None):
    doc = simple_doc(task, trajectory=trajectory, metrics=metrics)
    doc["status"] = "in_progress"
    return create(server, doc)


def get_state(server, id_):
    """Return (status, rev, full GET json). status/rev may be top-level or in record."""
    r = server.get("/trajectories/" + id_)
    assert r.status == 200, r.raw
    j = r.json
    status = j.get("status", j.get("record", {}).get("status"))
    rev = j.get("rev", j.get("record", {}).get("rev"))
    return status, rev, j


def append(server, id_, rev, steps):
    return server.post("/trajectories/%s/steps" % id_, {"steps": steps}, headers=im(rev))


def finalize(server, id_, rev, body=None):
    return server.post("/trajectories/%s/finalize" % id_, body, headers=im(rev))


def search(server, **params):
    r = server.get("/trajectories?" + urllib.parse.urlencode(params))
    assert r.status == 200, r.raw
    return r.json


BASE_TRAJ = [
    step("system", "sys"),
    step("user", "question"),
    asst("first", 12, 20, 0.0025),
]


# ---------------------------------------------------------------- create / read

def test_default_create_is_finalized_rev_1(server):
    c = create(server, example_doc(task="mut_default_status"))
    status, rev, _ = get_state(server, c["id"])
    assert status == "finalized"
    assert rev == 1


def test_create_in_progress_status_and_rev(server):
    c = create_in_progress(server, "mut_create_ip", trajectory=list(BASE_TRAJ))
    status, rev, j = get_state(server, c["id"])
    assert status == "in_progress"
    assert rev == 1
    assert {k: w for k, w in j["derived"].items() if k in ("steps", "final_output_tokens", "final_cost")} == {"steps": 3, "final_output_tokens": 20, "final_cost": 0.0025}


def test_create_explicit_finalized(server):
    doc = simple_doc("mut_explicit_final")
    doc["status"] = "finalized"
    c = create(server, doc)
    status, rev, _ = get_state(server, c["id"])
    assert (status, rev) == ("finalized", 1)


def test_create_in_progress_ending_with_assistant_ok(server):
    r = server.post("/trajectories", dict(simple_doc("mut_ip_end_asst",
                                                     trajectory=[step("user", "q"), asst("a", 1, 2, 0.1)]),
                                          status="in_progress"))
    assert r.status == 201, r.raw


def test_create_invalid_status_rejected(server):
    doc = simple_doc("mut_bad_status")
    doc["status"] = "bogus"
    r = server.post("/trajectories", doc)
    assert r.status == 400, r.raw


# ---------------------------------------------------------------- append

def test_append_success_example(server):
    c = create_in_progress(server, "mut_append_ok", trajectory=list(BASE_TRAJ))
    r = append(server, c["id"], 1, [
        asst("Continuing...", 7, 35, 0.0048),
        step("environment", "grader: partial"),
    ])
    assert r.status == 200, r.raw
    assert r.content_type.lower().startswith("application/json")
    b = r.json
    assert b["id"] == c["id"]
    assert UUID4_RE.match(b["id"])
    assert b["status"] == "in_progress"
    assert b["rev"] == 2
    assert b["appended"] == 2
    assert b["steps"] == 5
    assert b["final_output_tokens"] == 35
    assert b["final_cost"] == 0.0048
    assert ZTS_RE.match(b["updated_at"]), b["updated_at"]


def test_append_reflected_in_get_and_totals(server):
    c = create_in_progress(server, "mut_append_get", trajectory=list(BASE_TRAJ))
    new_steps = [asst("more", 7, 35, 0.0048), step("environment", "env says")]
    assert append(server, c["id"], 1, new_steps).status == 200
    status, rev, j = get_state(server, c["id"])
    assert status == "in_progress"
    assert rev == 2
    assert {k: w for k, w in j["derived"].items() if k in ("steps", "final_output_tokens", "final_cost")} == {"steps": 5, "final_output_tokens": 35, "final_cost": 0.0048}
    assert j["record"]["trajectory"] == BASE_TRAJ + new_steps
    t = server.get("/trajectories/%s/totals" % c["id"])
    assert t.status == 200, t.raw
    assert [x["cumulative_output_tokens"] for x in t.json["running_totals"]] == [0, 0, 20, 35, 35]
    assert t.json["running_totals"][4] == {"step_index": 4, "role": "environment",
                                           "cumulative_output_tokens": 35,
                                           "cumulative_cost": 0.0048}


def test_multiple_appends_increment_rev(server):
    c = create_in_progress(server, "mut_multi", trajectory=[step("user", "q")])
    r1 = append(server, c["id"], 1, [asst("a", 1, 5, 0.1)])
    assert r1.status == 200 and r1.json["rev"] == 2, r1.raw
    r2 = append(server, c["id"], 2, [step("user", "again")])
    assert r2.status == 200 and r2.json["rev"] == 3, r2.raw
    assert r2.json["final_output_tokens"] == 5
    assert r2.json["final_cost"] == 0.1
    r3 = append(server, c["id"], 3, [asst("b", 2, 9, 0.3)])
    assert r3.status == 200, r3.raw
    assert r3.json["rev"] == 4
    assert r3.json["steps"] == 4
    assert r3.json["appended"] == 1
    assert r3.json["final_output_tokens"] == 9
    assert r3.json["final_cost"] == 0.3
    assert get_state(server, c["id"])[1] == 4


def test_append_non_assistant_only_keeps_zero_finals(server):
    c = create_in_progress(server, "mut_no_asst", trajectory=[step("user", "q")])
    r = append(server, c["id"], 1, [step("environment", "e"), step("user", "u")])
    assert r.status == 200, r.raw
    assert r.json["steps"] == 3
    assert r.json["final_output_tokens"] == 0
    assert r.json["final_cost"] == 0


def test_append_running_total_violation_example(server):
    c = create_in_progress(server, "mut_rt_viol",
                           trajectory=list(BASE_TRAJ) + [asst("x", 7, 35, 0.0048)])
    r = append(server, c["id"], 1, [asst("oops", 1, 30, 0.0040)])
    assert_error(r, 422, "VALIDATION_FAILED", "steps[0].output_tokens")


def test_append_running_total_violation_later_index(server):
    c = create_in_progress(server, "mut_rt_viol2", trajectory=list(BASE_TRAJ))
    r = append(server, c["id"], 1, [step("environment", "e"), asst("ok", 1, 25, 0.003),
                                    step("user", "u"), asst("bad", 1, 24, 0.004)])
    assert_error(r, 422, "VALIDATION_FAILED", "steps[3].output_tokens")


def test_append_cost_decrease_rejected(server):
    c = create_in_progress(server, "mut_cost_viol", trajectory=list(BASE_TRAJ))
    r = append(server, c["id"], 1, [step("user", "u"), asst("bad", 1, 25, 0.001)])
    assert_error(r, 422, "VALIDATION_FAILED", "steps[1].cost")


def test_append_equal_totals_allowed(server):
    c = create_in_progress(server, "mut_equal", trajectory=list(BASE_TRAJ))
    r = append(server, c["id"], 1, [asst("same", 0, 20, 0.0025)])
    assert r.status == 200, r.raw
    assert r.json["final_output_tokens"] == 20


@pytest.mark.parametrize("bad_step,path", [
    ({"role": "robot", "content": "x", "input_tokens": None, "output_tokens": None, "cost": None},
     "steps[1].role"),
    ({"role": "user", "content": "", "input_tokens": None, "output_tokens": None, "cost": None},
     "steps[1].content"),
    ({"role": "user", "content": "x", "input_tokens": 3, "output_tokens": None, "cost": None},
     "steps[1].input_tokens"),
    ({"role": "assistant", "content": "x", "input_tokens": 1, "output_tokens": None, "cost": 0.5},
     "steps[1].output_tokens"),
    ({"role": "assistant", "content": "x", "input_tokens": -1, "output_tokens": 50, "cost": 0.5},
     "steps[1].input_tokens"),
    ({"role": "assistant", "content": "x", "input_tokens": 1, "output_tokens": 50, "cost": "1"},
     "steps[1].cost"),
    ({"role": "assistant", "content": "x", "input_tokens": 1.5, "output_tokens": 50, "cost": 0.5},
     "steps[1].input_tokens"),
])
def test_append_step_schema_violations(server, bad_step, path):
    c = create_in_progress(server, "mut_schema", trajectory=list(BASE_TRAJ))
    r = append(server, c["id"], 1, [step("user", "fine"), bad_step])
    assert_error(r, 422, "VALIDATION_FAILED", path)


def test_failed_append_does_not_mutate(server):
    c = create_in_progress(server, "mut_fail_nomut", trajectory=list(BASE_TRAJ))
    r = append(server, c["id"], 1, [step("user", "ok"), asst("bad", 1, 1, 0.0)])
    assert r.status == 422, r.raw
    status, rev, j = get_state(server, c["id"])
    assert (status, rev) == ("in_progress", 1)
    assert j["derived"]["steps"] == 3
    assert j["record"]["trajectory"] == BASE_TRAJ
    # still appendable with the unchanged rev
    assert append(server, c["id"], 1, [step("user", "ok")]).status == 200


@pytest.mark.parametrize("body", [
    {"steps": []},
    {},
    {"steps": "nope"},
    [],
])
def test_append_bad_envelope(server, body):
    c = create_in_progress(server, "mut_bad_env", trajectory=list(BASE_TRAJ))
    r = server.post("/trajectories/%s/steps" % c["id"], body, headers=im(1))
    assert_error(r, 422, "VALIDATION_FAILED")


def test_append_more_than_100_steps_rejected(server):
    c = create_in_progress(server, "mut_101", trajectory=[step("user", "q")])
    r = append(server, c["id"], 1, [step("user", "u%d" % i) for i in range(101)])
    assert_error(r, 422, "VALIDATION_FAILED")
    r = append(server, c["id"], 1, [step("user", "u%d" % i) for i in range(100)])
    assert r.status == 200, r.raw
    assert r.json["appended"] == 100
    assert r.json["steps"] == 101


def test_append_unknown_id_404(server):
    r = append(server, UNKNOWN_ID, 1, [step("user", "q")])
    assert_error(r, 404, "NOT_FOUND")


def test_append_rev_mismatch(server):
    c = create_in_progress(server, "mut_rev_mm", trajectory=list(BASE_TRAJ))
    r = append(server, c["id"], 2, [step("user", "q")])
    assert_error(r, 409, "REV_CONFLICT", None)
    assert r.json["error"]["message"] == "rev mismatch; fetch latest trajectory and retry"
    assert get_state(server, c["id"])[1] == 1


def test_append_stale_rev_after_mutation(server):
    c = create_in_progress(server, "mut_stale", trajectory=list(BASE_TRAJ))
    assert append(server, c["id"], 1, [step("user", "q")]).status == 200
    r = append(server, c["id"], 1, [step("user", "q2")])
    assert_error(r, 409, "REV_CONFLICT", None)
    assert get_state(server, c["id"])[2]["derived"]["steps"] == 4


@pytest.mark.parametrize("hdr", [None, "", '"1"x', 'W/"abc"', "garbage"])
def test_append_missing_or_malformed_if_match(server, hdr):
    c = create_in_progress(server, "mut_no_ifm", trajectory=list(BASE_TRAJ))
    headers = {} if hdr is None else {"If-Match": hdr}
    r = server.post("/trajectories/%s/steps" % c["id"], {"steps": [step("user", "q")]},
                    headers=headers)
    assert_error(r, 409, "REV_CONFLICT", None)
    assert get_state(server, c["id"])[1] == 1


def test_append_to_default_finalized_rejected(server):
    c = create(server, example_doc(task="mut_append_final"))
    r = append(server, c["id"], 1, [step("user", "Are we done?")])
    assert_error(r, 409, "ALREADY_FINALIZED", None)
    assert r.json["error"]["message"] == "trajectory is finalized and cannot be mutated"
    status, rev, j = get_state(server, c["id"])
    assert (status, rev) == ("finalized", 1)
    assert j["derived"]["steps"] == 5


def test_append_unsupported_media_type(server):
    c = create_in_progress(server, "mut_415", trajectory=list(BASE_TRAJ))
    raw = json.dumps({"steps": [step("user", "q")]}).encode()
    r = server.post("/trajectories/%s/steps" % c["id"], raw=raw,
                    headers=dict(im(1), **{"Content-Type": "text/plain"}))
    assert_error(r, 415, "UNSUPPORTED_MEDIA_TYPE")


def test_append_payload_too_large(server):
    c = create_in_progress(server, "mut_413", trajectory=list(BASE_TRAJ))
    big = json.dumps({"steps": [step("user", "x" * (5 * 1024 * 1024 + 10))]}).encode()
    r = server.post("/trajectories/%s/steps" % c["id"], raw=big,
                    headers=dict(im(1), **{"Content-Type": "application/json"}))
    assert_error(r, 413, "PAYLOAD_TOO_LARGE")


def test_appended_content_searchable(server):
    c = create_in_progress(server, "mut_q_search", trajectory=list(BASE_TRAJ))
    assert append(server, c["id"], 1, [step("user", "zebraquokkaneedle")]).status == 200
    items = search(server, q="zebraquokkaneedle")["items"]
    assert [i["id"] for i in items] == [c["id"]]


# ---------------------------------------------------------------- finalize

def test_finalize_with_metrics_example(server):
    c = create_in_progress(server, "mut_fin_metrics",
                           trajectory=list(BASE_TRAJ) + [step("environment", "graded")],
                           metrics={"old": 1})
    r = append(server, c["id"], 1, [asst("Continuing...", 7, 35, 0.0048), step("environment", "partial")])
    assert r.status == 200, r.raw
    r = finalize(server, c["id"], 2, {"metrics": {"pass": True, "score": 0.92}})
    assert r.status == 200, r.raw
    b = r.json
    assert b["id"] == c["id"]
    assert b["status"] == "finalized"
    assert b["rev"] == 3
    assert b["steps"] == 6
    assert b["final_output_tokens"] == 35
    assert b["final_cost"] == 0.0048
    assert b["metrics"] == {"pass": True, "score": 0.92}
    assert ZTS_RE.match(b["finalized_at"]), b["finalized_at"]
    status, rev, j = get_state(server, c["id"])
    assert (status, rev) == ("finalized", 3)
    assert j["record"]["metrics"] == {"pass": True, "score": 0.92}
    assert {k: w for k, w in j["derived"].items() if k in ("steps", "final_output_tokens", "final_cost")} == {"steps": 6, "final_output_tokens": 35, "final_cost": 0.0048}


def test_finalize_without_body_keeps_metrics(server):
    c = create_in_progress(server, "mut_fin_nobody",
                           trajectory=list(BASE_TRAJ) + [step("environment", "e")],
                           metrics={"keep": "me"})
    r = server.post("/trajectories/%s/finalize" % c["id"], headers=im(1))
    assert r.status == 200, r.raw
    assert r.json["status"] == "finalized"
    assert r.json["rev"] == 2
    assert r.json["metrics"] == {"keep": "me"}
    assert get_state(server, c["id"])[0] == "finalized"


def test_finalize_empty_object_keeps_metrics(server):
    c = create_in_progress(server, "mut_fin_empty",
                           trajectory=list(BASE_TRAJ) + [step("environment", "e")],
                           metrics={"keep": 2})
    r = finalize(server, c["id"], 1, {})
    assert r.status == 200, r.raw
    assert r.json["metrics"] == {"keep": 2}


def test_finalize_metrics_replaced_entirely(server):
    c = create_in_progress(server, "mut_fin_replace",
                           trajectory=list(BASE_TRAJ) + [step("environment", "e")],
                           metrics={"a": 1, "b": 2})
    r = finalize(server, c["id"], 1, {"metrics": {}})
    assert r.status == 200, r.raw
    assert r.json["metrics"] == {}
    assert get_state(server, c["id"])[2]["record"]["metrics"] == {}


@pytest.mark.parametrize("metrics", [
    {"nested": {"x": 1}},
    {"arr": [1, 2]},
    {"nul": None},
    "notanobject",
    {"k%d" % i: i for i in range(51)},
    {"k" * 65: 1},
])
def test_finalize_invalid_metrics(server, metrics):
    c = create_in_progress(server, "mut_fin_badm",
                           trajectory=list(BASE_TRAJ) + [step("environment", "e")],
                           metrics={"orig": True})
    r = finalize(server, c["id"], 1, {"metrics": metrics})
    assert_error(r, 422, "VALIDATION_FAILED")
    status, rev, j = get_state(server, c["id"])
    assert (status, rev) == ("in_progress", 1)
    assert j["record"]["metrics"] == {"orig": True}


def test_finalize_without_any_assistant_step_rejected(server):
    c = create_in_progress(server, "mut_fin_noasst",
                           trajectory=[step("user", "q"), step("environment", "e")])
    r = finalize(server, c["id"], 1)
    assert_error(r, 422, "VALIDATION_FAILED")
    assert get_state(server, c["id"])[:2] == ("in_progress", 1)


def test_finalize_unknown_id_404(server):
    r = finalize(server, UNKNOWN_ID, 1, {})
    assert_error(r, 404, "NOT_FOUND")


def test_finalize_rev_mismatch(server):
    c = create_in_progress(server, "mut_fin_rev",
                           trajectory=list(BASE_TRAJ) + [step("environment", "e")])
    r = finalize(server, c["id"], 7, {})
    assert_error(r, 409, "REV_CONFLICT", None)
    assert r.json["error"]["message"] == "rev mismatch; fetch latest trajectory and retry"
    assert get_state(server, c["id"])[:2] == ("in_progress", 1)


def test_finalize_missing_if_match(server):
    c = create_in_progress(server, "mut_fin_noifm",
                           trajectory=list(BASE_TRAJ) + [step("environment", "e")])
    r = server.post("/trajectories/%s/finalize" % c["id"], {})
    assert_error(r, 409, "REV_CONFLICT", None)
    assert get_state(server, c["id"])[:2] == ("in_progress", 1)


def test_finalize_twice_rejected(server):
    c = create_in_progress(server, "mut_fin_twice",
                           trajectory=list(BASE_TRAJ) + [step("environment", "e")])
    assert finalize(server, c["id"], 1, {}).status == 200
    r = finalize(server, c["id"], 2, {})
    assert_error(r, 409, "ALREADY_FINALIZED", None)
    assert get_state(server, c["id"])[:2] == ("finalized", 2)


def test_finalize_default_finalized_rejected(server):
    c = create(server, example_doc(task="mut_fin_default"))
    r = finalize(server, c["id"], 1, {"metrics": {"x": 1}})
    assert_error(r, 409, "ALREADY_FINALIZED", None)
    status, rev, j = get_state(server, c["id"])
    assert (status, rev) == ("finalized", 1)
    assert j["record"]["metrics"] == {"pass": True, "score": 0.87, "notes": "ok"}


def test_append_after_finalize_rejected(server):
    c = create_in_progress(server, "mut_app_after_fin",
                           trajectory=list(BASE_TRAJ) + [step("environment", "e")])
    assert finalize(server, c["id"], 1, {"metrics": {"pass": True}}).status == 200
    r = append(server, c["id"], 2, [step("user", "Are we done?")])
    assert_error(r, 409, "ALREADY_FINALIZED", None)
    assert r.json["error"]["message"] == "trajectory is finalized and cannot be mutated"
    status, rev, j = get_state(server, c["id"])
    assert (status, rev) == ("finalized", 2)
    assert j["derived"]["steps"] == 4


def test_finalize_unsupported_media_type(server):
    c = create_in_progress(server, "mut_fin_415",
                           trajectory=list(BASE_TRAJ) + [step("environment", "e")])
    r = server.post("/trajectories/%s/finalize" % c["id"], raw=b'{"metrics": {}}',
                    headers=dict(im(1), **{"Content-Type": "text/plain"}))
    assert_error(r, 415, "UNSUPPORTED_MEDIA_TYPE")
    assert get_state(server, c["id"])[:2] == ("in_progress", 1)


# ---------------------------------------------------------------- search status filter

def test_search_status_filter_and_item_fields(server):
    task = "mut_status_filter"
    fin = create(server, simple_doc(task))
    ip = create_in_progress(server, task, trajectory=list(BASE_TRAJ))
    assert append(server, ip["id"], 1, [step("environment", "e")]).status == 200

    all_items = search(server, task=task)["items"]
    assert {i["id"] for i in all_items} == {fin["id"], ip["id"]}
    by_id = {i["id"]: i for i in all_items}
    assert by_id[fin["id"]]["status"] == "finalized"
    assert by_id[fin["id"]]["rev"] == 1
    assert by_id[ip["id"]]["status"] == "in_progress"
    assert by_id[ip["id"]]["rev"] == 2
    assert by_id[ip["id"]]["steps"] == 4

    ip_items = search(server, task=task, status="in_progress")["items"]
    assert [i["id"] for i in ip_items] == [ip["id"]]
    fin_items = search(server, task=task, status="finalized")["items"]
    assert [i["id"] for i in fin_items] == [fin["id"]]

    assert finalize(server, ip["id"], 2, {}).status == 200
    assert search(server, task=task, status="in_progress")["items"] == []
    fin_items = search(server, task=task, status="finalized")["items"]
    assert {i["id"] for i in fin_items} == {fin["id"], ip["id"]}
    assert {i["id"]: i["rev"] for i in fin_items} == {fin["id"]: 1, ip["id"]: 3}


def test_search_invalid_status_rejected(server):
    r = server.get("/trajectories?status=bogus")
    assert_error(r, 400, "INVALID_QUERY")
