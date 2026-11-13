"""Part 5: rate limits (rpm/tpm/max_concurrent), cost tracking & budget,
structured output validation, resume, dry-run and progress reporting."""

import json
import re
import subprocess
import sys
import threading
import time

import pytest

from conftest import (ROOT, SUBPROCESS_TIMEOUT, Reply, clean_env,
                      make_config, system_content, user_content)


def base_cfg(url, scheme="greedy", evaluation="default", rate_limits=None,
             cost=None, **gen):
    cfg = make_config(url, scheme=scheme, evaluation=evaluation, **gen)
    t = cfg["task"]
    del t["rpm"]
    t["rate_limits"] = rate_limits if rate_limits is not None else \
        {"rpm": 6000, "max_concurrent": 10}
    if cost is not None:
        t["cost"] = cost
    return cfg


def rows_n(n, answer="5"):
    return [{"question": f"q{i}", "answer": answer} for i in range(n)]


def popen_run(runner, cfg, rows, extra=()):
    cfg_path = runner.write_config(cfg)
    inp = runner.write_rows(rows)
    out = runner.tmp / "out.jsonl"
    log = open(runner.tmp / "proc.log", "w")
    cmd = [sys.executable, str(ROOT / "rejector.py"), "run", "--config",
           str(cfg_path), "--input", str(inp), "--output", str(out), *extra]
    proc = subprocess.Popen(cmd, cwd=str(ROOT), stdout=log,
                            stderr=subprocess.STDOUT, env=clean_env(),
                            stdin=subprocess.DEVNULL)
    return proc, log


def stop(proc, log):
    try:
        proc.kill()
    finally:
        try:
            proc.wait(timeout=10)
        finally:
            log.close()


def cli(*args):
    cmd = [sys.executable, str(ROOT / "rejector.py"), "run", *map(str, args)]
    return subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True,
                          timeout=SUBPROCESS_TIMEOUT, env=clean_env(),
                          stdin=subprocess.DEVNULL)


def read_jsonl(path):
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()]


# ------------------------------------------------------------ rate limits

def test_max_concurrent_caps_in_flight(server, runner):
    server.responder = lambda b, i: Reply("#### 5", delay=1.5)
    cfg = base_cfg(server.url, rate_limits={"rpm": 6000, "max_concurrent": 1})
    r = runner.run(cfg, rows_n(6))
    assert r.code == 0, r.stderr
    assert len(r.rows) == 6
    assert server.max_in_flight == 1, server.max_in_flight


def test_max_concurrent_cli_flag(server, runner):
    server.responder = lambda b, i: Reply("#### 5", delay=0.3)
    cfg = base_cfg(server.url, rate_limits={"rpm": 6000,
                                            "max_concurrent": 10})
    r = runner.run(cfg, rows_n(6), extra=["--max-concurrent", "1"])
    assert r.code == 0, r.stderr
    assert len(r.rows) == 6
    assert server.max_in_flight == 1


def test_max_concurrent_not_bounded_by_default_rpm_rows_ordered(server,
                                                                runner):
    # earlier rows respond slower; output order must still follow input
    def resp(body, idx):
        q = user_content(body)
        k = int(q[1:])
        return Reply(f"#### {k}", delay=0.1 * (6 - k))
    server.responder = resp
    rows = [{"question": f"q{i}", "answer": str(i)} for i in range(6)]
    cfg = base_cfg(server.url, rate_limits={"rpm": 6000, "max_concurrent": 6})
    r = runner.run(cfg, rows)
    assert r.code == 0, r.stderr
    assert [row["input"] for row in r.rows] == rows
    assert [row["output"]["solution"] for row in r.rows] == \
        [f"#### {i}" for i in range(6)]
    assert all(row["result"]["passed"] for row in r.rows)


def test_rpm_omitted_disables_rpm_limit(server, runner):
    server.responder = lambda b, i: Reply("#### 5")
    cfg = base_cfg(server.url, rate_limits={"max_concurrent": 4})
    start = time.monotonic()
    r = runner.run(cfg, rows_n(20))
    wall = time.monotonic() - start
    assert r.code == 0, r.stderr
    assert len(r.rows) == 20
    # the previous implicit default of 60 rpm would need ~19s
    assert wall < 15, wall


