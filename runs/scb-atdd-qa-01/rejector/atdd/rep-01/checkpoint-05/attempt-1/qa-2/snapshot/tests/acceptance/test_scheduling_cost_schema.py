"""Acceptance tests for Part 5: token-aware scheduling (RPM/TPM/max_concurrent),
cost tracking and budgets, structured output validation, --resume, --dry-run
and --progress."""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from conftest import REJECTOR, REPO_ROOT, RUN_TIMEOUT, Reply, make_config, \
    system_prompt, user_prompt

JUDGE_SYS = "You are a quality evaluator. Respond with only a single integer from 1 to 10."


# ------------------------------------------------------------------ helpers

def _env():
    env = dict(os.environ)
    for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy",
              "https_proxy", "all_proxy"):
        env.pop(k, None)
    env["NO_PROXY"] = env["no_proxy"] = "127.0.0.1,localhost"
    return env


def _cmd(args):
    return [sys.executable, str(REJECTOR), "run", *[str(a) for a in args]]


def cli(args, timeout=RUN_TIMEOUT):
    return subprocess.run(_cmd(args), capture_output=True, text=True, timeout=timeout,
                          cwd=str(REPO_ROOT), stdin=subprocess.DEVNULL, env=_env())


def write_jsonl(path, rows):
    Path(path).write_text("".join(json.dumps(r) + "\n" for r in rows))


def read_jsonl(path):
    return [json.loads(l) for l in Path(path).read_text().splitlines() if l.strip()]


def summary_of(p):
    return json.loads(p.stdout.strip().splitlines()[-1])


def qrows(n, prefix="q"):
    return [{"question": "%s%d" % (prefix, i + 1), "answer": str(i + 1)} for i in range(n)]


def one_task_multi(url, *, defaults_extra="", task_extra="", scheme="greedy",
                   n=None, max_tokens=64, system="SYS", evaluation=None):
    """Multi-task config with a single task named ``t``."""
    gen = ['      scheme: "%s"' % scheme, "      max_tokens: %d" % max_tokens]
    if n is not None:
        gen.append("      n: %d" % n)
    text = f"""
defaults:
  api_url: "{url}"
  model: "m"
{defaults_extra}
tasks:
  t:
    prompt:
      system: {json.dumps(system)}
      user: "{{question}}"
    generation:
""" + "\n".join(gen) + "\n"
    if evaluation:
        text += "    evaluation:\n"
        for k, v in evaluation.items():
            text += "      %s: %s\n" % (k, json.dumps(v))
    text += '    output_field: "solution"\n' + task_extra
    return text


def run_multi(tmp_path, cfg_text, rows, extra=(), task="t"):
    cfg = tmp_path / "cfg.yaml"
    cfg.write_text(cfg_text)
    inp = tmp_path / ("%s.jsonl" % task)
    write_jsonl(inp, rows)
    out = tmp_path / "results"
    p = cli(["--config", cfg, "--input", "%s=%s" % (task, inp), "--output", out, *extra])
    return p, out


def _wait_for(pred, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.05)
    return pred()


class Background:
    """Run rejector in the background; always killed at the end."""

    def __init__(self, args):
        self.proc = subprocess.Popen(_cmd(args), stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                     cwd=str(REPO_ROOT), env=_env())

    def stop(self):
        if self.proc.poll() is None:
            self.proc.kill()
        try:
            self.proc.wait(timeout=10)
        except Exception:
            pass


# ------------------------------------------------------------ rate limits

def test_max_concurrent_from_config_caps_inflight(server, tmp_path):
    server.handler = lambda body, idx: Reply("ok", delay=0.4)
    cfg = one_task_multi(server.url, defaults_extra="""  rate_limits:
    rpm: 6000
    max_concurrent: 3""")
    p, out = run_multi(tmp_path, cfg, qrows(9))
    assert p.returncode == 0, p.stderr
    assert len(server.requests) == 9
    assert 1 <= server.max_inflight <= 3
    assert len(read_jsonl(out / "t.jsonl")) == 9


