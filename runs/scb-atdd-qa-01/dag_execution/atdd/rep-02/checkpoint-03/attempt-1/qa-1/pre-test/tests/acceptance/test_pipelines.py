"""Acceptance tests for the pipeline CLI (checkpoint 1)."""
import json


SIMPLE = """
task main {
    params: {}
    run: {
        echo "hi"
    }
}
"""


# ---------------------------------------------------------------- basics

def test_simple_main_succeeds(run_pipe):
    r = run_pipe(SIMPLE)
    assert r.returncode == 0, r.stderr
    jobs = r.jobs
    assert len(jobs) == 1
    j = jobs[0]
    assert j["job_id"] == 1
    assert j["task"] == "main"
    assert j["params"] == {}
    assert j["stdout"] == "hi\n"
    assert j["stderr"] == ""
    assert j["timed_out"] is False
    assert j["success"] == {}
    assert j["output"] is None
    assert j["exit_code"] == 0
    assert j["parent"] is None
    assert isinstance(j["duration"], (int, float))


def test_stdout_lines_are_json_events(run_pipe):
    r = run_pipe(SIMPLE)
    assert r.returncode == 0, r.stderr
    evs = r.events
    for e in evs:
        assert e["event"] in {"TASK_STARTED", "TASK_RUNNING", "TASK_COMPLETED", "TASK_FAILED"}
        assert "job_id" in e
    seq = [e["event"] for e in evs if e["job_id"] == 1]
    assert seq == ["TASK_STARTED", "TASK_RUNNING", "TASK_COMPLETED"]


def test_failing_run_exit_code(run_pipe):
    r = run_pipe("""
task main {
    params: {}
    run: {
        echo "oops" >&2
        exit 3
    }
}
""")
    assert r.returncode == 1
    j = r.job(1)
    assert j["exit_code"] == 3
    assert j["stderr"] == "oops\n"
    seq = [e["event"] for e in r.events if e["job_id"] == 1]
    assert seq[-1] == "TASK_FAILED"
    assert "TASK_COMPLETED" not in seq


def test_run_cwd_is_workspace_and_workspace_resolution(run_pipe):
    r = run_pipe("""
task main {
    params: {}
    run: {
        echo "a" > rel.txt
        echo "b" > ${workspace}/abs.txt
    }
}
""")
    assert r.returncode == 0, r.stderr
    assert (r.ws / "rel.txt").read_text() == "a\n"
    assert (r.ws / "abs.txt").read_text() == "b\n"


def test_unicode_quote_cleanup(run_pipe):
    r = run_pipe("""
task main {
    params: {}
    run: {
        printf '\\342\\200\\230x'
    }
}
""")
    assert r.returncode == 0, r.stderr
    assert r.job(1)["stdout"] == "'x"


# ---------------------------------------------------------------- params

def test_param_defaults_and_resolution(run_pipe):
    r = run_pipe("""
task main {
    params: {
        name: string = "bob";
        n: int = 3;
        f: float = 1.5;
        b: bool = TRUE
    }
    run: {
        echo "${params.name}-${params.n}"
    }
}
""")
    assert r.returncode == 0, r.stderr
    j = r.job(1)
    assert j["params"] == {"name": "bob", "n": 3, "f": 1.5, "b": True}
    assert list(j["params"].keys()) == ["name", "n", "f", "b"]
    assert j["stdout"] == "bob-3\n"


def test_entry_from_config_with_args(run_pipe):
    r = run_pipe("""
task A {
    params: {
        x: int
        y: int = 0
    }
    run: {
        echo "${params.x} ${params.y}"
    }
}
""", config_text='entry = "A(5, y=7)"\n')
    assert r.returncode == 0, r.stderr
    j = r.job(1)
    assert j["task"] == "A"
    assert j["params"] == {"x": 5, "y": 7}
    assert j["stdout"] == "5 7\n"


def test_entry_name_only_from_config(run_pipe):
    r = run_pipe("""
task other {
    params: {}
    run: { echo "other" }
}
""", config_text='entry = "other"\n')
    assert r.returncode == 0, r.stderr
    assert r.job(1)["task"] == "other"


def test_env_from_config_in_run(run_pipe):
    r = run_pipe("""
task main {
    params: {}
    run: {
        echo "$MY_VAR"
    }
}
""", config_text='[env]\nMY_VAR = "hello_env"\n')
    assert r.returncode == 0, r.stderr
    assert r.job(1)["stdout"] == "hello_env\n"