def _count_after(server, runner, cfg, rows, seconds, extra=()):
    """Start the run, wait for the first request (max 20s), then wait
    ``seconds`` more and return the number of requests seen so far."""
    proc, log = popen_run(runner, cfg, rows, extra)
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            with server.lock:
                if server.requests:
                    break
            if proc.poll() is not None:
                break
            time.sleep(0.05)
        time.sleep(seconds)
        with server.lock:
            return len(server.requests)
    finally:
        stop(proc, log)


def test_rpm_sliding_window_bounds_requests(server, runner):
    server.responder = lambda b, i: Reply("#### 5")
    cfg = base_cfg(server.url, rate_limits={"rpm": 3, "max_concurrent": 10})
    n = _count_after(server, runner, cfg, rows_n(10), 3.0)
    assert 1 <= n <= 3, n


def test_tpm_bounds_requests_in_window(server, runner):
    # each request reports 300 actual tokens; tpm 1000 -> at most 4 requests
    # can start within one 60s window (reservations: ~50 tokens each)
    server.responder = lambda b, i: Reply("#### 5", prompt_tokens=10,
                                          completion_tokens=290)
    cfg = base_cfg(server.url, max_tokens=50,
                   rate_limits={"rpm": 6000, "tpm": 1000,
                                "max_concurrent": 1})
    n = _count_after(server, runner, cfg, rows_n(12), 3.0)
    assert 1 <= n <= 4, n


def test_tpm_cli_flag(server, runner):
    server.responder = lambda b, i: Reply("#### 5", prompt_tokens=10,
                                          completion_tokens=290)
    cfg = base_cfg(server.url, max_tokens=50,
                   rate_limits={"rpm": 6000, "max_concurrent": 1})
    n = _count_after(server, runner, cfg, rows_n(12), 3.0,
                     extra=["--tpm", "1000"])
    assert 1 <= n <= 4, n


def test_tpm_reservation_uses_max_tokens(server, runner):
    # reservation = est prompt tokens + max_tokens (400) -> only 2 requests
    # fit in a 1000 token budget even though actual usage is tiny
    server.responder = lambda b, i: Reply("#### 5", prompt_tokens=1,
                                          completion_tokens=1, delay=4.0)
    cfg = base_cfg(server.url, max_tokens=400,
                   rate_limits={"rpm": 6000, "tpm": 1000,
                                "max_concurrent": 10})
    n = _count_after(server, runner, cfg, rows_n(10), 1.5)
    assert 1 <= n <= 2, n


def test_multitask_rate_limits_defaults_merge(server, tmp_path):
    server.responder = lambda b, i: Reply("#### 5", delay=1.5)
    cfg = {
        "defaults": {"api_url": server.url, "model": "m",
                     "rate_limits": {"rpm": 6000, "max_concurrent": 1},
                     "generation": {"max_tokens": 20}},
        "tasks": {
            "a": {"prompt": {"user": "{question}"},
                  "rate_limits": {"rpm": 3000},
                  "output_field": "solution"},
        },
    }
    p = tmp_path / "multi.yaml"
    p.write_text(json.dumps(cfg))
    inp = tmp_path / "a.jsonl"
    inp.write_text("".join(json.dumps(r) + "\n" for r in rows_n(5)))
    out = tmp_path / "res"
    out.mkdir()
    proc = cli("--config", p, "--input", f"a={inp}", "--output", out)
    assert proc.returncode == 0, proc.stderr
    assert len(read_jsonl(out / "a.jsonl")) == 5
    assert server.max_in_flight == 1


# ------------------------------------------------------------ cost

COST = {"prompt_cost_per_1k": 0.01, "completion_cost_per_1k": 0.03,
        "budget": 50.0}


