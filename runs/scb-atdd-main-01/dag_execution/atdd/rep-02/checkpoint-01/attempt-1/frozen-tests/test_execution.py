"""Behavioral tests for task execution, requires, success, params and config."""


def test_simple_main_runs_and_writes_job(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        echo "hi there"
    }
}
''')
    assert r.returncode == 0, r.stderr
    jobs = r.jobs
    assert len(jobs) == 1
    j = jobs[0]
    assert j["job_id"] == 1
    assert j["task"] == "main"
    assert j["parent"] is None
    assert j["exit_code"] == 0
    assert j["stdout"].strip() == "hi there"
    assert j["timed_out"] is False


def test_entry_failure_exit_code_1(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        echo "about to fail"
        exit 3
    }
}
''')
    assert r.returncode == 1
    j = r.jobs[0]
    assert j["exit_code"] == 3
    events = [(e["event"], e["job_id"]) for e in r.events]
    assert ("TASK_FAILED", 1) in events
    assert ("TASK_COMPLETED", 1) not in events


def test_run_executes_in_workspace(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        echo "content" > made_here.txt
    }
}
''')
    assert r.returncode == 0, r.stderr
    assert (r.workspace / "made_here.txt").read_text().strip() == "content"


def test_stdout_and_stderr_only_from_run(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        echo "out-line"
        echo "err-line" 1>&2
    }
}
''')
    assert r.returncode == 0, r.stderr
    j = r.jobs[0]
    assert j["stdout"] == "out-line\n"
    assert j["stderr"] == "err-line\n"


def test_unicode_quote_cleanup(run_pipe):
    r = run_pipe(r'''
task main {
    params: {}
    run: {
        printf 'a\342\200\230b\n'
    }
}
''')
    assert r.returncode == 0, r.stderr
    assert r.jobs[0]["stdout"] == "a'b\n"


def test_timeout_sets_124_and_timed_out(run_pipe):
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
    assert j["exit_code"] == 124
    assert j["timed_out"] is True


def test_success_criteria_false_fails_task(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        echo "nope"
    }
    success: {
        has_yes: contains(stdout, "Yes!")
    }
}
''')
    assert r.returncode == 1
    j = r.jobs[0]
    assert j["exit_code"] == 0
    assert j["success"] == {"has_yes": False}


def test_success_criteria_true_passes(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        echo "Yes!" > ${workspace}/results.txt
        echo "Yes! indeed"
    }
    success: {
        file_has: contains("results.txt", "Yes!")
        out_has: contains(stdout, "Yes!")
        file_there: exists("results.txt")
    }
}
''')
    assert r.returncode == 0, r.stderr
    assert r.jobs[0]["success"] == {"file_has": True, "out_has": True,
                                    "file_there": True}


def test_multiline_success_with_return(run_pipe):
    r = run_pipe('''
task main {
    params: {
        n: int = 3
    }
    run: {
        for i in 0 1 2; do touch ${workspace}/result_$i; done
    }
    success: {
        files_exist: {
            for (int i=0; i < ${params.n}; i++) {
                if (!exists("result_" % i)) {
                    return FALSE;
                }
            }
            return TRUE;
        }
    }
}
''')
    assert r.returncode == 0, r.stderr
    j = r.jobs[0]
    assert j["success"] == {"files_exist": True}
    assert j["params"] == {"n": 3}


def test_multiline_success_with_return_false(run_pipe):
    r = run_pipe('''
task main {
    params: {
        n: int = 3
    }
    run: {
        touch ${workspace}/result_0
    }
    success: {
        files_exist: {
            for (int i=0; i < ${params.n}; i++) {
                if (!exists("result_" % i)) {
                    return FALSE;
                }
            }
            return TRUE;
        }
    }
}
''')
    assert r.returncode == 1
    assert r.jobs[0]["success"] == {"files_exist": False}


