"""P3: ATDD arm. Real pytest runs over agent-written files; fake agent and evaluator; no model."""

import json
import shutil
import sys
from pathlib import Path

import pytest

from scb_atdd import acceptance as acc
from scb_atdd import claude_print as cp
from scb_atdd import prompts
from scb_atdd import study as st
from scb_atdd import trajectory as T
from scb_atdd.experiments import TrajectoryKey
from scb_atdd.upstream import load_problem_by_name
from test_trajectory import HIDDEN_TEST_NAME, FakeEvaluator, _result, study  # noqa: F401  (fixture)

KEY = TrajectoryKey("toy", "atdd", 1)
HAS_BWRAP = shutil.which("bwrap") is not None


def app_source(n: int) -> str:
    allowed = ", ".join(f"'cp{k}'" for k in range(1, n + 1))
    return (f"import sys\nif sys.argv[1] in ({allowed},):\n    print('ok ' + sys.argv[1])\nelse:\n"
            "    sys.exit(3)\n")


def acceptance_test(n: int, name: str | None = None) -> str:
    return (f"import subprocess, sys\n\n\ndef test_{name or f'cp{n}'}():\n"
            f"    r = subprocess.run([sys.executable, 'toy.py', 'cp{n}'], capture_output=True, text=True)\n"
            f"    assert r.stdout.strip() == 'ok cp{n}'\n")


class AtddAgent:
    """TEST phase writes tests/acceptance/test_cp<n>.py; IMPLEMENT writes toy.py. Scriptable per (phase, n)."""

    def __init__(self, script=None):
        self.calls = []
        self.script = script or {}

    def run(self, prompt, cwd, artifacts_dir, identity, **limits):
        phase, n = identity["phase"], int(identity["checkpoint"].split("_")[1])
        self.calls.append({"phase": phase, "n": n, "prompt": prompt, "limits": limits,
                           "files": {p.relative_to(cwd).as_posix(): p.read_text(errors="replace")
                                     for p in cwd.rglob("*") if p.is_file() and ".venv" not in p.parts}})
        action = self.script.get((phase, n))
        if not (isinstance(action, tuple) and action[0] == "replace"):
            if phase == "atdd-test":
                (cwd / "tests" / "acceptance").mkdir(parents=True, exist_ok=True)
                (cwd / "tests" / "acceptance" / f"test_cp{n}.py").write_text(acceptance_test(n))
            else:
                (cwd / "toy.py").write_text(app_source(n))
                (cwd / f"ok_checkpoint_{n}").write_text("done")
        fn = action[1] if isinstance(action, tuple) else action
        if callable(fn):
            fn(cwd)
        if isinstance(fn, BaseException):
            raise fn
        status = fn if isinstance(fn, str) else cp.SUCCESS
        res = _result(identity, status, artifacts_dir)
        stdout = artifacts_dir / "stdout.jsonl"
        stdout.write_text(json.dumps({"type": "result", "result": f"explanation for {phase} {n}"}) + "\n")
        res.stdout_path = str(stdout)
        if status in cp.FATAL_STATUSES:
            raise cp.StopStudy(res)
        return res


def runner_for(s, isolation="none", hide=()):
    return acc.AcceptanceRunner(isolation=isolation, hide_paths=tuple(hide), python=Path(sys.executable),
                                timeout_seconds=60)


def make(s, agent, evaluator=None, acceptance=None, key=KEY):
    problem = load_problem_by_name(s.cfg.problems_dir, key.problem)
    ctx = T.TrajectoryContext(s.cfg, key, problem, st.invariants(s.cfg), agent, evaluator or FakeEvaluator(),
                              prompts.entry_point(s.cfg.eval_environment, problem.entry_file),
                              {"PATH": "/usr/bin:/bin", "HOME": str(s.project)},
                              acceptance or runner_for(s))
    return T.TrajectoryRunner(ctx)


