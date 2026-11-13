import urllib.parse

import pytest

from conftest import make_doc, step
from test_create_and_get import assert_error, assert_json


def q(params):
    return urllib.parse.urlencode(params)


def create(client, **kw):
    r = client.post("/trajectories", make_doc(**kw))
    assert r.status == 201, r.body
    return r.json()


def simple_traj(n_steps=1, tokens=10, cost=0.5, content="answer"):
    steps = [step("user", "question") for _ in range(n_steps - 1)]
    steps.append(step("assistant", content, 1, tokens, cost))
    return steps


# ---------- search ----------

def test_list_empty(client):
    r = client.get("/trajectories")
    assert r.status == 200
    assert_json(r)
    assert r.json() == {"items": [], "next_cursor": None}


def test_list_item_shape(client):
    c = create(client)
    r = client.get("/trajectories")
    b = r.json()
    assert b["next_cursor"] is None
    assert len(b["items"]) == 1
    item = b["items"][0]
    assert item == {
        "id": c["id"],
        "date": "2025-10-12T00:00:00Z",
        "task": "cot_math_gsm8k",
        "environment": "local-sim",
        "model": "gpt-x-pro",
        "framework": "my-agent-v2",
        "metrics": {"pass": True, "score": 0.87, "notes": "ok"},
        "steps": 5,
        "final_output_tokens": 28,
        "final_cost": 0.0039,
        "status": "finalized",
        "rev": 1,
        # Part 3: list items include lineage (null fields for root trajectories)
        "lineage": {"parent_id": None, "parent_rev": None, "forked_from_step": None,
                    "branch": None},
        # Part 4: list items include grammar version and tool-call count
        "environment_version": None,
        "tool_call_count": 0,
        # Part 5: list items include the toolpack version used for execution
        "toolpack_version": None,
    }


def test_sort_date_desc_then_id_asc(client):
    ids_same = [create(client, date="2025-05-01T00:00:00Z")["id"] for _ in range(3)]
    old = create(client, date="2025-01-01T00:00:00Z")["id"]
    new = create(client, date="2025-09-01T12:00:00Z")["id"]
    items = client.get("/trajectories").json()["items"]
    got = [i["id"] for i in items]
    assert got == [new] + sorted(ids_same) + [old]


@pytest.mark.parametrize("field", ["task", "environment", "model", "framework"])
def test_exact_filters(client, field):
    a = create(client, **{field: "Alpha"})["id"]
    create(client, **{field: "alpha"})
    create(client, **{field: "Alphabet"})
    items = client.get("/trajectories?" + q({field: "Alpha"})).json()["items"]
    assert [i["id"] for i in items] == [a]


def test_combined_filters(client):
    a = create(client, task="t1", model="m1")["id"]
    create(client, task="t1", model="m2")
    create(client, task="t2", model="m1")
    items = client.get("/trajectories?" + q({"task": "t1", "model": "m1"})).json()["items"]
    assert [i["id"] for i in items] == [a]


def test_time_range_inclusive_start_exclusive_end(client):
    d1 = create(client, date="2025-03-01T00:00:00Z")["id"]
    d2 = create(client, date="2025-03-02T00:00:00Z")["id"]
    d3 = create(client, date="2025-03-03T00:00:00Z")["id"]
    items = client.get("/trajectories?" + q({"start": "2025-03-01T00:00:00Z",
                                              "end": "2025-03-03T00:00:00Z"})).json()["items"]
    assert [i["id"] for i in items] == [d2, d1]
    items = client.get("/trajectories?" + q({"start": "2025-03-02T00:00:00Z"})).json()["items"]
    assert [i["id"] for i in items] == [d3, d2]
    items = client.get("/trajectories?" + q({"end": "2025-03-02T00:00:00Z"})).json()["items"]
    assert [i["id"] for i in items] == [d1]


def test_q_matches_content_case_insensitive(client):
    a = create(client, trajectory=simple_traj(content="The Quick Brown Fox"))["id"]
    create(client, trajectory=simple_traj(content="lazy dog"))
    items = client.get("/trajectories?" + q({"q": "quick brown"})).json()["items"]
    assert [i["id"] for i in items] == [a]


def test_q_matches_non_assistant_content(client):
    traj = [step("environment", "SECRET-token here"), step("assistant", "x", 1, 1, 0.1)]
    a = create(client, trajectory=traj)["id"]
    create(client, trajectory=simple_traj(content="nothing"))
    items = client.get("/trajectories?" + q({"q": "secret-TOKEN"})).json()["items"]
    assert [i["id"] for i in items] == [a]


def test_q_matches_task(client):
    a = create(client, task="Translation_EN_FR", trajectory=simple_traj(content="c"))["id"]
    create(client, task="other", trajectory=simple_traj(content="c"))
    items = client.get("/trajectories?" + q({"q": "translation_en"})).json()["items"]
    assert [i["id"] for i in items] == [a]


def test_q_does_not_match_other_fields(client):
    create(client, model="zebra-model", environment="zebra-env", framework="zebra-fw",
           metrics={"zebra": "zebra"}, trajectory=simple_traj(content="c"))
    items = client.get("/trajectories?" + q({"q": "zebra"})).json()["items"]
    assert items == []


