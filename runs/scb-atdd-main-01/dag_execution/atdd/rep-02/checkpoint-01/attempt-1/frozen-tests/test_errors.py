"""Error handling: SYNTAX_ERROR (exit 2) and INVALID_PIPE (exit 3)."""


def assert_syntax_error(r):
    assert r.returncode == 2, (r.returncode, r.stderr)
    assert "SYNTAX_ERROR:" in r.stderr


def assert_invalid_pipe(r):
    assert r.returncode == 3, (r.returncode, r.stderr)
    assert "INVALID_PIPE:" in r.stderr


def test_pipe_syntax_error_unclosed_brace(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        echo "hi"
''')
    assert_syntax_error(r)


def test_pipe_syntax_error_garbage(run_pipe):
    r = run_pipe('this is not a pipeline @@@ {{{')
    assert_syntax_error(r)


def test_bad_toml_is_syntax_error(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        echo "hi"
    }
}
''', config_text='entry = = "main"\n[env\n')
    assert_syntax_error(r)


def test_default_before_non_default_is_syntax_error(run_pipe):
    r = run_pipe('''
task main {
    params: {
        a: int = 1;
        b: int;
    }
    run: {
        echo "hi"
    }
}
''')
    assert_syntax_error(r)


def test_multiline_success_without_return_is_syntax_error(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        echo "hi"
    }
    success: {
        check: {
            int x = 1;
        }
    }
}
''')
    assert_syntax_error(r)


def test_undefined_task_in_requires(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        echo "hi"
    }
    requires: {
        does_not_exist();
    }
}
''')
    assert_invalid_pipe(r)


def test_undefined_entry_task(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        echo "hi"
    }
}
''', config_text='entry = "nope"\n')
    assert_invalid_pipe(r)


def test_circular_dependency(run_pipe):
    r = run_pipe('''
task a {
    params: {}
    run: {
        echo "a"
    }
    requires: {
        b();
    }
}

task b {
    params: {}
    run: {
        echo "b"
    }
    requires: {
        a();
    }
}

task main {
    params: {}
    run: {
        echo "main"
    }
    requires: {
        a();
    }
}
''')
    assert_invalid_pipe(r)


def test_recursive_call_not_allowed(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        echo "main"
    }
    requires: {
        main();
    }
}
''')
    assert_invalid_pipe(r)


def test_default_type_mismatch(run_pipe):
    r = run_pipe('''
task main {
    params: {
        x: int = "hello"
    }
    run: {
        echo "hi"
    }
}
''')
    assert_invalid_pipe(r)


def test_missing_required_arg_in_requires(run_pipe):
    r = run_pipe('''
task child {
    params: {
        x: int
    }
    run: {
        echo "${params.x}"
    }
}

task main {
    params: {}
    run: {
        echo "main"
    }
    requires: {
        child();
    }
}
''')
    assert_invalid_pipe(r)


def test_missing_required_arg_on_entry(run_pipe):
    r = run_pipe('''
task main {
    params: {
        x: int
    }
    run: {
        echo "${params.x}"
    }
}
''')
    assert_invalid_pipe(r)


def test_arg_type_mismatch_in_call(run_pipe):
    r = run_pipe('''
task child {
    params: {
        x: int
    }
    run: {
        echo "${params.x}"
    }
}

task main {
    params: {}
    run: {
        echo "main"
    }
    requires: {
        child("not an int");
    }
}
''')
    assert_invalid_pipe(r)


def test_output_escaping_workspace(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        echo "hi"
    }
    output: "../../escaped"
}
''')
    assert_invalid_pipe(r)
