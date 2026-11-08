"""Model-free tests of trajectory orchestration (P2), with an in-process fake agent and evaluator."""

import json
import shutil
from dataclasses import dataclass, fields
from pathlib import Path

import pytest
import yaml

from scb_atdd import claude_print as cp
from scb_atdd import study as st
from scb_atdd import trajectory as T
from scb_atdd.config import StudyConfig
from scb_atdd.experiments import TrajectoryKey, build_schedule
from scb_atdd.official_eval import EVAL_INFRA_ERROR, OfficialResult, _infra, normalize
from scb_atdd.telemetry import atomic_write_text
from scb_atdd.upstream import load_problem_by_name

REPO = Path(__file__).resolve().parents[2]
HIDDEN_TEST_NAME = "test_FAKE_HIDDEN_CASE_NAME"
KEY = TrajectoryKey("toy", "baseline", 1)


# ------------------------------------------------------------------ fixtures

@dataclass
class Study:
    cfg: StudyConfig
    project: Path
    problem_dir: Path
    work: Path


@pytest.fixture
def study(tmp_path) -> Study:
    project = tmp_path / "project"
    shutil.copytree(REPO / "configs" / "prompts", project / "configs" / "prompts")
    pdir = project / "upstream" / "scb-problems" / "toy"
    (pdir / "tests").mkdir(parents=True)
    (pdir / "solutions" / "checkpoint_1").mkdir(parents=True)
    (pdir / "files").mkdir()
    (pdir / "config.yaml").write_text(
        "name: toy\nentry_file: toy\nstatic_assets:\n  files:\n    path: files\n"
        "checkpoints:\n  checkpoint_1: {order: 1}\n  checkpoint_2: {order: 2}\n  checkpoint_3: {order: 3}\n")
    for i in (1, 2, 3):
        (pdir / f"checkpoint_{i}.md").write_text(
            f"<!-- canary GUID abc -->\nCheckpoint {i}: run `%%%ENTRYPOINT:entry_command%%%`.\n")
        (pdir / "tests" / f"test_checkpoint_{i}.py").write_text(f"def {HIDDEN_TEST_NAME}_{i}(): pass\n" * 10)
    (pdir / "solutions" / "checkpoint_1" / "toy.py").write_text("REFERENCE_SOLUTION = True\n" * 10)
    (pdir / "files" / "input.txt").write_text("public asset\n")
    (project / "env.yaml").write_text(yaml.safe_dump({
        "type": "local", "name": "test",
        "commands": {"entry_file": "{entry_file}.py", "command": "uv run", "agent_command": "python"},
        "setup": {"resume_commands": ["echo resumed > .resumed"]}}))
    (project / "configs" / "upstream.lock.yaml").write_text(
        "runner: {name: slop-code-bench, url: u, commit: aaaa}\nproblems: {name: scb-problems, url: u, commit: bbbb}\n")
    cfg = StudyConfig(project_root=project)
    cfg.study_id = "t"
    cfg.design.problems = ["toy"]
    cfg.claude.model, cfg.claude.cli_version = "claude-test-model-1", "2.1.316"
    cfg.evaluation.environment = Path("env.yaml")
    cfg.paths.workspaces_dir = tmp_path / "work"
    cfg.safeguards.max_total_calls = 100
    return Study(cfg, project, pdir, tmp_path / "work")


def _result(identity, status, artifacts_dir: Path) -> cp.ClaudeRunResult:
    values = {f.name: None for f in fields(cp.ClaudeRunResult)}
    values.update(identity=dict(identity), status=status, started_at="t0", ended_at="t1", wall_seconds=1.5,
                  models_observed=["claude-test-model-1"], protected_path_references=[], argv=[], prompt_sha256="p",
                  settings_sha256="s", stdout_path="", stderr_path="", tool_trace_path="",
                  initial_snapshot_sha256="i", input_tokens=10, output_tokens=5, cache_creation_tokens=1,
                  cache_read_tokens=2, estimated_api_equivalent_usd=0.01, num_turns=3, cli_version="2.1.316",
                  changeset_paths=[])
    res = cp.ClaudeRunResult(**values)
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    from dataclasses import asdict
    atomic_write_text(artifacts_dir / "invocation.json", json.dumps(asdict(res)))
    return res


