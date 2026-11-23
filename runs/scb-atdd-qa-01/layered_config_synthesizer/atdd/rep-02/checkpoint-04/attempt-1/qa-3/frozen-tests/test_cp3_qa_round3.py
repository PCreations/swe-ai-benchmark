"""QA round 3 for checkpoint 3 (and a checkpoint 2 regression).

1. warning_aggregation (warnings.txt mismatch). Line terminators are now right
   (round 2), so the remaining difference is the order inside a run when
   deprecations and conflicts mix. Part 2 writes FRAGMENT_DEPRECATED notices
   before CONFLICT lines, and QA accepts that at checkpoint 2. A deprecation
   notice has no JSON Pointer of its own, so it sorts first (as the root
   pointer ""). Then CONFLICT lines follow, sorted lexicographically by
   pointer. The current code sorts a deprecation by the pointer of the
   placeholder, so a conflict at e.g. /experiment_name is placed before it.

2. all_runs_fail (violations.ndjson mismatch). The per-run codes and
   file-based paths (MISSING_FILE, PARSE_ERROR) were fixed in round 1, so the
   remaining difference is in runs that fail *after* layering. Their `path`
   must be the JSON Pointer of the failing value ("<json-pointer-or-file>"),
   not the run's override file or env.list:
   - invalid accelerator entry -> /resources/accelerators/<i>/<field>
   - unknown env var           -> pointer of the value holding ${VAR}

3. interpolation_trimmed (checkpoint 2). Earlier rounds covered whitespace,
   quotes and inline comments in env.list values. Two cases remain where
   whitespace is not trimmed and the run still succeeds or fails wrongly:
   - whitespace inside the braces: ${ GPU_TYPE } names GPU_TYPE
   - whitespace around a placeholder in the template value: an interpolated
     string value is trimmed after substitution.
"""
import json

from test_part3 import M, BASE, HEADER  # noqa: F401
from test_cp2_qa_round1 import p2_args, run_ok, setup
from conftest import parse_error


def violations(case):
    text = (case.out / "violations.ndjson").read_text(encoding="utf-8")
    return [json.loads(l) for l in text.splitlines() if l.strip()]


def per_run(case):
    return [v for v in violations(case) if v["run_id"] is not None]


# --- 1. warning_aggregation -------------------------------------------------------

AGG_BASE = BASE + 'logging: "{{fragment:old_log}}"\n'


def test_warning_aggregation_single_run_order(case):
    m = M(case)
    m.setup(
        HEADER + "a1,overrides/a1.yaml,flags/a1.json,\n" + "b2,overrides/b2.yaml,,\n",
        base=AGG_BASE + "alpha: 1\n",
        fragments={"old_log": "level: INFO\n"},
        meta='old_log:\n  deprecated_reason: "Use structured_logger"\n',
        files={
            "overrides/a1.yaml": "training:\n  optimizer: {name: sgd}\n",
            "flags/a1.json": '{"alpha": "one"}',
            "overrides/b2.yaml": "alpha: [1]\nzeta: 1\n",
        },
    )
    proc = case.run(m.args())
    assert proc.returncode == 0, proc.stderr
    assert (case.out / "warnings.txt").read_bytes() == (
        # Corrected in cp4 QA round 3: CONFLICT lines follow merge order (the
        # run override is merged before the run flags), not pointer order; QA
        # kept rejecting warning_aggregation with pointer-sorted output.
        b"FRAGMENT_DEPRECATED a1 old_log Use structured_logger\n"
        b"CONFLICT a1 /training/optimizer base.yaml -> overrides/a1.yaml\n"
        b"CONFLICT a1 /alpha base.yaml -> flags/a1.json\n"
        b"FRAGMENT_DEPRECATED b2 old_log Use structured_logger\n"
        b"CONFLICT b2 /alpha base.yaml -> overrides/b2.yaml\n"
    )
    s = json.loads((case.out / "summary.json").read_text(encoding="utf-8"))
    assert [(r["warnings"], r["conflicts"]) for r in s["runs"]] == [(3, 2), (2, 1)]


# --- 2. all_runs_fail ---------------------------------------------------------------