def test_env_var_as_default_with_cast(run_pipe):
    r = run_pipe("""
task main {
    params: {
        n: int = $NUM
        b: bool = $FLAG
    }
    run: {
        echo "${params.n}"
    }
}
""", config_text='[env]\nNUM = "7"\nFLAG = "1"\n')
    assert r.returncode == 0, r.stderr
    assert r.job(1)["params"] == {"n": 7, "b": True}


# ---------------------------------------------------------------- requires

EXAMPLE = """
task echo_hello {
    params: {
        x: int
    }
    run: {
        echo "hello"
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
        results_file: equals("results.txt", "1\\n2\\n")
        stdout: contains(stdout, "1\\n2\\n")
    }
}

task main {
    params: {}
    run: {
        echo "Finished."
    }
    requires: {
        fail(readResults_());
        echo_hello(1);
        echo_hello(x=2);
        readResults_()
    }
}
"""


def test_spec_example_jobs(run_pipe):
    r = run_pipe(EXAMPLE)
    assert r.returncode == 0, r.stderr
    jobs = r.jobs
    assert [j["job_id"] for j in jobs] == [2, 3, 4, 5, 1]
    assert [j["task"] for j in jobs] == ["readResults_", "echo_hello", "echo_hello", "readResults_", "main"]
    assert [j["parent"] for j in jobs] == [1, 1, 1, 1, None]
    j2, j3, j4, j5, j1 = jobs
    assert j2["success"] == {"results_file": False, "stdout": False}
    assert j2["exit_code"] == 1
    assert j3["params"] == {"x": 1}
    assert j3["output"] == "task_1"
    assert j4["params"] == {"x": 2}
    assert j4["output"] == "task_2"
    assert j5["stdout"] == "1\n2\n"
    assert j5["success"] == {"results_file": True, "stdout": True}
    assert j5["exit_code"] == 0
    assert j1["exit_code"] == 0
    assert j1["stdout"].startswith("Finished.")
    assert (r.ws / "results.txt").read_text() == "1\n2\n"


def test_spec_example_event_order(run_pipe):
    r = run_pipe(EXAMPLE)
    assert r.returncode == 0, r.stderr
    seq = [(e["event"], e["job_id"]) for e in r.events]
    assert seq == [
        ("TASK_STARTED", 1),
        ("TASK_STARTED", 2), ("TASK_RUNNING", 2), ("TASK_FAILED", 2),
        ("TASK_STARTED", 3), ("TASK_RUNNING", 3), ("TASK_COMPLETED", 3),
        ("TASK_STARTED", 4), ("TASK_RUNNING", 4), ("TASK_COMPLETED", 4),
        ("TASK_STARTED", 5), ("TASK_RUNNING", 5), ("TASK_COMPLETED", 5),
        ("TASK_RUNNING", 1), ("TASK_COMPLETED", 1),
    ]


def test_required_failure_stops_and_fails_parent(run_pipe):
    r = run_pipe("""
task bad {
    params: {}
    run: { exit 1 }
}
task good {
    params: {}
    run: { echo "x" > good.txt }
}
task main {
    params: {}
    run: { echo "main" > main.txt }
    requires: {
        bad();
        good();
    }
}
""")
    assert r.returncode == 1
    tasks = [j["task"] for j in r.jobs]
    assert "good" not in tasks
    assert not (r.ws / "good.txt").exists()
    assert not (r.ws / "main.txt").exists()
    assert r.job(1)["task"] == "main"
    seq = [e["event"] for e in r.events if e["job_id"] == 1]
    assert seq[-1] == "TASK_FAILED"


def test_fail_of_passing_task_fails_parent(run_pipe):
    r = run_pipe("""
task ok {
    params: {}
    run: { echo "ok" }
}
task main {
    params: {}
    run: { echo "main" > main.txt }
    requires: {
        fail(ok());
    }
}
""")
    assert r.returncode == 1
    assert not (r.ws / "main.txt").exists()


def test_requires_only_task_and_for_loop(run_pipe):
    r = run_pipe("""
task B {
    params: { x: int }
    run: { echo "${params.x}" >> out.txt }
}
task main {
    params: { n: int = 3 }
    requires: {
        for (int i = 0; i < ${params.n}; i++) {
            B(x=i);
        }
    }
}
""")
    assert r.returncode == 0, r.stderr
    bs = [j for j in r.jobs if j["task"] == "B"]
    assert [j["params"] for j in bs] == [{"x": 0}, {"x": 1}, {"x": 2}]
    assert [j["job_id"] for j in bs] == [2, 3, 4]
    assert all(j["parent"] == 1 for j in bs)
    assert (r.ws / "out.txt").read_text() == "0\n1\n2\n"


