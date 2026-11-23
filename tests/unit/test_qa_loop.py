"""Protocol 0.4.0: the hidden tests act as QA, with fix rounds. Model-free (fake agent and evaluator)."""

import json
from pathlib import Path

import pytest

from scb_atdd import claude_print as cp
from scb_atdd import qa
from scb_atdd import statistics as S
from scb_atdd import study as st
from scb_atdd import trajectory as T
from scb_atdd.config import ConfigError, validate
from scb_atdd.experiments import TrajectoryKey
from scb_atdd.official_eval import normalize
from test_atdd import AtddAgent, make
from test_trajectory import FakeAgent, make_runner, study  # noqa: F401  (fixture)

MSG = "AssertionError: Output mismatch: Actual: [] Expected: ['x'] in /workspace/.evaluation_tests/test_checkpoint_1.py:42"


class QAEvaluator:
    """One hidden test per checkpoint ('test_feature_works'). It passes once the snapshot holds
    ``fixed_<checkpoint>`` (or always, for checkpoints not listed in ``needs_fix``)."""

    def __init__(self, needs_fix=("checkpoint_1",)):
        self.needs_fix = set(needs_fix)
        self.calls = []

    def evaluate(self, snapshot, problem, checkpoint, out_dir):
        n = int(checkpoint.split("_")[1])
        self.calls.append(checkpoint)
        tests, report, passed, total = {}, [], {"Core": 0, "Regression": 0}, {"Core": 0, "Regression": 0}
        for k in range(1, n + 1):
            cpk = f"checkpoint_{k}"
            kind = "Core" if k == n else "Regression"
            ok = cpk not in self.needs_fix or (snapshot / f"fixed_{cpk}").exists()
            tests[f"{cpk}-{kind}"] = {"passed" if ok else "failed": ["test_feature_works"]}
            total[kind] += 1
            passed[kind] += int(ok)
            report.append({"nodeid": f".evaluation_tests/test_{cpk}.py::test_feature_works",
                           "outcome": "passed" if ok else "failed",
                           "call": {} if ok else {"crash": {"message": MSG}}})
        data = {"pass_counts": passed, "total_counts": total, "infrastructure_failure": False, "tests": tests}
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "evaluation.json").write_text(json.dumps(data))
        (out_dir / "evaluation").mkdir(exist_ok=True)
        (out_dir / "evaluation" / "report.json").write_text(json.dumps({"tests": report}))
        res = normalize(data)
        res.evaluation_json_path = str(out_dir / "evaluation.json")
        return res


class FixingAgent(FakeAgent):
    """Baseline agent: a QA round fixes every checkpoint named in the report (unless ``stubborn``)."""

    def __init__(self, stubborn=False, script=None):
        super().__init__(script)
        self.stubborn = stubborn

    def run(self, prompt, cwd, artifacts_dir, identity, **limits):
        if identity.get("qa_round") and not self.stubborn and "feature works" in prompt:
            for line in prompt.splitlines():
                if line.startswith("- [this checkpoint") or line.startswith("- [checkpoint"):
                    cpname = identity["checkpoint"] if "this checkpoint" in line else \
                        "checkpoint_" + line.split("checkpoint ")[1].split(",")[0]
                    (cwd / f"fixed_{cpname}").write_text("fixed")
        return super().run(prompt, cwd, artifacts_dir, identity, **limits)


def enable(study, rounds=3):
    study.cfg.qa.enabled = True
    study.cfg.qa.max_rounds = rounds


def rec(r, i):
    return json.loads((r.cp_dir(i) / "checkpoint-record.json").read_text())


# ======================================================================= baseline arm

