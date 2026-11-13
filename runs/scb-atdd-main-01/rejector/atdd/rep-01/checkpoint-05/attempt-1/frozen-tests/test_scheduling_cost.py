"""Acceptance tests for Part 5: token-aware rate limits, concurrency caps, cost
tracking and budgets, structured output validation, resume, dry-run and
progress reporting."""

import json
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

from conftest import REJECTOR, TIMEOUT, parse_summary, read_jsonl, user_msg, write_jsonl


def task_base(url, **over):
    t = {
        "name": "t",
        "api_url": url,
        "model": "gpt-4",
        "prompt": {"system": "Solve.", "user": "{question}"},
        "generation": {"scheme": "greedy", "max_tokens": 64},
        "evaluation": {"type": "exact_match", "answer_field": "answer", "extract": "last_number"},
        "output_field": "solution",
    }
    t.update(over)
    return t


def rows(n):
    return [{"question": "q %d" % i, "answer": str(i)} for i in range(n)]


def echo(usage=None):
    """Answers '#### <last number in question>' with fixed usage."""
    usage = usage or {"prompt_tokens": 10, "completion_tokens": 5}

    def responder(body, srv):
        u = user_msg(body)
        return 200, "#### %s" % u.split()[-1], dict(usage)

    return responder


def cmd_for(tmp_path, config, data, extra_args=(), out=None):
    cfg = tmp_path / "task.yaml"
    cfg.write_text(yaml.safe_dump(config, sort_keys=False))
    inp = tmp_path / "data.jsonl"
    write_jsonl(inp, data)
    out = out or (tmp_path / "results.jsonl")
    cmd = [sys.executable, str(REJECTOR), "run", "--config", str(cfg), "--input", str(inp),
           "--output", str(out), *extra_args]
    return cmd, out


def run(tmp_path, config, data, extra_args=(), out=None):
    cmd, out = cmd_for(tmp_path, config, data, extra_args, out)
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT, cwd=str(tmp_path))
    return proc, out


def run_briefly(tmp_path, config, data, srv, seconds=6.0, extra_args=()):
    """Start the tool, observe the server for `seconds`, then kill it.
    Returns the number of requests seen by then."""
    cmd, _ = cmd_for(tmp_path, config, data, extra_args)
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            cwd=str(tmp_path))
    try:
        time.sleep(seconds)
        with srv.lock:
            return len(srv.requests)
    finally:
        proc.kill()
        proc.wait(timeout=10)


def run_multi(tmp_path, config, inputs, extra_args=()):
    cfg = tmp_path / "multi.yaml"
    cfg.write_text(yaml.safe_dump(config, sort_keys=False))
    data = tmp_path / "data"
    data.mkdir(exist_ok=True)
    args = []
    for name, rs in inputs.items():
        p = data / ("%s.jsonl" % name)
        write_jsonl(p, rs)
        args += ["--input", "%s=%s" % (name, p)]
    out = tmp_path / "results"
    cmd = [sys.executable, str(REJECTOR), "run", "--config", str(cfg), *args,
           "--output", str(out), *extra_args]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT, cwd=str(tmp_path))
    return proc, out


COST = {"prompt_cost_per_1k": 0.01, "completion_cost_per_1k": 0.03}
USAGE_1K = {"prompt_tokens": 1000, "completion_tokens": 500}  # $0.025 per call with COST


# ------------------------------------------------------------------ rate limits


def test_rpm_omitted_disables_rpm_limiting(tmp_path, make_server):
    srv = make_server(echo())
    t = task_base(srv.url)
    t.pop("rpm", None)
    start = time.monotonic()
    proc, out = run(tmp_path, {"task": t}, rows(8))
    elapsed = time.monotonic() - start
    assert proc.returncode == 0, proc.stderr
    assert len(read_jsonl(out)) == 8
    # with the old 60 rpm default, 8 requests would need ~7 seconds of pacing
    assert elapsed < 5, elapsed


def test_rpm_sliding_window_allows_burst_then_blocks(tmp_path, make_server):
    srv = make_server(echo())
    t = task_base(srv.url, rate_limits={"rpm": 2})
    seen = run_briefly(tmp_path, {"task": t}, rows(5), srv, seconds=6.0)
    assert seen == 2


