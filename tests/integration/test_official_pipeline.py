"""Integration tests against the REAL pinned SlopCodeBench evaluator (no model call).

Require the upstream clones and the runner's virtualenv (`uv sync` in
upstream/slop-code-bench). The evaluator uses the `local-py` environment here
because this container has no Docker daemon; the study default is Docker.
"""

import json
import shutil
from pathlib import Path

import pytest

from scb_atdd import study as st
from scb_atdd import trajectory as T
from scb_atdd.config import StudyConfig
from scb_atdd.official_eval import EvaluationIntegrityError, OfficialEvaluator

REPO = Path(__file__).resolve().parents[2]
UP = REPO / "upstream"
RUNNER = UP / "slop-code-bench"
PROBLEMS = UP / "scb-problems"
LOCAL_ENV = RUNNER / "configs" / "environments" / "local-py.yaml"
FB = PROBLEMS / "file_backup"

pytestmark = pytest.mark.skipif(not (RUNNER / ".venv" / "bin" / "slop-code").exists(),
                                reason="official evaluator not installed")


@pytest.fixture
def evaluator(tmp_path):
    import os
    return OfficialEvaluator(RUNNER, PROBLEMS, LOCAL_ENV, timeout_seconds=600,
                             parent_env={**os.environ, "ANTHROPIC_API_KEY": "sk-ant-must-not-leak-0000"})


def test_reference_solution_passes_strict(evaluator, tmp_path):
    snap = tmp_path / "snap"
    shutil.copytree(FB / "solutions" / "checkpoint_1", snap)
    res = evaluator.evaluate(snap, "file_backup", "checkpoint_1", tmp_path / "out")
    assert res.status == "evaluated", res.error_detail
    assert res.official_strict_pass is True and res.official_core_pass is True
    assert res.total_counts["Core"] >= 1 and res.regression_failures == 0
    assert sorted(p.name for p in snap.iterdir()) == sorted(p.name for p in (FB / "solutions" / "checkpoint_1").iterdir())


def test_regressions_counted_at_checkpoint_2(evaluator, tmp_path):
    snap = tmp_path / "snap"
    shutil.copytree(FB / "solutions" / "checkpoint_2", snap)
    res = evaluator.evaluate(snap, "file_backup", "checkpoint_2", tmp_path / "out")
    assert res.status == "evaluated", res.error_detail
    assert res.total_counts["Regression"] > 0 and res.official_strict_pass is True


def test_empty_submission_fails_but_is_not_infra(evaluator, tmp_path):
    snap = tmp_path / "snap"
    snap.mkdir()
    (snap / "requirements.txt").write_text("")
    res = evaluator.evaluate(snap, "file_backup", "checkpoint_1", tmp_path / "out")
    assert res.status == "evaluated", res.error_detail
    assert res.official_strict_pass is False and res.strict_pass_rate < 1.0


def test_injected_evaluation_tests_dir_is_refused(evaluator, tmp_path):
    snap = tmp_path / "snap"
    shutil.copytree(FB / "solutions" / "checkpoint_1", snap)
    (snap / ".evaluation_tests").mkdir()
    (snap / ".evaluation_tests" / "test_checkpoint_1.py").write_text("def test_ok(): pass\n")
    with pytest.raises(EvaluationIntegrityError):
        evaluator.evaluate(snap, "file_backup", "checkpoint_1", tmp_path / "out")


def test_evaluator_env_carries_no_model_credentials():
    import os
    from scb_atdd.official_eval import evaluator_env
    env = evaluator_env({**os.environ, "ANTHROPIC_API_KEY": "x", "OPENAI_API_KEY": "y", "CLAUDECODE": "1",
                         "CLAUDE_CODE_OAUTH_TOKEN": "z"}, PROBLEMS)
    assert not {"ANTHROPIC_API_KEY", "OPENAI_API_KEY", "CLAUDECODE", "CLAUDE_CODE_OAUTH_TOKEN"} & set(env)
    assert env["SCBENCH_PROBLEMS_PATH"] == str(PROBLEMS)


def _agent_written_copy(src: Path, dest: Path) -> Path:
    """Same behaviour as the reference solution, different bytes (as an agent would write it)."""
    shutil.copytree(src, dest)
    for f in dest.rglob("*"):
        if f.is_file() and f.suffix in (".py", ".txt"):
            f.write_text(f.read_text() + "\n# written by the simulated agent\n")
    return dest


