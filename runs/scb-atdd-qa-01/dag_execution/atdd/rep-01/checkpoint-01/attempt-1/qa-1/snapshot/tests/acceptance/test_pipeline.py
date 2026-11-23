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


def job_by_id(jobs, jid):
    return next(j for j in jobs if j["job_id"] == jid)


# ---------------------------------------------------------------- example

def test_example_exit_code_and_workspace(run_pipe):
    r = run_pipe(EXAMPLE)
    assert r.returncode == 0, r.stderr
    assert (r.ws_dir / "results.txt").read_text() == "1\n2\n"


def test_example_jobs_jsonl(run_pipe):
    r = run_pipe(EXAMPLE)
    jobs = r.jobs()
    assert [j["job_id"] for j in jobs] == [2, 3, 4, 5, 1]
    assert [j["task"] for j in jobs] == ["readResults_", "echo_hello", "echo_hello", "readResults_", "main"]
    assert [j["params"] for j in jobs] == [{}, {"x": 1}, {"x": 2}, {}, {}]
    assert [j["parent"] for j in jobs] == [1, 1, 1, 1, None]
    assert [j["output"] for j in jobs] == [None, "task_1", "task_2", None, None]
    assert [j["exit_code"] for j in jobs] == [1, 0, 0, 0, 0]
    assert [j["timed_out"] for j in jobs] == [False] * 5
    assert jobs[0]["success"] == {"results_file": False, "stdout": False}
    assert jobs[1]["success"] == {}
    assert jobs[3]["success"] == {"results_file": True, "stdout": True}
    assert jobs[4]["success"] == {}
    assert "No such file" in jobs[0]["stderr"]
    assert jobs[3]["stdout"] == "1\n2\n"
    assert jobs[3]["stderr"] == ""
    assert "Finished." in jobs[4]["stdout"]
    for j in jobs:
        for key in ("job_id", "task", "params", "stdout", "stderr", "timed_out",
                    "success", "output", "exit_code", "parent", "duration"):
            assert key in j
        assert isinstance(j["duration"], (int, float))
        assert j["duration"] >= 0


def test_example_stdout_events(run_pipe):
    r = run_pipe(EXAMPLE)
    evs = r.events()
    for e in evs:
        assert "event" in e and "job_id" in e
        assert e["event"] in ("TASK_STARTED", "TASK_RUNNING", "TASK_COMPLETED", "TASK_FAILED")
    seq = [(e["event"], e["job_id"]) for e in evs]
    assert seq == [
        ("TASK_STARTED", 1),
        ("TASK_STARTED", 2), ("TASK_RUNNING", 2), ("TASK_FAILED", 2),
        ("TASK_STARTED", 3), ("TASK_RUNNING", 3), ("TASK_COMPLETED", 3),
        ("TASK_STARTED", 4), ("TASK_RUNNING", 4), ("TASK_COMPLETED", 4),
        ("TASK_STARTED", 5), ("TASK_RUNNING", 5), ("TASK_COMPLETED", 5),
        ("TASK_RUNNING", 1), ("TASK_COMPLETED", 1),
    ]


# ---------------------------------------------------------------- basics

def test_simple_main_success(run_pipe):
    r = run_pipe('task main {\n params: {}\n run: {\n echo "hi there"\n }\n}\n')
    assert r.returncode == 0, r.stderr
    jobs = r.jobs()
    assert len(jobs) == 1
    j = jobs[0]
    assert j["job_id"] == 1 and j["task"] == "main" and j["parent"] is None
    assert j["stdout"].strip() == "hi there"
    assert j["exit_code"] == 0
    assert j["success"] == {}
    assert j["output"] is None


def test_entry_failure_exit_1(run_pipe):
    r = run_pipe('task main {\n params: {}\n run: {\n exit 3\n }\n}\n')
    assert r.returncode == 1
    jobs = r.jobs()
    assert jobs[-1]["exit_code"] == 3
    assert any(e["event"] == "TASK_FAILED" and e["job_id"] == 1 for e in r.events())


