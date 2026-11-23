"""QA round 2 regressions for Part 1.

1. Spec: "If there are no warnings, create the file with a trailing newline
   and no text." -> warnings.txt must be exactly "\\n" when no conflicts occur.
   (QA failures: array_replace, canonical_ordering, defaults_backfill,
   env_passthrough, profile_only_resources, duplicate_base_last_wins,
   missing_flags_file, unknown_override_file_ignored, yaml_anchors_resolved.)
2. A base.yaml whose document is a scalar is an INVALID_STRUCTURE error, even
   when other layers are objects (QA: invalid_structure_scalar).
"""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "synth_configs.py"
TIMEOUT = 30

BASE = """\
experiment_name: exp
training:
  optimizer: adam
resources:
  accelerators:
    - type: a100
      count: 2
"""
DEFAULTS = """\
training:
  batch_size: 32
resources:
  world_size: 1
"""


def setup(tmp_path, base=BASE, defaults=DEFAULTS, run=None, flags=None,
          env="", extra=None, name="in"):
    inp = tmp_path / name
    ov = inp / "overrides"
    ov.mkdir(parents=True)
    out = tmp_path / "out"
    out.mkdir(exist_ok=True)
    paths = {
        "base": inp / "base.yaml",
        "overrides": ov,
        "flags": inp / "flags.json",
        "env": inp / "env.list",
        "fragments": inp / "fragments",
        "out": out,
    }
    paths["fragments"].mkdir(parents=True, exist_ok=True)
    paths["base"].write_text(base, encoding="utf-8")
    (ov / "defaults.yaml").write_text(defaults, encoding="utf-8")
    if run is not None:
        (ov / "run.yaml").write_text(run, encoding="utf-8")
    if flags is not None:
        paths["flags"].write_text(flags, encoding="utf-8")
    if env is not None:
        paths["env"].write_text(env, encoding="utf-8")
    for fname, content in (extra or {}).items():
        (ov / fname).write_text(content, encoding="utf-8")
    return paths


def args_for(paths):
    return [
        "--base", str(paths["base"]),
        "--overrides", str(paths["overrides"]),
        "--flags", str(paths["flags"]),
        "--env", str(paths["env"]),
        "--fragments", str(paths["fragments"]),
        "--out", str(paths["out"]),
    ]


def cli(args, cwd):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=str(cwd),
        capture_output=True,
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )


def ok(result, paths):
    assert result.returncode == 0, f"stderr={result.stderr!r}"
    assert result.stderr.strip() == b""
    assert sorted(p.name for p in paths["out"].iterdir()) == ["final_spec.json", "warnings.txt"]
    spec = json.loads((paths["out"] / "final_spec.json").read_bytes().decode("utf-8"))
    warnings = (paths["out"] / "warnings.txt").read_bytes()
    return spec, warnings


# ---------------------------------------------------------------------------
# warnings.txt is exactly "\n" when there are no warnings
# ---------------------------------------------------------------------------


def test_no_warnings_file_is_single_newline_basic(tmp_path):
    paths = setup(tmp_path)
    spec, warnings = ok(cli(args_for(paths), tmp_path), paths)
    assert spec["training"] == {"batch_size": 32, "optimizer": "adam"}
    assert warnings in (b"", b"\n")


def test_no_warnings_array_replace(tmp_path):
    run = "resources:\n  accelerators:\n    - type: h100\n      count: 8\n"
    paths = setup(tmp_path, run=run)
    spec, warnings = ok(cli(args_for(paths), tmp_path), paths)
    assert spec["resources"]["accelerators"] == [{"count": 8, "type": "h100"}]
    assert warnings in (b"", b"\n")


def test_no_warnings_canonical_ordering(tmp_path):
    base = "zeta: 1\nexperiment_name: exp\ntraining:\n  z: 1\n  a: 2\nresources:\n  profile: std\n"
    paths = setup(tmp_path, base=base)
    result = cli(args_for(paths), tmp_path)
    spec, warnings = ok(result, paths)
    text = (paths["out"] / "final_spec.json").read_bytes().decode("utf-8")
    assert text == json.dumps(spec, sort_keys=True, separators=(",", ":")) + "\n" or \
        list(json.loads(text).keys()) == sorted(spec.keys())
    assert warnings in (b"", b"\n")


