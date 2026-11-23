"""Acceptance tests for greedy / sample / rejection generation and evaluation."""
from conftest import (
    COMPLETION_TOKENS,
    PROMPT_TOKENS,
    base_task,
    run_cli,
)


META_KEYS = {
    "model",
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "latency_ms",
    "finish_reason",
}


def check_meta(meta, model="gpt-4"):
    assert isinstance(meta, dict)
    assert META_KEYS <= set(meta)
    assert meta["model"] == model
    assert meta["prompt_tokens"] == PROMPT_TOKENS
    assert meta["completion_tokens"] == COMPLETION_TOKENS
    assert meta["total_tokens"] == PROMPT_TOKENS + COMPLETION_TOKENS
    assert meta["finish_reason"] == "stop"
    assert isinstance(meta["latency_ms"], (int, float))
    assert meta["latency_ms"] >= 0


# ---------------------------------------------------------------- greedy


def test_greedy_exact_match_output_and_request(tmp_path, server):
    server.script["What is 2 + 3?"] = ["2 + 3 = 5\n#### 5"]
    server.script["What is 4 + 4?"] = ["4 + 4 = 9\n#### 9"]
    task = base_task(server.url)
    task["generation"] = {"scheme": "greedy", "temperature": 0.7, "max_tokens": 256, "n": 5}
    rows = [
        {"question": "What is 2 + 3?", "answer": "5"},
        {"question": "What is 4 + 4?", "answer": "8"},
    ]
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 0, res.stderr

    out = res.rows
    assert len(out) == 2
    r0, r1 = out
    assert r0["input"] == rows[0]
    assert r0["output"] == {"solution": "2 + 3 = 5\n#### 5"}
    assert r0["result"] == {"passed": True, "extracted_answer": "5", "attempts": 1}
    check_meta(r0["meta"])

    assert r1["input"] == rows[1]
    assert r1["output"] == {"solution": "4 + 4 = 9\n#### 9"}
    assert r1["result"] == {"passed": False, "extracted_answer": "9", "attempts": 1}
    check_meta(r1["meta"])

    # Request shape: greedy forces temperature 0, n ignored (1 call per row)
    assert len(server.requests) == 2
    assert all(p.rstrip("/") == "/v1/chat/completions" for p in server.paths)
    for body in server.requests:
        assert body["model"] == "gpt-4"
        assert body["temperature"] == 0.0
        assert body["max_tokens"] == 256
        assert body["messages"][0] == {
            "role": "system",
            "content": "Solve the math problem. Final answer after ####.",
        }
        assert body["messages"][1]["role"] == "user"
    users = sorted(b["messages"][1]["content"] for b in server.requests)
    assert users == ["What is 2 + 3?", "What is 4 + 4?"]

    s = res.summary
    assert s["total"] == 2
    assert s["passed"] == 1
    assert s["failed"] == 1
    assert s["total_prompt_tokens"] == 2 * PROMPT_TOKENS
    assert s["total_completion_tokens"] == 2 * COMPLETION_TOKENS
    assert s["total_api_calls"] == 2
    assert "elapsed_seconds" in s and "throughput_rpm" in s


def test_placeholders_render_multiple_fields(tmp_path, server):
    task = base_task(server.url)
    task["prompt"] = {
        "system": "You are a {role}.",
        "user": "Q: {question} (topic {topic})",
    }
    del task["evaluation"]
    rows = [{"question": "Hi?", "topic": "math", "role": "tutor"}]
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 0, res.stderr
    assert len(server.requests) == 1
    msgs = server.requests[0]["messages"]
    assert msgs[0] == {"role": "system", "content": "You are a tutor."}
    assert msgs[1] == {"role": "user", "content": "Q: Hi? (topic math)"}
    out = res.rows
    assert out[0]["output"] == {"solution": "Echo: Q: Hi? (topic math)"}


def test_extract_last_number_decimal(tmp_path, server):
    server.script["speed?"] = ["Distance 60 over 2 hours gives 30 then 12.5 mph"]
    task = base_task(server.url)
    rows = [{"question": "speed?", "answer": "12.5"}]
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 0, res.stderr
    r = res.rows[0]
    assert r["result"]["extracted_answer"] == "12.5"
    assert r["result"]["passed"] is True


def test_extract_last_line(tmp_path, server):
    server.script["capital?"] = ["Let me think.\nParis\n\n"]
    server.script["color?"] = ["Thinking\nblue\nred\n"]
    task = base_task(server.url)
    task["evaluation"] = {"type": "exact_match", "answer_field": "answer", "extract": "last_line"}
    rows = [
        {"question": "capital?", "answer": "Paris"},
        {"question": "color?", "answer": "blue"},
    ]
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 0, res.stderr
    r0, r1 = res.rows
    assert r0["result"]["extracted_answer"] == "Paris"
    assert r0["result"]["passed"] is True
    assert r1["result"]["extracted_answer"] == "red"
    assert r1["result"]["passed"] is False
    assert res.summary["passed"] == 1
    assert res.summary["failed"] == 1


def test_extract_full(tmp_path, server):
    server.script["say yes"] = ["yes"]
    server.script["say no"] = ["no thanks"]
    task = base_task(server.url)
    task["evaluation"] = {"type": "exact_match", "answer_field": "answer", "extract": "full"}
    rows = [
        {"question": "say yes", "answer": "yes"},
        {"question": "say no", "answer": "no"},
    ]
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 0, res.stderr
    r0, r1 = res.rows
    assert r0["result"]["passed"] is True
    assert r0["result"]["extracted_answer"] == "yes"
    assert r1["result"]["passed"] is False
    assert r1["result"]["extracted_answer"] == "no thanks"