def test_stderr_captured_separately(run_pipe):
    r = run_pipe('task main {\n params: {}\n run: {\n echo out\n echo err 1>&2\n }\n}\n')
    assert r.returncode == 0
    j = r.jobs()[0]
    assert j["stdout"].strip() == "out"
    assert j["stderr"].strip() == "err"


def test_unicode_quote_cleanup(run_pipe):
    r = run_pipe("task main {\n params: {}\n run: {\n printf '\\342\\200\\230x'\n }\n}\n")
    assert r.returncode == 0, r.stderr
    j = r.jobs()[0]
    assert j["stdout"] == "'x"


def test_comment_in_task(run_pipe):
    r = run_pipe('task main {\n // a comment here\n params: {}\n run: {\n echo ok\n }\n}\n')
    assert r.returncode == 0, r.stderr
    assert r.jobs()[0]["stdout"].strip() == "ok"


def test_run_cwd_is_workspace(run_pipe):
    r = run_pipe('task main {\n params: {}\n run: {\n echo data > made.txt\n }\n}\n')
    assert r.returncode == 0, r.stderr
    assert (r.ws_dir / "made.txt").read_text().strip() == "data"


def test_workspace_resolution(run_pipe):
    r = run_pipe('task main {\n params: {}\n run: {\n echo "${workspace}"\n }\n}\n')
    assert r.returncode == 0, r.stderr
    out = r.jobs()[0]["stdout"].strip()
    from pathlib import Path
    assert Path(out).resolve() == r.ws_dir.resolve()


# ---------------------------------------------------------------- params

def test_params_resolution_and_defaults(run_pipe):
    pipe = '''
task A {
    params: { name: string; n: int = 7; f: float = 1.5; b: bool = TRUE }
    run: {
        echo "N=${params.name}"
    }
}
task main {
    params: {}
    requires: {
        A("bob");
    }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 0, r.stderr
    jobs = r.jobs()
    a = next(j for j in jobs if j["task"] == "A")
    assert a["params"] == {"name": "bob", "n": 7, "f": 1.5, "b": True}
    assert a["stdout"].strip() == "N=bob"
    assert a["parent"] == 1


def test_list_param(run_pipe):
    pipe = '''
