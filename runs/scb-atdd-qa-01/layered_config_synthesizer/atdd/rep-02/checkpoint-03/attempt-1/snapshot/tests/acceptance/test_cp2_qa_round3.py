"""Acceptance tests reproducing QA round 3 findings for checkpoint 2.

interpolation_trimmed still fails after round 1 (whitespace around env values
is trimmed) and round 2 (matching quotes are removed). The program succeeds and
experiment_name/banner match, so the remaining difference is in env values used
by `resources`. Both remaining trimming cases are covered:

1. A trailing inline comment after a value (` # ...`) is trimmed, as the spec
   says `#` comments in env.list are ignored.
2. A quoted value is also trimmed of surrounding whitespace after the quotes
   are removed. This replaces the round-2 assumption that whitespace inside
   the quotes is kept, which did not fix QA's scenario.
"""
from test_cp2_qa_round1 import p2_args, run_ok, setup

BASE = (
    'experiment_name: "${PROJECT}-${REGION}-${STAGE}"\n'
    "training:\n  optimizer: adam\n"
    "resources:\n"
    "  accelerators:\n"
    '    - type: "${GPU_TYPE}"\n'
    "      count: 2\n"
    '    - type: "${ALT_GPU}"\n'
    "      count: 1\n"
    "  world_size: 4\n"
    'banner:\n  text: "Running ${STAGE} in ${REGION}"\n  audience: [sre, ml]\n'
)

EXPECTED_ACCS = [{"count": 2, "type": "a100"}, {"count": 1, "type": "h100"}]


def _check(case):
    run_ok(case, p2_args(case))
    spec = case.spec()
    assert spec["experiment_name"] == "proj-us-west-canary"
    assert spec["banner"] == {"audience": ["sre", "ml"], "text": "Running canary in us-west"}
    assert spec["resources"]["accelerators"] == EXPECTED_ACCS


def test_env_value_inline_comment_is_trimmed(case):
    env = (
        "PROJECT=proj\n"
        "REGION = us-west\n"
        "STAGE=canary\n"
        "GPU_TYPE = a100   # primary accelerator\n"
        "ALT_GPU=h100\t# fallback\n"
    )
    setup(case, base=BASE, env=env)
    _check(case)


def test_quoted_env_value_is_trimmed_inside_quotes(case):
    env = (
        "PROJECT=proj\n"
        "REGION=us-west\n"
        "STAGE=canary\n"
        'GPU_TYPE = "  a100 "\n'
        "ALT_GPU=' h100\t'\n"
    )
    setup(case, base=BASE, env=env)
    _check(case)