def test_rejected_checkpoint_gets_a_bug_report_and_a_fix_round(study):
    enable(study)
    agent, ev = FixingAgent(), QAEvaluator()
    r = make_runner(study, agent, ev)
    assert r.run() == "complete"
    phases = [(c["identity"]["checkpoint"], c["identity"].get("qa_round")) for c in agent.calls]
    assert phases == [("checkpoint_1", None), ("checkpoint_1", "1"), ("checkpoint_2", None), ("checkpoint_3", None)]
    qa_prompt = agent.calls[1]["prompt"]
    assert "QA rejected" in qa_prompt and "feature works" in qa_prompt and "Expected: ['x']" in qa_prompt
    assert ".evaluation_tests" not in qa_prompt and "/workspace" not in qa_prompt and ":42" not in qa_prompt
    assert "QA round 1 of at most 3" in qa_prompt
    assert "You already delivered this checkpoint" in qa_prompt  # QA workspace preamble
    first = rec(r, 0)
    assert first["qa_rounds"] == 1 and first["qa_accepted"] is True and first["qa_accepted_round"] == 1
    assert first["first_pass_strict"] is False and first["official_strict_pass"] is True
    assert first["first_pass_accepted"] is False
    assert len(first["cost_by_round_usd"]) == 2 and first["estimated_api_equivalent_usd"] == pytest.approx(0.02)
    assert first["final_artifacts_dir"] == "attempt-1/qa-1" and first["invocations"] == 2
    assert (r.cp_dir(0) / "attempt-1" / "qa-report.txt").exists()
    assert "fixed_checkpoint_1" in agent.calls[2]["files"]  # checkpoint 2 starts from the QA-fixed code
    assert rec(r, 1)["qa_rounds"] == 0 and rec(r, 1)["qa_accepted"] is True


def test_qa_stops_after_max_rounds_and_the_trajectory_goes_on(study):
    enable(study, rounds=2)
    agent = FixingAgent(stubborn=True)
    r = make_runner(study, agent, QAEvaluator())
    assert r.run() == "complete"
    first = rec(r, 0)
    assert first["qa_rounds"] == 2 and first["qa_accepted"] is False and first["qa_accepted_round"] is None
    assert len(first["cost_by_round_usd"]) == 3
    # the failure keeps coming back as a regression in later checkpoints, each with its own 2 rounds
    assert [rec(r, i)["qa_rounds"] for i in range(3)] == [2, 2, 2]
    assert len(agent.calls) == 9


def test_tests_the_reference_also_fails_do_not_block_qa(study):
    enable(study)
    cal = T.study_dir(study.cfg) / "calibration" / "toy"
    cal.mkdir(parents=True)
    (cal / "checkpoint_1.json").write_text(json.dumps({"reference_failing": ["checkpoint_1-Core:test_feature_works"]}))
    agent = FixingAgent(stubborn=True)
    r = make_runner(study, agent, QAEvaluator())
    r.run()
    assert rec(r, 0)["qa_rounds"] == 0 and rec(r, 0)["qa_accepted"] is True


def test_crash_in_a_qa_round_retries_only_that_round(study):
    enable(study)
    agent = FixingAgent(script={1: KeyboardInterrupt()})
    r = make_runner(study, agent, QAEvaluator())
    with pytest.raises(KeyboardInterrupt):
        r.run()
    entry = r.state.cp("checkpoint_1")
    assert entry["state"] == T.INTERRUPTED_INFRA and entry["qa_round"] == 1 and entry["attempt"] == 1
    agent2 = FixingAgent()
    r2 = make_runner(study, agent2, QAEvaluator())
    assert r2.run() == "complete"
    assert agent2.calls[0]["identity"].get("qa_round") == "1"  # the first delivery was not redone
    assert (r2.cp_dir(0) / "attempt-1" / "qa-1.interrupted-1").is_dir()
    assert rec(r2, 0)["qa_accepted"] is True and rec(r2, 0)["attempts"] == 1


def test_qa_disabled_keeps_protocol_03_behaviour(study):
    agent = FixingAgent()
    r = make_runner(study, agent, QAEvaluator())
    r.run()
    assert len(agent.calls) == 3
    assert rec(r, 0)["qa_enabled"] is False and rec(r, 0)["qa_rounds"] == 0 and rec(r, 0)["qa_accepted"] is None


def test_evaluation_only_pass_stops_at_a_qa_rejection(study, monkeypatch):
    enable(study)
    r = make_runner(study, FixingAgent(script={1: KeyboardInterrupt()}), QAEvaluator())
    with pytest.raises(KeyboardInterrupt):
        r.run()
    monkeypatch.setattr(st, "make_evaluator", lambda cfg: QAEvaluator())
    st.evaluate_pending(study.cfg)
    assert not (r.cp_dir(0) / "checkpoint-record.json").exists()  # still needs the agent's fix


