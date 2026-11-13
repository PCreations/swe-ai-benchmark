import json
import time

import pytest

from conftest import base_task, parse_summary, read_jsonl, run_tool, user_msg


def static_responder(mapping, default="no idea"):
    def responder(body, srv):
        q = user_msg(body)
        v = mapping.get(q, default)
        if isinstance(v, tuple):
            return 200, v[0], v[1]
        return 200, v, None

    return responder


class _NoServer:
    url = "http://127.0.0.1:9"  # validation must fail before any request


# ---------------------------------------------------------------- greedy


def test_greedy_basic_output_request_and_summary(tmp_path, make_server):
    srv = make_server(
        static_responder(
            {
                "What is 2 + 3?": ("2 + 3 = 5\n#### 5", {"prompt_tokens": 30, "completion_tokens": 10}),
                "What is 2 + 2?": ("2 + 2 = 5\n#### 5", {"prompt_tokens": 20, "completion_tokens": 7}),
            }
        )
    )
    task = base_task(srv.url)
    task["generation"] = {"scheme": "greedy", "temperature": 0.7, "max_tokens": 256, "n": 4}
    rows = [
        {"question": "What is 2 + 3?", "answer": "5"},
        {"question": "What is 2 + 2?", "answer": "4"},
    ]
    proc, out = run_tool(tmp_path, task, rows)
    assert proc.returncode == 0, proc.stderr

    # request contract
    assert len(srv.requests) == 2  # n ignored for greedy
    assert all(p == "/v1/chat/completions" for p in srv.paths)
    for body in srv.requests:
        assert body["model"] == "gpt-4"
        assert body["temperature"] == 0.0  # forced
        assert body["max_tokens"] == 256
        assert body["messages"][0] == {"role": "system", "content": "Solve. Answer after ####."}
        assert body["messages"][1]["role"] == "user"
    assert sorted(srv.user_contents()) == sorted(r["question"] for r in rows)

    res = read_jsonl(out)
    assert len(res) == 2
    r0, r1 = res
    assert r0["input"] == rows[0]
    assert r0["output"] == {"solution": "2 + 3 = 5\n#### 5"}
    assert r0["result"] == {"passed": True, "extracted_answer": "5", "attempts": 1}
    m = r0["meta"]
    assert isinstance(m, dict)
    assert m["model"] == "gpt-4"
    assert m["prompt_tokens"] == 30
    assert m["completion_tokens"] == 10
    assert m["total_tokens"] == 40
    assert m["finish_reason"] == "stop"
    assert isinstance(m["latency_ms"], (int, float)) and m["latency_ms"] >= 0

    assert r1["input"] == rows[1]
    assert r1["output"] == {"solution": "2 + 2 = 5\n#### 5"}
    assert r1["result"] == {"passed": False, "extracted_answer": "5", "attempts": 1}

    s = parse_summary(proc.stdout)
    assert s["total"] == 2
    assert s["passed"] == 1
    assert s["failed"] == 1
    assert s["total_prompt_tokens"] == 50
    assert s["total_completion_tokens"] == 17
    assert s["total_api_calls"] == 2
    assert isinstance(s["elapsed_seconds"], (int, float))
    assert isinstance(s["throughput_rpm"], (int, float))
    if s["elapsed_seconds"] > 0:
        assert s["elapsed_seconds"] == round(s["elapsed_seconds"], 1)
        assert s["throughput_rpm"] == round(s["throughput_rpm"], 1)


def test_prompt_templates_render_fields(tmp_path, make_server):
    srv = make_server(static_responder({}, default="#### 1"))
    task = base_task(srv.url)
    task["prompt"] = {"system": "You are {role}.", "user": "Q: {question} (topic {topic})"}
    rows = [{"question": "x?", "topic": "math", "role": "tutor", "answer": "1"}]
    proc, out = run_tool(tmp_path, task, rows)
    assert proc.returncode == 0, proc.stderr
    msgs = srv.requests[0]["messages"]
    assert msgs[0] == {"role": "system", "content": "You are tutor."}
    assert msgs[1] == {"role": "user", "content": "Q: x? (topic math)"}
    assert read_jsonl(out)[0]["result"]["passed"] is True


