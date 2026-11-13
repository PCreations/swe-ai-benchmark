"""Acceptance tests for task caching (checkpoint 2)."""

CACHE_EVENTS = {"CACHE_CHECK", "CACHE_MISS", "CACHE_HIT"}

EXAMPLE_PIPE = r'''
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
        echo "${params.value}" >> ${workspace}/runs.log;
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


def runs_log(r):
    p = r.workspace / "runs.log"
    if not p.exists():
        return []
    return p.read_text().split()


def cache_events(r, job_id=None):
    return [e for e in r.events if e["event"] in CACHE_EVENTS
            and (job_id is None or e["job_id"] == job_id)]


def jobs_of(r, task):
    return [j for j in r.jobs if j["task"] == task]


# ---------------------------------------------------------------- example

def test_example_runs_successfully(run_pipe):
    r = run_pipe(EXAMPLE_PIPE, EXAMPLE_CFG)
    assert r.returncode == 0, r.stderr
    assert (r.workspace / "aggregated" / "total.txt").read_text().strip() == "Sum: 500"
    assert (r.workspace / "compute_10" / "result.txt").read_text().strip() == "100"
    assert (r.workspace / "compute_20" / "result.txt").read_text().strip() == "400"


def test_example_executes_each_distinct_call_once(run_pipe):
    r = run_pipe(EXAMPLE_PIPE, EXAMPLE_CFG)
    assert r.returncode == 0, r.stderr
    assert sorted(runs_log(r)) == ["10", "20"]


def test_example_job_records_cache_fields(run_pipe):
    r = run_pipe(EXAMPLE_PIPE, EXAMPLE_CFG)
    assert r.returncode == 0, r.stderr
    comp = jobs_of(r, "expensive_compute")
    assert [j["params"] for j in comp] == [
        {"value": 10}, {"value": 10}, {"value": 20}, {"value": 10}]
    assert [j["cache_hit"] for j in comp] == [False, True, False, True]
    for j in comp:
        assert isinstance(j["cache"], dict)
        assert j["cache"].get("enabled") is True
        assert isinstance(j["cache_key"], str) and j["cache_key"]
        assert "inputs" in j
        assert j["output"] == f"compute_{j['params']['value']}"
    assert comp[0]["cache_key"] == comp[1]["cache_key"] == comp[3]["cache_key"]
    assert comp[0]["cache_key"] != comp[2]["cache_key"]


def test_cache_hit_restores_stdout_and_exit_code(run_pipe):
    r = run_pipe(EXAMPLE_PIPE, EXAMPLE_CFG)
    assert r.returncode == 0, r.stderr
    comp = jobs_of(r, "expensive_compute")
    for hit in (comp[1], comp[3]):
        assert hit["exit_code"] == 0
        assert hit["stdout"] == comp[0]["stdout"]
        assert "Computing expensive operation for 10" in hit["stdout"]
        assert hit["stderr"] == comp[0]["stderr"]


def test_example_non_cacheable_job_record(run_pipe):
    r = run_pipe(EXAMPLE_PIPE, EXAMPLE_CFG)
    assert r.returncode == 0, r.stderr
    (agg,) = jobs_of(r, "aggregate")
    assert agg["cache"] is None
    assert "cache_hit" not in agg
    assert "cache_key" not in agg
    assert isinstance(agg["inputs"], list)
    assert len(agg["inputs"]) == 2
    assert agg["inputs"][0].endswith("compute_10/result.txt")
    assert agg["inputs"][1].endswith("compute_20/result.txt")


def test_inputs_null_when_absent(run_pipe):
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


def test_example_stdout_cache_events(run_pipe):
    r = run_pipe(EXAMPLE_PIPE, EXAMPLE_CFG)
    assert r.returncode == 0, r.stderr
    comp_ids = [j["job_id"] for j in jobs_of(r, "expensive_compute")]
    expected = ["CACHE_MISS", "CACHE_HIT", "CACHE_MISS", "CACHE_HIT"]
    for jid, outcome in zip(comp_ids, expected):
        evs = [e["event"] for e in cache_events(r, jid)]
        assert evs == ["CACHE_CHECK", outcome], (jid, evs)
    (agg,) = jobs_of(r, "aggregate")
    assert cache_events(r, agg["job_id"]) == []


# ---------------------------------------------------------- config overrides

def test_global_cache_disabled(run_pipe):
    r = run_pipe(EXAMPLE_PIPE, EXAMPLE_CFG + "[cache]\nenabled = false\n")
    assert r.returncode == 0, r.stderr
    assert runs_log(r) == ["10", "10", "20", "10"]
    assert cache_events(r) == []
    for j in r.jobs:
        assert j["cache"] is None
        assert "cache_hit" not in j
        assert "cache_key" not in j
    assert (r.workspace / "aggregated" / "total.txt").read_text().strip() == "Sum: 500"


def test_force_refresh_task(run_pipe):
    r = run_pipe(EXAMPLE_PIPE, EXAMPLE_CFG +
                 '[cache]\nenabled = true\nforce_refresh = ["expensive_compute"]\n')
    assert r.returncode == 0, r.stderr
    assert runs_log(r) == ["10", "10", "20", "10"]
    assert cache_events(r) == []
    for j in jobs_of(r, "expensive_compute"):
        assert j["cache"] is None
        assert "cache_hit" not in j
        assert "cache_key" not in j


def test_config_cache_location(run_pipe, tmp_path):
    loc = tmp_path / "shared-cache"
    r = run_pipe(EXAMPLE_PIPE, EXAMPLE_CFG +
                 f'[cache]\nenabled = true\nlocation = "{loc}"\n')
    assert r.returncode == 0, r.stderr
    assert sorted(runs_log(r)) == ["10", "20"]
    assert loc.is_dir()
    assert any(loc.rglob("*"))


def test_cache_location_unusable_is_cache_error(run_pipe, tmp_path):
    loc = tmp_path / "not_a_dir"
    loc.write_text("i am a file\n")
    r = run_pipe(EXAMPLE_PIPE, EXAMPLE_CFG +
                 f'[cache]\nenabled = true\nlocation = "{loc}"\n')
    assert r.returncode == 5
    assert r.stderr.startswith("CACHE_ERROR:")


# ------------------------------------------------------------- cache keys

KEY_PIPE = r'''
task work {
    params: {
        a: int
        b: int
    }
    cache: {
        enabled: true
        key: {
            %s
        }
    }
    run: {
        echo "${params.a}-${params.b}" >> ${workspace}/runs.log
    }
}