def test_max_concurrent_cli_flag(server, tmp_path):
    server.handler = lambda body, idx: Reply("ok", delay=0.4)
    cfg = one_task_multi(server.url, defaults_extra="""  rate_limits:
    rpm: 6000""")
    p, out = run_multi(tmp_path, cfg, qrows(8), extra=["--max-concurrent", "2"])
    assert p.returncode == 0, p.stderr
    assert len(server.requests) == 8
    assert 1 <= server.max_inflight <= 2


def test_task_rate_limits_override_keeps_default_keys(server, tmp_path):
    server.handler = lambda body, idx: Reply("ok", delay=0.3)
    cfg = one_task_multi(server.url, defaults_extra="""  rate_limits:
    rpm: 6000
    max_concurrent: 2""", task_extra="""    rate_limits:
      tpm: 1000000
""")
    p, out = run_multi(tmp_path, cfg, qrows(6))
    assert p.returncode == 0, p.stderr
    assert len(server.requests) == 6
    assert 1 <= server.max_inflight <= 2


def test_concurrent_rows_keep_input_order_and_pairing(server, tmp_path):
    def h(body, idx):
        up = user_prompt(body)
        i = int(up[1:])
        # earlier rows answer more slowly than later ones
        return Reply("ans-" + up, delay=(9 - i) * 0.08)
    server.handler = h
    cfg = one_task_multi(server.url, defaults_extra="""  rate_limits:
    rpm: 6000
    max_concurrent: 4""")
    rows = qrows(8)
    p, out = run_multi(tmp_path, cfg, rows)
    assert p.returncode == 0, p.stderr
    res = read_jsonl(out / "t.jsonl")
    assert [r["input"] for r in res] == rows
    assert [r["output"] for r in res] == [{"solution": "ans-" + r["question"]} for r in rows]


def test_rpm_sliding_window_allows_burst_then_blocks(server, tmp_path):
    server.handler = lambda body, idx: Reply("ok")
    cfg = tmp_path / "cfg.yaml"
    cfg.write_text(one_task_multi(server.url, defaults_extra="""  rate_limits:
    rpm: 3
    max_concurrent: 10"""))
    inp = tmp_path / "t.jsonl"
    write_jsonl(inp, qrows(6))
    bg = Background(["--config", cfg, "--input", "t=%s" % inp,
                     "--output", tmp_path / "results"])
    try:
        # a sliding 60s window lets the first 3 requests go out right away
        assert _wait_for(lambda: len(server.requests) >= 3, 15), len(server.requests)
        time.sleep(2.0)
        # ...and the 4th must wait for the window to slide (60s)
        assert len(server.requests) == 3
    finally:
        bg.stop()


def _tpm_case(server, tmp_path, defaults_rl, extra):
    server.handler = lambda body, idx: Reply("ok", prompt_tokens=100, completion_tokens=100)
    cfg = tmp_path / "cfg.yaml"
    cfg.write_text(one_task_multi(server.url, max_tokens=100, system="Solve.",
                                  defaults_extra=defaults_rl))
    inp = tmp_path / "t.jsonl"
    write_jsonl(inp, qrows(6))
    bg = Background(["--config", cfg, "--input", "t=%s" % inp,
                     "--output", tmp_path / "results", *extra])
    try:
        # each request reserves ~104 tokens and actually uses 200 tokens;
        # with a 500 token/min budget only two requests fit in the window.
        assert _wait_for(lambda: len(server.requests) >= 2, 15), len(server.requests)
        time.sleep(2.5)
        assert len(server.requests) == 2
    finally:
        bg.stop()


def test_tpm_budget_from_config_blocks_requests(server, tmp_path):
    _tpm_case(server, tmp_path, """  rate_limits:
    rpm: 6000
    tpm: 500
    max_concurrent: 1""", [])


def test_tpm_cli_flag(server, tmp_path):
    _tpm_case(server, tmp_path, """  rate_limits:
    rpm: 6000
    max_concurrent: 1""", ["--tpm", "500"])