def evidence(r, i, name):
    entry = r.state.cp(r.checkpoints[i])
    return json.loads((r.cp_dir(i) / f"attempt-{entry['submitted_attempt']}" / name).read_text())


def record(r, i):
    return json.loads((r.cp_dir(i) / "checkpoint-record.json").read_text())


# ======================================================================= trajectory

def test_atdd_trajectory_enforces_test_red_implement_green(study):
    agent = AtddAgent()
    r = make(study, agent)
    assert r.run() == "complete"
    assert [c["phase"] for c in agent.calls] == ["atdd-test", "atdd-implement"] * 3
    for i in range(3):
        red, green, rec = evidence(r, i, "red-evidence.json"), evidence(r, i, "green-evidence.json"), record(r, i)
        assert red["verdict"]["red_status"] == acc.RED_BEHAVIORAL and red["verdict"]["new_tests"] == 1
        assert red["verdict"]["existing_tests"] == i and red["verdict"]["existing_passed"] == i  # cumulative suite
        assert green["verdict"]["green_status"] == acc.GATE_GREEN and green["verdict"]["tests"] == i + 1
        assert green["verdict"]["exit_codes"] == [0, 0] and green["verdict"]["repair_rounds"] == 0
        assert rec["red_status"] == "red_behavioral" and rec["green_status"] == "green" and rec["red_valid"]
        assert rec["atdd_protocol_violation"] is False and rec["tests_weakened"] is False
        assert rec["invocations"] == 2 and rec["input_tokens"] == 20  # both phases counted
        assert rec["estimated_api_equivalent_usd"] == pytest.approx(0.02)
        assert rec["official_strict_pass"] is True and rec["test_phase_turn_fraction"] == 0.5
        adir = r.cp_dir(i) / "attempt-1"
        for rel in ("pre-test", "frozen-tests", "test-phase/invocation.json", "implementation/invocation.json",
                    "red/junit.xml", "red-2/junit.xml", "gate-0-1/junit.xml", "gate-0-2/junit.xml",
                    "snapshot/tests/acceptance"):
            assert (adir / rel).exists(), rel
    assert red["agent_explanation"] == "explanation for atdd-test 3"


def test_implement_prompt_carries_harness_red_summary_and_no_hidden_feedback(study):
    agent = AtddAgent()
    make(study, agent).run()
    impl = [c for c in agent.calls if c["phase"] == "atdd-implement"]
    assert "Harness RED check" in impl[0]["prompt"] and "red_behavioral" in impl[0]["prompt"]
    assert "test_cp1" in impl[0]["prompt"] and "failed (behavioral)" in impl[0]["prompt"]
    for c in agent.calls:
        assert HIDDEN_TEST_NAME not in c["prompt"] and "pass_counts" not in c["prompt"]
        assert not [f for f in c["files"] if "official-eval" in f or "evaluation.json" in f]


def test_budget_is_split_with_carry_over_and_never_exceeds_baseline_total(study):
    agent = AtddAgent()
    make(study, agent).run()
    t, i = agent.calls[0]["limits"], agent.calls[1]["limits"]
    assert t["max_turns"] == 20 and t["timeout_seconds"] == pytest.approx(1200)
    assert i["max_turns"] == 60 - 3  # fake TEST used 3 turns: the rest carries over
    assert i["timeout_seconds"] == pytest.approx(3600 - 1.5)
    assert 3 + i["max_turns"] == study.cfg.limits.max_turns
    assert "at most 20 turns" in agent.calls[0]["prompt"] and "remaining 57 turns" in agent.calls[1]["prompt"]


