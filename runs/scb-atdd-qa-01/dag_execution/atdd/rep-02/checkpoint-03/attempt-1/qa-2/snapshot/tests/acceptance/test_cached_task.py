"""Acceptance tests for checkpoint 3: dynamic caching via `CachedTask(...)`
declarations inside `requires` blocks:

    <task> <variable name> = CachedTask(<cache option overrides>)
"""

TTL_UNITS = {"seconds": 1, "minutes": 60, "hours": 3600, "days": 86400}


def _ttl_total(ttl):
    return sum(TTL_UNITS[u] * (v or 0) for u, v in (ttl or {}).items())


def _jobs_of(r, task):
    return sorted((j for j in r.jobs if j["task"] == task), key=lambda j: j["job_id"])


def _assert_cache_error(r):
    assert r.returncode == 5, (r.returncode, r.stdout, r.stderr)
    assert r.stderr.strip().startswith("CACHE_ERROR:"), r.stderr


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


# ---------------------------------------------------------------- ttl overrides

def test_dotted_ttl_override_merges_with_base(run_pipe):
    r = run_pipe(BUILD_MODULE + _main("""
        build_module module_1h = CachedTask(ttl.hours=1);
        module_1h(module="m");
        module_1h(module="m");
"""))
    assert r.returncode == 0, (r.stdout, r.stderr)
    bj = _jobs_of(r, "build_module")
    assert len(bj) == 2
    assert [j["params"] for j in bj] == [{"module": "m"}, {"module": "m"}]
    for j in bj:
        assert j["cache"]["enabled"] is True
        assert j["cache"]["strategy"] == "stale"
        # 1 hour + 1 second inherited from the base task
        assert _ttl_total(j["cache"]["ttl"]) == 3601, j["cache"]
    assert [j["cache_hit"] for j in bj] == [False, True]
    assert (r.ws / "builds.log").read_text() == "m\n"


def test_dict_ttl_override_replaces_base_ttl(run_pipe):
    r = run_pipe(BUILD_MODULE + _main("""
        build_module module_1h = CachedTask(ttl={hours: 1, seconds: 0});
        module_1h(module="m");
        module_1h(module="m");
"""))
    assert r.returncode == 0, (r.stdout, r.stderr)
    bj = _jobs_of(r, "build_module")
    assert len(bj) == 2
    for j in bj:
        assert _ttl_total(j["cache"]["ttl"]) == 3600, j["cache"]
    assert [j["cache_hit"] for j in bj] == [False, True]
    assert (r.ws / "builds.log").read_text() == "m\n"


def test_dict_ttl_override_drops_unspecified_units(run_pipe):
    r = run_pipe(BUILD_MODULE + _main("""
        build_module m5 = CachedTask(ttl={minutes: 5});
        m5(module="m");
"""))
    assert r.returncode == 0, (r.stdout, r.stderr)
    (j,) = _jobs_of(r, "build_module")
    ttl = j["cache"]["ttl"]
    assert _ttl_total(ttl) == 300, j["cache"]
    assert not ttl.get("seconds"), ttl


def test_override_does_not_change_base_task(run_pipe):
    r = run_pipe(BUILD_MODULE + _main("""
        build_module module_1h = CachedTask(ttl.hours=1);
        module_1h(module="a");
        build_module(module="b");
"""))
    assert r.returncode == 0, (r.stdout, r.stderr)
    bj = _jobs_of(r, "build_module")
    assert [j["params"]["module"] for j in bj] == ["a", "b"]
    assert _ttl_total(bj[0]["cache"]["ttl"]) == 3601
    assert _ttl_total(bj[1]["cache"]["ttl"]) == 1


def test_positional_arguments_on_cached_variable(run_pipe):
    r = run_pipe(BUILD_MODULE + _main("""
        build_module module_1h = CachedTask(ttl.hours=1);
        module_1h("x");
        module_1h("x");
        module_1h("y");
"""))
    assert r.returncode == 0, (r.stdout, r.stderr)
    bj = _jobs_of(r, "build_module")
    assert [j["params"] for j in bj] == [{"module": "x"}, {"module": "x"}, {"module": "y"}]
    assert [j["cache_hit"] for j in bj] == [False, True, False]
    assert (r.ws / "builds.log").read_text() == "x\ny\n"


# ---------------------------------------------------------------- other options

def test_enable_cache_on_uncached_task(run_pipe):
    r = run_pipe("""
task work {
    params: {}
    run: { echo "w" >> ${workspace}/work.log }
}
""" + _main("""
        work cw = CachedTask(enabled=true);
        cw();
        cw();
"""))
    assert r.returncode == 0, (r.stdout, r.stderr)
    wj = _jobs_of(r, "work")
    assert [j["cache_hit"] for j in wj] == [False, True]
    assert all(j["cache"]["enabled"] is True for j in wj)
    assert (r.ws / "work.log").read_text() == "w\n"