def test_output_order_preserved_and_file_overwritten(tmp_path, make_server):
    def responder(body, srv):
        q = user_msg(body)
        i = int(q.split()[-1])
        # earlier rows take longer so completions arrive out of order
        time.sleep(0.05 * (10 - i))
        return 200, "#### %d" % i, None

    srv = make_server(responder)
    rows = [{"question": "row %d" % i, "answer": str(i)} for i in range(10)]
    (tmp_path / "results.jsonl").write_text("garbage\n" * 50)
    proc, out = run_tool(tmp_path, base_task(srv.url), rows)
    assert proc.returncode == 0, proc.stderr
    res = read_jsonl(out)
    assert [r["input"] for r in res] == rows
    assert [r["output"]["solution"] for r in res] == ["#### %d" % i for i in range(10)]
    assert all(r["result"]["passed"] is True for r in res)
    assert parse_summary(proc.stdout)["passed"] == 10


# ---------------------------------------------------------------- sample


def test_sample_uses_temperature_and_ignores_n(tmp_path, make_server):
    srv = make_server(static_responder({}, default="#### 3"))
    task = base_task(srv.url)
    task["generation"] = {"scheme": "sample", "temperature": 0.8, "max_tokens": 32, "n": 5}
    rows = [{"question": "a", "answer": "3"}, {"question": "b", "answer": "4"}]
    proc, out = run_tool(tmp_path, task, rows)
    assert proc.returncode == 0, proc.stderr
    assert len(srv.requests) == 2
    assert all(b["temperature"] == 0.8 for b in srv.requests)
    assert all(b["max_tokens"] == 32 for b in srv.requests)
    res = read_jsonl(out)
    assert [r["result"]["attempts"] for r in res] == [1, 1]
    assert [r["result"]["passed"] for r in res] == [True, False]
    assert isinstance(res[0]["meta"], dict)
    s = parse_summary(proc.stdout)
    assert (s["passed"], s["failed"], s["total_api_calls"]) == (1, 1, 2)


def test_no_evaluation_passed_null(tmp_path, make_server):
    srv = make_server(static_responder({}, default="hello #### 9"))
    task = base_task(srv.url)
    del task["evaluation"]
    task["output_field"] = "reply"
    rows = [{"question": "a"}, {"question": "b"}, {"question": "c"}]
    proc, out = run_tool(tmp_path, task, rows)
    assert proc.returncode == 0, proc.stderr
    res = read_jsonl(out)
    for r, row in zip(res, rows):
        assert r["input"] == row
        assert r["output"] == {"reply": "hello #### 9"}
        assert r["result"]["passed"] is None
        assert r["result"]["extracted_answer"] is None
        assert r["result"]["attempts"] == 1
    s = parse_summary(proc.stdout)
    assert s["total"] == 3
    assert s["passed"] == 3
    assert s["failed"] == 0


# ---------------------------------------------------------------- rejection


def rejection_responder(body, srv):
    """question 'pass@K' passes on the K-th attempt (K=0 never passes)."""
    q = user_msg(body)
    k = int(q.split("@")[1])
    c = srv.bump(q)
    if k and c >= k:
        return 200, "attempt %d\n#### 42" % c, {"prompt_tokens": 10, "completion_tokens": c}
    return 200, "attempt %d\n#### 7" % c, {"prompt_tokens": 10, "completion_tokens": c}


def rejection_task(url, n):
    task = base_task(url)
    task["generation"] = {"scheme": "rejection", "temperature": 0.9, "max_tokens": 64, "n": n}
    return task


