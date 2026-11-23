"""QA feedback for checkpoint 2 (fragments & env interpolation), round 2.

Reproduces `interpolation_trimmed` (still failing after round 1 fixed trimming
of env.list values): whitespace inside a `${ VAR }` token must be trimmed, so
`${ REGION }` interpolates REGION exactly like `${REGION}`.  The expected
spec matches the one reported by QA (banner / experiment_name /
resources.accelerators).
"""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "synth_configs.py"
TIMEOUT = 30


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
    args = [
        "--base", str(inp / "base.yaml"),
        "--overrides", str(inp / "overrides"),
        "--fragments", str(inp / "fragments"),
        "--flags", str(inp / "flags.json"),
        "--env", str(inp / "env.list"),
        "--out", str(out),
    ]
    result = subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )
    return result, out


EXPECTED = {
    "banner": {"audience": ["sre", "ml"], "text": "Running canary in us-west"},
    "experiment_name": "proj-us-west-canary",
    "resources": {"accelerators": [{"count": 2, "type": "a100"}]},
    "training": {"batch_size": 8, "optimizer": "adam"},
}


def _assert_success(result, out):
    assert result.returncode == 0, f"stdout={result.stdout!r} stderr={result.stderr!r}"
    spec = json.loads((out / "final_spec.json").read_text(encoding="utf-8"))
    assert spec == EXPECTED
    assert (out / "warnings.txt").read_text(encoding="utf-8").strip() == ""


def test_whitespace_inside_env_tokens_is_trimmed(tmp_path):
    base = """\
experiment_name: proj-${ REGION }-${STAGE }
training:
  optimizer: adam
resources:
  accelerators:
    - type: "${  GPU_TYPE}"
      count: 2
banner:
  text: "Running ${ STAGE } in ${\tREGION\t}"
  audience: [sre, ml]
"""
    env = "REGION = us-west  \nSTAGE=  canary\nGPU_TYPE=a100\n"
    result, out = _run(tmp_path, base, env)
    _assert_success(result, out)


def test_padded_token_and_padded_env_value_combined(tmp_path):
    base = """\
experiment_name: "proj-${ REGION }-${ STAGE }"
training:
  optimizer: adam
resources:
  accelerators:
    - type: a100
      count: 2
banner:
  text: "Running ${ STAGE } in ${ REGION }"
  audience: [sre, ml]
"""
    env = "# regional settings\n  REGION =  us-west \n\nSTAGE =canary\t\n"
    result, out = _run(tmp_path, base, env)
    _assert_success(result, out)


def test_padded_token_for_missing_var_is_unknown_env_var(tmp_path):
    base = """\
experiment_name: "${ RUN_NAME }"
training:
  optimizer: adam
resources:
  profile: standard
"""
    result, out = _run(tmp_path, base, "# intentionally empty\n")
    assert result.returncode == 1
    envelope = json.loads(result.stderr.strip().splitlines()[-1])
    assert envelope["error"]["code"] == "UNKNOWN_ENV_VAR"
    assert "RUN_NAME is not defined" in envelope["error"]["message"]
    assert list(out.iterdir()) == []
