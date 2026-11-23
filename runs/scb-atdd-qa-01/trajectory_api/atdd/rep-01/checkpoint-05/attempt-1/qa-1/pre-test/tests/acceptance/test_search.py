# cp4 QA round 2: fixtures put a user step before the first assistant step
# (trajectories may not open with an assistant step); totals are unchanged.
import base64
import json

import pytest

from helpers import assert_error, asst, create, cursor, doc, example_doc, qs, step


def summary(c):
    return {k: c[k] for k in ("id", "date", "task", "environment", "model", "framework",
                              "metrics", "steps", "final_output_tokens", "final_cost")}


def test_search_example_pagination(client):
    c = create(client, example_doc("search_example"))
    r = client.get("/trajectories?task=search_example&limit=1")
    assert r.status == 200
    assert r.content_type.replace(" ", "").lower() == "application/json;charset=utf-8"
    assert r.json["next_cursor"] is None
    assert len(r.json["items"]) == 1
    item = r.json["items"][0]
    assert {k: item[k] for k in summary(c)} == summary(c)
    # checkpoint 2: list items also carry status and rev; checkpoint 3: lineage;
    # checkpoint 4: environment_version and tool_call_count; checkpoint 5: toolpack_version
    assert set(item) - set(summary(c)) <= {"status", "rev", "lineage",
                                           "environment_version", "tool_call_count",
                                           "toolpack_version"}


def test_search_empty(client):
    r = client.get("/trajectories?task=nothing_matches_this")
    assert r.json == {"items": [], "next_cursor": None}


def test_sort_and_pagination(client):
    t = "search_sort"
    dates = ["2025-01-02T00:00:00Z", "2025-03-01T00:00:00Z", "2025-01-02T00:00:00Z",
             "2025-02-01T00:00:00Z", "2025-01-02T00:00:00Z"]
    created = [create(client, doc(t, date=dt)) for dt in dates]
    expected = sorted(created, key=lambda c: c["id"])
    expected = sorted(expected, key=lambda c: c["date"], reverse=True)
    expected_ids = [c["id"] for c in expected]

    r = client.get("/trajectories?" + qs(task=t))
    assert [i["id"] for i in r.json["items"]] == expected_ids
    assert r.json["next_cursor"] is None

    got = []
    r = client.get("/trajectories?" + qs(task=t, limit=2))
    pages = 0
    while True:
        pages += 1
        assert len(r.json["items"]) <= 2
        got += [i["id"] for i in r.json["items"]]
        nc = r.json["next_cursor"]
        if nc is None:
            break
        assert isinstance(nc, str)
        assert json.loads(base64.b64decode(nc)) == {"offset": len(got)}
        r = client.get("/trajectories?" + qs(task=t, limit=2, cursor=nc))
        assert r.status == 200
        assert pages < 10
    assert got == expected_ids
    assert pages == 3


def test_cursor_exact_boundary_null(client):
    t = "search_boundary"
    for _ in range(2):
        create(client, doc(t))
    r = client.get("/trajectories?" + qs(task=t, limit=2))
    assert len(r.json["items"]) == 2
    assert r.json["next_cursor"] is None


def test_handmade_cursor(client):
    t = "search_handmade"
    for dt in ["2025-01-01T00:00:00Z", "2025-01-02T00:00:00Z", "2025-01-03T00:00:00Z"]:
        create(client, doc(t, date=dt))
    r = client.get("/trajectories?" + qs(task=t, limit=1, cursor=cursor(1)))
    assert [i["date"] for i in r.json["items"]] == ["2025-01-02T00:00:00Z"]
    assert json.loads(base64.b64decode(r.json["next_cursor"])) == {"offset": 2}


def test_default_limit_50(client):
    t = "search_default_limit"
    for _ in range(51):
        create(client, doc(t))
    r = client.get("/trajectories?" + qs(task=t))
    assert len(r.json["items"]) == 50
    assert r.json["next_cursor"] is not None
    r2 = client.get("/trajectories?" + qs(task=t, cursor=r.json["next_cursor"]))
    assert len(r2.json["items"]) == 1
    assert r2.json["next_cursor"] is None
    r3 = client.get("/trajectories?" + qs(task=t, limit=100))
    assert len(r3.json["items"]) == 51