def test_rejection_third_attempt_passes(tmp_path, make_server):
    srv = make_server(rejection_responder)
    rows = [{"question": "pass@3", "answer": "42"}]
    proc, out = run_tool(tmp_path, rejection_task(srv.url, 3), rows)
    assert proc.returncode == 0, proc.stderr
    assert len(srv.requests) == 3
    assert all(b["temperature"] == 0.9 for b in srv.requests)
    r = read_jsonl(out)[0]
    assert r["output"] == {"solution": "attempt 3\n#### 42"}
    assert r["result"] == {"passed": True, "extracted_answer": "42", "attempts": 3}
    assert isinstance(r["meta"], list) and len(r["meta"]) == 3
    for m in r["meta"]:
        assert m["model"] == "gpt-4"
        assert "latency_ms" in m and "finish_reason" in m
    assert sorted(m["completion_tokens"] for m in r["meta"]) == [1, 2, 3]
    s = parse_summary(proc.stdout)
    assert s["total_api_calls"] == 3
    assert s["passed"] == 1 and s["failed"] == 0
    assert s["total_prompt_tokens"] == 30
    assert s["total_completion_tokens"] == 6


def test_rejection_stops_at_first_pass(tmp_path, make_server):
    srv = make_server(rejection_responder)
    rows = [{"question": "pass@1", "answer": "42"}, {"question": "pass@2", "answer": "42"}]
    proc, out = run_tool(tmp_path, rejection_task(srv.url, 5), rows)
    assert proc.returncode == 0, proc.stderr
    res = read_jsonl(out)
    assert res[0]["result"]["attempts"] == 1
    assert res[0]["result"]["passed"] is True
    assert res[1]["result"]["attempts"] == 2
    assert res[1]["output"] == {"solution": "attempt 2\n#### 42"}
    assert isinstance(res[1]["meta"], list) and len(res[1]["meta"]) == 2
    assert len(srv.requests) == 3
    assert parse_summary(proc.stdout)["total_api_calls"] == 3


def test_rejection_all_attempts_fail(tmp_path, make_server):
    srv = make_server(rejection_responder)
    rows = [{"question": "pass@0", "answer": "42"}, {"question": "pass@1", "answer": "42"}]
    proc, out = run_tool(tmp_path, rejection_task(srv.url, 5), rows)
    assert proc.returncode == 0, proc.stderr
    res = read_jsonl(out)
    r = res[0]
    assert r["input"] == rows[0]
    assert r["output"] is None
    assert r["result"] == {"passed": False, "extracted_answer": None, "attempts": 5}
    assert isinstance(r["meta"], list) and len(r["meta"]) == 5
    assert res[1]["result"]["passed"] is True
    s = parse_summary(proc.stdout)
    assert s["total"] == 2 and s["passed"] == 1 and s["failed"] == 1
    assert s["total_api_calls"] == 6


def test_rejection_requires_evaluation(tmp_path, make_server):
    srv = _NoServer()
    task = rejection_task(srv.url, 3)
    del task["evaluation"]
    proc, _ = run_tool(tmp_path, task, [{"question": "pass@1", "answer": "42"}])
    assert proc.returncode == 1
    assert proc.stderr.strip()


# ---------------------------------------------------------------- evaluation


def test_contains_evaluation(tmp_path, make_server):
    srv = make_server(static_responder({"cap?": "The capital is Paris, France.", "cap2?": "It is Rome."}))
    task = base_task(srv.url)
    task["evaluation"] = {"type": "contains", "answer_field": "answer"}
    rows = [{"question": "cap?", "answer": "Paris"}, {"question": "cap2?", "answer": "Madrid"}]
    proc, out = run_tool(tmp_path, task, rows)
    assert proc.returncode == 0, proc.stderr
    res = read_jsonl(out)
    assert [r["result"]["passed"] for r in res] == [True, False]


def test_regex_evaluation_without_answer_field(tmp_path, make_server):
    srv = make_server(static_responder({"a": "Result: ANSWER-123 done", "b": "nothing here"}))
    task = base_task(srv.url)
    task["evaluation"] = {"type": "regex", "pattern": "ANSWER-[0-9]+"}
    rows = [{"question": "a"}, {"question": "b"}]
    proc, out = run_tool(tmp_path, task, rows)
    assert proc.returncode == 0, proc.stderr
    res = read_jsonl(out)
    assert [r["result"]["passed"] for r in res] == [True, False]
    s = parse_summary(proc.stdout)
    assert s["passed"] == 1 and s["failed"] == 1