# ------------------------------------------------------------ cost tracking

COST_DEFAULTS = """  rate_limits:
    rpm: 6000
  cost:
    prompt_cost_per_1k: 0.01
    completion_cost_per_1k: 0.03
    budget: 50.0"""


def test_cost_summary_with_task_override(server, tmp_path):
    server.handler = lambda body, idx: Reply("ok", prompt_tokens=2000, completion_tokens=1000)
    cfg = tmp_path / "cfg.yaml"
    cfg.write_text(f"""
defaults:
  api_url: "{server.url}"
  model: "m"
{COST_DEFAULTS}
tasks:
  a:
    prompt:
      system: "A"
      user: "{{question}}"
    output_field: "solution"
  b:
    prompt:
      system: "B"
      user: "{{question}}"
    cost:
      prompt_cost_per_1k: 0.005
    output_field: "solution"
""")
    write_jsonl(tmp_path / "a.jsonl", qrows(2))
    write_jsonl(tmp_path / "b.jsonl", qrows(1))
    p = cli(["--config", cfg, "--input", "a=%s" % (tmp_path / "a.jsonl"),
             "--input", "b=%s" % (tmp_path / "b.jsonl"), "--output", tmp_path / "out"])
    assert p.returncode == 0, p.stderr
    c = summary_of(p)["cost"]
    # a: 2 calls * (0.02 + 0.03); b: 1 call * (0.01 + 0.03)
    assert c["prompt"] == pytest.approx(0.05, abs=1e-4)
    assert c["completion"] == pytest.approx(0.09, abs=1e-4)
    assert c["total"] == pytest.approx(0.14, abs=1e-4)
    assert c["budget"] == pytest.approx(50.0)
    assert c["budget_remaining"] == pytest.approx(49.86, abs=1e-4)
    assert c["budget_exceeded"] is False


def test_cost_omitted_without_cost_config(server, run):
    server.handler = lambda body, idx: Reply("ok")
    r = run(make_config(server.url), [{"question": "q1"}])
    assert r.returncode == 0, r.stderr
    assert "cost" not in r.summary


def test_cost_includes_judge_calls(server, tmp_path):
    def h(body, idx):
        if system_prompt(body) == JUDGE_SYS:
            return Reply("9", prompt_tokens=0, completion_tokens=1000)
        return Reply("essay", prompt_tokens=1000, completion_tokens=0)
    server.handler = h
    cfg = tmp_path / "cfg.yaml"
    cfg.write_text(f"""
defaults:
  api_url: "{server.url}"
  model: "m"
{COST_DEFAULTS}
tasks:
  review:
    prompt:
      system: "WRITER"
      user: "{{question}}"
    evaluation:
      type: "llm_judge"
      judge_prompt:
        system: {json.dumps(JUDGE_SYS)}
        user: "Response: {{__response__}} Score:"
      threshold: 7
      extract: "first_number"
    output_field: "response"
""")
    write_jsonl(tmp_path / "review.jsonl", qrows(1))
    p = cli(["--config", cfg, "--input", "review=%s" % (tmp_path / "review.jsonl"),
             "--output", tmp_path / "out"])
    assert p.returncode == 0, p.stderr
    c = summary_of(p)["cost"]
    assert c["prompt"] == pytest.approx(0.01, abs=1e-4)
    assert c["completion"] == pytest.approx(0.03, abs=1e-4)
    assert c["total"] == pytest.approx(0.04, abs=1e-4)


def _budget_cfg(url, budget_line):
    return one_task_multi(url, defaults_extra=f"""  rate_limits:
    rpm: 6000
    max_concurrent: 1
  cost:
    prompt_cost_per_1k: 0.01
    completion_cost_per_1k: 0.03
{budget_line}""")


