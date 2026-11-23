import base64
import json

import pytest

from conftest import asst, make_doc, null_step


def seed(server):
    docs = {
        "a": make_doc(date="2025-01-01T00:00:00Z", task="t1", environment="e1", model="m1",
                      framework="f1", trajectory=[null_step("user", "Hello WORLD")]),
        "b": make_doc(date="2025-02-01T12:00:00Z", task="t1", environment="e2", model="m2",
                      framework="f1", trajectory=[asst("bar", 1, 5, 0.5), null_step("user", "foo")]),
        "c": make_doc(date="2025-03-01T00:00:00Z", task="t2", environment="e1", model="m1",
                      framework="f2", trajectory=[null_step("user", "nothing")]),
        "d": make_doc(date="2025-03-01T00:00:00Z", task="Special_Task", environment="e1",
                      model="m2", framework="f2", trajectory=[null_step("user", "plain")]),
    }
    return {k: server.create(v) for k, v in docs.items()}


def ids(resp):
    return [i["id"] for i in resp.json["items"]]


def test_list_empty(server):
    r = server.get("/trajectories")
    assert r.status == 200
    assert r.content_type.lower().startswith("application/json")
    assert r.json == {"items": [], "next_cursor": None}


def test_list_sorted_date_desc_then_id_asc(server):
    c = seed(server)
    r = server.get("/trajectories")
    assert r.status == 200
    tied = sorted([c["c"]["id"], c["d"]["id"]])
    assert ids(r) == tied + [c["b"]["id"], c["a"]["id"]]
    assert r.json["next_cursor"] is None


def test_list_item_shape(server):
    c = seed(server)
    r = server.get("/trajectories", {"task": "t1", "environment": "e2"})
    assert r.json["items"] == [{
        "id": c["b"]["id"],
        "date": "2025-02-01T12:00:00Z",
        "task": "t1",
        "environment": "e2",
        "model": "m2",
        "framework": "f1",
        "metrics": {"pass": True, "score": 0.87, "notes": "ok"},
        "steps": 2,
        "final_output_tokens": 5,
        "final_cost": 0.5,
        # Part 2: list items include status and rev.
        "status": "finalized",
        "rev": 1,
        # Part 3: list items include lineage (null for root trajectories).
        "lineage": {"parent_id": None, "parent_rev": None,
                    "forked_from_step": None, "branch": None},
        # Part 4: list items include environment_version and tool_call_count.
        "environment_version": None,
        "tool_call_count": 0,
        # Part 5: list items include toolpack_version.
        "toolpack_version": None,
    }]


@pytest.mark.parametrize("params,keys", [
    ({"task": "t1"}, ["b", "a"]),
    ({"environment": "e1"}, ["c", "d", "a"]),
    ({"model": "m2"}, ["d", "b"]),
    ({"framework": "f2"}, ["c", "d"]),
    ({"task": "T1"}, []),
    ({"model": "m1", "framework": "f2"}, ["c"]),
])
def test_exact_filters(server, params, keys):
    c = seed(server)
    r = server.get("/trajectories", params)
    assert r.status == 200
    assert set(ids(r)) == {c[k]["id"] for k in keys}
    assert len(ids(r)) == len(keys)


def test_time_range_start_inclusive_end_exclusive(server):
    c = seed(server)
    r = server.get("/trajectories", {"start": "2025-02-01T12:00:00Z", "end": "2025-03-01T00:00:00Z"})
    assert ids(r) == [c["b"]["id"]]
    r = server.get("/trajectories", {"start": "2025-03-01T00:00:00Z"})
    assert set(ids(r)) == {c["c"]["id"], c["d"]["id"]}
    r = server.get("/trajectories", {"end": "2025-02-01T12:00:00Z"})
    assert ids(r) == [c["a"]["id"]]


def test_q_matches_content_case_insensitive(server):
    c = seed(server)
    r = server.get("/trajectories", {"q": "hello world"})
    assert ids(r) == [c["a"]["id"]]
    r = server.get("/trajectories", {"q": "BAR"})
    assert ids(r) == [c["b"]["id"]]


def test_q_matches_task(server):
    c = seed(server)
    r = server.get("/trajectories", {"q": "special_"})
    assert ids(r) == [c["d"]["id"]]


def test_q_no_match(server):
    seed(server)
    r = server.get("/trajectories", {"q": "zzz-no-match"})
    assert r.json == {"items": [], "next_cursor": None}


def test_pagination_walks_all(server):
    c = seed(server)
    full = ids(server.get("/trajectories"))
    collected = []
    cursor = None
    for _ in range(10):
        params = {"limit": 1}
        if cursor:
            params["cursor"] = cursor
        r = server.get("/trajectories", params)
        assert r.status == 200
        assert len(r.json["items"]) <= 1
        collected += ids(r)
        cursor = r.json["next_cursor"]
        if cursor is None:
            break
    assert collected == full
    assert len(collected) == len(c)


def test_pagination_cursor_is_base64_offset(server):
    seed(server)
    r = server.get("/trajectories", {"limit": 3})
    assert len(r.json["items"]) == 3
    cur = r.json["next_cursor"]
    assert isinstance(cur, str)
    padded = cur + "=" * (-len(cur) % 4)
    decoded = json.loads(base64.b64decode(padded).decode())
    assert decoded["offset"] == 3
    r2 = server.get("/trajectories", {"limit": 3, "cursor": cur})
    assert len(r2.json["items"]) == 1
    assert r2.json["next_cursor"] is None


def test_client_built_cursor(server):
    seed(server)
    full = ids(server.get("/trajectories"))
    cur = base64.b64encode(json.dumps({"offset": 2}).encode()).decode()
    r = server.get("/trajectories", {"cursor": cur})
    assert ids(r) == full[2:]


def test_pagination_exact_page_has_null_cursor(server):
    seed(server)
    r = server.get("/trajectories", {"limit": 4})
    assert len(r.json["items"]) == 4
    assert r.json["next_cursor"] is None


def test_default_limit_is_50(server):
    for i in range(51):
        server.create(make_doc(trajectory=[null_step("user", f"n{i}")]))
    r = server.get("/trajectories")
    assert len(r.json["items"]) == 50
    assert r.json["next_cursor"] is not None
    r2 = server.get("/trajectories", {"cursor": r.json["next_cursor"]})
    assert len(r2.json["items"]) == 1
    assert r2.json["next_cursor"] is None


def test_limit_100_allowed(server):
    seed(server)
    r = server.get("/trajectories", {"limit": 100})
    assert r.status == 200


@pytest.mark.parametrize("params", [
    {"limit": 0},
    {"limit": 101},
    {"limit": "abc"},
    {"start": "2025-01-01"},
    {"end": "yesterday"},
    {"start": "2025-01-01T00:00:00+01:00"},
    {"cursor": "!!!notbase64!!!"},
])
def test_invalid_query_params(server, params):
    r = server.get("/trajectories", params)
    assert r.status == 400
    assert r.content_type.lower().startswith("application/json")
    err = r.json["error"]
    assert err["code"] == "INVALID_QUERY"
    assert isinstance(err["message"], str)
    assert "field_path" in err