def test_exact_match_last_number_decimal(tmp_path, make_server):
    srv = make_server(static_responder({"a": "Speed is 12 then 3.75 units", "b": "first 10, finally 20"}))
    rows = [{"question": "a", "answer": "3.75"}, {"question": "b", "answer": "10"}]
    proc, out = run_tool(tmp_path, base_task(srv.url), rows)
    assert proc.returncode == 0, proc.stderr
    res = read_jsonl(out)
    assert res[0]["result"]["extracted_answer"] == "3.75"
    assert res[0]["result"]["passed"] is True
    assert res[1]["result"]["extracted_answer"] == "20"
    assert res[1]["result"]["passed"] is False


def test_exact_match_last_line(tmp_path, make_server):
    srv = make_server(static_responder({"a": "thinking...\nmore\nblue\n\n", "b": "red\ngreen"}))
    task = base_task(srv.url)
    task["evaluation"] = {"type": "exact_match", "answer_field": "answer", "extract": "last_line"}
    rows = [{"question": "a", "answer": "blue"}, {"question": "b", "answer": "red"}]
    proc, out = run_tool(tmp_path, task, rows)
    assert proc.returncode == 0, proc.stderr
    res = read_jsonl(out)
    assert res[0]["result"]["extracted_answer"] == "blue"
    assert res[0]["result"]["passed"] is True
    assert res[1]["result"]["extracted_answer"] == "green"
    assert res[1]["result"]["passed"] is False


def test_exact_match_full(tmp_path, make_server):
    srv = make_server(static_responder({"a": "Paris", "b": "Paris is the answer"}))
    task = base_task(srv.url)
    task["evaluation"] = {"type": "exact_match", "answer_field": "answer", "extract": "full"}
    rows = [{"question": "a", "answer": "Paris"}, {"question": "b", "answer": "Paris"}]
    proc, out = run_tool(tmp_path, task, rows)
    assert proc.returncode == 0, proc.stderr
    res = read_jsonl(out)
    assert res[0]["result"] == {"passed": True, "extracted_answer": "Paris", "attempts": 1}
    assert res[1]["result"]["passed"] is False
    assert res[1]["result"]["extracted_answer"] == "Paris is the answer"


# ---------------------------------------------------------------- retries


def flaky_responder(body, srv):
    """question 'fail@K': first K calls return 500."""
    q = user_msg(body)
    k = int(q.split("@")[1])
    c = srv.bump(q)
    if c <= k:
        return 500, None, None
    return 200, "#### 1", None


def test_5xx_retry_then_success(tmp_path, make_server):
    srv = make_server(flaky_responder)
    rows = [{"question": "fail@2", "answer": "1"}, {"question": "fail@0", "answer": "1"}]
    proc, out = run_tool(tmp_path, base_task(srv.url), rows)
    assert proc.returncode == 0, proc.stderr
    res = read_jsonl(out)
    assert res[0]["output"] == {"solution": "#### 1"}
    assert res[0]["result"] == {"passed": True, "extracted_answer": "1", "attempts": 1}
    assert isinstance(res[0]["meta"], dict)
    assert res[1]["result"]["passed"] is True
    s = parse_summary(proc.stdout)
    assert s["total_api_calls"] == 4
    assert s["passed"] == 2 and s["failed"] == 0


def test_5xx_persistent_failure_marks_row_failed(tmp_path, make_server):
    srv = make_server(flaky_responder)
    rows = [
        {"question": "fail@0", "answer": "1"},
        {"question": "fail@100", "answer": "1"},
        {"question": "fail@0", "answer": "1"},
    ]
    proc, out = run_tool(tmp_path, base_task(srv.url), rows)
    assert proc.returncode == 0, proc.stderr
    res = read_jsonl(out)
    assert len(res) == 3
    assert res[1]["input"] == rows[1]
    assert res[1]["output"] is None
    assert res[1]["result"]["passed"] is not True
    assert res[1]["result"]["extracted_answer"] is None
    assert res[0]["result"]["passed"] is True
    assert res[2]["result"]["passed"] is True
    failing_calls = srv.counters["fail@100"]
    assert failing_calls in (3, 4)
    s = parse_summary(proc.stdout)
    assert s["total"] == 3
    assert s["passed"] == 2
    assert s["failed"] == 1
    assert s["total_api_calls"] == 2 + failing_calls


