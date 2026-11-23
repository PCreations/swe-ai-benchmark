"""QA round 1 (checkpoint 2): ttl strategy scenario failed with
`SYNTAX_ERROR:unexpected character '$' in value` (exit 2).

The cache block's values must accept `${...}` interpolations (task params,
workspace) just like other task fields, instead of rejecting `$` at parse time.
"""


def _work_jobs(r):
    return sorted((j for j in r.jobs if j["task"] == "work"), key=lambda j: j["job_id"])


def test_stale_ttl_from_param_interpolation(run_pipe):
    r = run_pipe("""
task work {
    params: {
        ttl: int
    }
    cache: {
        enabled: true
        strategy: "stale"
        ttl: { seconds: ${params.ttl} }
    }
    run: { echo "w" >> ${workspace}/work.log }
}
task main {
    params: {}
    requires: { work(3600); work(3600); }
}
""")
    assert r.returncode == 0, r.stderr
    wj = _work_jobs(r)
    assert [j["cache_hit"] for j in wj] == [False, True]
    assert (r.ws / "work.log").read_text() == "w\n"


def test_stale_ttl_quoted_param_interpolation(run_pipe):
    r = run_pipe("""
task work {
    params: {
        ttl: int
    }
    cache: {
        enabled: true
        strategy: "stale"
        ttl: { minutes: "${params.ttl}" }
    }
    run: { echo "w" >> ${workspace}/work.log }
}
task main {
    params: {}
    requires: { work(60); work(60); }
}
""")
    assert r.returncode == 0, r.stderr
    wj = _work_jobs(r)
    assert [j["cache_hit"] for j in wj] == [False, True]
    assert (r.ws / "work.log").read_text() == "w\n"


def test_cache_location_unquoted_workspace_interpolation(run_pipe):
    r = run_pipe("""
task work {
    params: {}
    cache: {
        enabled: true
        strategy: "stale"
        location: ${workspace}/my-cache
        ttl: { hours: 1 }
    }
    run: { echo "w" >> ${workspace}/work.log }
}
task main {
    params: {}
    requires: { work(); work(); }
}
""")
    assert r.returncode == 0, r.stderr
    wj = _work_jobs(r)
    assert [j["cache_hit"] for j in wj] == [False, True]
    assert (r.ws / "work.log").read_text() == "w\n"
    assert (r.ws / "my-cache").is_dir()