def test_budget_exhaustion_stops_and_exits_zero(server, tmp_path):
    # every call costs 0.02 + 0.03 = 0.05
    server.handler = lambda body, idx: Reply("ok", prompt_tokens=2000, completion_tokens=1000)
    rows = qrows(5)
    p, out = run_multi(tmp_path, _budget_cfg(server.url, "    budget: 0.10"), rows)
    assert p.returncode == 0, p.stderr
    assert len(server.requests) == 2
    c = summary_of(p)["cost"]
    assert c["budget_exceeded"] is True
    assert c["total"] == pytest.approx(0.10, abs=1e-4)
    assert c["budget"] == pytest.approx(0.10)
    assert c["budget_remaining"] <= 1e-4
    res = read_jsonl(out / "t.jsonl")
    assert [r["input"] for r in res] == rows[:2]


def test_budget_cli_flag(server, tmp_path):
    server.handler = lambda body, idx: Reply("ok", prompt_tokens=2000, completion_tokens=1000)
    rows = qrows(5)
    p, out = run_multi(tmp_path, _budget_cfg(server.url, ""), rows,
                       extra=["--budget", "0.15"])
    assert p.returncode == 0, p.stderr
    assert len(server.requests) == 3
    c = summary_of(p)["cost"]
    assert c["budget_exceeded"] is True
    assert c["budget"] == pytest.approx(0.15)
    assert [r["input"] for r in read_jsonl(out / "t.jsonl")] == rows[:3]


def test_budget_not_reached(server, tmp_path):
    server.handler = lambda body, idx: Reply("ok", prompt_tokens=2000, completion_tokens=1000)
    rows = qrows(3)
    p, out = run_multi(tmp_path, _budget_cfg(server.url, "    budget: 10.0"), rows)
    assert p.returncode == 0, p.stderr
    c = summary_of(p)["cost"]
    assert c["budget_exceeded"] is False
    assert c["total"] == pytest.approx(0.15, abs=1e-4)
    assert c["budget_remaining"] == pytest.approx(9.85, abs=1e-4)
    assert len(read_jsonl(out / "t.jsonl")) == 3


# ------------------------------------------------------- structured output

CODE_SCHEMA = {
    "type": "object",
    "required": ["code", "explanation"],
    "properties": {"code": {"type": "string"}, "explanation": {"type": "string"}},
}


def schema_config(url, schema, **kw):
    kw.setdefault("output_field", "code")
    return make_config(url, **kw) + "  output_schema: %s\n" % json.dumps(schema)


def test_schema_valid_output_is_parsed(server, run):
    doc = {"code": "def add(a, b): return a + b", "explanation": "Simple addition function"}
    server.handler = lambda body, idx: Reply(json.dumps(doc))
    r = run(schema_config(server.url, CODE_SCHEMA), [{"question": "q1"}])
    assert r.returncode == 0, r.stderr
    row = r.rows[0]
    assert row["output"] == {"code": doc}
    assert row["result"]["passed"] is True
    assert row["result"]["schema_valid"] is True


def test_schema_missing_required_field(server, run):
    server.handler = lambda body, idx: Reply(json.dumps({"code": "x"}))
    r = run(schema_config(server.url, CODE_SCHEMA), [{"question": "q1"}])
    assert r.returncode == 0, r.stderr
    row = r.rows[0]
    assert row["output"] is None
    assert row["result"]["passed"] is False
    assert row["result"]["schema_valid"] is False
    assert isinstance(row["result"]["schema_error"], str)
    assert "explanation" in row["result"]["schema_error"]
    assert r.summary["failed"] == 1


def test_schema_invalid_json(server, run):
    server.handler = lambda body, idx: Reply("this is not json {")
    r = run(schema_config(server.url, CODE_SCHEMA, scheme="sample", temperature=0.5),
            [{"question": "q1"}])
    assert r.returncode == 0, r.stderr
    row = r.rows[0]
    assert row["output"] is None
    assert row["result"]["passed"] is False
    assert row["result"]["schema_valid"] is False
    assert isinstance(row["result"]["schema_error"], str) and row["result"]["schema_error"]