task main {
    params: {}
    requires: {
        work(1, 1);
        work(1, 2);
        work(2, 2);
    }
    run: {
        echo done
    }
}
'''


def test_key_include_only_listed_params(run_pipe):
    r = run_pipe(KEY_PIPE % 'include: ["a"]')
    assert r.returncode == 0, r.stderr
    assert runs_log(r) == ["1-1", "2-2"]
    assert [j["cache_hit"] for j in jobs_of(r, "work")] == [False, True, False]


def test_key_exclude_params(run_pipe):
    r = run_pipe(KEY_PIPE % 'exclude: ["b"]')
    assert r.returncode == 0, r.stderr
    assert runs_log(r) == ["1-1", "2-2"]
    assert [j["cache_hit"] for j in jobs_of(r, "work")] == [False, True, False]


def test_different_params_without_key_config_miss(run_pipe):
    r = run_pipe(KEY_PIPE.replace("key: {\n            %s\n        }", ""))
    assert r.returncode == 0, r.stderr
    assert runs_log(r) == ["1-1", "1-2", "2-2"]
    assert [j["cache_hit"] for j in jobs_of(r, "work")] == [False, False, False]


# ---------------------------------------------------------- strategies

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
    inputs: ["%s"]
    cache: {
        enabled: true
        %s
    }
    run: {
        cat data/in.txt >> ${workspace}/runs.log
    }
}

task main {
    params: {}
    requires: {
        write("x");
        process();
        process();
        write("y");
        process();
        write("x");
        process();
    }
    run: {
        echo done
    }
}
'''


def test_content_strategy_detects_input_changes(run_pipe):
    r = run_pipe(STRATEGY_PIPE % ("data/in.txt", 'strategy: "content"'))
    assert r.returncode == 0, r.stderr
    hits = [j["cache_hit"] for j in jobs_of(r, "process")]
    assert hits == [False, True, False, True]
    assert runs_log(r) == ["x", "y"]


def test_default_strategy_is_content(run_pipe):
    r = run_pipe(STRATEGY_PIPE % ("data/in.txt", ""))
    assert r.returncode == 0, r.stderr
    hits = [j["cache_hit"] for j in jobs_of(r, "process")]
    assert hits == [False, True, False, True]
    assert runs_log(r) == ["x", "y"]


def test_content_strategy_with_glob_inputs(run_pipe):
    r = run_pipe(STRATEGY_PIPE % ("data/*.txt", 'strategy: "content"'))
    assert r.returncode == 0, r.stderr
    hits = [j["cache_hit"] for j in jobs_of(r, "process")]
    assert hits == [False, True, False, True]
    assert runs_log(r) == ["x", "y"]


def test_always_strategy_ignores_input_changes(run_pipe):
    r = run_pipe(STRATEGY_PIPE % ("data/in.txt", 'strategy: "always"'))
    assert r.returncode == 0, r.stderr
    hits = [j["cache_hit"] for j in jobs_of(r, "process")]
    assert hits == [False, True, True, True]
    assert runs_log(r) == ["x"]


def test_stale_strategy_within_ttl_hits(run_pipe):
    r = run_pipe(STRATEGY_PIPE % ("data/in.txt",
                                  'strategy: "stale"\n        ttl: {\n            hours: 1\n        }'))
    assert r.returncode == 0, r.stderr
    hits = [j["cache_hit"] for j in jobs_of(r, "process")]
    assert hits[0] is False
    assert all(hits[1:])
    assert runs_log(r) == ["x"]


# ------------------------------------------------- outputs and success

OUTPUT_PIPE = r'''
task gen {
    params: {
        n: int
    }
    cache: {
        enabled: true
    }
    run: {
        echo "gen ${params.n}"
        echo "${params.n}" >> ${workspace}/runs.log
        echo "payload-${params.n}" > out.txt
    }
    success: {
        made: contains(stdout, "gen")
    }
    output: "gen_${params.n}"
}

task wipe {
    params: {}
    run: {
        rm -rf gen_1
    }
}

task main {
    params: {}
    requires: {
        gen(1);
        wipe();
        gen(1);
    }
    run: {
        cat gen_1/out.txt
    }
}
'''


def test_cache_hit_restores_output_files_and_success(run_pipe):
    r = run_pipe(OUTPUT_PIPE)
    assert r.returncode == 0, r.stderr
    assert runs_log(r) == ["1"]
    assert (r.workspace / "gen_1" / "out.txt").read_text().strip() == "payload-1"
    gens = jobs_of(r, "gen")
    assert [j["cache_hit"] for j in gens] == [False, True]
    assert gens[1]["success"] == {"made": True}
    assert gens[1]["stdout"] == gens[0]["stdout"]
    main = r.job(1)
    assert main["stdout"].strip() == "payload-1"
