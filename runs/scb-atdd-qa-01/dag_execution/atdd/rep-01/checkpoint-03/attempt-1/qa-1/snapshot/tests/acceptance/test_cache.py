"""Acceptance tests for the task cache extension (checkpoint 2)."""

CACHE_EVENTS = ("CACHE_CHECK", "CACHE_MISS", "CACHE_HIT")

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
        echo "ran" >> ${workspace}/count_${params.value}.txt;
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

task main {
    requires: { aggregate(); }
}
'''


def compute_jobs(r, name="expensive_compute"):
    return sorted((j for j in r.jobs() if j["task"] == name), key=lambda j: j["job_id"])


def cache_events(r):
    return [e for e in r.events() if e["event"] in CACHE_EVENTS]


def count_runs(r, fname):
    p = r.ws_dir / fname
    if not p.exists():
        return 0
    return len([l for l in p.read_text().splitlines() if l.strip()])


# ---------------------------------------------------------------- example

def test_example_succeeds_and_computes_sum(run_pipe):
    r = run_pipe(EXAMPLE)
    assert r.returncode == 0, r.stderr
    assert (r.ws_dir / "aggregated" / "total.txt").read_text().strip() == "Sum: 500"
    assert (r.ws_dir / "aggregated" / "compute_10" / "result.txt").read_text().strip() == "100"
    assert (r.ws_dir / "aggregated" / "compute_20" / "result.txt").read_text().strip() == "400"


def test_example_command_executed_once_per_distinct_params(run_pipe):
    r = run_pipe(EXAMPLE)
    assert r.returncode == 0, r.stderr
    assert count_runs(r, "count_10.txt") == 1
    assert count_runs(r, "count_20.txt") == 1


def test_example_job_records_cache_fields(run_pipe):
    r = run_pipe(EXAMPLE)
    assert r.returncode == 0, r.stderr
    jobs = compute_jobs(r)
    assert [j["params"] for j in jobs] == [{"value": 10}, {"value": 10}, {"value": 20}, {"value": 10}]
    assert [j["cache_hit"] for j in jobs] == [False, True, False, True]
    for j in jobs:
        assert isinstance(j["cache"], dict)
        assert isinstance(j["cache_key"], str) and j["cache_key"]
        assert "inputs" in j
    keys = [j["cache_key"] for j in jobs]
    assert keys[0] == keys[1] == keys[3]
    assert keys[0] != keys[2]


def test_example_cached_jobs_replay_result(run_pipe):
    r = run_pipe(EXAMPLE)
    assert r.returncode == 0, r.stderr
    jobs = compute_jobs(r)
    first, hit = jobs[0], jobs[1]
    assert "Computing expensive operation for 10" in first["stdout"]
    assert hit["stdout"] == first["stdout"]
    assert hit["stderr"] == first["stderr"]
    assert hit["exit_code"] == first["exit_code"] == 0
    assert hit["success"] == first["success"]


def test_example_non_cacheable_task_fields(run_pipe):
    r = run_pipe(EXAMPLE)
    assert r.returncode == 0, r.stderr
    agg = compute_jobs(r, "aggregate")
    assert len(agg) == 1
    a = agg[0]
    assert a["cache"] is None
    assert "cache_hit" not in a
    assert "cache_key" not in a
    assert isinstance(a["inputs"], list)
    assert len(a["inputs"]) == 2
    assert any(str(i).endswith("compute_10/result.txt") for i in a["inputs"])
    assert any(str(i).endswith("compute_20/result.txt") for i in a["inputs"])
    main = compute_jobs(r, "main")[0]
    assert main["cache"] is None
    assert main["inputs"] is None
    assert "cache_hit" not in main


def test_example_cache_events(run_pipe):
    r = run_pipe(EXAMPLE)
    assert r.returncode == 0, r.stderr
    jobs = compute_jobs(r)
    ids = [j["job_id"] for j in jobs]
    evs = cache_events(r)
    for e in evs:
        assert "job_id" in e
    checks = [e["job_id"] for e in evs if e["event"] == "CACHE_CHECK"]
    misses = [e["job_id"] for e in evs if e["event"] == "CACHE_MISS"]
    hits = [e["job_id"] for e in evs if e["event"] == "CACHE_HIT"]
    assert sorted(checks) == sorted(ids)
    assert sorted(misses) == sorted([ids[0], ids[2]])
    assert sorted(hits) == sorted([ids[1], ids[3]])
    # cache events only for the cacheable task
    other = {j["job_id"] for j in r.jobs() if j["task"] != "expensive_compute"}
    assert not any(e["job_id"] in other for e in evs)


def test_example_check_precedes_hit_or_miss(run_pipe):
    r = run_pipe(EXAMPLE)
    assert r.returncode == 0, r.stderr
    evs = r.events()
    resolved = {e["job_id"] for e in evs if e["event"] in ("CACHE_HIT", "CACHE_MISS")}
    assert len(resolved) == 4
    for jid in resolved:
        idx_check = next(i for i, e in enumerate(evs) if e["event"] == "CACHE_CHECK" and e["job_id"] == jid)
        idx_res = next(i for i, e in enumerate(evs)
                       if e["event"] in ("CACHE_HIT", "CACHE_MISS") and e["job_id"] == jid)
        assert idx_check < idx_res


# ---------------------------------------------------------------- disabled

COUNTER_TASK = r'''
task work {
    params: { value: int }
    cache: { enabled: %s }
    run: {
        echo "ran" >> ${workspace}/count.txt;
        echo "v=${params.value}";
    }
}
task main {
    requires: { work(1); work(1); work(1); }
}
'''


def test_cache_disabled_in_task_runs_every_time(run_pipe):
    r = run_pipe(COUNTER_TASK % "false")
    assert r.returncode == 0, r.stderr
    assert count_runs(r, "count.txt") == 3
    assert cache_events(r) == []
    for j in compute_jobs(r, "work"):
        assert j["cache"] is None
        assert "cache_hit" not in j
        assert "cache_key" not in j


def test_no_cache_block_runs_every_time(run_pipe):
    pipe = r'''
