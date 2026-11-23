"""QA feedback for checkpoint 2 (fragments & env interpolation), round 1.

Reproduces:
- interpolation_trimmed: env.list values must be trimmed (`KEY = VALUE`
  surrounded by whitespace yields `VALUE`), so interpolated strings carry no
  stray spaces.
- invalid_template_type: a fragment evaluating to an array, inlined at a
  position where an object is required (an element of
  resources.accelerators), must fail with INVALID_TEMPLATE.
"""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "synth_configs.py"
TIMEOUT = 30


def _setup(tmp_path, base, env, fragments, defaults="training:\n  batch_size: 8\n"):
    inp = tmp_path / "in"
    (inp / "overrides").mkdir(parents=True)
    (inp / "fragments").mkdir()
    out = tmp_path / "out"
    out.mkdir()
    (inp / "base.yaml").write_text(base, encoding="utf-8")
    (inp / "overrides" / "defaults.yaml").write_text(defaults, encoding="utf-8")
    (inp / "flags.json").write_text("{}", encoding="utf-8")
    (inp / "env.list").write_text(env, encoding="utf-8")
    for name, content in fragments.items():
        (inp / "fragments" / name).write_text(content, encoding="utf-8")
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


def _error_code(result, out):
    assert result.returncode == 1, f"stdout={result.stdout!r} stderr={result.stderr!r}"
    lines = [ln for ln in result.stderr.splitlines() if ln.strip()]
    assert len(lines) == 1, result.stderr
    envelope = json.loads(lines[0])
    assert list(out.iterdir()) == [], "no outputs may be written on error"
    return envelope["error"]["code"]


TRIM_BASE = """\
experiment_name: proj-${REGION}-${STAGE}
training:
  optimizer: adam
resources:
  accelerators:
    - type: a100
      count: 2
banner:
  text: "Running ${STAGE} in ${REGION}"
  audience: [sre, ml]
"""


def test_env_values_are_trimmed_around_equals(tmp_path):
    env = "# regional settings\nREGION = us-west  \n  STAGE=  canary\t\n\n"
    result, out = _setup(tmp_path, TRIM_BASE, env, {})
    assert result.returncode == 0, result.stderr
    spec = json.loads((out / "final_spec.json").read_text(encoding="utf-8"))
    assert spec == {
        "banner": {"audience": ["sre", "ml"], "text": "Running canary in us-west"},
        "experiment_name": "proj-us-west-canary",
        "resources": {"accelerators": [{"count": 2, "type": "a100"}]},
        "training": {"batch_size": 8, "optimizer": "adam"},
    }


def test_env_value_leading_space_only(tmp_path):
    base = TRIM_BASE
    env = "REGION= us-west\nSTAGE=canary\n"
    result, out = _setup(tmp_path, base, env, {})
    assert result.returncode == 0, result.stderr
    spec = json.loads((out / "final_spec.json").read_text(encoding="utf-8"))
    assert spec["experiment_name"] == "proj-us-west-canary"
    assert spec["banner"]["text"] == "Running canary in us-west"


def test_array_fragment_as_accelerator_entry_is_invalid_template(tmp_path):
    base = """\
experiment_name: frag-run
training:
  optimizer: adam
resources:
  accelerators:
    - "{{fragment:gpu_list}}"
"""
    fragments = {"gpu_list.yaml": "- type: a100\n  count: 2\n"}
    result, out = _setup(tmp_path, base, "ENV=prod\n", fragments)
    assert _error_code(result, out) == "INVALID_TEMPLATE"