# ---------------------------------------------------------------- CLI overrides


def test_cli_overrides(tmp_path, make_server):
    srv = make_server(rejection_responder)
    task = base_task("http://127.0.0.1:1")  # unreachable; overridden
    task["model"] = "config-model"
    task["rpm"] = 5
    task["generation"] = {"scheme": "greedy", "temperature": 0.0, "max_tokens": 10, "n": 1}
    rows = [{"question": "pass@0", "answer": "42"}]
    proc, out = run_tool(
        tmp_path,
        task,
        rows,
        extra_args=[
            "--api-url", srv.url,
            "--model", "override-model",
            "--rpm", "600",
            "--max-tokens", "99",
            "--scheme", "rejection",
            "--temperature", "0.5",
            "--n", "2",
        ],
    )
    assert proc.returncode == 0, proc.stderr
    assert len(srv.requests) == 2
    for b in srv.requests:
        assert b["model"] == "override-model"
        assert b["max_tokens"] == 99
        assert b["temperature"] == 0.5
    r = read_jsonl(out)[0]
    assert r["result"]["attempts"] == 2
    assert r["output"] is None
    assert all(m["model"] == "override-model" for m in r["meta"])


def test_cli_scheme_greedy_override_forces_zero_temperature(tmp_path, make_server):
    srv = make_server(static_responder({}, default="#### 1"))
    task = base_task(srv.url)
    task["generation"] = {"scheme": "sample", "temperature": 0.9, "max_tokens": 10, "n": 1}
    proc, _ = run_tool(tmp_path, task, [{"question": "a", "answer": "1"}], extra_args=["--scheme", "greedy"])
    assert proc.returncode == 0, proc.stderr
    assert srv.requests[0]["temperature"] == 0.0


# ---------------------------------------------------------------- errors


def test_missing_placeholder_field_row0(tmp_path, make_server):
    srv = make_server(static_responder({}, default="#### 1"))
    task = base_task(srv.url)
    del task["evaluation"]
    proc, _ = run_tool(tmp_path, task, [{"text": "hello"}])
    assert proc.returncode == 1
    assert "0" in proc.stderr
    assert "question" in proc.stderr


def test_missing_placeholder_field_later_row(tmp_path, make_server):
    srv = make_server(static_responder({}, default="#### 1"))
    task = base_task(srv.url)
    task["prompt"] = {"system": "sys", "user": "{question} / {context}"}
    del task["evaluation"]
    rows = [
        {"question": "a", "context": "c"},
        {"question": "b", "context": "c"},
        {"question": "c", "context": "c"},
        {"question": "d"},
    ]
    proc, _ = run_tool(tmp_path, task, rows)
    assert proc.returncode == 1
    assert "3" in proc.stderr
    assert "context" in proc.stderr


def test_missing_placeholder_in_system_prompt(tmp_path, make_server):
    srv = make_server(static_responder({}, default="#### 1"))
    task = base_task(srv.url)
    task["prompt"] = {"system": "Persona: {persona}", "user": "{question}"}
    del task["evaluation"]
    proc, _ = run_tool(tmp_path, task, [{"question": "q"}])
    assert proc.returncode == 1
    assert "persona" in proc.stderr


def test_missing_answer_field_in_row(tmp_path, make_server):
    srv = make_server(static_responder({}, default="#### 1"))
    rows = [{"question": "a", "answer": "1"}, {"question": "b"}]
    proc, _ = run_tool(tmp_path, base_task(srv.url), rows)
    assert proc.returncode == 1
    assert proc.stderr.strip()