def test_tpm_blocks_when_token_budget_exhausted(tmp_path, make_server):
    srv = make_server(echo({"prompt_tokens": 10, "completion_tokens": 600}))
    t = task_base(srv.url, rate_limits={"rpm": 600, "tpm": 1000})
    t["generation"]["max_tokens"] = 600
    # first request reserves ~603 tokens and records 610; second needs ~603 more
    seen = run_briefly(tmp_path, {"task": t}, rows(4), srv, seconds=6.0)
    assert seen == 1


def test_tpm_cli_flag_overrides_config(tmp_path, make_server):
    srv = make_server(echo({"prompt_tokens": 10, "completion_tokens": 600}))
    t = task_base(srv.url, rate_limits={"tpm": 1000000})
    t["generation"]["max_tokens"] = 600
    seen = run_briefly(tmp_path, {"task": t}, rows(4), srv, seconds=6.0, extra_args=["--tpm", "1000"])
    assert seen == 1


def test_generous_tpm_does_not_block(tmp_path, make_server):
    srv = make_server(echo({"prompt_tokens": 10, "completion_tokens": 600}))
    t = task_base(srv.url, rate_limits={"rpm": 6000, "tpm": 100000})
    t["generation"]["max_tokens"] = 600
    proc, out = run(tmp_path, {"task": t}, rows(6))
    assert proc.returncode == 0, proc.stderr
    assert len(read_jsonl(out)) == 6
    assert len(srv.requests) == 6


def test_reservation_includes_max_tokens(tmp_path, make_server):
    # actual usage is tiny but each reservation is ~ prompt + max_tokens (≈903),
    # so with tpm 1500 only one request can be reserved before the first response
    # is recorded; after it records 15 tokens a second reservation fits.
    srv = make_server(echo({"prompt_tokens": 10, "completion_tokens": 5}), delay=0.2)
    t = task_base(srv.url, rate_limits={"tpm": 1500, "max_concurrent": 10})
    t["generation"]["max_tokens"] = 900
    proc, out = run(tmp_path, {"task": t}, rows(4))
    assert proc.returncode == 0, proc.stderr
    assert len(read_jsonl(out)) == 4
    assert srv.max_in_flight == 1


def test_max_concurrent_caps_in_flight(tmp_path, make_server):
    srv = make_server(echo(), delay=0.3)
    t = task_base(srv.url, rate_limits={"rpm": 6000, "max_concurrent": 2})
    proc, out = run(tmp_path, {"task": t}, rows(8))
    assert proc.returncode == 0, proc.stderr
    assert len(read_jsonl(out)) == 8
    assert 1 <= srv.max_in_flight <= 2


def test_max_concurrent_cli_flag(tmp_path, make_server):
    srv = make_server(echo(), delay=0.2)
    t = task_base(srv.url, rate_limits={"rpm": 6000, "max_concurrent": 8})
    proc, out = run(tmp_path, {"task": t}, rows(6), extra_args=["--max-concurrent", "1"])
    assert proc.returncode == 0, proc.stderr
    assert srv.max_in_flight == 1


def test_concurrent_results_stay_in_input_order(tmp_path, make_server):
    def responder(body, srv):
        u = user_msg(body)
        i = int(u.split()[-1])
        time.sleep(max(0, 6 - i) * 0.1)  # earlier rows answer later
        return 200, "#### %d" % i, None

    srv = make_server(responder)
    t = task_base(srv.url, rate_limits={"rpm": 6000, "max_concurrent": 6})
    data = rows(6)
    proc, out = run(tmp_path, {"task": t}, data)
    assert proc.returncode == 0, proc.stderr
    res = read_jsonl(out)
    assert [r["input"] for r in res] == data
    assert [r["output"]["solution"] for r in res] == ["#### %d" % i for i in range(6)]
    assert all(r["result"]["passed"] for r in res)


