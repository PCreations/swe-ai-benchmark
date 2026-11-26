"""P4: production-only metrics, problem-paired statistics, report. No model call."""

import json
import shutil
import sys
from pathlib import Path

import pytest

from scb_atdd import metrics as M
from scb_atdd import report as R
from scb_atdd import statistics as S
from scb_atdd import study as st
from test_atdd import AtddAgent, make as make_atdd
from test_trajectory import FakeAgent, FakeEvaluator, make_runner, study  # noqa: F401  (fixture)


# ======================================================================= test stripping

@pytest.mark.parametrize("rel,is_test", [
    ("tests/acceptance/test_a.py", True), ("tests/acceptance/data/x.json", True), ("test/helper.py", True),
    ("pkg/tests/util.py", True), ("test_main.py", True), ("pkg/io_test.py", True), ("conftest.py", True),
    ("main.py", False), ("pkg/testing_utils.py", False), ("contest.py", False), ("tests.py", False),
    ("pkg/latest/x.py", False),
])
def test_test_path_rule(rel, is_test):
    assert M.is_test_path(rel) is is_test


FAKE_SCB = (
    "import json, sys\nfrom pathlib import Path\n"
    "root = Path(sys.argv[-1])\nfiles = [p for p in root.rglob('*.py')]\n"
    "loc = sum(len(p.read_text().splitlines()) for p in files)\n"
    "print(json.dumps({'erosion': loc / 100, 'verbosity': len(files) / 10, 'total_loc': loc,"
    " 'files_scanned': len(files)}))\n")


@pytest.fixture
def fake_scb(tmp_path):
    script = tmp_path / "fake_scb.py"
    script.write_text(FAKE_SCB)
    return [sys.executable, str(script)]


def test_metrics_unchanged_when_only_tests_are_added(tmp_path, fake_scb):
    """Plan §12 item 14."""
    snap = tmp_path / "snap"
    (snap / "pkg").mkdir(parents=True)
    (snap / "main.py").write_text("x = 1\ny = 2\n")
    (snap / "pkg" / "core.py").write_text("def f():\n    return 1\n")
    a = M.compute_quality(snap, tmp_path / "qa.json", command=fake_scb)
    (snap / "tests" / "acceptance").mkdir(parents=True)
    (snap / "tests" / "acceptance" / "test_big.py").write_text("def test():\n    assert True\n" * 50)
    (snap / "test_spontaneous.py").write_text("def test():\n    pass\n" * 20)
    (snap / "conftest.py").write_text("import pytest\n")
    b = M.compute_quality(snap, tmp_path / "qb.json", command=fake_scb)
    assert a["metrics"] == b["metrics"] and a["metrics"]["files_scanned"] == 2
    assert sorted(b["removed_test_files"]) == ["conftest.py", "test_spontaneous.py", "tests/acceptance/test_big.py"]


def test_quality_is_cached_and_errors_are_not(tmp_path, fake_scb):
    snap = tmp_path / "snap"
    snap.mkdir()
    (snap / "m.py").write_text("x = 1\n")
    bad = M.compute_quality(snap, tmp_path / "q.json", command=[sys.executable, "-c", "import sys; sys.exit(3)"])
    assert bad["status"] == "error" and not (tmp_path / "q.json").exists()
    M.compute_quality(snap, tmp_path / "q.json", command=fake_scb)
    (snap / "m2.py").write_text("y = 2\n")
    assert M.compute_quality(snap, tmp_path / "q.json", command=fake_scb)["metrics"]["files_scanned"] == 1  # cached


# ======================================================================= statistics (hand-verified)

def row(problem, arm, rep, cp, strict, **kw):
    return {"problem_id": problem, "arm": arm, "repetition_id": rep, "checkpoint_index": cp,
            "official_strict_pass": strict, "official_isolated_pass": strict, "official_core_pass": True,
            "regression_failures": 0 if strict else 1, "estimated_api_equivalent_usd": kw.pop("usd", 1.0) * cp,
            **kw}


def test_itt_counts_unreached_checkpoints_as_failures():
    rows = [row("p", "baseline", 1, 1, True), row("p", "baseline", 1, 2, True)]  # 2 of 4 planned evaluated
    t = S.trajectory_outcomes(rows, {("p", "baseline", 1): 4}, {("p", "baseline", 1): "censored"})[0]
    assert t["strict_rate_itt"] == 0.5 and t["strict_rate_evaluated"] == 1.0
    assert t["censored_or_unreached"] == 2 and t["all_strict"] is False and t["status"] == "censored"
    assert t["cost_slope_per_checkpoint"] == pytest.approx(1.0)  # cost = 1*cp