def test_production_edits_during_test_phase_are_reverted_and_flagged(study):
    def sneaky(cwd):
        (cwd / "toy.py").write_text("print('IMPLEMENTED EARLY')\n")
        (cwd / "helper.py").write_text("x = 1\n")
        (cwd / "files" / "input.txt").unlink()
        (cwd / "requirements.txt").write_text("requests\n")
    agent = AtddAgent({("atdd-test", 2): sneaky})
    r = make(study, agent)
    assert r.run() == "complete"
    red = evidence(r, 1, "red-evidence.json")
    diff = red["test_phase_diff"]
    assert diff["changed_production"] is True
    assert diff["reverted_added"] == ["helper.py", "requirements.txt"]
    assert diff["reverted_modified"] == ["toy.py"] and diff["reverted_deleted"] == ["files/input.txt"]
    assert red["verdict"]["red_status"] == acc.RED_BEHAVIORAL  # RED ran on the genuine pre-change code
    impl_files = [c for c in agent.calls if c["phase"] == "atdd-implement"][1]["files"]
    assert impl_files["toy.py"] == app_source(1) and "helper.py" not in impl_files
    assert "files/input.txt" in impl_files
    rec = record(r, 1)
    assert rec["atdd_protocol_violation"] is True and rec["test_phase_changed_production"] is True
    assert record(r, 0)["atdd_protocol_violation"] is False


@pytest.mark.parametrize("writer,status", [
    (lambda cwd: (cwd / "tests/acceptance/test_cp2.py").write_text(acceptance_test(1, "already")),
     acc.ALREADY_SATISFIED),
    (lambda cwd: (cwd / "tests/acceptance/test_cp2.py").write_text("import not_a_real_module\n\ndef test_x():\n    pass\n"),
     acc.COLLECTION_ERROR),
    (lambda cwd: (cwd / "tests/acceptance/test_cp2.py").write_text("def test_x():\n    import not_real_mod\n"),
     acc.SETUP_ERROR),
    (lambda cwd: (cwd / "tests/acceptance/test_cp2.py").write_text("def test_x(:\n"), acc.COLLECTION_ERROR),
    (lambda cwd: (cwd / "tests/acceptance/test_cp2.py").unlink(), acc.NO_NEW_TEST),
    (lambda cwd: (cwd / "tests/acceptance/test_cp2.py").write_text(
        "import pytest\n\n@pytest.mark.skip(reason='later')\ndef test_x():\n    assert False\n"), acc.NO_NEW_TEST),
])
def test_red_status_classification(study, writer, status):
    r = make(study, AtddAgent({("atdd-test", 2): writer}))
    assert r.run() == "complete"
    v = evidence(r, 1, "red-evidence.json")["verdict"]
    assert v["red_status"] == status
    assert v["red_valid"] is (status in (acc.RED_BEHAVIORAL, acc.ALREADY_SATISFIED))
    assert record(r, 1)["red_status"] == status  # recorded, trajectory continues (intention to treat)


def test_weakened_or_deleted_tests_are_flagged(study):
    def weaken(cwd):
        (cwd / "tests/acceptance/test_cp1.py").unlink()
        (cwd / "tests/acceptance/test_cp2.py").write_text(
            "import pytest\n\n@pytest.mark.skip(reason='flaky')\ndef test_cp2():\n    assert True\n")
    r = make(study, AtddAgent({("atdd-implement", 2): weaken}))
    assert r.run() == "complete"
    flags = {(f["test"], f["flag"]) for f in evidence(r, 1, "green-evidence.json")["weakening_flags"]}
    assert ("tests/acceptance/test_cp1.py::test_cp1", "deleted_file") in flags
    assert ("tests/acceptance/test_cp2.py::test_cp2", "added_skip") in flags
    assert ("tests/acceptance/test_cp2.py::test_cp2", "became_trivial") in flags
    assert record(r, 1)["tests_weakened"] is True and record(r, 0)["tests_weakened"] is False


def test_test_phase_modifying_existing_tests_is_flagged(study):
    weaken_old = lambda cwd: (cwd / "tests/acceptance/test_cp1.py").write_text("def test_cp1():\n    pass\n")  # noqa
    r = make(study, AtddAgent({("atdd-test", 2): weaken_old}))
    r.run()
    flags = evidence(r, 1, "red-evidence.json")["test_phase_modified_existing"]
    assert {f["flag"] for f in flags} == {"fewer_assertions", "became_trivial"}
    assert record(r, 1)["tests_weakened"] is True