# ======================================================================= ATDD arm

def test_atdd_qa_round_writes_a_reproducing_test_then_fixes(study):
    enable(study)
    key = TrajectoryKey("toy", "atdd", 1)

    def reproduce(cwd):
        (cwd / "tests" / "acceptance" / "test_qa_cp1.py").write_text(
            "from pathlib import Path\n\ndef test_qa_feature_works():\n    assert Path('fixed_checkpoint_1').exists()\n")

    agent = AtddAgent({("qa-1-atdd-test", 1): ("replace", reproduce),
                       ("qa-1-atdd-implement", 1): lambda cwd: (cwd / "fixed_checkpoint_1").write_text("x")})
    r = make(study, agent, evaluator=QAEvaluator(), key=key)
    assert r.run() == "complete"
    phases = [c["phase"] for c in agent.calls if c["n"] == 1]
    assert phases == ["atdd-test", "atdd-implement", "qa-1-atdd-test", "qa-1-atdd-implement"]
    qa_test_prompt = agent.calls[2]["prompt"]
    assert "QA feedback, test-first phase" in qa_test_prompt and "feature works" in qa_test_prompt
    red = json.loads((r.cp_dir(0) / "attempt-1" / "qa-1" / "red-evidence.json").read_text())
    assert red["verdict"]["red_status"] == "red_behavioral"
    assert red["verdict"]["new_test_ids"] == ["tests.acceptance.test_qa_cp1::test_qa_feature_works"]
    green = json.loads((r.cp_dir(0) / "attempt-1" / "qa-1" / "green-evidence.json").read_text())
    assert green["verdict"]["green"] is True
    first = rec(r, 0)
    assert first["qa_accepted"] is True and first["qa_rounds"] == 1 and first["invocations"] == 4
    assert first["red_status"] == "red_behavioral"  # first delivery's ATDD evidence is kept
    # the QA test stays in the suite: checkpoint 2's RED treats it as an existing test
    red2 = json.loads((r.cp_dir(1) / "attempt-1" / "red-evidence.json").read_text())
    assert "tests.acceptance.test_qa_cp1::test_qa_feature_works" not in red2["verdict"]["new_test_ids"]


# ======================================================================= report, stats, config

def test_bug_report_is_bounded_cleaned_and_ordered(tmp_path):
    ev = tmp_path / "official-eval"
    tests = {"checkpoint_1-Regression": {"failed": ["test_old_thing"]},
             "checkpoint_2-Functionality": {"failed": [f"test_case_{i}" for i in range(30)]},
             "checkpoint_2-Core": {"failed": ["test_main_flow[json]"], "passed": ["test_ok"]}}
    (ev / "evaluation").mkdir(parents=True)
    (ev / "evaluation.json").write_text(json.dumps({"tests": tests}))
    (ev / "evaluation" / "report.json").write_text(json.dumps({"tests": [
        {"nodeid": ".evaluation_tests/test_checkpoint_2.py::test_main_flow[json]",
         "call": {"crash": {"message": "AssertionError: " + "x" * 500 + " /workspace/.evaluation_tests/a.py:9"}}}]}))
    v = qa.verdict(ev / "evaluation.json", set())
    assert not v["accepted"] and v["required"] == 33 and v["passed"] == 1
    text = qa.report(ev, v, "checkpoint_2", max_failures=5, message_chars=80)
    lines = text.splitlines()
    assert "1 of 33 pass, 32 fail" in lines[0] and "first 5 listed" in lines[1]
    assert lines[2].startswith("- [this checkpoint, core] main flow [json]: AssertionError: xxx")
    assert len(lines) == 7 and "old thing" not in text  # regression ranked last, cut by the bound
    assert ".evaluation_tests" not in text and "/workspace" not in text
    assert all(len(line) < 150 for line in lines[2:])