def test_disable_cache_via_override(run_pipe):
    r = run_pipe("""
task work {
    params: {}
    cache: { enabled: true }
    run: { echo "w" >> ${workspace}/work.log }
}
""" + _main("""
        work nocache = CachedTask(enabled=false);
        nocache();
        nocache();
"""))
    assert r.returncode == 0, (r.stdout, r.stderr)
    assert (r.ws / "work.log").read_text() == "w\nw\n"
    for j in _jobs_of(r, "work"):
        assert "cache_hit" not in j
        assert "cache_key" not in j
    assert not any(e["event"] in ("CACHE_CHECK", "CACHE_HIT", "CACHE_MISS") for e in r.events)


def test_strategy_override_always_ignores_inputs(run_pipe):
    r = run_pipe("""
task reader {
    params: {}
    inputs: ["data.txt"]
    cache: {
        enabled: true
        strategy: "content"
    }
    run: {
        cat data.txt
        echo "r" >> reads.log
    }
}
task writer {
    params: { v: string }
    run: { echo "${params.v}" > data.txt }
}
""" + _main("""
        reader always_reader = CachedTask(strategy="always");
        writer("a");
        always_reader();
        writer("b");
        always_reader();
"""))
    assert r.returncode == 0, (r.stdout, r.stderr)
    rj = _jobs_of(r, "reader")
    assert [j["cache"]["strategy"] for j in rj] == ["always", "always"]
    assert [j["cache_hit"] for j in rj] == [False, True]
    assert [j["stdout"] for j in rj] == ["a\n", "a\n"]
    assert (r.ws / "reads.log").read_text() == "r\n"


def test_key_override_excludes_param(run_pipe):
    r = run_pipe("""
task work {
    params: {
        a: int
        b: int
    }
    cache: { enabled: true }
    run: { echo "${params.a}-${params.b}" >> ${workspace}/work.log }
}
""" + _main("""
        work wk = CachedTask(key={exclude: ["b"]});
        wk(1, 1);
        wk(1, 2);
        wk(2, 2);
"""))
    assert r.returncode == 0, (r.stdout, r.stderr)
    wj = _jobs_of(r, "work")
    assert [j["cache_hit"] for j in wj] == [False, True, False]
    assert (r.ws / "work.log").read_text() == "1-1\n2-2\n"


def test_multiple_overrides_in_one_call(run_pipe):
    r = run_pipe("""
task work {
    params: {}
    run: { echo "w" >> ${workspace}/work.log }
}
""" + _main("""
        work sw = CachedTask(enabled=true, strategy="stale", ttl.days=1);
        sw();
        sw();
"""))
    assert r.returncode == 0, (r.stdout, r.stderr)
    wj = _jobs_of(r, "work")
    for j in wj:
        assert j["cache"]["enabled"] is True
        assert j["cache"]["strategy"] == "stale"
        assert _ttl_total(j["cache"]["ttl"]) == 86400
    assert [j["cache_hit"] for j in wj] == [False, True]
    assert (r.ws / "work.log").read_text() == "w\n"


# ---------------------------------------------------------------- invalid overrides

def test_invalid_strategy_override_is_cache_error(run_pipe):
    _assert_cache_error(run_pipe(BUILD_MODULE + _main("""
        build_module bad = CachedTask(strategy="bogus");
        bad(module="m");
""")))


def test_invalid_dotted_ttl_unit_is_cache_error(run_pipe):
    _assert_cache_error(run_pipe(BUILD_MODULE + _main("""
        build_module bad = CachedTask(ttl.weeks=1);
        bad(module="m");
""")))


def test_invalid_dict_ttl_unit_is_cache_error(run_pipe):
    _assert_cache_error(run_pipe(BUILD_MODULE + _main("""
        build_module bad = CachedTask(ttl={weeks: 1});
        bad(module="m");
""")))


def test_unknown_cache_option_is_cache_error(run_pipe):
    _assert_cache_error(run_pipe(BUILD_MODULE + _main("""
        build_module bad = CachedTask(bogus_option=1);
        bad(module="m");
""")))


def test_stale_override_without_ttl_is_cache_error(run_pipe):
    _assert_cache_error(run_pipe("""
task work {
    params: {}
    cache: { enabled: true }
    run: { echo "w" }
}
""" + _main("""
        work bad = CachedTask(strategy="stale");
        bad();
""")))
