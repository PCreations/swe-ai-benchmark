"""Protocol 0.7.0: an LLM QA engineer writes the bug report; the verdict stays the hidden tests'. No model call."""

import json
from pathlib import Path

import pytest

from scb_atdd import claude_print as cp
from scb_atdd import qa_agent
from scb_atdd import study as st
from scb_atdd import trajectory as T
from test_qa_loop import FixingAgent, QAEvaluator, enable, rec  # noqa: F401
from test_trajectory import _result, make_runner, study  # noqa: F401  (fixture)

SCENARIO_CODE = "def test_feature_works(run):\n    assert run('--mode fast').stdout == 'EXPECTED FAST OUTPUT LINE 42'\n"
GOOD = {"issues": [{"title": "Fast mode prints the wrong line",
                    "steps": "Run the program with --mode fast.",
                    "expected": "It prints the fast-mode result line required by the team for this checkpoint.",
                    "observed": "It prints nothing.", "spec_reference": "\"--mode fast\""}]}


class QAEngineer:
    """Fake QA claude: records its workspace, writes a scripted qa_report.json."""

    def __init__(self, report=GOOD, fail=None):
        self.report, self.fail, self.calls = report, fail, []

    def run(self, prompt, cwd, artifacts_dir, identity, **limits):
        self.calls.append({"prompt": prompt, "cwd": cwd, "identity": dict(identity), "limits": limits,
                           "files": sorted(p.relative_to(cwd).as_posix() for p in cwd.rglob("*") if p.is_file())})
        res = _result(identity, self.fail or cp.SUCCESS, artifacts_dir)
        res.estimated_api_equivalent_usd = 0.5
        (artifacts_dir / "invocation.json").write_text(json.dumps({"estimated_api_equivalent_usd": 0.5}))
        if self.fail in cp.FATAL_STATUSES:
            raise cp.StopStudy(res)
        if self.report is not None:
            (cwd / qa_agent.REPORT_FILE).write_text(json.dumps(self.report) if isinstance(self.report, dict) else self.report)
        return res


class Dev(FixingAgent):
    """Fixes the checkpoint it is asked to fix in any QA round (whatever the report's wording)."""

    def run(self, prompt, cwd, artifacts_dir, identity, **limits):
        if identity.get("qa_round"):
            (cwd / f"fixed_{identity['checkpoint']}").write_text("fixed")
        return super().run(prompt, cwd, artifacts_dir, identity, **limits)


@pytest.fixture
def qa_study(study):
    enable(study)
    study.cfg.qa.agent = True
    tests = study.problem_dir / "tests"
    (tests / "test_checkpoint_1.py").write_text(SCENARIO_CODE)
    return study


def runner(study, dev, engineer):
    r = make_runner(study, dev, QAEvaluator())
    r.ctx.qa_agent = engineer
    r.ctx.qa_workspace = study.work / "t" / "qa-slot-1" / "workspace"
    return r


def test_qa_engineer_reads_spec_delivery_and_scenarios_and_the_developer_gets_its_report(qa_study):
    dev, eng = Dev(), QAEngineer()
    r = runner(qa_study, dev, eng)
    assert r.run() == "complete"
    call = eng.calls[0]
    assert {"spec/checkpoint_1.md", "results.json", "scenarios/test_checkpoint_1.py"} <= set(call["files"])
    assert any(f.startswith("delivery/") for f in call["files"])
    assert not any("test_checkpoint_2" in f or "test_checkpoint_3" in f for f in call["files"])  # nothing later
    assert call["identity"]["phase"] == "qa-agent" and call["limits"]["max_turns"] == qa_study.cfg.qa.agent_max_turns
    assert "You are the QA engineer" in call["prompt"] and "1 of 1" not in call["prompt"]
    fix_prompt = next(c["prompt"] for c in dev.calls if c["identity"].get("qa_round") == "1")
    assert "QA's report:" in fix_prompt and "Fast mode prints the wrong line" in fix_prompt
    assert "Expected: It prints the fast-mode result line" in fix_prompt
    assert "EXPECTED FAST OUTPUT LINE 42" not in fix_prompt and "def test_" not in fix_prompt
    assert not r.ctx.qa_workspace.exists()  # hidden material never outlives the call
    first = rec(r, 0)
    assert first["qa_agent_calls"] == 1 and first["qa_agent_cost_usd"] == pytest.approx(0.5)
    assert first["qa_agent_reports_used"] == 1
    assert first["estimated_api_equivalent_usd"] == pytest.approx(0.02)  # developer cost only