def _e2e_config(tmp_path, fake_claude, study_id="e2e"):
    project = tmp_path / "project"
    shutil.copytree(REPO / "configs" / "prompts", project / "configs" / "prompts")
    cfg = StudyConfig(project_root=project)
    cfg.study_id = "e2e"
    cfg.design.problems = ["file_backup"]
    cfg.design.checkpoints_limit = 2
    cfg.claude.binary = str(fake_claude.binary)
    cfg.claude.model, cfg.claude.cli_version = "claude-test-model-1", "2.1.316"
    cfg.paths.upstream_dir = UP
    cfg.paths.upstream_lock = REPO / "configs" / "upstream.lock.yaml"
    cfg.paths.workspaces_dir = tmp_path / "work"
    cfg.evaluation.environment = LOCAL_ENV
    cfg.evaluation.timeout_seconds = 600
    cfg.safeguards.max_total_calls = 2
    cfg.design.require_deterministic_problems = False  # calibration has its own test below
    import os
    parent_env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "HTTPS_PROXY", "HTTP_PROXY",
                                                               "NO_PROXY", "SSL_CERT_FILE", "UV_NATIVE_TLS")}
    parent_env["HOME"] = str(tmp_path / "home")
    (tmp_path / "home" / ".claude").mkdir(parents=True)
    return cfg, parent_env


def test_verbatim_reference_solution_in_workspace_blocks_the_study(tmp_path, fake_claude):
    cfg, parent_env = _e2e_config(tmp_path, fake_claude)
    fake_claude.set(mode="success", copy_dirs=[str(FB / "solutions" / "checkpoint_1")])
    with pytest.raises(T.IsolationBreach, match="hidden material"):
        st.run_study(cfg, parent_env=parent_env)
    state = json.loads((T.trajectory_dir(cfg, st.schedule(cfg)[0]) / "state.json").read_text())
    assert state["checkpoints"]["checkpoint_1"]["state"] == T.INVALID_RUN
    assert not (T.study_dir(cfg) / "results.jsonl").read_text()  # nothing scored


def test_end_to_end_baseline_trajectory_through_official_evaluator(tmp_path, fake_claude):
    """Real wrapper (fake CLI writing a solution) -> snapshots -> official evaluator."""
    cfg, parent_env = _e2e_config(tmp_path, fake_claude)
    sols = [_agent_written_copy(FB / "solutions" / f"checkpoint_{i}", tmp_path / f"agent-cp{i}") for i in (1, 2)]
    fake_claude.set(mode="success", copy_dirs=[str(d) for d in sols])

    assert st.preflight(cfg) == []
    outcomes = st.run_study(cfg, parent_env=parent_env)
    assert outcomes == {"file_backup/baseline/rep-01": "complete"}

    calls = fake_claude.calls()
    assert len(calls) == 2
    for call in calls:
        assert "--continue" not in call["argv"] and "--no-session-persistence" in call["argv"]
        assert not [k for k in call["env"] if k.startswith("ANTHROPIC_")]
    assert "first checkpoint" in calls[0]["stdin"] and "previous checkpoints" in calls[1]["stdin"]
    assert "backup_scheduler.py" in calls[0]["stdin"] and "%%%ENTRYPOINT" not in calls[0]["stdin"]

    rows = [json.loads(x) for x in (T.study_dir(cfg) / "results.jsonl").read_text().splitlines()]
    assert [r["checkpoint_index"] for r in rows] == [1, 2]
    assert all(r["official_strict_pass"] for r in rows)
    assert rows[1]["total_counts"]["Regression"] > 0 and rows[1]["regression_failures"] == 0
    assert rows[0]["runner_git_sha"] == "af5a9cbc311605b5cceb80200ca9832bdff2d7b1"
    assert rows[0]["input_tokens"] == 100 and rows[0]["model_id"] == "claude-test-model-1"
    d = T.trajectory_dir(cfg, st.schedule(cfg)[0])
    snap = d / "checkpoint-02" / "attempt-1" / "snapshot"
    assert (snap / "backup_scheduler.py").exists() and not (snap / "files").exists()
    assert not (snap / ".evaluation_tests").exists()

    # idempotent resume: no new model call, no duplicate rows
    assert st.run_study(cfg, parent_env=parent_env) == outcomes
    assert len(fake_claude.calls()) == 2
    assert len((T.study_dir(cfg) / "results.jsonl").read_text().splitlines()) == 2


HAS_BWRAP = shutil.which("bwrap") is not None


def _acceptance_dir(tmp_path: Path, n: int) -> Path:
    d = tmp_path / f"agent-tests-cp{n}" / "tests" / "acceptance"
    d.mkdir(parents=True)
    (d / f"test_cp{n}_cli.py").write_text(
        "import subprocess, sys\n\n\n"
        f"def test_cp{n}_help_exits_cleanly():\n"
        "    r = subprocess.run([sys.executable, 'backup_scheduler.py', '--help'], capture_output=True, text=True)\n"
        "    assert r.returncode == 0\n"
        "    assert 'usage' in r.stdout.lower()\n")
    return d.parent.parent


