"""Acceptance tests for Part 3: run manifest fan-out & conflict surfacing.

Driven exclusively through the CLI:
    python synth_configs.py --base ... --overrides ... --fragments ... \
        --manifest ... --flags ... --env ... --out ...
"""

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "synth_configs.py"
TIMEOUT = 30

BASE = """\
experiment_name: exp-${STAGE}
training:
  optimizer: adam
resources:
  profile: standard
"""
DEFAULTS = """\
training:
  batch_size: 32
"""
ENV = "STAGE=prod\nGPU=a100\n"


def setup(tmp_path, manifest, files=None, base=BASE, defaults=DEFAULTS,
          global_flags="{}", env=ENV, fragments=None, meta=None):
    """Lay out inputs. `files` maps manifest-relative paths -> content."""
    inp = tmp_path / "inputs"
    ov = inp / "shared"
    ov.mkdir(parents=True)
    frag = inp / "fragments"
    frag.mkdir()
    mdir = inp / "manifest_dir"
    mdir.mkdir()
    out = tmp_path / "result"
    out.mkdir()
    (inp / "base.yaml").write_text(base, encoding="utf-8")
    (ov / "defaults.yaml").write_text(defaults, encoding="utf-8")
    if global_flags is not None:
        (inp / "global_flags.json").write_text(global_flags, encoding="utf-8")
    (inp / "env.list").write_text(env, encoding="utf-8")
    (mdir / "runs_manifest.csv").write_text(manifest, encoding="utf-8")
    for rel, content in (files or {}).items():
        p = mdir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    for name, content in (fragments or {}).items():
        (frag / name).write_text(content, encoding="utf-8")
    if meta is not None:
        (frag / "meta.yaml").write_text(meta, encoding="utf-8")
    return {
        "base": inp / "base.yaml",
        "overrides": ov,
        "fragments": frag,
        "manifest": mdir / "runs_manifest.csv",
        "mdir": mdir,
        "flags": inp / "global_flags.json",
        "env": inp / "env.list",
        "out": out,
    }


def cli(paths, cwd):
    args = [
        "--out", str(paths["out"]),
        "--manifest", str(paths["manifest"]),
        "--base", str(paths["base"]),
        "--overrides", str(paths["overrides"]),
        "--fragments", str(paths["fragments"]),
        "--flags", str(paths["flags"]),
        "--env", str(paths["env"]),
    ]
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=TIMEOUT,
        stdin=subprocess.DEVNULL,
    )


def run(tmp_path, manifest, **kwargs):
    paths = setup(tmp_path, manifest, **kwargs)
    # cwd deliberately differs from the manifest directory
    return cli(paths, tmp_path), paths


def summary(paths):
    return json.loads((paths["out"] / "summary.json").read_text(encoding="utf-8"))


def warning_lines(paths):
    text = (paths["out"] / "warnings.txt").read_bytes().decode("utf-8")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if lines:
        assert text.endswith("\n")
    return lines


def violations(paths):
    text = (paths["out"] / "violations.ndjson").read_bytes().decode("utf-8")
    return [json.loads(ln) for ln in text.splitlines() if ln.strip()]


def spec(paths, run_id):
    text = (paths["out"] / "out" / f"{run_id}.json").read_bytes().decode("utf-8")
    assert text.endswith("\n")
    data = json.loads(text)

    def check_sorted(pairs):
        keys = [k for k, _ in pairs]
        assert keys == sorted(keys), f"keys not sorted: {keys}"
        return dict(pairs)

    json.loads(text, object_pairs_hook=check_sorted)
    return data


def assert_ok_outputs(result, paths):
    assert result.returncode == 0, f"stderr={result.stderr!r}"
    for name in ("summary.json", "warnings.txt", "violations.ndjson"):
        assert (paths["out"] / name).is_file(), name


def err_envelope(result, code):
    assert result.returncode == 1, f"stdout={result.stdout!r} stderr={result.stderr!r}"
    lines = [ln for ln in result.stderr.splitlines() if ln.strip()]
    assert lines, "expected an error envelope on stderr"
    envelope = json.loads(lines[-1])
    assert set(envelope) == {"error"}
    e = envelope["error"]
    assert e["code"] == code, f"got {e!r}, expected {code}"
    assert isinstance(e["message"], str) and e["message"].strip()
    return e


# ---------------------------------------------------------------------------
# Spec examples
# ---------------------------------------------------------------------------

