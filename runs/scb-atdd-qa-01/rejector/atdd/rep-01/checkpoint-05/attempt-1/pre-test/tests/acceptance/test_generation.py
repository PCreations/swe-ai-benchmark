"""Acceptance tests for greedy / sample / rejection generation, output and summary."""

import json

from conftest import Reply, make_config, user_prompt, system_prompt

EM = {"type": "exact_match", "answer_field": "answer", "extract": "last_number"}


def answer_bot(table):
    """Reply with table[user_prompt] (a string or list indexed by call)."""
    def h(body, idx):
        v = table[user_prompt(body)]
        if isinstance(v, list):
            v = v[min(idx, len(v) - 1)]
        return v if isinstance(v, Reply) else Reply(v)
    return h


def test_greedy_basic_row_shape_and_request(server, run):
    server.handler = lambda body, idx: Reply("2 + 3 = 5\n#### 5", prompt_tokens=30,
                                             completion_tokens=10, finish_reason="stop")
    cfg = make_config(server.url, scheme="greedy", max_tokens=256, evaluation=EM,
                      model="gpt-4", system="Solve the math problem. Final answer after ####.")
    row = {"question": "What is 2 + 3?", "answer": "5"}
    r = run(cfg, [row])
    assert r.returncode == 0, r.stderr
    rows = r.rows
    assert len(rows) == 1
    out = rows[0]
    assert out["input"] == row
    assert out["output"] == {"solution": "2 + 3 = 5\n#### 5"}
    assert out["result"] == {"passed": True, "extracted_answer": "5", "attempts": 1}
    meta = out["meta"]
    assert isinstance(meta, dict)
    assert meta["model"] == "gpt-4"
    assert meta["prompt_tokens"] == 30
    assert meta["completion_tokens"] == 10
    assert meta["total_tokens"] == 40
    assert meta["finish_reason"] == "stop"
    assert isinstance(meta["latency_ms"], (int, float)) and meta["latency_ms"] >= 0

    assert len(server.requests) == 1
    req = server.requests[0]
    assert req["path"] == "/v1/chat/completions"
    body = req["body"]
    assert body["model"] == "gpt-4"
    assert body["max_tokens"] == 256
    assert body["temperature"] == 0.0
    assert body["messages"] == [
        {"role": "system", "content": "Solve the math problem. Final answer after ####."},
        {"role": "user", "content": "What is 2 + 3?"},
    ]


def test_greedy_forces_temperature_zero(server, run):
    server.handler = lambda body, idx: Reply("#### 1")
    cfg = make_config(server.url, scheme="greedy", temperature=0.9, n=5, evaluation=EM)
    r = run(cfg, [{"question": "q", "answer": "1"}])
    assert r.returncode == 0, r.stderr
    assert len(server.requests) == 1
    assert server.requests[0]["body"]["temperature"] == 0.0
    assert r.rows[0]["result"]["attempts"] == 1


def test_sample_uses_temperature_and_ignores_n(server, run):
    server.handler = lambda body, idx: Reply("#### 2")
    cfg = make_config(server.url, scheme="sample", temperature=0.7, n=4, evaluation=EM)
    r = run(cfg, [{"question": "q", "answer": "1"}])
    assert r.returncode == 0, r.stderr
    assert len(server.requests) == 1
    assert server.requests[0]["body"]["temperature"] == 0.7
    out = r.rows[0]
    assert out["result"] == {"passed": False, "extracted_answer": "2", "attempts": 1}
    # a failed evaluation in sample mode still keeps the output
    assert out["output"] == {"solution": "#### 2"}
    assert isinstance(out["meta"], dict)


def test_placeholders_in_system_and_user_prompts(server, run):
    server.handler = lambda body, idx: Reply("fine")
    cfg = make_config(server.url, system="You are an expert in {topic}.",
                      user="Topic: {topic}. Question: {question}")
    r = run(cfg, [{"topic": "geometry", "question": "area of unit square?", "extra": 1}])
    assert r.returncode == 0, r.stderr
    body = server.requests[0]["body"]
    assert system_prompt(body) == "You are an expert in geometry."
    assert user_prompt(body) == "Topic: geometry. Question: area of unit square?"