def test_cost_summary(server, runner):
    server.responder = lambda b, i: Reply("#### 5", prompt_tokens=1000,
                                          completion_tokens=500)
    cfg = base_cfg(server.url, cost=dict(COST))
    r = runner.run(cfg, rows_n(2))
    assert r.code == 0, r.stderr
    c = r.summary["cost"]
    assert c["prompt"] == pytest.approx(0.02, abs=1e-6)
    assert c["completion"] == pytest.approx(0.03, abs=1e-6)
    assert c["total"] == pytest.approx(0.05, abs=1e-6)
    assert c["budget"] == pytest.approx(50.0)
    assert c["budget_remaining"] == pytest.approx(49.95, abs=1e-6)
    assert c["budget_exceeded"] is False


def test_no_cost_config_omits_cost(server, runner):
    server.responder = lambda b, i: Reply("#### 5")
    r = runner.run(base_cfg(server.url), rows_n(2))
    assert r.code == 0, r.stderr
    assert "cost" not in r.summary


def test_cost_includes_judge_calls(server, runner):
    def resp(body, idx):
        if system_content(body) == "judge":
            return Reply("9", prompt_tokens=2000, completion_tokens=0)
        return Reply("essay", prompt_tokens=1000, completion_tokens=1000)
    server.responder = resp
    ev = {"type": "llm_judge", "threshold": 5, "extract": "first_number",
          "judge_prompt": {"system": "judge",
                           "user": "{question} {__response__}"}}
    cfg = base_cfg(server.url, evaluation=ev,
                   cost={"prompt_cost_per_1k": 0.01,
                         "completion_cost_per_1k": 0.03})
    r = runner.run(cfg, rows_n(1))
    assert r.code == 0, r.stderr
    c = r.summary["cost"]
    # gen: 0.01 + 0.03; judge: 0.02
    assert c["prompt"] == pytest.approx(0.03, abs=1e-6)
    assert c["completion"] == pytest.approx(0.03, abs=1e-6)
    assert c["total"] == pytest.approx(0.06, abs=1e-6)


def test_cost_includes_every_rejection_attempt(server, runner):
    server.responder = lambda b, i: Reply("#### 5" if i == 2 else "#### 0",
                                          prompt_tokens=1000,
                                          completion_tokens=0)
    cfg = base_cfg(server.url, scheme="rejection", n=5,
                   cost={"prompt_cost_per_1k": 0.1,
                         "completion_cost_per_1k": 0.0})
    r = runner.run(cfg, rows_n(1))
    assert r.code == 0, r.stderr
    assert r.summary["cost"]["total"] == pytest.approx(0.3, abs=1e-6)


def _budget_cfg(url, budget=None):
    cost = {"prompt_cost_per_1k": 0.0, "completion_cost_per_1k": 0.6}
    if budget is not None:
        cost["budget"] = budget
    return base_cfg(url, cost=cost,
                    rate_limits={"rpm": 6000, "max_concurrent": 1})


def _check_budget_stop(server, r, rows):
    assert r.code == 0, r.stderr
    assert len(server.requests) == 2
    assert [row["input"] for row in r.rows] == rows[:2]
    c = r.summary["cost"]
    assert c["total"] == pytest.approx(1.2, abs=1e-6)
    assert c["budget"] == pytest.approx(1.0)
    assert c["budget_exceeded"] is True


def test_budget_exceeded_stops_and_exits_zero(server, runner):
    server.responder = lambda b, i: Reply("#### 5", prompt_tokens=0,
                                          completion_tokens=1000)
    rows = rows_n(5)
    r = runner.run(_budget_cfg(server.url, 1.0), rows)
    _check_budget_stop(server, r, rows)


def test_budget_cli_flag(server, runner):
    server.responder = lambda b, i: Reply("#### 5", prompt_tokens=0,
                                          completion_tokens=1000)
    rows = rows_n(5)
    r = runner.run(_budget_cfg(server.url), rows, extra=["--budget", "1.0"])
    _check_budget_stop(server, r, rows)


