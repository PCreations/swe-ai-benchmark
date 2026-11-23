"""QA round 1: dry-run est_time_minutes must not be rounded away.

QA observed `assert 0.016 <= 0.0`: a small time estimate
(total_inputs * avg_attempts / rpm, e.g. 1 / 60 = 0.0167 minutes) was
reported as 0.0 because the value was rounded to one decimal place.
"""
import json

import pytest

from conftest import write_jsonl
from test_multitask import run_args, write_multi


def _dry_run(tmp_path, rpm, task_extra, n_rows):
    cfg = tmp_path / "multi.yaml"
    defaults = {
        "api_url": "http://127.0.0.1:9/v1",  # never contacted in dry run
        "model": "gpt-4",
        "rate_limits": {"rpm": rpm},
        "generation": {"max_tokens": 20},
        "cost": {"prompt_cost_per_1k": 0.01, "completion_cost_per_1k": 0.03},
    }
    task = {"prompt": {"user": "{question}"}, "output_field": "out"}
    task.update(task_extra)
    write_multi(cfg, defaults, {"t": task})
    write_jsonl(tmp_path / "t.jsonl", [{"question": "what is one plus one", "answer": "2"}] * n_rows)
    res = run_args(["--config", cfg, "--input", "t=%s" % (tmp_path / "t.jsonl"),
                    "--output", tmp_path / "out", "--dry-run"])
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout.strip())


def test_dry_run_small_time_estimate_not_rounded_to_zero(tmp_path):
    est = _dry_run(tmp_path, rpm=60, task_extra={}, n_rows=1)
    # 1 input * 1 attempt / 60 rpm = 0.01667 minutes
    assert 0.016 <= est["est_time_minutes"] <= 0.0175


def test_dry_run_small_rejection_time_estimate(tmp_path):
    extra = {
        "generation": {"scheme": "rejection", "temperature": 0.7, "n": 2},
        "evaluation": {"type": "exact_match", "answer_field": "answer", "extract": "last_number"},
    }
    est = _dry_run(tmp_path, rpm=300, task_extra=extra, n_rows=2)
    # 2 inputs * 2 attempts / 300 rpm = 0.01333 minutes
    assert est["est_time_minutes"] == pytest.approx(4 / 300, abs=0.001)
