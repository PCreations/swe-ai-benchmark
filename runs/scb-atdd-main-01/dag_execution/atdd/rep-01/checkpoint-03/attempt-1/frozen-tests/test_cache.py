"""Acceptance tests for the task caching checkpoint."""

EXAMPLE = r'''
// Basic cache test - task called multiple times with same params should use cache
task expensive_compute {
    params: {
        value: int
    }
    inputs: []
    cache: {
        enabled: true
    }
    run: {
        echo "Computing expensive operation for ${params.value}";
        echo "${params.value}" >> ${workspace}/calls.txt;
        echo $((${params.value} * ${params.value})) > result.txt;
    }
    output: "compute_${params.value}"
}

task aggregate {
    inputs: [
        "compute_10/result.txt",
        "compute_20/result.txt"
    ]
    requires: {
        // First call to expensive_compute(10)
        expensive_compute(10);
        // Second call to expensive_compute(10) - should use cache
        expensive_compute(10);
        // First call to expensive_compute(20)
        expensive_compute(20);
        // Third call to expensive_compute(10) - should use cache
        expensive_compute(10);
    }
    run: {
        echo "Aggregating results";
        val1=$(cat compute_10/result.txt);
        val2=$(cat compute_20/result.txt);
        sum=$((val1 + val2));
        echo "Sum: $sum" > total.txt;
    }
    output: "aggregated"
}
'''

EXAMPLE_CFG = 'entry = "aggregate"\n'


def lines(path):
    if not path.exists():
        return []
    return [l for l in path.read_text().splitlines() if l.strip()]


def cache_events(r, job_id):
    return [e["event"] for e in r.events
            if e.get("job_id") == job_id and e["event"].startswith("CACHE_")]


def all_cache_events(r):
    return [e for e in r.events if e["event"].startswith("CACHE_")]


def assert_hit_miss_events(r, job, hit):
    evs = cache_events(r, job["job_id"])
    assert "CACHE_CHECK" in evs, evs
    if hit:
        assert "CACHE_HIT" in evs and "CACHE_MISS" not in evs, evs
        assert evs.index("CACHE_CHECK") < evs.index("CACHE_HIT")
    else:
        assert "CACHE_MISS" in evs and "CACHE_HIT" not in evs, evs
        assert evs.index("CACHE_CHECK") < evs.index("CACHE_MISS")


# ---------------------------------------------------------------- spec example

def test_example_runs_and_executes_each_value_once(run_pipe):
    r = run_pipe(EXAMPLE, EXAMPLE_CFG)
    assert r.returncode == 0, r.stderr
    assert lines(r.ws / "calls.txt") == ["10", "20"]
    assert (r.ws / "aggregated" / "total.txt").read_text().strip() == "Sum: 500"


def test_example_job_records(run_pipe):
    r = run_pipe(EXAMPLE, EXAMPLE_CFG)
    assert r.returncode == 0, r.stderr
    comp = r.job_by_task("expensive_compute")
    assert [j["params"] for j in comp] == [{"value": 10}, {"value": 10}, {"value": 20}, {"value": 10}]
    assert [j["cache_hit"] for j in comp] == [False, True, False, True]
    keys = [j["cache_key"] for j in comp]
    assert all(isinstance(k, str) and k for k in keys)
    assert keys[0] == keys[1] == keys[3]
    assert keys[0] != keys[2]
    for j in comp:
        assert isinstance(j["cache"], dict)
        assert isinstance(j["inputs"], list)
        assert j["exit_code"] == 0
        assert j["output"] == f"compute_{j['params']['value']}"
    # cached result replays the original stdout
    assert "Computing expensive operation for 10" in comp[0]["stdout"]
    assert comp[1]["stdout"] == comp[0]["stdout"]
    assert comp[3]["stdout"] == comp[0]["stdout"]
    assert "Computing expensive operation for 20" in comp[2]["stdout"]


def test_example_non_cacheable_task_fields(run_pipe):
    r = run_pipe(EXAMPLE, EXAMPLE_CFG)
    assert r.returncode == 0, r.stderr
    agg = r.job_by_task("aggregate")
    assert len(agg) == 1
    agg = agg[0]
    assert agg["cache"] is None
    assert "cache_hit" not in agg
    assert "cache_key" not in agg
    assert isinstance(agg["inputs"], list) and len(agg["inputs"]) >= 2
    assert "Aggregating results" in agg["stdout"]