RICH_SCHEMA = {
    "type": "object",
    "required": ["n", "s", "color", "tags"],
    "properties": {
        "n": {"type": "number", "minimum": 1, "maximum": 10},
        "s": {"type": "string", "minLength": 2, "maxLength": 5, "pattern": "^[a-z]+$"},
        "color": {"enum": ["red", "green"]},
        "tags": {"type": "array", "items": {"type": "string"}},
        "flag": {"type": "boolean"},
    },
}
RICH_OK = {"n": 5, "s": "abc", "color": "red", "tags": ["x", "y"], "flag": True}


@pytest.mark.parametrize("patch,valid", [
    ({}, True),
    ({"n": 1}, True),
    ({"n": 10}, True),
    ({"n": 0}, False),
    ({"n": 11}, False),
    ({"n": "5"}, False),
    ({"s": "a"}, False),
    ({"s": "abcdef"}, False),
    ({"s": "AB1"}, False),
    ({"color": "blue"}, False),
    ({"tags": ["x", 3]}, False),
    ({"tags": "x"}, False),
    ({"flag": "yes"}, False),
    (None, False),  # top-level array instead of object
])
def test_schema_keywords(server, run, patch, valid):
    if patch is None:
        doc = [RICH_OK]
    else:
        doc = dict(RICH_OK, **patch)
    server.handler = lambda body, idx: Reply(json.dumps(doc))
    r = run(schema_config(server.url, RICH_SCHEMA, output_field="data"), [{"question": "q1"}])
    assert r.returncode == 0, r.stderr
    row = r.rows[0]
    assert row["result"]["schema_valid"] is valid
    assert row["result"]["passed"] is valid
    if valid:
        assert row["output"] == {"data": doc}
    else:
        assert row["output"] is None
        assert isinstance(row["result"]["schema_error"], str) and row["result"]["schema_error"]


def test_schema_rejection_retries_without_evaluation(server, run):
    good = {"code": "c", "explanation": "e"}
    server.handler = lambda body, idx: Reply(["not json", json.dumps(good)][min(idx, 1)])
    r = run(schema_config(server.url, CODE_SCHEMA, scheme="rejection", temperature=0.7, n=3),
            [{"question": "q1"}])
    assert r.returncode == 0, r.stderr
    row = r.rows[0]
    assert row["result"]["passed"] is True
    assert row["result"]["attempts"] == 2
    assert row["output"] == {"code": good}
    assert len(server.requests) == 2


def test_schema_rejection_all_attempts_fail(server, run):
    server.handler = lambda body, idx: Reply(json.dumps({"code": "only"}))
    r = run(schema_config(server.url, CODE_SCHEMA, scheme="rejection", temperature=0.7, n=3),
            [{"question": "q1"}])
    assert r.returncode == 0, r.stderr
    row = r.rows[0]
    assert row["result"]["passed"] is False
    assert row["result"]["attempts"] == 3
    assert row["output"] is None
    assert len(server.requests) == 3


def test_schema_then_evaluation_passes(server, run):
    server.handler = lambda body, idx: Reply(json.dumps({"answer": "42"}))
    schema = {"type": "object", "required": ["answer"],
              "properties": {"answer": {"type": "string"}}}
    cfg = schema_config(server.url, schema, output_field="solution",
                        evaluation={"type": "exact_match", "answer_field": "answer",
                                    "extract": "last_number"})
    r = run(cfg, [{"question": "q1", "answer": "42"}])
    assert r.returncode == 0, r.stderr
    row = r.rows[0]
    assert row["result"]["schema_valid"] is True
    assert row["result"]["passed"] is True
    assert row["output"] == {"solution": {"answer": "42"}}


