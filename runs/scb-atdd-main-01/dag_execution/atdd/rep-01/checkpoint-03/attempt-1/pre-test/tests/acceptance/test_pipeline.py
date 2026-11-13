import json

EXAMPLE = r'''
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


# ---------------------------------------------------------------- example

def test_spec_example_exit_code_and_workspace(run_pipe):
    r = run_pipe(EXAMPLE)
    assert r.returncode == 0, r.stderr
    assert (r.ws / "results.txt").read_text() == "1\n2\n"


def test_spec_example_jobs_jsonl(run_pipe):
    r = run_pipe(EXAMPLE)
    assert r.returncode == 0, r.stderr
    jobs = r.jobs
    assert [j["job_id"] for j in jobs] == [2, 3, 4, 5, 1]
    assert [j["task"] for j in jobs] == [
        "readResults_", "echo_hello", "echo_hello", "readResults_", "main"]
    assert [j["params"] for j in jobs] == [{}, {"x": 1}, {"x": 2}, {}, {}]
    assert [j["parent"] for j in jobs] == [1, 1, 1, 1, None]
    assert [j["output"] for j in jobs] == [None, "task_1", "task_2", None, None]
    assert [j["timed_out"] for j in jobs] == [False] * 5
    assert jobs[0]["success"] == {"results_file": False, "stdout": False}
    assert jobs[0]["exit_code"] != 0
    assert "No such file" in jobs[0]["stderr"]
    assert jobs[1]["success"] == {}
    assert jobs[1]["exit_code"] == 0
    assert "hello" in jobs[1]["stdout"]
    assert jobs[3]["success"] == {"results_file": True, "stdout": True}
    assert jobs[3]["stdout"] == "1\n2\n"
    assert jobs[3]["stderr"] == ""
    assert jobs[4]["exit_code"] == 0
    assert "Finished." in jobs[4]["stdout"]
    for j in jobs:
        for key in ("job_id", "task", "params", "stdout", "stderr", "timed_out",
                    "success", "output", "exit_code", "parent", "duration"):
            assert key in j
        assert isinstance(j["duration"], (int, float))


def test_spec_example_stdout_events(run_pipe):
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


def test_task_output_directory_created_in_workspace(run_pipe):
    r = run_pipe(EXAMPLE)
    assert r.returncode == 0, r.stderr
    assert (r.ws / "task_1").is_dir()
    assert (r.ws / "task_2").is_dir()


# ---------------------------------------------------------------- basic runs

def test_entry_failure_exit_1(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        exit 3
    }
}
''')
    assert r.returncode == 1
    jobs = r.jobs
    assert len(jobs) == 1
    assert jobs[0]["exit_code"] == 3
    assert jobs[0]["task"] == "main"
    assert jobs[0]["parent"] is None
    events = [e["event"] for e in r.events]
    assert events[-1] == "TASK_FAILED"


def test_stdout_lines_are_json(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        echo "not json"
    }
}
''')
    assert r.returncode == 0, r.stderr
    for line in r.stdout.splitlines():
        if line.strip():
            obj = json.loads(line)
            assert obj["event"] in ("TASK_STARTED", "TASK_RUNNING",
                                    "TASK_COMPLETED", "TASK_FAILED")
            assert obj["job_id"] == 1
    assert "not json" in r.jobs[0]["stdout"]


def test_run_stdout_and_stderr_captured(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        echo out_text
        echo err_text 1>&2
    }
}
''')
    assert r.returncode == 0, r.stderr
    j = r.jobs[0]
    assert j["stdout"].strip() == "out_text"
    assert j["stderr"].strip() == "err_text"


def test_left_quote_cleanup(run_pipe):
    r = run_pipe(r'''
task main {
    params: {}
    run: {
        printf '\342\200\230hi\n'
        printf '\342\200\230err\n' 1>&2
    }
}
''')
    assert r.returncode == 0, r.stderr
    j = r.jobs[0]
    assert j["stdout"].strip() == "'hi"
    assert j["stderr"].strip() == "'err"


def test_timeout(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        sleep 20
    }
    timeout: 0.5
}
''')
    assert r.returncode == 1
    j = r.jobs[0]
    assert j["timed_out"] is True
    assert j["exit_code"] == 124


# ---------------------------------------------------------------- params

def test_param_defaults_and_kwargs(run_pipe):
    r = run_pipe('''
task child {
    params: {
        a: int;
        b: string = "dflt";
        c: bool = TRUE;
        d: float = 1.5
    }
    run: {
        echo "${params.a}-${params.b}"
    }
}

