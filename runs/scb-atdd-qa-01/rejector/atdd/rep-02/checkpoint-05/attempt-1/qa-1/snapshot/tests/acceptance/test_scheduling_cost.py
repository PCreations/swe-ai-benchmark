"""Acceptance tests for Part 5: rate limits (max_concurrent / TPM), cost
tracking and budgets, structured output validation, --resume, --dry-run and
--progress."""
import json
import re
from pathlib import Path

import pytest

from conftest import (
    COMPLETION_TOKENS,
    PROMPT_TOKENS,
    Result,
    base_task,
    read_jsonl,
    run_cli,
    write_jsonl,
)
from test_multitask import run_args, write_multi

# With rates 1.0 / 2.0 per 1k and the mock's 11 prompt / 7 completion tokens:
P_RATE = 1.0
C_RATE = 2.0
CALL_PROMPT_COST = PROMPT_TOKENS / 1000 * P_RATE  # 0.011
CALL_COMPLETION_COST = COMPLETION_TOKENS / 1000 * C_RATE  # 0.014
CALL_COST = CALL_PROMPT_COST + CALL_COMPLETION_COST  # 0.025


def approx(v, rel=1e-3, abs_=1e-4):
    return pytest.approx(v, rel=rel, abs=abs_)


def plain_task(url, **overrides):
    """Greedy task without evaluation; user prompt is the raw question."""
    t = base_task(url, **overrides)
    t.pop("evaluation", None)
    return t


def qrows(n):
    return [{"question": "q%d" % i, "answer": str(i)} for i in range(n)]


# ------------------------------------------------------------------ cost


def test_cost_summary_single_task(tmp_path, server):
    task = base_task(server.url)
    task["cost"] = {"prompt_cost_per_1k": P_RATE, "completion_cost_per_1k": C_RATE, "budget": 10.0}
    res = run_cli(tmp_path, task, qrows(3))
    assert res.returncode == 0, res.stderr
    assert len(res.rows) == 3
    cost = res.summary["cost"]
    assert cost["prompt"] == approx(3 * CALL_PROMPT_COST)
    assert cost["completion"] == approx(3 * CALL_COMPLETION_COST)
    assert cost["total"] == approx(3 * CALL_COST)
    assert cost["budget"] == approx(10.0)
    assert cost["budget_remaining"] == approx(10.0 - 3 * CALL_COST)
    assert cost["budget_exceeded"] is False


def test_no_cost_config_omits_cost(tmp_path, server):
    res = run_cli(tmp_path, base_task(server.url), qrows(2))
    assert res.returncode == 0, res.stderr
    assert "cost" not in res.summary


def test_cost_includes_judge_calls(tmp_path, server):
    from test_multitask import judge_task, judge_user

    server.script["write a poem"] = ["Roses are red"]
    server.script[judge_user("Roses are red", "rhyme")] = ["8"]
    task = judge_task(server.url)
    task["cost"] = {"prompt_cost_per_1k": P_RATE, "completion_cost_per_1k": C_RATE}
    res = run_cli(tmp_path, task, [{"prompt_text": "write a poem", "criteria": "rhyme"}])
    assert res.returncode == 0, res.stderr
    assert len(server.requests) == 2
    cost = res.summary["cost"]
    assert cost["total"] == approx(2 * CALL_COST)
    assert cost["prompt"] == approx(2 * CALL_PROMPT_COST)
    assert cost["completion"] == approx(2 * CALL_COMPLETION_COST)


def test_cost_includes_every_rejection_attempt(tmp_path, server):
    server.script["q0"] = ["#### 9", "#### 9", "#### 0"]
    task = base_task(server.url, generation={"scheme": "rejection", "temperature": 0.7, "n": 5})
    task["cost"] = {"prompt_cost_per_1k": P_RATE, "completion_cost_per_1k": C_RATE}
    res = run_cli(tmp_path, task, qrows(1))
    assert res.returncode == 0, res.stderr
    assert len(server.requests) == 3
    assert res.summary["cost"]["total"] == approx(3 * CALL_COST)


