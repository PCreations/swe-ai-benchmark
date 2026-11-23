"""QA round 1 regressions for Part 1.

Main theme: `overrides/defaults.yaml` is a full merge layer (precedence
base.yaml -> defaults.yaml -> run.yaml -> flags.json), so its *nested* keys
must appear in the final spec and type conflicts involving it must be warned.
These tests deliberately avoid depending on base-vs-defaults precedence for
same-path values, except where the spec's load order is unambiguous.
"""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "synth_configs.py"
TIMEOUT = 30


def setup(tmp_path, base, defaults, run=None, flags=None, env="", extra=None):
    inp = tmp_path / "inputs"
    ov = inp / "overrides"
    ov.mkdir(parents=True)
    out = tmp_path / "out"
    out.mkdir()
    paths = {
        "base": inp / "base.yaml",
        "overrides": ov,
        "flags": inp / "flags.json",
        "env": inp / "env.list",
        "fragments": inp / "fragments",
        "out": out,
    }
    paths["fragments"].mkdir(parents=True, exist_ok=True)
    if base is not None:
        paths["base"].write_text(base, encoding="utf-8")
    if defaults is not None:
        (ov / "defaults.yaml").write_text(defaults, encoding="utf-8")
    if run is not None:
        (ov / "run.yaml").write_text(run, encoding="utf-8")
    if flags is not None:
        paths["flags"].write_text(flags, encoding="utf-8")
    if env is not None:
        paths["env"].write_text(env, encoding="utf-8")
    for name, content in (extra or {}).items():
        (ov / name).write_text(content, encoding="utf-8")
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
        text=True,
        encoding="utf-8",
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )


def ok(result, paths):
    assert result.returncode == 0, f"stderr={result.stderr!r}"
    assert result.stderr.strip() == ""
    assert sorted(p.name for p in paths["out"].iterdir()) == ["final_spec.json", "warnings.txt"]
    spec = json.loads((paths["out"] / "final_spec.json").read_text(encoding="utf-8"))
    warnings = (paths["out"] / "warnings.txt").read_text(encoding="utf-8")
    return spec, warnings


def error_code(result, paths):
    assert result.returncode == 1, f"stdout={result.stdout!r} stderr={result.stderr!r}"
    lines = [ln for ln in result.stderr.splitlines() if ln.strip()]
    assert len(lines) == 1
    err = json.loads(lines[0])["error"]
    assert list(paths["out"].iterdir()) == []
    return err


# ---------------------------------------------------------------------------
# defaults.yaml nested keys are deep-merged
# ---------------------------------------------------------------------------


def test_happy_path_layers_include_nested_defaults(tmp_path):
    paths = setup(
        tmp_path,
        base=(
            "experiment_name: hydra-base\n"
            "training:\n  optimizer: adam\n"
            "resources:\n  accelerators:\n    - type: a100\n      count: 2\n"
        ),
        defaults=(
            "training:\n  batch_size: 32\n  epochs: 10\n"
            "resources:\n  profile: standard\n  world_size: 1\n"
        ),
        run="training:\n  batch_size: 64\nresources:\n  world_size: 16\n",
        flags='{"training": {"optimizer": "adamw"}}',
    )
    spec, warnings = ok(cli(args_for(paths), tmp_path), paths)
    assert spec == {
        "experiment_name": "hydra-base",
        "resources": {
            "accelerators": [{"count": 2, "type": "a100"}],
            "profile": "standard",
            "world_size": 16,
        },
        "training": {"batch_size": 64, "epochs": 10, "optimizer": "adamw"},
    }
    assert warnings == ""  # QA cp3 round 1: no warnings -> empty file in Part 1 mode


def test_defaults_backfill_nested_keys_into_existing_sections(tmp_path):
    paths = setup(
        tmp_path,
        base="experiment_name: backfill\ntraining:\n  optimizer: adam\nresources:\n  profile: small\n",
        defaults="training:\n  max_steps: 1000\nresources:\n  world_size: 2\n",
    )
    spec, warnings = ok(cli(args_for(paths), tmp_path), paths)
    assert spec["training"] == {"max_steps": 1000, "optimizer": "adam"}
    assert spec["resources"] == {"profile": "small", "world_size": 2}
    assert warnings == ""  # QA cp3 round 1: no warnings -> empty file in Part 1 mode


def test_profile_only_resources_gets_defaults_nested_keys(tmp_path):
    paths = setup(
        tmp_path,
        base="experiment_name: profile-solo\ntraining:\n  optimizer: adam\nresources:\n  profile: custom-profile\n",
        defaults="training:\n  batch_size: 8\nresources:\n  world_size: 1\n",
        run="resources:\n  world_size: 3\n",
    )
    spec, _ = ok(cli(args_for(paths), tmp_path), paths)
    assert spec == {
        "experiment_name": "profile-solo",
        "resources": {"profile": "custom-profile", "world_size": 3},
        "training": {"batch_size": 8, "optimizer": "adam"},
    }


