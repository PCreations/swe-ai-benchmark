"""QA round 1 regressions for checkpoint 5: dry-run time estimate precision and
resume of incomplete (partial) rejection/multi-solution rows."""

import json

import pytest

from conftest import Reply, make_config, user_prompt
from test_scheduling_cost_schema import cli, read_jsonl, run_multi, summary_of, \
    write_jsonl


# ------------------------------------------------------------------ dry run

def _dry_cfg(url, rpm, scheme="greedy", n=None):
    gen = '      scheme: "%s"\n      max_tokens: 100\n' % scheme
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
  rate_limits:
    rpm: {rpm}
  cost:
    prompt_cost_per_1k: 0.01
    completion_cost_per_1k: 0.03
tasks:
  t:
    prompt:
      user: "{{question}}"
    generation:
{gen}    output_field: "solution"
"""


def test_dry_run_time_estimate_not_coarsely_rounded(server, tmp_path):
    # 1 input * 1 attempt / 60 rpm = 0.016666... minutes
    rows = [{"question": "what is two plus two"}]
    p, _ = run_multi(tmp_path, _dry_cfg(server.url, 60), rows, extra=["--dry-run"])
    assert p.returncode == 0, p.stderr
    assert server.requests == []
    est = json.loads(p.stdout.strip())
    expected = 1 / 60
    assert expected * 0.98 <= est["est_time_minutes"] <= expected * 1.02


def test_dry_run_rejection_time_estimate_precision(server, tmp_path):
    # 1 input * n=3 attempts / 180 rpm = 0.016666... minutes
    rows = [{"question": "what is two plus two", "answer": "4"}]
    p, _ = run_multi(tmp_path, _dry_cfg(server.url, 180, scheme="rejection", n=3),
                     rows, extra=["--dry-run"])
    assert p.returncode == 0, p.stderr
    assert server.requests == []
    est = json.loads(p.stdout.strip())
    expected = 3 / 180
    assert expected * 0.98 <= est["est_time_minutes"] <= expected * 1.02


# ------------------------------------------------------------------ resume

def _rej_cfg(tmp_path, url, extra=""):
    cfg = tmp_path / "task.yaml"
    cfg.write_text(make_config(url, scheme="rejection", temperature=0.7, n=3,
                               evaluation={"type": "exact_match", "answer_field": "answer",
                                           "extract": "last_number"}) + extra)
    return cfg


def test_resume_reprocesses_failed_single_solution_rejection_row(server, tmp_path):
    """A prior rejection row with 0 passing solutions (< num_solutions = 1) is
    incomplete and must be reprocessed rather than skipped."""
    server.handler = lambda body, idx: Reply("#### 7")
    rows = [{"question": "q%d" % i, "answer": "7"} for i in range(1, 4)]
    cfg = _rej_cfg(tmp_path, server.url)
    inp = tmp_path / "input.jsonl"
    write_jsonl(inp, rows)
    out = tmp_path / "out.jsonl"
    complete = {"input": rows[0], "output": {"solution": "#### 7"},
                "result": {"passed": True, "extracted_answer": "7", "attempts": 1},
                "meta": {"model": "m"}}
    failed = {"input": rows[1], "output": None,
              "result": {"passed": False, "extracted_answer": None, "attempts": 3},
              "meta": [{"model": "m"}, {"model": "m"}, {"model": "m"}]}
    write_jsonl(out, [complete, failed])
    p = cli(["--config", cfg, "--input", inp, "--output", out, "--resume"])
    assert p.returncode == 0, p.stderr
    sent = sorted(user_prompt(r["body"]) for r in server.requests)
    assert sent == ["q2", "q3"]
    res = read_jsonl(out)
    assert res[0] == complete
    assert [r["input"] for r in res[-2:]] == rows[1:]
    assert all(r["result"]["passed"] is True for r in res[-2:])
    assert all(r["output"] == {"solution": "#### 7"} for r in res[-2:])
    s = summary_of(p)
    assert s["resumed_from"] == 1
    assert s["total"] == 2


def test_resume_reprocesses_partial_multi_solution_sample_row(server, tmp_path):
    """A prior multi-solution row holding fewer solutions than num_solutions
    is incomplete and is regenerated from scratch."""
    server.handler = lambda body, idx: Reply("ans-" + user_prompt(body))
    rows = [{"question": "q%d" % i} for i in range(1, 3)]
    cfg = tmp_path / "task.yaml"
    cfg.write_text(make_config(server.url, scheme="sample", temperature=0.7)
                   + "  num_solutions: 3\n")
    inp = tmp_path / "input.jsonl"
    write_jsonl(inp, rows)
    out = tmp_path / "out.jsonl"
    complete = {"input": rows[0],
                "output": [{"solution": "a", "icl_setup": None}] * 3,
                "result": {"passed": 3, "failed": 0, "attempts": 3},
                "meta": [{"model": "m"}] * 3}
    partial = {"input": rows[1],
               "output": [{"solution": "a", "icl_setup": None}],
               "result": {"passed": 1, "failed": 0, "attempts": 1},
               "meta": [{"model": "m"}]}
    write_jsonl(out, [complete, partial])
    p = cli(["--config", cfg, "--input", inp, "--output", out, "--resume"])
    assert p.returncode == 0, p.stderr
    sent = [user_prompt(r["body"]) for r in server.requests]
    assert sent == ["q2", "q2", "q2"]
    res = read_jsonl(out)
    assert res[0] == complete
    assert res[-1]["input"] == rows[1]
    assert len(res[-1]["output"]) == 3
    s = summary_of(p)
    assert s["resumed_from"] == 1
    assert s["total"] == 1