def test_cost_defaults_merge_and_per_task_override(tmp_path, server):
    cfg = tmp_path / "multi.yaml"
    defaults = {
        "api_url": server.url,
        "model": "gpt-4",
        "rpm": 600,
        "generation": {"max_tokens": 64},
        "cost": {"prompt_cost_per_1k": P_RATE, "completion_cost_per_1k": C_RATE, "budget": 100.0},
    }
    tasks = {
        "a": {"prompt": {"user": "{question}"}, "output_field": "out"},
        "b": {
            "prompt": {"user": "{question}"},
            "output_field": "out",
            # only prompt rate overridden; completion rate inherited
            "cost": {"prompt_cost_per_1k": 3.0},
        },
    }
    write_multi(cfg, defaults, tasks)
    write_jsonl(tmp_path / "a.jsonl", [{"question": "a1"}, {"question": "a2"}])
    write_jsonl(tmp_path / "b.jsonl", [{"question": "b1"}])
    out = tmp_path / "out"
    res = run_args(["--config", cfg, "--input", "a=%s" % (tmp_path / "a.jsonl"),
                    "--input", "b=%s" % (tmp_path / "b.jsonl"), "--output", out])
    assert res.returncode == 0, res.stderr
    cost = res.summary["cost"]
    exp_prompt = 2 * CALL_PROMPT_COST + PROMPT_TOKENS / 1000 * 3.0
    exp_completion = 3 * CALL_COMPLETION_COST
    assert cost["prompt"] == approx(exp_prompt)
    assert cost["completion"] == approx(exp_completion)
    assert cost["total"] == approx(exp_prompt + exp_completion)
    assert cost["budget"] == approx(100.0)
    assert cost["budget_exceeded"] is False


def _check_budget_stop(res, server, inputs):
    assert res.returncode == 0, res.stderr
    cost = res.summary["cost"]
    assert cost["budget_exceeded"] is True
    assert cost["total"] >= 0.05 - 1e-9
    # stopped early: 2 calls reach the budget, one sequential in-flight at most
    assert 2 <= len(server.requests) <= 3
    rows = res.rows
    assert 1 <= len(rows) < len(inputs)
    assert [r["input"] for r in rows] == inputs[: len(rows)]
    for r in rows:
        assert r["output"] == {"solution": "Echo: %s" % r["input"]["question"]}


def test_budget_exceeded_stops_and_exits_zero(tmp_path, server):
    task = base_task(server.url)
    task["cost"] = {"prompt_cost_per_1k": P_RATE, "completion_cost_per_1k": C_RATE, "budget": 0.05}
    task["rate_limits"] = {"max_concurrent": 1}
    inputs = qrows(8)
    res = run_cli(tmp_path, task, inputs)
    _check_budget_stop(res, server, inputs)
    assert res.summary["cost"]["budget"] == approx(0.05)


def test_budget_cli_flag(tmp_path, server):
    task = base_task(server.url)
    task["cost"] = {"prompt_cost_per_1k": P_RATE, "completion_cost_per_1k": C_RATE}
    inputs = qrows(8)
    res = run_cli(tmp_path, task, inputs, extra_args=["--budget", "0.05", "--max-concurrent", "1"])
    _check_budget_stop(res, server, inputs)
    assert res.summary["cost"]["budget"] == approx(0.05)


# ------------------------------------------------------------ rate limits


def test_max_concurrent_from_config(tmp_path, server):
    server.default_delay = 0.15
    task = base_task(server.url, rpm=6000)
    task["rate_limits"] = {"max_concurrent": 1}
    inputs = qrows(5)
    res = run_cli(tmp_path, task, inputs)
    assert res.returncode == 0, res.stderr
    assert server.max_inflight == 1
    assert len(server.requests) == 5
    assert [r["input"] for r in res.rows] == inputs