def test_array_replace_with_defaults_layer(tmp_path):
    paths = setup(
        tmp_path,
        base=(
            "experiment_name: array-swap\n"
            "training:\n  callbacks: [wandb, csv]\n"
            "resources:\n  accelerators:\n    - type: a100\n      count: 1\n"
        ),
        defaults="training:\n  callbacks: [early_stop]\n  seed: 7\nresources:\n  profile: standard\n",
        run="training:\n  callbacks: [tensorboard]\nresources:\n  accelerators:\n    - type: l4\n      count: 8\n",
    )
    spec, warnings = ok(cli(args_for(paths), tmp_path), paths)
    assert spec == {
        "experiment_name": "array-swap",
        "resources": {"accelerators": [{"count": 8, "type": "l4"}], "profile": "standard"},
        "training": {"callbacks": ["tensorboard"], "seed": 7},
    }
    assert warnings == ""  # QA cp3 round 1: no warnings -> empty file in Part 1 mode


def test_flags_override_precedence_with_defaults(tmp_path):
    paths = setup(
        tmp_path,
        base=(
            "experiment_name: flag-stack\n"
            "training:\n  learning_rate: 0.1\n"
            "resources:\n  accelerators:\n    - type: v100\n      count: 2\n"
        ),
        defaults="training:\n  learning_rate: 0.01\n  warmup: 100\nresources:\n  world_size: 1\n",
        run="training:\n  learning_rate: 0.02\nresources:\n  world_size: 2\n",
        flags='{"training": {"learning_rate": 0.03}, "resources": {"world_size": 4}}',
    )
    spec, _ = ok(cli(args_for(paths), tmp_path), paths)
    assert spec["training"] == {"learning_rate": 0.03, "warmup": 100}
    assert spec["resources"] == {"accelerators": [{"count": 2, "type": "v100"}], "world_size": 4}


def test_defaults_do_not_override_run_or_flags_values(tmp_path):
    paths = setup(
        tmp_path,
        base="experiment_name: user-wins\ntraining: {}\nresources:\n  profile: base\n",
        defaults="training:\n  batch_size: 16\n  seed: 1\nresources:\n  profile: small\n",
        run="training:\n  batch_size: 128\n",
        flags='{"resources": {"profile": "large"}}',
    )
    spec, _ = ok(cli(args_for(paths), tmp_path), paths)
    assert spec["training"] == {"batch_size": 128, "seed": 1}
    assert spec["resources"] == {"profile": "large"}


def test_missing_flags_file_still_merges_defaults(tmp_path):
    paths = setup(
        tmp_path,
        base=(
            "experiment_name: flags-missing\n"
            "training:\n  optimizer: adam\n"
            "resources:\n  accelerators:\n    - type: t4\n      count: 2\n"
        ),
        defaults="training:\n  batch_size: 32\nresources:\n  world_size: 1\n",
        flags=None,
    )
    spec, _ = ok(cli(args_for(paths), tmp_path), paths)
    assert spec == {
        "experiment_name": "flags-missing",
        "resources": {"accelerators": [{"count": 2, "type": "t4"}], "world_size": 1},
        "training": {"batch_size": 32, "optimizer": "adam"},
    }


def test_unknown_override_file_ignored_but_defaults_merged(tmp_path):
    paths = setup(
        tmp_path,
        base="experiment_name: ignore-unknown\ntraining:\n  optimizer: adam\nresources:\n  profile: standard\n",
        defaults="training:\n  batch_size: 32\n",
        extra={"extra.yaml": "training:\n  optimizer: sgd\n", "notes.txt": "{{{ not yaml"},
    )
    spec, _ = ok(cli(args_for(paths), tmp_path), paths)
    assert spec == {
        "experiment_name": "ignore-unknown",
        "resources": {"profile": "standard"},
        "training": {"batch_size": 32, "optimizer": "adam"},
    }


def test_env_passthrough_does_not_block_defaults_merge(tmp_path):
    paths = setup(
        tmp_path,
        base="experiment_name: env-case\ntraining:\n  optimizer: adam\nresources:\n  profile: env-profile\n",
        defaults="training:\n  batch_size: 4\n",
        env="PROFILE=other\nSEED=3\n",
    )
    spec, _ = ok(cli(args_for(paths), tmp_path), paths)
    assert spec == {
        "experiment_name": "env-case",
        "resources": {"profile": "env-profile"},
        "training": {"batch_size": 4, "optimizer": "adam"},
    }