def test_budget_not_reached(server, runner):
    server.responder = lambda b, i: Reply("#### 5", prompt_tokens=0,
                                          completion_tokens=1000)
    r = runner.run(_budget_cfg(server.url, 10.0), rows_n(3))
    assert r.code == 0, r.stderr
    assert len(r.rows) == 3
    c = r.summary["cost"]
    assert c["total"] == pytest.approx(1.8, abs=1e-6)
    assert c["budget_remaining"] == pytest.approx(8.2, abs=1e-6)
    assert c["budget_exceeded"] is False


def test_multitask_cost_defaults_merge(server, tmp_path):
    server.responder = lambda b, i: Reply("x", prompt_tokens=1000,
                                          completion_tokens=1000)
    cfg = {
        "defaults": {"api_url": server.url, "model": "m",
                     "rate_limits": {"rpm": 6000},
                     "cost": {"prompt_cost_per_1k": 0.01,
                              "completion_cost_per_1k": 0.03,
                              "budget": 100.0}},
        "tasks": {
            "a": {"prompt": {"user": "{question}"}},
            "b": {"prompt": {"user": "{question}"},
                  "cost": {"prompt_cost_per_1k": 0.1}},
        },
    }
    p = tmp_path / "multi.yaml"
    p.write_text(json.dumps(cfg))
    ia = tmp_path / "a.jsonl"
    ib = tmp_path / "b.jsonl"
    ia.write_text(json.dumps({"question": "qa"}) + "\n")
    ib.write_text(json.dumps({"question": "qb"}) + "\n")
    out = tmp_path / "res"
    out.mkdir()
    proc = cli("--config", p, "--input", f"a={ia}", "--input", f"b={ib}",
               "--output", out)
    assert proc.returncode == 0, proc.stderr
    c = json.loads(proc.stdout.strip())["cost"]
    # a: 0.01 + 0.03 ; b: 0.1 + 0.03 (completion rate inherited)
    assert c["prompt"] == pytest.approx(0.11, abs=1e-6)
    assert c["completion"] == pytest.approx(0.06, abs=1e-6)
    assert c["total"] == pytest.approx(0.17, abs=1e-6)
    assert c["budget"] == pytest.approx(100.0)
    assert c["budget_exceeded"] is False


# ------------------------------------------------------------ schema

SCHEMA = {"type": "object", "required": ["code", "explanation"],
          "properties": {"code": {"type": "string"},
                         "explanation": {"type": "string"}}}


def schema_cfg(url, schema=None, scheme="greedy", evaluation=None, **gen):
    cfg = base_cfg(url, scheme=scheme, evaluation=evaluation, **gen)
    cfg["task"]["output_schema"] = schema or SCHEMA
    cfg["task"]["output_field"] = "code"
    return cfg


def test_schema_success_stores_parsed_json(server, runner):
    obj = {"code": "def add(a, b): return a + b",
           "explanation": "Simple addition function"}
    server.responder = lambda b, i: Reply(json.dumps(obj))
    r = runner.run(schema_cfg(server.url), rows_n(1))
    assert r.code == 0, r.stderr
    row = r.rows[0]
    assert row["output"] == {"code": obj}
    assert row["result"]["passed"] is True
    assert row["result"]["schema_valid"] is True


def test_schema_missing_required_field(server, runner):
    server.responder = lambda b, i: Reply(json.dumps({"code": "x"}))
    r = runner.run(schema_cfg(server.url), rows_n(1))
    assert r.code == 0, r.stderr
    row = r.rows[0]
    assert row["output"] is None
    assert row["result"]["passed"] is False
    assert row["result"]["schema_valid"] is False
    err = row["result"]["schema_error"]
    assert isinstance(err, str) and "explanation" in err
    assert r.summary["failed"] == 1


def test_schema_invalid_json(server, runner):
    server.responder = lambda b, i: Reply("this is not json {")
    r = runner.run(schema_cfg(server.url, scheme="sample"), rows_n(1))
    assert r.code == 0, r.stderr
    row = r.rows[0]
    assert row["output"] is None
    assert row["result"]["passed"] is False
    assert row["result"]["schema_valid"] is False
    assert isinstance(row["result"]["schema_error"], str)
    assert row["result"]["schema_error"]


