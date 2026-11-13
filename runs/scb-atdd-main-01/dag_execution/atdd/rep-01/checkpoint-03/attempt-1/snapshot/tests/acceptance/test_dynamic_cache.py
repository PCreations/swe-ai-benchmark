"""Acceptance tests for dynamic caching via `<task> <var> = CachedTask(...)` in requires."""
import pytest


def lines(path):
    if not path.exists():
        return []
    return [l for l in path.read_text().splitlines() if l.strip()]


def child_jobs(r):
    return [j for j in r.jobs if j["task"] != "main"]


def cache_events(r, job_id):
    return [e["event"] for e in r.events
            if e.get("job_id") == job_id and e["event"].startswith("CACHE_")]


SLEEP_TASK = '''
task pause {
    params: {}
    run: {
        sleep 2
    }
}
'''


# ---------------------------------------------------------------- spec example

SPEC_TASK = r'''
task build_module {
    params: {
        module: string
    }
    inputs: [
        "${params.module}.o"
    ]
    cache: {
        enabled: true
        strategy: "stale"
        ttl: {
            %s
        }
    }
    run: {
        echo "${params.module}" >> ${workspace}/builds.txt;
        echo "Contents" > ${params.module}.o;
    }
}
''' + SLEEP_TASK


def test_spec_example_dotted_ttl_extends_window(run_pipe):
    # base ttl is 1 second; the variant adds 1 hour on top
    r = run_pipe(SPEC_TASK % "seconds: 1" + '''
task main {
    params: {}
    requires: {
        build_module module_1h = CachedTask(ttl.hours=1);
        module_1h("m1");
        pause();
        module_1h("m1");
    }
}
''')
    assert r.returncode == 0, r.stderr
    assert lines(r.ws / "builds.txt") == ["m1"]
    bj = [j for j in child_jobs(r) if j["params"] == {"module": "m1"}]
    assert [j["cache_hit"] for j in bj] == [False, True]


def test_base_task_still_uses_its_own_ttl(run_pipe):
    # Same pipeline, but the base task (1 second TTL) re-fires after the pause.
    r = run_pipe(SPEC_TASK % "seconds: 1" + '''
task main {
    params: {}
    requires: {
        build_module module_1h = CachedTask(ttl.hours=1);
        build_module("m1");
        pause();
        build_module("m1");
    }
}
''')
    assert r.returncode == 0, r.stderr
    assert lines(r.ws / "builds.txt") == ["m1", "m1"]
    bj = [j for j in child_jobs(r) if j["params"] == {"module": "m1"}]
    assert [j["cache_hit"] for j in bj] == [False, False]


def test_spec_example_full_ttl_block_parses_and_caches(run_pipe):
    r = run_pipe(SPEC_TASK % "seconds: 1" + '''
task main {
    params: {}
    requires: {
        build_module module_1h = CachedTask(ttl={hours: 1, seconds:0});
        module_1h("m1");
        pause();
        module_1h("m1");
    }
}
''')
    assert r.returncode == 0, r.stderr
    assert lines(r.ws / "builds.txt") == ["m1"]
    bj = [j for j in child_jobs(r) if j["params"] == {"module": "m1"}]
    assert [j["cache_hit"] for j in bj] == [False, True]


def test_full_ttl_block_replaces_base_ttl(run_pipe):
    # base ttl is 1 hour; ttl={seconds: 1} replaces it entirely -> expires after the pause
    r = run_pipe(SPEC_TASK % "hours: 1" + '''
task main {
    params: {}
    requires: {
        build_module short = CachedTask(ttl={seconds: 1});
        short("m1");
        pause();
        short("m1");
    }
}
''')
    assert r.returncode == 0, r.stderr
    assert lines(r.ws / "builds.txt") == ["m1", "m1"]
    bj = [j for j in child_jobs(r) if j["params"] == {"module": "m1"}]
    assert [j["cache_hit"] for j in bj] == [False, False]


