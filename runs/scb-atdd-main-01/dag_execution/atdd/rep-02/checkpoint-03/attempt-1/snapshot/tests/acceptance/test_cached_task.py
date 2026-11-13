"""Acceptance tests for dynamic caching via CachedTask(...) (checkpoint 3)."""


def runs_log(r):
    p = r.workspace / "runs.log"
    if not p.exists():
        return []
    return p.read_text().split()


def jobs_of(r, task):
    return [j for j in r.jobs if j["task"] == task]


# A stale task with a 1 second TTL; a `pause` task sleeps well past it.
STALE_PIPE = r'''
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
            seconds: 1
        }
    }
    run: {
        echo "${params.module}" >> ${workspace}/runs.log;
        echo "Contents" > ${params.module}.o;
    }
}

task pause {
    params: {}
    run: {
        sleep 2.5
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


def test_base_stale_ttl_expires_after_pause(run_pipe):
    # Sanity check of the base behaviour the overrides are compared to.
    r = run_pipe(STALE_PIPE % '''
        build_module("m");
        pause();
        build_module("m");
''')
    assert r.returncode == 0, r.stderr
    assert runs_log(r) == ["m", "m"]
    assert [j["cache_hit"] for j in jobs_of(r, "build_module")] == [False, False]


def test_dotted_ttl_override_extends_window(run_pipe):
    r = run_pipe(STALE_PIPE % '''
        build_module module_1h = CachedTask(ttl.hours=1)
        module_1h("m");
        pause();
        module_1h("m");
''')
    assert r.returncode == 0, r.stderr
    assert runs_log(r) == ["m"]
    jobs = jobs_of(r, "build_module")
    assert [j["cache_hit"] for j in jobs] == [False, True]


def test_dotted_ttl_override_merges_with_base_ttl(run_pipe):
    r = run_pipe(STALE_PIPE % '''
        build_module module_1h = CachedTask(ttl.hours=1)
        module_1h("m");
''')
    assert r.returncode == 0, r.stderr
    (j,) = jobs_of(r, "build_module")
    cache = j["cache"]
    assert cache["enabled"] is True
    assert cache["strategy"] == "stale"
    assert cache["ttl"] == {"seconds": 1, "hours": 1}


def test_block_ttl_override_replaces_whole_ttl(run_pipe):
    r = run_pipe(STALE_PIPE % '''
        build_module module_1h = CachedTask(ttl={hours: 1, seconds: 0})
        module_1h("m");
        pause();
        module_1h("m");
''')
    assert r.returncode == 0, r.stderr
    assert runs_log(r) == ["m"]
    jobs = jobs_of(r, "build_module")
    assert [j["cache_hit"] for j in jobs] == [False, True]
    assert jobs[0]["cache"]["ttl"] == {"hours": 1, "seconds": 0}


def test_block_ttl_override_drops_unlisted_units(run_pipe):
    r = run_pipe(STALE_PIPE % '''
        build_module m2 = CachedTask(ttl={minutes: 5})
        m2("m");
''')
    assert r.returncode == 0, r.stderr
    (j,) = jobs_of(r, "build_module")
    assert j["cache"]["ttl"] == {"minutes": 5}


def test_variant_called_with_keyword_args(run_pipe):
    r = run_pipe(STALE_PIPE % '''
        build_module module_1h = CachedTask(ttl.hours=1)
        module_1h(module="k");
        pause();
        module_1h(module="k");
''')
    assert r.returncode == 0, r.stderr
    assert runs_log(r) == ["k"]
    assert (r.workspace / "k.o").read_text().strip() == "Contents"
    jobs = jobs_of(r, "build_module")
    assert [j["params"] for j in jobs] == [{"module": "k"}, {"module": "k"}]
    assert [j["cache_hit"] for j in jobs] == [False, True]


def test_base_task_unaffected_by_variant(run_pipe):
    r = run_pipe(STALE_PIPE % '''
        build_module module_1h = CachedTask(ttl.hours=1)
        build_module("b");
        pause();
        build_module("b");
