"""QA feedback for checkpoint 2, round 3: `interpolation_trimmed`.

Rounds 1 and 2 fixed trimming of env.list values and of `${ VAR }` token
names, yet QA still reports a JSON mismatch. The QA output shows
`experiment_name` and `banner.text` already correct, so the mismatch lies in
other interpolated fields (under `resources` / `training`). Hypothesis: a
string produced by interpolation is trimmed after substitution, so
whitespace surrounding the tokens in the template (or carried by an env value
that is whitespace-padded in the template) does not survive.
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


BASE = """\
experiment_name: proj-${REGION}-${STAGE}
training:
  optimizer: "  ${OPT}  "
resources:
  accelerators:
    - type: a100
      count: 2
  world_size: 4
  profile: " ${PROFILE}\t"
  zone: "  ${REGION}-a "
banner:
  text: "Running ${STAGE} in ${REGION}"
  audience: [sre, ml]
"""

ENV = "REGION = us-west  \nSTAGE=canary\nOPT=adam\nPROFILE=standard\n"


def test_interpolated_strings_are_trimmed_after_substitution(tmp_path):
    result, out = _run(tmp_path, BASE, ENV)
    assert result.returncode == 0, result.stderr
    spec = json.loads((out / "final_spec.json").read_text(encoding="utf-8"))
    assert spec == {
        "banner": {"audience": ["sre", "ml"], "text": "Running canary in us-west"},
        "experiment_name": "proj-us-west-canary",
        "resources": {
            "accelerators": [{"count": 2, "type": "a100"}],
            "profile": "standard",
            "world_size": 4,
            "zone": "us-west-a",
        },
        "training": {"batch_size": 8, "optimizer": "adam"},
    }