def test_requires_for_loop_spawns_jobs_in_order(run_pipe):
    r = run_pipe('''
task child {
    params: {
        x: int
    }
    run: {
        echo "${params.x}" >> ${workspace}/order.txt
    }
}

task main {
    params: {
        procs: int = 3
    }
    run: {
        echo "done"
    }
    requires: {
        for (int i=0; i < ${params.procs}; i++) {
            child(x=i);
        }
    }
}
''')
    assert r.returncode == 0, r.stderr
    jobs = r.jobs
    assert [j["job_id"] for j in jobs] == [2, 3, 4, 1]
    assert [j["params"] for j in jobs[:3]] == [{"x": 0}, {"x": 1}, {"x": 2}]
    assert all(j["parent"] == 1 for j in jobs[:3])
    assert (r.workspace / "order.txt").read_text() == "0\n1\n2\n"


def test_requires_failure_stops_execution(run_pipe):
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
        touch ${workspace}/good_ran
    }
}

task main {
    params: {}
    run: {
        touch ${workspace}/main_ran
    }
    requires: {
        bad();
        good();
    }
}
''')
    assert r.returncode == 1
    assert not (r.workspace / "good_ran").exists()
    assert not (r.workspace / "main_ran").exists()
    tasks = [j["task"] for j in r.jobs]
    assert "good" not in tasks
    assert "bad" in tasks
    events = [(e["event"], e["job_id"]) for e in r.events]
    assert ("TASK_FAILED", 1) in events
    assert ("TASK_RUNNING", 1) not in events


def test_fail_of_passing_task_fails_parent(run_pipe):
    r = run_pipe('''
task good {
    params: {}
    run: {
        echo ok
    }
}

task main {
    params: {}
    run: {
        touch ${workspace}/main_ran
    }
    requires: {
        fail(good());
    }
}
''')
    assert r.returncode == 1
    assert not (r.workspace / "main_ran").exists()


def test_task_with_only_requires(run_pipe):
    r = run_pipe('''
task child {
    params: {}
    run: {
        touch ${workspace}/child_ran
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
    assert (r.workspace / "child_ran").exists()


def test_param_types_and_defaults(run_pipe):
    r = run_pipe('''
task main {
    params: {
        s: string = "abc";
        i: int = 4;
        f: float = 1.5;
        b: bool = TRUE;
        xs: list[int] = [1, 2, 3];
    }
    run: {
        echo "${params.s}-${params.i}"
    }
}
''')
    assert r.returncode == 0, r.stderr
    j = r.jobs[0]
    assert j["params"] == {"s": "abc", "i": 4, "f": 1.5, "b": True,
                           "xs": [1, 2, 3]}
    assert j["stdout"].strip() == "abc-4"


def test_config_entry_with_args(run_pipe):
    r = run_pipe('''
task A {
    params: {
        x: int;
        y: int = 0;
    }
    run: {
        echo "${params.x} ${params.y}"
    }
}
''', config_text='entry = "A(1, y=2)"\n')
    assert r.returncode == 0, r.stderr
    j = r.jobs[0]
    assert j["task"] == "A"
    assert j["params"] == {"x": 1, "y": 2}
    assert j["parent"] is None
    assert j["stdout"].strip() == "1 2"


def test_config_entry_name_only(run_pipe):
    r = run_pipe('''
task other {
    params: {}
    run: {
        echo "other ran"
    }
}

task main {
    params: {}
    run: {
        exit 1
    }
}
''', config_text='entry = "other"\n')
    assert r.returncode == 0, r.stderr
    assert [j["task"] for j in r.jobs] == ["other"]


def test_config_env_available_in_run(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        echo "$MY_VAR"
    }
}
''', config_text='[env]\nMY_VAR = "from-config"\n')
    assert r.returncode == 0, r.stderr
    assert r.jobs[0]["stdout"].strip() == "from-config"


def test_output_field_recorded(run_pipe):
    r = run_pipe('''
task main {
    params: {
        x: int = 7
    }
    run: {
        echo "x"
    }
    output: "task_${params.x}"
}
''')
    assert r.returncode == 0, r.stderr
    assert r.jobs[0]["output"] == "task_7"