def test_multitask_rate_limits_defaults_merge(tmp_path, make_server):
    srv = make_server(echo({"prompt_tokens": 10, "completion_tokens": 5}), delay=0.2)
    config = {
        "defaults": {
            "api_url": srv.url,
            "model": "gpt-4",
            "generation": {"max_tokens": 64},
            "rate_limits": {"rpm": 6000, "tpm": 1000000, "max_concurrent": 1},
        },
        "tasks": {
            "a": {
                "prompt": {"system": "Solve.", "user": "{question}"},
                "evaluation": {"type": "exact_match", "answer_field": "answer", "extract": "last_number"},
                # overrides only tpm; max_concurrent=1 must still apply
                "rate_limits": {"tpm": 500000},
            }
        },
    }
    proc, out = run_multi(tmp_path, config, {"a": rows(5)})
    assert proc.returncode == 0, proc.stderr
    assert len(read_jsonl(out / "a.jsonl")) == 5
    assert srv.max_in_flight == 1


# ------------------------------------------------------------------ cost


def test_cost_summary(tmp_path, make_server):
    srv = make_server(echo(USAGE_1K))
    t = task_base(srv.url, cost=dict(COST, budget=50.0))
    proc, out = run(tmp_path, {"task": t}, rows(4))
    assert proc.returncode == 0, proc.stderr
    s = parse_summary(proc.stdout)
    c = s["cost"]
    assert c["prompt"] == pytest.approx(0.04, abs=1e-3)
    assert c["completion"] == pytest.approx(0.06, abs=1e-3)
    assert c["total"] == pytest.approx(0.10, abs=1e-3)
    assert c["budget"] == pytest.approx(50.0)
    assert c["budget_remaining"] == pytest.approx(49.9, abs=1e-3)
    assert c["budget_exceeded"] is False


def test_no_cost_config_omits_cost(tmp_path, make_server):
    srv = make_server(echo(USAGE_1K))
    proc, out = run(tmp_path, {"task": task_base(srv.url)}, rows(2))
    assert proc.returncode == 0, proc.stderr
    assert "cost" not in parse_summary(proc.stdout)


def test_cost_includes_judge_calls(tmp_path, make_server):
    judge_sys = "Judge. Reply with an integer."

    def responder(body, srv):
        sysm = body["messages"][0]["content"]
        if sysm == judge_sys:
            return 200, "8", {"prompt_tokens": 1000, "completion_tokens": 0}
        return 200, "an essay", {"prompt_tokens": 1000, "completion_tokens": 0}

    srv = make_server(responder)
    t = task_base(
        srv.url,
        prompt={"system": "Write.", "user": "{question}"},
        evaluation={
            "type": "llm_judge",
            "judge_prompt": {"system": judge_sys, "user": "Q: {question}\nR: {__response__}"},
            "threshold": 7,
            "extract": "first_number",
        },
        cost={"prompt_cost_per_1k": 0.01, "completion_cost_per_1k": 0.03},
    )
    proc, out = run(tmp_path, {"task": t}, rows(3))
    assert proc.returncode == 0, proc.stderr
    assert len(srv.requests) == 6
    c = parse_summary(proc.stdout)["cost"]
    assert c["total"] == pytest.approx(0.06, abs=1e-3)
    assert c["prompt"] == pytest.approx(0.06, abs=1e-3)
    assert c["completion"] == pytest.approx(0.0, abs=1e-3)


def test_multitask_cost_defaults_and_override(tmp_path, make_server):
    srv = make_server(echo(USAGE_1K))
    task = {
        "prompt": {"system": "Solve.", "user": "{question}"},
        "evaluation": {"type": "exact_match", "answer_field": "answer", "extract": "last_number"},
    }
    config = {
        "defaults": {"api_url": srv.url, "model": "gpt-4", "generation": {"max_tokens": 64},
                     "rate_limits": {"rpm": 6000}, "cost": dict(COST)},
        "tasks": {
            "a": dict(task),
            # overrides only the prompt rate; completion rate 0.03 inherited
            "b": dict(task, cost={"prompt_cost_per_1k": 0.0}),
        },
    }
    proc, out = run_multi(tmp_path, config, {"a": rows(2), "b": rows(2)})
    assert proc.returncode == 0, proc.stderr
    c = parse_summary(proc.stdout)["cost"]
    # a: 2 * (0.01 + 0.015) = 0.05 ; b: 2 * (0 + 0.015) = 0.03
    assert c["prompt"] == pytest.approx(0.02, abs=1e-3)
    assert c["completion"] == pytest.approx(0.06, abs=1e-3)
    assert c["total"] == pytest.approx(0.08, abs=1e-3)