''')
    assert r.returncode == 0, r.stderr
    assert runs_log(r) == ["b", "b"]
    jobs = jobs_of(r, "build_module")
    assert [j["cache_hit"] for j in jobs] == [False, False]
    assert jobs[0]["cache"]["ttl"] == {"seconds": 1}


# ------------------------------------------------------------ strategy

STRATEGY_PIPE = r'''
task write {
    params: {
        v: string
    }
    run: {
        mkdir -p data
        echo "${params.v}" > data/in.txt
    }
}

task process {
    params: {}
    inputs: ["data/in.txt"]
    cache: {
        enabled: true
        strategy: "content"
    }
    run: {
        cat data/in.txt >> ${workspace}/runs.log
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


def test_strategy_override_always(run_pipe):
    r = run_pipe(STRATEGY_PIPE % '''
        process p = CachedTask(strategy="always")
        write("x");
        p();
        write("y");
        p();
''')
    assert r.returncode == 0, r.stderr
    assert runs_log(r) == ["x"]
    jobs = jobs_of(r, "process")
    assert [j["cache_hit"] for j in jobs] == [False, True]
    assert jobs[0]["cache"]["strategy"] == "always"


def test_empty_cached_task_uses_base_defaults(run_pipe):
    r = run_pipe(STRATEGY_PIPE % '''
        process p = CachedTask()
        write("x");
        p();
        p();
        write("y");
        p();
''')
    assert r.returncode == 0, r.stderr
    assert runs_log(r) == ["x", "y"]
    jobs = jobs_of(r, "process")
    assert [j["cache_hit"] for j in jobs] == [False, True, False]
    assert jobs[0]["cache"]["strategy"] == "content"
    assert jobs[0]["cache"]["enabled"] is True


def test_enabled_false_override_disables_caching(run_pipe):
    r = run_pipe(STRATEGY_PIPE % '''
        process p = CachedTask(enabled=false)
        write("x");
        p();
        p();
''')
    assert r.returncode == 0, r.stderr
    assert runs_log(r) == ["x", "x"]
    for j in jobs_of(r, "process"):
        assert j.get("cache_hit") is not True


# ------------------------------------------------------------ invalid

def _assert_cache_error(r):
    assert r.returncode == 5, (r.returncode, r.stderr)
    assert r.stderr.startswith("CACHE_ERROR:"), r.stderr


def test_invalid_strategy_override_is_cache_error(run_pipe):
    r = run_pipe(STRATEGY_PIPE % '''
        process p = CachedTask(strategy="bogus")
        write("x");
        p();
''')
    _assert_cache_error(r)
    assert runs_log(r) == []


def test_invalid_ttl_unit_override_is_cache_error(run_pipe):
    r = run_pipe(STALE_PIPE % '''
        build_module bad = CachedTask(ttl.weeks=1)
        bad("m");
''')
    _assert_cache_error(r)
    assert runs_log(r) == []


def test_negative_ttl_override_is_cache_error(run_pipe):
    r = run_pipe(STALE_PIPE % '''
        build_module bad = CachedTask(ttl={hours: -1})
        bad("m");
''')
    _assert_cache_error(r)
    assert runs_log(r) == []


def test_unknown_cache_option_override_is_cache_error(run_pipe):
    r = run_pipe(STRATEGY_PIPE % '''
        process p = CachedTask(colour="blue")
        write("x");
        p();
''')
    _assert_cache_error(r)
    assert runs_log(r) == []


def test_non_bool_enabled_override_is_cache_error(run_pipe):
    r = run_pipe(STRATEGY_PIPE % '''
        process p = CachedTask(enabled="yes")
        write("x");
        p();
''')
    _assert_cache_error(r)
    assert runs_log(r) == []


# The specification's example verbatim (unquoted input pattern).
SPEC_PIPE = r'''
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
        build_module module_1h = CachedTask(ttl.hours=1)
        module_1h("a");
        module_1h("a");
    }
    run: {
        echo done
    }
}
'''


def test_spec_example_verbatim(run_pipe):
    r = run_pipe(SPEC_PIPE)
    assert r.returncode == 0, r.stderr
    assert (r.workspace / "a.o").read_text().strip() == "Contents"
    jobs = jobs_of(r, "build_module")
    assert [j["cache_hit"] for j in jobs] == [False, True]
    assert jobs[0]["cache"]["ttl"] == {"seconds": 1, "hours": 1}
