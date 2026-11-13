import base64
import json
import urllib.parse

import pytest

from traj_helpers import asst, assert_error, example_doc, simple_doc, step


def _create(server, doc):
    r = server.post("/trajectories", doc)
    assert r.status == 201, r.raw
    return r.json


def _q(**params):
    return "/trajectories?" + urllib.parse.urlencode(params)


# ---------------------------------------------------------------- get by id

def test_get_by_id_returns_record_and_derived(server):
    doc = example_doc(task="get_by_id")
    created = _create(server, doc)
    r = server.get("/trajectories/" + created["id"])
    assert r.status == 200, r.raw
    assert r.content_type.lower().replace(" ", "") == "application/json;charset=utf-8"
    assert r.json["id"] == created["id"]
    record = {k: v for k, v in r.json["record"].items() if k not in ("status", "rev", "lineage")}
    assert record == doc
    assert {k: w for k, w in r.json["derived"].items() if k in ("steps", "final_output_tokens", "final_cost")} == {"steps": 5, "final_output_tokens": 28, "final_cost": 0.0039}


def test_get_unknown_id_404(server):
    r = server.get("/trajectories/2f6d1f7c-7a71-4d8e-a2ae-2b7a5b3d6c44")
    assert_error(r, 404, "NOT_FOUND")


def test_get_malformed_id_404(server):
    r = server.get("/trajectories/not-a-uuid")
    assert_error(r, 404, "NOT_FOUND")


# ---------------------------------------------------------------- totals

def test_running_totals_example(server):
    created = _create(server, example_doc(task="totals_example"))
    r = server.get("/trajectories/%s/totals" % created["id"])
    assert r.status == 200, r.raw
    assert r.json["id"] == created["id"]
    assert r.json["running_totals"] == [
        {"step_index": 0, "role": "system", "cumulative_output_tokens": 0, "cumulative_cost": 0.0},
        {"step_index": 1, "role": "user", "cumulative_output_tokens": 0, "cumulative_cost": 0.0},
        {"step_index": 2, "role": "assistant", "cumulative_output_tokens": 20, "cumulative_cost": 0.0025},
        {"step_index": 3, "role": "environment", "cumulative_output_tokens": 20, "cumulative_cost": 0.0025},
        {"step_index": 4, "role": "assistant", "cumulative_output_tokens": 28, "cumulative_cost": 0.0039},
    ]


def test_running_totals_no_assistant(server):
    created = _create(server, simple_doc("totals_none", trajectory=[step("user", "q")]))
    r = server.get("/trajectories/%s/totals" % created["id"])
    assert r.status == 200
    assert r.json["running_totals"] == [
        {"step_index": 0, "role": "user", "cumulative_output_tokens": 0, "cumulative_cost": 0}
    ]


def test_totals_unknown_id_404(server):
    r = server.get("/trajectories/2f6d1f7c-7a71-4d8e-a2ae-2b7a5b3d6c44/totals")
    assert_error(r, 404, "NOT_FOUND")


# ---------------------------------------------------------------- search

def test_search_item_shape(server):
    doc = example_doc(task="search_shape")
    created = _create(server, doc)
    r = server.get(_q(task="search_shape"))
    assert r.status == 200, r.raw
    assert r.json["next_cursor"] is None
    assert r.json["items"] == [{
        "id": created["id"],
        "date": "2025-10-12T00:00:00Z",
        "task": "search_shape",
        "environment": "local-sim",
        "model": "gpt-x-pro",
        "framework": "my-agent-v2",
        "metrics": {"pass": True, "score": 0.87, "notes": "ok"},
        "steps": 5,
        "final_output_tokens": 28,
        "final_cost": 0.0039,
        "status": "finalized",
        "rev": 1,
        # Part 3: search items also include the read-only lineage object.
        "lineage": {"parent_id": None, "parent_rev": None, "forked_from_step": None,
                    "branch": None},
        # Part 4: search items include environment_version and tool_call_count.
        "environment_version": None,
        "tool_call_count": 0,
        # Part 5: search items include toolpack_version (null when nothing executed).
        "toolpack_version": None,
    }]


def test_search_no_match_empty(server):
    r = server.get(_q(task="definitely_nothing_here_123"))
    assert r.status == 200
    assert r.json == {"items": [], "next_cursor": None}


@pytest.mark.parametrize("field", ["environment", "model", "framework"])
def test_search_exact_filters(server, field):
    task = "filt_" + field
    a = _create(server, simple_doc(task, **{field: "Alpha"}))
    _create(server, simple_doc(task, **{field: "alpha"}))  # case differs
    _create(server, simple_doc(task, **{field: "Alpha2"}))  # prefix
    r = server.get(_q(task=task, **{field: "Alpha"}))
    assert r.status == 200
    assert [i["id"] for i in r.json["items"]] == [a["id"]]


def test_search_task_exact_case_sensitive(server):
    a = _create(server, simple_doc("CaseTask"))
    _create(server, simple_doc("casetask"))
    r = server.get(_q(task="CaseTask"))
    assert [i["id"] for i in r.json["items"]] == [a["id"]]