def test_example_cache_events(run_pipe):
    r = run_pipe(EXAMPLE, EXAMPLE_CFG)
    assert r.returncode == 0, r.stderr
    comp = r.job_by_task("expensive_compute")
    for j, hit in zip(comp, [False, True, False, True]):
        assert_hit_miss_events(r, j, hit)
    agg = r.job_by_task("aggregate")[0]
    assert cache_events(r, agg["job_id"]) == []
    for e in all_cache_events(r):
        assert "job_id" in e


def test_example_existing_events_still_present(run_pipe):
    r = run_pipe(EXAMPLE, EXAMPLE_CFG)
    assert r.returncode == 0, r.stderr
    evs = [e["event"] for e in r.events]
    assert evs[0] == "TASK_STARTED"
    assert evs[-1] == "TASK_COMPLETED"
    for j in r.jobs:
        jid = j["job_id"]
        je = [e["event"] for e in r.events if e.get("job_id") == jid]
        assert je[0] == "TASK_STARTED"
        assert je[-1] == "TASK_COMPLETED"


def test_no_inputs_field_gives_null_inputs(run_pipe):
    r = run_pipe('''
task main {
    params: {}
    run: {
        echo hi
    }
}
''')
    assert r.returncode == 0, r.stderr
    j = r.jobs[0]
    assert j["inputs"] is None
    assert j["cache"] is None
    assert "cache_hit" not in j
    assert "cache_key" not in j
    assert all_cache_events(r) == []


# ---------------------------------------------------------------- strategies

def _content_pipe(strategy_line, extra=""):
    return '''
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
        enabled: true
        %s
        %s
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
        writer("one");
        reader();
        reader();
        writer("two");
        reader();
    }
}
''' % (strategy_line, extra)


def test_content_strategy_invalidates_on_input_change(run_pipe):
    r = run_pipe(_content_pipe('strategy: "content"'))
    assert r.returncode == 0, r.stderr
    assert lines(r.ws / "reads.txt") == ["one", "two"]
    rd = r.job_by_task("reader")
    assert [j["cache_hit"] for j in rd] == [False, True, False]
    assert rd[0]["cache_key"] == rd[1]["cache_key"]
    assert rd[0]["cache_key"] != rd[2]["cache_key"]
    assert rd[1]["stdout"] == "one"
    assert rd[2]["stdout"] == "two"
    assert_hit_miss_events(r, rd[0], False)
    assert_hit_miss_events(r, rd[1], True)
    assert_hit_miss_events(r, rd[2], False)


def test_default_strategy_is_content(run_pipe):
    r = run_pipe(_content_pipe(""))
    assert r.returncode == 0, r.stderr
    assert lines(r.ws / "reads.txt") == ["one", "two"]
    assert [j["cache_hit"] for j in r.job_by_task("reader")] == [False, True, False]


def test_glob_inputs_invalidate_on_change(run_pipe):
    r = run_pipe('''
task writer {
    params: { name: string; v: string }
    run: {
        mkdir -p data
        printf "${params.v}" > data/${params.name}.csv
    }
}
task reader {
    params: {}
    inputs: ["data/*.csv"]
    cache: {
        enabled: true
    }
    run: {
        echo run >> ${workspace}/reads.txt
        cat data/*.csv
    }
}
task main {
    params: {}
    requires: {
        writer("a", "1");
        reader();
        reader();
        writer("b", "2");
        reader();
        reader();
    }
}
''')
    assert r.returncode == 0, r.stderr
    assert len(lines(r.ws / "reads.txt")) == 2
    assert [j["cache_hit"] for j in r.job_by_task("reader")] == [False, True, False, True]


def test_always_strategy_ignores_input_change(run_pipe):
    r = run_pipe(_content_pipe('strategy: "always"'))
    assert r.returncode == 0, r.stderr
    assert lines(r.ws / "reads.txt") == ["one"]
    rd = r.job_by_task("reader")
    assert [j["cache_hit"] for j in rd] == [False, True, True]
    assert rd[2]["stdout"] == "one"


