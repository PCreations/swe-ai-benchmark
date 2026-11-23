"""Acceptance tests for CLI overrides, validation, retries, concurrency and summary."""
import json

import pytest

from conftest import PROMPT_TOKENS, base_task, run_cli


# ---------------------------------------------------------------- overrides


def test_cli_overrides_replace_config(tmp_path, server):
    task = base_task("http://127.0.0.1:9", model="config-model")
    task["generation"] = {"scheme": "greedy", "max_tokens": 256}
    rows = [{"question": "q", "answer": "1"}]
    res = run_cli(
        tmp_path,
        task,
        rows,
        extra_args=[
            "--api-url", server.url,
            "--model", "override-model",
            "--max-tokens", "33",
            "--scheme", "sample",
            "--temperature", "0.6",
            "--rpm", "300",
        ],
    )
    assert res.returncode == 0, res.stderr
    assert len(server.requests) == 1
    body = server.requests[0]
    assert body["model"] == "override-model"
    assert body["max_tokens"] == 33
    assert body["temperature"] == 0.6
    r = res.rows[0]
    assert r["meta"]["model"] == "override-model"
    assert r["result"]["attempts"] == 1


def test_scheme_override_to_rejection(tmp_path, server):
    server.script["q"] = ["#### 0", "#### 1"]
    task = base_task(server.url)
    task["generation"] = {"scheme": "greedy", "temperature": 0.5, "max_tokens": 20, "n": 4}
    rows = [{"question": "q", "answer": "1"}]
    res = run_cli(tmp_path, task, rows, extra_args=["--scheme", "rejection"])
    assert res.returncode == 0, res.stderr
    r = res.rows[0]
    assert r["result"] == {"passed": True, "extracted_answer": "1", "attempts": 2}
    assert len(r["meta"]) == 2
    assert all(b["temperature"] == 0.5 for b in server.requests)


def test_output_file_is_overwritten(tmp_path, server):
    out = tmp_path / "output.jsonl"
    out.write_text('{"stale": 1}\n{"stale": 2}\n{"stale": 3}\n', encoding="utf-8")
    task = base_task(server.url)
    del task["evaluation"]
    res = run_cli(tmp_path, task, [{"question": "x"}])
    assert res.returncode == 0, res.stderr
    rows = res.rows
    assert len(rows) == 1
    assert rows[0]["input"] == {"question": "x"}


# ---------------------------------------------------------------- input errors


def test_missing_placeholder_field_row0(tmp_path, server):
    task = base_task(server.url)
    del task["evaluation"]
    res = run_cli(tmp_path, task, [{"text": "hello"}])
    assert res.returncode == 1
    assert "question" in res.stderr
    assert "0" in res.stderr


def test_missing_placeholder_field_later_row(tmp_path, server):
    task = base_task(server.url)
    del task["evaluation"]
    rows = [{"question": "a"}, {"question": "b"}, {"question": "c"}, {"prompt": "d"}]
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 1
    assert "question" in res.stderr
    assert "3" in res.stderr


def test_missing_system_placeholder_field(tmp_path, server):
    task = base_task(server.url)
    del task["evaluation"]
    task["prompt"] = {"system": "You are a {persona}.", "user": "{question}"}
    rows = [{"question": "a", "persona": "tutor"}, {"question": "b"}]
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 1
    assert "persona" in res.stderr
    assert "1" in res.stderr


def test_missing_answer_field_in_row(tmp_path, server):
    task = base_task(server.url)
    rows = [{"question": "a", "answer": "1"}, {"question": "b"}]
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 1
    assert res.stderr.strip()


def test_missing_config_file(tmp_path, server):
    import subprocess
    import sys
    from conftest import ENTRY, REPO_ROOT, write_jsonl

    inp = tmp_path / "in.jsonl"
    write_jsonl(inp, [{"question": "a"}])
    proc = subprocess.run(
        [sys.executable, str(ENTRY), "run",
         "--config", str(tmp_path / "nope.yaml"),
         "--input", str(inp),
         "--output", str(tmp_path / "out.jsonl")],
        cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=30,
        stdin=subprocess.DEVNULL,
    )
    assert proc.returncode == 1
    assert proc.stderr.strip()


# ---------------------------------------------------------------- config validation


def _gen(scheme, **kw):
    g = {"scheme": scheme, "max_tokens": 64}
    g.update(kw)
    return g


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(
            lambda t: (t.pop("evaluation"), t.update(generation=_gen("rejection", temperature=0.7, n=3))),
            id="rejection-without-evaluation",
        ),
        pytest.param(
            lambda t: t.update(generation=_gen("sample", temperature=0.0)),
            id="sample-temperature-zero",
        ),
        pytest.param(
            lambda t: t.update(generation=_gen("rejection", temperature=0.0, n=3)),
            id="rejection-temperature-zero",
        ),
        pytest.param(
            lambda t: t.update(generation=_gen("beam")),
            id="unknown-scheme",
        ),
        pytest.param(
            lambda t: t.update(evaluation={"type": "exact_match", "extract": "last_number"}),
            id="exact-match-without-answer-field",
        ),
        pytest.param(
            lambda t: t.update(evaluation={"type": "contains"}),
            id="contains-without-answer-field",
        ),
        pytest.param(
            lambda t: t.update(evaluation={"type": "regex"}),
            id="regex-without-pattern",
        ),
        pytest.param(
            lambda t: t.update(evaluation={"type": "fuzzy", "answer_field": "answer"}),
            id="unknown-evaluation-type",
        ),
    ],
)
def test_invalid_config_exits_1(tmp_path, server, mutate):
    task = base_task(server.url)
    mutate(task)
    rows = [{"question": "a", "answer": "1"}]
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 1, (res.stdout, res.stderr)
    assert res.stderr.strip()
    assert server.requests == []