def test_max_concurrent_cli_flag(tmp_path, server):
    server.default_delay = 0.15
    task = base_task(server.url, rpm=6000)
    inputs = qrows(8)
    res = run_cli(tmp_path, task, inputs, extra_args=["--max-concurrent", "2"])
    assert res.returncode == 0, res.stderr
    assert server.max_inflight <= 2
    assert len(server.requests) == 8


def test_max_concurrent_from_defaults_multi(tmp_path, server):
    server.default_delay = 0.1
    cfg = tmp_path / "multi.yaml"
    defaults = {
        "api_url": server.url,
        "model": "gpt-4",
        "generation": {"max_tokens": 64},
        "rate_limits": {"rpm": 6000, "max_concurrent": 1},
    }
    tasks = {
        "a": {"prompt": {"user": "{question}"}, "output_field": "out"},
        "b": {"prompt": {"user": "{question}"}, "output_field": "out",
              "rate_limits": {"rpm": 3000}},
    }
    write_multi(cfg, defaults, tasks)
    write_jsonl(tmp_path / "a.jsonl", [{"question": "a%d" % i} for i in range(3)])
    write_jsonl(tmp_path / "b.jsonl", [{"question": "b%d" % i} for i in range(3)])
    out = tmp_path / "out"
    res = run_args(["--config", cfg, "--input", "a=%s" % (tmp_path / "a.jsonl"),
                    "--input", "b=%s" % (tmp_path / "b.jsonl"), "--output", out])
    assert res.returncode == 0, res.stderr
    assert len(server.requests) == 6
    # per-task override of rpm keeps max_concurrent from defaults
    assert server.max_inflight == 1


def test_judge_calls_share_concurrency_limit(tmp_path, server):
    from test_multitask import judge_task, judge_user

    server.default_delay = 0.1
    rows = []
    for i in range(3):
        server.script["p%d" % i] = ["resp%d" % i]
        server.script[judge_user("resp%d" % i, "c")] = ["9"]
        rows.append({"prompt_text": "p%d" % i, "criteria": "c"})
    task = judge_task(server.url)
    task["rate_limits"] = {"max_concurrent": 1}
    res = run_cli(tmp_path, task, rows)
    assert res.returncode == 0, res.stderr
    assert len(server.requests) == 6
    assert server.max_inflight == 1
    assert [r["result"]["passed"] for r in res.rows] == [True, True, True]


def test_concurrent_rows_keep_input_order(tmp_path, server):
    inputs = qrows(6)
    # earlier rows respond slower than later ones
    for i in range(6):
        server.delays["q%d" % i] = 0.05 * (6 - i)
    task = plain_task(server.url, rpm=6000)
    task["rate_limits"] = {"max_concurrent": 6}
    res = run_cli(tmp_path, task, inputs)
    assert res.returncode == 0, res.stderr
    rows = res.rows
    assert [r["input"] for r in rows] == inputs
    for r in rows:
        assert r["output"] == {"solution": "Echo: %s" % r["input"]["question"]}


def test_tpm_reservation_limits_overlap(tmp_path, server):
    # Each request reserves ~1 + 400 tokens; at most two fit in a 1000 TPM
    # budget at once, so no more than two requests may be in flight.
    server.default_delay = 0.3
    task = plain_task(server.url, rpm=6000, generation={"scheme": "greedy", "max_tokens": 400})
    task["rate_limits"] = {"tpm": 1000, "max_concurrent": 10}
    inputs = qrows(4)
    res = run_cli(tmp_path, task, inputs)
    assert res.returncode == 0, res.stderr
    assert len(server.requests) == 4
    assert server.max_inflight <= 2
    assert [r["input"] for r in res.rows] == inputs