EX1_MANIFEST = """\
run_id,override_path,flags_path,notes
resnet_a,overrides/resnet_a.yaml,,baseline
resnet_b,overrides/resnet_b.yaml,flags/resnet_b.json,
"""
EX1_FILES = {
    "overrides/resnet_a.yaml": "training:\n  lr: 0.1\n",
    "overrides/resnet_b.yaml": "training:\n  optimizer: sgd\n",
    "flags/resnet_b.json": '{"training": {"optimizer": {"name": "lamb", "beta": 0.9}}}',
}


def test_example1_two_runs_one_conflict(tmp_path):
    result, paths = run(tmp_path, EX1_MANIFEST, files=EX1_FILES)
    assert_ok_outputs(result, paths)
    assert summary(paths) == {
        "total_runs": 2,
        "succeeded": 2,
        "failed": 0,
        "runs": [
            {"run_id": "resnet_a", "status": "ok", "warnings": 0,
             "conflicts": 0, "notes": "baseline"},
            {"run_id": "resnet_b", "status": "ok", "warnings": 1,
             "conflicts": 1, "notes": None},
        ],
    }
    assert warning_lines(paths) == [
        "CONFLICT resnet_b /training/optimizer overrides/resnet_b.yaml -> flags/resnet_b.json"
    ]
    assert violations(paths) == []
    assert sorted(p.name for p in (paths["out"] / "out").iterdir()) == [
        "resnet_a.json", "resnet_b.json"
    ]
    assert spec(paths, "resnet_a") == {
        "experiment_name": "exp-prod",
        "training": {"optimizer": "adam", "batch_size": 32, "lr": 0.1},
        "resources": {"profile": "standard"},
    }
    assert spec(paths, "resnet_b") == {
        "experiment_name": "exp-prod",
        "training": {"optimizer": {"name": "lamb", "beta": 0.9}, "batch_size": 32},
        "resources": {"profile": "standard"},
    }


def test_example2_missing_override_for_one_run(tmp_path):
    manifest = "run_id,override_path\nalpha,overrides/alpha.yaml\nbeta,overrides/beta.yaml\n"
    result, paths = run(tmp_path, manifest,
                        files={"overrides/alpha.yaml": "training:\n  lr: 0.5\n"})
    assert_ok_outputs(result, paths)
    assert (paths["out"] / "out" / "alpha.json").is_file()
    assert not (paths["out"] / "out" / "beta.json").exists()
    s = summary(paths)
    assert s["total_runs"] == 2
    assert s["succeeded"] == 1
    assert s["failed"] == 1
    assert [(r["run_id"], r["status"]) for r in s["runs"]] == [
        ("alpha", "ok"), ("beta", "error")
    ]
    assert s["runs"][0]["notes"] is None
    v = violations(paths)
    assert len(v) == 1
    assert set(v[0]) == {"run_id", "code", "message", "path"}
    assert v[0]["run_id"] == "beta"
    assert v[0]["code"] == "MISSING_FILE"
    assert v[0]["path"] == "overrides/beta.yaml"
    assert "overrides/beta.yaml" in v[0]["message"]


# ---------------------------------------------------------------------------
# Output files & canonical form
# ---------------------------------------------------------------------------


def test_run_spec_is_canonical_sorted_json(tmp_path):
    manifest = "run_id,override_path\nr1,o.yaml\n"
    result, paths = run(tmp_path, manifest,
                        files={"o.yaml": "zeta: 1\nalpha:\n  z: true\n  a: café\n"})
    assert_ok_outputs(result, paths)
    raw = (paths["out"] / "out" / "r1.json").read_bytes()
    text = raw.decode("utf-8")
    assert text.endswith("\n")
    data = json.loads(text)
    assert data["alpha"] == {"a": "café", "z": True}
    assert data["zeta"] == 1
    # keys appear in sorted order at each level
    assert list(json.loads(text, object_pairs_hook=lambda p: [k for k, _ in p])) == sorted(data)
    assert text.index('"alpha"') < text.index('"experiment_name"') < text.index('"zeta"')


def test_no_warnings_yields_empty_warnings_and_violations(tmp_path):
    manifest = "run_id,override_path\nr1,o.yaml\n"
    result, paths = run(tmp_path, manifest, files={"o.yaml": "training:\n  lr: 1\n"})
    assert_ok_outputs(result, paths)
    assert warning_lines(paths) == []
    assert violations(paths) == []
    assert summary(paths)["runs"] == [
        {"run_id": "r1", "status": "ok", "warnings": 0, "conflicts": 0, "notes": None}
    ]