def test_pagination_walk(client):
    dates = ["2025-01-0%dT00:00:00Z" % d for d in range(1, 6)]
    ids_by_date = {d: create(client, date=d)["id"] for d in dates}
    expected = [ids_by_date[d] for d in sorted(dates, reverse=True)]

    r = client.get("/trajectories?limit=2")
    b = r.json()
    assert [i["id"] for i in b["items"]] == expected[:2]
    assert isinstance(b["next_cursor"], str) and b["next_cursor"]

    b2 = client.get("/trajectories?" + q({"limit": 2, "cursor": b["next_cursor"]})).json()
    assert [i["id"] for i in b2["items"]] == expected[2:4]
    assert isinstance(b2["next_cursor"], str)

    b3 = client.get("/trajectories?" + q({"limit": 2, "cursor": b2["next_cursor"]})).json()
    assert [i["id"] for i in b3["items"]] == expected[4:]
    assert b3["next_cursor"] is None


def test_pagination_exact_page_has_null_cursor(client):
    for _ in range(2):
        create(client)
    b = client.get("/trajectories?limit=2").json()
    assert len(b["items"]) == 2
    assert b["next_cursor"] is None


def test_pagination_with_filter(client):
    for _ in range(3):
        create(client, task="cot_math_gsm8k")
    create(client, task="other")
    b = client.get("/trajectories?task=cot_math_gsm8k&limit=1").json()
    assert len(b["items"]) == 1
    assert b["next_cursor"] is not None
    seen = [b["items"][0]["id"]]
    cursor = b["next_cursor"]
    while cursor:
        b = client.get("/trajectories?" + q({"task": "cot_math_gsm8k", "limit": 1, "cursor": cursor})).json()
        seen += [i["id"] for i in b["items"]]
        cursor = b["next_cursor"]
    assert len(seen) == 3 and len(set(seen)) == 3


def test_cursor_is_base64_offset_json(client):
    import base64
    import json
    for _ in range(2):
        create(client)
    cur = client.get("/trajectories?limit=1").json()["next_cursor"]
    pad = "=" * (-len(cur) % 4)
    decoded = json.loads(base64.urlsafe_b64decode(cur + pad).decode())
    assert decoded.get("offset") == 1


def test_default_limit_50(client):
    for _ in range(51):
        create(client, trajectory=simple_traj())
    b = client.get("/trajectories").json()
    assert len(b["items"]) == 50
    assert b["next_cursor"] is not None


def test_limit_100_ok(client):
    r = client.get("/trajectories?limit=100")
    assert r.status == 200


@pytest.mark.parametrize("params", [
    {"limit": "0"},
    {"limit": "101"},
    {"limit": "abc"},
    {"limit": "-5"},
    {"start": "not-a-date"},
    {"end": "2025-10-12"},
    {"start": "2025-10-12T00:00:00+00:00"},
    {"cursor": "!!!notbase64!!!"},
])
def test_invalid_query(client, params):
    r = client.get("/trajectories?" + q(params))
    assert_error(r, 400, "INVALID_QUERY")


# ---------- reports ----------

def report(client, params=None):
    r = client.get("/reports" + ("?" + q(params) if params else ""))
    assert r.status == 200, r.body
    assert_json(r)
    return r.json()["rows"]


def test_report_example(client):
    create(client)
    create(client, task="other")
    rows = report(client, {"group_by": "model", "window": "day", "task": "cot_math_gsm8k"})
    assert rows == [{
        "bucket": "2025-10-12T00:00:00Z",
        "group": {"model": "gpt-x-pro"},
        "count_runs": 1,
        "sum_cost": 0.0039,
        "avg_steps": 5.0,
        "avg_output_tokens": 28.0,
    }]


def test_report_default_ungrouped(client):
    create(client, trajectory=simple_traj(1, 10, 0.25))
    create(client, trajectory=simple_traj(2, 20, 0.5))
    create(client, trajectory=[step("user", "no assistant")])
    rows = report(client)
    assert len(rows) == 1
    row = rows[0]
    assert row["bucket"] is None
    assert row["group"] is None
    assert row["count_runs"] == 3
    assert row["sum_cost"] == pytest.approx(0.75)
    assert row["avg_steps"] == pytest.approx(1.333)
    assert row["avg_output_tokens"] == pytest.approx(10.0)


def test_report_explicit_none(client):
    create(client)
    rows = report(client, {"group_by": "none", "window": "none"})
    assert len(rows) == 1
    assert rows[0]["bucket"] is None and rows[0]["group"] is None
    assert rows[0]["count_runs"] == 1


def test_report_rounding_three_decimals(client):
    create(client, trajectory=simple_traj(1, 1, 0.1))
    create(client, trajectory=simple_traj(1, 1, 0.1))
    create(client, trajectory=simple_traj(2, 2, 0.1))
    row = report(client)[0]
    assert row["avg_steps"] == 1.333
    assert row["avg_output_tokens"] == 1.333


