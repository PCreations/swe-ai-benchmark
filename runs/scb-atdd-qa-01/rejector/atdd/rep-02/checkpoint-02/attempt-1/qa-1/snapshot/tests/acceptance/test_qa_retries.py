"""QA round 1: a row must be failed after the third 5xx failure.

Spec: "If a request receives an HTTP 5xx, retry it up to 3 times. After the
third failure, treat that row as failed, emit null output for it". QA's
scenario has the server fail three times and then succeed; the row must still
be reported as failed (null output), i.e. no fourth request is made.
"""
from conftest import base_task, run_cli


def test_row_failed_after_third_5xx_even_if_fourth_would_succeed(tmp_path, server):
    server.script["broken"] = [500, 500, 500, "This is a mock response."]
    server.script["ok"] = ["This is a mock response."]
    task = base_task(server.url)
    del task["evaluation"]
    rows = [{"question": "broken"}, {"question": "ok"}]
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 0, res.stderr
    r0, r1 = res.rows
    assert r0["input"] == rows[0]
    assert r0["output"] is None
    assert r0["result"]["extracted_answer"] is None
    assert r0["result"]["attempts"] == 1
    assert r1["output"] == {"solution": "This is a mock response."}
    assert len(server.requests_for("broken")) == 3
    s = res.summary
    assert s["total"] == 2
    assert s["failed"] == 1
    assert s["passed"] == 1
    assert s["total_api_calls"] == 4


def test_mixed_5xx_codes_fail_after_third_with_evaluation(tmp_path, server):
    server.script["q"] = [502, 503, 500, "#### 7"]
    task = base_task(server.url)
    res = run_cli(tmp_path, task, [{"question": "q", "answer": "7"}])
    assert res.returncode == 0, res.stderr
    (r0,) = res.rows
    assert r0["output"] is None
    assert r0["result"]["passed"] is False
    assert r0["result"]["extracted_answer"] is None
    assert len(server.requests_for("q")) == 3
    s = res.summary
    assert s["failed"] == 1
    assert s["passed"] == 0
    assert s["total_api_calls"] == 3
