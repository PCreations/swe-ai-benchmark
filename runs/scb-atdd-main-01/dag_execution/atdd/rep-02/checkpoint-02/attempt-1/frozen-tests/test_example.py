"""End-to-end test of the example from the specification."""
from conftest import VALID_EVENTS

EXAMPLE_PIPE = r'''
task echo_hello {
    params: {
        x: int
    }
    run: {
        echo "hello\n"
        echo "${params.x}" >> ${workspace}/results.txt
    }
    output: "task_${params.x}"
}

task readResults_ {
    params: {}
    run: {
        cat results.txt
    }
    success: {
        results_file: equals("results.txt", "1\n2\n")
        stdout: contains(stdout, "1\n2\n")
    }
}

task main {
    params: {}
    run {
        echo "Finished."
    }
    requires {
        fail(readResults_());
        echo_hello(1);
        echo_hello(x=2);
        readResults_()
    }
}
'''


def test_example_exit_code_and_results_file(run_pipe):
    r = run_pipe(EXAMPLE_PIPE)
    assert r.returncode == 0, r.stderr
    assert (r.workspace / "results.txt").read_text() == "1\n2\n"


def test_example_jobs_jsonl(run_pipe):
    r = run_pipe(EXAMPLE_PIPE)
    assert r.returncode == 0, r.stderr
    jobs = r.jobs
    assert [j["job_id"] for j in jobs] == [2, 3, 4, 5, 1]
    assert [j["task"] for j in jobs] == [
        "readResults_", "echo_hello", "echo_hello", "readResults_", "main"]
    required_keys = {"job_id", "task", "params", "stdout", "stderr", "timed_out",
                     "success", "output", "exit_code", "parent", "duration"}
    for j in jobs:
        assert required_keys <= set(j), j
        assert j["timed_out"] is False
        assert isinstance(j["duration"], (int, float))

    j2, j3, j4, j5, j1 = jobs
    assert j2["params"] == {}
    assert j2["success"] == {"results_file": False, "stdout": False}
    assert j2["exit_code"] != 0
    assert "results.txt" in j2["stderr"]
    assert j2["output"] is None
    assert j2["parent"] == 1

    assert j3["params"] == {"x": 1}
    assert j3["output"] == "task_1"
    assert j3["exit_code"] == 0
    assert j3["success"] == {}
    assert j3["stderr"] == ""
    assert "hello" in j3["stdout"]
    assert j3["parent"] == 1

    assert j4["params"] == {"x": 2}
    assert j4["output"] == "task_2"
    assert j4["exit_code"] == 0
    assert j4["parent"] == 1

    assert j5["params"] == {}
    assert j5["stdout"] == "1\n2\n"
    assert j5["stderr"] == ""
    assert j5["success"] == {"results_file": True, "stdout": True}
    assert j5["exit_code"] == 0
    assert j5["parent"] == 1

    assert j1["params"] == {}
    assert j1["parent"] is None
    assert j1["exit_code"] == 0
    assert j1["output"] is None
    assert "Finished." in j1["stdout"]
    assert j1["success"] == {}


def test_example_stdout_events(run_pipe):
    r = run_pipe(EXAMPLE_PIPE)
    assert r.returncode == 0, r.stderr
    events = r.events
    for e in events:
        assert e["event"] in VALID_EVENTS
        assert isinstance(e["job_id"], int)
    seq = [(e["event"], e["job_id"]) for e in events]
    assert seq == [
        ("TASK_STARTED", 1),
        ("TASK_STARTED", 2),
        ("TASK_RUNNING", 2),
        ("TASK_FAILED", 2),
        ("TASK_STARTED", 3),
        ("TASK_RUNNING", 3),
        ("TASK_COMPLETED", 3),
        ("TASK_STARTED", 4),
        ("TASK_RUNNING", 4),
        ("TASK_COMPLETED", 4),
        ("TASK_STARTED", 5),
        ("TASK_RUNNING", 5),
        ("TASK_COMPLETED", 5),
        ("TASK_RUNNING", 1),
        ("TASK_COMPLETED", 1),
    ]