class FakeAgent:
    """Writes `ok_<checkpoint>` + `main.py` (an 'implementation'), with scripted misbehaviour per call."""

    def __init__(self, script=None):
        self.calls = []
        self.script = script or {}

    def run(self, prompt, cwd, artifacts_dir, identity, **limits):
        i = len(self.calls)
        work_root = cwd.parents[2]  # <workspaces_dir>/<study>/slot-N/workspace
        self.calls.append({"prompt": prompt, "cwd": cwd, "identity": dict(identity),
                           "files": sorted(p.relative_to(cwd).as_posix() for p in cwd.rglob("*") if p.is_file()),
                           "workspaces": sorted(p.relative_to(work_root).as_posix() for p in work_root.rglob("*")
                                                if p.is_dir() and p.parent == work_root / "t")})
        action = self.script.get(i)
        name = identity["checkpoint"]
        (cwd / "main.py").write_text(f"# implements up to {name}\n")
        if callable(action):
            action(cwd)
        if isinstance(action, BaseException):
            (cwd / "CRASHED_ATTEMPT_MARKER").write_text("partial")
            raise action
        (cwd / f"ok_{name}").write_text("done")
        status = action if isinstance(action, str) else cp.SUCCESS
        res = _result(identity, status, artifacts_dir)
        if status in cp.FATAL_STATUSES:
            raise cp.StopStudy(res)
        return res


class FakeEvaluator:
    def __init__(self, fail_times=0):
        self.calls = []
        self.fail_times = fail_times

    def evaluate(self, snapshot, problem, checkpoint, out_dir):
        self.calls.append({"snapshot": snapshot, "checkpoint": checkpoint,
                           "files": sorted(p.relative_to(snapshot).as_posix() for p in snapshot.rglob("*"))})
        if self.fail_times:
            self.fail_times -= 1
            return _infra("simulated evaluator crash")
        n = int(checkpoint.split("_")[1])
        ok = all((snapshot / f"ok_checkpoint_{k}").exists() for k in range(1, n + 1))
        data = {"pass_counts": {"Core": int(ok), "Regression": (n - 1) if ok else 0},
                "total_counts": {"Core": 1, "Regression": n - 1}, "infrastructure_failure": False,
                "tests": {f"{checkpoint}-Core": {"passed": [HIDDEN_TEST_NAME]}}}
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "evaluation.json").write_text(json.dumps(data))
        res = normalize(data)
        res.evaluation_json_path = str(out_dir / "evaluation.json")
        return res


def make_runner(s: Study, agent, evaluator, key=KEY) -> T.TrajectoryRunner:
    problem = load_problem_by_name(s.cfg.problems_dir, key.problem)
    from scb_atdd import prompts
    ctx = T.TrajectoryContext(s.cfg, key, problem, st.invariants(s.cfg), agent, evaluator,
                              prompts.entry_point(s.cfg.eval_environment, problem.entry_file),
                              {"PATH": "/usr/bin:/bin", "HOME": str(s.project)})
    return T.TrajectoryRunner(ctx)


def states(r: T.TrajectoryRunner) -> list[str]:
    return [r.state.cp(c)["state"] for c in r.checkpoints]


# ------------------------------------------------------------------ happy path

def test_full_trajectory_produces_expected_artifacts(study):
    agent, ev = FakeAgent(), FakeEvaluator()
    r = make_runner(study, agent, ev)
    assert r.run() == "complete"
    assert states(r) == [T.COMPLETE] * 3
    d = T.trajectory_dir(study.cfg, KEY)
    for rel in ("manifest.json", "state.json", "trajectory-summary.json",
                "checkpoint-01/specification.sha256", "checkpoint-01/checkpoint-record.json",
                "checkpoint-01/attempt-1/prompt.sha256", "checkpoint-01/attempt-1/snapshot/main.py",
                "checkpoint-01/attempt-1/official-eval.json", "checkpoint-01/attempt-1/implementation/invocation.json"):
        assert (d / rel).exists(), rel
    rec = json.loads((d / "checkpoint-02" / "checkpoint-record.json").read_text())
    assert rec["official_strict_pass"] is True and rec["regression_failures"] == 0
    assert rec["input_tokens"] == 10 and rec["estimated_api_equivalent_usd"] == pytest.approx(0.01)
    assert rec["arm"] == "baseline" and rec["attempts"] == 1 and rec["red_status"] is None
    assert rec["erosion"] is None and rec["verbosity"] is None  # P4, not zero
    summary = json.loads((d / "trajectory-summary.json").read_text())
    assert summary["all_strict"] is True and summary["strict_passed"] == 3
    rows = T.export_results(study.cfg).read_text().splitlines()
    assert [json.loads(x)["checkpoint_index"] for x in rows] == [1, 2, 3]
    assert not T.active_workspace(study.cfg).exists()  # no live workspace survives the run