task work {
    params: { value: int }
    run: { echo "ran" >> ${workspace}/count.txt; }
}
task main {
    requires: { work(1); work(1); }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 0, r.stderr
    assert count_runs(r, "count.txt") == 2
    assert cache_events(r) == []
    for j in compute_jobs(r, "work"):
        assert j["cache"] is None
        assert j["inputs"] is None
        assert "cache_hit" not in j


def test_enabled_task_caches(run_pipe):
    r = run_pipe(COUNTER_TASK % "true")
    assert r.returncode == 0, r.stderr
    assert count_runs(r, "count.txt") == 1
    assert [j["cache_hit"] for j in compute_jobs(r, "work")] == [False, True, True]


def test_global_config_disables_cache(run_pipe):
    r = run_pipe(COUNTER_TASK % "true", config_text="[cache]\nenabled = false\n")
    assert r.returncode == 0, r.stderr
    assert count_runs(r, "count.txt") == 3
    assert cache_events(r) == []
    for j in compute_jobs(r, "work"):
        assert j["cache"] is None
        assert "cache_hit" not in j
        assert "cache_key" not in j


def test_global_config_enabled_still_caches(run_pipe):
    r = run_pipe(COUNTER_TASK % "true", config_text="[cache]\nenabled = true\n")
    assert r.returncode == 0, r.stderr
    assert count_runs(r, "count.txt") == 1


def test_force_refresh_task_never_uses_cache(run_pipe):
    pipe = r'''
task work {
    params: { value: int }
    cache: { enabled: true }
    run: { echo "ran" >> ${workspace}/count.txt; }
}
task other {
    params: { value: int }
    cache: { enabled: true }
    run: { echo "ran" >> ${workspace}/other.txt; }
}
task main {
    requires: { work(1); work(1); other(1); other(1); }
}
'''
    r = run_pipe(pipe, config_text='[cache]\nenabled = true\nforce_refresh = ["work"]\n')
    assert r.returncode == 0, r.stderr
    assert count_runs(r, "count.txt") == 2
    assert count_runs(r, "other.txt") == 1
    work_ids = {j["job_id"] for j in compute_jobs(r, "work")}
    for j in compute_jobs(r, "work"):
        assert j["cache"] is None
        assert "cache_hit" not in j
        assert "cache_key" not in j
    evs = cache_events(r)
    assert not any(e["job_id"] in work_ids for e in evs)
    assert [j["cache_hit"] for j in compute_jobs(r, "other")] == [False, True]


# ---------------------------------------------------------------- keys

def test_different_params_miss(run_pipe):
    pipe = r'''
task work {
    params: { value: int }
    cache: { enabled: true }
    run: { echo "ran ${params.value}" >> ${workspace}/count.txt; }
}
task main {
    requires: { work(1); work(2); work(3); }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 0, r.stderr
    assert count_runs(r, "count.txt") == 3
    jobs = compute_jobs(r, "work")
    assert [j["cache_hit"] for j in jobs] == [False, False, False]
    assert len({j["cache_key"] for j in jobs}) == 3


def test_key_exclude_ignores_param(run_pipe):
    pipe = r'''
task work {
    params: { value: int, note: string }
    cache: {
        enabled: true
        key: { exclude: ["note"] }
    }
    run: { echo "ran" >> ${workspace}/count.txt; }
}
task main {
    requires: { work(1, "a"); work(1, "b"); work(2, "a"); }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 0, r.stderr
    assert count_runs(r, "count.txt") == 2
    jobs = compute_jobs(r, "work")
    assert [j["cache_hit"] for j in jobs] == [False, True, False]
    assert jobs[0]["cache_key"] == jobs[1]["cache_key"] != jobs[2]["cache_key"]


def test_key_include_only_listed_params(run_pipe):
    pipe = r'''
task work {
    params: { value: int, note: string }
    cache: {
        enabled: true
        key: { include: ["value"] }
    }
    run: { echo "ran" >> ${workspace}/count.txt; }
}
task main {
    requires: { work(1, "a"); work(1, "b"); work(2, "b"); }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 0, r.stderr
    assert count_runs(r, "count.txt") == 2
    assert [j["cache_hit"] for j in compute_jobs(r, "work")] == [False, True, False]


# ---------------------------------------------------------------- strategies

INPUT_PIPE = r'''
task setup {
    params: { content: string }
    run: { echo "${params.content}" > ${workspace}/data.txt; }
}
task reader {
    inputs: ["data.txt"]
    cache: {
        enabled: true
        %s
    }
    run: {
        echo "ran" >> ${workspace}/count.txt;
        cat ${workspace}/data.txt;
    }
}
task main {
    requires: {
        setup("one");
        reader();
        reader();
        setup("two");
        reader();
    }
}
'''


def test_content_strategy_detects_input_change(run_pipe):
    r = run_pipe(INPUT_PIPE % 'strategy: "content"')
    assert r.returncode == 0, r.stderr
    assert count_runs(r, "count.txt") == 2
    jobs = compute_jobs(r, "reader")
    assert [j["cache_hit"] for j in jobs] == [False, True, False]
    assert jobs[0]["cache_key"] != jobs[2]["cache_key"]
    assert "one" in jobs[0]["stdout"]
    assert "one" in jobs[1]["stdout"]
    assert "two" in jobs[2]["stdout"]


def test_default_strategy_is_content(run_pipe):
    r = run_pipe(INPUT_PIPE % "")
    assert r.returncode == 0, r.stderr
    assert count_runs(r, "count.txt") == 2
    assert [j["cache_hit"] for j in compute_jobs(r, "reader")] == [False, True, False]


def test_content_strategy_unchanged_rewrite_hits(run_pipe):
    pipe = (INPUT_PIPE % 'strategy: "content"').replace('setup("two")', 'setup("one")')
    r = run_pipe(pipe)
    assert r.returncode == 0, r.stderr
    assert count_runs(r, "count.txt") == 1
    assert [j["cache_hit"] for j in compute_jobs(r, "reader")] == [False, True, True]


def test_input_glob_detects_change(run_pipe):
    pipe = r'''
task setup {
    params: { name: string, content: string }
    run: { mkdir -p ${workspace}/d; echo "${params.content}" > ${workspace}/d/${params.name}.csv; }
}
task reader {
    inputs: ["d/*.csv"]
    cache: { enabled: true }
    run: { echo "ran" >> ${workspace}/count.txt; }
}
task main {
    requires: {
        setup("a", "1");
        reader();
        reader();
        setup("b", "2");
        reader();
    }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 0, r.stderr
    assert count_runs(r, "count.txt") == 2
    assert [j["cache_hit"] for j in compute_jobs(r, "reader")] == [False, True, False]


def test_always_strategy_ignores_input_change(run_pipe):
    r = run_pipe(INPUT_PIPE % 'strategy: "always"')
    assert r.returncode == 0, r.stderr
    assert count_runs(r, "count.txt") == 1
    jobs = compute_jobs(r, "reader")
    assert [j["cache_hit"] for j in jobs] == [False, True, True]
    assert "one" in jobs[2]["stdout"]


def test_stale_strategy_within_ttl_hits(run_pipe):
    r = run_pipe(INPUT_PIPE % 'strategy: "stale"\n        ttl: { days: 1 }')
    assert r.returncode == 0, r.stderr
    jobs = compute_jobs(r, "reader")
    assert jobs[0]["cache_hit"] is False
    assert jobs[1]["cache_hit"] is True
    assert count_runs(r, "count.txt") <= 2


def test_cache_field_reflects_config(run_pipe):
    r = run_pipe(INPUT_PIPE % 'strategy: "always"')
    assert r.returncode == 0, r.stderr
    j = compute_jobs(r, "reader")[0]
    assert isinstance(j["cache"], dict)
    assert j["cache"].get("enabled") is True
    assert j["cache"].get("strategy") == "always"
    assert isinstance(j["inputs"], list) and len(j["inputs"]) == 1
    assert str(j["inputs"][0]).endswith("data.txt")


# ---------------------------------------------------------------- failure / success criteria

def test_success_criteria_replayed_from_cache(run_pipe):
    pipe = r'''
task work {
    params: { value: int }
    cache: { enabled: true }
    run: { echo "ran" >> ${workspace}/count.txt; echo "hello ${params.value}"; }
    success: {
        greeted: contains(stdout, "hello")
    }
}
task main {
    requires: { work(1); work(1); }
}
'''
    r = run_pipe(pipe)
    assert r.returncode == 0, r.stderr
    assert count_runs(r, "count.txt") == 1
    jobs = compute_jobs(r, "work")
    assert jobs[0]["success"] == {"greeted": True}
    assert jobs[1]["success"] == {"greeted": True}
    assert jobs[1]["cache_hit"] is True


# ---------------------------------------------------------------- location / errors

def test_config_location_used(run_pipe, tmp_path):
    loc = tmp_path / "shared-cache"
    r = run_pipe(COUNTER_TASK % "true", config_text=f'[cache]\nenabled = true\nlocation = "{loc}"\n')
    assert r.returncode == 0, r.stderr
    assert count_runs(r, "count.txt") == 1
    assert loc.is_dir()
    assert any(loc.rglob("*"))


def test_cache_location_is_file_is_cache_error(run_pipe, tmp_path):
    loc = tmp_path / "not-a-dir"
    loc.write_text("blocking file\n")
    r = run_pipe(COUNTER_TASK % "true", config_text=f'[cache]\nenabled = true\nlocation = "{loc}"\n')
    assert r.returncode == 5, (r.returncode, r.stderr)
    assert r.stderr.startswith("CACHE_ERROR:") or "\nCACHE_ERROR:" in r.stderr