def _gen(scheme, temperature=0.5, n=3):
    return {"scheme": scheme, "temperature": temperature, "max_tokens": 16, "n": n}


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda t: t.__setitem__("generation", _gen("sample", 0.0)), id="sample_zero_temp"),
        pytest.param(lambda t: t.__setitem__("generation", _gen("rejection", 0.0)), id="rejection_zero_temp"),
        pytest.param(lambda t: t.__setitem__("generation", _gen("beam")), id="unknown_scheme"),
        pytest.param(
            lambda t: t.__setitem__("evaluation", {"type": "exact_match", "extract": "last_number"}),
            id="exact_match_no_answer_field",
        ),
        pytest.param(lambda t: t.__setitem__("evaluation", {"type": "contains"}), id="contains_no_answer_field"),
        pytest.param(lambda t: t.__setitem__("evaluation", {"type": "regex"}), id="regex_no_pattern"),
        pytest.param(
            lambda t: t.__setitem__("evaluation", {"type": "fuzzy", "answer_field": "answer"}),
            id="unknown_eval_type",
        ),
    ],
)
def test_invalid_config_exits_1(tmp_path, make_server, mutate):
    srv = _NoServer()
    task = base_task(srv.url)
    mutate(task)
    proc, _ = run_tool(tmp_path, task, [{"question": "a", "answer": "1"}])
    assert proc.returncode == 1
    assert proc.stderr.strip()


def test_cli_override_invalid_sample_temperature(tmp_path, make_server):
    srv = _NoServer()
    proc, _ = run_tool(
        tmp_path, base_task(srv.url), [{"question": "a", "answer": "1"}],
        extra_args=["--scheme", "sample", "--temperature", "0"],
    )
    assert proc.returncode == 1
    assert proc.stderr.strip()


def test_missing_config_file(tmp_path):
    proc, _ = run_tool(tmp_path, None, [{"question": "a"}])
    assert proc.returncode == 1
    assert proc.stderr.strip()


def test_malformed_yaml(tmp_path):
    (tmp_path / "task.yaml").write_text("task: [unclosed\n  : :")
    proc, _ = run_tool(tmp_path, None, [{"question": "a"}])
    assert proc.returncode == 1
    assert proc.stderr.strip()


def test_malformed_input_jsonl(tmp_path, make_server):
    srv = make_server(static_responder({}, default="#### 1"))
    proc, _ = run_tool(
        tmp_path, base_task(srv.url), None, raw_input='{"question": "a", "answer": "1"}\n{not json\n'
    )
    assert proc.returncode == 1
    assert proc.stderr.strip()


def test_missing_input_file(tmp_path, make_server):
    import subprocess
    import sys

    from conftest import REJECTOR, write_config

    srv = make_server(static_responder({}, default="#### 1"))
    write_config(tmp_path / "task.yaml", base_task(srv.url))
    p = subprocess.run(
        [sys.executable, str(REJECTOR), "run", "--config", str(tmp_path / "task.yaml"),
         "--input", str(tmp_path / "nope.jsonl"), "--output", str(tmp_path / "o.jsonl")],
        capture_output=True, text=True, timeout=50,
    )
    assert p.returncode == 1
    assert p.stderr.strip()


# ---------------------------------------------------------------- throughput


def test_requests_are_concurrent(tmp_path, make_server):
    srv = make_server(static_responder({}, default="#### 1"), delay=0.5)
    task = base_task(srv.url)
    task["rpm"] = 600
    rows = [{"question": "q%d" % i, "answer": "1"} for i in range(20)]
    start = time.monotonic()
    proc, out = run_tool(tmp_path, task, rows)
    wall = time.monotonic() - start
    assert proc.returncode == 0, proc.stderr
    assert len(read_jsonl(out)) == 20
    assert len(srv.requests) == 20
    # sequential would take >= 10s; 600 rpm allows 10 req/s
    assert srv.max_in_flight >= 3
    assert wall < 8.0
    s = parse_summary(proc.stdout)
    assert s["total_api_calls"] == 20
    assert s["throughput_rpm"] > 150