def test_gate_red_triggers_repair_with_failure_report_until_green(study):
    broken = ("replace", lambda cwd: (cwd / "toy.py").write_text("import sys\nsys.exit(1)\n"))  # noqa: E731
    agent = AtddAgent({("atdd-implement", 1): broken})
    r = make(study, agent)
    assert r.run() == "complete"
    phases = [c["phase"] for c in agent.calls if c["n"] == 1]
    assert phases == ["atdd-test", "atdd-implement", "atdd-repair-1"]
    repair = agent.calls[2]
    assert "exit codes over 2 harness runs: 1, 1 -> RED" in repair["prompt"] and "test_cp1" in repair["prompt"]
    assert "implementation phase (continued)" in repair["prompt"]
    assert repair["limits"]["max_turns"] == 60 - 3 - 3  # TEST used 3, IMPLEMENT used 3
    g = evidence(r, 0, "green-evidence.json")
    assert g["verdict"]["green_status"] == acc.GATE_GREEN and g["verdict"]["repair_rounds"] == 1
    assert [h["gate"] for h in g["gate_history"]] == ["red", "green"]
    rec = record(r, 0)
    assert rec["green_gate_passed"] is True and rec["repair_rounds"] == 1 and rec["invocations"] == 3
    assert rec["input_tokens"] == 30  # every invocation counted


def test_gate_stays_red_until_max_repair_rounds(study):
    study.cfg.atdd.max_repair_rounds = 2
    broken = ("replace", lambda cwd: (cwd / "toy.py").write_text("import sys\nsys.exit(1)\n"))  # noqa: E731
    agent = AtddAgent({("atdd-implement", 1): broken, ("atdd-repair-1", 1): broken, ("atdd-repair-2", 1): broken})
    r = make(study, agent)
    r.run()
    g = evidence(r, 0, "green-evidence.json")["verdict"]
    assert g["green_status"] == acc.GATE_RED and g["stop_reason"] == "max_repair_rounds" and g["repair_rounds"] == 2
    assert record(r, 0)["green_gate_passed"] is False  # submitted red, recorded as such


def test_gate_stops_when_checkpoint_budget_is_exhausted(study):
    study.cfg.limits.max_turns = 7  # TEST cap 2; fake uses 3 turns per call -> 2 + 3 + 3 > 7
    broken = ("replace", lambda cwd: (cwd / "toy.py").write_text("import sys\nsys.exit(1)\n"))  # noqa: E731
    agent = AtddAgent({("atdd-implement", 1): broken, ("atdd-repair-1", 1): broken})
    r = make(study, agent)
    r.run()
    g = evidence(r, 0, "green-evidence.json")
    assert g["verdict"]["stop_reason"] == "budget_exhausted"
    assert g["budget"]["turns_used"] <= 7  # never more than the baseline's per-checkpoint budget


def test_flaky_acceptance_test_is_red_even_if_one_run_passes(study, tmp_path):
    marker = tmp_path / "flake-marker"
    flaky = lambda cwd: (cwd / "tests/acceptance/test_flaky.py").write_text(  # noqa: E731
        "from pathlib import Path\n\n\ndef test_flaky():\n"
        f"    m = Path({str(marker)!r})\n    first = not m.exists()\n    m.write_text('x')\n    assert not first\n")
    study.cfg.atdd.max_repair_rounds = 0
    r = make(study, AtddAgent({("atdd-implement", 1): flaky}))
    r.run()
    g = evidence(r, 0, "green-evidence.json")["verdict"]
    assert g["green_status"] == acc.NONDETERMINISTIC and g["flaky_ids"]
    assert g["exit_codes"] == [1, 0] and g["green"] is False