def test_code_and_venv_persist_but_no_conversation_and_no_eval_feedback(study):
    agent = FakeAgent({0: lambda cwd: (cwd / ".venv").mkdir() or (cwd / ".venv" / "marker").write_text("v")})
    make_runner(study, agent, FakeEvaluator()).run()
    first, second = agent.calls[0], agent.calls[1]
    assert "files/input.txt" in first["files"] and "main.py" not in first["files"]
    assert {"main.py", "ok_checkpoint_1", ".venv/marker"} <= set(second["files"])
    assert "first checkpoint" in first["prompt"] and "previous checkpoints" in second["prompt"]
    # spec prepared like upstream: canary stripped, entry command substituted
    assert "canary" not in first["prompt"] and "`python toy.py`" in first["prompt"]
    for call in agent.calls:
        assert HIDDEN_TEST_NAME not in call["prompt"] and "pass_counts" not in call["prompt"]
        assert not [f for f in call["files"] if "evaluation" in f or f.endswith("official-eval.json")]
    # each checkpoint is a fresh invocation: identities differ, nothing resumes a session
    assert [c["identity"]["checkpoint"] for c in agent.calls] == ["checkpoint_1", "checkpoint_2", "checkpoint_3"]


def test_snapshot_excludes_assets_venv_and_evaluation_dir(study):
    def junk(cwd):
        for rel in (".venv/x", ".evaluation_tests/test_fake.py", "tests/assets/a", "__pycache__/m.pyc"):
            (cwd / rel).parent.mkdir(parents=True, exist_ok=True)
            (cwd / rel).write_text("x")
    ev = FakeEvaluator()
    make_runner(study, FakeAgent({0: junk}), ev).run()
    files = ev.calls[0]["files"]
    assert "main.py" in files and "ok_checkpoint_1" in files
    assert not [f for f in files if f.startswith((".venv", ".evaluation_tests", "files", "tests/assets", "__pycache__"))]


def test_rerun_is_idempotent(study):
    agent, ev = FakeAgent(), FakeEvaluator()
    make_runner(study, agent, ev).run()
    before = T.export_results(study.cfg).read_text()
    agent2, ev2 = FakeAgent(), FakeEvaluator()
    assert make_runner(study, agent2, ev2).run() == "complete"
    assert agent2.calls == [] and ev2.calls == []
    assert T.export_results(study.cfg).read_text() == before


def test_timeout_and_max_turns_are_submitted_and_evaluated(study):
    agent, ev = FakeAgent({0: cp.TIMEOUT, 1: cp.MAX_TURNS}), FakeEvaluator()
    r = make_runner(study, agent, ev)
    assert r.run() == "complete"
    recs = [json.loads((r.cp_dir(i) / "checkpoint-record.json").read_text()) for i in range(3)]
    assert [x["agent_status"] for x in recs] == [cp.TIMEOUT, cp.MAX_TURNS, cp.SUCCESS]


# ------------------------------------------------------------------ resume

def test_crash_mid_agent_resumes_on_reset_workspace(study):
    r1 = make_runner(study, FakeAgent({1: KeyboardInterrupt()}), FakeEvaluator())
    with pytest.raises(KeyboardInterrupt):
        r1.run()
    assert states(r1) == [T.COMPLETE, T.INTERRUPTED_INFRA, T.QUEUED]
    assert not T.active_workspace(study.cfg).exists()

    agent = FakeAgent()
    r2 = make_runner(study, agent, FakeEvaluator())
    assert r2.run() == "complete"
    assert [c["identity"]["checkpoint"] for c in agent.calls] == ["checkpoint_2", "checkpoint_3"]
    files = agent.calls[0]["files"]
    assert "CRASHED_ATTEMPT_MARKER" not in files  # partial attempt discarded
    assert {"main.py", "ok_checkpoint_1", "files/input.txt", ".resumed"} <= set(files)  # snapshot+assets+resume cmd
    assert agent.calls[0]["identity"]["attempt"] == "2"
    cdir = r2.cp_dir(1)
    assert (cdir / "attempt-1").is_dir() and (cdir / "attempt-2" / "snapshot").is_dir()
    assert not (cdir / "attempt-1" / "snapshot").exists()  # attempts never mixed
    assert json.loads((cdir / "checkpoint-record.json").read_text())["attempts"] == 2


def test_repeated_infra_failures_censor_the_trajectory(study):
    study.cfg.design.max_attempts_per_checkpoint = 2
    for _ in range(2):
        with pytest.raises(KeyboardInterrupt):
            make_runner(study, FakeAgent({0: KeyboardInterrupt()}), FakeEvaluator()).run()
    agent = FakeAgent()
    r = make_runner(study, agent, FakeEvaluator())
    assert r.run() == "censored"
    assert agent.calls == [] and states(r)[0] == T.INVALID_RUN
    assert r.state.data["status"] == "censored"