def test_tpm_cli_flag(tmp_path, server):
    server.default_delay = 0.3
    task = plain_task(server.url, rpm=6000, generation={"scheme": "greedy", "max_tokens": 400})
    inputs = qrows(4)
    res = run_cli(tmp_path, task, inputs, extra_args=["--tpm", "1000", "--max-concurrent", "10"])
    assert res.returncode == 0, res.stderr
    assert len(server.requests) == 4
    assert server.max_inflight <= 2


# ------------------------------------------------------- structured output

SCHEMA = {
    "type": "object",
    "required": ["code", "explanation"],
    "properties": {"code": {"type": "string"}, "explanation": {"type": "string"}},
}

VALID = {"code": "def add(a, b): return a + b", "explanation": "Simple addition function"}


def schema_task(url, scheme="greedy", schema=SCHEMA, evaluation=False, **gen):
    t = base_task(url, rpm=6000)
    if not evaluation:
        t.pop("evaluation", None)
    g = {"scheme": scheme, "max_tokens": 128}
    if scheme != "greedy":
        g["temperature"] = 0.7
    g.update(gen)
    t["generation"] = g
    t["output_schema"] = schema
    t["output_field"] = "code"
    return t


def test_schema_success_stores_parsed_json(tmp_path, server):
    server.script["q0"] = [json.dumps(VALID)]
    res = run_cli(tmp_path, schema_task(server.url), qrows(1))
    assert res.returncode == 0, res.stderr
    rec = res.rows[0]
    assert rec["output"] == {"code": VALID}
    assert rec["result"]["schema_valid"] is True
    assert rec["result"]["passed"] is not False


def test_schema_missing_required_field(tmp_path, server):
    server.script["q0"] = [json.dumps({"code": "x"})]
    res = run_cli(tmp_path, schema_task(server.url), qrows(1))
    assert res.returncode == 0, res.stderr
    rec = res.rows[0]
    assert rec["output"] is None
    assert rec["result"]["passed"] is False
    assert rec["result"]["schema_valid"] is False
    err = rec["result"]["schema_error"]
    assert isinstance(err, str) and "explanation" in err


def test_schema_invalid_json_is_failure(tmp_path, server):
    server.script["q0"] = ["this is not json {"]
    res = run_cli(tmp_path, schema_task(server.url, scheme="sample"), qrows(1))
    assert res.returncode == 0, res.stderr
    rec = res.rows[0]
    assert rec["output"] is None
    assert rec["result"]["passed"] is False
    assert rec["result"]["schema_valid"] is False
    assert isinstance(rec["result"]["schema_error"], str) and rec["result"]["schema_error"]


@pytest.mark.parametrize(
    "schema,good,bad",
    [
        ({"type": "object", "properties": {"n": {"type": "integer"}}}, {"n": 3}, {"n": "3"}),
        ({"type": "array", "items": {"type": "number"}}, [1, 2.5], [1, "x"]),
        ({"type": "string", "enum": ["a", "b"]}, "a", "c"),
        ({"type": "number", "minimum": 1, "maximum": 10}, 10, 11),
        ({"type": "number", "minimum": 1}, 1, 0),
        ({"type": "string", "minLength": 2}, "ab", "a"),
        ({"type": "string", "maxLength": 3}, "abc", "abcd"),
        ({"type": "string", "pattern": "^[a-z]+$"}, "abc", "ab1"),
        ({"type": "boolean"}, True, 1),
        ({"type": "object", "properties": {"x": {"type": "object", "required": ["y"]}}},
         {"x": {"y": None}}, {"x": {}}),
    ],
)
def test_schema_keywords(tmp_path, server, schema, good, bad):
    server.script["q0"] = [json.dumps(good)]
    server.script["q1"] = [json.dumps(bad)]
    res = run_cli(tmp_path, schema_task(server.url, schema=schema), qrows(2))
    assert res.returncode == 0, res.stderr
    r0, r1 = res.rows
    assert r0["result"]["schema_valid"] is True
    assert r0["output"] == {"code": good}
    assert r1["result"]["schema_valid"] is False
    assert r1["result"]["passed"] is False
    assert r1["output"] is None
    assert isinstance(r1["result"]["schema_error"], str) and r1["result"]["schema_error"]