def test_search_sorted_date_desc_then_id_asc(server):
    task = "sort_order"
    ids_same = [_create(server, simple_doc(task, date="2025-05-05T05:05:05Z"))["id"] for _ in range(3)]
    old = _create(server, simple_doc(task, date="2024-01-01T00:00:00Z"))["id"]
    new = _create(server, simple_doc(task, date="2025-09-01T00:00:00Z"))["id"]
    r = server.get(_q(task=task))
    got = [i["id"] for i in r.json["items"]]
    assert got == [new] + sorted(ids_same) + [old]


def test_search_time_range_inclusive_start_exclusive_end(server):
    task = "time_range"
    d1 = _create(server, simple_doc(task, date="2025-01-01T00:00:00Z"))["id"]
    d2 = _create(server, simple_doc(task, date="2025-02-01T00:00:00Z"))["id"]
    d3 = _create(server, simple_doc(task, date="2025-03-01T00:00:00Z"))["id"]
    r = server.get(_q(task=task, start="2025-01-01T00:00:00Z", end="2025-03-01T00:00:00Z"))
    assert [i["id"] for i in r.json["items"]] == [d2, d1]
    r = server.get(_q(task=task, start="2025-02-01T00:00:00Z"))
    assert [i["id"] for i in r.json["items"]] == [d3, d2]
    r = server.get(_q(task=task, end="2025-02-01T00:00:00Z"))
    assert [i["id"] for i in r.json["items"]] == [d1]


def test_search_q_matches_content_case_insensitive(server):
    task = "fulltext_task"
    a = _create(server, simple_doc(task, trajectory=[
        step("user", "plain"), asst("The ZEBRA crossed", 1, 1, 0.0)]))
    _create(server, simple_doc(task, trajectory=[step("user", "nothing relevant")]))
    r = server.get(_q(task=task, q="zebra"))
    assert [i["id"] for i in r.json["items"]] == [a["id"]]


def test_search_q_matches_task(server):
    a = _create(server, simple_doc("UniqueQuokkaTask", trajectory=[step("user", "x")]))
    r = server.get(_q(q="quokkatask"))
    assert [i["id"] for i in r.json["items"]] == [a["id"]]


def test_search_q_does_not_match_other_fields(server):
    _create(server, simple_doc("q_other_fields", model="PlatypusModel",
                               trajectory=[step("user", "x")]))
    r = server.get(_q(q="platypusmodel"))
    assert r.json["items"] == []


def test_search_pagination(server):
    task = "paging"
    dates = ["2025-0%d-01T00:00:00Z" % m for m in range(1, 6)]
    ids = {d: _create(server, simple_doc(task, date=d))["id"] for d in dates}
    expected = [ids[d] for d in sorted(dates, reverse=True)]

    r = server.get(_q(task=task, limit=2))
    assert r.status == 200
    page1 = r.json
    assert [i["id"] for i in page1["items"]] == expected[:2]
    assert isinstance(page1["next_cursor"], str)
    decoded = json.loads(base64.b64decode(page1["next_cursor"] + "=" * (-len(page1["next_cursor"]) % 4)))
    assert decoded == {"offset": 2}

    r = server.get(_q(task=task, limit=2, cursor=page1["next_cursor"]))
    page2 = r.json
    assert [i["id"] for i in page2["items"]] == expected[2:4]
    assert isinstance(page2["next_cursor"], str)

    r = server.get(_q(task=task, limit=2, cursor=page2["next_cursor"]))
    page3 = r.json
    assert [i["id"] for i in page3["items"]] == expected[4:]
    assert page3["next_cursor"] is None


def test_search_exact_page_boundary_null_cursor(server):
    task = "paging_exact"
    for _ in range(2):
        _create(server, simple_doc(task))
    r = server.get(_q(task=task, limit=2))
    assert len(r.json["items"]) == 2
    assert r.json["next_cursor"] is None


def test_search_limit_one_example_cursor(server):
    task = "paging_one"
    _create(server, simple_doc(task, date="2025-01-01T00:00:00Z"))
    _create(server, simple_doc(task, date="2025-01-02T00:00:00Z"))
    r = server.get(_q(task=task, limit=1))
    assert len(r.json["items"]) == 1
    cur = r.json["next_cursor"]
    assert json.loads(base64.b64decode(cur + "=" * (-len(cur) % 4))) == {"offset": 1}


def test_search_default_limit_50(fresh_server):
    for i in range(55):
        assert fresh_server.post("/trajectories", simple_doc("bulk")).status == 201
    r = fresh_server.get("/trajectories")
    assert len(r.json["items"]) == 50
    assert r.json["next_cursor"] is not None
    r2 = fresh_server.get(_q(cursor=r.json["next_cursor"]))
    assert len(r2.json["items"]) == 5
    assert r2.json["next_cursor"] is None
    ids = [i["id"] for i in r.json["items"] + r2.json["items"]]
    assert len(set(ids)) == 55


def test_search_limit_100_allowed(server):
    r = server.get(_q(limit=100))
    assert r.status == 200


@pytest.mark.parametrize("params", [
    {"limit": "0"},
    {"limit": "101"},
    {"limit": "abc"},
    {"limit": "-5"},
    {"start": "2025-01-01"},
    {"start": "garbage"},
    {"end": "2025-01-01T00:00:00+00:00"},
    {"cursor": "!!!notbase64!!!"},
    {"cursor": base64.b64encode(b"not json").decode()},
    {"cursor": base64.b64encode(b'{"offset": -1}').decode()},
])
def test_search_invalid_query(server, params):
    r = server.get(_q(**params))
    assert_error(r, 400, "INVALID_QUERY")