def test_stale_strategy_within_ttl_hits(run_pipe):
    pipe = '''
task step {
    params: { n: int }
    cache: {
        enabled: true
        strategy: "stale"
        ttl: {
            hours: 1
        }
    }
    run: {
        echo "${params.n}" >> ${workspace}/runs.txt
        echo "step ${params.n}"
    }
}
task main {
    params: {}
    requires: {
        step(1);
        step(1);
        step(2);
        step(1);
    }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 0, r.stderr
    assert lines(r.ws / "runs.txt") == ["1", "2"]
    st = r.job_by_task("step")
    assert [j["cache_hit"] for j in st] == [False, True, False, True]
    assert st[1]["stdout"] == st[0]["stdout"]


# ---------------------------------------------------------------- keys

KEY_PIPE = '''
task t {
    params: { a: int; b: string = "x" }
    cache: {
        enabled: true
        key: {
            %s
        }
    }
    run: {
        echo "${params.a}-${params.b}" >> ${workspace}/runs.txt
    }
}
task main {
    params: {}
    requires: {
        t(1, "x");
        t(1, "y");
        t(2, "x");
    }
}
'''


def test_params_affect_cache_key_by_default(run_pipe):
    r = run_pipe(KEY_PIPE % "")
    assert r.returncode == 0, r.stderr
    assert lines(r.ws / "runs.txt") == ["1-x", "1-y", "2-x"]
    tj = r.job_by_task("t")
    assert [j["cache_hit"] for j in tj] == [False, False, False]
    assert len({j["cache_key"] for j in tj}) == 3


def test_key_exclude_ignores_param(run_pipe):
    r = run_pipe(KEY_PIPE % 'exclude: ["b"]')
    assert r.returncode == 0, r.stderr
    assert lines(r.ws / "runs.txt") == ["1-x", "2-x"]
    tj = r.job_by_task("t")
    assert [j["cache_hit"] for j in tj] == [False, True, False]
    assert tj[0]["cache_key"] == tj[1]["cache_key"] != tj[2]["cache_key"]


def test_key_include_only_listed_params(run_pipe):
    r = run_pipe(KEY_PIPE % 'include: ["a"]')
    assert r.returncode == 0, r.stderr
    assert lines(r.ws / "runs.txt") == ["1-x", "2-x"]
    tj = r.job_by_task("t")
    assert [j["cache_hit"] for j in tj] == [False, True, False]


# ---------------------------------------------------------------- outputs

def test_cache_hit_restores_output_files(run_pipe):
    r = run_pipe('''
task produce {
    params: {}
    cache: {
        enabled: true
    }
    run: {
        echo run >> ${workspace}/runs.txt
        echo "payload" > result.txt
    }
    output: "prod"
}
task wipe {
    params: {}
    run: {
        rm -rf prod
    }
}
task main {
    params: {}
    requires: {
        produce();
        wipe();
        produce();
    }
    run: {
        cat prod/result.txt
    }
}
''')
    assert r.returncode == 0, r.stderr
    assert lines(r.ws / "runs.txt") == ["run"]
    assert (r.ws / "prod" / "result.txt").read_text().strip() == "payload"
    assert [j["cache_hit"] for j in r.job_by_task("produce")] == [False, True]
    main = r.job_by_task("main")[0]
    assert main["stdout"].strip() == "payload"


def test_cached_success_criteria_replayed(run_pipe):
    r = run_pipe('''
task check {
    params: {}
    cache: {
        enabled: true
    }
    run: {
        echo run >> ${workspace}/runs.txt
        echo "all good"
    }
    success: {
        good: contains(stdout, "all good")
    }
}
task main {
    params: {}
    requires: {
        check();
        check();
    }
}
''')
    assert r.returncode == 0, r.stderr
    assert lines(r.ws / "runs.txt") == ["run"]
    cj = r.job_by_task("check")
    assert [j["cache_hit"] for j in cj] == [False, True]
    assert cj[1]["success"] == {"good": True}
    assert cj[1]["stdout"] == cj[0]["stdout"]


# ---------------------------------------------------------------- disabled / config

DISABLED_PIPE = '''
task t {
    params: {}
    cache: {
        enabled: %s
    }
    run: {
        echo run >> ${workspace}/runs.txt
    }
}
task other {
    params: {}
    cache: {
        enabled: true
    }
    run: {
        echo other >> ${workspace}/others.txt
    }
}
task main {
    params: {}
    requires: {
        t();
        t();
        other();
        other();
    }
}
'''


def _assert_uncached(r, task, runs_file, label):
    assert lines(r.ws / runs_file) == [label, label]
    for j in r.job_by_task(task):
        assert j["cache"] is None
        assert "cache_hit" not in j
        assert "cache_key" not in j
        assert cache_events(r, j["job_id"]) == []


def test_task_cache_disabled_runs_every_time(run_pipe):
    r = run_pipe(DISABLED_PIPE % "false")
    assert r.returncode == 0, r.stderr
    _assert_uncached(r, "t", "runs.txt", "run")
    assert lines(r.ws / "others.txt") == ["other"]
    assert [j["cache_hit"] for j in r.job_by_task("other")] == [False, True]


def test_cache_disabled_by_default(run_pipe):
    r = run_pipe('''