def test_schema_rejection_retries_without_evaluation(tmp_path, server):
    server.script["q0"] = ["not json", json.dumps({"code": "x"}), json.dumps(VALID), json.dumps(VALID)]
    res = run_cli(tmp_path, schema_task(server.url, scheme="rejection", n=5), qrows(1))
    assert res.returncode == 0, res.stderr
    assert len(server.requests) == 3
    rec = res.rows[0]
    assert rec["output"] == {"code": VALID}
    assert rec["result"]["passed"] is True
    assert rec["result"]["attempts"] == 3


def test_schema_failure_skips_evaluation(tmp_path, server):
    # "#### 0" would match the expected answer, but it is not valid JSON
    server.script["q0"] = ["#### 0"]
    res = run_cli(tmp_path, schema_task(server.url, evaluation=True), qrows(1))
    assert res.returncode == 0, res.stderr
    rec = res.rows[0]
    assert rec["result"]["passed"] is False
    assert rec["result"]["schema_valid"] is False
    assert rec["output"] is None


def test_schema_failure_skips_judge_call(tmp_path, server):
    from test_multitask import judge_task

    server.script["p"] = ["not json"]
    task = judge_task(server.url)
    task["output_schema"] = SCHEMA
    res = run_cli(tmp_path, task, [{"prompt_text": "p", "criteria": "c"}])
    assert res.returncode == 0, res.stderr
    assert len(server.requests) == 1  # no judge request
    rec = res.rows[0]
    assert rec["result"]["passed"] is False
    assert rec["result"]["schema_valid"] is False


def test_schema_valid_then_evaluation_runs(tmp_path, server):
    from test_multitask import judge_task, judge_user

    resp = json.dumps(VALID)
    server.script["p"] = [resp]
    server.script[judge_user(resp, "c")] = ["9"]
    task = judge_task(server.url)
    task["output_schema"] = SCHEMA
    res = run_cli(tmp_path, task, [{"prompt_text": "p", "criteria": "c"}])
    assert res.returncode == 0, res.stderr
    assert len(server.requests) == 2
    rec = res.rows[0]
    assert rec["result"]["passed"] is True
    assert rec["result"]["schema_valid"] is True
    assert rec["output"] == {"response": VALID}


# ------------------------------------------------------------------ resume


def _prior_record(row):
    return {
        "input": row,
        "output": {"solution": "PRIOR"},
        "result": {"passed": True, "extracted_answer": row["answer"], "attempts": 1},
        "meta": {},
    }


def test_resume_skips_completed_rows_and_appends(tmp_path, server):
    inputs = qrows(5)
    out = tmp_path / "output.jsonl"
    prior = [_prior_record(r) for r in inputs[:2]]
    write_jsonl(out, prior)
    task = plain_task(server.url)
    res = run_cli(tmp_path, task, inputs, extra_args=["--resume"])
    assert res.returncode == 0, res.stderr
    users = sorted(r["messages"][-1]["content"] for r in server.requests)
    assert users == ["q2", "q3", "q4"]
    rows = res.rows
    assert len(rows) == 5
    assert rows[:2] == prior
    assert [r["input"] for r in rows] == inputs
    for r in rows[2:]:
        assert r["output"] == {"solution": "Echo: %s" % r["input"]["question"]}
    s = res.summary
    assert s["total"] == 3
    assert s["resumed_from"] == 2