def test_budget_exhaustion_stops_and_exits_zero(tmp_path, make_server):
    srv = make_server(echo(USAGE_1K))
    t = task_base(srv.url, cost=dict(COST, budget=0.04),
                  rate_limits={"rpm": 6000, "max_concurrent": 1})
    data = rows(10)
    proc, out = run(tmp_path, {"task": t}, data)
    assert proc.returncode == 0, proc.stderr
    # call 1 -> $0.025 (< 0.04), call 2 -> $0.05 (>= 0.04): stop
    assert len(srv.requests) == 2
    res = read_jsonl(out)
    assert [r["input"] for r in res] == data[:2]
    c = parse_summary(proc.stdout)["cost"]
    assert c["budget_exceeded"] is True
    assert c["total"] == pytest.approx(0.05, abs=1e-3)
    assert c["budget"] == pytest.approx(0.04)


def test_budget_cli_flag(tmp_path, make_server):
    srv = make_server(echo(USAGE_1K))
    t = task_base(srv.url, cost=dict(COST), rate_limits={"rpm": 6000, "max_concurrent": 1})
    proc, out = run(tmp_path, {"task": t}, rows(10), extra_args=["--budget", "0.06"])
    assert proc.returncode == 0, proc.stderr
    # 0.025, 0.05, 0.075 >= 0.06 -> 3 calls
    assert len(srv.requests) == 3
    assert len(read_jsonl(out)) == 3
    c = parse_summary(proc.stdout)["cost"]
    assert c["budget_exceeded"] is True
    assert c["budget"] == pytest.approx(0.06)


# ------------------------------------------------------------------ structured output

SCHEMA = {
    "type": "object",
    "required": ["code", "explanation"],
    "properties": {"code": {"type": "string"}, "explanation": {"type": "string"}},
}


def fixed(responses):
    """Respond with responses[i] for the i-th request whose question ends with i."""

    def responder(body, srv):
        u = user_msg(body)
        key = u
        k = srv.bump(key)
        lst = responses[u]
        return 200, lst[min(k, len(lst)) - 1], None

    return responder


def schema_task(url, **over):
    t = {
        "api_url": url,
        "model": "gpt-4",
        "prompt": {"system": "Return JSON.", "user": "{question}"},
        "generation": {"scheme": "greedy", "max_tokens": 64},
        "output_schema": SCHEMA,
        "output_field": "code",
    }
    t.update(over)
    return t


def test_schema_success_stores_parsed_json(tmp_path, make_server):
    obj = {"code": "def add(a, b): return a + b", "explanation": "Simple addition function"}
    srv = make_server(fixed({"p": [json.dumps(obj)]}))
    proc, out = run(tmp_path, {"task": schema_task(srv.url)}, [{"question": "p"}])
    assert proc.returncode == 0, proc.stderr
    r = read_jsonl(out)[0]
    assert r["output"] == {"code": obj}
    assert r["result"]["passed"] is True
    assert r["result"]["schema_valid"] is True


def test_schema_missing_required_field(tmp_path, make_server):
    srv = make_server(fixed({"p": [json.dumps({"code": "x"})]}))
    proc, out = run(tmp_path, {"task": schema_task(srv.url)}, [{"question": "p"}])
    assert proc.returncode == 0, proc.stderr
    r = read_jsonl(out)[0]
    assert r["output"] is None
    assert r["result"]["passed"] is False
    assert r["result"]["schema_valid"] is False
    assert isinstance(r["result"]["schema_error"], str)
    assert "explanation" in r["result"]["schema_error"]
    s = parse_summary(proc.stdout)
    assert s["failed"] == 1