def test_qa_metrics_and_preregistered_primary(study):
    rows = []
    for arm, costs, acc_ in (("baseline", [1.0, 2.0, 3.0], [True, False, True]),
                             ("atdd", [2.0, 2.0, 2.0], [True, True, True])):
        for i, (c, a) in enumerate(zip(costs, acc_), 1):
            rows.append({"problem_id": "p", "arm": arm, "repetition_id": 1, "checkpoint_index": i,
                         "estimated_api_equivalent_usd": c, "qa_enabled": True, "qa_accepted": a,
                         "qa_rounds": 0 if a else 3, "first_pass_strict": a, "total_turns": 10 * c})
    trajs = S.trajectory_outcomes(rows, {("p", "baseline", 1): 3, ("p", "atdd", 1): 3})
    a = next(t for t in trajs if t["arm"] == "baseline")
    assert a["cost_slope_per_checkpoint"] == pytest.approx(1.0) and a["qa_acceptance_rate_itt"] == pytest.approx(2 / 3)
    assert a["mean_qa_rounds"] == pytest.approx(1.0) and a["mean_cost_per_checkpoint"] == pytest.approx(2.0)
    res = S.analyze(trajs, primary="cost_slope_per_checkpoint", n_boot=50)
    assert res["primary"]["metric"] == "cost_slope_per_checkpoint"
    assert res["primary"]["delta_global"] == pytest.approx(-1.0)
    assert "strict_rate_itt" in res["secondary"] and "qa_acceptance_rate_itt" in res["secondary"]
    study.cfg.design.primary_outcome = "not_a_metric"
    with pytest.raises(ConfigError, match="primary_outcome"):
        validate(study.cfg)


def test_plan_counts_qa_rounds(study):
    base = st.plan(study.cfg)["max_calls_with_repairs"]
    enable(study, rounds=3)
    assert st.plan(study.cfg)["max_calls_with_repairs"] == 4 * base


def test_qa_rounds_are_frozen_in_the_study_invariants(study):
    before = st.invariants(study.cfg)["config_sha256"]
    enable(study, rounds=2)
    assert st.invariants(study.cfg)["config_sha256"] != before


def test_unused_imports_guard():
    assert cp.SUCCESS and Path


# ======================================================================= protocol 0.6.0: diff-aware report

PYTEST_DIFF = ("AssertionError: assert 'START: A\\nDOCK: X - Roden\\nEND' == 'START: A\\nDOCK: X - FedMart\\nEND'\n"
               "  \n    START: A\n  - DOCK: X - FedMart\n  + DOCK: X - Roden\n    END")


def test_failure_summary_reports_expected_and_obtained_lines():
    text = qa.failure_summary(PYTEST_DIFF, 600)
    assert text == "differing lines: expected: DOCK: X - FedMart / obtained: DOCK: X - Roden"


def test_failure_summary_keeps_the_expected_part_of_a_long_message():
    msg = "AssertionError: Output mismatch: Actual: [" + "x, " * 200 + "] Expected: [1, 2, 3]"
    text = qa.failure_summary(msg, 200)
    assert "Expected: [1, 2, 3]" in text and len(text) <= 200
    assert qa.failure_summary("KeyError: 'k'", 200) == "KeyError: 'k'"


def test_old_truncation_hid_the_expected_value_and_the_new_report_shows_it(tmp_path):
    ev = tmp_path / "official-eval"
    (ev / "evaluation").mkdir(parents=True)
    (ev / "evaluation.json").write_text(json.dumps({"tests": {"checkpoint_1-Core": {"failed": ["test_route[default]"]}}}))
    long_diff = PYTEST_DIFF.replace("START: A", "START: " + "A" * 300)
    (ev / "evaluation" / "report.json").write_text(json.dumps({"tests": [
        {"nodeid": ".evaluation_tests/test_checkpoint_1.py::test_route[default]", "call": {"crash": {"message": long_diff}}}]}))
    v = qa.verdict(ev / "evaluation.json", set())
    old = qa.report(ev, v, "checkpoint_1", max_failures=5, message_chars=200)
    new = qa.report(ev, v, "checkpoint_1", max_failures=5, message_chars=200, diffs=True)
    assert "FedMart" not in old
    assert "expected: DOCK: X - FedMart" in new and "obtained: DOCK: X - Roden" in new