def test_resume_summary_counts_only_new_rows(tmp_path, server):
    inputs = qrows(4)
    out = tmp_path / "output.jsonl"
    write_jsonl(out, [_prior_record(inputs[0])])
    server.script["q1"] = ["#### 1"]
    server.script["q2"] = ["#### 99"]
    server.script["q3"] = ["#### 3"]
    res = run_cli(tmp_path, base_task(server.url), inputs, extra_args=["--resume"])
    assert res.returncode == 0, res.stderr
    s = res.summary
    assert s["total"] == 3
    assert s["passed"] == 2
    assert s["failed"] == 1
    assert s["resumed_from"] == 1
    assert len(res.rows) == 4


def test_resume_when_output_missing_processes_all(tmp_path, server):
    inputs = qrows(3)
    res = run_cli(tmp_path, plain_task(server.url), inputs, extra_args=["--resume"])
    assert res.returncode == 0, res.stderr
    assert len(server.requests) == 3
    assert [r["input"] for r in res.rows] == inputs
    assert res.summary["total"] == 3


def test_resume_all_complete_makes_no_calls(tmp_path, server):
    inputs = qrows(2)
    out = tmp_path / "output.jsonl"
    prior = [_prior_record(r) for r in inputs]
    write_jsonl(out, prior)
    res = run_cli(tmp_path, plain_task(server.url), inputs, extra_args=["--resume"])
    assert res.returncode == 0, res.stderr
    assert server.requests == []
    assert res.rows == prior
    assert res.summary["total"] == 0
    assert res.summary["resumed_from"] == 2


def test_without_resume_output_is_overwritten(tmp_path, server):
    inputs = qrows(2)
    out = tmp_path / "output.jsonl"
    write_jsonl(out, [_prior_record(inputs[0])])
    res = run_cli(tmp_path, plain_task(server.url), inputs)
    assert res.returncode == 0, res.stderr
    assert len(server.requests) == 2
    assert len(res.rows) == 2
    assert "resumed_from" not in res.summary


def test_resume_reprocesses_incomplete_multi_solution_row(tmp_path, server):
    inputs = qrows(3)
    out = tmp_path / "output.jsonl"
    complete = {
        "input": inputs[0],
        "output": [{"solution": "#### 0", "icl_setup": None}, {"solution": "#### 0", "icl_setup": None}],
        "result": {"passed": 2, "failed": 0, "attempts": 2},
        "meta": [],
    }
    incomplete = {
        "input": inputs[1],
        "output": [{"solution": "#### 1", "icl_setup": None}],
        "result": {"passed": 1, "failed": 3, "attempts": 4},
        "meta": [],
    }
    write_jsonl(out, [complete, incomplete])
    server.script["q1"] = ["#### 1"]
    server.script["q2"] = ["#### 2"]
    task = base_task(server.url, generation={"scheme": "rejection", "temperature": 0.7, "n": 4})
    task["num_solutions"] = 2
    res = run_cli(tmp_path, task, inputs, extra_args=["--resume"])
    assert res.returncode == 0, res.stderr
    users = {r["messages"][-1]["content"] for r in server.requests}
    assert users == {"q1", "q2"}
    assert len(server.requests_for("q1")) == 2
    assert len(server.requests_for("q2")) == 2
    rows = res.rows
    assert rows[0] == complete
    last = {}
    for r in rows:
        last[r["input"]["question"]] = r
    assert set(last) == {"q0", "q1", "q2"}
    assert last["q1"]["result"]["passed"] == 2
    assert last["q2"]["result"]["passed"] == 2
    s = res.summary
    assert s["resumed_from"] == 1
    assert s["total"] == 2


