"""Protocol 0.3.0 (per-test time limit, named hanging tests), true regressions, and parallel workers.

Model-free: real pytest for agent-test runs, the in-process fake agent/evaluator for studies.
"""

import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from conftest import make_agent
from test_trajectory import FakeAgent, FakeEvaluator, study  # noqa: F401  (fixture)

from scb_atdd import acceptance as acc
from scb_atdd import cancel, prompts
from scb_atdd import claude_print as cp
from scb_atdd import report as R
from scb_atdd import study as st
from scb_atdd import trajectory as T
from scb_atdd.config import ConfigError, StudyConfig, validate
from scb_atdd.telemetry import BudgetExceeded, UsageLedger

ENV = {"PATH": "/usr/bin:/bin"}


def suite(tmp_path: Path, body: str) -> Path:
    ws = tmp_path / "ws"
    (ws / "tests" / "acceptance").mkdir(parents=True)
    (ws / "tests" / "acceptance" / "test_s.py").write_text(body)
    return ws


def runner(suite_s: float, test_s: float) -> acc.AcceptanceRunner:
    return acc.AcceptanceRunner(isolation="none", hide_paths=(), python=Path(sys.executable),
                                timeout_seconds=suite_s, per_test_timeout_seconds=test_s)


# ======================================================================= per-test limit

HANGING = (
    "import subprocess, sys, time\n"
    "def test_ok(): pass\n"
    "def test_waits_for_input():\n"
    "    p = subprocess.Popen([sys.executable, '-c', 'input()'], stdin=subprocess.PIPE, stdout=subprocess.PIPE)\n"
    "    p.stdout.readline()  # the program waits for input, the test waits for output\n"
    "def test_sleeps():\n    time.sleep(60)\n"
    "def test_after(): assert 1 == 2\n"
)


def test_hanging_tests_are_stopped_named_and_the_suite_continues(tmp_path):
    t0 = time.monotonic()
    run = runner(60, 1).run(suite(tmp_path, HANGING), tmp_path / "out")
    assert time.monotonic() - t0 < 30
    assert run.status == "ran" and run.exit_code == 1
    got = {t.id.split("::")[-1]: (t.outcome, t.kind) for t in run.tests}
    assert got["test_waits_for_input"] == ("failed", "timeout")
    assert got["test_sleeps"] == ("failed", "timeout")
    assert got["test_ok"] == ("passed", None) and got["test_after"] == ("failed", "behavioral")  # suite went on
    assert run.timed_out_tests == ["tests/acceptance/test_s.py::test_waits_for_input",
                                   "tests/acceptance/test_s.py::test_sleeps"]
    assert run.finished_tests == 4 and run.running_when_stopped is None
    assert (run.suite_limit_seconds, run.test_limit_seconds) == (60, 1)
    assert (tmp_path / "out" / "progress.log").exists()


def test_hanging_fixture_is_stopped_too(tmp_path):
    body = "import time, pytest\n@pytest.fixture\ndef slow():\n    time.sleep(60)\ndef test_x(slow): pass\n"
    run = runner(60, 1).run(suite(tmp_path, body), tmp_path / "out")
    assert [(t.outcome, t.kind) for t in run.tests] == [("error", "timeout")]


def test_suite_timeout_names_the_running_test(tmp_path):
    body = "import time\ndef test_a(): pass\ndef test_b(): pass\ndef test_stuck():\n    time.sleep(60)\n"
    run = runner(3, 50).run(suite(tmp_path, body), tmp_path / "out")
    assert run.status == "timeout"
    assert run.running_when_stopped == "tests/acceptance/test_s.py::test_stuck" and run.finished_tests == 2
    gate = acc.gate_verdict([run, run])
    report = acc.gate_report(gate, run, command="python -m pytest tests/acceptance")
    assert "TIMEOUT" in report
    assert "after 3 s while `tests/acceptance/test_s.py::test_stuck` was running" in report
    assert "2 tests had finished (limits: 50 s per test, 3 s for the whole suite)" in report


def test_gate_report_lists_per_test_timeouts_with_limits(tmp_path):
    run = runner(60, 1).run(suite(tmp_path, HANGING), tmp_path / "out")
    report = acc.gate_report(acc.gate_verdict([run, run]), run, command="cmd")
    assert "-> RED" in report
    assert "Tests stopped by the per-test time limit (2)" in report and "1 s per test, 60 s" in report
    assert "- tests/acceptance/test_s.py::test_sleeps" in report


def test_representative_run_prefers_the_timed_out_run():
    ok = acc.SuiteRun("ran", 0, 1.0)
    late = acc.SuiteRun("timeout", None, 600.0, running_when_stopped="t::x")
    assert acc.representative_run([ok, late]) is late
    assert acc.representative_run([ok, ok]) is ok


