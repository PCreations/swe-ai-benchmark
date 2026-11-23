"""Acceptance tests for checkpoint 2: task caching."""
import os

CACHE_EVENTS = {"CACHE_CHECK", "CACHE_MISS", "CACHE_HIT"}


SPEC_EXAMPLE = """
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
        expensive_compute(10);
        expensive_compute(10);
        expensive_compute(20);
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
"""

ENTRY_AGG = 'entry = "aggregate"\n'


def _compute_jobs(r):
    return sorted((j for j in r.jobs if j["task"] == "expensive_compute"),
                  key=lambda j: j["job_id"])


# ---------------------------------------------------------------- spec example

def test_spec_example_runs_each_distinct_call_once(run_pipe):
    r = run_pipe(SPEC_EXAMPLE, config_text=ENTRY_AGG)
    assert r.returncode == 0, r.stderr
    # expensive work only executed for 10 and 20 once each
    assert (r.ws / "runs.log").read_text() == "10\n20\n"
    # nested outputs are relative to the parent task's output directory
    assert (r.ws / "aggregated" / "compute_10" / "result.txt").read_text() == "100\n"
    assert (r.ws / "aggregated" / "compute_20" / "result.txt").read_text() == "400\n"
    assert (r.ws / "aggregated" / "total.txt").read_text() == "Sum: 500\n"


def test_spec_example_job_cache_fields(run_pipe):
    r = run_pipe(SPEC_EXAMPLE, config_text=ENTRY_AGG)
    assert r.returncode == 0, r.stderr
    cj = _compute_jobs(r)
    assert len(cj) == 4
    assert [j["params"] for j in cj] == [{"value": 10}, {"value": 10}, {"value": 20}, {"value": 10}]
    assert [j["cache_hit"] for j in cj] == [False, True, False, True]
    keys = [j["cache_key"] for j in cj]
    assert all(isinstance(k, str) and k for k in keys)
    assert keys[0] == keys[1] == keys[3]
    assert keys[2] != keys[0]
    for j in cj:
        assert isinstance(j["cache"], dict)
        assert j["cache"]["enabled"] is True


def test_cache_hit_reproduces_stdout_and_exit_code(run_pipe):
    r = run_pipe(SPEC_EXAMPLE, config_text=ENTRY_AGG)
    assert r.returncode == 0, r.stderr
    cj = _compute_jobs(r)
    assert cj[0]["stdout"] == "Computing expensive operation for 10\n"
    assert cj[1]["stdout"] == cj[0]["stdout"]
    assert cj[3]["stdout"] == cj[0]["stdout"]
    assert cj[1]["exit_code"] == 0
    assert cj[1]["stderr"] == cj[0]["stderr"]
    assert cj[1]["output"] == cj[0]["output"] == "aggregated/compute_10"


def test_non_cacheable_task_job_fields(run_pipe):
    r = run_pipe(SPEC_EXAMPLE, config_text=ENTRY_AGG)
    assert r.returncode == 0, r.stderr
    agg = [j for j in r.jobs if j["task"] == "aggregate"][0]
    assert agg["cache"] is None
    assert "cache_hit" not in agg
    assert "cache_key" not in agg
    inputs = agg["inputs"]
    assert isinstance(inputs, list) and len(inputs) == 2
    assert inputs[0].endswith("compute_10/result.txt")
    assert inputs[1].endswith("compute_20/result.txt")
    for p in inputs:
        assert os.path.isabs(p), p


def test_inputs_null_when_absent(run_pipe):
    r = run_pipe("""
task main {
    params: {}
    run: { echo "hi" }
}
""")
    assert r.returncode == 0, r.stderr
    j = r.job(1)
    assert j["inputs"] is None
    assert j["cache"] is None
    assert "cache_hit" not in j
    assert "cache_key" not in j


def test_cache_events_emitted(run_pipe):
    r = run_pipe(SPEC_EXAMPLE, config_text=ENTRY_AGG)
    assert r.returncode == 0, r.stderr
    evs = r.events
    for e in evs:
        assert "event" in e and "job_id" in e
    cj = _compute_jobs(r)
    by_job = {}
    for e in evs:
        by_job.setdefault(e["job_id"], []).append(e["event"])
    first, second = cj[0]["job_id"], cj[1]["job_id"]
    assert "CACHE_CHECK" in by_job[first]
    assert "CACHE_MISS" in by_job[first]
    assert "CACHE_HIT" not in by_job[first]
    assert "CACHE_CHECK" in by_job[second]
    assert "CACHE_HIT" in by_job[second]
    assert "CACHE_MISS" not in by_job[second]
    assert by_job[first].index("CACHE_CHECK") < by_job[first].index("CACHE_MISS")
    agg_id = [j for j in r.jobs if j["task"] == "aggregate"][0]["job_id"]
    assert not CACHE_EVENTS & set(by_job[agg_id])


