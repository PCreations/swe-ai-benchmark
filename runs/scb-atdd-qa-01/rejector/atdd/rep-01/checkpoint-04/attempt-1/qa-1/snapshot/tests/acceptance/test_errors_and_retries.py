"""Acceptance tests for 5xx retries, config/input validation and concurrency."""

import json

from conftest import Reply, make_config, user_prompt

EM = {"type": "exact_match", "answer_field": "answer", "extract": "last_number"}


# ---------------------------------------------------------------- retries

def test_transient_5xx_is_retried(server, run):
    def h(body, idx):
        if user_prompt(body) == "flaky" and idx == 0:
            return Reply(status=500)
        return Reply("#### 4")
    server.handler = h
    cfg = make_config(server.url, evaluation=EM)
    r = run(cfg, [{"question": "flaky", "answer": "4"}, {"question": "ok", "answer": "4"}])
    assert r.returncode == 0, r.stderr
    out = r.rows
    assert out[0]["output"] == {"solution": "#### 4"}
    assert out[0]["result"] == {"passed": True, "extracted_answer": "4", "attempts": 1}
    assert isinstance(out[0]["meta"], dict)
    assert out[1]["result"]["passed"] is True
    s = r.summary
    assert s["total_api_calls"] == 3
    assert s["passed"] == 2 and s["failed"] == 0


def test_two_5xx_then_success_sample(server, run):
    def h(body, idx):
        if idx < 2:
            return Reply(status=503)
        return Reply("done")
    server.handler = h
    cfg = make_config(server.url, scheme="sample", temperature=0.5)
    r = run(cfg, [{"question": "q"}])
    assert r.returncode == 0, r.stderr
    o = r.rows[0]
    assert o["output"] == {"solution": "done"}
    assert o["result"]["attempts"] == 1
    assert r.summary["total_api_calls"] == 3
    assert r.summary["passed"] == 1


def test_persistent_5xx_marks_row_failed_and_continues(server, run):
    def h(body, idx):
        if user_prompt(body) == "bad":
            return Reply(status=500)
        return Reply("#### 1")
    server.handler = h
    cfg = make_config(server.url, evaluation=EM)
    rows = [{"question": "good1", "answer": "1"}, {"question": "bad", "answer": "1"},
            {"question": "good2", "answer": "1"}]
    r = run(cfg, rows)
    assert r.returncode == 0, r.stderr
    out = r.rows
    assert len(out) == 3
    assert [o["input"] for o in out] == rows
    assert out[1]["output"] is None
    assert out[1]["result"]["passed"] is not True
    assert out[1]["result"]["extracted_answer"] is None
    assert out[0]["result"]["passed"] is True
    assert out[2]["result"]["passed"] is True
    s = r.summary
    assert s["total"] == 3
    assert s["passed"] == 2
    assert s["failed"] == 1
    bad_calls = server.per_prompt["bad"]
    assert bad_calls in (3, 4)  # bounded retries
    assert s["total_api_calls"] == 2 + bad_calls


def test_persistent_5xx_without_evaluation_counts_failed(server, run):
    def h(body, idx):
        if user_prompt(body) == "bad":
            return Reply(status=502)
        return Reply("fine")
    server.handler = h
    cfg = make_config(server.url, evaluation=None)
    r = run(cfg, [{"question": "bad"}, {"question": "good"}])
    assert r.returncode == 0, r.stderr
    out = r.rows
    assert out[0]["output"] is None
    assert out[1]["output"] == {"solution": "fine"}
    assert out[1]["result"]["passed"] is None
    s = r.summary
    assert s["passed"] == 1
    assert s["failed"] == 1


# ---------------------------------------------------------------- validation

def assert_config_error(r):
    assert r.returncode == 1, (r.returncode, r.stdout, r.stderr)
    assert r.stderr.strip() != ""


def test_missing_placeholder_field_row0(server, run):
    cfg = make_config(server.url, user="{question}")
    r = run(cfg, [{"text": "hello"}])
    assert_config_error(r)
    assert "question" in r.stderr
    assert "0" in r.stderr


def test_missing_placeholder_field_names_row_index(server, run):
    server.handler = lambda body, idx: Reply("x")
    cfg = make_config(server.url, system="Topic {topic}", user="{question}")
    rows = [{"question": "a", "topic": "t"}, {"question": "b", "topic": "t"},
            {"question": "c", "topic": "t"}, {"question": "d"}]
    r = run(cfg, rows)
    assert_config_error(r)
    assert "topic" in r.stderr
    assert "3" in r.stderr