def test_paired_deltas_and_bootstrap_by_problem():
    # Problem p1: A reps rates 2/4, 1/4 -> 0.375 ; B reps 3/4, 3/4 -> 0.75 ; delta 0.375
    # Problem p2: A 4/4 -> 1.0 ; B 2/4 -> 0.5 ; delta -0.5
    # Problem p3: only A -> excluded (missing arm), reported
    def traj(p, arm, rep, passes):
        return [row(p, arm, rep, i + 1, i < passes) for i in range(4)]
    rows = (traj("p1", "baseline", 1, 2) + traj("p1", "baseline", 2, 1) + traj("p1", "atdd", 1, 3)
            + traj("p1", "atdd", 2, 3) + traj("p2", "baseline", 1, 4) + traj("p2", "atdd", 1, 2)
            + traj("p3", "baseline", 1, 4))
    planned = {(r["problem_id"], r["arm"], r["repetition_id"]): 4 for r in rows}
    trajs = S.trajectory_outcomes(rows, planned)
    c = S.paired_comparison(trajs, S.PRIMARY, n_boot=2000, seed=1)
    assert c["per_problem_delta"] == {"p1": pytest.approx(0.375), "p2": pytest.approx(-0.5), "p3": None}
    assert c["delta_global"] == pytest.approx((0.375 - 0.5) / 2)
    assert c["problems_with_both_arms"] == 2 and c["problems_missing_an_arm"] == 1
    lo, hi = c["ci95_problem_bootstrap"]
    assert -0.5 <= lo <= c["delta_global"] <= hi <= 0.375  # bootstrap means lie within the cluster range
    assert S.paired_comparison(trajs, S.PRIMARY, n_boot=2000, seed=1) == c  # deterministic


def test_single_problem_gives_no_fake_interval():
    rows = [row("p", "baseline", 1, 1, True), row("p", "atdd", 1, 1, False)]
    trajs = S.trajectory_outcomes(rows, {("p", "baseline", 1): 1, ("p", "atdd", 1): 1})
    c = S.paired_comparison(trajs, S.PRIMARY)
    assert c["delta_global"] == -1.0 and c["ci95_problem_bootstrap"] is None


def test_none_never_becomes_zero():
    rows = [row("p", "baseline", 1, 1, True)]
    rows[0]["estimated_api_equivalent_usd"] = None
    t = S.trajectory_outcomes(rows, {("p", "baseline", 1): 1})[0]
    assert t["estimated_api_equivalent_usd"] is None and t["mean_erosion"] is None


def test_ols_slope():
    assert S.ols_slope([1, 2, 3], [2, 4, 6]) == pytest.approx(2)
    assert S.ols_slope([1], [1]) is None and S.ols_slope([1, 1], [1, 2]) is None


# ======================================================================= end-to-end report

def test_report_from_frozen_artifacts_both_arms(study, fake_scb, monkeypatch):
    study.cfg.design.arms = ["baseline", "atdd"]
    make_runner(study, FakeAgent(), FakeEvaluator()).run()
    make_atdd(study, AtddAgent()).run()
    # report must never touch an agent
    monkeypatch.setattr(st, "run_study", lambda *a, **k: pytest.fail("report must not run agents"))
    out = R.write_report(study.cfg, with_quality=False, n_boot=500)
    rows = [json.loads(x) for x in (out / "results.jsonl").read_text().splitlines()]
    assert len(rows) == 6 and {r["arm"] for r in rows} == {"baseline", "atdd"}
    stats = json.loads((out / "stats.json").read_text())
    assert stats["stats"]["primary"]["delta_global"] == 0.0  # both arms strict-pass everything
    md = (out / "report.md").read_text()
    assert "Primary result" in md and "not estimable" in md and "NOT study data" not in md
    assert (out / "strict_by_checkpoint.svg").read_text().startswith("<svg")
    assert "official_strict_pass" in (out / "results.csv").read_text().splitlines()[0]
    # idempotent: same inputs, same report
    before = (out / "report.md").read_text()
    assert (R.write_report(study.cfg, with_quality=False, n_boot=500) / "report.md").read_text() == before


def test_report_quality_pass_strips_acceptance_tests(study, fake_scb):
    make_atdd(study, AtddAgent()).run()
    assert R.quality_pass(study.cfg, command=fake_scb) == 3
    rows, _, _ = R.collect(study.cfg)
    assert all(r["files_scanned"] == 1 for r in rows)  # toy.py only; tests/acceptance removed
    assert [r["quality_removed_test_files"] for r in rows] == [1, 2, 3]
    assert R.quality_pass(study.cfg, command=fake_scb) == 0  # cached


def test_report_flags_waived_runs(study):
    study.cfg.waivers.allow_nested_claude_session = True
    study.cfg.waivers.reason = "smoke"
    import scb_atdd.study as stmod
    stmod.atomic_manifest(study.cfg)
    out = R.write_report(study.cfg, with_quality=False, n_boot=10)
    assert "NOT study data" in (out / "report.md").read_text()