task main {
    params: {}
    requires: {
        child(4);
        child(a=5, b="given");
    }
}
''')
    assert r.returncode == 0, r.stderr
    jobs = r.job_by_task("child")
    assert jobs[0]["params"] == {"a": 4, "b": "dflt", "c": True, "d": 1.5}
    assert jobs[1]["params"] == {"a": 5, "b": "given", "c": True, "d": 1.5}
    assert jobs[0]["stdout"].strip() == "4-dflt"
    assert jobs[1]["stdout"].strip() == "5-given"


def test_list_param(run_pipe):
    r = run_pipe('''
task main {
    params: {
        xs: list[int] = [1, 2, 3]
    }
    run: {
        echo hi
    }
}
''')
    assert r.returncode == 0, r.stderr
    assert r.jobs[0]["params"] == {"xs": [1, 2, 3]}


def test_requires_only_task_is_valid(run_pipe):
    r = run_pipe('''
task child {
    params: {}
    run: {
        echo child
    }
}

task main {
    params: {}
    requires: {
        child();
    }
}
''')
    assert r.returncode == 0, r.stderr
    assert [j["task"] for j in r.jobs] == ["child", "main"]
    assert r.jobs[1]["stdout"] == ""


# ---------------------------------------------------------------- config

def test_config_entry_with_args(run_pipe):
    r = run_pipe('''
task A {
    params: {
        n: int;
        m: int = 0
    }
    run: {
        echo "${params.n}:${params.m}"
    }
}
''', config_text='entry = "A(5, m=2)"\n')
    assert r.returncode == 0, r.stderr
    jobs = r.jobs
    assert len(jobs) == 1
    assert jobs[0]["task"] == "A"
    assert jobs[0]["params"] == {"n": 5, "m": 2}
    assert jobs[0]["stdout"].strip() == "5:2"


def test_config_entry_name_only(run_pipe):
    r = run_pipe('''
task B {
    params: {}
    run: {
        echo b
    }
}
task main {
    params: {}
    run: {
        echo main
    }
}
''', config_text='entry = "B"\n')
    assert r.returncode == 0, r.stderr
    assert [j["task"] for j in r.jobs] == ["B"]


def test_config_env_in_run(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        echo "$MY_VAR"
    }
}
''', config_text='[env]\nMY_VAR = "from_config"\n')
    assert r.returncode == 0, r.stderr
    assert r.jobs[0]["stdout"].strip() == "from_config"


def test_workspace_resolution(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        echo "${workspace}"
    }
}
''')
    assert r.returncode == 0, r.stderr
    assert r.jobs[0]["stdout"].strip() == str(r.ws.resolve())


# ---------------------------------------------------------------- success

def test_success_false_fails_task(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        echo nope
    }
    success: {
        has_yes: contains(stdout, "yes")
    }
}
''')
    assert r.returncode == 1
    j = r.jobs[0]
    assert j["exit_code"] == 0
    assert j["success"] == {"has_yes": False}


def test_success_multiline_with_loop(run_pipe):
    r = run_pipe('''
task main {
    params: {
        procs: int = 3
    }
    run: {
        touch r_0 r_1 r_2
    }
    success: {
        files_exist: {
            for (int i = 0; i < ${params.procs}; i++) {
                if (!exists("r_" % i)) {
                    return FALSE;
                }
            }
            return TRUE;
        }
        missing: {
            return exists("r_9");
        }
    }
}
''')
    assert r.returncode == 1
    assert r.jobs[0]["success"] == {"files_exist": True, "missing": False}


def test_success_exit_code_equals(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        printf "abc"
    }
    success: {
        out: equals(stdout, "abc")
        re: contains(stdout, "a.c")
    }
}
''')
    assert r.returncode == 0, r.stderr
    assert r.jobs[0]["success"] == {"out": True, "re": True}


# ---------------------------------------------------------------- requires

def test_requires_failure_stops(run_pipe):
    r = run_pipe('''
task bad {
    params: {}
    run: {
        exit 1
    }
}
task good {
    params: {}
    run: {
        echo good
    }
}
task main {
    params: {}
    run: {
        echo main_ran > main_marker
    }
    requires: {
        bad();
        good();
    }
}
''')
    assert r.returncode == 1
    tasks = [j["task"] for j in r.jobs]
    assert "good" not in tasks
    assert "bad" in tasks
    assert not (r.ws / "main_marker").exists()


def test_requires_fail_expected_but_passes(run_pipe):
    r = run_pipe('''
task good {
    params: {}
    run: {
        echo good
    }
}
task main {
    params: {}
    run: {
        echo main
    }
    requires: {
        fail(good());
    }
}
''')
    assert r.returncode == 1


def test_requires_for_loop(run_pipe):
    r = run_pipe('''