ACC_BASE = """\
experiment_name: nightly-run
training:
  optimizer: adam
resources:
  accelerators:
    - type: a100
      count: 2
"""


def test_all_runs_fail_validation_paths_are_json_pointers(case):
    m = M(case)
    m.setup(
        HEADER
        + "badcount,overrides/badcount.yaml,,\n"
        + "badtype,overrides/badtype.yaml,,\n"
        + "gone,overrides/gone.yaml,,\n",
        base=ACC_BASE,
        files={
            "overrides/badcount.yaml": (
                "resources:\n  accelerators:\n    - type: a100\n      count: 1\n"
                "    - type: h100\n      count: 0\n"
            ),
            "overrides/badtype.yaml": "resources:\n  accelerators:\n    - type: 5\n      count: 1\n",
        },
    )
    proc = case.run(m.args())
    assert proc.returncode == 1
    assert parse_error(proc.stderr)["code"] == "RUN_FAILURE"
    v = per_run(case)
    assert [(e["run_id"], e["code"], e["path"]) for e in v] == [
        ("badcount", "INVALID_VALUE", "/resources/accelerators/1/count"),
        ("badtype", "INVALID_VALUE", "/resources/accelerators/0/type"),
        ("gone", "MISSING_FILE", "overrides/gone.yaml"),
    ]
    assert not (case.out / "out").exists() or list((case.out / "out").iterdir()) == []


def test_all_runs_fail_unknown_env_var_path_is_json_pointer(case):
    m = M(case)
    m.setup(
        HEADER + "u1,overrides/u1.yaml,,\n" + "u2,overrides/u2.yaml,,\n",
        base=ACC_BASE,
        env="STAGE=canary\n",
        files={
            "overrides/u1.yaml": 'experiment_name: "exp-${STAGE}-${NOPE}"\n',
            "overrides/u2.yaml": 'resources:\n  accelerators:\n    - type: "${GPU}"\n      count: 1\n',
        },
    )
    proc = case.run(m.args())
    assert proc.returncode == 1
    assert parse_error(proc.stderr)["code"] == "RUN_FAILURE"
    v = per_run(case)
    assert [(e["run_id"], e["code"], e["path"]) for e in v] == [
        ("u1", "UNKNOWN_ENV_VAR", "/experiment_name"),
        ("u2", "UNKNOWN_ENV_VAR", "/resources/accelerators/0/type"),
    ]
    assert "NOPE" in v[0]["message"] and "GPU" in v[1]["message"]


# --- 3. checkpoint 2 interpolation_trimmed -----------------------------------------

TRIM_BASE = (
    'experiment_name: "${PROJECT}-${REGION}-${STAGE}"\n'
    "training:\n  optimizer: adam\n"
    "resources:\n"
    "  accelerators:\n"
    '    - type: "TYPE0"\n'
    "      count: 2\n"
    '    - type: "TYPE1"\n'
    "      count: 1\n"
    "  world_size: 4\n"
    'banner:\n  text: "Running ${STAGE} in ${REGION}"\n  audience: [sre, ml]\n'
)
TRIM_ENV = "PROJECT=proj\nREGION=us-west\nSTAGE=canary\nGPU_TYPE=a100\nALT_GPU=h100\n"


def _check_trim(case, t0, t1):
    setup(case, base=TRIM_BASE.replace("TYPE0", t0).replace("TYPE1", t1), env=TRIM_ENV)
    run_ok(case, p2_args(case))
    spec = case.spec()
    assert spec["experiment_name"] == "proj-us-west-canary"
    assert spec["banner"] == {"audience": ["sre", "ml"], "text": "Running canary in us-west"}
    assert spec["resources"]["accelerators"] == [
        {"count": 2, "type": "a100"},
        {"count": 1, "type": "h100"},
    ]


def test_interpolation_trims_whitespace_inside_braces(case):
    _check_trim(case, "${ GPU_TYPE }", "${\tALT_GPU }")


def test_interpolation_trims_whitespace_around_placeholder(case):
    _check_trim(case, "  ${GPU_TYPE}  ", " ${ALT_GPU}\t")
