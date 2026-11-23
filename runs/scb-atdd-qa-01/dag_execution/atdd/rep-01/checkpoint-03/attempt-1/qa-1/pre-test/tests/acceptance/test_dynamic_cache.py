"""Acceptance tests for dynamic caching via `<task> <var> = CachedTask(...)` (checkpoint 3)."""

CACHE_EVENTS = ("CACHE_CHECK", "CACHE_MISS", "CACHE_HIT")


def _jobs(r, name):
    return sorted((j for j in r.jobs() if j["task"] == name), key=lambda j: j["job_id"])


def _count(r, fname="count.txt"):
    p = r.ws_dir / fname
    return len([l for l in p.read_text().splitlines() if l.strip()]) if p.exists() else 0


def _is_cache_error(r):
    return r.returncode == 5 and (r.stderr.startswith("CACHE_ERROR:") or "\nCACHE_ERROR:" in r.stderr)


# ---------------------------------------------------------------- spec example

BUILD_MODULE = r'''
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
        echo "ran" >> ${workspace}/count.txt;
        echo "Contents" > ${params.module}.o;
    }
}

task pause {
    run: { sleep 3; }
}

task main {
    requires: {
%s
    }
}
'''


def test_example_dotted_ttl_extends_window(run_pipe):
    body = '''
        build_module module_1h = CachedTask(ttl.hours=1);
        module_1h("a");
        pause();
        module_1h("a");
'''
    r = run_pipe(BUILD_MODULE % body)
    assert r.returncode == 0, (r.returncode, r.stderr)
    jobs = _jobs(r, "build_module")
    assert [j["params"] for j in jobs] == [{"module": "a"}, {"module": "a"}]
    assert [j["cache_hit"] for j in jobs] == [False, True]
    assert _count(r) == 1
    ttl = jobs[0]["cache"]["ttl"]
    assert ttl.get("hours") == 1
    assert ttl.get("seconds") == 1
    assert jobs[0]["cache"]["strategy"] == "stale"
    assert jobs[0]["cache"]["enabled"] is True


def test_example_dict_ttl_overwrites_whole_ttl(run_pipe):
    body = '''
        build_module module_1h = CachedTask(ttl={hours: 1, seconds: 0});
        module_1h("a");
        pause();
        module_1h("a");
'''
    r = run_pipe(BUILD_MODULE % body)
    assert r.returncode == 0, (r.returncode, r.stderr)
    jobs = _jobs(r, "build_module")
    assert [j["cache_hit"] for j in jobs] == [False, True]
    assert _count(r) == 1
    ttl = jobs[0]["cache"]["ttl"]
    assert ttl.get("hours") == 1
    assert ttl.get("seconds", 0) == 0


def test_base_task_keeps_its_own_ttl(run_pipe):
    # declaring a dynamic variant must not change the base task's cache config
    body = '''
        build_module module_1h = CachedTask(ttl.hours=1);
        build_module("b");
        pause();
        build_module("b");
'''
    r = run_pipe(BUILD_MODULE % body)
    assert r.returncode == 0, (r.returncode, r.stderr)
    jobs = _jobs(r, "build_module")
    assert [j["cache_hit"] for j in jobs] == [False, False]
    assert _count(r) == 2
    assert jobs[0]["cache"]["ttl"].get("hours", 0) == 0


# ---------------------------------------------------------------- ttl overwrite semantics

HOUR_TASK = r'''
task work {
    params: { v: int }
    cache: {
        enabled: true
        strategy: "stale"
        ttl: { hours: 1 }
    }
    run: { echo "ran" >> ${workspace}/count.txt; }
}
task pause {
    run: { sleep 3; }
}
task main {
    requires: {
        %s
        quick(1);
        pause();
        quick(1);
    }
}
'''


def test_dict_ttl_replaces_base_units(run_pipe):
    r = run_pipe(HOUR_TASK % "work quick = CachedTask(ttl={seconds: 1});")
    assert r.returncode == 0, (r.returncode, r.stderr)
    jobs = _jobs(r, "work")
    assert [j["cache_hit"] for j in jobs] == [False, False]
    assert _count(r) == 2
    ttl = jobs[0]["cache"]["ttl"]
    assert ttl.get("seconds") == 1
    assert ttl.get("hours", 0) == 0


def test_dotted_ttl_merges_with_base_units(run_pipe):
    r = run_pipe(HOUR_TASK % "work quick = CachedTask(ttl.seconds=1);")
    assert r.returncode == 0, (r.returncode, r.stderr)
    jobs = _jobs(r, "work")
    assert [j["cache_hit"] for j in jobs] == [False, True]
    assert _count(r) == 1
    ttl = jobs[0]["cache"]["ttl"]
    assert ttl.get("seconds") == 1
    assert ttl.get("hours") == 1