def test_no_evaluation_passed_null_and_summary(server, run):
    server.handler = lambda body, idx: Reply("hello " + user_prompt(body),
                                             prompt_tokens=7, completion_tokens=3)
    cfg = make_config(server.url, scheme="greedy", evaluation=None, output_field="reply")
    rows = [{"question": "a"}, {"question": "b"}]
    r = run(cfg, rows)
    assert r.returncode == 0, r.stderr
    out = r.rows
    assert [o["input"] for o in out] == rows
    for o, q in zip(out, ["a", "b"]):
        assert o["output"] == {"reply": "hello " + q}
        assert o["result"]["passed"] is None
        assert o["result"]["extracted_answer"] is None
        assert o["result"]["attempts"] == 1
    s = r.summary
    assert s["total"] == 2
    assert s["passed"] == 2
    assert s["failed"] == 0
    assert s["total_api_calls"] == 2
    assert s["total_prompt_tokens"] == 14
    assert s["total_completion_tokens"] == 6


def test_output_order_preserved_with_out_of_order_completion(server, run):
    n = 8

    def h(body, idx):
        i = int(user_prompt(body))
        # earlier rows finish later
        return Reply("#### %d" % i, delay=0.05 * (n - i))
    server.handler = h
    cfg = make_config(server.url, evaluation=EM, rpm=6000)
    rows = [{"question": str(i), "answer": str(i)} for i in range(n)]
    r = run(cfg, rows)
    assert r.returncode == 0, r.stderr
    out = r.rows
    assert [o["input"] for o in out] == rows
    assert [o["output"]["solution"] for o in out] == ["#### %d" % i for i in range(n)]
    assert all(o["result"]["passed"] is True for o in out)


def test_summary_fields_and_counts(server, run):
    server.handler = answer_bot({
        "q1": Reply("#### 1", prompt_tokens=11, completion_tokens=4),
        "q2": Reply("#### 9", prompt_tokens=12, completion_tokens=5),
        "q3": Reply("#### 3", prompt_tokens=13, completion_tokens=6),
    })
    cfg = make_config(server.url, evaluation=EM)
    rows = [{"question": "q1", "answer": "1"}, {"question": "q2", "answer": "2"},
            {"question": "q3", "answer": "3"}]
    r = run(cfg, rows)
    assert r.returncode == 0, r.stderr
    s = r.summary
    for key in ("total", "passed", "failed", "total_prompt_tokens",
                "total_completion_tokens", "total_api_calls",
                "elapsed_seconds", "throughput_rpm"):
        assert key in s, key
    assert s["total"] == 3
    assert s["passed"] == 2
    assert s["failed"] == 1
    assert s["total_prompt_tokens"] == 36
    assert s["total_completion_tokens"] == 15
    assert s["total_api_calls"] == 3
    assert isinstance(s["elapsed_seconds"], (int, float)) and s["elapsed_seconds"] >= 0
    assert isinstance(s["throughput_rpm"], (int, float)) and s["throughput_rpm"] >= 0
    assert round(s["elapsed_seconds"], 1) == s["elapsed_seconds"]
    assert round(s["throughput_rpm"], 1) == s["throughput_rpm"]


def test_output_file_overwritten(server, run, tmp_path):
    (tmp_path / "out.jsonl").write_text('{"stale": true}\n' * 5)
    server.handler = lambda body, idx: Reply("x")
    r = run(make_config(server.url), [{"question": "only"}])
    assert r.returncode == 0, r.stderr
    assert len(r.rows) == 1
    assert r.rows[0]["input"] == {"question": "only"}


# ---------------------------------------------------------------- rejection

def test_rejection_keeps_first_passing_attempt(server, run):
    server.handler = answer_bot({
        "q": ["#### 1", "#### 2", "#### 42", "#### 42"],
    })
    cfg = make_config(server.url, scheme="rejection", temperature=0.8, n=5, evaluation=EM)
    r = run(cfg, [{"question": "q", "answer": "42"}])
    assert r.returncode == 0, r.stderr
    o = r.rows[0]
    assert o["output"] == {"solution": "#### 42"}
    assert o["result"] == {"passed": True, "extracted_answer": "42", "attempts": 3}
    assert isinstance(o["meta"], list) and len(o["meta"]) == 3
    for m in o["meta"]:
        assert m["model"] == "mock-model"
        assert "latency_ms" in m and "finish_reason" in m
    assert len(server.requests) == 3
    assert all(req["body"]["temperature"] == 0.8 for req in server.requests)
    assert r.summary["total_api_calls"] == 3
    assert r.summary["passed"] == 1


