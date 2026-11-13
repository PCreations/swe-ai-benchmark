"""Additional CachedTask(...) checks."""

PIPE = r'''
task work {
    params: { n: int }
    cache: {
        enabled: true
        strategy: "always"
    }
    run: {
        echo "${params.n}" >> ${workspace}/runs.log
    }
}

task main {
    params: {}
    requires: {
        %s
    }
    run: {
        echo done
    }
}
'''


def test_unknown_base_task_is_invalid_pipe(run_pipe):
    r = run_pipe(PIPE % 'nosuch v = CachedTask(enabled=false)\n v(1);')
    assert r.returncode == 3, r.stderr
    assert r.stderr.startswith("INVALID_PIPE:")


def test_disabled_variant_in_loop_leaves_base_cache_intact(run_pipe):
    r = run_pipe(PIPE % '''
        work w = CachedTask(enabled=false, strategy="content")
        for (int i = 0; i < 2; i++) {
            w(1);
        }
        work(1);
        work(1);
''')
    assert r.returncode == 0, r.stderr
    assert (r.workspace / "runs.log").read_text().split() == ["1", "1", "1"]
    hits = [j.get("cache_hit") for j in r.jobs if j["task"] == "work"]
    assert hits == [None, None, False, True]