def test_canonical_ordering_with_defaults_keys(tmp_path):
    paths = setup(
        tmp_path,
        base=(
            "experiment_name: order-check\n"
            "misc:\n  zeta: 1\n  alpha: 2\n"
            "training:\n  optimizer: adam\n"
            "resources:\n  profile: p\n  accelerators:\n    - type: v100\n      count: 2\n"
        ),
        defaults="misc:\n  beta: 3\ntraining:\n  zz: 1\n  aa: 2\n",
        flags='{"misc": {"extra": true}}',
    )
    result = cli(args_for(paths), tmp_path)
    spec, _ = ok(result, paths)
    text = (paths["out"] / "final_spec.json").read_text(encoding="utf-8")
    top = json.loads(text, object_pairs_hook=list)
    assert [k for k, _ in top] == ["experiment_name", "misc", "resources", "training"]
    assert top[1][1] == [
        ("alpha", 2), ("beta", 3), ("extra", True), ("zeta", 1)
    ]
    assert spec["training"] == {"aa": 2, "optimizer": "adam", "zz": 1}


# ---------------------------------------------------------------------------
# Conflicts involving defaults.yaml are warned
# ---------------------------------------------------------------------------


def test_conflict_between_defaults_and_run_is_warned(tmp_path):
    paths = setup(
        tmp_path,
        base=(
            "experiment_name: conflict-stack\n"
            "training:\n  optimizer: adam\n"
            "resources:\n  accelerators:\n    - type: a10\n      count: 1\n"
        ),
        defaults="training:\n  checkpoint: every-epoch\n",
        run="training:\n  checkpoint:\n    mode: steps\n    interval: 500\n",
    )
    spec, warnings = ok(cli(args_for(paths), tmp_path), paths)
    assert spec["training"]["checkpoint"] == {"interval": 500, "mode": "steps"}
    assert warnings == "CONFLICT /training/checkpoint defaults.yaml -> run.yaml\n"


def test_duplicate_base_last_wins_and_defaults_conflict_warned(tmp_path):
    paths = setup(
        tmp_path,
        base="experiment_name: second\ntraining: {}\nresources:\n  profile: standard\n",
        defaults="training:\n  schedule: [1, 2]\n",
        flags='{"training": {"schedule": "cosine"}}',
    )
    first = tmp_path / "inputs" / "first_base.yaml"
    first.write_text(
        "experiment_name: first\ntraining:\n  schedule: {a: 1}\nresources:\n  profile: x\n",
        encoding="utf-8",
    )
    args = ["--base", str(first)] + args_for(paths)
    spec, warnings = ok(cli(args, tmp_path), paths)
    assert spec["experiment_name"] == "second"
    assert spec["training"] == {"schedule": "cosine"}
    assert warnings == "CONFLICT /training/schedule defaults.yaml -> flags.json\n"


def test_yaml_anchors_in_defaults_resolved_and_conflict_warned(tmp_path):
    paths = setup(
        tmp_path,
        base="experiment_name: anchors\ntraining:\n  optimizer: adam\nresources:\n  profile: standard\n",
        defaults=(
            "shared: &opt\n  lr: 0.1\n  momentum: 0.9\n"
            "training:\n  opt_params: *opt\n  tags: &tags [a, b]\n"
            "extra_tags: *tags\n"
        ),
        run="training:\n  tags: none\n",
    )
    spec, warnings = ok(cli(args_for(paths), tmp_path), paths)
    assert spec["training"] == {
        "opt_params": {"lr": 0.1, "momentum": 0.9},
        "optimizer": "adam",
        "tags": "none",
    }
    assert spec["extra_tags"] == ["a", "b"]
    assert warnings == "CONFLICT /training/tags defaults.yaml -> run.yaml\n"


# ---------------------------------------------------------------------------
# Error codes
# ---------------------------------------------------------------------------


def test_whitespace_only_experiment_name_is_missing_key(tmp_path):
    paths = setup(
        tmp_path,
        base='experiment_name: "   "\ntraining: {}\nresources:\n  profile: standard\n',
        defaults="training: {}\n",
    )
    err = error_code(cli(args_for(paths), tmp_path), paths)
    assert err["code"] == "MISSING_KEY"
    assert "experiment_name" in err["message"]


def test_scalar_defaults_layer_makes_invalid_structure(tmp_path):
    paths = setup(
        tmp_path,
        base="training:\n  optimizer: adam\nresources:\n  profile: standard\n",
        defaults="just-a-string\n",
    )
    err = error_code(cli(args_for(paths), tmp_path), paths)
    assert err["code"] == "INVALID_STRUCTURE"