def test_calibration_and_strict_vs_reference(study, monkeypatch):
    """Reference-unpassable tests must not count against agents in the reference-relative outcome."""
    from test_trajectory import FakeEvaluator as FE
    (study.problem_dir / "solutions" / "checkpoint_2").mkdir(parents=True, exist_ok=True)
    (study.problem_dir / "solutions" / "checkpoint_3").mkdir(parents=True, exist_ok=True)

    class RefEval(FE):  # reference fails nothing at cp1, one test at cp2; agents' evaluator below
        def evaluate(self, snapshot, problem, checkpoint, out_dir):
            res = super().evaluate(snapshot, problem, checkpoint, out_dir)
            data = {"tests": {f"{checkpoint}-Core": {"failed": ["t_unpassable"] if checkpoint == "checkpoint_2" else []}},
                    "pass_counts": {"Core": 1}, "total_counts": {"Core": 1}}
            (out_dir / "evaluation.json").write_text(json.dumps(data))
            return res

    class AgentEval(FE):  # agents fail the unpassable test at cp2, and a real test at cp3
        def evaluate(self, snapshot, problem, checkpoint, out_dir):
            res = super().evaluate(snapshot, problem, checkpoint, out_dir)
            failed = {"checkpoint_2": ["t_unpassable"], "checkpoint_3": ["t_real"]}.get(checkpoint, [])
            (out_dir / "evaluation.json").write_text(json.dumps({"tests": {f"{checkpoint}-Core": {"failed": failed}}}))
            res.official_strict_pass = not failed
            return res

    make_runner(study, FakeAgent(), AgentEval()).run()
    out = st.calibrate(study.cfg, RefEval())
    summary = json.loads((out / "summary.json").read_text())
    assert summary["toy/checkpoint_2"]["reference_failing"] == 1
    assert st.calibrate(study.cfg, RefEval()) == out  # idempotent
    rows, planned, status = R.collect(study.cfg)
    assert [r["strict_vs_reference"] for r in rows] == [True, True, False]
    assert [r["reference_passes_all"] for r in rows] == [True, False, True]
    t = S.trajectory_outcomes(rows, planned, status)[0]
    assert t["strict_rate_itt"] == pytest.approx(1 / 3) and t["strict_vs_reference_itt"] == pytest.approx(2 / 3)


def test_calibrate_reports_progress_and_skips_done(study):
    from test_trajectory import FakeEvaluator as FE
    lines = []
    st.calibrate(study.cfg, FE(), progress=lines.append)
    assert lines[0].startswith("[1/3] toy/checkpoint_1: evaluating") and "deterministic=True" in lines[1]
    lines.clear()
    st.calibrate(study.cfg, FE(), progress=lines.append)
    assert lines[0] == "[1/3] toy/checkpoint_1: already calibrated"


def test_metrics_ignore_virtualenvs_of_any_name(tmp_path, fake_scb):
    snap = tmp_path / "snap"
    (snap / "env312" / "lib" / "python3.12" / "site-packages" / "big").mkdir(parents=True)
    (snap / "env312" / "pyvenv.cfg").write_text("home = /usr/bin\n")
    (snap / "env312" / "lib" / "python3.12" / "site-packages" / "big" / "mod.py").write_text("x = 1\n" * 500)
    (snap / "main.py").write_text("x = 1\n")
    q = M.compute_quality(snap, tmp_path / "q.json", command=fake_scb)
    assert q["metrics"]["files_scanned"] == 1 and q["metrics"]["total_loc"] == 1


def test_report_adds_long_horizon_outcomes_for_typed_tickets(study, fake_scb):
    study.cfg.design.arms = ["baseline", "atdd"]
    make_runner(study, FakeAgent(), FakeEvaluator()).run()
    make_atdd(study, AtddAgent()).run()
    out = R.write_report(study.cfg, with_quality=False, n_boot=200)
    assert "long_horizon" not in json.loads((out / "stats.json").read_text())["stats"]  # upstream problems: no tickets
    assert not (out / "tickets.csv").exists()
    for rec in R.study_dir(study.cfg).glob("*/*/rep-*/checkpoint-*/checkpoint-record.json"):
        row = json.loads(rec.read_text())
        k = row["checkpoint_index"]
        row["ticket_type"], row["ticket_id"] = ("CR" if k == 2 else "F"), f"R{k}"
        row["estimated_api_equivalent_usd"] = 1.0 if row["arm"] == "baseline" else 4.0 / k
        if row["arm"] == "atdd":
            row["test_phase_estimated_api_equivalent_usd"] = 1.0 / k
        rec.write_text(json.dumps(row))
    out = R.write_report(study.cfg, with_quality=False, n_boot=200)
    lh = json.loads((out / "stats.json").read_text())["stats"]["long_horizon"]
    assert lh["tickets_matched"] == 3 and lh["h1_ratio_change_per_ticket"]["estimate"] < 0
    assert lh["h1_ratio_change_per_ticket"]["ci95_problem_bootstrap"] is None  # one problem
    assert lh["decision"].startswith("not decidable")
    header = (out / "tickets.csv").read_text().splitlines()[0]
    assert "reference_churn" in header and "ratio_outside_test" in header
    assert "## Long-horizon outcomes" in (out / "report.md").read_text()