def test_red_counts_per_test_timeouts_as_behavioral():
    run = acc.SuiteRun("ran", 1, 1.0, [acc.TestOutcome("t::new", "failed", "timeout", acc.TIMEOUT_MARK)],
                       timed_out_tests=["t.py::new"], suite_limit_seconds=600, test_limit_seconds=60)
    v = acc.red_verdict(run, [])
    assert v["red_status"] == acc.RED_BEHAVIORAL and v["red_valid"] and v["new_timed_out"] == 1
    assert "per-test time limit" in acc.red_summary(v, run)


def test_red_summary_explains_a_whole_suite_timeout():
    run = acc.SuiteRun("timeout", None, 600.0, running_when_stopped="t.py::stuck", finished_tests=3,
                       suite_limit_seconds=600, test_limit_seconds=60)
    v = acc.red_verdict(run, [])
    assert v["red_status"] == acc.RED_TIMEOUT
    assert "while `t.py::stuck` was running" in acc.red_summary(v, run)


def test_agent_test_run_is_cancellable(tmp_path):
    ws = suite(tmp_path, "import time\ndef test_x():\n    time.sleep(60)\n")
    r = runner(120, 100)
    timer = threading.Timer(1.0, cancel.CANCEL.set)
    timer.start()
    t0 = time.monotonic()
    try:
        with pytest.raises(cancel.Cancelled):
            r.run(ws, tmp_path / "out")
    finally:
        cancel.CANCEL.clear()
        timer.cancel()
    assert time.monotonic() - t0 < 20


def test_per_test_limit_must_be_below_the_suite_limit():
    cfg = StudyConfig(project_root=Path("."))
    cfg.atdd.per_test_timeout_seconds = cfg.atdd.test_run_timeout_seconds
    with pytest.raises(ConfigError, match="per_test_timeout_seconds"):
        validate(cfg)


def test_atdd_prompts_state_the_time_limits(study):
    ctx = prompts.CheckpointContext(spec="Spec.", entry=prompts.EntryPoint("toy.py", "uv run toy.py"),
                                    is_first_checkpoint=True, checkpoint_turn_budget=60)
    d = study.cfg.prompts_dir
    test = prompts.render(d, prompts.ATDD_TEST, ctx, phase_turn_budget=20, test_time_limit=60, suite_time_limit=600)
    assert "stops any test after 60 seconds" in test.text and "whole suite after 600 seconds" in test.text
    assert "never wait for input" in test.text
    impl = prompts.render(d, prompts.ATDD_IMPLEMENT, ctx, phase_turn_budget=40, red_summary="r")
    rep = prompts.render(d, prompts.ATDD_REPAIR, ctx, phase_turn_budget=40, gate_report="g")
    assert all("Each test is stopped after 60 seconds" in p.text for p in (impl, rep))
    base = prompts.render(d, prompts.BASELINE, ctx)
    assert "seconds" not in base.text.split("## Your task")[-1]  # arm A is not told about harness tests


# ======================================================================= true regressions

def _eval(path: Path, name: str, tests: dict) -> Path:
    path.mkdir(parents=True)
    (path / "evaluation.json").write_text(json.dumps({"checkpoint_name": name, "tests": tests}))
    return path


def test_breakages_count_only_tests_that_worked_before(tmp_path):
    a1, a2, a3 = (tmp_path / f"cp{i}" for i in (1, 2, 3))
    _eval(a1 / "official-eval", "checkpoint_1", {"checkpoint_1-Core": {"passed": ["t_ok", "t_broken"],
                                                                         "failed": ["t_never"]}})
    _eval(a2 / "official-eval", "checkpoint_2", {
        "checkpoint_1-Regression": {"passed": ["t_ok"], "failed": ["t_broken", "t_never"]},
        "checkpoint_2-Core": {"passed": [], "failed": ["t_new"]}})
    _eval(a3 / "official-eval", "checkpoint_3", {
        "checkpoint_1-Regression": {"passed": ["t_ok", "t_broken"], "failed": ["t_never"]},
        "checkpoint_2-Regression": {"passed": [], "failed": ["t_new"]}})
    rows = [{"problem_id": "p", "arm": "a", "repetition_id": 1, "checkpoint_index": i,
             "checkpoint_name": f"checkpoint_{i}"} for i in (1, 2, 3)]
    R._add_breakages(list(zip(rows, (a1, a2, a3))))
    # cp2: t_broken passed at cp1 and fails now (1); t_never never worked; t_new is cp2's own test.
    # cp3: t_new and t_never were already failing; t_broken was repaired.
    assert [r["regression_breakages"] for r in rows] == [0, 1, 0]