def test_resume_multi_task_per_task_files(tmp_path, server):
    cfg = tmp_path / "multi.yaml"
    defaults = {"api_url": server.url, "model": "gpt-4", "rpm": 600, "generation": {"max_tokens": 64}}
    tasks = {
        "a": {"prompt": {"user": "{question}"}, "output_field": "out"},
        "b": {"prompt": {"user": "{question}"}, "output_field": "out"},
    }
    write_multi(cfg, defaults, tasks)
    a_rows = [{"question": "a%d" % i} for i in range(3)]
    b_rows = [{"question": "b%d" % i} for i in range(3)]
    write_jsonl(tmp_path / "a.jsonl", a_rows)
    write_jsonl(tmp_path / "b.jsonl", b_rows)
    out = tmp_path / "out"
    out.mkdir()
    prior_a = [{"input": r, "output": {"out": "PRIOR"}, "result": {"passed": None, "extracted_answer": None, "attempts": 1}, "meta": {}} for r in a_rows[:2]]
    write_jsonl(out / "a.jsonl", prior_a)
    res = run_args(["--config", cfg, "--input", "a=%s" % (tmp_path / "a.jsonl"),
                    "--input", "b=%s" % (tmp_path / "b.jsonl"), "--output", out, "--resume"])
    assert res.returncode == 0, res.stderr
    users = sorted(r["messages"][-1]["content"] for r in server.requests)
    assert users == ["a2", "b0", "b1", "b2"]
    a_out = read_jsonl(out / "a.jsonl")
    b_out = read_jsonl(out / "b.jsonl")
    assert a_out[:2] == prior_a
    assert [r["input"] for r in a_out] == a_rows
    assert [r["input"] for r in b_out] == b_rows
    assert res.summary["total"] == 4
    assert "resumed_from" in res.summary


# ----------------------------------------------------------------- dry run


def words(n, tag):
    return " ".join("%s%d" % (tag, i) for i in range(n))


def test_dry_run_estimates_and_makes_no_calls(tmp_path, server):
    cfg = tmp_path / "multi.yaml"
    defaults = {
        "api_url": server.url,
        "model": "gpt-4",
        "rpm": 10,
        "rate_limits": {"rpm": 10},
        "generation": {"max_tokens": 50},
        "cost": {"prompt_cost_per_1k": P_RATE, "completion_cost_per_1k": C_RATE},
    }
    tasks = {"gsm": {"prompt": {"user": "{question}"}, "output_field": "out"}}
    write_multi(cfg, defaults, tasks)
    # prompt word counts 90, 100, 110 -> average 100 -> 133 tokens each
    rows = [{"question": words(90, "a")}, {"question": words(100, "b")}, {"question": words(110, "c")}]
    write_jsonl(tmp_path / "gsm.jsonl", rows)
    out = tmp_path / "out"
    res = run_args(["--config", cfg, "--input", "gsm=%s" % (tmp_path / "gsm.jsonl"),
                    "--output", out, "--dry-run"])
    assert res.returncode == 0, res.stderr
    assert server.requests == []
    est = json.loads(res.stdout.strip())
    t = est["tasks"]["gsm"]
    assert t["inputs"] == 3
    assert t["est_prompt_tokens"] == pytest.approx(399, abs=3)
    assert t["est_completion_tokens"] == 150
    assert t["est_total_tokens"] == pytest.approx(549, abs=3)
    assert t["est_cost"] == pytest.approx(0.699, abs=0.01)
    assert est["total_inputs"] == 3
    assert est["est_total_tokens"] == pytest.approx(549, abs=3)
    assert est["est_total_cost"] == pytest.approx(0.699, abs=0.01)
    assert est["est_time_minutes"] == pytest.approx(0.3, abs=0.051)


