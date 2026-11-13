"""Extra tests for CachedTask variants: validation and scoping."""


def test_variant_of_undefined_task_is_invalid(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    requires: {
        nope v = CachedTask(enabled=true);
        v();
    }
}
''')
    assert r.returncode != 0
    assert r.stderr.strip().startswith("INVALID_PIPE:"), r.stderr


def test_variant_without_base_cache_block(run_pipe):
    # A task with no cache block can still be cached through a variant.
    r = run_pipe('''
task t {
    params: {}
    run: {
        echo run >> ${workspace}/runs.txt
    }
}
task main {
    params: {}
    requires: {
        t v = CachedTask(enabled=true, strategy="stale", ttl.hours=1);
        v();
        v();
    }
}
''')
    assert r.returncode == 0, r.stderr
    assert (r.ws / "runs.txt").read_text().split() == ["run"]
    tj = [j for j in r.jobs if j["task"] == "t"]
    assert [j["cache_hit"] for j in tj] == [False, True]
    assert tj[0]["cache"]["ttl"] == {"hours": 1}
