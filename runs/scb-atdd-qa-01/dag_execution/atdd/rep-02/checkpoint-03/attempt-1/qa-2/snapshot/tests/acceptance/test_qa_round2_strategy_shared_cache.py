"""QA round 2 (checkpoint 3): strategy override must share the base task's cache.

QA again observed `{'CACHE_CHECK': 3, 'CACHE_HIT': 1, 'CACHE_MISS': 2}` (>= 2
hits expected) for the "strategy override" scenario. Reproduction: the base
task is called once, then its `CachedTask(strategy=...)` variant is called
twice with the same params and unchanged inputs. The spec ("module_1h will now
only re-fire if the cache is older than 1 hour and 1 second") makes the
override reuse the base task's cache entry: the strategy only decides whether
an existing entry is still valid, it does not give the variant its own cache.
The current code puts the input hash into the cache key only for the
"content" strategy, so whenever exactly one side is "content" the variant
looks for a different entry and the 2nd call misses.

All TTLs that matter here are >= 1 hour, or the strategy is "content"/"always",
so the results do not depend on timing.
"""
import collections

import pytest


def _task(strategy, ttl="ttl: { hours: 1 }"):
    return """
task build_module {
    params: {
        module: string
    }
    inputs: [
        ${params.module}.o
    ]
    cache: {
        enabled: true
        strategy: "%s"
        %s
    }
    run: {
        echo "Contents" > ${params.module}.o;
        echo "${params.module}" >> ${workspace}/builds.log;
    }
}
""" % (strategy, ttl)


def _main(body):
    return "\ntask main {\n    params: {}\n    requires: {\n" + body + "\n    }\n}\n"


def _cache_counts(r):
    return collections.Counter(e["event"] for e in r.events
                               if e["event"] in ("CACHE_CHECK", "CACHE_HIT", "CACHE_MISS"))


def _check(r, strategies):
    assert r.returncode == 0, (r.stdout, r.stderr)
    counts = _cache_counts(r)
    assert counts["CACHE_CHECK"] == 3, counts
    assert counts["CACHE_HIT"] >= 2, counts
    jobs = sorted((j for j in r.jobs if j["task"] == "build_module"), key=lambda j: j["job_id"])
    assert [j["cache"]["strategy"] for j in jobs] == strategies
    assert [j["cache_hit"] for j in jobs] == [False, True, True]
    # The task body ran exactly once.
    assert (r.ws / "builds.log").read_text() == "m\n"


def test_stale_base_then_content_override_hits(run_pipe):
    # The spec's example task (stale, ttl 1s) overridden to "content".
    r = run_pipe(_task("stale", "ttl: { seconds: 1 }") + _main("""
        build_module content_module = CachedTask(strategy="content");
        build_module(module="m");
        content_module(module="m");
        content_module(module="m");
"""))
    _check(r, ["stale", "content", "content"])


@pytest.mark.parametrize("override,strategy", [
    ('strategy="always"', "always"),
    ('strategy="stale", ttl.hours=1', "stale"),
    ('strategy="stale", ttl={hours: 1}', "stale"),
])
def test_content_base_then_non_content_override_hits(run_pipe, override, strategy):
    r = run_pipe(_task("content") + _main("""
        build_module variant = CachedTask(%s);
        build_module(module="m");
        variant(module="m");
        variant(module="m");
""" % override))
    _check(r, ["content", strategy, strategy])
