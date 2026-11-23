"""Acceptance tests reproducing QA round 1 failures."""


def test_nested_output_dirs_are_relative_to_parent(run_pipe):
    """A task's output is relative to its parent's cwd; the recorded output
    path must reflect that nesting (relative to the workspace)."""
    r = run_pipe("""
task A {
    params: {}
    run: { echo "a" > a.txt }
    output: "A"
}
task B {
    params: {}
    run: { echo "b" > b.txt }
    requires: { A(); }
    output: "B"
}
task main {
    params: {}
    run: { echo "m" }
    requires: { B(); }
}
""")
    assert r.returncode == 0, r.stderr
    assert (r.ws / "B" / "A" / "a.txt").is_file()
    assert (r.ws / "B" / "b.txt").is_file()
    outputs = {j["task"]: j["output"] for j in r.jobs}
    assert outputs["B"] == "B"
    assert outputs["A"] == "B/A", outputs
    assert outputs["main"] is None


def test_int_modulo_arithmetic(run_pipe):
    """`%` between two ints is arithmetic modulo, so it can be assigned to an int."""
    r = run_pipe("""
task main {
    params: {}
    run: { echo "ok" }
    success: {
        arith: {
            int mod = 10 % 3;
            int add = 2 + 3;
            int mul = 4 * 5;
            int sub = 9 - 4;
            if (mod == 1 && add == 5 && mul == 20 && sub == 5) {
                return TRUE;
            }
            return FALSE;
        }
    }
}
""")
    assert r.returncode == 0, r.stderr
    assert r.job(1)["success"] == {"arith": True}


def test_string_concat_still_works_with_percent(run_pipe):
    """`%` with a string operand remains string concatenation."""
    r = run_pipe("""
task main {
    params: {}
    run: { echo "ok" > file_1 }
    success: {
        concat: exists("file_" % 1)
    }
}
""")
    assert r.returncode == 0, r.stderr
    assert r.job(1)["success"] == {"concat": True}
