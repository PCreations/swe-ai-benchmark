"""QA round 1 for checkpoint 4.

1. Violation messages use QA's wording:
   - UNKNOWN_PROFILE      -> "Profile <name> not found"   (path /resources/profile)
   - HARDWARE_CONSTRAINT  -> "world_size must be multiple of <n>" (path /resources/world_size)
2. A missing --schema file is MISSING_FILE "schema.json not found".
3. all_runs_fail (cp3): violations.ndjson has exactly one line per failed run;
   no manifest-wide RUN_FAILURE line (that only goes to stderr).
4. summary_warning_counts / warning_aggregation: a failed run keeps its
   non-blocking warnings (in warnings.txt and the summary counts), whatever
   the failure code, not only for hardware/schema failures.
5. interpolation_trimmed (cp2): an env.list value may reference another
   env.list variable with ${VAR}; it is resolved.
"""
import json

from test_part4 import HEADER, W, two_runs, ok, fail  # noqa: F401
from test_part3 import M, BASE as P3_BASE, HEADER as P3_HEADER
from test_cp2_qa_round1 import p2_args, run_ok, setup
from conftest import parse_error


def test_unknown_profile_message(case):
    w = W(case)
    w.setup(HEADER + "alpha,overrides/alpha.yaml,,\nmissing,overrides/m.yaml,,\n",
            files={"overrides/alpha.yaml": "training:\n  batch_size: 8\n",
                   "overrides/m.yaml": "resources:\n  profile: ghost_profile\n"})
    ok(w.run())
    assert w.violations("missing") == [{
        "run_id": "missing", "code": "UNKNOWN_PROFILE",
        "message": "Profile ghost_profile not found", "path": "/resources/profile"}]


def test_env_profile_missing_message(case):
    w = W(case)
    w.setup(HEADER + "alpha,overrides/alpha.yaml,,\nbad_env,overrides/b.yaml,,\n",
            env="PROF=ghost\n",
            files={"overrides/alpha.yaml": "training:\n  batch_size: 8\n",
                   "overrides/b.yaml": 'resources:\n  profile: "${PROF}"\n'})
    ok(w.run())
    assert w.violations("bad_env") == [{
        "run_id": "bad_env", "code": "UNKNOWN_PROFILE",
        "message": "Profile ghost not found", "path": "/resources/profile"}]


def test_hardware_constraint_message(case):
    w = W(case)
    two_runs(w, "resources:\n  world_size: 6\n")
    ok(w.run())
    assert w.violations("beta") == [{
        "run_id": "beta", "code": "HARDWARE_CONSTRAINT",
        "message": "world_size must be multiple of 4", "path": "/resources/world_size"}]


def test_missing_schema_file_message(case):
    w = W(case)
    w.setup(HEADER + "alpha,overrides/alpha.yaml,,\n", schema=None,
            files={"overrides/alpha.yaml": "training:\n  batch_size: 8\n"})
    err = fail(w.run(), "MISSING_FILE")
    assert err["message"] == "schema.json not found"


def test_all_runs_fail_one_line_per_run(case):
    w = W(case)
    w.setup(HEADER + "a,overrides/a.yaml,,\nb,overrides/b.yaml,,\n",
            files={"overrides/a.yaml": "resources:\n  profile: ghost\n",
                   "overrides/b.yaml": 'training:\n  batch_size: "x"\n'})
    proc = w.run()
    assert proc.returncode == 1
    assert parse_error(proc.stderr)["code"] == "RUN_FAILURE"
    assert [(v["run_id"], v["code"]) for v in w.violations()] == [
        ("a", "UNKNOWN_PROFILE"), ("b", "SCHEMA_ERROR")]


def test_failed_run_keeps_warnings_for_any_failure(case):
    m = M(case)
    m.setup(
        P3_HEADER + "ok1,overrides/ok1.yaml,,\nbad,overrides/bad.yaml,,\n",
        base=P3_BASE + "alpha: 1\n",
        files={"overrides/ok1.yaml": "training:\n  lr: 0.1\n",
               "overrides/bad.yaml": 'alpha: [1]\nexperiment_name: "${NOPE}"\n'},
    )
    proc = case.run(m.args())
    assert proc.returncode == 0, proc.stderr
    assert (case.out / "warnings.txt").read_bytes() == b"CONFLICT bad /alpha base.yaml -> overrides/bad.yaml\n"
    s = json.loads((case.out / "summary.json").read_text(encoding="utf-8"))
    bad = [r for r in s["runs"] if r["run_id"] == "bad"][0]
    assert bad["status"] == "error"
    assert (bad["warnings"], bad["conflicts"]) == (1, 1)


def test_env_value_references_other_env_var(case):
    base = (
        'experiment_name: "${PROJECT}-${REGION}"\n'
        "training:\n  optimizer: adam\n"
        'resources:\n  accelerators:\n    - type: "${ALT_GPU}"\n      count: 1\n'
    )
    setup(case, base=base, env="PROJECT=proj\nREGION=us-west\nGPU_TYPE=a100\nALT_GPU=${GPU_TYPE}\n")
    run_ok(case, p2_args(case))
    spec = case.spec()
    assert spec["experiment_name"] == "proj-us-west"
    assert spec["resources"]["accelerators"] == [{"count": 1, "type": "a100"}]