def test_report_rounding_up(client):
    create(client, trajectory=simple_traj(2, 2, 0.1))
    create(client, trajectory=simple_traj(2, 1, 0.1))
    create(client, trajectory=simple_traj(1, 2, 0.1))
    row = report(client)[0]
    assert row["avg_steps"] == 1.667
    assert row["avg_output_tokens"] == 1.667


def test_report_empty_store(client):
    rows = report(client, {"group_by": "model", "window": "day"})
    assert rows == []


@pytest.mark.parametrize("dim", ["task", "model", "environment"])
def test_report_group_by_dimension_sorted(client, dim):
    create(client, **{dim: "b"}, trajectory=simple_traj(1, 10, 1.0))
    create(client, **{dim: "a"}, trajectory=simple_traj(1, 20, 2.0))
    create(client, **{dim: "b"}, trajectory=simple_traj(3, 30, 3.0))
    rows = report(client, {"group_by": dim})
    assert [r["group"] for r in rows] == [{dim: "a"}, {dim: "b"}]
    assert all(r["bucket"] is None for r in rows)
    assert rows[0]["count_runs"] == 1
    assert rows[0]["sum_cost"] == 2.0
    assert rows[1]["count_runs"] == 2
    assert rows[1]["sum_cost"] == pytest.approx(4.0)
    assert rows[1]["avg_steps"] == 2.0
    assert rows[1]["avg_output_tokens"] == 20.0


def test_report_window_day(client):
    create(client, date="2025-03-02T23:59:59Z")
    create(client, date="2025-03-01T05:00:00Z")
    create(client, date="2025-03-01T18:30:00Z")
    rows = report(client, {"window": "day"})
    assert [(r["bucket"], r["count_runs"]) for r in rows] == [
        ("2025-03-01T00:00:00Z", 2),
        ("2025-03-02T00:00:00Z", 1),
    ]
    assert all(r["group"] is None for r in rows)


def test_report_window_month(client):
    create(client, date="2025-02-28T23:00:00Z")
    create(client, date="2025-03-15T10:00:00Z")
    create(client, date="2025-03-31T23:59:59Z")
    rows = report(client, {"window": "month"})
    assert [(r["bucket"], r["count_runs"]) for r in rows] == [
        ("2025-02-01T00:00:00Z", 1),
        ("2025-03-01T00:00:00Z", 2),
    ]


def test_report_window_week_iso_monday(client):
    # 2025-10-15 is a Wednesday, 2025-10-19 a Sunday -> week starting Monday 2025-10-13
    create(client, date="2025-10-15T12:00:00Z")
    create(client, date="2025-10-19T23:00:00Z")
    # 2025-10-20 is a Monday -> new week
    create(client, date="2025-10-20T00:00:00Z")
    rows = report(client, {"window": "week"})
    assert [(r["bucket"], r["count_runs"]) for r in rows] == [
        ("2025-10-13T00:00:00Z", 2),
        ("2025-10-20T00:00:00Z", 1),
    ]


def test_report_window_and_group_sorting(client):
    create(client, date="2025-03-02T00:00:00Z", model="a")
    create(client, date="2025-03-01T00:00:00Z", model="z")
    create(client, date="2025-03-01T00:00:00Z", model="b")
    create(client, date="2025-03-02T00:00:00Z", model="c")
    rows = report(client, {"window": "day", "group_by": "model"})
    assert [(r["bucket"], r["group"]["model"]) for r in rows] == [
        ("2025-03-01T00:00:00Z", "b"),
        ("2025-03-01T00:00:00Z", "z"),
        ("2025-03-02T00:00:00Z", "a"),
        ("2025-03-02T00:00:00Z", "c"),
    ]


def test_report_filters(client):
    create(client, task="t1", framework="f1", date="2025-03-01T00:00:00Z",
           trajectory=simple_traj(content="needle"))
    create(client, task="t1", framework="f2", date="2025-03-01T00:00:00Z",
           trajectory=simple_traj(content="needle"))
    create(client, task="t1", framework="f1", date="2025-04-01T00:00:00Z",
           trajectory=simple_traj(content="needle"))
    create(client, task="t1", framework="f1", date="2025-03-01T00:00:00Z",
           trajectory=simple_traj(content="hay"))
    rows = report(client, {"framework": "f1", "start": "2025-03-01T00:00:00Z",
                           "end": "2025-04-01T00:00:00Z", "q": "NEEDLE"})
    assert len(rows) == 1
    assert rows[0]["count_runs"] == 1


def test_report_sum_cost_full_precision(client):
    create(client, trajectory=simple_traj(1, 1, 0.123456789))
    row = report(client)[0]
    assert row["sum_cost"] == 0.123456789


@pytest.mark.parametrize("params", [
    {"group_by": "framework"},
    {"group_by": "bogus"},
    {"window": "year"},
    {"window": "Day"},
    {"start": "yesterday"},
])
def test_report_invalid_query(client, params):
    r = client.get("/reports?" + q(params))
    assert_error(r, 400, "INVALID_QUERY")