# ---------------------------------------------------------------- config overrides

def test_global_cache_disabled(run_pipe):
    r = run_pipe(SPEC_EXAMPLE, config_text=ENTRY_AGG + "[cache]\nenabled = false\n")
    assert r.returncode == 0, r.stderr
    assert (r.ws / "runs.log").read_text() == "10\n10\n20\n10\n"
    assert not any(e["event"] in CACHE_EVENTS for e in r.events)
    for j in r.jobs:
        assert j["cache"] is None
        assert "cache_hit" not in j
        assert "cache_key" not in j
    assert (r.ws / "aggregated" / "total.txt").read_text() == "Sum: 500\n"


def test_force_refresh_task(run_pipe):
    r = run_pipe(SPEC_EXAMPLE, config_text=ENTRY_AGG
                 + '[cache]\nenabled = true\nforce_refresh = ["expensive_compute"]\n')
    assert r.returncode == 0, r.stderr
    assert (r.ws / "runs.log").read_text() == "10\n10\n20\n10\n"
    assert not any(e["event"] in CACHE_EVENTS for e in r.events)
    for j in _compute_jobs(r):
        assert j["cache"] is None
        assert "cache_hit" not in j
        assert "cache_key" not in j


def test_force_refresh_only_affects_listed_tasks(run_pipe):
    pipe = SPEC_EXAMPLE + """
task other {
    params: {}
    cache: { enabled: true }
    run: { echo "o" >> ${workspace}/other.log }
}
task main {
    params: {}
    requires: {
        aggregate();
        other();
        other();
    }
}
"""
    r = run_pipe(pipe, config_text='[cache]\nenabled = true\nforce_refresh = ["other"]\n')
    assert r.returncode == 0, r.stderr
    assert (r.ws / "other.log").read_text() == "o\no\n"
    assert (r.ws / "runs.log").read_text() == "10\n20\n"


def test_config_cache_location(run_pipe, tmp_path):
    loc = tmp_path / "shared-cache"
    r = run_pipe(SPEC_EXAMPLE, config_text=ENTRY_AGG
                 + f'[cache]\nenabled = true\nlocation = "{loc}"\n')
    assert r.returncode == 0, r.stderr
    assert (r.ws / "runs.log").read_text() == "10\n20\n"
    assert loc.is_dir()
    assert any(loc.iterdir())


# ---------------------------------------------------------------- strategies & keys

CONTENT_PIPE = """
task reader {
    params: {}
    inputs: ["data.txt"]
    cache: {
        enabled: true
        strategy: "%STRATEGY%"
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
task main {
    params: {}
    requires: {
        writer("a");
        reader();
        reader();
        writer("b");
        reader();
    }
}
"""


def _reader_jobs(r):
    return sorted((j for j in r.jobs if j["task"] == "reader"), key=lambda j: j["job_id"])


def test_content_strategy_detects_input_change(run_pipe):
    r = run_pipe(CONTENT_PIPE.replace("%STRATEGY%", "content"))
    assert r.returncode == 0, r.stderr
    rj = _reader_jobs(r)
    assert [j["cache_hit"] for j in rj] == [False, True, False]
    assert [j["stdout"] for j in rj] == ["a\n", "a\n", "b\n"]
    assert rj[0]["cache_key"] == rj[1]["cache_key"]
    assert rj[2]["cache_key"] != rj[0]["cache_key"]
    assert (r.ws / "reads.log").read_text() == "r\nr\n"


def test_default_strategy_is_content(run_pipe):
    pipe = CONTENT_PIPE.replace('        strategy: "%STRATEGY%"\n', "")
    r = run_pipe(pipe)
    assert r.returncode == 0, r.stderr
    assert [j["cache_hit"] for j in _reader_jobs(r)] == [False, True, False]


def test_always_strategy_ignores_input_change(run_pipe):
    r = run_pipe(CONTENT_PIPE.replace("%STRATEGY%", "always"))
    assert r.returncode == 0, r.stderr
    rj = _reader_jobs(r)
    assert [j["cache_hit"] for j in rj] == [False, True, True]
    assert [j["stdout"] for j in rj] == ["a\n", "a\n", "a\n"]
    assert (r.ws / "reads.log").read_text() == "r\n"


def test_stale_strategy_within_ttl_hits(run_pipe):
    r = run_pipe("""
task work {
    params: {}
    cache: {
        enabled: true
        strategy: "stale"
        ttl: { days: 1 }
    }
    run: { echo "w" >> ${workspace}/work.log }
}
task main {
    params: {}
    requires: { work(); work(); }
}
""")
    assert r.returncode == 0, r.stderr
    wj = sorted((j for j in r.jobs if j["task"] == "work"), key=lambda j: j["job_id"])
    assert [j["cache_hit"] for j in wj] == [False, True]
    assert (r.ws / "work.log").read_text() == "w\n"