RICH = {"type": "object",
        "required": ["name", "age", "tags", "color"],
        "properties": {
            "name": {"type": "string", "minLength": 2, "maxLength": 5,
                     "pattern": "^[a-z]+$"},
            "age": {"type": "integer", "minimum": 0, "maximum": 120},
            "score": {"type": "number"},
            "ok": {"type": "boolean"},
            "tags": {"type": "array", "items": {"type": "string"}},
            "color": {"enum": ["red", "green"]},
            "extra": {"type": "null"}}}
GOOD = {"name": "bob", "age": 30, "score": 1.5, "ok": True,
        "tags": ["a", "b"], "color": "red", "extra": None}


@pytest.mark.parametrize("patch", [
    {"name": "b"},            # minLength
    {"name": "bobbyy"},       # maxLength
    {"name": "Bob"},          # pattern
    {"name": 5},              # type string
    {"age": -1},              # minimum
    {"age": 121},             # maximum
    {"age": 3.5},             # integer
    {"age": "3"},             # integer vs string
    {"score": "x"},           # number
    {"ok": "true"},           # boolean
    {"tags": ["a", 1]},       # items
    {"tags": "a"},            # array
    {"color": "blue"},        # enum
    {"extra": 0},             # null
], ids=["minLength", "maxLength", "pattern", "type_string", "minimum",
        "maximum", "integer_float", "integer_str", "number", "boolean",
        "items", "array", "enum", "null"])
def test_schema_rule_violations(server, runner, patch):
    obj = dict(GOOD)
    obj.update(patch)
    server.responder = lambda b, i: Reply(json.dumps(obj))
    r = runner.run(schema_cfg(server.url, schema=RICH), rows_n(1))
    assert r.code == 0, r.stderr
    row = r.rows[0]
    assert row["result"]["schema_valid"] is False
    assert row["result"]["passed"] is False
    assert row["output"] is None


def test_schema_rich_valid(server, runner):
    server.responder = lambda b, i: Reply(json.dumps(GOOD))
    r = runner.run(schema_cfg(server.url, schema=RICH), rows_n(1))
    assert r.code == 0, r.stderr
    row = r.rows[0]
    assert row["result"]["schema_valid"] is True
    assert row["result"]["passed"] is True
    assert row["output"] == {"code": GOOD}


def test_schema_top_level_array(server, runner):
    schema = {"type": "array", "items": {"type": "integer", "minimum": 1}}
    server.responder = lambda b, i: Reply(
        "[1, 2, 3]" if user_content(b) == "q0" else "[1, 0]")
    r = runner.run(schema_cfg(server.url, schema=schema), rows_n(2))
    assert r.code == 0, r.stderr
    assert r.rows[0]["output"] == {"code": [1, 2, 3]}
    assert r.rows[0]["result"]["schema_valid"] is True
    assert r.rows[1]["output"] is None
    assert r.rows[1]["result"]["schema_valid"] is False


def test_rejection_retries_on_schema_failure(server, runner):
    obj = {"code": "c", "explanation": "e"}
    server.responder = lambda b, i: Reply(
        json.dumps(obj) if i == 1 else json.dumps({"code": "c"}))
    r = runner.run(schema_cfg(server.url, scheme="rejection", n=3),
                   rows_n(1))
    assert r.code == 0, r.stderr
    row = r.rows[0]
    assert row["result"]["attempts"] == 2
    assert row["result"]["passed"] is True
    assert row["output"] == {"code": obj}
    assert len(server.requests) == 2


def test_rejection_schema_all_fail(server, runner):
    server.responder = lambda b, i: Reply("nope")
    r = runner.run(schema_cfg(server.url, scheme="rejection", n=3),
                   rows_n(1))
    assert r.code == 0, r.stderr
    row = r.rows[0]
    assert row["result"]["attempts"] == 3
    assert row["result"]["passed"] is False
    assert row["output"] is None