def test_deterministic_outputs_across_invocations(tmp_path):
    a = tmp_path / "a"
    b = tmp_path / "b"
    a.mkdir()
    b.mkdir()
    r1, p1 = run(a, EX1_MANIFEST, files=EX1_FILES)
    r2, p2 = run(b, EX1_MANIFEST, files=EX1_FILES)
    assert r1.returncode == r2.returncode == 0
    for name in ("summary.json", "warnings.txt", "violations.ndjson",
                 "out/resnet_a.json", "out/resnet_b.json"):
        assert (p1["out"] / name).read_bytes() == (p2["out"] / name).read_bytes(), name


# ---------------------------------------------------------------------------
# Manifest parsing
# ---------------------------------------------------------------------------


def test_manifest_skips_blank_and_comment_lines(tmp_path):
    manifest = (
        "run_id,override_path,flags_path,notes\n"
        "# a comment line\n"
        "\n"
        "r1,o1.yaml,,first\n"
        "#r_hidden,o1.yaml,,hidden\n"
        "\n"
        "r2,o2.yaml,,second\n"
    )
    files = {"o1.yaml": "training:\n  lr: 1\n", "o2.yaml": "training:\n  lr: 2\n"}
    result, paths = run(tmp_path, manifest, files=files)
    assert_ok_outputs(result, paths)
    s = summary(paths)
    assert s["total_runs"] == 2
    assert [r["run_id"] for r in s["runs"]] == ["r1", "r2"]
    assert [r["notes"] for r in s["runs"]] == ["first", "second"]
    assert spec(paths, "r1")["training"]["lr"] == 1
    assert spec(paths, "r2")["training"]["lr"] == 2


def test_manifest_rfc4180_quoted_notes(tmp_path):
    manifest = (
        "run_id,override_path,flags_path,notes\r\n"
        'r1,o.yaml,,"lr sweep, ""wide"" range"\r\n'
    )
    result, paths = run(tmp_path, manifest, files={"o.yaml": "training:\n  lr: 1\n"})
    assert_ok_outputs(result, paths)
    assert summary(paths)["runs"][0]["notes"] == 'lr sweep, "wide" range'


def test_manifest_columns_in_any_order_and_optional_columns_absent(tmp_path):
    manifest = "override_path,run_id\no.yaml,only\n"
    result, paths = run(tmp_path, manifest, files={"o.yaml": "training:\n  lr: 3\n"})
    assert_ok_outputs(result, paths)
    assert summary(paths)["runs"] == [
        {"run_id": "only", "status": "ok", "warnings": 0, "conflicts": 0, "notes": None}
    ]
    assert spec(paths, "only")["training"]["lr"] == 3


def test_manifest_paths_resolved_against_manifest_dir(tmp_path):
    # The same relative filename exists in cwd with different content; the
    # manifest-relative file must win.
    manifest = "run_id,override_path,flags_path\nr1,sub/o.yaml,sub/f.json\n"
    files = {"sub/o.yaml": "training:\n  lr: 7\n", "sub/f.json": '{"training": {"momentum": 0.9}}'}
    paths = setup(tmp_path, manifest, files=files)
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "o.yaml").write_text("training:\n  lr: 999\n", encoding="utf-8")
    result = cli(paths, tmp_path)
    assert_ok_outputs(result, paths)
    t = spec(paths, "r1")["training"]
    assert t["lr"] == 7
    assert t["momentum"] == 0.9


