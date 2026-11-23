"""Acceptance tests reproducing QA round 1 failures."""


NESTED_OUTPUT = '''
task A {
    params: {}
    run: { echo a > a.txt }
    output: "A"
}
task B {
    params: {}
    run: { echo b > b.txt }
    requires: { A(); }
    output: "B"
}
task main {
    params: {}
    requires: { B(); }
}
'''


def test_nested_output_is_relative_to_parent_cwd(run_pipe):
    r = run_pipe(NESTED_OUTPUT)
    assert r.returncode == 0, r.stderr
    jobs = r.jobs()
    a_outputs = {j["output"] for j in jobs if j["task"] == "A"}
    b_outputs = {j["output"] for j in jobs if j["task"] == "B"}
    assert b_outputs == {"B"}
    assert "B/A" in a_outputs, a_outputs
    assert (r.ws_dir / "B" / "A" / "a.txt").read_text().strip() == "a"
    assert (r.ws_dir / "B" / "b.txt").read_text().strip() == "b"


def test_nested_output_entry_child_is_relative_to_workspace(run_pipe):
    pipe = '''
task A {
    params: {}
    run: { echo a > a.txt }
    output: "A"
}
task main {
    params: {}
    requires: { A(); }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 0, r.stderr
    a = next(j for j in r.jobs() if j["task"] == "A")
    assert a["output"] == "A"


ARITH = '''
task Calculate {
    params: { x: int }
    run: { echo "${params.x}" }
}
task main {
    params: { a: int = 10 }
    requires: {
        Calculate(${params.a} + 2);
        Calculate(${params.a} - 3);
        Calculate(${params.a} * 4);
        Calculate(${params.a} % 3);
        int m = 17 % 5;
        Calculate(m);
        Calculate((${params.a} + 2) * 3 % 7);
    }
}
'''


def test_arithmetic_ops_including_modulo(run_pipe):
    r = run_pipe(ARITH)
    assert r.returncode == 0, r.stderr
    calcs = [j for j in r.jobs() if j["task"] == "Calculate"]
    assert [j["params"]["x"] for j in calcs] == [12, 7, 40, 1, 2, 1]
    assert [j["stdout"].strip() for j in calcs] == ["12", "7", "40", "1", "2", "1"]


def test_percent_still_concatenates_strings(run_pipe):
    pipe = '''
task Show {
    params: { s: string }
    run: { echo "${params.s}" }
}
task main {
    params: {}
    requires: {
        Show("res_" % 3);
    }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 0, r.stderr
    show = next(j for j in r.jobs() if j["task"] == "Show")
    assert show["params"]["s"] == "res_3"