task A {
    params: { xs: list[int] = [1, 2, 3] }
    run: { echo hi }
}
task main {
    params: {}
    requires: { A(); }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 0, r.stderr
    a = next(j for j in r.jobs() if j["task"] == "A")
    assert a["params"] == {"xs": [1, 2, 3]}


def test_keyword_args(run_pipe):
    pipe = '''
task A {
    params: { x: int; y: string = "d" }
    run: { echo "${params.x}-${params.y}" }
}
task main {
    params: {}
    requires: { A(y="z", x=4); }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 0, r.stderr
    a = next(j for j in r.jobs() if j["task"] == "A")
    assert a["params"] == {"x": 4, "y": "z"}
    assert a["stdout"].strip() == "4-z"


def test_default_after_nondefault_is_syntax_error(run_pipe):
    pipe = '''
task main {
    params: { a: int = 1; b: int }
    run: { echo hi }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 2
    assert r.stderr.startswith("SYNTAX_ERROR:")


def test_default_type_mismatch_invalid(run_pipe):
    pipe = '''
task main {
    params: { a: int = "hello" }
    run: { echo hi }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 3
    assert r.stderr.startswith("INVALID_PIPE:")


def test_call_arg_type_mismatch_invalid(run_pipe):
    pipe = '''
task A {
    params: { x: int }
    run: { echo hi }
}
task main {
    params: {}
    requires: { A("notint"); }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 3
    assert r.stderr.startswith("INVALID_PIPE:")


def test_missing_arg_invalid(run_pipe):
    pipe = '''
task A {
    params: { x: int }
    run: { echo hi }
}
task main {
    params: {}
    requires: { A(); }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 3
    assert r.stderr.startswith("INVALID_PIPE:")


def test_env_default_cast(run_pipe):
    pipe = '''
task main {
    params: { n: int = $NUM; b: bool = $FLAG; f: float = $NUM }
    run: { echo "${params.n}" }
}
'''
    r = run_pipe(pipe, config_text='[env]\nNUM = "1"\nFLAG = "1"\n')
    assert r.returncode == 0, r.stderr
    j = r.jobs()[0]
    assert j["params"] == {"n": 1, "b": True, "f": 1.0}


# ---------------------------------------------------------------- errors

def test_syntax_error_pipe(run_pipe):
    r = run_pipe('task main {\n params: {}\n run: {\n echo hi\n }\n')
    assert r.returncode == 2
    assert r.stderr.startswith("SYNTAX_ERROR:")


def test_syntax_error_toml(run_pipe):
    r = run_pipe('task main {\n params: {}\n run: { echo hi }\n}\n', config_text="entry = = \n[[[")
    assert r.returncode == 2
    assert r.stderr.startswith("SYNTAX_ERROR:")


def test_undefined_task_invalid(run_pipe):
    pipe = '''
task main {
    params: {}
    requires: { nope(); }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 3
    assert r.stderr.startswith("INVALID_PIPE:")


def test_undefined_entry_invalid(run_pipe):
    r = run_pipe('task other {\n params: {}\n run: { echo hi }\n}\n')
    assert r.returncode == 3
    assert r.stderr.startswith("INVALID_PIPE:")


def test_circular_dependency_invalid(run_pipe):
    pipe = '''
task A {
    params: {}
    requires: { B(); }
}
task B {
    params: {}
    requires: { A(); }
}
task main {
    params: {}
    requires: { A(); }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 3
    assert r.stderr.startswith("INVALID_PIPE:")


def test_self_recursion_invalid(run_pipe):
    pipe = '''
task main {
    params: {}
    run: { echo hi }
    requires: { main(); }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 3
    assert r.stderr.startswith("INVALID_PIPE:")


def test_output_escaping_workspace_invalid(run_pipe):
    pipe = '''
task main {
    params: {}
    run: { echo hi }
    output: "${workspace}/../../escaped"
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 3
    assert r.stderr.startswith("INVALID_PIPE:")


def test_task_without_run_or_requires_invalid(run_pipe):
    r = run_pipe('task main {\n params: {}\n output: "x"\n}\n')
    assert r.returncode in (2, 3)
    assert r.stderr.startswith(("SYNTAX_ERROR:", "INVALID_PIPE:"))


# ---------------------------------------------------------------- config

def test_config_entry_with_args(run_pipe):
    pipe = '''
task A {
    params: { x: int; y: int = 0 }
    run: { echo "${params.x}" }
}
'''
    r = run_pipe(pipe, config_text='entry = "A(1, y=2)"\n')
    assert r.returncode == 0, r.stderr
    jobs = r.jobs()
    assert len(jobs) == 1
    assert jobs[0]["task"] == "A"
    assert jobs[0]["job_id"] == 1
    assert jobs[0]["params"] == {"x": 1, "y": 2}
    assert jobs[0]["stdout"].strip() == "1"


def test_config_entry_name_only(run_pipe):
    pipe = 'task B {\n params: {}\n run: { echo bee }\n}\n'
    r = run_pipe(pipe, config_text='entry = "B"\n')
    assert r.returncode == 0, r.stderr
    assert r.jobs()[0]["task"] == "B"


def test_config_env_in_run(run_pipe):
    pipe = 'task main {\n params: {}\n run: { echo "v=$MYVAR" }\n}\n'
    r = run_pipe(pipe, config_text='[env]\nMYVAR = "zork"\n')
    assert r.returncode == 0, r.stderr
    assert r.jobs()[0]["stdout"].strip() == "v=zork"


def test_config_env_in_expression(run_pipe):
    pipe = '''
task main {
    params: {}
    run: { echo "zork" }
    success: { ok: contains(stdout, $MYVAR) }
}
'''
    r = run_pipe(pipe, config_text='[env]\nMYVAR = "zork"\n')
    assert r.returncode == 0, r.stderr
    assert r.jobs()[0]["success"] == {"ok": True}


def test_clean_cwd(run_pipe, tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "stale.txt").write_text("old")
    r = run_pipe('task main {\n params: {}\n run: { echo hi }\n}\n', config_text="clean_cwd = true\n")
    assert r.returncode == 0, r.stderr
    assert not (ws / "stale.txt").exists()


def test_no_clean_cwd_by_default(run_pipe, tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "stale.txt").write_text("old")
    r = run_pipe('task main {\n params: {}\n run: { echo hi }\n}\n')
    assert r.returncode == 0, r.stderr
    assert (ws / "stale.txt").read_text() == "old"


# ---------------------------------------------------------------- success

def test_success_false_fails_task(run_pipe):
    pipe = '''
task main {
    params: {}
    run: { echo hello }
    success: { has: contains(stdout, "goodbye") }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 1
    j = r.jobs()[0]
    assert j["exit_code"] == 0
    assert j["success"] == {"has": False}


def test_success_regex_and_equals_exit(run_pipe):
    pipe = '''
task main {
    params: {}
    run: { echo "value 42" }
    success: {
        rx: contains(stdout, "value [0-9]+")
        code: equals(exit code, 0)
    }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 0, r.stderr
    assert r.jobs()[0]["success"] == {"rx": True, "code": True}


def test_success_multiline_for_loop(run_pipe):
    pipe = '''
task main {
    params: { procs: int = 3 }
    run: {
        for i in 0 1 2; do echo x > result_$i; done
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
    }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 0, r.stderr
    assert r.jobs()[0]["success"] == {"files_exist": True}


def test_success_multiline_false(run_pipe):
    pipe = '''
task main {
    params: {}
    run: { echo hi }
    success: {
        chk: {
            int total = 0;
            int i = 0;
            while (i < 5) {
                i = i + 1;
                if (i == 2) { continue; }
                if (i == 4) { break; }
                total = total + i;
            }
            return total == 100;
        }
    }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 1
    assert r.jobs()[0]["success"] == {"chk": False}


def test_success_multiline_computation_true(run_pipe):
    pipe = '''
task main {
    params: {}
    run: { echo hi }
    success: {
        chk: {
            int total = 0;
            int i = 0;
            while (i < 5) {
                i = i + 1;
                if (i == 2) { continue; }
                if (i == 4) { break; }
                total = total + i;
            }
            list[int] arr = [10, 20, 30];
            string s = "a" % total;
            if (total == 4) {
                if (len(arr) == 3) {
                    return arr[1] == 20;
                }
                return FALSE;
            } elif (total == 5) {
                return FALSE;
            } else {
                return FALSE;
            }
        }
    }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 0, r.stderr
    assert r.jobs()[0]["success"] == {"chk": True}


def test_success_multiline_without_return_syntax_error(run_pipe):
    pipe = '''
task main {
    params: {}
    run: { echo hi }
    success: {
        chk: {
            int x = 1;
        }
    }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 2
    assert r.stderr.startswith("SYNTAX_ERROR:")


def test_empty_success(run_pipe):
    r = run_pipe('task main {\n params: {}\n run: { echo hi }\n success: {}\n}\n')
    assert r.returncode == 0, r.stderr
    assert r.jobs()[0]["success"] == {}


def test_equals_file_content(run_pipe):
    pipe = r'''
task main {
    params: {}
    run: { printf 'a\nb\n' > f.txt }
    success: { same: equals("f.txt", "a\nb\n") }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 0, r.stderr
    assert r.jobs()[0]["success"] == {"same": True}


# ---------------------------------------------------------------- timeout

def test_timeout(run_pipe):
    pipe = '''
task main {
    params: {}
    run: { sleep 10 }
    timeout: 0.5
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 1
    j = r.jobs()[0]
    assert j["timed_out"] is True
    assert j["exit_code"] == 124
    assert j["duration"] < 9


# ---------------------------------------------------------------- requires

def test_requires_failure_stops_and_skips_run(run_pipe):
    pipe = '''
task A {
    params: {}
    run: { exit 1 }
}
task B {
    params: {}
    run: { echo b > b_ran.txt }
}
task main {
    params: {}
    run: { echo m > main_ran.txt }
    requires: {
        A();
        B();
    }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 1
    tasks = [j["task"] for j in r.jobs()]
    assert "B" not in tasks
    assert not (r.ws_dir / "b_ran.txt").exists()
    assert not (r.ws_dir / "main_ran.txt").exists()
    evs = r.events()
    assert ("TASK_FAILED", 1) in [(e["event"], e["job_id"]) for e in evs]


def test_requires_fail_of_passing_task_fails(run_pipe):
    pipe = '''
task A {
    params: {}
    run: { echo ok }
}
task main {
    params: {}
    run: { echo m > main_ran.txt }
    requires: { fail(A()); }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 1
    assert not (r.ws_dir / "main_ran.txt").exists()


def test_requires_only_task(run_pipe):
    pipe = '''
task A {
    params: { x: int }
    run: { echo "${params.x}" >> ${workspace}/log.txt }
}
task main {
    params: { n: int = 3 }
    requires: {
        for (int i = 0; i < ${params.n}; i++) {
            A(x=i);
        }
    }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 0, r.stderr
    assert (r.ws_dir / "log.txt").read_text() == "0\n1\n2\n"
    jobs = r.jobs()
    assert [j["job_id"] for j in jobs] == [2, 3, 4, 1]
    assert [j["params"] for j in jobs[:3]] == [{"x": 0}, {"x": 1}, {"x": 2}]
    assert jobs[-1]["task"] == "main"


def test_requires_if_branch(run_pipe):
    pipe = '''
task A {
    params: { tag: string }
    run: { echo "${params.tag}" >> ${workspace}/log.txt }
}
task main {
    params: { mode: int = 2 }
    run: { echo done }
    requires: {
        if (${params.mode} == 1) {
            A("one");
        } elif (${params.mode} == 2) {
            A("two");
        } else {
            A("other");
        }
    }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 0, r.stderr
    assert (r.ws_dir / "log.txt").read_text() == "two\n"


def test_nested_parent_ids(run_pipe):
    pipe = '''
task C {
    params: {}
    run: { echo c }
}
task B {
    params: {}
    run: { echo b }
    requires: { C(); }
}
task main {
    params: {}
    run: { echo m }
    requires: { B(); }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 0, r.stderr
    jobs = r.jobs()
    assert [(j["job_id"], j["task"], j["parent"]) for j in jobs] == [
        (3, "C", 2), (2, "B", 1), (1, "main", None)]


def test_run_after_requires(run_pipe):
    pipe = '''
task A {
    params: {}
    run: { echo a >> ${workspace}/order.txt }
}
task main {
    params: {}
    run: { echo main >> order.txt }
    requires: { A(); }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 0, r.stderr
    assert (r.ws_dir / "order.txt").read_text() == "a\nmain\n"


# ---------------------------------------------------------------- output

def test_output_dir_field_resolved(run_pipe):
    pipe = '''
task A {
    params: { x: int }
    run: { echo hi }
    output: "out_${params.x}"
}
task main {
    params: {}
    requires: { A(5); }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 0, r.stderr
    a = next(j for j in r.jobs() if j["task"] == "A")
    assert a["output"] == "out_5"


def test_unquoted_workspace_output_sets_cwd(run_pipe):
    pipe = '''
task main {
    params: {}
    run: { echo hi > here.txt }
    output: ${workspace}/sub
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 0, r.stderr
    assert (r.ws_dir / "sub" / "here.txt").read_text().strip() == "hi"