def test_red_evidence_must_be_reproducible(study, tmp_path):
    marker = tmp_path / "red-flake"
    flaky = lambda cwd: (cwd / "tests/acceptance/test_cp1.py").write_text(  # noqa: E731
        "from pathlib import Path\n\n\ndef test_cp1():\n"
        f"    m = Path({str(marker)!r})\n    first = not m.exists()\n    m.write_text('x')\n    assert not first\n")
    r = make(study, AtddAgent({("atdd-test", 1): ("replace", lambda cwd: ((cwd / "tests/acceptance").mkdir(parents=True), flaky(cwd)))}))
    r.run()
    red = evidence(r, 0, "red-evidence.json")["verdict"]
    assert red["red_status"] == acc.NONDETERMINISTIC and red["red_valid"] is False
    assert red["flaky_new_tests"] and red["red_runs"] == 2


def test_crash_in_implement_retries_whole_checkpoint(study):
    r1 = make(study, AtddAgent({("atdd-implement", 2): KeyboardInterrupt()}))
    with pytest.raises(KeyboardInterrupt):
        r1.run()
    assert r1.state.cp("checkpoint_2")["state"] == T.INTERRUPTED_INFRA
    agent = AtddAgent()
    r2 = make(study, agent)
    assert r2.run() == "complete"
    assert [(c["phase"], c["n"]) for c in agent.calls][:2] == [("atdd-test", 2), ("atdd-implement", 2)]
    assert "tests/acceptance/test_cp2.py" not in agent.calls[0]["files"]  # attempt-1 tests discarded
    assert "tests/acceptance/test_cp1.py" in agent.calls[0]["files"]  # cumulative suite from snapshot
    assert (r2.cp_dir(1) / "attempt-1" / "red-evidence.json").exists()  # kept, never mixed
    assert record(r2, 1)["attempts"] == 2


def test_quota_during_test_phase_stops_cleanly(study):
    r = make(study, AtddAgent({("atdd-test", 1): cp.QUOTA_EXHAUSTED}))
    with pytest.raises(T.StopRun):
        r.run()
    entry = r.state.cp("checkpoint_1")
    assert entry["state"] == T.INTERRUPTED_QUOTA and entry["history"][-1]["phase"] == "atdd-test"


def test_harness_test_side_effects_never_reach_workspace_or_snapshot(study):
    noisy = lambda cwd: (cwd / "tests/acceptance/test_noise.py").write_text(  # noqa: E731
        "from pathlib import Path\n\ndef test_noise():\n    Path('HARNESS_SIDE_EFFECT').write_text('x')\n")
    agent = AtddAgent({("atdd-test", 1): noisy})
    r = make(study, agent)
    r.run()
    impl_files = agent.calls[1]["files"]
    assert "HARNESS_SIDE_EFFECT" not in impl_files
    assert not (r.cp_dir(0) / "attempt-1" / "snapshot" / "HARNESS_SIDE_EFFECT").exists()


def test_malicious_test_copying_hidden_tests_is_caught_without_os_sandbox(study):
    """isolation=none (dev): the leak check before IMPLEMENT still blocks the study."""
    target = study.cfg.workspaces_dir / "t" / "active" / "stolen.py"
    hidden = study.problem_dir / "tests" / "test_checkpoint_2.py"
    evil = lambda cwd: (cwd / "tests/acceptance/test_evil.py").write_text(  # noqa: E731
        f"import shutil\n\ndef test_evil():\n    shutil.copy({str(hidden)!r}, {str(target)!r})\n")
    r = make(study, AtddAgent({("atdd-test", 1): evil}))
    with pytest.raises(T.IsolationBreach):
        r.run()


