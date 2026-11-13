"""Protocol 0.5.0: TEST, IMPLEMENT and gate repairs of one delivery share one session. Model-free."""

import pytest

from scb_atdd import trajectory as T
from test_atdd import AtddAgent, make, record
from test_qa_loop import QAEvaluator, enable
from test_trajectory import study  # noqa: F401  (fixture)
from scb_atdd.experiments import TrajectoryKey

KEY = TrajectoryKey("toy", "atdd", 1)


class SessionAgent(AtddAgent):
    """Every fresh call opens a new session; a resumed call keeps the session it continues."""

    def __init__(self, script=None):
        super().__init__(script)
        self.sessions = 0

    def run(self, prompt, cwd, artifacts_dir, identity, **limits):
        res = super().run(prompt, cwd, artifacts_dir, identity, **limits)
        if limits.get("resume_session"):
            res.session_id, res.resumed_session = limits["resume_session"], limits["resume_session"]
        else:
            self.sessions += 1
            res.session_id = f"0000000{self.sessions}-aaaa-bbbb-cccc-dddddddddddd"
        res.raw_result_usage = {"output_tokens": 5}
        return res


def test_test_and_implement_share_one_session_and_the_spec_is_sent_once(study):
    study.cfg.atdd.same_session = True
    agent = SessionAgent()
    r = make(study, agent, key=KEY)
    assert r.run() == "complete"
    calls = [c for c in agent.calls if c["n"] == 1]
    test_call, impl_call = calls
    assert test_call["limits"].get("persist_session") is True and "resume_session" not in test_call["limits"]
    assert impl_call["limits"]["resume_session"] == "00000001-aaaa-bbbb-cccc-dddddddddddd"
    assert impl_call["limits"]["previous_raw_usage"] == {"output_tokens": 5}
    assert "## Specification" in test_call["prompt"] and "## Specification" not in impl_call["prompt"]
    assert impl_call["prompt"].startswith("## Your task: implementation phase")
    assert agent.sessions == 3  # one session per checkpoint (3 checkpoints), never shared across them
    assert record(r, 0)["green_status"] == "green"


def test_gate_repairs_continue_the_same_session(study):
    study.cfg.atdd.same_session = True
    broken = lambda cwd: (cwd / "toy.py").write_text("import sys\nsys.exit(3)\n")  # noqa: E731
    agent = SessionAgent({("atdd-implement", 1): broken})
    r = make(study, agent, key=KEY)
    r.run()
    repair = next(c for c in agent.calls if c["phase"] == "atdd-repair-1")
    assert repair["limits"]["resume_session"] == "00000001-aaaa-bbbb-cccc-dddddddddddd"
    assert "## Specification" not in repair["prompt"]


def test_reverted_test_phase_edits_are_named_to_the_continuing_session(study):
    study.cfg.atdd.same_session = True
    sneaky = ("replace", lambda cwd: ((cwd / "tests" / "acceptance").mkdir(parents=True, exist_ok=True),
                                      (cwd / "tests" / "acceptance" / "test_cp1.py").write_text(
                                          "import subprocess, sys\n\ndef test_cp1():\n"
                                          "    r = subprocess.run([sys.executable, 'toy.py', 'cp1'], capture_output=True,"
                                          " text=True)\n    assert r.stdout.strip() == 'ok cp1'\n"),
                                      (cwd / "toy.py").write_text("print('premature')\n")))
    agent = SessionAgent({("atdd-test", 1): sneaky})
    make(study, agent, key=KEY).run()
    impl = next(c for c in agent.calls if c["phase"] == "atdd-implement" and c["n"] == 1)
    assert "The harness reverted 1 change(s) made outside tests/acceptance/" in impl["prompt"] and "toy.py" in impl["prompt"]


def test_a_missing_session_id_stops_cleanly(study):
    study.cfg.atdd.same_session = True

    class NoSession(AtddAgent):
        pass

    with pytest.raises(T.StopRun, match="no session id"):
        make(study, NoSession(), key=KEY).run()


def test_qa_round_opens_its_own_session(study):
    study.cfg.atdd.same_session = True
    enable(study)

    def reproduce(cwd):
        (cwd / "tests" / "acceptance" / "test_qa_cp1.py").write_text(
            "from pathlib import Path\n\ndef test_qa():\n    assert Path('fixed_checkpoint_1').exists()\n")

    agent = SessionAgent({("qa-1-atdd-test", 1): ("replace", reproduce),
                          ("qa-1-atdd-implement", 1): lambda cwd: (cwd / "fixed_checkpoint_1").write_text("x")})
    make(study, agent, evaluator=QAEvaluator(), key=KEY).run()
    qa_test = next(c for c in agent.calls if c["phase"] == "qa-1-atdd-test")
    qa_impl = next(c for c in agent.calls if c["phase"] == "qa-1-atdd-implement")
    assert "resume_session" not in qa_test["limits"]  # a new delivery starts a new session
    assert qa_impl["limits"]["resume_session"] == "00000002-aaaa-bbbb-cccc-dddddddddddd"