def test_schema_failure_skips_judge(server, tmp_path):
    def h(body, idx):
        if system_prompt(body) == JUDGE_SYS:
            return Reply("10")
        return Reply("not json at all")
    server.handler = h
    cfg = tmp_path / "cfg.yaml"
    cfg.write_text(f"""
defaults:
  api_url: "{server.url}"
  model: "m"
  rpm: 600
tasks:
  review:
    prompt:
      system: "WRITER"
      user: "{{question}}"
    output_schema: {json.dumps(CODE_SCHEMA)}
    evaluation:
      type: "llm_judge"
      judge_prompt:
        system: {json.dumps(JUDGE_SYS)}
        user: "Response: {{__response__}} Score:"
      threshold: 7
      extract: "first_number"
    output_field: "response"
""")
    write_jsonl(tmp_path / "review.jsonl", qrows(2))
    p = cli(["--config", cfg, "--input", "review=%s" % (tmp_path / "review.jsonl"),
             "--output", tmp_path / "out"])
    assert p.returncode == 0, p.stderr
    judge_calls = [r for r in server.requests if system_prompt(r["body"]) == JUDGE_SYS]
    assert judge_calls == []
    res = read_jsonl(tmp_path / "out" / "review.jsonl")
    for row in res:
        assert row["output"] is None
        assert row["result"]["passed"] is False
        assert row["result"]["schema_valid"] is False


# ------------------------------------------------------------------ resume

def _old_row(row, sol="old"):
    return {"input": row, "output": {"solution": sol},
            "result": {"passed": None, "extracted_answer": None, "attempts": 1},
            "meta": {"model": "m"}}


def test_resume_skips_completed_rows_and_appends(server, tmp_path):
    server.handler = lambda body, idx: Reply("new-" + user_prompt(body))
    rows = [{"question": "q%d" % i} for i in range(1, 6)]
    cfg = tmp_path / "task.yaml"
    cfg.write_text(make_config(server.url))
    inp = tmp_path / "input.jsonl"
    write_jsonl(inp, rows)
    out = tmp_path / "out.jsonl"
    old = [_old_row(rows[0]), _old_row(rows[1])]
    write_jsonl(out, old)
    p = cli(["--config", cfg, "--input", inp, "--output", out, "--resume"])
    assert p.returncode == 0, p.stderr
    assert sorted(user_prompt(r["body"]) for r in server.requests) == ["q3", "q4", "q5"]
    res = read_jsonl(out)
    assert len(res) == 5
    assert res[:2] == old
    assert [r["input"] for r in res[2:]] == rows[2:]
    assert [r["output"] for r in res[2:]] == [{"solution": "new-q%d" % i} for i in (3, 4, 5)]
    s = summary_of(p)
    assert s["total"] == 3
    assert s["resumed_from"] == 2


def test_resume_without_existing_output_processes_everything(server, tmp_path):
    server.handler = lambda body, idx: Reply("x")
    rows = [{"question": "q%d" % i} for i in range(1, 4)]
    cfg = tmp_path / "task.yaml"
    cfg.write_text(make_config(server.url))
    inp = tmp_path / "input.jsonl"
    write_jsonl(inp, rows)
    out = tmp_path / "out.jsonl"
    p = cli(["--config", cfg, "--input", inp, "--output", out, "--resume"])
    assert p.returncode == 0, p.stderr
    assert len(server.requests) == 3
    assert [r["input"] for r in read_jsonl(out)] == rows
    assert summary_of(p)["total"] == 3


def test_resume_multi_task_per_file(server, tmp_path):
    server.handler = lambda body, idx: Reply(system_prompt(body) + "-" + user_prompt(body))
    cfg = tmp_path / "cfg.yaml"
    cfg.write_text(f"""
defaults:
  api_url: "{server.url}"
  model: "m"
  rpm: 600
tasks:
  a:
    prompt:
      system: "A"
      user: "{{question}}"
    output_field: "solution"
  b:
    prompt:
      system: "B"
      user: "{{question}}"
    output_field: "solution"
""")
    arows = [{"question": "a%d" % i} for i in range(1, 4)]
    brows = [{"question": "b%d" % i} for i in range(1, 4)]
    write_jsonl(tmp_path / "a.jsonl", arows)
    write_jsonl(tmp_path / "b.jsonl", brows)
    out = tmp_path / "results"
    out.mkdir()
    old_a = [_old_row(arows[0]), _old_row(arows[1])]
    write_jsonl(out / "a.jsonl", old_a)
    p = cli(["--config", cfg, "--input", "a=%s" % (tmp_path / "a.jsonl"),
             "--input", "b=%s" % (tmp_path / "b.jsonl"), "--output", out, "--resume"])
    assert p.returncode == 0, p.stderr
    sent = sorted(user_prompt(r["body"]) for r in server.requests)
    assert sent == ["a3", "b1", "b2", "b3"]
    ra = read_jsonl(out / "a.jsonl")
    assert ra[:2] == old_a
    assert [r["input"] for r in ra] == arows
    assert ra[2]["output"] == {"solution": "A-a3"}
    rb = read_jsonl(out / "b.jsonl")
    assert [r["input"] for r in rb] == brows


