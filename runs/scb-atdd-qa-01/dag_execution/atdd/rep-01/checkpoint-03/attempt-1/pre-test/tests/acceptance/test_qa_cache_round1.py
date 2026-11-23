"""QA round 1 (cache checkpoint): the 'ttl strategy' scenario failed with
SYNTAX_ERROR:expected ',' or ']' -- list literals in task fields (inputs,
cache key lists) must accept the same loose separators as other blocks
(newline-separated items) and unquoted interpolated paths."""


def _jobs(r, name):
    return sorted((j for j in r.jobs() if j["task"] == name), key=lambda j: j["job_id"])


def _count(r, fname="count.txt"):
    p = r.ws_dir / fname
    return len(p.read_text().splitlines()) if p.exists() else 0


TTL_PIPE = r'''
task reader {
    params: {
        tag: string
    }
    inputs: [
        %s
    ]
    cache: {
        enabled: true
        strategy: "stale"
        ttl: {
            seconds: 1
        }
    }
    run: {
        echo "ran" >> ${workspace}/count.txt;
        cat ${workspace}/data.txt;
    }
}

task pause {
    run: { sleep 3; }
}

task main {
    requires: {
        reader("a");
        reader("a");
        pause();
        reader("a");
    }
}
'''


def _prepare(run_pipe, tmp_path, inputs_text):
    ws = tmp_path / "ws"
    ws.mkdir(exist_ok=True)
    (ws / "data.txt").write_text("one\n")
    (ws / "other.txt").write_text("two\n")
    return run_pipe(TTL_PIPE % inputs_text)


def test_ttl_strategy_newline_separated_inputs(run_pipe, tmp_path):
    r = _prepare(run_pipe, tmp_path, '"data.txt"\n        "other.txt"')
    assert r.returncode == 0, (r.returncode, r.stderr)
    jobs = _jobs(r, "reader")
    assert [j["cache_hit"] for j in jobs] == [False, True, False]
    assert _count(r) == 2
    assert len(jobs[0]["inputs"]) == 2


def test_ttl_strategy_unquoted_interpolated_inputs(run_pipe, tmp_path):
    r = _prepare(run_pipe, tmp_path, '${workspace}/data.txt')
    assert r.returncode == 0, (r.returncode, r.stderr)
    jobs = _jobs(r, "reader")
    assert [j["cache_hit"] for j in jobs] == [False, True, False]
    assert _count(r) == 2
    assert str(jobs[0]["inputs"][0]).endswith("data.txt")


def test_cache_key_include_newline_separated(run_pipe):
    pipe = r'''
task work {
    params: {
        a: int
        b: int
        c: int
    }
    cache: {
        enabled: true
        strategy: "stale"
        ttl: { days: 1 }
        key: {
            include: [
                "a"
                "b"
            ]
        }
    }
    run: { echo "ran" >> ${workspace}/count.txt; }
}
task main {
    requires: { work(1, 2, 3); work(1, 2, 4); work(1, 5, 3); }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 0, (r.returncode, r.stderr)
    assert [j["cache_hit"] for j in _jobs(r, "work")] == [False, True, False]
    assert _count(r) == 2