def test_crash_during_evaluation_resumes_without_model_call(study):
    r1 = make_runner(study, FakeAgent(), FakeEvaluator(fail_times=1))
    with pytest.raises(T.StopRun):
        r1.run()
    assert r1.state.cp("checkpoint_1")["resume_from"] == "evaluation"
    agent, ev = FakeAgent(), FakeEvaluator()
    r2 = make_runner(study, agent, ev)
    assert r2.run() == "complete"
    assert [c["identity"]["checkpoint"] for c in agent.calls] == ["checkpoint_2", "checkpoint_3"]
    assert ev.calls[0]["checkpoint"] == "checkpoint_1"


def test_evaluate_pending_never_calls_agent(study, monkeypatch):
    with pytest.raises(T.StopRun):
        make_runner(study, FakeAgent(), FakeEvaluator(fail_times=1)).run()
    ev = FakeEvaluator()
    assert st.evaluate_pending(study.cfg, ev) == 1  # _NoAgent would raise if called
    r = make_runner(study, FakeAgent(), ev)
    assert states(r)[0] == T.COMPLETE and states(r)[1] == T.QUEUED


@pytest.mark.parametrize("status,state", [(cp.QUOTA_EXHAUSTED, T.INTERRUPTED_QUOTA),
                                          (cp.AUTH_FAILURE, T.INTERRUPTED_INFRA)])
def test_fatal_agent_status_stops_run_cleanly(study, status, state):
    r = make_runner(study, FakeAgent({1: status}), FakeEvaluator())
    with pytest.raises(T.StopRun):
        r.run()
    assert states(r)[:2] == [T.COMPLETE, state]
    assert r.state.cp("checkpoint_2")["infra_attempts"] == (0 if state == T.INTERRUPTED_QUOTA else 1)
    agent = FakeAgent()
    assert make_runner(study, agent, FakeEvaluator()).run() == "complete"  # resume later, same checkpoint
    assert agent.calls[0]["identity"]["checkpoint"] == "checkpoint_2"


def test_infra_censored_result_is_not_scored(study):
    r = make_runner(study, FakeAgent({0: cp.MALFORMED_OUTPUT}), FakeEvaluator())
    with pytest.raises(T.StopRun):
        r.run()
    assert states(r)[0] == T.INTERRUPTED_INFRA
    assert not (r.cp_dir(0) / "checkpoint-record.json").exists()


def test_hidden_content_in_workspace_blocks_the_study(study):
    leak = lambda cwd: shutil.copy(study.problem_dir / "tests" / "test_checkpoint_2.py", cwd / "notes.py")  # noqa: E731
    r = make_runner(study, FakeAgent({0: leak}), FakeEvaluator())
    with pytest.raises(T.IsolationBreach):
        r.run()
    entry = r.state.cp("checkpoint_1")
    assert entry["state"] == T.INVALID_RUN and entry["history"][-1]["error_kind"] == "protocol_violation"


@pytest.mark.parametrize("field,value", [("model", "claude-other"), ("prompt_set_sha256", "x"),
                                         ("runner_git_sha", "zzz"), ("protocol_version", "9.9")])
def test_changed_invariants_refuse_resume(study, field, value):
    r = make_runner(study, FakeAgent({1: KeyboardInterrupt()}), FakeEvaluator())
    with pytest.raises(KeyboardInterrupt):
        r.run()
    r2 = make_runner(study, FakeAgent(), FakeEvaluator())
    r2.ctx.invariants = {**r2.ctx.invariants, field: value}
    with pytest.raises(T.ManifestMismatch, match=field):
        r2.run()


# ------------------------------------------------------------------ study level

def test_run_study_isolates_trajectories(study, monkeypatch):
    monkeypatch.setattr(st, "preflight", lambda cfg: [])
    study.cfg.design.repetitions = 2
    seen = []

    def factory(ledger, protected):
        agent = FakeAgent()
        seen.append((agent, protected))
        return agent

    outcomes = st.run_study(study.cfg, agent_factory=factory, evaluator=FakeEvaluator(),
                            parent_env={"PATH": "/usr/bin:/bin", "HOME": str(study.project)})
    assert set(outcomes.values()) == {"complete"} and len(outcomes) == 2
    for agent, protected in seen:
        assert study.project.resolve() in {p.resolve() for p in protected}
        for call in agent.calls:
            assert call["workspaces"] == ["t/slot-1"]  # one slot when sequential
    first_call_rep2 = seen[1][0].calls[0]
    assert "main.py" not in first_call_rep2["files"]  # rep 2 starts from scratch, not from rep 1's code
    assert len(T.export_results(study.cfg).read_text().splitlines()) == 6
    assert json.loads((T.study_dir(study.cfg) / "study-manifest.json").read_text())["allow_api_fallback"] is False


