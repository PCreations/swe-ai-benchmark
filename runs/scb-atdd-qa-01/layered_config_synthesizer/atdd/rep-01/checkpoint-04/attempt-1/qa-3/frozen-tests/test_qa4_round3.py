"""QA feedback for checkpoint 4, round 3.

Both failures are checkpoint 2 regressions (single-config mode, no --manifest).

1. interpolated_world_size_string_invalid (new regression): `world_size: ${WS}`
   with `WS=8` must still be rejected with INVALID_VALUE, because env
   substitution produces a *string* ("8"), and world_size has to be a positive
   integer.  This started failing when round 2 began typing values made of a
   single `${VAR}` token (so "8" turned into 8).  QA therefore contradicts
   test_qa4_round2.py, whose tests have been corrected: a count coming from env
   interpolation stays the string "2" and is rejected as INVALID_VALUE.

2. interpolation_trimmed: interpolation trims the substituted text but keeps
   it a string.  Since round 2 the program turns a trimmed numeric-looking
   value into a number (`" 42 "` -> 42), which no longer matches the expected
   spec (the string "42").
"""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "synth_configs.py"
TIMEOUT = 30


def _run(tmp_path, base, env, defaults="training:\n  batch_size: 8\n"):
    inp = tmp_path / "in"
    (inp / "overrides").mkdir(parents=True)
    (inp / "fragments").mkdir()
    out = tmp_path / "out"
    out.mkdir()
    (inp / "base.yaml").write_text(base, encoding="utf-8")
    (inp / "overrides" / "defaults.yaml").write_text(defaults, encoding="utf-8")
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
    return result, out


def _envelope(result, out):
    assert result.returncode == 1, f"stdout={result.stdout!r} stderr={result.stderr!r}"
    lines = [ln for ln in result.stderr.splitlines() if ln.strip()]
    assert len(lines) == 1, result.stderr
    env = json.loads(lines[0])
    assert list(out.iterdir()) == []
    return env["error"]


# ---------------------------------------------------------------------------
# 1. interpolated_world_size_string_invalid
# ---------------------------------------------------------------------------

WS_BASE = """\
experiment_name: ws-run
training:
  optimizer: adam
resources:
  profile: standard
  world_size: ${WS}
"""


def test_interpolated_world_size_is_string_and_invalid(tmp_path):
    result, out = _run(tmp_path, WS_BASE, "WS=8\n")
    e = _envelope(result, out)
    assert e["code"] == "INVALID_VALUE"
    assert e.get("path") == "/resources/world_size"
    assert "world_size" in e["message"]


def test_interpolated_quoted_world_size_is_invalid(tmp_path):
    base = WS_BASE.replace("world_size: ${WS}", 'world_size: "${WS}"')
    result, out = _run(tmp_path, base, "WS = 16 \n")
    e = _envelope(result, out)
    assert e["code"] == "INVALID_VALUE"
    assert e.get("path") == "/resources/world_size"


# ---------------------------------------------------------------------------
# 2. interpolation_trimmed
# ---------------------------------------------------------------------------

TRIM_BASE = """\
experiment_name: proj-${REGION}-${STAGE}
training:
  optimizer: adam
  seed: ${SEED}
  lr: "${LR}"
resources:
  accelerators:
    - type: ${GPU}
      count: 2
banner:
  text: "Running ${STAGE} in ${REGION}"
  audience: [sre, ml]
"""


def test_trimmed_interpolation_stays_string(tmp_path):
    env = "REGION = us-west \nSTAGE=  canary\nGPU = a100\nSEED =  42  \nLR= 0.001 \n"
    result, out = _run(tmp_path, TRIM_BASE, env)
    assert result.returncode == 0, result.stderr
    spec = json.loads((out / "final_spec.json").read_text(encoding="utf-8"))
    assert spec == {
        "banner": {"audience": ["sre", "ml"], "text": "Running canary in us-west"},
        "experiment_name": "proj-us-west-canary",
        "resources": {"accelerators": [{"count": 2, "type": "a100"}]},
        "training": {"batch_size": 8, "lr": "0.001", "optimizer": "adam", "seed": "42"},
    }
    assert isinstance(spec["training"]["seed"], str)