def test_missing_answer_field_in_input(server, run):
    cfg = make_config(server.url, evaluation=EM)
    r = run(cfg, [{"question": "q"}])
    assert_config_error(r)


def test_rejection_requires_evaluation(server, run):
    cfg = make_config(server.url, scheme="rejection", temperature=0.7, n=3, evaluation=None)
    assert_config_error(run(cfg, [{"question": "q"}]))


def test_sample_requires_positive_temperature(server, run):
    cfg = make_config(server.url, scheme="sample", temperature=0.0)
    assert_config_error(run(cfg, [{"question": "q"}]))


def test_rejection_requires_positive_temperature(server, run):
    cfg = make_config(server.url, scheme="rejection", temperature=0.0, n=3, evaluation=EM)
    assert_config_error(run(cfg, [{"question": "q", "answer": "1"}]))


def test_cli_temperature_override_zero_for_sample_rejected(server, run):
    cfg = make_config(server.url, scheme="sample", temperature=0.7)
    assert_config_error(run(cfg, [{"question": "q"}], extra_args=["--temperature", "0"]))


def test_unknown_scheme(server, run):
    cfg = make_config(server.url, scheme="beam", temperature=0.5)
    assert_config_error(run(cfg, [{"question": "q"}]))


def test_exact_match_requires_answer_field(server, run):
    cfg = make_config(server.url, evaluation={"type": "exact_match", "extract": "last_number"})
    assert_config_error(run(cfg, [{"question": "q", "answer": "1"}]))


def test_contains_requires_answer_field(server, run):
    cfg = make_config(server.url, evaluation={"type": "contains"})
    assert_config_error(run(cfg, [{"question": "q", "answer": "1"}]))


def test_regex_requires_pattern(server, run):
    cfg = make_config(server.url, evaluation={"type": "regex"})
    assert_config_error(run(cfg, [{"question": "q"}]))


def test_unknown_evaluation_type(server, run):
    cfg = make_config(server.url, evaluation={"type": "fuzzy", "answer_field": "answer"})
    assert_config_error(run(cfg, [{"question": "q", "answer": "1"}]))


def test_empty_config_file(run):
    assert_config_error(run("", [{"question": "q"}]))


def test_missing_config_file(tmp_path):
    import subprocess
    import sys
    from conftest import REJECTOR, REPO_ROOT
    inp = tmp_path / "in.jsonl"
    inp.write_text('{"question": "q"}\n')
    proc = subprocess.run(
        [sys.executable, str(REJECTOR), "run", "--config", str(tmp_path / "nope.yaml"),
         "--input", str(inp), "--output", str(tmp_path / "out.jsonl")],
        capture_output=True, text=True, timeout=50, cwd=str(REPO_ROOT),
        stdin=subprocess.DEVNULL)
    assert proc.returncode == 1
    assert proc.stderr.strip() != ""


def test_missing_input_file(server, tmp_path):
    import subprocess
    import sys
    from conftest import REJECTOR, REPO_ROOT
    cfg = tmp_path / "task.yaml"
    cfg.write_text(make_config(server.url))
    proc = subprocess.run(
        [sys.executable, str(REJECTOR), "run", "--config", str(cfg),
         "--input", str(tmp_path / "missing.jsonl"), "--output", str(tmp_path / "out.jsonl")],
        capture_output=True, text=True, timeout=50, cwd=str(REPO_ROOT),
        stdin=subprocess.DEVNULL)
    assert proc.returncode == 1
    assert proc.stderr.strip() != ""


def test_malformed_input_jsonl(server, run):
    cfg = make_config(server.url)
    r = run(cfg, None, raw_input='{"question": "ok"}\n{not json\n')
    assert_config_error(r)


# ---------------------------------------------------------------- concurrency

def test_requests_are_issued_concurrently(server, run):
    server.handler = lambda body, idx: Reply("#### 1", delay=0.4)
    cfg = make_config(server.url, evaluation=EM, rpm=600)
    rows = [{"question": "q%d" % i, "answer": "1"} for i in range(12)]
    r = run(cfg, rows)
    assert r.returncode == 0, r.stderr
    assert len(server.requests) == 12
    # A sequential client never has more than one request in flight.
    assert server.max_inflight >= 2
    assert r.summary["passed"] == 12