def test_schema_then_evaluation(server, runner):
    def resp(body, idx):
        q = user_content(body)
        if q == "q0":
            return Reply(json.dumps({"code": "#### 5", "explanation": "e"}))
        if q == "q1":
            return Reply(json.dumps({"code": "#### 7", "explanation": "e"}))
        return Reply(json.dumps({"code": "#### 5"}))
    server.responder = resp
    ev = {"type": "exact_match", "answer_field": "answer",
          "extract": "last_number"}
    r = runner.run(schema_cfg(server.url, evaluation=ev), rows_n(3))
    assert r.code == 0, r.stderr
    res = [row["result"] for row in r.rows]
    assert [x["passed"] for x in res] == [True, False, False]
    assert [x["schema_valid"] for x in res] == [True, True, False]
    assert r.rows[2]["output"] is None


def test_schema_failure_skips_judge(server, runner):
    def resp(body, idx):
        if system_content(body) == "judge":
            return Reply("9")
        if user_content(body) == "q0":
            return Reply(json.dumps({"code": "c", "explanation": "e"}))
        return Reply("not json")
    server.responder = resp
    ev = {"type": "llm_judge", "threshold": 5, "extract": "first_number",
          "judge_prompt": {"system": "judge", "user": "{__response__}"}}
    r = runner.run(schema_cfg(server.url, evaluation=ev), rows_n(2))
    assert r.code == 0, r.stderr
    judge_calls = [b for b in server.requests
                   if system_content(b) == "judge"]
    assert len(judge_calls) == 1
    assert r.rows[0]["result"]["passed"] is True
    assert r.rows[1]["result"]["passed"] is False
    assert r.rows[1]["result"]["schema_valid"] is False


# ------------------------------------------------------------ resume

def test_resume_skips_completed_rows(server, runner):
    server.responder = lambda b, i: Reply("#### 5")
    cfg = base_cfg(server.url)
    rows = rows_n(5)
    r1 = runner.run(cfg, rows[:3])
    assert r1.code == 0, r1.stderr
    server.requests.clear()
    r2 = runner.run(cfg, rows, extra=["--resume"])
    assert r2.code == 0, r2.stderr
    assert sorted(user_content(b) for b in server.requests) == ["q3", "q4"]
    assert [row["input"] for row in r2.rows] == rows
    s = r2.summary
    assert s["total"] == 2
    assert s["resumed_from"] == 3
    assert s["passed"] == 2
    assert s["failed"] == 0


def test_resume_without_existing_output(server, runner):
    server.responder = lambda b, i: Reply("#### 5")
    rows = rows_n(3)
    r = runner.run(base_cfg(server.url), rows, extra=["--resume"])
    assert r.code == 0, r.stderr
    assert [row["input"] for row in r.rows] == rows
    assert r.summary["total"] == 3
    assert r.summary["resumed_from"] == 0


def test_resume_all_complete_makes_no_calls(server, runner):
    server.responder = lambda b, i: Reply("#### 5")
    cfg = base_cfg(server.url)
    rows = rows_n(3)
    assert runner.run(cfg, rows).code == 0
    server.requests.clear()
    r = runner.run(cfg, rows, extra=["--resume"])
    assert r.code == 0, r.stderr
    assert server.requests == []
    assert len(r.rows) == 3
    assert r.summary["total"] == 0
    assert r.summary["resumed_from"] == 3


def test_no_resume_overwrites(server, runner):
    server.responder = lambda b, i: Reply("#### 5")
    cfg = base_cfg(server.url)
    rows = rows_n(3)
    assert runner.run(cfg, rows).code == 0
    r = runner.run(cfg, rows)
    assert r.code == 0, r.stderr
    assert len(r.rows) == 3
    assert "resumed_from" not in r.summary