def test_exact_filters(client):
    t = "search_filters"
    a = create(client, doc(t, environment="envA", model="mA", framework="fA"))
    b = create(client, doc(t, environment="envB", model="mA", framework="fB"))
    c = create(client, doc(t, environment="envA", model="mB", framework="fB"))

    def ids(**kw):
        r = client.get("/trajectories?" + qs(task=t, **kw))
        assert r.status == 200
        return {i["id"] for i in r.json["items"]}

    assert ids() == {a["id"], b["id"], c["id"]}
    assert ids(environment="envA") == {a["id"], c["id"]}
    assert ids(model="mA") == {a["id"], b["id"]}
    assert ids(framework="fB") == {b["id"], c["id"]}
    assert ids(environment="envA", model="mB") == {c["id"]}
    assert ids(environment="enva") == set()  # case-sensitive
    assert ids(model="m") == set()  # exact, not substring
    r = client.get("/trajectories?" + qs(task="SEARCH_FILTERS"))
    assert r.json["items"] == []


def test_time_range(client):
    t = "search_time"
    d1 = create(client, doc(t, date="2025-05-01T00:00:00Z"))
    d2 = create(client, doc(t, date="2025-05-02T00:00:00Z"))
    d3 = create(client, doc(t, date="2025-05-03T00:00:00Z"))

    def ids(**kw):
        r = client.get("/trajectories?" + qs(task=t, **kw))
        assert r.status == 200, r.json
        return [i["id"] for i in r.json["items"]]

    assert ids(start="2025-05-02T00:00:00Z") == [d3["id"], d2["id"]]
    assert ids(end="2025-05-02T00:00:00Z") == [d1["id"]]
    assert ids(start="2025-05-01T00:00:00Z", end="2025-05-03T00:00:00Z") == [d2["id"], d1["id"]]
    assert ids(start="2025-05-01T12:00:00Z", end="2025-05-02T12:00:00Z") == [d2["id"]]


def test_full_text_q(client):
    t = "search_Q_Task"
    a = create(client, doc(t, trajectory=[step("user", "The Quick Brown fox"), asst(1, 0.1)]))
    b = create(client, doc(t, trajectory=[step("user", "nothing"), asst(1, 0.1, content="lazy DOG here")]))
    c = create(client, doc(t, trajectory=[step("user", "plain"), asst(1, 0.1)]))

    def ids(q):
        r = client.get("/trajectories?" + qs(task=t, q=q))
        assert r.status == 200
        return {i["id"] for i in r.json["items"]}

    assert ids("quick brown") == {a["id"]}
    assert ids("dog") == {b["id"]}
    assert ids("zebra") == set()
    # q matches the top-level task too (case-insensitive)
    assert ids("q_task") == {a["id"], b["id"], c["id"]}


def test_q_does_not_match_other_fields(client):
    t = "search_q_other"
    create(client, doc(t, model="uniquemodelxyz", environment="uniqueenvxyz",
                       metrics={"n": "uniquemetricxyz"}))
    for q in ("uniquemodelxyz", "uniqueenvxyz", "uniquemetricxyz"):
        r = client.get("/trajectories?" + qs(task=t, q=q))
        assert r.json["items"] == [], q


@pytest.mark.parametrize("params", [
    {"limit": "0"}, {"limit": "101"}, {"limit": "abc"}, {"limit": "-1"},
    {"start": "2025-01-01"}, {"start": "not-a-date"}, {"end": "2025-01-01T00:00:00+01:00"},
    {"cursor": "!!!notbase64!!!"},
    {"cursor": base64.b64encode(b"not json").decode()},
    {"cursor": base64.b64encode(b'{"offset": -1}').decode()},
], ids=lambda p: "-".join(f"{k}={v}" for k, v in p.items()))
def test_invalid_query(client, params):
    r = client.get("/trajectories?" + qs(**params))
    assert_error(r, 400, "INVALID_QUERY")


def test_limit_bounds_valid(client):
    for lim in ("1", "100"):
        r = client.get("/trajectories?" + qs(task="none_here", limit=lim))
        assert r.status == 200