def test_nested_parent_ids(run_pipe):
    r = run_pipe("""
task C {
    params: {}
    run: { echo "c" }
}
task B {
    params: {}
    run: { echo "b" }
    requires: { C(); }
}
task main {
    params: {}
    run: { echo "m" }
    requires: { B(); }
}
""")
    assert r.returncode == 0, r.stderr
    assert r.job(1)["task"] == "main"
    assert r.job(2)["task"] == "B"
    assert r.job(3)["task"] == "C"
    assert r.job(2)["parent"] == 1
    assert r.job(3)["parent"] == 2
    assert [j["job_id"] for j in r.jobs] == [3, 2, 1]


# ---------------------------------------------------------------- success

def test_success_false_fails_task(run_pipe):
    r = run_pipe("""
task main {
    params: {}
    run: { echo "nope" }
    success: {
        has_yes: contains(stdout, "Yes!")
    }
}
""")
    assert r.returncode == 1
    j = r.job(1)
    assert j["exit_code"] == 0
    assert j["success"] == {"has_yes": False}


def test_success_multiline_with_loop(run_pipe):
    r = run_pipe("""
task main {
    params: { procs: int = 3 }
    run: {
        for i in 0 1 2; do touch result_$i; done
    }
    success: {
        files_exist: {
            for (int i = 0; i < ${params.procs}; i++) {
                if (!exists("result_" % i)) {
                    return FALSE;
                }
            }
            return TRUE;
        }
        exit_ok: equals(exit code, 0)
    }
}
""")
    assert r.returncode == 0, r.stderr
    assert r.job(1)["success"] == {"files_exist": True, "exit_ok": True}


def test_success_regex_contains(run_pipe):
    r = run_pipe("""
task main {
    params: {}
    run: { echo "value=42" }
    success: {
        num: contains(stdout, "value=[0-9]+")
    }
}
""")
    assert r.returncode == 0, r.stderr
    assert r.job(1)["success"] == {"num": True}


# ---------------------------------------------------------------- timeout

def test_timeout(run_pipe):
    r = run_pipe("""
task main {
    params: {}
    run: { sleep 10 }
    timeout: 0.5
}
""")
    assert r.returncode == 1
    j = r.job(1)
    assert j["timed_out"] is True
    assert j["exit_code"] == 124


# ---------------------------------------------------------------- errors

def _assert_err(r, code, prefix):
    assert r.returncode == code, (r.returncode, r.stdout, r.stderr)
    assert r.stderr.strip().startswith(prefix), r.stderr


def test_syntax_error_pipe(run_pipe):
    _assert_err(run_pipe("task main { params: { "), 2, "SYNTAX_ERROR:")


def test_syntax_error_toml(run_pipe):
    _assert_err(run_pipe(SIMPLE, config_text="entry = = ["), 2, "SYNTAX_ERROR:")


def test_syntax_error_default_ordering(run_pipe):
    _assert_err(run_pipe("""
task main {
    params: {
        a: int = 1
        b: int
    }
    run: { echo "x" }
}
"""), 2, "SYNTAX_ERROR:")


def test_syntax_error_multiline_success_without_return(run_pipe):
    _assert_err(run_pipe("""
task main {
    params: {}
    run: { echo "x" }
    success: {
        check: {
            int a = 1;
            a = a + 1;
        }
    }
}
"""), 2, "SYNTAX_ERROR:")


def test_invalid_undefined_task(run_pipe):
    _assert_err(run_pipe("""
task main {
    params: {}
    run: { echo "x" }
    requires: { missing(); }
}
"""), 3, "INVALID_PIPE:")


def test_invalid_circular(run_pipe):
    _assert_err(run_pipe("""
task A {
    params: {}
    run: { echo "a" }
    requires: { main(); }
}
task main {
    params: {}
    run: { echo "x" }
    requires: { A(); }
}
"""), 3, "INVALID_PIPE:")


def test_invalid_missing_arg(run_pipe):
    _assert_err(run_pipe("""
task A {
    params: { x: int }
    run: { echo "a" }
}
task main {
    params: {}
    run: { echo "x" }
    requires: { A(); }
}
"""), 3, "INVALID_PIPE:")


def test_invalid_default_type_mismatch(run_pipe):
    _assert_err(run_pipe("""
task main {
    params: { x: int = "abc" }
    run: { echo "x" }
}
"""), 3, "INVALID_PIPE:")


def test_invalid_output_escapes_workspace(run_pipe):
    _assert_err(run_pipe("""
task main {
    params: {}
    run: { echo "x" }
    output: "../../../escape"
}
"""), 3, "INVALID_PIPE:")


def test_invalid_undefined_entry(run_pipe):
    _assert_err(run_pipe(SIMPLE, config_text='entry = "nothere"\n'), 3, "INVALID_PIPE:")