task t {
    params: {}
    cache: {
        strategy: "content"
    }
    run: {
        echo run >> ${workspace}/runs.txt
    }
}
task main {
    params: {}
    requires: {
        t();
        t();
    }
}
''')
    assert r.returncode == 0, r.stderr
    _assert_uncached(r, "t", "runs.txt", "run")


def test_global_config_disables_cache(run_pipe):
    r = run_pipe(DISABLED_PIPE % "true", "[cache]\nenabled = false\n")
    assert r.returncode == 0, r.stderr
    _assert_uncached(r, "t", "runs.txt", "run")
    _assert_uncached(r, "other", "others.txt", "other")
    assert all_cache_events(r) == []


def test_global_config_enabled_keeps_cache(run_pipe):
    r = run_pipe(DISABLED_PIPE % "true", "[cache]\nenabled = true\n")
    assert r.returncode == 0, r.stderr
    assert lines(r.ws / "runs.txt") == ["run"]
    assert lines(r.ws / "others.txt") == ["other"]
    assert [j["cache_hit"] for j in r.job_by_task("t")] == [False, True]


def test_force_refresh_bypasses_cache(run_pipe):
    r = run_pipe(DISABLED_PIPE % "true", '[cache]\nenabled = true\nforce_refresh = ["t"]\n')
    assert r.returncode == 0, r.stderr
    _assert_uncached(r, "t", "runs.txt", "run")
    assert lines(r.ws / "others.txt") == ["other"]
    oj = r.job_by_task("other")
    assert [j["cache_hit"] for j in oj] == [False, True]
    assert_hit_miss_events(r, oj[0], False)
    assert_hit_miss_events(r, oj[1], True)


def test_task_location_directory_used(run_pipe, tmp_path):
    loc = tmp_path / "my-cache"
    r = run_pipe('''
task t {
    params: {}
    cache: {
        enabled: true
        location: "%s"
    }
    run: {
        echo run >> ${workspace}/runs.txt
    }
}
task main {
    params: {}
    requires: {
        t();
        t();
    }
}
''' % loc)
    assert r.returncode == 0, r.stderr
    assert lines(r.ws / "runs.txt") == ["run"]
    assert loc.is_dir()
    assert any(loc.rglob("*"))


def test_config_location_override(run_pipe, tmp_path):
    loc = tmp_path / "shared-cache"
    r = run_pipe('''
task t {
    params: {}
    cache: {
        enabled: true
    }
    run: {
        echo run >> ${workspace}/runs.txt
    }
}
task main {
    params: {}
    requires: {
        t();
        t();
    }
}
''', '[cache]\nenabled = true\nlocation = "%s"\n' % loc)
    assert r.returncode == 0, r.stderr
    assert lines(r.ws / "runs.txt") == ["run"]
    assert loc.is_dir()
    assert any(loc.rglob("*"))


# ---------------------------------------------------------------- errors

def test_cache_error_unusable_location(run_pipe, tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory")
    r = run_pipe('''
task t {
    params: {}
    cache: {
        enabled: true
        location: "%s"
    }
    run: {
        echo run
    }
}
task main {
    params: {}
    requires: {
        t();
    }
}
''' % (blocker / "cache"))
    assert r.returncode == 5, (r.returncode, r.stderr)
    assert r.stderr.strip().startswith("CACHE_ERROR:"), r.stderr