def test_dotted_ttl_merges_with_base_ttl(run_pipe):
    # base ttl is 1 hour; ttl.seconds=1 only adds a second -> still cached after the pause
    r = run_pipe(SPEC_TASK % "hours: 1" + '''
task main {
    params: {}
    requires: {
        build_module longer = CachedTask(ttl.seconds=1);
        longer("m1");
        pause();
        longer("m1");
    }
}
''')
    assert r.returncode == 0, r.stderr
    assert lines(r.ws / "builds.txt") == ["m1"]
    bj = [j for j in child_jobs(r) if j["params"] == {"module": "m1"}]
    assert [j["cache_hit"] for j in bj] == [False, True]


def test_job_record_cache_reflects_overrides(run_pipe):
    r = run_pipe(SPEC_TASK % "seconds: 1" + '''
task main {
    params: {}
    requires: {
        build_module a = CachedTask(ttl.hours=1);
        build_module b = CachedTask(ttl={hours: 1, seconds: 0});
        a("x");
        b("y");
        build_module("z");
    }
}
''')
    assert r.returncode == 0, r.stderr
    by_mod = {j["params"]["module"]: j for j in child_jobs(r)}
    assert by_mod["x"]["cache"]["ttl"] == {"seconds": 1, "hours": 1}
    assert by_mod["x"]["cache"]["strategy"] == "stale"
    assert by_mod["x"]["cache"]["enabled"] is True
    assert by_mod["y"]["cache"]["ttl"] == {"hours": 1, "seconds": 0}
    assert by_mod["z"]["cache"]["ttl"] == {"seconds": 1}


VERBATIM_SPEC = r"""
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
    }
}
task main {
    params: {}
    requires: {
        build_module module_1h = CachedTask(ttl.hours=1);
        build_module module_1h_only = CachedTask(ttl={hours: 1, seconds:0});
        module_1h("a");
        module_1h("a");
        module_1h_only("b");
        module_1h_only("b");
    }
}
"""


def test_spec_example_verbatim(run_pipe):
    r = run_pipe(VERBATIM_SPEC)
    assert r.returncode == 0, r.stderr
    assert (r.ws / "a.o").read_text().strip() == "Contents"
    assert (r.ws / "b.o").read_text().strip() == "Contents"
    bj = child_jobs(r)
    assert [j["params"]["module"] for j in bj] == ["a", "a", "b", "b"]
    assert [j["cache_hit"] for j in bj] == [False, True, False, True]


# ---------------------------------------------------------------- other parameters

STRAT_PIPE = '''
task writer {
    params: { v: string }
    run: {
        printf "${params.v}" > data.txt
    }
}
task reader {
    params: {}
    inputs: ["data.txt"]
    cache: {
        enabled: %s
        strategy: "content"
    }
    run: {
        cat data.txt >> ${workspace}/reads.txt
        echo "" >> ${workspace}/reads.txt
        cat data.txt
    }
}
task main {
    params: {}
    requires: {
        reader r = CachedTask(%s);
        writer("one");
        r();
        r();
        writer("two");
        r();
    }
}
'''


def test_override_strategy_always(run_pipe):
    r = run_pipe(STRAT_PIPE % ("true", 'strategy="always"'))
    assert r.returncode == 0, r.stderr
    assert lines(r.ws / "reads.txt") == ["one"]
    rd = [j for j in child_jobs(r) if j["task"] != "writer"]
    assert [j["cache_hit"] for j in rd] == [False, True, True]
    assert rd[2]["stdout"] == "one"
    assert rd[0]["cache"]["strategy"] == "always"


def test_no_overrides_uses_base_settings(run_pipe):
    r = run_pipe(STRAT_PIPE % ("true", ""))
    assert r.returncode == 0, r.stderr
    assert lines(r.ws / "reads.txt") == ["one", "two"]
    rd = [j for j in child_jobs(r) if j["task"] != "writer"]
    assert [j["cache_hit"] for j in rd] == [False, True, False]
    assert rd[0]["cache"]["strategy"] == "content"