def test_rejection_first_attempt_passes(server, run):
    server.handler = answer_bot({"q": "#### 7"})
    cfg = make_config(server.url, scheme="rejection", temperature=0.5, n=4, evaluation=EM)
    r = run(cfg, [{"question": "q", "answer": "7"}])
    assert r.returncode == 0, r.stderr
    o = r.rows[0]
    assert o["result"] == {"passed": True, "extracted_answer": "7", "attempts": 1}
    assert o["output"] == {"solution": "#### 7"}
    assert isinstance(o["meta"], dict)
    assert len(server.requests) == 1


def test_rejection_all_attempts_fail(server, run):
    server.handler = answer_bot({"q": "#### 0"})
    cfg = make_config(server.url, scheme="rejection", temperature=1.0, n=5, evaluation=EM)
    r = run(cfg, [{"question": "q", "answer": "42"}])
    assert r.returncode == 0, r.stderr
    o = r.rows[0]
    assert o["input"] == {"question": "q", "answer": "42"}
    assert o["output"] is None
    assert o["result"] == {"passed": False, "extracted_answer": None, "attempts": 5}
    assert isinstance(o["meta"], list) and len(o["meta"]) == 5
    assert len(server.requests) == 5
    s = r.summary
    assert s["total"] == 1 and s["passed"] == 0 and s["failed"] == 1
    assert s["total_api_calls"] == 5


def test_rejection_mixed_rows_api_calls(server, run):
    server.handler = answer_bot({
        "a": ["#### 1"],                          # pass on 1
        "b": ["#### 0", "#### 2"],                # pass on 2
        "c": ["#### 0", "#### 0", "#### 0"],      # fail all 3
    })
    cfg = make_config(server.url, scheme="rejection", temperature=0.9, n=3, evaluation=EM)
    rows = [{"question": "a", "answer": "1"}, {"question": "b", "answer": "2"},
            {"question": "c", "answer": "3"}]
    r = run(cfg, rows)
    assert r.returncode == 0, r.stderr
    out = r.rows
    assert [o["result"]["attempts"] for o in out] == [1, 2, 3]
    assert [o["result"]["passed"] for o in out] == [True, True, False]
    assert out[2]["output"] is None
    s = r.summary
    assert s["total_api_calls"] == 6
    assert s["passed"] == 2 and s["failed"] == 1


# ---------------------------------------------------------------- overrides

def test_cli_overrides(server, run):
    server.handler = answer_bot({"q": ["#### 0", "#### 5"]})
    cfg = make_config("http://127.0.0.1:9/never-used", scheme="greedy", max_tokens=100,
                      model="cfg-model", evaluation=EM, rpm=10)
    r = run(cfg, [{"question": "q", "answer": "5"}], extra_args=[
        "--api-url", server.url, "--model", "cli-model", "--rpm", "600",
        "--max-tokens", "33", "--scheme", "rejection", "--temperature", "0.6",
        "--n", "2"])
    assert r.returncode == 0, r.stderr
    assert len(server.requests) == 2
    for req in server.requests:
        assert req["body"]["model"] == "cli-model"
        assert req["body"]["max_tokens"] == 33
        assert req["body"]["temperature"] == 0.6
    o = r.rows[0]
    assert o["result"]["attempts"] == 2
    assert o["result"]["passed"] is True
    assert all(m["model"] == "cli-model" for m in o["meta"])


def test_cli_scheme_override_to_greedy_forces_zero_temperature(server, run):
    server.handler = lambda body, idx: Reply("#### 0")
    cfg = make_config(server.url, scheme="rejection", temperature=0.9, n=4, evaluation=EM)
    r = run(cfg, [{"question": "q", "answer": "1"}], extra_args=["--scheme", "greedy"])
    assert r.returncode == 0, r.stderr
    assert len(server.requests) == 1
    assert server.requests[0]["body"]["temperature"] == 0.0
    assert r.rows[0]["result"]["attempts"] == 1
    assert r.rows[0]["result"]["passed"] is False