@pytest.mark.parametrize("bad", [
    {"issues": [{**GOOD["issues"][0], "expected": "assert run('--mode fast').stdout == 'EXPECTED FAST OUTPUT LINE 42'"}]},
    {"issues": [{**GOOD["issues"][0], "expected": "Output: run('--mode fast').stdout == 'EXPECTED FAST OUTPUT LINE 42' exactly"}]},
    "not json at all",
])
def test_a_report_that_leaks_the_scenarios_falls_back_to_the_deterministic_report(qa_study, bad):
    dev, eng = Dev(), QAEngineer(report=bad)
    r = runner(qa_study, dev, eng)
    r.run()
    fix_prompt = next(c["prompt"] for c in dev.calls if c["identity"].get("qa_round") == "1")
    assert "QA's report:" not in fix_prompt and "Failing scenarios (1" in fix_prompt
    info = json.loads((r.cp_dir(0) / "attempt-1" / "qa-agent-report.json").read_text())
    assert info["used"] == "deterministic" and info["dropped"]
    assert "EXPECTED FAST OUTPUT LINE 42" not in fix_prompt or "feature works" in fix_prompt


def test_validate_keeps_values_the_spec_also_states():
    spec = "In fast mode the program prints EXPECTED FAST OUTPUT LINE 42 exactly, followed by a newline."
    issue = {**GOOD["issues"][0], "expected": "It prints EXPECTED FAST OUTPUT LINE 42 exactly, followed by a newline."}
    kept, dropped = qa_agent.validate(json.dumps({"issues": [issue]}), scenarios_text=SCENARIO_CODE + " exactly, followed by a newline.",
                                      spec_text=spec, max_issues=8, issue_chars=1200)
    assert kept and not dropped


def test_a_quota_stop_in_the_qa_call_resumes_by_asking_qa_again(qa_study):
    dev, eng = Dev(), QAEngineer(fail=cp.QUOTA_EXHAUSTED)
    r = runner(qa_study, dev, eng)
    with pytest.raises(T.StopRun, match="QA agent stopped"):
        r.run()
    assert r.state.cp("checkpoint_1")["state"] == T.METRICS_RECORDED
    dev2, eng2 = Dev(), QAEngineer()
    r2 = runner(qa_study, dev2, eng2)
    assert r2.run() == "complete" and len(eng2.calls) >= 1
    assert dev2.calls[0]["identity"].get("qa_round") == "1"  # the first delivery was not redone


def test_qa_slot_is_protected_from_developers_and_counted_in_the_plan(qa_study, monkeypatch):
    monkeypatch.setattr(st, "preflight", lambda cfg: [])
    seen = []

    def dev_factory(ledger, protected):
        seen.append(protected)
        return Dev()

    st.run_study(qa_study.cfg, agent_factory=dev_factory, evaluator=QAEvaluator(),
                 parent_env={"PATH": "/usr/bin:/bin", "HOME": str(qa_study.project)},
                 qa_agent_factory=lambda ledger, protected: QAEngineer())
    qa_slot = st.qa_workspace(qa_study.cfg, 1).parent
    assert all(qa_slot in p for p in seen)
    base = st.plan(qa_study.cfg)["max_calls_with_repairs"]
    qa_study.cfg.qa.agent = False
    assert st.plan(qa_study.cfg)["max_calls_with_repairs"] < base