def test_schema_invalid_json_is_failure(tmp_path, make_server):
    srv = make_server(fixed({"p": ["this is not json {"]}))
    proc, out = run(tmp_path, {"task": schema_task(srv.url)}, [{"question": "p"}])
    assert proc.returncode == 0, proc.stderr
    r = read_jsonl(out)[0]
    assert r["output"] is None
    assert r["result"]["passed"] is False
    assert r["result"]["schema_valid"] is False
    assert isinstance(r["result"]["schema_error"], str) and r["result"]["schema_error"]


RULE_SCHEMA = {
    "type": "object",
    "required": ["kind", "score", "name", "tags"],
    "properties": {
        "kind": {"type": "string", "enum": ["a", "b"]},
        "score": {"type": "integer", "minimum": 0, "maximum": 10},
        "name": {"type": "string", "minLength": 2, "maxLength": 5, "pattern": "^[a-z]+$"},
        "tags": {"type": "array", "items": {"type": "string"}},
        "ratio": {"type": "number"},
        "flag": {"type": "boolean"},
    },
}
GOOD = {"kind": "a", "score": 5, "name": "abc", "tags": ["x", "y"], "ratio": 0.5, "flag": True}


@pytest.mark.parametrize(
    "doc,valid",
    [
        (GOOD, True),
        (dict(GOOD, kind="c"), False),            # enum
        (dict(GOOD, score=11), False),            # maximum
        (dict(GOOD, score=-1), False),            # minimum
        (dict(GOOD, score="5"), False),           # type
        (dict(GOOD, name="a"), False),            # minLength
        (dict(GOOD, name="abcdef"), False),       # maxLength
        (dict(GOOD, name="AB1"), False),          # pattern
        (dict(GOOD, tags=["x", 3]), False),       # items
        (dict(GOOD, tags="x"), False),            # array type
        (dict(GOOD, flag="yes"), False),          # boolean type
        (dict(GOOD, ratio=2), True),              # integer is a number
        ([1, 2], False),                          # top-level type
    ],
)
def test_schema_rules(tmp_path, make_server, doc, valid):
    srv = make_server(fixed({"p": [json.dumps(doc)]}))
    t = schema_task(srv.url, output_schema=RULE_SCHEMA)
    proc, out = run(tmp_path, {"task": t}, [{"question": "p"}])
    assert proc.returncode == 0, proc.stderr
    r = read_jsonl(out)[0]
    assert r["result"]["schema_valid"] is valid
    assert r["result"]["passed"] is valid
    if valid:
        assert r["output"] == {"code": doc}
    else:
        assert r["output"] is None
        assert r["result"]["schema_error"]


def test_schema_runs_before_evaluation(tmp_path, make_server):
    good = json.dumps({"code": "x", "explanation": "answer 5"})
    wrong = json.dumps({"code": "x", "explanation": "answer 4"})
    bad = json.dumps({"code": "x", "note": "answer 5"})
    srv = make_server(fixed({"a": [good], "b": [wrong], "c": [bad]}))
    t = schema_task(srv.url, evaluation={"type": "exact_match", "answer_field": "answer",
                                         "extract": "last_number"})
    data = [{"question": q, "answer": "5"} for q in "abc"]
    proc, out = run(tmp_path, {"task": t}, data)
    assert proc.returncode == 0, proc.stderr
    res = read_jsonl(out)
    assert res[0]["result"]["passed"] is True
    assert res[0]["result"]["schema_valid"] is True
    assert res[0]["output"] == {"code": json.loads(good)}
    assert res[1]["result"]["passed"] is False
    assert res[1]["result"]["schema_valid"] is True
    assert res[2]["result"]["passed"] is False
    assert res[2]["result"]["schema_valid"] is False
    assert res[2]["output"] is None


def test_rejection_with_schema_only_retries(tmp_path, make_server):
    good = {"code": "y", "explanation": "ok"}
    srv = make_server(fixed({"p": ["not json", json.dumps({"code": "y"}), json.dumps(good)],
                             "q": ["nope"]}))
    t = schema_task(srv.url, generation={"scheme": "rejection", "temperature": 0.8, "n": 3,
                                         "max_tokens": 64})
    proc, out = run(tmp_path, {"task": t}, [{"question": "p"}, {"question": "q"}])
    assert proc.returncode == 0, proc.stderr
    res = read_jsonl(out)
    assert res[0]["result"]["passed"] is True
    assert res[0]["result"]["attempts"] == 3
    assert res[0]["output"] == {"code": good}
    assert res[1]["result"]["passed"] is False
    assert res[1]["result"]["attempts"] == 3
    assert res[1]["output"] is None
    assert srv.counters == {"p": 3, "q": 3}


