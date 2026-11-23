"""QA feedback for checkpoint 4, round 2 -- CORRECTED in round 3.

Round 2 assumed a value made of a single ${VAR} token is typed (so a padded
`GPU_COUNT= 2 ` became the integer 2).  QA round 3 contradicts this: the
checkpoint 2 scenario interpolated_world_size_string_invalid requires the
result of env substitution to stay a string (`world_size: ${WS}` with WS=8 is
INVALID_VALUE).  These tests now expect the trimmed string "2" for a count to
be rejected as INVALID_VALUE at /resources/accelerators/0/count.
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
    assert result.returncode == 1, f"stdout={result.stdout!r} stderr={result.stderr!r}"
    lines = [ln for ln in result.stderr.splitlines() if ln.strip()]
    assert len(lines) == 1, result.stderr
    assert list(out.iterdir()) == []
    return json.loads(lines[0])["error"]


def test_padded_count_from_env_stays_string_and_is_invalid(tmp_path):
    env = "REGION = us-west \nSTAGE=  canary\nGPU = a100\nGPU_COUNT =  2  \n"
    e = _run(tmp_path, BASE, env)
    assert e["code"] == "INVALID_VALUE"
    assert e.get("path") == "/resources/accelerators/0/count"


def test_quoted_count_token_from_env_is_invalid(tmp_path):
    base = BASE.replace("count: ${GPU_COUNT}", 'count: "${ GPU_COUNT }"')
    env = "REGION=us-west\nSTAGE=canary\nGPU=a100\nGPU_COUNT= 2\n"
    e = _run(tmp_path, base, env)
    assert e["code"] == "INVALID_VALUE"
    assert e.get("path") == "/resources/accelerators/0/count"