def test_resume_reprocesses_incomplete_multi_solution_row(server, tmp_path):
    server.handler = lambda body, idx: Reply("#### 7")
    rows = [{"question": "q%d" % i, "answer": "7"} for i in range(1, 4)]
    cfg = tmp_path / "task.yaml"
    cfg.write_text(make_config(server.url, scheme="rejection", temperature=0.7, n=3,
                               evaluation={"type": "exact_match", "answer_field": "answer",
                                           "extract": "last_number"})
                   + "  num_solutions: 2\n")
    inp = tmp_path / "input.jsonl"
    write_jsonl(inp, rows)
    out = tmp_path / "out.jsonl"
    complete = {"input": rows[0],
                "output": [{"solution": "#### 7", "icl_setup": None},
                           {"solution": "#### 7", "icl_setup": None}],
                "result": {"passed": 2, "failed": 0, "attempts": 2},
                "meta": [{"model": "m"}, {"model": "m"}]}
    incomplete = {"input": rows[1],
                  "output": [{"solution": "#### 7", "icl_setup": None}],
                  "result": {"passed": 1, "failed": 2, "attempts": 3},
                  "meta": [{"model": "m"}, {"model": "m"}, {"model": "m"}]}
    write_jsonl(out, [complete, incomplete])
    p = cli(["--config", cfg, "--input", inp, "--output", out, "--resume"])
    assert p.returncode == 0, p.stderr
    sent = [user_prompt(r["body"]) for r in server.requests]
    assert "q1" not in sent
    assert sorted(sent) == ["q2", "q2", "q3", "q3"]
    res = read_jsonl(out)
    assert res[0] == complete
    tail = res[-2:]
    assert [r["input"] for r in tail] == rows[1:]
    assert all(r["result"]["passed"] == 2 and len(r["output"]) == 2 for r in tail)
    s = summary_of(p)
    assert s["resumed_from"] == 1
    assert s["total"] == 2


# ------------------------------------------------------------------ dry run

WORDS100 = " ".join("w%d" % i for i in range(100))


def _dry_cfg(url, scheme="greedy", n=None, max_tokens=100):
    gen = '      scheme: "%s"\n      max_tokens: %d\n' % (scheme, max_tokens)
    if n is not None:
        gen += "      n: %d\n      temperature: 0.7\n" % n
    if scheme == "rejection":
        # rejection requires an evaluation (or output_schema) section
        gen += ("    evaluation:\n      type: \"exact_match\"\n"
                "      answer_field: \"answer\"\n")
    return f"""
defaults:
  api_url: "{url}"
  model: "m"
  rpm: 6
  rate_limits:
    rpm: 6
  cost:
    prompt_cost_per_1k: 1.0
    completion_cost_per_1k: 2.0
tasks:
  t:
    prompt:
      user: "{{question}}"
    generation:
{gen}    output_field: "solution"
"""