def test_glob_inputs_content_change(run_pipe):
    r = run_pipe("""
task reader {
    params: {}
    inputs: ["data/*.txt"]
    cache: { enabled: true }
    run: { echo "r" >> ${workspace}/reads.log }
}
task add {
    params: { n: string }
    run: { mkdir -p data; echo "${params.n}" > data/${params.n}.txt }
}
task main {
    params: {}
    requires: {
        add("one");
        reader();
        reader();
        add("two");
        reader();
    }
}
""")
    assert r.returncode == 0, r.stderr
    assert [j["cache_hit"] for j in _reader_jobs(r)] == [False, True, False]
    assert (r.ws / "reads.log").read_text() == "r\nr\n"


KEY_PIPE = """
task work {
    params: {
        a: int
        b: int
    }
    cache: {
        enabled: true
        key: { %KEY% }
    }
    run: { echo "${params.a}-${params.b}" >> ${workspace}/work.log }
}
task main {
    params: {}
    requires: {
        work(1, 1);
        work(1, 2);
        work(2, 2);
    }
}
"""


def test_key_exclude_ignores_param(run_pipe):
    r = run_pipe(KEY_PIPE.replace("%KEY%", 'exclude: ["b"]'))
    assert r.returncode == 0, r.stderr
    wj = sorted((j for j in r.jobs if j["task"] == "work"), key=lambda j: j["job_id"])
    assert [j["cache_hit"] for j in wj] == [False, True, False]
    assert (r.ws / "work.log").read_text() == "1-1\n2-2\n"


def test_key_include_only_listed_params(run_pipe):
    r = run_pipe(KEY_PIPE.replace("%KEY%", 'include: ["a"]'))
    assert r.returncode == 0, r.stderr
    wj = sorted((j for j in r.jobs if j["task"] == "work"), key=lambda j: j["job_id"])
    assert [j["cache_hit"] for j in wj] == [False, True, False]
    assert wj[0]["cache_key"] == wj[1]["cache_key"] != wj[2]["cache_key"]


def test_different_params_miss_without_key_config(run_pipe):
    r = run_pipe(KEY_PIPE.replace("key: { %KEY% }", ""))
    assert r.returncode == 0, r.stderr
    wj = sorted((j for j in r.jobs if j["task"] == "work"), key=lambda j: j["job_id"])
    assert [j["cache_hit"] for j in wj] == [False, False, False]
    assert len({j["cache_key"] for j in wj}) == 3


def test_task_cache_disabled_is_not_cacheable(run_pipe):
    r = run_pipe("""
task work {
    params: {}
    cache: { enabled: false }
    run: { echo "w" >> ${workspace}/work.log }
}
task main {
    params: {}
    requires: { work(); work(); }
}
""")
    assert r.returncode == 0, r.stderr
    assert (r.ws / "work.log").read_text() == "w\nw\n"
    assert not any(e["event"] in CACHE_EVENTS for e in r.events)
    for j in r.jobs:
        assert "cache_hit" not in j
        assert "cache_key" not in j


def test_cache_hit_restores_output_files(run_pipe):
    r = run_pipe("""
task gen {
    params: {}
    cache: { enabled: true }
    run: { echo "generated" > gen.txt }
    output: "gen_out"
}
task wipe {
    params: {}
    run: { rm -rf gen_out }
}
task main {
    params: {}
    requires: {
        gen();
        wipe();
        gen();
    }
    run: { cat gen_out/gen.txt }
}
""")
    assert r.returncode == 0, r.stderr
    gj = sorted((j for j in r.jobs if j["task"] == "gen"), key=lambda j: j["job_id"])
    assert [j["cache_hit"] for j in gj] == [False, True]
    assert (r.ws / "gen_out" / "gen.txt").read_text() == "generated\n"
    assert r.job(1)["stdout"] == "generated\n"


# ---------------------------------------------------------------- errors

def test_cache_error_exit_5(run_pipe, tmp_path):
    blocker = tmp_path / "not_a_dir"
    blocker.write_text("i am a file")
    r = run_pipe("""
task main {
    params: {}
    cache: {
        enabled: true
        location: "%LOC%"
    }
    run: { echo "x" }
}
""".replace("%LOC%", str(blocker / "sub")))
    assert r.returncode == 5, (r.returncode, r.stdout, r.stderr)
    assert r.stderr.strip().startswith("CACHE_ERROR:"), r.stderr