def test_dry_run_multi_task_totals_and_rejection_time(tmp_path, server):
    cfg = tmp_path / "multi.yaml"
    defaults = {
        "api_url": server.url,
        "model": "gpt-4",
        "rpm": 12,
        "rate_limits": {"rpm": 12},
        "generation": {"max_tokens": 100},
    }
    tasks = {
        "rej": {"prompt": {"user": "{question}"}, "output_field": "out",
                "generation": {"scheme": "rejection", "temperature": 0.7, "n": 4},
                "evaluation": {"type": "exact_match", "answer_field": "answer", "extract": "last_number"}},
        "gr": {"prompt": {"user": "{question}"}, "output_field": "out"},
    }
    write_multi(cfg, defaults, tasks)
    write_jsonl(tmp_path / "rej.jsonl", [{"question": words(10, "r"), "answer": "1"}] * 3)
    write_jsonl(tmp_path / "gr.jsonl", [{"question": words(10, "g")}] * 6)
    out = tmp_path / "out"
    res = run_args(["--config", cfg, "--input", "rej=%s" % (tmp_path / "rej.jsonl"),
                    "--input", "gr=%s" % (tmp_path / "gr.jsonl"), "--output", out, "--dry-run"])
    assert res.returncode == 0, res.stderr
    assert server.requests == []
    est = json.loads(res.stdout.strip())
    assert est["tasks"]["rej"]["inputs"] == 3
    assert est["tasks"]["gr"]["inputs"] == 6
    assert est["total_inputs"] == 9
    gr = est["tasks"]["gr"]
    assert gr["est_completion_tokens"] == 600
    assert gr["est_prompt_tokens"] == pytest.approx(6 * 13.3, abs=3)
    assert est["est_total_tokens"] == pytest.approx(
        sum(t["est_total_tokens"] for t in est["tasks"].values()), abs=1)
    # (3 * 4 + 6 * 1) / 12 = 1.5 minutes
    assert est["est_time_minutes"] == pytest.approx(1.5, abs=0.051)


def test_dry_run_invalid_config_fails(tmp_path, server):
    task = base_task(server.url)
    task["generation"] = {"scheme": "bogus"}
    res = run_cli(tmp_path, task, qrows(1), extra_args=["--dry-run"])
    assert res.returncode == 1
    assert server.requests == []


# ---------------------------------------------------------------- progress

PROGRESS_RE = re.compile(
    r"\[(\d+)/(\d+)\] (\d+)% complete"
    r"(?: \| (\d+) passed, (\d+) failed)?"
    r" \| [\d.]+ rpm"
    r"(?: \| \$([\d.]+) spent)?"
    r" \| ETA: \S+"
)


def progress_lines(stderr):
    return [m for m in (PROGRESS_RE.search(l) for l in stderr.splitlines()) if m]


def test_progress_with_eval_and_cost(tmp_path, server):
    for i in range(10):
        server.script["q%d" % i] = ["#### %d" % (i if i < 8 else 99)]
    task = base_task(server.url, rpm=6000)
    task["cost"] = {"prompt_cost_per_1k": P_RATE, "completion_cost_per_1k": C_RATE}
    res = run_cli(tmp_path, task, qrows(10), extra_args=["--progress"])
    assert res.returncode == 0, res.stderr
    lines = progress_lines(res.stderr)
    assert lines, res.stderr
    for m in lines:
        assert m.group(2) == "10"
        assert m.group(4) is not None
        assert m.group(6) is not None
    final = [m for m in lines if m.group(1) == "10"]
    assert final, res.stderr
    m = final[-1]
    assert m.group(3) == "100"
    assert (m.group(4), m.group(5)) == ("8", "2")
    assert float(m.group(6)) == pytest.approx(10 * CALL_COST, abs=0.006)
    # stdout still holds the JSON summary only
    assert res.summary["total"] == 10


def test_progress_without_eval_or_cost(tmp_path, server):
    res = run_cli(tmp_path, plain_task(server.url, rpm=6000), qrows(10), extra_args=["--progress"])
    assert res.returncode == 0, res.stderr
    lines = progress_lines(res.stderr)
    assert lines, res.stderr
    assert any(m.group(1) == "10" and m.group(3) == "100" for m in lines)
    for m in lines:
        assert m.group(4) is None
        assert m.group(6) is None
    assert "passed," not in res.stderr
    assert "spent" not in res.stderr


def test_no_progress_flag_no_progress_output(tmp_path, server):
    res = run_cli(tmp_path, base_task(server.url), qrows(3))
    assert res.returncode == 0, res.stderr
    assert progress_lines(res.stderr) == []