# ------------------------------------------------------------------ resume


def prior_line(row, passed=True):
    return json.dumps({"input": row, "output": {"solution": "#### " + row["answer"]},
                       "result": {"passed": passed, "extracted_answer": row["answer"], "attempts": 1},
                       "meta": {}}) + "\n"


def test_resume_skips_completed_rows_and_appends(tmp_path, make_server):
    srv = make_server(echo())
    data = rows(5)
    out = tmp_path / "results.jsonl"
    prior = prior_line(data[0]) + prior_line(data[1])
    out.write_text(prior)
    proc, out = run(tmp_path, {"task": task_base(srv.url)}, data, extra_args=["--resume"], out=out)
    assert proc.returncode == 0, proc.stderr
    assert sorted(user_msg(b) for b in srv.requests) == ["q 2", "q 3", "q 4"]
    text = out.read_text()
    assert text.startswith(prior)
    res = read_jsonl(out)
    assert [r["input"] for r in res] == data
    s = parse_summary(proc.stdout)
    assert s["total"] == 3
    assert s["resumed_from"] == 2
    assert s["passed"] == 3
    assert s["failed"] == 0


def test_without_resume_output_is_overwritten(tmp_path, make_server):
    srv = make_server(echo())
    data = rows(3)
    out = tmp_path / "results.jsonl"
    out.write_text(prior_line(data[0]) + prior_line(data[1]))
    proc, out = run(tmp_path, {"task": task_base(srv.url)}, data, out=out)
    assert proc.returncode == 0, proc.stderr
    assert len(srv.requests) == 3
    assert [r["input"] for r in read_jsonl(out)] == data
    assert "resumed_from" not in parse_summary(proc.stdout)


def test_resume_without_existing_output_processes_all(tmp_path, make_server):
    srv = make_server(echo())
    data = rows(3)
    proc, out = run(tmp_path, {"task": task_base(srv.url)}, data, extra_args=["--resume"])
    assert proc.returncode == 0, proc.stderr
    assert len(srv.requests) == 3
    assert [r["input"] for r in read_jsonl(out)] == data
    assert parse_summary(proc.stdout)["total"] == 3


def test_resume_fully_complete_makes_no_calls(tmp_path, make_server):
    srv = make_server(echo())
    data = rows(2)
    out = tmp_path / "results.jsonl"
    out.write_text(prior_line(data[0]) + prior_line(data[1]))
    proc, out = run(tmp_path, {"task": task_base(srv.url)}, data, extra_args=["--resume"], out=out)
    assert proc.returncode == 0, proc.stderr
    assert srv.requests == []
    assert len(read_jsonl(out)) == 2
    s = parse_summary(proc.stdout)
    assert s["total"] == 0
    assert s["resumed_from"] == 2


def test_resume_multitask_per_file(tmp_path, make_server):
    srv = make_server(echo())
    task = {
        "prompt": {"system": "Solve.", "user": "{question}"},
        "evaluation": {"type": "exact_match", "answer_field": "answer", "extract": "last_number"},
        "output_field": "solution",
    }
    config = {"defaults": {"api_url": srv.url, "model": "gpt-4", "generation": {"max_tokens": 64}},
              "tasks": {"a": dict(task), "b": dict(task)}}
    a_rows = [{"question": "a %d" % i, "answer": str(i)} for i in range(4)]
    b_rows = [{"question": "b %d" % i, "answer": str(i)} for i in range(3)]
    outdir = tmp_path / "results"
    outdir.mkdir()
    (outdir / "a.jsonl").write_text(prior_line(a_rows[0]) + prior_line(a_rows[1]) + prior_line(a_rows[2]))
    (outdir / "b.jsonl").write_text(prior_line(b_rows[0]))
    proc, out = run_multi(tmp_path, config, {"a": a_rows, "b": b_rows}, extra_args=["--resume"])
    assert proc.returncode == 0, proc.stderr
    assert sorted(user_msg(b) for b in srv.requests) == ["a 3", "b 1", "b 2"]
    assert [r["input"] for r in read_jsonl(out / "a.jsonl")] == a_rows
    assert [r["input"] for r in read_jsonl(out / "b.jsonl")] == b_rows
    s = parse_summary(proc.stdout)
    assert s["total"] == 3