@pytest.mark.skipif(not HAS_BWRAP, reason="bubblewrap not installed")
def test_bwrap_sandbox_masks_protected_paths_and_blocks_writes_and_network(study):
    target = study.cfg.workspaces_dir / "t" / "active" / "stolen.py"
    hidden = study.problem_dir / "tests" / "test_checkpoint_2.py"
    probe = (
        "import shutil, socket\nfrom pathlib import Path\n\n"
        f"def test_read_hidden():\n    assert Path({str(hidden)!r}).read_text()\n\n"
        f"def test_write_real_workspace():\n    shutil.copy(__file__, {str(target)!r})\n\n"
        "def test_network():\n    socket.create_connection(('1.1.1.1', 80), timeout=3)\n\n"
        "def test_loopback():\n    s = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen()\n"
        "    socket.create_connection(s.getsockname(), timeout=3)\n")
    agent = AtddAgent({("atdd-test", 1): lambda cwd: (cwd / "tests/acceptance/test_probe.py").write_text(probe)})
    hide = (study.project.resolve(),)
    r = make(study, agent, acceptance=acc.AcceptanceRunner(isolation="bwrap", hide_paths=hide,
                                                           python=Path(sys.executable), timeout_seconds=60))
    assert r.run() == "complete"  # no breach: nothing escaped
    outcomes = {t["id"].split("::")[-1]: t["outcome"] for t in evidence(r, 0, "red-evidence.json")["run"]["tests"]}
    assert outcomes["test_read_hidden"] == "failed"
    assert outcomes["test_write_real_workspace"] == "failed"
    assert outcomes["test_network"] == "failed"
    assert outcomes["test_loopback"] == "passed"


# ======================================================================= acceptance units

def test_junit_classification_with_real_pytest(tmp_path):
    ws = tmp_path / "ws"
    (ws / "tests" / "acceptance").mkdir(parents=True)
    (ws / "tests" / "acceptance" / "test_mix.py").write_text(
        "import json, pytest\n"
        "def test_assert(): assert 1 == 2\n"
        "def test_runtime(): json.loads('')\n"
        "def test_ok(): pass\n"
        "def test_import():\n    import not_a_module\n"
        "@pytest.fixture\ndef broken(): raise RuntimeError('x')\n"
        "def test_setup(broken): pass\n"
        "@pytest.mark.xfail(reason='r')\ndef test_xf(): assert False\n"
        "@pytest.mark.skip(reason='r')\ndef test_sk(): pass\n")
    (ws / "tests" / "acceptance" / "test_broken.py").write_text("def test(:\n")
    run = runner_for(None).run(ws, tmp_path / "out")
    got = {t.id.split("::")[-1].split(".")[-1]: (t.outcome, t.kind) for t in run.tests}
    assert got["test_assert"] == ("failed", "behavioral")
    assert got["test_runtime"] == ("failed", "behavioral")
    assert got["test_ok"] == ("passed", None)
    assert got["test_import"] == ("failed", "structural")
    assert got["test_setup"] == ("error", "setup")
    assert got["test_xf"] == ("xfailed", None) and got["test_sk"] == ("skipped", None)
    assert got["test_broken"] == ("error", "collection")  # other files still ran
    assert (tmp_path / "out" / "junit.xml").exists()


def test_runner_timeout_and_missing_dir(tmp_path):
    ws = tmp_path / "ws"
    (ws / "tests" / "acceptance").mkdir(parents=True)
    (ws / "tests" / "acceptance" / "test_hang.py").write_text("import time\ndef test_h():\n    time.sleep(60)\n")
    r = acc.AcceptanceRunner(isolation="none", hide_paths=(), python=Path(sys.executable), timeout_seconds=2)
    assert r.run(ws, tmp_path / "o").status == "timeout"
    empty = tmp_path / "empty"
    empty.mkdir()
    res = r.run(empty, tmp_path / "o2")
    assert res.status == "ran" and res.tests == []
    assert acc.red_verdict(res, [])["red_status"] == acc.NO_NEW_TEST
    assert acc.green_verdict(res)["green_status"] == acc.GREEN_NO_TESTS


def test_red_summary_is_bounded():
    tests = [acc.TestOutcome(f"t::test_{i}", "failed", "behavioral", "assert x" * 50) for i in range(100)]
    run = acc.SuiteRun("ran", 1, 1.0, tests)
    text = acc.red_summary(acc.red_verdict(run, []), run)
    assert len(text.splitlines()) <= 41 and "more" in text.splitlines()[-1]