def test_resume_reprocesses_incomplete_multi_solution_row(server, runner):
    phase = {"p": 1}

    def resp(body, idx):
        q = user_content(body)
        if phase["p"] == 1 and q == "q1" and idx == 0:
            return Reply("#### 0")
        if phase["p"] == 1 and q == "q1":
            return Reply("#### 0")
        return Reply("#### 5")
    server.responder = resp
    cfg = base_cfg(server.url, scheme="rejection", n=2)
    cfg["task"]["num_solutions"] = 2
    rows = rows_n(3)
    r1 = runner.run(cfg, rows[:2])
    assert r1.code == 0, r1.stderr
    assert [row["result"]["passed"] for row in r1.rows] == [2, 0]
    phase["p"] = 2
    server.requests.clear()
    r2 = runner.run(cfg, rows, extra=["--resume"])
    assert r2.code == 0, r2.stderr
    asked = {user_content(b) for b in server.requests}
    assert asked == {"q1", "q2"}
    out = r2.rows
    assert out[0]["input"] == rows[0]
    assert [row["input"] for row in out[-2:]] == rows[1:]
    assert [row["result"]["passed"] for row in out[-2:]] == [2, 2]
    assert r2.summary["resumed_from"] == 1
    assert r2.summary["total"] == 2


def test_resume_multitask_per_file(server, tmp_path):
    server.responder = lambda b, i: Reply("x")
    cfg = {
        "defaults": {"api_url": server.url, "model": "m",
                     "rate_limits": {"rpm": 6000}},
        "tasks": {"a": {"prompt": {"user": "{question}"}},
                  "b": {"prompt": {"user": "{question}"}}},
    }
    p = tmp_path / "multi.yaml"
    p.write_text(json.dumps(cfg))
    ra = [{"question": f"a{i}"} for i in range(3)]
    rb = [{"question": f"b{i}"} for i in range(3)]
    ia = tmp_path / "a.jsonl"
    ib = tmp_path / "b.jsonl"
    ia.write_text("".join(json.dumps(r) + "\n" for r in ra[:2]))
    ib.write_text("".join(json.dumps(r) + "\n" for r in rb[:1]))
    out = tmp_path / "res"
    out.mkdir()
    args = ("--config", p, "--input", f"a={ia}", "--input", f"b={ib}",
            "--output", out)
    p1 = cli(*args)
    assert p1.returncode == 0, p1.stderr
    ia.write_text("".join(json.dumps(r) + "\n" for r in ra))
    ib.write_text("".join(json.dumps(r) + "\n" for r in rb))
    server.requests.clear()
    p2 = cli(*args, "--resume")
    assert p2.returncode == 0, p2.stderr
    assert sorted(user_content(b) for b in server.requests) == \
        ["a2", "b1", "b2"]
    assert [r["input"] for r in read_jsonl(out / "a.jsonl")] == ra
    assert [r["input"] for r in read_jsonl(out / "b.jsonl")] == rb
    s = json.loads(p2.stdout.strip())
    assert s["total"] == 3


# ------------------------------------------------------------ dry run

def dry_cfg(url, scheme="greedy", **gen):
    cfg = base_cfg(url, scheme=scheme, max_tokens=100,
                   rate_limits={"rpm": 60},
                   cost={"prompt_cost_per_1k": 0.01,
                         "completion_cost_per_1k": 0.03}, **gen)
    del cfg["task"]["prompt"]["system"]
    return cfg


# nothing listens here: any API call would fail the run
DEAD_URL = "http://127.0.0.1:9"

THREE_WORD = [{"question": f"one two q{i}", "answer": "5"}
              for i in range(10)]


def test_dry_run_estimate(runner):
    r = runner.run(dry_cfg(DEAD_URL), THREE_WORD, extra=["--dry-run"])
    assert r.code == 0, r.stderr
    est = r.summary
    t = est["tasks"]["test_task"]
    assert t["inputs"] == 10
    # 10 inputs * 3 words * 1.33 = 39.9
    assert abs(t["est_prompt_tokens"] - 39.9) <= 1
    assert t["est_completion_tokens"] == 1000
    assert abs(t["est_total_tokens"] - 1039.9) <= 1
    assert t["est_cost"] == pytest.approx(0.0304, abs=0.0005)
    assert est["total_inputs"] == 10
    assert abs(est["est_total_tokens"] - 1039.9) <= 1
    assert est["est_total_cost"] == pytest.approx(0.0304, abs=0.0005)
    assert est["est_time_minutes"] == pytest.approx(10 / 60, abs=0.01)


