"""QA feedback for checkpoint 4, round 2.

interpolation_trimmed (checkpoint 2 regression), still failing after every
whitespace-trimming fix of earlier rounds (around `=`, inside `${ }`, quotes,
inline comments, padded quoted values, trimmed interpolation result).  QA's
truncated dict is fully correct in every visible field, which means it is the
*expected* spec, and the program most likely produced no final_spec.json at all.
The only part of that expected spec the program can still reject is right where
QA's output is cut off: `resources.accelerators[].count`.  When the count comes
from env interpolation (`count: ${GPU_COUNT}` with a padded value), the
substituted value must be trimmed and, since the token is the whole value, typed
(so `" 2 "` becomes the integer 2) instead of being rejected as the string "2".

Because of this, test_part2_fragments_env.test_env_substitution_result_stays_string
(an assumption of ours that QA never confirmed) was changed to an embedded
token, which stays a string under either reading.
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
      count: ${GPU_COUNT}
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


def _run(tmp_path, base, env):
    inp = tmp_path / "in"
    (inp / "overrides").mkdir(parents=True)
    (inp / "fragments").mkdir()
    out = tmp_path / "out"
    out.mkdir()
    (inp / "base.yaml").write_text(base, encoding="utf-8")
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
    assert result.returncode == 0, f"stdout={result.stdout!r} stderr={result.stderr!r}"
    return json.loads((out / "final_spec.json").read_text(encoding="utf-8"))


def test_padded_count_from_env_is_trimmed_to_integer(tmp_path):
    env = "REGION = us-west \nSTAGE=  canary\nGPU = a100\nGPU_COUNT =  2  \n"
    spec = _run(tmp_path, BASE, env)
    assert spec == EXPECTED
    assert isinstance(spec["resources"]["accelerators"][0]["count"], int)


def test_quoted_count_token_from_env_is_integer(tmp_path):
    base = BASE.replace("count: ${GPU_COUNT}", 'count: "${ GPU_COUNT }"')
    env = "REGION=us-west\nSTAGE=canary\nGPU=a100\nGPU_COUNT= 2\n"
    assert _run(tmp_path, base, env) == EXPECTED