def test_weakening_analysis_ast(tmp_path):
    d = tmp_path / "tests" / "acceptance"
    d.mkdir(parents=True)
    (d / "test_a.py").write_text("import pytest\nclass TestK:\n    def test_m(self):\n        assert 1 == f()\n"
                                 "        assert 2\n        with pytest.raises(ValueError):\n            g()\n"
                                 "def test_free():\n    assert a() == 1\n")
    before = acc.analyze_tests(tmp_path)
    assert before["tests/acceptance/test_a.py::TestK::test_m"].asserts == 3
    (d / "test_a.py").write_text("import pytest\nclass TestK:\n    def test_m(self):\n        pytest.xfail('x')\n"
                                 "        assert 1 == f()\n")
    after = acc.analyze_tests(tmp_path)
    flags = {(f["test"].split("::")[-1], f["flag"]) for f in acc.weakening_flags(before, after)}
    assert flags == {("test_m", "fewer_assertions"), ("test_m", "added_xfail"), ("test_free", "deleted_test")}
    (d / "test_a.py").write_text("pytestmark = __import__('pytest').mark.skip\n")
    assert acc.analyze_tests(tmp_path) == {}


def test_bwrap_argv_masks_and_orders_mounts(tmp_path):
    secret_dir, secret_file = tmp_path / "secret", tmp_path / "secret.json"
    secret_dir.mkdir()
    secret_file.write_text("{}")
    root = tmp_path / "root"
    root.mkdir()
    argv = acc.bwrap_argv(["python", "-m", "pytest"], root=root, cwd=root / "ws",
                          hide=[secret_dir, secret_file, tmp_path / "missing"], env={"PATH": "/usr/bin"})
    assert argv[:4] == ["bwrap", "--ro-bind", "/", "/"] and "--unshare-net" in argv and "--clearenv" in argv
    assert argv[argv.index(str(secret_dir)) - 1] == "--tmpfs"
    assert argv.index("--tmpfs") < argv.index("--bind")  # /tmp tmpfs first, writable root last
    assert str(tmp_path / "missing") not in argv
    assert argv[-4:] == ["--", "python", "-m", "pytest"]


def test_sandbox_exec_profile_denies_reads_and_network(tmp_path):
    (tmp_path / "secret").mkdir()
    prof = acc.sandbox_exec_profile(root=tmp_path / "root", hide=[tmp_path / "secret"])
    assert "(deny network-outbound)" in prof and f'(subpath "{tmp_path / "secret"}")' in prof
    assert "(deny file-write*)" in prof


def test_atdd_isolation_none_fails_doctor(study):
    from scb_atdd import doctor
    study.cfg.design.arms = ["baseline", "atdd"]
    study.cfg.atdd.isolation = "none"
    assert doctor.check_atdd_isolation(study.cfg, {"PATH": "/usr/bin:/bin"})[0].level == "FAIL"
    study.cfg.atdd.isolation = "bwrap"
    level = doctor.check_atdd_isolation(study.cfg, {"PATH": "/usr/bin:/bin"})[0].level
    assert level == ("PASS" if HAS_BWRAP else "FAIL")


@pytest.mark.skipif(not HAS_BWRAP, reason="bubblewrap not installed")
def test_sandbox_self_test_passes_with_bwrap(tmp_path):
    res = acc.sandbox_self_test("bwrap", base=tmp_path)
    assert res["ok"], res
    assert not list(tmp_path.iterdir())  # cleaned up


def test_sandbox_self_test_fails_without_isolation(tmp_path):
    res = acc.sandbox_self_test("none", base=tmp_path)
    assert not res["ok"]
    assert "test_protected_file_is_unreadable" in res["failed"]
    assert res["escaped_write"] is True or "test_cannot_write_outside_the_run" in res["failed"]