def test_breakages_unknown_when_the_previous_checkpoint_is_missing(tmp_path):
    a2 = tmp_path / "cp2"
    _eval(a2 / "official-eval", "checkpoint_2", {"checkpoint_1-Regression": {"failed": ["x"]}})
    row = {"problem_id": "p", "arm": "a", "repetition_id": 1, "checkpoint_index": 2, "checkpoint_name": "checkpoint_2"}
    R._add_breakages([(row, a2)])
    assert row["regression_breakages"] is None


# ======================================================================= ledger, dirty flag

def test_ledger_cap_holds_under_concurrent_reservations(tmp_path):
    ledger = UsageLedger(tmp_path / "ledger.json", max_total_calls=50)
    ok, refused = [], []

    def go():
        for _ in range(20):
            try:
                ledger.reserve()
                ok.append(1)
            except BudgetExceeded:
                refused.append(1)

    threads = [threading.Thread(target=go) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(ok) == 50 and len(refused) == 110
    assert json.loads((tmp_path / "ledger.json").read_text())["total_calls"] == 50


def test_dirty_flag_ignores_local_study_configs(tmp_path):
    git = lambda *a: subprocess.run(["git", "-C", str(tmp_path), *a], check=True, capture_output=True)
    git("init", "-q")
    (tmp_path / "configs" / "prompts").mkdir(parents=True)
    (tmp_path / "configs" / "pilot.yaml").write_text("a: 1\n")
    (tmp_path / "configs" / "prompts" / "x.md").write_text("p\n")
    (tmp_path / "code.py").write_text("x = 1\n")
    git("add", ".")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    (tmp_path / "configs" / "pilot.yaml").write_text("a: 2\n")
    assert st.git_is_dirty_safe(tmp_path) is False
    (tmp_path / "configs" / "prompts" / "x.md").write_text("changed\n")
    assert st.git_is_dirty_safe(tmp_path) is True


# ======================================================================= parallel workers

def _run(study, workers, factory, evaluator=None):
    study.cfg.design.repetitions = 2
    study.cfg.design.arms = ["baseline"]
    return st.run_study(study.cfg, agent_factory=factory, evaluator=evaluator or FakeEvaluator(),
                        parent_env={"PATH": "/usr/bin:/bin", "HOME": str(study.project)}, workers=workers)


def test_workers_run_trajectories_in_separate_protected_slots(study, monkeypatch):
    monkeypatch.setattr(st, "preflight", lambda cfg: [])
    study.cfg.design.problems = ["toy"]
    seen, lock = [], threading.Lock()
    inside = threading.Barrier(2, timeout=10)

    def factory(ledger, protected):
        agent = FakeAgent(script={0: lambda cwd: inside.wait()})  # both trajectories are live at once
        with lock:
            seen.append((agent, protected))
        return agent

    outcomes = _run(study, 2, factory)
    assert set(outcomes.values()) == {"complete"} and len(outcomes) == 2
    cwds = {a.calls[0]["cwd"] for a, _ in seen}
    assert {c.parent.name for c in cwds} == {"slot-1", "slot-2"}  # arm-neutral, one per worker
    for agent, protected in seen:
        own = agent.calls[0]["cwd"].parent
        other = ({c.parent for c in cwds} - {own}).pop()
        assert other in protected and own not in protected
    rows = [json.loads(line) for line in T.export_results(study.cfg).read_text().splitlines()]
    assert len(rows) == 6 and {r["parallel_workers"] for r in rows} == {2}
    assert "max_parallel_agent_calls" not in json.loads((T.study_dir(study.cfg) / "study-manifest.json").read_text())


def test_one_worker_stopping_stops_the_others_at_a_checkpoint_boundary(study, monkeypatch):
    monkeypatch.setattr(st, "preflight", lambda cfg: [])
    started, quota = threading.Event(), threading.Event()
    agents = []

    class QuotaOnSecondCall(FakeAgent):
        def run(self, prompt, cwd, artifacts_dir, identity, **limits):
            if len(self.calls) == 0:
                started.wait(10)
            if len(self.calls) == 1:
                quota.set()
                self.script[1] = cp.QUOTA_EXHAUSTED
            return super().run(prompt, cwd, artifacts_dir, identity, **limits)

    def factory(ledger, protected):
        if not agents:
            agent = QuotaOnSecondCall()
        else:  # the other worker is mid-trajectory when the quota hits
            agent = FakeAgent(script={0: lambda cwd: started.set(),
                                      1: lambda cwd: (quota.wait(10), time.sleep(0.5))})
        agents.append(agent)
        return agent

    with pytest.raises(T.StopRun, match=cp.QUOTA_EXHAUSTED):
        _run(study, 2, factory)
    states = {k.repetition: T.StateStore(T.trajectory_dir(study.cfg, k) / "state.json").data
              for k in st.schedule(study.cfg)}
    first, second = (states[int(a.calls[0]["identity"]["repetition"])] for a in agents)
    assert first["checkpoints"]["checkpoint_2"]["state"] == T.INTERRUPTED_QUOTA
    # the other worker finished the checkpoint it was in, then stopped before starting checkpoint 3
    assert second["checkpoints"]["checkpoint_2"]["state"] == T.COMPLETE
    assert "checkpoint_3" not in second["checkpoints"] and second["status"] != "complete"
    assert len(agents[1].calls) == 2


def test_ctrl_c_cancels_running_calls_in_every_worker(study, monkeypatch):
    monkeypatch.setattr(st, "preflight", lambda cfg: [])
    both = threading.Barrier(3, timeout=10)

    class Hanging(FakeAgent):
        def run(self, prompt, cwd, artifacts_dir, identity, **limits):
            both.wait()
            while not cancel.CANCEL.is_set():
                time.sleep(0.05)
            raise cancel.Cancelled("run cancelled")

    def interrupt():
        both.wait()
        import _thread
        _thread.interrupt_main()

    threading.Thread(target=interrupt, daemon=True).start()
    with pytest.raises(KeyboardInterrupt):
        _run(study, 2, lambda ledger, protected: Hanging())
    assert not cancel.CANCEL.is_set()  # cleared for the next run
    for key in st.schedule(study.cfg):
        cps = T.StateStore(T.trajectory_dir(study.cfg, key) / "state.json").data["checkpoints"]
        assert cps["checkpoint_1"]["state"] == T.INTERRUPTED_INFRA  # resumable, recorded per worker


def test_cancelled_claude_call_kills_the_process_group(env, fake_claude, tmp_path):
    pid_file = tmp_path / "child.pid"
    fake_claude.set(mode="sleep", child_pid_path=str(pid_file))
    agent, ledger = make_agent(env)
    timer = threading.Timer(1.0, cancel.CANCEL.set)
    timer.start()
    t0 = time.monotonic()
    try:
        with pytest.raises(cancel.Cancelled):
            agent.run("prompt", env.workspace, env.artifacts, {"phase": "x"})
    finally:
        cancel.CANCEL.clear()
        timer.cancel()
    assert time.monotonic() - t0 < 20
    assert json.loads((env.artifacts / "invocation.json").read_text())["status"] == cp.INTERRUPTED
    assert ledger.state.total_calls == 1


def test_workers_flag_is_bounded():
    from scb_atdd.cli import build_parser
    assert build_parser().parse_args(["run", "--workers", "3"]).workers == 3
    with pytest.raises(SystemExit):
        build_parser().parse_args(["run", "--workers", "0"])


def test_calibrate_in_parallel_matches_sequential(study, monkeypatch):
    calls = []

    class Eval(FakeEvaluator):
        def evaluate(self, snapshot, problem, checkpoint, out_dir):
            calls.append(checkpoint)
            return super().evaluate(snapshot, problem, checkpoint, out_dir)

    for cpn in ("checkpoint_2", "checkpoint_3"):
        (study.problem_dir / "solutions" / cpn).mkdir()
        (study.problem_dir / "solutions" / cpn / "toy.py").write_text("x = 1\n")
    out = st.calibrate(study.cfg, evaluator=Eval(), workers=3)
    summary = json.loads((out / "summary.json").read_text())
    assert sorted(summary) == ["toy/checkpoint_1", "toy/checkpoint_2", "toy/checkpoint_3"]
    assert len(calls) == 3 * study.cfg.evaluation.calibration_repeats
    assert all(v["deterministic"] for v in summary.values())


def test_workers_never_overlap_test_execution(study, monkeypatch):
    monkeypatch.setattr(st, "preflight", lambda cfg: [])
    active, peak, lock = [0], [0], threading.Lock()

    class SlowEvaluator(FakeEvaluator):
        def evaluate(self, snapshot, problem, checkpoint, out_dir):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            time.sleep(0.2)
            try:
                return super().evaluate(snapshot, problem, checkpoint, out_dir)
            finally:
                with lock:
                    active[0] -= 1

    outcomes = _run(study, 3, lambda ledger, protected: FakeAgent(), SlowEvaluator())
    assert set(outcomes.values()) == {"complete"}
    assert peak[0] == 1  # agents ran in parallel, evaluations one at a time


def test_serialized_proxy_gives_up_when_cancelled():
    gate = threading.Lock()
    gate.acquire()
    proxy = cancel.Serialized(type("T", (), {"run": lambda self: "ran", "x": 1})(), "run", gate)
    assert proxy.x == 1
    threading.Timer(0.3, cancel.CANCEL.set).start()
    try:
        with pytest.raises(cancel.Cancelled):
            proxy.run()
    finally:
        cancel.CANCEL.clear()