def test_dotted_ttl_overrides_same_unit(run_pipe):
    r = run_pipe(HOUR_TASK % "work quick = CachedTask(ttl.hours=0, ttl.seconds=1);")
    assert r.returncode == 0, (r.returncode, r.stderr)
    jobs = _jobs(r, "work")
    assert [j["cache_hit"] for j in jobs] == [False, False]
    assert _count(r) == 2


# ---------------------------------------------------------------- other params

COUNTER = r'''
task work {
    params: { v: int }
    cache: { enabled: %s }
    run: { echo "ran" >> ${workspace}/count.txt; echo "v=${params.v}"; }
}
task main {
    requires: {
        %s
    }
}
'''


def test_dynamic_disable_runs_every_time(run_pipe):
    r = run_pipe(COUNTER % ("true", "work nocache = CachedTask(enabled=false); nocache(1); nocache(1); nocache(1);"))
    assert r.returncode == 0, (r.returncode, r.stderr)
    assert _count(r) == 3
    jobs = _jobs(r, "work")
    assert len(jobs) == 3
    for j in jobs:
        assert j["cache"] is None
        assert "cache_hit" not in j
    assert not [e for e in r.events() if e["event"] in CACHE_EVENTS]


def test_dynamic_disable_does_not_affect_base(run_pipe):
    body = "work nocache = CachedTask(enabled=false); work(1); work(1); nocache(2); nocache(2);"
    r = run_pipe(COUNTER % ("true", body))
    assert r.returncode == 0, (r.returncode, r.stderr)
    assert _count(r) == 3
    jobs = _jobs(r, "work")
    assert [j["params"] for j in jobs] == [{"v": 1}, {"v": 1}, {"v": 2}, {"v": 2}]
    assert [j.get("cache_hit") for j in jobs] == [False, True, None, None]


def test_dynamic_enable_on_disabled_base(run_pipe):
    r = run_pipe(COUNTER % ("false", "work cached = CachedTask(enabled=true); cached(1); cached(1); work(1);"))
    assert r.returncode == 0, (r.returncode, r.stderr)
    jobs = _jobs(r, "work")
    assert [j.get("cache_hit") for j in jobs] == [False, True, None]
    assert jobs[0]["cache"]["enabled"] is True
    assert jobs[2]["cache"] is None
    assert _count(r) == 2


def test_dynamic_variant_keyword_args_and_stdout(run_pipe):
    r = run_pipe(COUNTER % ("false", "work cached = CachedTask(enabled=true); cached(v=7); cached(7);"))
    assert r.returncode == 0, (r.returncode, r.stderr)
    jobs = _jobs(r, "work")
    assert [j["params"] for j in jobs] == [{"v": 7}, {"v": 7}]
    assert [j["cache_hit"] for j in jobs] == [False, True]
    assert jobs[0]["stdout"].strip() == "v=7"
    assert jobs[1]["stdout"] == jobs[0]["stdout"]
    assert _count(r) == 1


INPUT_PIPE = r'''
task setup {
    params: { content: string }
    run: { echo "${params.content}" > ${workspace}/data.txt; }
}
task reader {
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
        reader forever = CachedTask(strategy="always");
        setup("one");
        forever();
        setup("two");
        forever();
        reader();
    }
}
'''


def test_dynamic_strategy_override(run_pipe):
    r = run_pipe(INPUT_PIPE)
    assert r.returncode == 0, (r.returncode, r.stderr)
    jobs = _jobs(r, "reader")
    assert len(jobs) == 3
    assert jobs[0]["cache"]["strategy"] == "always"
    assert jobs[0]["cache_hit"] is False
    assert jobs[1]["cache_hit"] is True
    assert "one" in jobs[1]["stdout"]
    # base task still uses content strategy
    assert jobs[2]["cache"]["strategy"] == "content"
    assert "two" in jobs[2]["stdout"]


# ---------------------------------------------------------------- errors

def test_invalid_strategy_is_cache_error(run_pipe):
    r = run_pipe(COUNTER % ("true", 'work bad = CachedTask(strategy="bogus"); bad(1);'))
    assert _is_cache_error(r), (r.returncode, r.stderr)


def test_negative_ttl_is_cache_error(run_pipe):
    r = run_pipe(COUNTER % ("true", "work bad = CachedTask(ttl.minutes=-1); bad(1);"))
    assert _is_cache_error(r), (r.returncode, r.stderr)


def test_unknown_ttl_unit_is_cache_error(run_pipe):
    r = run_pipe(COUNTER % ("true", "work bad = CachedTask(ttl={fortnights: 1}); bad(1);"))
    assert _is_cache_error(r), (r.returncode, r.stderr)


def test_unknown_option_is_cache_error(run_pipe):
    r = run_pipe(COUNTER % ("true", "work bad = CachedTask(colour=1); bad(1);"))
    assert _is_cache_error(r), (r.returncode, r.stderr)


def test_non_bool_enabled_is_cache_error(run_pipe):
    r = run_pipe(COUNTER % ("true", 'work bad = CachedTask(enabled="yes"); bad(1);'))
    assert _is_cache_error(r), (r.returncode, r.stderr)