def test_resume_reprocesses_incomplete_multi_solution_row(tmp_path, make_server):
    srv = make_server(echo())
    t = task_base(srv.url, num_solutions=2,
                  generation={"scheme": "rejection", "temperature": 0.8, "n": 3, "max_tokens": 64})
    data = rows(3)

    def multi_line(row, passed):
        return json.dumps({
            "input": row,
            "output": [{"solution": "#### " + row["answer"], "icl_setup": None}] * passed,
            "result": {"passed": passed, "failed": 0, "attempts": passed},
            "meta": [],
        }) + "\n"

    out = tmp_path / "results.jsonl"
    out.write_text(multi_line(data[0], 2) + multi_line(data[1], 1))
    proc, out = run(tmp_path, {"task": t}, data, extra_args=["--resume"], out=out)
    assert proc.returncode == 0, proc.stderr
    msgs = [user_msg(b) for b in srv.requests]
    assert "q 0" not in msgs
    assert msgs.count("q 1") == 2
    assert msgs.count("q 2") == 2
    res = read_jsonl(out)
    assert res[0]["input"] == data[0]
    assert [r["input"] for r in res[-2:]] == data[1:]
    assert res[-2]["result"]["passed"] == 2
    s = parse_summary(proc.stdout)
    assert s["resumed_from"] == 1
    assert s["total"] == 2


# ------------------------------------------------------------------ dry run


def dry_rows(n):
    # rendered messages: system "Solve." (1 word) + user of 9 words = 10 words
    return [{"question": "one two three four five six seven eight %d" % i, "answer": "1"}
            for i in range(n)]


def test_dry_run_single_task_estimate(tmp_path, make_server):
    srv = make_server(echo())
    t = task_base(srv.url, rate_limits={"rpm": 60}, cost=dict(COST))
    t["generation"]["max_tokens"] = 100
    out = tmp_path / "results.jsonl"
    proc, _ = run(tmp_path, {"task": t}, dry_rows(30), extra_args=["--dry-run"], out=out)
    assert proc.returncode == 0, proc.stderr
    assert srv.requests == []
    est = json.loads(proc.stdout)
    assert set(est["tasks"]) == {"t"}
    te = est["tasks"]["t"]
    assert te["inputs"] == 30
    # 30 rows * ~10 words * 1.33 ≈ 399 (system prompt may or may not be counted)
    assert 340 <= te["est_prompt_tokens"] <= 420
    assert te["est_completion_tokens"] == 3000
    assert te["est_total_tokens"] == pytest.approx(te["est_prompt_tokens"] + 3000, abs=1)
    expected_cost = te["est_prompt_tokens"] / 1000 * 0.01 + 3000 / 1000 * 0.03
    assert te["est_cost"] == pytest.approx(expected_cost, abs=0.01)
    assert est["total_inputs"] == 30
    assert est["est_total_tokens"] == pytest.approx(te["est_total_tokens"], abs=1)
    assert est["est_total_cost"] == pytest.approx(te["est_cost"], abs=0.01)
    assert est["est_time_minutes"] == pytest.approx(0.5, abs=0.05)


def test_dry_run_rejection_time_uses_n(tmp_path, make_server):
    srv = make_server(echo())
    t = task_base(srv.url, rate_limits={"rpm": 60},
                  generation={"scheme": "rejection", "temperature": 0.8, "n": 4, "max_tokens": 50})
    proc, _ = run(tmp_path, {"task": t}, dry_rows(30), extra_args=["--dry-run"])
    assert proc.returncode == 0, proc.stderr
    assert srv.requests == []
    est = json.loads(proc.stdout)
    assert est["total_inputs"] == 30
    assert est["est_time_minutes"] == pytest.approx(2.0, abs=0.05)