def test_study_manifest_mismatch_blocks_rerun(study, monkeypatch):
    monkeypatch.setattr(st, "preflight", lambda cfg: [])
    run = lambda: st.run_study(study.cfg, agent_factory=lambda l, p: FakeAgent(), evaluator=FakeEvaluator(),  # noqa
                               parent_env={"PATH": "/usr/bin", "HOME": str(study.project)})
    run()
    study.cfg.limits.max_turns = 99
    with pytest.raises(T.ManifestMismatch, match="config_sha256"):
        run()


def test_study_lock_prevents_concurrent_runs(study):
    with st.study_lock(study.cfg):
        with pytest.raises(st.StudyError, match="already running"):
            with st.study_lock(study.cfg):
                pass
    with st.study_lock(study.cfg):  # released afterwards
        pass


def test_plan_counts_calls_and_never_calls_a_model(study):
    study.cfg.design.arms = ["baseline", "atdd"]
    study.cfg.design.repetitions = 2
    p = st.plan(study.cfg)
    assert p["planned_calls"] == 2 * (3 * 1 + 3 * 2)
    assert p["max_calls_with_repairs"] == p["planned_calls"] + 2 * 3 * study.cfg.atdd.max_repair_rounds
    assert p["max_calls_including_retries"] == p["max_calls_with_repairs"] * 2
    assert "atdd" in st.format_plan(p)
    assert not any("not implemented" in x for x in st.preflight(study.cfg))


def test_schedule_is_deterministic_and_counterbalanced():
    s1 = build_schedule(["a", "b", "c", "d"], ["baseline", "atdd"], 3, seed=7)
    assert s1 == build_schedule(["a", "b", "c", "d"], ["baseline", "atdd"], 3, seed=7)
    assert s1 != build_schedule(["a", "b", "c", "d"], ["baseline", "atdd"], 3, seed=8)
    blocks = [s1[i:i + 2] for i in range(0, len(s1), 2)]
    assert all({k.arm for k in b} == {"baseline", "atdd"} and b[0].problem == b[1].problem
               and b[0].repetition == b[1].repetition for b in blocks)
    firsts = [b[0].arm for b in blocks]
    assert abs(firsts.count("baseline") - firsts.count("atdd")) <= 1
    assert len(set(s1)) == 24


# ------------------------------------------------------------------ normalization

def test_normalize_matches_upstream_formulas():
    r = normalize({"pass_counts": {"Core": 2, "Functionality": 3, "Regression": 4, "Error": 1},
                   "total_counts": {"Core": 2, "Functionality": 4, "Regression": 5, "Error": 1},
                   "infrastructure_failure": False})
    assert r.strict_pass_rate == pytest.approx(10 / 12)
    assert r.isolated_pass_rate == pytest.approx(6 / 7) and r.core_pass_rate == 1.0
    assert (r.official_strict_pass, r.official_isolated_pass, r.official_core_pass) == (False, False, True)
    assert r.regression_failures == 1


def test_normalize_infra_failure_is_not_a_fail():
    r = normalize({"pass_counts": {}, "total_counts": {}, "infrastructure_failure": True})
    assert r.status == EVAL_INFRA_ERROR and r.official_strict_pass is None


def test_zero_tests_is_never_a_pass():
    assert normalize({"pass_counts": {}, "total_counts": {}}).official_strict_pass is False


def test_progress_lines_and_status(study, monkeypatch):
    lines = []
    monkeypatch.setattr(T, "PROGRESS", lines.append)
    r = make_runner(study, FakeAgent({1: KeyboardInterrupt()}), FakeEvaluator())
    with pytest.raises(KeyboardInterrupt):
        r.run()
    text = "\n".join(lines)
    assert "toy/baseline/rep-01" in text and "agent working (baseline)" in text
    assert "checkpoint complete" in text and "INTERRUPTED (infrastructure)" in text
    assert st.trajectory_status(study.cfg, KEY, 3) == "stopped 1/3"
    make_runner(study, FakeAgent(), FakeEvaluator()).run()
    assert st.trajectory_status(study.cfg, KEY, 3) == "complete"
    assert st.trajectory_status(study.cfg, TrajectoryKey("toy", "atdd", 1), 3) == "pending"
