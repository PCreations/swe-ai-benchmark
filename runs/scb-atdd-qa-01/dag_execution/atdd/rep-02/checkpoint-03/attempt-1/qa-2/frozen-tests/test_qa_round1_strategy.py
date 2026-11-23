"""QA round 1 (checkpoint 3): strategy override via `CachedTask(strategy=...)`.

QA observed `{'CACHE_CHECK': 3, 'CACHE_HIT': 1, 'CACHE_MISS': 2}` where at
least 2 hits were expected. Reproduction: the spec's own example task
`build_module` (whose run writes its declared input `${params.module}.o`) with
its strategy overridden to "content", called three times with identical
params. After the first run nothing changes any more, so the 2nd and 3rd
calls must both be cache hits. The current code computes the content hash
before the first run (input missing), so the 2nd call misses.
"""
import collections

BUILD_MODULE = """
task build_module {
    params: {
        module: string
    }
    inputs: [
        ${params.module}.o
    ]
    cache: {
        enabled: true
        strategy: "stale"
        ttl: {
            seconds: 1
        }
    }
    run: {
        echo "Contents" > ${params.module}.o;
        echo "${params.module}" >> ${workspace}/builds.log;
    }
}
"""


def _main(body):
    return "\ntask main {\n    params: {}\n    requires: {\n" + body + "\n    }\n}\n"


def _cache_counts(r):
    return collections.Counter(e["event"] for e in r.events
                               if e["event"] in ("CACHE_CHECK", "CACHE_HIT", "CACHE_MISS"))


def test_content_strategy_override_hits_after_task_writes_its_own_input(run_pipe):
    r = run_pipe(BUILD_MODULE + _main("""
        build_module content_module = CachedTask(strategy="content");
        content_module(module="m");
        content_module(module="m");
        content_module(module="m");
"""))
    assert r.returncode == 0, (r.stdout, r.stderr)
    counts = _cache_counts(r)
    assert counts["CACHE_CHECK"] == 3, counts
    assert counts["CACHE_HIT"] >= 2, counts
    jobs = sorted((j for j in r.jobs if j["task"] == "build_module"), key=lambda j: j["job_id"])
    assert [j["cache"]["strategy"] for j in jobs] == ["content"] * 3
    assert [j["cache_hit"] for j in jobs] == [False, True, True]
    assert (r.ws / "builds.log").read_text() == "m\n"


def test_content_strategy_override_still_misses_when_input_changes_externally(run_pipe):
    # Same bug on the 2nd call (hit expected), plus a guard: the content
    # strategy must still re-run when the input really changes afterwards.
    r = run_pipe(BUILD_MODULE + """
task touch {
    params: {}
    run: { echo "changed" > m.o }
}
""" + _main("""
        build_module content_module = CachedTask(strategy="content");
        content_module(module="m");
        content_module(module="m");
        touch();
        content_module(module="m");
"""))
    assert r.returncode == 0, (r.stdout, r.stderr)
    jobs = sorted((j for j in r.jobs if j["task"] == "build_module"), key=lambda j: j["job_id"])
    assert [j["cache_hit"] for j in jobs] == [False, True, False]
    assert (r.ws / "builds.log").read_text() == "m\nm\n"