task t {
    params: {
        x: int
    }
    run: {
        echo "${params.x}"
    }
}
task main {
    params: {
        procs: int = 3
    }
    requires: {
        for (int i = 0; i < ${params.procs}; i++) {
            t(x=i);
        }
    }
}
''')
    assert r.returncode == 0, r.stderr
    ts = r.job_by_task("t")
    assert [j["params"] for j in ts] == [{"x": 0}, {"x": 1}, {"x": 2}]
    assert [j["job_id"] for j in ts] == [2, 3, 4]
    assert all(j["parent"] == 1 for j in ts)


def test_requires_if_else_and_variables(run_pipe):
    r = run_pipe('''
task t {
    params: {
        x: int
    }
    run: {
        echo "${params.x}"
    }
}
task main {
    params: {}
    requires: {
        int n = 2 * 3 - 1;
        if (n > 10) {
            t(x=100);
        } elif (n == 5) {
            t(x=n);
        } else {
            t(x=0);
        }
    }
}
''')
    assert r.returncode == 0, r.stderr
    assert [j["params"] for j in r.job_by_task("t")] == [{"x": 5}]


def test_nested_parent_ids(run_pipe):
    r = run_pipe('''
task leaf {
    params: {}
    run: {
        echo leaf
    }
}
task mid {
    params: {}
    requires: {
        leaf();
    }
}
task main {
    params: {}
    requires: {
        mid();
    }
}
''')
    assert r.returncode == 0, r.stderr
    by_task = {j["task"]: j for j in r.jobs}
    assert by_task["main"]["job_id"] == 1
    assert by_task["mid"]["job_id"] == 2
    assert by_task["leaf"]["job_id"] == 3
    assert by_task["mid"]["parent"] == 1
    assert by_task["leaf"]["parent"] == 2
    assert [j["job_id"] for j in r.jobs] == [3, 2, 1]


# ---------------------------------------------------------------- errors

def _err(r, code, prefix):
    assert r.returncode == code, (r.returncode, r.stderr)
    assert r.stderr.strip().startswith(prefix), r.stderr


def test_syntax_error_pipe(run_pipe):
    r = run_pipe('task main { params: { \n run: { echo hi \n')
    _err(r, 2, "SYNTAX_ERROR:")


def test_syntax_error_toml(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        echo hi
    }
}
''', config_text='entry = = "main\n[env\n')
    _err(r, 2, "SYNTAX_ERROR:")


def test_syntax_error_default_before_required(run_pipe):
    r = run_pipe('''
task main {
    params: {
        a: int = 1;
        b: int
    }
    run: {
        echo hi
    }
}
''')
    _err(r, 2, "SYNTAX_ERROR:")


def test_syntax_error_multiline_success_without_return(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        echo hi
    }
    success: {
        check: {
            int x = 1;
        }
    }
}
''')
    _err(r, 2, "SYNTAX_ERROR:")


def test_invalid_undefined_task(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    requires: {
        nothere();
    }
}
''')
    _err(r, 3, "INVALID_PIPE:")


def test_invalid_circular(run_pipe):
    r = run_pipe('''
task a {
    params: {}
    requires: {
        b();
    }
}
task b {
    params: {}
    requires: {
        a();
    }
}
task main {
    params: {}
    requires: {
        a();
    }
}
''')
    _err(r, 3, "INVALID_PIPE:")


def test_invalid_recursive(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        echo hi
    }
    requires: {
        main();
    }
}
''')
    _err(r, 3, "INVALID_PIPE:")


def test_invalid_default_type_mismatch(run_pipe):
    r = run_pipe('''
task main {
    params: {
        x: int = "abc"
    }
    run: {
        echo hi
    }
}
''')
    _err(r, 3, "INVALID_PIPE:")


def test_invalid_missing_arg(run_pipe):
    r = run_pipe('''
task child {
    params: {
        x: int
    }
    run: {
        echo hi
    }
}
task main {
    params: {}
    requires: {
        child();
    }
}
''')
    _err(r, 3, "INVALID_PIPE:")


def test_invalid_entry_missing_arg(run_pipe):
    r = run_pipe('''
task A {
    params: {
        x: int
    }
    run: {
        echo hi
    }
}
''', config_text='entry = "A"\n')
    _err(r, 3, "INVALID_PIPE:")


def test_invalid_output_escapes_workspace(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        echo hi
    }
    output: "../../escaped"
}
''')
    _err(r, 3, "INVALID_PIPE:")