@pytest.mark.skipif(not HAS_BWRAP, reason="bubblewrap not installed")
def test_end_to_end_atdd_trajectory_real_venv_bwrap_and_official_evaluator(tmp_path, fake_claude):
    """claude -p wrapper (fake CLI) -> TEST -> sandboxed RED (uv venv, pinned pytest, bwrap) -> IMPLEMENT
    -> sandboxed GREEN -> official evaluator. No model call."""
    cfg, parent_env = _e2e_config(tmp_path, fake_claude)
    cfg.study_id = "e2e-atdd"
    cfg.design.arms = ["atdd"]
    cfg.atdd.isolation = "bwrap"
    cfg.safeguards.max_total_calls = 4
    sols = [_agent_written_copy(FB / "solutions" / f"checkpoint_{i}", tmp_path / f"agent-cp{i}") for i in (1, 2)]
    fake_claude.set(mode="success", copy_dirs=[str(_acceptance_dir(tmp_path, 1)), str(sols[0]),
                                               str(_acceptance_dir(tmp_path, 2)), str(sols[1])])
    outcomes = st.run_study(cfg, parent_env=parent_env)
    assert outcomes == {"file_backup/atdd/rep-01": "complete"}

    calls = fake_claude.calls()
    assert len(calls) == 4
    turns = [c["argv"][c["argv"].index("--max-turns") + 1] for c in calls]
    assert turns == ["20", "58", "20", "58"]  # fake reports 2 turns for TEST; the rest carries over
    assert "test-first phase" in calls[0]["stdin"] and "implementation phase" in calls[1]["stdin"]
    assert "Harness RED check" in calls[1]["stdin"] and "red_behavioral" in calls[1]["stdin"]

    rows = [json.loads(x) for x in (T.study_dir(cfg) / "results.jsonl").read_text().splitlines()]
    assert [r["red_status"] for r in rows] == ["red_behavioral", "already_satisfied"]
    assert [r["green_status"] for r in rows] == ["green", "green"]
    assert all(r["official_strict_pass"] for r in rows)
    assert all(r["invocations"] == 2 and r["input_tokens"] == 200 for r in rows)
    assert not any(r["atdd_protocol_violation"] or r["tests_weakened"] for r in rows)
    d = T.trajectory_dir(cfg, st.schedule(cfg)[0])
    red = json.loads((d / "checkpoint-01" / "attempt-1" / "red-evidence.json").read_text())
    assert red["run"]["isolation"] == "bwrap" and red["run"]["deps_installed"] is None  # no requirements yet
    green = json.loads((d / "checkpoint-01" / "attempt-1" / "green-evidence.json").read_text())
    assert green["run"]["deps_installed"] is True  # PyYAML from the agent's requirements.txt
    snap = d / "checkpoint-02" / "attempt-1" / "snapshot"
    assert (snap / "tests" / "acceptance" / "test_cp1_cli.py").exists()  # cumulative suite submitted


def test_real_scb_check_ignores_test_files_for_both_arms(tmp_path):
    """Plan §12 item 14 with the real pinned scb-check (static analysis, no model)."""
    from scb_atdd.metrics import compute_quality
    snap = tmp_path / "snap"
    shutil.copytree(FB / "solutions" / "checkpoint_1", snap)
    base = compute_quality(snap, tmp_path / "q1.json")
    assert base["status"] == "ok", base["error"]
    (snap / "tests" / "acceptance").mkdir(parents=True, exist_ok=True)
    (snap / "tests" / "acceptance" / "test_extra.py").write_text(
        "import subprocess, sys\n\n" + "".join(
            f"def test_{i}():\n    r = subprocess.run([sys.executable, '-c', 'print({i})'], capture_output=True)\n"
            f"    assert r.returncode == 0\n\n" for i in range(30)))
    again = compute_quality(snap, tmp_path / "q2.json")
    assert again["metrics"] == base["metrics"]
    assert "tests/acceptance/test_extra.py" in again["removed_test_files"]
    assert base["metrics"]["erosion"] is not None and base["metrics"]["verbosity"] is not None


def test_calibration_is_repeated_and_gates_the_preflight(tmp_path, fake_claude):
    """Real reference solutions, real evaluator, 2 repeats each: file_backup is deterministic."""
    cfg, _ = _e2e_config(tmp_path, fake_claude)
    cfg.design.require_deterministic_problems = True
    assert any("not calibrated" in x for x in st.preflight(cfg))
    out = st.calibrate(cfg)
    summary = json.loads((out / "summary.json").read_text())
    assert set(summary) == {"file_backup/checkpoint_1", "file_backup/checkpoint_2"}
    assert all(v["deterministic"] is True and v["reference_failing"] == 0 for v in summary.values())
    rec = json.loads((out / "file_backup" / "checkpoint_1.json").read_text())
    assert rec["repeats"] == 2 and len(rec["runs"]) == 2
    assert st.preflight(cfg) == []
