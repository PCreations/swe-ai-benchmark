from conftest import Reply, make_config, user_content


def test_rejection_third_attempt_passes(server, runner):
    # attempts 0,1 wrong; attempt 2 correct
    server.responder = lambda b, i: Reply(
        "#### 8" if i == 2 else f"#### {100 + i}",
        prompt_tokens=20, completion_tokens=5 + i)
    r = runner.run(make_config(server.url, scheme="rejection", n=3),
                   [{"question": "Sarah has 5 apples...", "answer": "8"}])
    assert r.code == 0, r.stderr
    row = r.rows[0]
    assert row["output"] == {"solution": "#### 8"}
    assert row["result"]["passed"] is True
    assert row["result"]["attempts"] == 3
    assert row["result"]["extracted_answer"] == "8"
    assert isinstance(row["meta"], list)
    assert len(row["meta"]) == 3
    assert [m["completion_tokens"] for m in row["meta"]] == [5, 6, 7]
    for m in row["meta"]:
        assert m["model"] == "test-model"
        assert m["prompt_tokens"] == 20
        assert m["finish_reason"] == "stop"
        assert m["latency_ms"] >= 0
    assert len(server.requests) == 3
    for body in server.requests:
        assert body["temperature"] == 0.7
    s = r.summary
    assert s["total_api_calls"] == 3
    assert s["passed"] == 1
    assert s["failed"] == 0
    assert s["total_prompt_tokens"] == 60
    assert s["total_completion_tokens"] == 18


def test_rejection_stops_at_first_pass(server, runner):
    server.responder = lambda b, i: Reply("#### 8")
    r = runner.run(make_config(server.url, scheme="rejection", n=5),
                   [{"question": "q", "answer": "8"}])
    assert r.code == 0, r.stderr
    row = r.rows[0]
    assert row["result"]["attempts"] == 1
    assert row["result"]["passed"] is True
    assert row["output"] == {"solution": "#### 8"}
    assert len(server.requests) == 1
    assert r.summary["total_api_calls"] == 1
    meta = row["meta"]
    if isinstance(meta, list):
        assert len(meta) == 1
        meta = meta[0]
    assert meta["model"] == "test-model"


def test_rejection_all_attempts_fail(server, runner):
    server.responder = lambda b, i: Reply(f"#### {i}")
    r = runner.run(make_config(server.url, scheme="rejection", n=5),
                   [{"question": "q", "answer": "42"}])
    assert r.code == 0, r.stderr
    row = r.rows[0]
    assert row["input"] == {"question": "q", "answer": "42"}
    assert row["output"] is None
    assert row["result"]["passed"] is False
    assert row["result"]["extracted_answer"] is None
    assert row["result"]["attempts"] == 5
    assert isinstance(row["meta"], list) and len(row["meta"]) == 5
    assert len(server.requests) == 5
    s = r.summary
    assert s["passed"] == 0
    assert s["failed"] == 1
    assert s["total_api_calls"] == 5


def test_rejection_multiple_rows_independent(server, runner):
    # row "a" passes on attempt 2, row "b" on attempt 1, row "c" never
    def resp(b, i):
        q = user_content(b)
        if q == "a":
            return Reply("#### 1" if i == 1 else "#### 0")
        if q == "b":
            return Reply("#### 2")
        return Reply("#### 0")

    server.responder = resp
    rows = [{"question": "a", "answer": "1"},
            {"question": "b", "answer": "2"},
            {"question": "c", "answer": "3"}]
    r = runner.run(make_config(server.url, scheme="rejection", n=4), rows)
    assert r.code == 0, r.stderr
    out = r.rows
    assert [o["input"] for o in out] == rows
    assert [o["result"]["attempts"] for o in out] == [2, 1, 4]
    assert [o["result"]["passed"] for o in out] == [True, True, False]
    assert out[0]["output"] == {"solution": "#### 1"}
    assert out[2]["output"] is None
    s = r.summary
    assert s["total_api_calls"] == 7
    assert s["passed"] == 2
    assert s["failed"] == 1


def test_rejection_with_contains(server, runner):
    server.responder = lambda b, i: Reply("Lyon" if i == 0 else "It is Paris")
    ev = {"type": "contains", "answer_field": "answer"}
    r = runner.run(make_config(server.url, scheme="rejection", n=3,
                               evaluation=ev),
                   [{"question": "capital?", "answer": "Paris"}])
    assert r.code == 0, r.stderr
    row = r.rows[0]
    assert row["result"]["attempts"] == 2
    assert row["output"] == {"solution": "It is Paris"}


def test_retry_on_5xx_then_success(server, runner):
    # first request for each prompt fails with 500, then succeeds
    server.responder = lambda b, i: Reply(status=500) if i == 0 else \
        Reply("#### 5")
    rows = [{"question": "x", "answer": "5"}, {"question": "y", "answer": "5"}]
    r = runner.run(make_config(server.url), rows)
    assert r.code == 0, r.stderr
    for row in r.rows:
        assert row["output"] == {"solution": "#### 5"}
        assert row["result"]["passed"] is True
        assert row["result"]["attempts"] == 1
        assert isinstance(row["meta"], dict)
    s = r.summary
    assert s["total_api_calls"] == 4
    assert s["passed"] == 2
    assert s["failed"] == 0


def test_retry_503_twice_then_success_sample(server, runner):
    server.responder = lambda b, i: Reply(status=503) if i < 2 else \
        Reply("#### 5")
    r = runner.run(make_config(server.url, scheme="sample"),
                   [{"question": "x", "answer": "5"}])
    assert r.code == 0, r.stderr
    row = r.rows[0]
    assert row["result"]["attempts"] == 1
    assert row["result"]["passed"] is True
    assert r.summary["total_api_calls"] == 3


def test_persistent_5xx_row_fails_and_others_continue(server, runner):
    def resp(b, i):
        if user_content(b) == "bad":
            return Reply(status=500)
        return Reply("#### 5")

    server.responder = resp
    rows = [{"question": "good1", "answer": "5"},
            {"question": "bad", "answer": "5"},
            {"question": "good2", "answer": "5"}]
    r = runner.run(make_config(server.url), rows)
    assert r.code == 0, r.stderr
    out = r.rows
    assert len(out) == 3
    assert [o["input"] for o in out] == rows
    assert out[0]["output"] == {"solution": "#### 5"}
    assert out[2]["output"] == {"solution": "#### 5"}
    assert out[1]["output"] is None
    assert out[1]["result"]["passed"] is not True
    bad_calls = server.per_prompt["bad"]
    # "retry up to 3 times": bounded, and more than a single try
    assert 3 <= bad_calls <= 4
    s = r.summary
    assert s["total"] == 3
    assert s["passed"] == 2
    assert s["failed"] == 1
    assert s["total_api_calls"] == 2 + bad_calls


def test_persistent_5xx_without_evaluation_counts_failed(server, runner):
    server.responder = lambda b, i: Reply(status=502) \
        if user_content(b) == "bad" else Reply("hi")
    rows = [{"question": "ok"}, {"question": "bad"}]
    r = runner.run(make_config(server.url, evaluation=None), rows)
    assert r.code == 0, r.stderr
    out = r.rows
    assert out[0]["output"] == {"solution": "hi"}
    assert out[1]["output"] is None
    s = r.summary
    assert s["passed"] == 1
    assert s["failed"] == 1