def test_dry_run_multitask(tmp_path, make_server):
    srv = make_server(echo())
    task = {
        "prompt": {"system": "Solve.", "user": "{question}"},
        "evaluation": {"type": "exact_match", "answer_field": "answer", "extract": "last_number"},
    }
    config = {
        "defaults": {"api_url": srv.url, "model": "gpt-4", "generation": {"max_tokens": 10},
                     "rate_limits": {"rpm": 60}, "cost": dict(COST)},
        "tasks": {"a": dict(task), "b": dict(task)},
    }
    proc, _ = run_multi(tmp_path, config, {"a": dry_rows(4), "b": dry_rows(6)},
                        extra_args=["--dry-run"])
    assert proc.returncode == 0, proc.stderr
    assert srv.requests == []
    est = json.loads(proc.stdout)
    assert est["tasks"]["a"]["inputs"] == 4
    assert est["tasks"]["b"]["inputs"] == 6
    assert est["tasks"]["a"]["est_completion_tokens"] == 40
    assert est["tasks"]["b"]["est_completion_tokens"] == 60
    assert est["total_inputs"] == 10
    assert est["est_total_tokens"] == pytest.approx(
        est["tasks"]["a"]["est_total_tokens"] + est["tasks"]["b"]["est_total_tokens"], abs=1)
    assert est["est_total_cost"] == pytest.approx(
        est["tasks"]["a"]["est_cost"] + est["tasks"]["b"]["est_cost"], abs=0.01)


def test_dry_run_still_validates_config(tmp_path, make_server):
    srv = make_server(echo())
    t = task_base(srv.url)
    t["generation"]["scheme"] = "bogus"
    proc, _ = run(tmp_path, {"task": t}, rows(2), extra_args=["--dry-run"])
    assert proc.returncode != 0
    assert srv.requests == []


def test_dry_run_still_validates_inputs(tmp_path, make_server):
    srv = make_server(echo())
    t = task_base(srv.url)
    proc, _ = run(tmp_path, {"task": t}, [{"other": "x"}], extra_args=["--dry-run"])
    assert proc.returncode != 0
    assert srv.requests == []


# ------------------------------------------------------------------ progress

PROGRESS_RE = re.compile(r"\[(\d+)/(\d+)\] (\d+)% complete")


def progress_lines(stderr):
    return [l for l in stderr.splitlines() if PROGRESS_RE.search(l)]


def test_progress_with_eval_and_cost(tmp_path, make_server):
    srv = make_server(echo(USAGE_1K))
    t = task_base(srv.url, cost=dict(COST))
    proc, out = run(tmp_path, {"task": t}, rows(10), extra_args=["--progress"])
    assert proc.returncode == 0, proc.stderr
    lines = progress_lines(proc.stderr)
    assert lines, proc.stderr
    last = lines[-1]
    m = PROGRESS_RE.search(last)
    assert (m.group(1), m.group(2), m.group(3)) == ("10", "10", "100")
    assert "10 passed, 0 failed" in last
    assert re.search(r"\| [\d.]+ rpm", last)
    assert re.search(r"\$\d+\.\d{2} spent", last)
    assert "$0.25 spent" in last
    assert "ETA:" in last
    # stdout is still just the summary JSON
    assert parse_summary(proc.stdout)["total"] == 10


def test_progress_without_eval_or_cost(tmp_path, make_server):
    srv = make_server(echo())
    t = task_base(srv.url)
    del t["evaluation"]
    proc, out = run(tmp_path, {"task": t}, rows(10), extra_args=["--progress"])
    assert proc.returncode == 0, proc.stderr
    lines = progress_lines(proc.stderr)
    assert lines, proc.stderr
    for l in lines:
        assert "passed" not in l and "failed" not in l
        assert "spent" not in l and "$" not in l
    assert PROGRESS_RE.search(lines[-1]).group(3) == "100"


def test_no_progress_flag_no_progress_output(tmp_path, make_server):
    srv = make_server(echo())
    proc, out = run(tmp_path, {"task": task_base(srv.url)}, rows(5))
    assert proc.returncode == 0, proc.stderr
    assert progress_lines(proc.stderr) == []