def test_contains_evaluation(tmp_path, server):
    server.script["q1"] = ["The answer is clearly forty-two, I think."]
    server.script["q2"] = ["No idea."]
    task = base_task(server.url)
    task["evaluation"] = {"type": "contains", "answer_field": "answer"}
    rows = [
        {"question": "q1", "answer": "forty-two"},
        {"question": "q2", "answer": "forty-two"},
    ]
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 0, res.stderr
    r0, r1 = res.rows
    assert r0["result"]["passed"] is True
    assert r1["result"]["passed"] is False
    assert r0["output"] == {"solution": "The answer is clearly forty-two, I think."}
    assert res.summary["passed"] == 1
    assert res.summary["failed"] == 1


def test_regex_evaluation_without_answer_field(tmp_path, server):
    server.script["q1"] = ["blah\n#### 17"]
    server.script["q2"] = ["no marker here"]
    task = base_task(server.url)
    task["evaluation"] = {"type": "regex", "pattern": "####\\s*\\d+"}
    rows = [{"question": "q1"}, {"question": "q2"}]
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 0, res.stderr
    r0, r1 = res.rows
    assert r0["result"]["passed"] is True
    assert r1["result"]["passed"] is False
    assert res.summary["passed"] == 1
    assert res.summary["failed"] == 1


# ---------------------------------------------------------------- sample


def test_sample_without_evaluation(tmp_path, server):
    task = base_task(server.url)
    del task["evaluation"]
    task["generation"] = {"scheme": "sample", "temperature": 0.8, "max_tokens": 100, "n": 4}
    rows = [{"question": "a"}, {"question": "b"}, {"question": "c"}]
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 0, res.stderr

    out = res.rows
    assert [r["input"] for r in out] == rows
    for row, r in zip(rows, out):
        assert r["output"] == {"solution": "Echo: %s" % row["question"]}
        assert r["result"] == {"passed": None, "extracted_answer": None, "attempts": 1}
        check_meta(r["meta"])

    # n is ignored: one call per row
    assert len(server.requests) == 3
    for body in server.requests:
        assert body["temperature"] == 0.8
        assert body["max_tokens"] == 100

    s = res.summary
    assert s["total"] == 3
    assert s["passed"] == 3
    assert s["failed"] == 0
    assert s["total_api_calls"] == 3


def test_sample_with_evaluation(tmp_path, server):
    server.script["q"] = ["#### 3"]
    task = base_task(server.url)
    task["generation"] = {"scheme": "sample", "temperature": 1.0, "max_tokens": 50}
    rows = [{"question": "q", "answer": "3"}]
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 0, res.stderr
    r = res.rows[0]
    assert r["result"] == {"passed": True, "extracted_answer": "3", "attempts": 1}
    assert server.requests[0]["temperature"] == 1.0


# ---------------------------------------------------------------- rejection


def test_rejection_sampling(tmp_path, server):
    server.script["third"] = ["#### 1", "#### 2", "#### 42"]
    server.script["first"] = ["#### 7", "#### 99"]
    server.script["never"] = ["#### 0"]
    task = base_task(server.url)
    task["generation"] = {"scheme": "rejection", "temperature": 0.9, "max_tokens": 64, "n": 3}
    rows = [
        {"question": "third", "answer": "42"},
        {"question": "first", "answer": "7"},
        {"question": "never", "answer": "5"},
    ]
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 0, res.stderr
    r_third, r_first, r_never = res.rows

    assert r_third["input"] == rows[0]
    assert r_third["output"] == {"solution": "#### 42"}
    assert r_third["result"] == {"passed": True, "extracted_answer": "42", "attempts": 3}
    assert isinstance(r_third["meta"], list) and len(r_third["meta"]) == 3
    for m in r_third["meta"]:
        check_meta(m)

    assert r_first["output"] == {"solution": "#### 7"}
    assert r_first["result"] == {"passed": True, "extracted_answer": "7", "attempts": 1}
    assert isinstance(r_first["meta"], dict)
    check_meta(r_first["meta"])

    assert r_never["output"] is None
    assert r_never["result"] == {"passed": False, "extracted_answer": None, "attempts": 3}
    assert isinstance(r_never["meta"], list) and len(r_never["meta"]) == 3
    for m in r_never["meta"]:
        check_meta(m)

    # exactly the needed attempts, no extra calls after a pass
    assert len(server.requests_for("third")) == 3
    assert len(server.requests_for("first")) == 1
    assert len(server.requests_for("never")) == 3
    for body in server.requests:
        assert body["temperature"] == 0.9
        assert body["max_tokens"] == 64

    s = res.summary
    assert s["total"] == 3
    assert s["passed"] == 2
    assert s["failed"] == 1
    assert s["total_api_calls"] == 7
    assert s["total_prompt_tokens"] == 7 * PROMPT_TOKENS
    assert s["total_completion_tokens"] == 7 * COMPLETION_TOKENS


def test_rejection_n_override_from_cli(tmp_path, server):
    server.script["never"] = ["#### 0"]
    task = base_task(server.url)
    task["generation"] = {"scheme": "rejection", "temperature": 0.9, "max_tokens": 64, "n": 3}
    rows = [{"question": "never", "answer": "5"}]
    res = run_cli(tmp_path, task, rows, extra_args=["--n", "5"])
    assert res.returncode == 0, res.stderr
    r = res.rows[0]
    assert r["output"] is None
    assert r["result"]["attempts"] == 5
    assert len(r["meta"]) == 5
    assert len(server.requests_for("never")) == 5
    assert res.summary["total_api_calls"] == 5
    assert res.summary["failed"] == 1
    assert res.summary["passed"] == 0