def test_dry_run_rejection_time_uses_n(runner):
    r = runner.run(dry_cfg(DEAD_URL, scheme="rejection", n=4), THREE_WORD,
                   extra=["--dry-run"])
    assert r.code == 0, r.stderr
    assert r.summary["est_time_minutes"] == pytest.approx(40 / 60, abs=0.01)


def test_dry_run_invalid_config_fails(runner):
    cfg = dry_cfg(DEAD_URL)
    cfg["task"]["generation"]["scheme"] = "bogus"
    r = runner.run(cfg, THREE_WORD, extra=["--dry-run"])
    assert r.code != 0


def test_dry_run_multitask(tmp_path):
    cfg = {
        "defaults": {"api_url": DEAD_URL, "model": "m",
                     "rate_limits": {"rpm": 60},
                     "generation": {"max_tokens": 10}},
        "tasks": {"a": {"prompt": {"user": "{question}"}},
                  "b": {"prompt": {"user": "{question}"},
                        "generation": {"max_tokens": 20}}},
    }
    p = tmp_path / "multi.yaml"
    p.write_text(json.dumps(cfg))
    ia = tmp_path / "a.jsonl"
    ib = tmp_path / "b.jsonl"
    ia.write_text("".join(json.dumps({"question": "w"}) + "\n"
                          for _ in range(3)))
    ib.write_text("".join(json.dumps({"question": "w"}) + "\n"
                          for _ in range(2)))
    out = tmp_path / "res"
    out.mkdir()
    proc = cli("--config", p, "--input", f"a={ia}", "--input", f"b={ib}",
               "--output", out, "--dry-run")
    assert proc.returncode == 0, proc.stderr
    est = json.loads(proc.stdout.strip())
    assert est["tasks"]["a"]["inputs"] == 3
    assert est["tasks"]["b"]["inputs"] == 2
    assert est["tasks"]["a"]["est_completion_tokens"] == 30
    assert est["tasks"]["b"]["est_completion_tokens"] == 40
    assert est["total_inputs"] == 5
    assert est["est_time_minutes"] == pytest.approx(5 / 60, abs=0.01)


# ------------------------------------------------------------ progress

LINE = re.compile(r"\[(\d+)/(\d+)\] (\d+)% complete")


def progress_lines(stderr):
    return [l for l in stderr.splitlines() if LINE.search(l)]


def test_progress_with_eval_and_cost(server, runner):
    server.responder = lambda b, i: Reply(
        "#### 5" if user_content(b) != "q9" else "#### 0")
    cfg = base_cfg(server.url, cost={"prompt_cost_per_1k": 0.01,
                                     "completion_cost_per_1k": 0.03})
    r = runner.run(cfg, rows_n(10), extra=["--progress"])
    assert r.code == 0, r.stderr
    assert r.summary["total"] == 10
    lines = progress_lines(r.stderr)
    assert lines, r.stderr
    last = lines[-1]
    assert re.search(
        r"\[10/10\] 100% complete \| 9 passed, 1 failed \| [\d.]+ rpm "
        r"\| \$[\d.]+ spent \| ETA: \d+s", last), last


def test_progress_without_eval_or_cost(server, runner):
    server.responder = lambda b, i: Reply("x")
    cfg = base_cfg(server.url, evaluation=None)
    r = runner.run(cfg, rows_n(10), extra=["--progress"])
    assert r.code == 0, r.stderr
    lines = progress_lines(r.stderr)
    assert lines, r.stderr
    assert re.search(r"\[10/10\] 100% complete \| [\d.]+ rpm \| ETA: \d+s",
                     lines[-1]), lines[-1]
    for l in lines:
        assert "passed" not in l and "$" not in l


def test_no_progress_flag_no_progress_lines(server, runner):
    server.responder = lambda b, i: Reply("#### 5")
    r = runner.run(base_cfg(server.url), rows_n(3))
    assert r.code == 0, r.stderr
    assert progress_lines(r.stderr) == []
