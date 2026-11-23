"""QA round 1 (dynamic caching checkpoint): 'strategy override' failed with
{'CACHE_CHECK': 3, 'CACHE_HIT': 1, 'CACHE_MISS': 2}, expected >= 2 hits.

A CachedTask variant only changes *how* the cached result of the task is
validated (strategy / ttl / ...); it is still the same task with the same
params, run block and inputs. A result cached by the base task must therefore
be reusable by a variant that overrides only the strategy (and vice versa),
as long as the variant's strategy considers the entry valid."""

import pytest

CACHE_EVENTS = ("CACHE_CHECK", "CACHE_MISS", "CACHE_HIT")


def _jobs(r, name):
    return sorted((j for j in r.jobs() if j["task"] == name), key=lambda j: j["job_id"])


def _count(r):
    p = r.ws_dir / "count.txt"
    return len([l for l in p.read_text().splitlines() if l.strip()]) if p.exists() else 0


def _event_counts(r):
    c = {}
    for e in r.events():
        if e["event"] in CACHE_EVENTS:
            c[e["event"]] = c.get(e["event"], 0) + 1
    return c


PIPE = r'''
task setup {
    run: { echo "payload" > ${workspace}/data.txt; }
}
task reader {
    params: { tag: string }
    inputs: ["data.txt"]
    cache: {
        enabled: true
        strategy: "content"
    }
    run: {
        echo "ran" >> ${workspace}/count.txt;
        cat ${workspace}/data.txt;
    }
}
task main {
    requires: {
        reader variant = CachedTask(%s);
        setup();
%s
    }
}
'''


@pytest.mark.parametrize("override", ['strategy="always"', 'strategy="stale", ttl.days=1'])
def test_variant_reuses_base_result(run_pipe, override):
    calls = '''
        reader("x");
        variant("x");
        variant("x");
'''
    r = run_pipe(PIPE % (override, calls))
    assert r.returncode == 0, (r.returncode, r.stderr)
    counts = _event_counts(r)
    assert counts.get("CACHE_CHECK") == 3, counts
    assert counts.get("CACHE_HIT", 0) >= 2, f"Expected at least 2 CACHE_HIT events: {counts}"
    assert _count(r) == 1
    jobs = _jobs(r, "reader")
    assert [j["cache_hit"] for j in jobs] == [False, True, True]
    assert all("payload" in j["stdout"] for j in jobs)
    assert jobs[1]["cache"]["strategy"] != "content"


@pytest.mark.parametrize("override", ['strategy="always"', 'strategy="stale", ttl.days=1'])
def test_base_reuses_variant_result(run_pipe, override):
    calls = '''
        variant("x");
        reader("x");
        reader("x");
'''
    r = run_pipe(PIPE % (override, calls))
    assert r.returncode == 0, (r.returncode, r.stderr)
    counts = _event_counts(r)
    assert counts.get("CACHE_CHECK") == 3, counts
    assert counts.get("CACHE_HIT", 0) >= 2, f"Expected at least 2 CACHE_HIT events: {counts}"
    assert _count(r) == 1
    jobs = _jobs(r, "reader")
    assert [j["cache_hit"] for j in jobs] == [False, True, True]
    assert jobs[2]["cache"]["strategy"] == "content"