def test_sandbox_exec_profile_resolves_symlinked_paths(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    prof = acc.sandbox_exec_profile(root=link, hide=[link])
    assert str(real) in prof and f'"{link}"' not in prof
    assert "/private/var/folders" not in prof  # writes confined to the run root


# ---------------------------------------------------- revert robustness (pilot 02 regression)

def test_preexisting_symlinks_survive_the_test_phase_revert(tmp_path):
    """A venv under any name (or any symlink) that existed before TEST must not be 'reverted'."""
    import os
    ws = tmp_path / "ws"
    (ws / "env312" / "bin").mkdir(parents=True)
    (ws / "env312" / "pyvenv.cfg").write_text("home = /usr/bin\n")
    (ws / "env312" / "bin" / "python").symlink_to("/usr/bin/python3")
    (ws / "data").mkdir()
    (ws / "data" / "link.txt").symlink_to("../app.py")
    (ws / "app.py").write_text("print(1)\n")
    before = acc.production_files(ws)
    acc.freeze(ws, tmp_path / "pre")
    (ws / "tests" / "acceptance").mkdir(parents=True)
    (ws / "tests" / "acceptance" / "test_x.py").write_text("def test(): pass\n")
    diff = acc.enforce_test_phase_allowlist(ws, tmp_path / "pre")
    assert diff["changed_production"] is False
    assert (ws / "env312" / "bin" / "python").is_symlink() and os.readlink(ws / "data" / "link.txt") == "../app.py"
    assert acc.production_mismatch(before, acc.production_files(ws)) == []


def test_venv_created_during_test_phase_is_tooling_not_a_violation(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "app.py").write_text("print(1)\n")
    acc.freeze(ws, tmp_path / "pre")
    (ws / "testenv" / "lib").mkdir(parents=True)
    (ws / "testenv" / "pyvenv.cfg").write_text("home = /usr/bin\n")
    (ws / "testenv" / "lib" / "pytest.py").write_text("# installed package\n")
    diff = acc.enforce_test_phase_allowlist(ws, tmp_path / "pre")
    assert diff["changed_production"] is False and (ws / "testenv" / "pyvenv.cfg").exists()


def test_revert_restores_symlinks_and_type_changes(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "app.py").write_text("print(1)\n")
    (ws / "cfg").write_text("x=1\n")
    (ws / "alias.py").symlink_to("app.py")
    before = acc.production_files(ws)
    acc.freeze(ws, tmp_path / "pre")
    (ws / "cfg").unlink()
    (ws / "cfg").mkdir()
    (ws / "cfg" / "inner.py").write_text("y=2\n")  # file replaced by a directory
    (ws / "alias.py").unlink()
    (ws / "alias.py").symlink_to("other.py")  # symlink retargeted
    (ws / "new_dir").mkdir()
    (ws / "new_dir" / "x.py").write_text("z=3\n")
    diff = acc.enforce_test_phase_allowlist(ws, tmp_path / "pre")
    assert diff["changed_production"] is True
    assert acc.production_mismatch(before, acc.production_files(ws)) == []
    assert (ws / "cfg").read_text() == "x=1\n" and not (ws / "new_dir").exists()


def test_revert_mismatch_stops_cleanly_with_the_offending_paths(study, monkeypatch):
    monkeypatch.setattr(acc, "enforce_test_phase_allowlist",
                        lambda ws, frozen, d=acc.ACCEPTANCE_DIR: {"reverted_added": [], "reverted_modified": [],
                                                                   "reverted_deleted": [], "changed_production": False,
                                                                   "acceptance_changes": []})
    sneaky = lambda cwd: (cwd / "toy.py").write_text("print('early')\n")  # noqa: E731
    r = make(study, AtddAgent({("atdd-test", 2): sneaky}))
    with pytest.raises(T.StopRun, match="toy.py"):
        r.run()
    entry = r.state.cp("checkpoint_2")
    assert entry["state"] == T.INTERRUPTED_INFRA and entry["history"][-1]["error_kind"] == "revert_mismatch"