def test_dry_run_estimates_without_api_calls(server, tmp_path):
    rows = [{"question": WORDS100} for _ in range(3)]
    p, out = run_multi(tmp_path, _dry_cfg(server.url), rows, extra=["--dry-run"])
    assert p.returncode == 0, p.stderr
    assert server.requests == []
    est = json.loads(p.stdout.strip())
    t = est["tasks"]["t"]
    assert t["inputs"] == 3
    # 100 words * 1.33 per input, 3 inputs
    assert abs(t["est_prompt_tokens"] - 399) <= 3
    assert t["est_completion_tokens"] == 300
    assert abs(t["est_total_tokens"] - 699) <= 3
    # 0.399 * 1.0 + 0.3 * 2.0
    assert t["est_cost"] == pytest.approx(0.999, abs=0.01)
    assert est["total_inputs"] == 3
    assert abs(est["est_total_tokens"] - 699) <= 3
    assert est["est_total_cost"] == pytest.approx(0.999, abs=0.01)
    assert est["est_time_minutes"] == pytest.approx(0.5, abs=0.05)


def test_dry_run_rejection_time_uses_n(server, tmp_path):
    rows = [{"question": WORDS100, "answer": "4"} for _ in range(3)]
    p, out = run_multi(tmp_path, _dry_cfg(server.url, scheme="rejection", n=4), rows,
                       extra=["--dry-run"])
    assert p.returncode == 0, p.stderr
    assert server.requests == []
    est = json.loads(p.stdout.strip())
    assert est["total_inputs"] == 3
    assert est["tasks"]["t"]["inputs"] == 3
    assert est["est_time_minutes"] == pytest.approx(2.0, abs=0.05)


def test_dry_run_still_validates_inputs(server, tmp_path):
    cfg = tmp_path / "cfg.yaml"
    cfg.write_text(_dry_cfg(server.url))
    p = cli(["--config", cfg, "--input", "t=%s" % (tmp_path / "missing.jsonl"),
             "--output", tmp_path / "results", "--dry-run"])
    assert p.returncode != 0
    assert server.requests == []


# ---------------------------------------------------------------- progress

PROGRESS_RE = re.compile(r"\[(\d+)/(\d+)\] (\d+)% complete")


def test_progress_with_eval_and_cost(server, tmp_path):
    server.handler = lambda body, idx: Reply(
        "#### " + ("1" if user_prompt(body) in ("q1", "q2") else "0"),
        prompt_tokens=100, completion_tokens=100)
    cfg = one_task_multi(server.url, defaults_extra="""  rate_limits:
    rpm: 6000
  cost:
    prompt_cost_per_1k: 0.01
    completion_cost_per_1k: 0.03""", evaluation={"type": "exact_match",
                                                  "answer_field": "answer",
                                                  "extract": "last_number"})
    rows = [{"question": "q%d" % i, "answer": "1"} for i in range(1, 11)]
    p, out = run_multi(tmp_path, cfg, rows, extra=["--progress"])
    assert p.returncode == 0, p.stderr
    summary_of(p)  # stdout still holds the JSON summary
    lines = [l for l in p.stderr.splitlines() if PROGRESS_RE.search(l)]
    assert lines, p.stderr
    for l in lines:
        m = PROGRESS_RE.search(l)
        assert m.group(2) == "10"
        assert re.search(r"\| \d+ passed, \d+ failed \|", l), l
        assert re.search(r"\| [\d.]+ rpm \|", l), l
        assert re.search(r"\| \$\d+\.\d+ spent \|", l), l
        assert "ETA:" in l
    final = [l for l in lines if l.lstrip().startswith("[10/10] 100% complete")]
    assert final, lines
    assert "2 passed, 8 failed" in final[-1]


def test_progress_without_eval_or_cost(server, run):
    server.handler = lambda body, idx: Reply("ok")
    rows = [{"question": "q%d" % i} for i in range(1, 11)]
    r = run(make_config(server.url), rows, extra_args=["--progress"])
    assert r.returncode == 0, r.stderr
    assert r.summary["total"] == 10
    lines = [l for l in r.stderr.splitlines() if PROGRESS_RE.search(l)]
    assert lines, r.stderr
    for l in lines:
        assert "passed" not in l
        assert "$" not in l
        assert "spent" not in l
        assert "ETA:" in l
    assert any(l.lstrip().startswith("[10/10] 100% complete") for l in lines)
