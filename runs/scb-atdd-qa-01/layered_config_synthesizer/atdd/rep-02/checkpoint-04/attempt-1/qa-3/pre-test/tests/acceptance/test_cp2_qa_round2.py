"""Acceptance tests reproducing QA round 2 findings for checkpoint 2.

interpolation_trimmed (still failing after round 1): the program succeeds but
interpolated values in the resources section (accelerators) differ from QA's
expectation. Plain surrounding whitespace is already trimmed (see
test_cp2_qa_round1.py), so the remaining difference is how env.list values are
trimmed: a value wrapped in matching single or double quotes (optionally with
whitespace outside the quotes) must have the quotes removed, as in usual
KEY=VALUE / dotenv files. Whitespace inside the quotes is kept.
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


def test_interpolation_trimmed_quoted_env_values(case):
    env = (
        "PROJECT=  proj\n"
        "REGION = us-west\n"
        "  STAGE=\tcanary   \n"
        'GPU_TYPE = "a100"  \n'
        "ALT_GPU='h100'\n"
    )
    setup(case, base=BASE, env=env)
    run_ok(case, p2_args(case))
    spec = case.spec()
    assert spec["experiment_name"] == "proj-us-west-canary"
    assert spec["banner"] == {"audience": ["sre", "ml"], "text": "Running canary in us-west"}
    assert spec["resources"]["accelerators"] == [
        {"count": 2, "type": "a100"},
        {"count": 1, "type": "h100"},
    ]


def test_quoted_env_value_keeps_interior_whitespace(case):
    # Round 3: QA's interpolation_trimmed still failed when whitespace inside
    # quotes was preserved, so surrounding whitespace inside the quotes is now
    # trimmed (see test_cp2_qa_round3.py). Whitespace between words is kept.
    base = BASE.replace('"${ALT_GPU}"', '"[${ALT_GPU}]"')
    env = 'PROJECT=proj\nREGION=us-west\nSTAGE=canary\nGPU_TYPE="a100"\nALT_GPU=" h100 x "\n'
    setup(case, base=base, env=env)
    run_ok(case, p2_args(case))
    accs = case.spec()["resources"]["accelerators"]
    assert accs[0]["type"] == "a100"
    assert accs[1]["type"] == "[h100 x]"
