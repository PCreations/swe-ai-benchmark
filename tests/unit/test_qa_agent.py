"""Protocols 0.7.0/0.7.1: an LLM QA engineer writes the bug report; the verdict stays the hidden tests'. No model call."""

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
    for mode in qa_agent.FILTERS:
        kept, dropped, flagged = qa_agent.validate(
            json.dumps({"issues": [issue]}), scenarios_text=SCENARIO_CODE + " exactly, followed by a newline.",
            spec_text=spec, max_issues=8, issue_chars=1200, mode=mode)
        assert kept and not dropped and not flagged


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


SCENARIOS = ('def test_rename_missing(client):\n    body = {"status": "ok", "normalized": {"steps": [{"op": "rename", '
             '"map": {"ghost": "x"}}]}}\n    response = client.post("/normalize", json=body)\n'
             '    assert response.json()["error"]["code"] == "MISSING_COLUMN"\n')
QUOTED = {**GOOD["issues"][0], "steps": 'Send {"status": "ok", "normalized": {"steps": [{"op": "rename", '
                                        '"map": {"ghost": "x"}}]}} to /normalize.',
          "expected": "An error with code MISSING_COLUMN.", "observed": "status ok."}


def check(issues, mode, issue_chars=1200, max_issues=8):
    return qa_agent.validate(json.dumps({"issues": issues}), scenarios_text=SCENARIOS, spec_text="",
                             max_issues=max_issues, issue_chars=issue_chars, mode=mode)


def test_reject_mode_drops_a_quoted_scenario_value_as_in_0_7_0():
    kept, dropped, flagged = check([QUOTED], "reject")
    assert not kept and not flagged and dropped[0]["reason"] == "copied from the scenarios"
    assert dropped[0]["excerpt"] in " ".join(SCENARIOS.split())


def test_audit_mode_keeps_every_issue_and_flags_what_reject_would_have_dropped():
    vocab = {**QUOTED, "title": "pytest rename check fails", "steps": "Rename a missing column."}
    long = {**GOOD["issues"][0], "observed": "x" * 2000}
    kept, dropped, flagged = check([QUOTED, vocab, long, GOOD["issues"][0]], "audit")
    assert len(kept) == 4 and not dropped
    assert kept[0] == QUOTED  # sent unchanged
    by_index = {f["index"]: [x["reason"] for x in f["flags"]] for f in flagged}
    assert by_index == {1: ["copied from the scenarios"], 2: ["test-code vocabulary"],
                        3: ["truncated to 1200 characters"]}
    assert flagged[0]["flags"][0]["excerpt"] in " ".join(SCENARIOS.split())
    assert flagged[1]["flags"][0]["match"].lower() == "pytest"
    assert len(" ".join(kept[2].values())) <= 1200 and kept[2]["title"] == long["title"]
    assert kept[2]["observed"].endswith("…") and flagged[2]["flags"][0]["length"] > 2000


def test_audit_mode_still_drops_malformed_reports_and_extra_issues():
    assert check([], "audit")[0] == []
    for raw in ("not json", json.dumps({"no": "issues"})):
        kept, dropped, _ = qa_agent.validate(raw, scenarios_text="", spec_text="", max_issues=8, issue_chars=1200,
                                             mode="audit")
        assert not kept and dropped
    kept, dropped, _ = check([{"steps": "no title"}, *[GOOD["issues"][0]] * 3], "audit", max_issues=2)
    assert len(kept) == 2 and [d["reason"] for d in dropped] == ["malformed issue", "more than 2 issues"]
    with pytest.raises(ValueError):
        check([GOOD["issues"][0]], "drop")


@pytest.mark.parametrize("bad", [
    {"issues": [{**GOOD["issues"][0], "expected": "assert run('--mode fast').stdout == 'EXPECTED FAST OUTPUT LINE 42'"}]},
    {"issues": [{**GOOD["issues"][0], "expected": "Output: run('--mode fast').stdout == 'EXPECTED FAST OUTPUT LINE 42' exactly"}]},
])
def test_in_audit_mode_a_flagged_report_reaches_the_developer_and_is_recorded(qa_study, bad):
    qa_study.cfg.qa.agent_filter = "audit"
    dev, eng = Dev(), QAEngineer(report=bad)
    r = runner(qa_study, dev, eng)
    r.run()
    fix_prompt = next(c["prompt"] for c in dev.calls if c["identity"].get("qa_round") == "1")
    assert "QA's report:" in fix_prompt and "EXPECTED FAST OUTPUT LINE 42" in fix_prompt
    info = json.loads((r.cp_dir(0) / "attempt-1" / "qa-agent-report.json").read_text())
    assert info["used"] == "qa_agent" and info["filter"] == "audit" and not info["dropped"] and info["flagged"]
    first = rec(r, 0)
    assert first["qa_agent_reports_used"] == 1 and first["qa_agent_issues_flagged"] == 1


def test_in_audit_mode_invalid_json_still_falls_back(qa_study):
    qa_study.cfg.qa.agent_filter = "audit"
    dev = Dev()
    r = runner(qa_study, dev, QAEngineer(report="not json at all"))
    r.run()
    fix_prompt = next(c["prompt"] for c in dev.calls if c["identity"].get("qa_round") == "1")
    assert "QA's report:" not in fix_prompt and "Failing scenarios (1" in fix_prompt
    info = json.loads((r.cp_dir(0) / "attempt-1" / "qa-agent-report.json").read_text())
    assert info["used"] == "deterministic" and info["dropped"]


def test_config_refuses_an_unknown_filter(qa_study):
    from scb_atdd.config import ConfigError, validate
    qa_study.cfg.qa.agent_filter = "drop"
    with pytest.raises(ConfigError, match="agent_filter"):
        validate(qa_study.cfg)