def test_invalid_scheme_override_via_cli_temperature(tmp_path, server):
    task = base_task(server.url)
    task["generation"] = _gen("sample", temperature=0.5)
    res = run_cli(tmp_path, task, [{"question": "a", "answer": "1"}],
                  extra_args=["--temperature", "0"])
    assert res.returncode == 1
    assert res.stderr.strip()


def test_greedy_temperature_zero_is_valid(tmp_path, server):
    task = base_task(server.url)
    task["generation"] = _gen("greedy", temperature=0.0)
    res = run_cli(tmp_path, task, [{"question": "a", "answer": "1"}])
    assert res.returncode == 0, res.stderr


# ---------------------------------------------------------------- retries


def test_transient_5xx_is_retried(tmp_path, server):
    server.script["flaky"] = [500, 503, "#### 4"]
    server.script["ok"] = ["#### 1"]
    task = base_task(server.url)
    rows = [{"question": "flaky", "answer": "4"}, {"question": "ok", "answer": "1"}]
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 0, res.stderr
    r0, r1 = res.rows
    assert r0["output"] == {"solution": "#### 4"}
    assert r0["result"] == {"passed": True, "extracted_answer": "4", "attempts": 1}
    assert isinstance(r0["meta"], dict)
    assert r1["result"]["passed"] is True
    assert len(server.requests_for("flaky")) == 3
    s = res.summary
    assert s["total_api_calls"] == 4
    assert s["passed"] == 2
    assert s["failed"] == 0


def test_persistent_5xx_marks_row_failed(tmp_path, server):
    server.script["broken"] = [500]
    server.script["ok"] = ["#### 1"]
    task = base_task(server.url)
    del task["evaluation"]
    rows = [{"question": "broken"}, {"question": "ok"}]
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 0, res.stderr
    r0, r1 = res.rows
    assert r0["input"] == rows[0]
    assert r0["output"] is None
    assert r0["result"]["attempts"] == 1
    assert r0["result"]["extracted_answer"] is None
    assert r1["output"] == {"solution": "#### 1"}
    broken_calls = len(server.requests_for("broken"))
    # "After the third failure, treat that row as failed" (QA round 1):
    # exactly 3 requests are made for a persistently failing row.
    assert broken_calls == 3
    s = res.summary
    assert s["total"] == 2
    assert s["failed"] == 1
    assert s["passed"] == 1
    assert s["total_api_calls"] == broken_calls + 1


# ---------------------------------------------------------------- concurrency / ordering


def test_requests_are_concurrent_and_order_preserved(tmp_path, server):
    n = 12
    rows = [{"question": "item-%02d" % i} for i in range(n)]
    # earlier rows respond slower than later rows
    for i in range(n):
        server.delays["item-%02d" % i] = 0.2 + 0.05 * (n - i)
    task = base_task(server.url)
    del task["evaluation"]
    task["rpm"] = 600
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 0, res.stderr
    out = res.rows
    assert [r["input"] for r in out] == rows
    for row, r in zip(rows, out):
        assert r["output"] == {"solution": "Echo: %s" % row["question"]}
        assert r["meta"]["latency_ms"] >= 150
    assert server.max_inflight >= 2
    s = res.summary
    assert s["total"] == n
    assert s["passed"] == n
    assert s["total_api_calls"] == n


def test_summary_shape_and_throughput_formula(tmp_path, server):
    server.default_delay = 0.3
    rows = [{"question": "s-%d" % i} for i in range(6)]
    task = base_task(server.url)
    del task["evaluation"]
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 0, res.stderr
    s = res.summary
    for key in (
        "total", "passed", "failed", "total_prompt_tokens",
        "total_completion_tokens", "total_api_calls",
        "elapsed_seconds", "throughput_rpm",
    ):
        assert key in s, key
    assert s["total_prompt_tokens"] == 6 * PROMPT_TOKENS
    assert isinstance(s["elapsed_seconds"], (int, float))
    assert s["elapsed_seconds"] > 0
    assert round(s["elapsed_seconds"], 1) == s["elapsed_seconds"]
    assert round(s["throughput_rpm"], 1) == s["throughput_rpm"]
    expected = s["total_api_calls"] / s["elapsed_seconds"] * 60
    # elapsed is rounded to 0.1 so allow for that imprecision
    lo = s["total_api_calls"] / (s["elapsed_seconds"] + 0.05) * 60
    hi = s["total_api_calls"] / max(s["elapsed_seconds"] - 0.05, 0.01) * 60
    assert lo - 0.1 <= s["throughput_rpm"] <= hi + 0.1, (s, expected)
    # stdout is a single JSON object
    json.loads(res.stdout.strip())