def test_override_enables_cache(run_pipe):
    r = run_pipe(STRAT_PIPE % ("false", "enabled=true"))
    assert r.returncode == 0, r.stderr
    assert lines(r.ws / "reads.txt") == ["one", "two"]
    rd = [j for j in child_jobs(r) if j["task"] != "writer"]
    assert [j["cache_hit"] for j in rd] == [False, True, False]
    assert all(isinstance(j["cache"], dict) for j in rd)
    for j, ev in zip(rd, ["CACHE_MISS", "CACHE_HIT", "CACHE_MISS"]):
        evs = cache_events(r, j["job_id"])
        assert "CACHE_CHECK" in evs and ev in evs, evs


def test_override_disables_cache(run_pipe):
    r = run_pipe(STRAT_PIPE % ("true", "enabled=false"))
    assert r.returncode == 0, r.stderr
    assert lines(r.ws / "reads.txt") == ["one", "one", "two"]
    rd = [j for j in child_jobs(r) if j["task"] != "writer"]
    assert len(rd) == 3
    for j in rd:
        assert j["cache"] is None
        assert "cache_hit" not in j
        assert cache_events(r, j["job_id"]) == []


def test_variant_accepts_keyword_args_and_base_unaffected(run_pipe):
    r = run_pipe('''
task step {
    params: { n: int }
    cache: {
        enabled: false
    }
    run: {
        echo "${params.n}" >> ${workspace}/runs.txt
        echo "step ${params.n}"
    }
}
task main {
    params: {}
    requires: {
        step cached = CachedTask(enabled=true);
        cached(n=1);
        cached(1);
        cached(2);
        step(1);
        step(1);
    }
}
''')
    assert r.returncode == 0, r.stderr
    assert lines(r.ws / "runs.txt") == ["1", "2", "1", "1"]
    sj = child_jobs(r)
    assert [j["params"] for j in sj] == [{"n": 1}, {"n": 1}, {"n": 2}, {"n": 1}, {"n": 1}]
    assert [j.get("cache_hit") for j in sj[:3]] == [False, True, False]
    assert sj[1]["stdout"] == sj[0]["stdout"]
    for j in sj[3:]:
        assert j["cache"] is None
        assert "cache_hit" not in j


def test_variant_output_and_success_like_base_task(run_pipe):
    r = run_pipe('''
task produce {
    params: {}
    cache: {
        enabled: false
    }
    run: {
        echo run >> ${workspace}/runs.txt
        echo "payload" > result.txt
        echo "all good"
    }
    success: {
        good: contains(stdout, "all good")
    }
    output: "prod"
}
task main {
    params: {}
    requires: {
        produce p = CachedTask(enabled=true);
        p();
        p();
    }
    run: {
        cat prod/result.txt
    }
}
''')
    assert r.returncode == 0, r.stderr
    assert lines(r.ws / "runs.txt") == ["run"]
    assert (r.ws / "prod" / "result.txt").read_text().strip() == "payload"
    pj = child_jobs(r)
    assert [j["cache_hit"] for j in pj] == [False, True]
    assert [j["output"] for j in pj] == ["prod", "prod"]
    assert pj[1]["success"] == {"good": True}
    assert r.job_by_task("main")[0]["stdout"].strip() == "payload"


# ---------------------------------------------------------------- errors

ERR_PIPE = '''
task t {
    params: {}
    cache: {
        enabled: true
        strategy: "stale"
        ttl: {
            seconds: 5
        }
    }
    run: {
        echo run >> ${workspace}/runs.txt
    }
}
task main {
    params: {}
    requires: {
        t v = CachedTask(%s);
        v();
    }
}
'''


@pytest.mark.parametrize("override", [
    'strategy="bogus"',
    "enabled=5",
    "ttl.weeks=1",
    "ttl.seconds=-3",
    'ttl.seconds="soon"',
    "ttl={fortnights: 2}",
    "unknown_setting=1",
    'key={include: "a"}',
])
def test_invalid_overrides_cache_error(run_pipe, override):
    r = run_pipe(ERR_PIPE % override)
    assert r.returncode == 5, (override, r.returncode, r.stderr)
    assert r.stderr.strip().startswith("CACHE_ERROR:"), r.stderr
    assert lines(r.ws / "runs.txt") == []