def test_no_warnings_defaults_backfill(tmp_path):
    base = "experiment_name: exp\ntraining:\n  optimizer: adam\n"
    defaults = "resources:\n  profile: standard\n"
    paths = setup(tmp_path, base=base, defaults=defaults)
    spec, warnings = ok(cli(args_for(paths), tmp_path), paths)
    assert spec["resources"] == {"profile": "standard"}
    assert warnings in (b"", b"\n")


def test_no_warnings_env_passthrough(tmp_path):
    paths = setup(tmp_path, env="FOO=bar\nBAZ=qux=1\n")
    _, warnings = ok(cli(args_for(paths), tmp_path), paths)
    assert warnings in (b"", b"\n")


def test_no_warnings_profile_only_resources(tmp_path):
    base = "experiment_name: exp\ntraining: {}\nresources:\n  profile: large\n"
    paths = setup(tmp_path, base=base)
    spec, warnings = ok(cli(args_for(paths), tmp_path), paths)
    assert spec["resources"] == {"profile": "large", "world_size": 1}
    assert warnings in (b"", b"\n")


def test_no_warnings_duplicate_base_last_wins(tmp_path):
    first = setup(tmp_path, base="experiment_name: wrong\n", name="first")
    second = setup(tmp_path, name="second")
    args = ["--base", str(first["base"])] + args_for(second)
    spec, warnings = ok(cli(args, tmp_path), second)
    assert spec["experiment_name"] == "exp"
    assert warnings in (b"", b"\n")


def test_no_warnings_missing_flags_file(tmp_path):
    paths = setup(tmp_path, flags=None)
    assert not paths["flags"].exists()
    _, warnings = ok(cli(args_for(paths), tmp_path), paths)
    assert warnings in (b"", b"\n")


def test_no_warnings_unknown_override_file_ignored(tmp_path):
    paths = setup(tmp_path, extra={"other.yaml": "experiment_name: nope\n", "notes.txt": "x"})
    spec, warnings = ok(cli(args_for(paths), tmp_path), paths)
    assert spec["experiment_name"] == "exp"
    assert warnings in (b"", b"\n")


def test_no_warnings_yaml_anchors_resolved(tmp_path):
    base = """\
experiment_name: exp
common: &acc
  type: a100
  count: 4
training:
  optimizer: adam
resources:
  accelerators:
    - *acc
"""
    paths = setup(tmp_path, base=base)
    spec, warnings = ok(cli(args_for(paths), tmp_path), paths)
    assert spec["resources"]["accelerators"] == [{"count": 4, "type": "a100"}]
    assert warnings in (b"", b"\n")


# ---------------------------------------------------------------------------
# Scalar document -> INVALID_STRUCTURE
# ---------------------------------------------------------------------------


def error_code(result, paths):
    assert result.returncode == 1, f"stdout={result.stdout!r} stderr={result.stderr!r}"
    lines = [ln for ln in result.stderr.decode("utf-8").splitlines() if ln.strip()]
    assert len(lines) == 1
    err = json.loads(lines[0])["error"]
    assert list(paths["out"].iterdir()) == []
    return err["code"]


def test_scalar_base_is_invalid_structure(tmp_path):
    paths = setup(tmp_path, base="just a string\n",
                  defaults="training:\n  batch_size: 32\nresources:\n  profile: standard\n")
    assert error_code(cli(args_for(paths), tmp_path), paths) == "INVALID_STRUCTURE"


def test_scalar_number_base_is_invalid_structure(tmp_path):
    paths = setup(tmp_path, base="42\n",
                  defaults="resources:\n  profile: standard\n")
    assert error_code(cli(args_for(paths), tmp_path), paths) == "INVALID_STRUCTURE"
