"""QA feedback for checkpoint 2 (fragments & env interpolation), round 3.

Reproduces `interpolation_trimmed`, still failing after rounds 1-2 (which
fixed whitespace trimming around env.list keys/values and inside `${ VAR }`).
QA's truncated output shows banner/experiment_name already correct, so the
remaining mismatch lies further on (resources.accelerators...). The remaining
untrimmed form is a quoted env.list value: `KEY="value"` / `KEY='value'` must
be trimmed of its surrounding quotes, so `${GPU}` interpolates as `a100`, not
`"a100"`.
"""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "synth_configs.py"
TIMEOUT = 30

BASE = """\
experiment_name: proj-${REGION}-${STAGE}
training:
  optimizer: adam
resources:
  accelerators:
    - type: ${GPU}
      count: 2
banner:
  text: "Running ${STAGE} in ${REGION}"
  audience: [sre, ml]
"""

EXPECTED = {
    "banner": {"audience": ["sre", "ml"], "text": "Running canary in us-west"},
    "experiment_name": "proj-us-west-canary",
    "resources": {"accelerators": [{"count": 2, "type": "a100"}]},
    "training": {"batch_size": 8, "optimizer": "adam"},
}


def _run(tmp_path, env):
    inp = tmp_path / "in"
    (inp / "overrides").mkdir(parents=True)
    (inp / "fragments").mkdir()
    out = tmp_path / "out"
    out.mkdir()
    (inp / "base.yaml").write_text(BASE, encoding="utf-8")
    (inp / "overrides" / "defaults.yaml").write_text(
        "training:\n  batch_size: 8\n", encoding="utf-8"
    )
    (inp / "flags.json").write_text("{}", encoding="utf-8")
    (inp / "env.list").write_text(env, encoding="utf-8")
    result = subprocess.run(
        [
            sys.executable, str(SCRIPT),
            "--base", str(inp / "base.yaml"),
            "--overrides", str(inp / "overrides"),
            "--fragments", str(inp / "fragments"),
            "--flags", str(inp / "flags.json"),
            "--env", str(inp / "env.list"),
            "--out", str(out),
        ],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )
    assert result.returncode == 0, result.stderr
    return json.loads((out / "final_spec.json").read_text(encoding="utf-8"))


def test_double_quoted_env_value_is_unquoted(tmp_path):
    env = 'REGION = us-west\nSTAGE=canary\nGPU = "a100"\n'
    assert _run(tmp_path, env) == EXPECTED


def test_single_quoted_env_value_is_unquoted(tmp_path):
    env = "REGION=us-west\nSTAGE=canary\nGPU='a100'\n"
    assert _run(tmp_path, env) == EXPECTED


def test_all_quoted_env_values_are_unquoted(tmp_path):
    env = 'REGION="us-west"\nSTAGE=\'canary\'\nGPU="a100"\n'
    assert _run(tmp_path, env) == EXPECTED