def test_manifest_absolute_paths(tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    o = elsewhere / "abs_override.yaml"
    f = elsewhere / "abs_flags.json"
    o.write_text("training:\n  lr: 4\n", encoding="utf-8")
    f.write_text('{"training": {"epochs": 9}}', encoding="utf-8")
    manifest = f"run_id,override_path,flags_path\nr1,{o},{f}\n"
    result, paths = run(tmp_path, manifest)
    assert_ok_outputs(result, paths)
    t = spec(paths, "r1")["training"]
    assert t["lr"] == 4 and t["epochs"] == 9


def test_manifest_missing_required_column(tmp_path):
    manifest = "run_id,flags_path\nr1,\n"
    result, _ = run(tmp_path, manifest)
    err_envelope(result, "INVALID_MANIFEST")


def test_manifest_missing_run_id_column(tmp_path):
    manifest = "override_path,notes\no.yaml,x\n"
    result, _ = run(tmp_path, manifest, files={"o.yaml": "a: 1\n"})
    err_envelope(result, "INVALID_MANIFEST")


def test_manifest_duplicate_run_ids(tmp_path):
    manifest = "run_id,override_path\nr1,o.yaml\nr1,o.yaml\n"
    result, _ = run(tmp_path, manifest, files={"o.yaml": "a: 1\n"})
    err_envelope(result, "INVALID_MANIFEST")


def test_manifest_invalid_run_id_characters(tmp_path):
    manifest = "run_id,override_path\nbad.id,o.yaml\n"
    result, _ = run(tmp_path, manifest, files={"o.yaml": "a: 1\n"})
    err_envelope(result, "INVALID_MANIFEST")


def test_manifest_run_id_with_slash_rejected(tmp_path):
    manifest = "run_id,override_path\nok_1,o.yaml\nx/y,o.yaml\n"
    result, _ = run(tmp_path, manifest, files={"o.yaml": "a: 1\n"})
    err_envelope(result, "INVALID_MANIFEST")


def test_manifest_empty_run_id_rejected(tmp_path):
    manifest = "run_id,override_path\n,o.yaml\n"
    result, _ = run(tmp_path, manifest, files={"o.yaml": "a: 1\n"})
    err_envelope(result, "INVALID_MANIFEST")


def test_valid_run_id_characters_accepted(tmp_path):
    manifest = "run_id,override_path\nRun-01_b,o.yaml\n"
    result, paths = run(tmp_path, manifest, files={"o.yaml": "a: 1\n"})
    assert_ok_outputs(result, paths)
    assert spec(paths, "Run-01_b")["a"] == 1


# ---------------------------------------------------------------------------
# Layering & precedence
# ---------------------------------------------------------------------------


def test_layer_precedence_full_stack(tmp_path):
    base = """\
experiment_name: exp
training:
  optimizer: adam
  a: base
  b: base
  c: base
  d: base
resources:
  profile: standard
"""
    defaults = "training:\n  b: defaults\n  c: defaults\n  d: defaults\n"
    files = {
        "o.yaml": "training:\n  c: run\n  d: run\n  e: run\n",
        "f.json": '{"training": {"d": "runflags", "e": "runflags", "f": "runflags"}}',
    }
    manifest = "run_id,override_path,flags_path\nr1,o.yaml,f.json\n"
    result, paths = run(tmp_path, manifest, files=files, base=base, defaults=defaults,
                        global_flags='{"training": {"e": "global", "g": "global"}}')
    assert_ok_outputs(result, paths)
    assert spec(paths, "r1")["training"] == {
        "optimizer": "adam",
        "a": "base",
        "b": "defaults",
        "c": "run",
        "d": "runflags",
        "e": "global",
        "f": "runflags",
        "g": "global",
    }


def test_global_flags_apply_to_every_run(tmp_path):
    manifest = "run_id,override_path,flags_path\nr1,o1.yaml,f1.json\nr2,o2.yaml,\n"
    files = {
        "o1.yaml": "training:\n  lr: 1\n  epochs: 5\n",
        "f1.json": '{"training": {"epochs": 50}}',
        "o2.yaml": "training:\n  lr: 2\n  epochs: 6\n",
    }
    result, paths = run(tmp_path, manifest, files=files,
                        global_flags='{"training": {"epochs": 100}}')
    assert_ok_outputs(result, paths)
    assert spec(paths, "r1")["training"]["epochs"] == 100
    assert spec(paths, "r2")["training"]["epochs"] == 100
    assert spec(paths, "r1")["training"]["lr"] == 1
    assert spec(paths, "r2")["training"]["lr"] == 2


def test_missing_global_flags_file_is_tolerated(tmp_path):
    manifest = "run_id,override_path\nr1,o.yaml\n"
    result, paths = run(tmp_path, manifest, files={"o.yaml": "training:\n  lr: 1\n"},
                        global_flags=None)
    assert_ok_outputs(result, paths)
    assert spec(paths, "r1")["training"]["lr"] == 1


def test_runs_are_isolated_from_each_other(tmp_path):
    manifest = "run_id,override_path\nr1,o1.yaml\nr2,o2.yaml\n"
    files = {"o1.yaml": "only_r1: yes_r1\n", "o2.yaml": "only_r2: yes_r2\n"}
    result, paths = run(tmp_path, manifest, files=files)
    assert_ok_outputs(result, paths)
    s1, s2 = spec(paths, "r1"), spec(paths, "r2")
    assert s1["only_r1"] == "yes_r1" and "only_r2" not in s1
    assert s2["only_r2"] == "yes_r2" and "only_r1" not in s2


def test_env_interpolation_in_run_override_and_flags(tmp_path):
    manifest = "run_id,override_path,flags_path\nr1,o.yaml,f.json\n"
    files = {
        "o.yaml": "resources:\n  accelerators:\n    - type: ${GPU}\n      count: 2\n",
        "f.json": '{"tag": "${STAGE}-${GPU}"}',
    }
    result, paths = run(tmp_path, manifest, files=files)
    assert_ok_outputs(result, paths)
    data = spec(paths, "r1")
    assert data["experiment_name"] == "exp-prod"
    assert data["resources"]["accelerators"] == [{"type": "a100", "count": 2}]
    assert data["tag"] == "prod-a100"


def test_fragments_expand_in_run_override(tmp_path):
    manifest = "run_id,override_path\nr1,o.yaml\n"
    files = {"o.yaml": 'logging: "{{fragment:logger}}"\n'}
    result, paths = run(tmp_path, manifest, files=files,
                        fragments={"logger.yaml": "level: INFO\nformat: json\n"})
    assert_ok_outputs(result, paths)
    assert spec(paths, "r1")["logging"] == {"level": "INFO", "format": "json"}


# ---------------------------------------------------------------------------
# Warnings
# ---------------------------------------------------------------------------


def test_fragment_deprecation_warning_per_run_once(tmp_path):
    base = BASE + 'logging: "{{fragment:old_logger}}"\naudit: "{{fragment:old_logger}}"\n'
    manifest = "run_id,override_path\nr1,o.yaml\nr2,o.yaml\n"
    result, paths = run(
        tmp_path, manifest, base=base,
        files={"o.yaml": "training:\n  lr: 1\n"},
        fragments={"old_logger.yaml": "level: INFO\n"},
        meta="old_logger:\n  deprecated_reason: \"Use new_logger\"\n",
    )
    assert_ok_outputs(result, paths)
    assert warning_lines(paths) == [
        "FRAGMENT_DEPRECATED r1 old_logger Use new_logger",
        "FRAGMENT_DEPRECATED r2 old_logger Use new_logger",
    ]
    for r in summary(paths)["runs"]:
        assert r["status"] == "ok"
        assert r["warnings"] == 1
        assert r["conflicts"] == 0


def test_conflicts_sorted_by_pointer_within_run_and_by_manifest_row(tmp_path):
    # Manifest order: zz before aa, so zz's warnings come first.
    manifest = "run_id,override_path,flags_path\nzz,o.yaml,f.json\naa,o.yaml,f.json\n"
    files = {
        "o.yaml": "training:\n  sched: cosine\nextra:\n  mode: fast\nalpha: 1\n",
        # flag keys listed in non-sorted order to verify sorting by pointer
        "f.json": '{"training": {"sched": [1, 2]}, "extra": {"mode": 3}, "alpha": "one"}',
    }
    result, paths = run(tmp_path, manifest, files=files)
    assert_ok_outputs(result, paths)
    expected = []
    for rid in ("zz", "aa"):
        expected += [
            f"CONFLICT {rid} /alpha o.yaml -> f.json",
            f"CONFLICT {rid} /extra/mode o.yaml -> f.json",
            f"CONFLICT {rid} /training/sched o.yaml -> f.json",
        ]
    assert warning_lines(paths) == expected
    s = summary(paths)
    assert [r["run_id"] for r in s["runs"]] == ["zz", "aa"]
    for r in s["runs"]:
        assert r["warnings"] == 3 and r["conflicts"] == 3


def test_same_type_overwrite_is_not_a_conflict(tmp_path):
    manifest = "run_id,override_path,flags_path\nr1,o.yaml,f.json\n"
    files = {"o.yaml": "training:\n  lr: 1\n", "f.json": '{"training": {"lr": 2.5}}'}
    result, paths = run(tmp_path, manifest, files=files)
    assert_ok_outputs(result, paths)
    assert warning_lines(paths) == []
    assert spec(paths, "r1")["training"]["lr"] == 2.5


def test_conflict_from_global_flags_is_counted(tmp_path):
    manifest = "run_id,override_path\nr1,o.yaml\n"
    files = {"o.yaml": "training:\n  sched: cosine\n"}
    result, paths = run(tmp_path, manifest, files=files,
                        global_flags='{"training": {"sched": {"kind": "step"}}}')
    assert_ok_outputs(result, paths)
    lines = warning_lines(paths)
    assert len(lines) == 1
    assert lines[0].startswith("CONFLICT r1 /training/sched o.yaml -> ")
    r = summary(paths)["runs"][0]
    assert r["warnings"] == 1 and r["conflicts"] == 1
    assert spec(paths, "r1")["training"]["sched"] == {"kind": "step"}


def test_summary_counts_mix_conflicts_and_deprecations(tmp_path):
    base = BASE + 'logging: "{{fragment:old_logger}}"\n'
    manifest = "run_id,override_path,flags_path\nr1,o.yaml,f.json\n"
    files = {"o.yaml": "training:\n  sched: cosine\n",
             "f.json": '{"training": {"sched": 5}}'}
    result, paths = run(
        tmp_path, manifest, base=base, files=files,
        fragments={"old_logger.yaml": "level: INFO\n"},
        meta="old_logger:\n  deprecated_reason: legacy\n",
    )
    assert_ok_outputs(result, paths)
    lines = warning_lines(paths)
    assert sorted(lines) == sorted([
        "CONFLICT r1 /training/sched o.yaml -> f.json",
        "FRAGMENT_DEPRECATED r1 old_logger legacy",
    ])
    r = summary(paths)["runs"][0]
    assert r["warnings"] == 2 and r["conflicts"] == 1


# ---------------------------------------------------------------------------
# Per-run failures
# ---------------------------------------------------------------------------


def _run_ids_and_statuses(paths):
    return [(r["run_id"], r["status"]) for r in summary(paths)["runs"]]


def test_failed_run_validation_does_not_stop_others(tmp_path):
    manifest = "run_id,override_path\nbad,bad.yaml\ngood,good.yaml\n"
    files = {"bad.yaml": "resources: 5\n", "good.yaml": "training:\n  lr: 1\n"}
    result, paths = run(tmp_path, manifest, files=files)
    assert_ok_outputs(result, paths)
    assert _run_ids_and_statuses(paths) == [("bad", "error"), ("good", "ok")]
    s = summary(paths)
    assert s["succeeded"] == 1 and s["failed"] == 1 and s["total_runs"] == 2
    assert not (paths["out"] / "out" / "bad.json").exists()
    assert (paths["out"] / "out" / "good.json").is_file()
    v = violations(paths)
    assert len(v) == 1
    assert v[0]["run_id"] == "bad"
    assert v[0]["code"] == "INVALID_VALUE"
    assert set(v[0]) == {"run_id", "code", "message", "path"}
    assert isinstance(v[0]["message"], str) and v[0]["message"]


def test_parse_error_in_run_override(tmp_path):
    manifest = "run_id,override_path\ngood,good.yaml\nbroken,broken.yaml\n"
    files = {"good.yaml": "a: 1\n", "broken.yaml": "training: [unclosed\n"}
    result, paths = run(tmp_path, manifest, files=files)
    assert_ok_outputs(result, paths)
    assert _run_ids_and_statuses(paths) == [("good", "ok"), ("broken", "error")]
    v = violations(paths)
    assert [(x["run_id"], x["code"]) for x in v] == [("broken", "PARSE_ERROR")]


def test_parse_error_in_run_flags(tmp_path):
    manifest = "run_id,override_path,flags_path\ngood,o.yaml,\nbroken,o.yaml,f.json\n"
    files = {"o.yaml": "a: 1\n", "f.json": "{not json"}
    result, paths = run(tmp_path, manifest, files=files)
    assert_ok_outputs(result, paths)
    assert _run_ids_and_statuses(paths) == [("good", "ok"), ("broken", "error")]
    v = violations(paths)
    assert [(x["run_id"], x["code"]) for x in v] == [("broken", "PARSE_ERROR")]


def test_unknown_env_var_fails_only_that_run(tmp_path):
    manifest = "run_id,override_path\nr1,o1.yaml\nr2,o2.yaml\n"
    files = {"o1.yaml": "tag: ${NOPE}\n", "o2.yaml": "tag: ${STAGE}\n"}
    result, paths = run(tmp_path, manifest, files=files)
    assert_ok_outputs(result, paths)
    assert _run_ids_and_statuses(paths) == [("r1", "error"), ("r2", "ok")]
    assert spec(paths, "r2")["tag"] == "prod"
    v = violations(paths)
    assert [(x["run_id"], x["code"]) for x in v] == [("r1", "UNKNOWN_ENV_VAR")]


def test_unknown_fragment_fails_only_that_run(tmp_path):
    manifest = "run_id,override_path\nr1,o1.yaml\nr2,o2.yaml\n"
    files = {"o1.yaml": "a: 1\n", "o2.yaml": 'x: "{{fragment:ghost}}"\n'}
    result, paths = run(tmp_path, manifest, files=files)
    assert_ok_outputs(result, paths)
    assert _run_ids_and_statuses(paths) == [("r1", "ok"), ("r2", "error")]
    v = violations(paths)
    assert [(x["run_id"], x["code"]) for x in v] == [("r2", "UNKNOWN_FRAGMENT")]


def test_missing_flags_path_is_missing_file(tmp_path):
    manifest = "run_id,override_path,flags_path\nr1,o.yaml,\nr2,o.yaml,flags/nope.json\n"
    result, paths = run(tmp_path, manifest, files={"o.yaml": "a: 1\n"})
    assert_ok_outputs(result, paths)
    assert _run_ids_and_statuses(paths) == [("r1", "ok"), ("r2", "error")]
    v = violations(paths)
    assert len(v) == 1
    assert v[0]["run_id"] == "r2"
    assert v[0]["code"] == "MISSING_FILE"
    assert v[0]["path"] == "flags/nope.json"


def test_override_path_directory_is_missing_file(tmp_path):
    manifest = "run_id,override_path\nr1,o.yaml\nr2,adir\n"
    paths = setup(tmp_path, manifest, files={"o.yaml": "a: 1\n"})
    (paths["mdir"] / "adir").mkdir()
    result = cli(paths, tmp_path)
    assert_ok_outputs(result, paths)
    assert _run_ids_and_statuses(paths) == [("r1", "ok"), ("r2", "error")]
    v = violations(paths)
    assert [(x["run_id"], x["code"]) for x in v] == [("r2", "MISSING_FILE")]


def test_flags_path_directory_is_missing_file(tmp_path):
    manifest = "run_id,override_path,flags_path\nr1,o.yaml,\nr2,o.yaml,fdir\n"
    paths = setup(tmp_path, manifest, files={"o.yaml": "a: 1\n"})
    (paths["mdir"] / "fdir").mkdir()
    result = cli(paths, tmp_path)
    assert_ok_outputs(result, paths)
    assert _run_ids_and_statuses(paths) == [("r1", "ok"), ("r2", "error")]
    v = violations(paths)
    assert [(x["run_id"], x["code"]) for x in v] == [("r2", "MISSING_FILE")]


def test_violations_follow_manifest_order(tmp_path):
    manifest = (
        "run_id,override_path\n"
        "c_run,missing_c.yaml\n"
        "ok_run,o.yaml\n"
        "a_run,missing_a.yaml\n"
    )
    result, paths = run(tmp_path, manifest, files={"o.yaml": "a: 1\n"})
    assert_ok_outputs(result, paths)
    v = violations(paths)
    assert [(x["run_id"], x["code"]) for x in v] == [
        ("c_run", "MISSING_FILE"), ("a_run", "MISSING_FILE")
    ]
    text = (paths["out"] / "violations.ndjson").read_bytes().decode("utf-8")
    assert text.endswith("\n")


def test_all_runs_fail_exit_1_run_failure(tmp_path):
    manifest = "run_id,override_path\nr1,missing1.yaml\nr2,missing2.yaml\n"
    result, paths = run(tmp_path, manifest)
    err_envelope(result, "RUN_FAILURE")
    out_dir = paths["out"] / "out"
    assert not out_dir.exists() or list(out_dir.iterdir()) == []


def test_all_runs_fail_validation_exit_1(tmp_path):
    manifest = "run_id,override_path\nr1,o.yaml\n"
    result, paths = run(tmp_path, manifest, files={"o.yaml": "experiment_name: null\n"})
    err_envelope(result, "RUN_FAILURE")
    out_dir = paths["out"] / "out"
    assert not out_dir.exists() or list(out_dir.iterdir()) == []
