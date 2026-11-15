"""Official evaluation time limits follow upstream (per-test limits), and never loop forever. No model call."""

import json
import os
import signal
import subprocess
import sys
import time

import pytest

from scb_atdd import official_eval as oe
from scb_atdd import study as st
from scb_atdd import trajectory as T
from scb_atdd.official_eval import _infra
from test_trajectory import FakeAgent, FakeEvaluator, make_runner, study  # noqa: F401  (fixture)


def test_bound_is_every_hidden_test_at_its_upstream_limit(study):
    cal = T.study_dir(study.cfg) / "calibration" / "toy"
    cal.mkdir(parents=True)
    (cal / "checkpoint_2.json").write_text(json.dumps({"total_counts": {"Core": 2, "Functionality": 40,
                                                                         "Regression": 20, "Error": 0}}))
    conf = study.problem_dir / "config.yaml"
    conf.write_text(conf.read_text() + "timeout: 120\n")
    assert st.upstream_evaluation_bound(study.cfg, "toy", "checkpoint_2") == 62 * 120 + 600
    assert st.upstream_evaluation_bound(study.cfg, "toy", "checkpoint_3") == 0.0  # not calibrated: floor


def test_timeout_stops_the_whole_process_group(tmp_path):
    pid_file = tmp_path / "child.pid"
    script = ("import subprocess, sys, time\n"
              f"c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
              f"open({str(pid_file)!r}, 'w').write(str(c.pid))\n"
              "time.sleep(120)\n")
    t0 = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        oe._run_group([sys.executable, "-c", script], cwd=tmp_path, env=dict(os.environ), timeout=1.5, grace=2)
    assert time.monotonic() - t0 < 20
    child = int(pid_file.read_text())
    for _ in range(50):
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        os.kill(child, signal.SIGKILL)
        pytest.fail("the evaluator's child survived the timeout")


def test_repeated_evaluation_failures_censor_instead_of_looping(study):
    class Broken(FakeEvaluator):
        def evaluate(self, snapshot, problem, checkpoint, out_dir):
            self.calls.append(checkpoint)
            return _infra("official evaluation exceeded 8040s")

    ev = Broken()
    for _ in range(study.cfg.design.max_attempts_per_checkpoint + 1):
        with pytest.raises(T.StopRun):
            make_runner(study, FakeAgent(), ev).run()
    r = make_runner(study, FakeAgent(), ev)
    assert r.state.cp("checkpoint_1")["state"] == T.INVALID_RUN
    assert r.run() == "censored" and len(ev.calls) == study.cfg.design.max_attempts_per_checkpoint + 1
