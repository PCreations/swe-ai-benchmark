"""Acceptance tests for synth_configs Part 3 (run manifest & conflict surfacing).

Only the public CLI interface (`python synth_configs.py ...`) is used.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROG = ROOT / "synth_configs.py"
TIMEOUT = 30

BASE = """\
experiment_name: resnet
training:
  optimizer: adam
  lr: 0.1
resources:
  profile: standard
  world_size: 4
"""

DEFAULTS = """\
training:
  batch_size: 64
"""


def make_case(tmp_path, manifest, files=None, base=BASE, defaults=DEFAULTS,
              global_flags="{}", env="ENV=prod\n", fragments=None, meta=None):
    """Build an input tree rooted at tmp/in; manifest lives in tmp/in.

    `files` maps paths relative to tmp/in to file contents.
    """
    d = tmp_path / "in"
    ov = d / "overrides"
    fr = d / "fragments"
    ov.mkdir(parents=True)
    fr.mkdir()
    out = tmp_path / "result"
    out.mkdir()
    (d / "base.yaml").write_text(base, encoding="utf-8")
    if defaults is not None:
        (ov / "defaults.yaml").write_text(defaults, encoding="utf-8")
    if global_flags is not None:
        (d / "global_flags.json").write_text(global_flags, encoding="utf-8")
    (d / "env.list").write_text(env, encoding="utf-8")
    for name, content in (fragments or {}).items():
        (fr / name).write_text(content, encoding="utf-8")
    if meta is not None:
        (fr / "meta.yaml").write_text(meta, encoding="utf-8")
    for rel, content in (files or {}).items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    (d / "runs_manifest.csv").write_text(manifest, encoding="utf-8")
    args = {
        "--base": str(d / "base.yaml"),
        "--overrides": str(ov),
        "--fragments": str(fr),
        "--manifest": str(d / "runs_manifest.csv"),
        "--flags": str(d / "global_flags.json"),
        "--env": str(d / "env.list"),
        "--out": str(out),
    }
    return args, out


def run_cli(args, order=None):
    argv = []
    for k in (order or list(args.keys())):
        argv += [k, args[k]]
    return subprocess.run(
        [sys.executable, str(PROG)] + argv,
        capture_output=True, text=True, timeout=TIMEOUT, cwd=str(ROOT),
        stdin=subprocess.DEVNULL,
    )


def ok(args, order=None):
    p = run_cli(args, order)
    assert p.returncode == 0, (p.returncode, p.stdout, p.stderr)
    return p


def load_summary(out):
    return json.loads((out / "summary.json").read_text(encoding="utf-8"))


def load_run(out, run_id):
    return json.loads((out / "out" / (run_id + ".json")).read_text(encoding="utf-8"))


def warning_lines(out):
    text = (out / "warnings.txt").read_text(encoding="utf-8")
    return [l for l in text.splitlines() if l.strip()]


def violations(out):
    text = (out / "violations.ndjson").read_text(encoding="utf-8")
    return [json.loads(l) for l in text.splitlines() if l.strip()]


def assert_error(proc, code):
    assert proc.returncode == 1, (proc.returncode, proc.stdout, proc.stderr)
    lines = [l for l in proc.stderr.strip().splitlines() if l.strip()]
    assert lines, proc.stderr
    env = json.loads(lines[-1])
    assert env["error"]["code"] == code, env
    assert isinstance(env["error"]["message"], str) and env["error"]["message"]
    return env


def assert_sorted_keys(obj):
    if isinstance(obj, dict):
        assert list(obj.keys()) == sorted(obj.keys())
        for v in obj.values():
            assert_sorted_keys(v)
    elif isinstance(obj, list):
        for v in obj:
            assert_sorted_keys(v)


def run_entry(summary, run_id):
    for r in summary["runs"]:
        if r["run_id"] == run_id:
            return r
    raise AssertionError("run %s not in summary" % run_id)


# ------------------------------------------------------------ spec examples

EX1_MANIFEST = """\
run_id,override_path,flags_path,notes
resnet_a,overrides/resnet_a.yaml,,baseline
resnet_b,overrides/resnet_b.yaml,flags/resnet_b.json,
"""

EX1_FILES = {
    "overrides/resnet_a.yaml": "training:\n  lr: 0.01\n",
    "overrides/resnet_b.yaml": "training:\n  optimizer: sgd\n",
    "flags/resnet_b.json": '{"training": {"optimizer": {"name": "sgd", "momentum": 0.9}}}',
}


def test_example1_two_runs_one_conflict(tmp_path):
    args, out = make_case(tmp_path, EX1_MANIFEST, EX1_FILES)
    p = ok(args)
    assert load_summary(out) == {
        "total_runs": 2,
        "succeeded": 2,
        "failed": 0,
        "runs": [
            {"run_id": "resnet_a", "status": "ok", "warnings": 0, "conflicts": 0,
             "notes": "baseline"},
            {"run_id": "resnet_b", "status": "ok", "warnings": 1, "conflicts": 1,
             "notes": None},
        ],
    }
    assert (out / "warnings.txt").read_text(encoding="utf-8") == (
        "CONFLICT resnet_b /training/optimizer overrides/resnet_b.yaml -> flags/resnet_b.json\n")
    assert violations(out) == []


def test_example1_per_run_specs(tmp_path):
    args, out = make_case(tmp_path, EX1_MANIFEST, EX1_FILES)
    ok(args)
    assert sorted(x.name for x in (out / "out").iterdir()) == ["resnet_a.json", "resnet_b.json"]
    assert load_run(out, "resnet_a") == {
        "experiment_name": "resnet",
        "training": {"optimizer": "adam", "lr": 0.01, "batch_size": 64},
        "resources": {"profile": "standard", "world_size": 4},
    }
    assert load_run(out, "resnet_b") == {
        "experiment_name": "resnet",
        "training": {"optimizer": {"name": "sgd", "momentum": 0.9}, "lr": 0.1,
                     "batch_size": 64},
        "resources": {"profile": "standard", "world_size": 4},
    }


def test_all_output_files_present(tmp_path):
    args, out = make_case(tmp_path, EX1_MANIFEST, EX1_FILES)
    ok(args)
    names = {x.name for x in out.iterdir()}
    assert {"out", "summary.json", "warnings.txt", "violations.ndjson"} <= names
    assert (out / "out").is_dir()


def test_example2_missing_override_one_run(tmp_path):
    manifest = "run_id,override_path\nalpha,overrides/alpha.yaml\nbeta,overrides/beta.yaml\n"
    files = {"overrides/alpha.yaml": "training:\n  lr: 0.5\n"}
    args, out = make_case(tmp_path, manifest, files)
    ok(args)
    assert (out / "out" / "alpha.json").is_file()
    assert not (out / "out" / "beta.json").exists()
    s = load_summary(out)
    assert s["total_runs"] == 2
    assert s["succeeded"] == 1
    assert s["failed"] == 1
    assert [r["run_id"] for r in s["runs"]] == ["alpha", "beta"]
    assert run_entry(s, "alpha")["status"] == "ok"
    assert run_entry(s, "beta")["status"] == "error"
    assert run_entry(s, "beta")["notes"] is None
    assert violations(out) == [{
        "run_id": "beta", "code": "MISSING_FILE",
        "message": "overrides/beta.yaml not found", "path": "overrides/beta.yaml",
    }]


# ------------------------------------------------------------ outputs format


def test_run_spec_canonical_format(tmp_path):
    base = """\
zeta: 1
experiment_name: e
training: {z: 1, a: {y: 2, b: 3}}
resources:
  profile: std
"""
    manifest = "run_id,override_path\nr1,o.yaml\n"
    args, out = make_case(tmp_path, manifest, {"o.yaml": "training:\n  m: x\n"}, base=base)
    ok(args)
    raw = (out / "out" / "r1.json").read_bytes()
    assert raw.endswith(b"\n") and not raw.endswith(b"\n\n")
    spec = json.loads(raw.decode("utf-8"))
    assert_sorted_keys(spec)
    assert raw.decode("utf-8") == json.dumps(spec, sort_keys=True, ensure_ascii=False,
                                             separators=(",", ":")) + "\n" \
        or raw.decode("utf-8") == json.dumps(spec, sort_keys=True, ensure_ascii=False) + "\n" \
        or raw.decode("utf-8") == json.dumps(spec, sort_keys=True, ensure_ascii=False,
                                             indent=2) + "\n"


def test_unicode_preserved_in_run_spec(tmp_path):
    manifest = "run_id,override_path\nr1,o.yaml\n"
    args, out = make_case(tmp_path, manifest, {"o.yaml": "experiment_name: \"café\"\n"})
    ok(args)
    assert load_run(out, "r1")["experiment_name"] == "café"


def test_empty_warnings_and_violations_files(tmp_path):
    manifest = "run_id,override_path\nr1,o.yaml\n"
    args, out = make_case(tmp_path, manifest, {"o.yaml": "training:\n  lr: 0.2\n"})
    ok(args)
    assert warning_lines(out) == []
    assert violations(out) == []


def test_summary_runs_in_manifest_order(tmp_path):
    manifest = "run_id,override_path\nzeta,o.yaml\nalpha,o.yaml\nmid-1,o.yaml\n"
    args, out = make_case(tmp_path, manifest, {"o.yaml": "training:\n  lr: 0.2\n"})
    ok(args)
    s = load_summary(out)
    assert [r["run_id"] for r in s["runs"]] == ["zeta", "alpha", "mid-1"]
    assert s["total_runs"] == 3 and s["succeeded"] == 3 and s["failed"] == 0


def test_runs_share_override_file(tmp_path):
    manifest = "run_id,override_path,flags_path\nr1,o.yaml,f1.json\nr2,o.yaml,f2.json\n"
    files = {"o.yaml": "training:\n  lr: 0.2\n",
             "f1.json": '{"training": {"seed": 1}}',
             "f2.json": '{"training": {"seed": 2}}'}
    args, out = make_case(tmp_path, manifest, files)
    ok(args)
    assert load_run(out, "r1")["training"]["seed"] == 1
    assert load_run(out, "r2")["training"]["seed"] == 2
    assert load_run(out, "r1")["training"]["lr"] == 0.2


def test_runs_are_isolated(tmp_path):
    manifest = "run_id,override_path\nr1,a.yaml\nr2,b.yaml\n"
    files = {"a.yaml": "training:\n  only_a: 1\n", "b.yaml": "training:\n  only_b: 2\n"}
    args, out = make_case(tmp_path, manifest, files)
    ok(args)
    assert "only_b" not in load_run(out, "r1")["training"]
    assert "only_a" not in load_run(out, "r2")["training"]


def test_notes_echoed_with_quoted_comma(tmp_path):
    manifest = ('run_id,override_path,flags_path,notes\n'
                'r1,o.yaml,,"lr sweep, step ""1"""\n'
                'r2,o.yaml,,\n')
    args, out = make_case(tmp_path, manifest, {"o.yaml": "{}\n"})
    ok(args)
    s = load_summary(out)
    assert run_entry(s, "r1")["notes"] == 'lr sweep, step "1"'
    assert run_entry(s, "r2")["notes"] is None


def test_notes_null_when_column_absent(tmp_path):
    manifest = "run_id,override_path\nr1,o.yaml\n"
    args, out = make_case(tmp_path, manifest, {"o.yaml": "{}\n"})
    ok(args)
    assert load_summary(out)["runs"] == [
        {"run_id": "r1", "status": "ok", "warnings": 0, "conflicts": 0, "notes": None}]


def test_columns_in_any_order(tmp_path):
    manifest = "notes,flags_path,override_path,run_id\nhello,f.json,o.yaml,r1\n"
    files = {"o.yaml": "training:\n  lr: 0.3\n", "f.json": '{"training": {"seed": 7}}'}
    args, out = make_case(tmp_path, manifest, files)
    ok(args)
    spec = load_run(out, "r1")
    assert spec["training"]["lr"] == 0.3 and spec["training"]["seed"] == 7
    assert run_entry(load_summary(out), "r1")["notes"] == "hello"


def test_crlf_manifest(tmp_path):
    manifest = "run_id,override_path,notes\r\nr1,o.yaml,n1\r\nr2,o.yaml,n2\r\n"
    args, out = make_case(tmp_path, manifest, {"o.yaml": "{}\n"})
    ok(args)
    s = load_summary(out)
    assert [r["notes"] for r in s["runs"]] == ["n1", "n2"]
    assert (out / "out" / "r2.json").is_file()


def test_blank_and_comment_lines_skipped(tmp_path):
    manifest = ("run_id,override_path\n"
                "# a comment line\n"
                "\n"
                "r1,o.yaml\n"
                "#r_ignored,o.yaml\n"
                "\n"
                "r2,o.yaml\n")
    args, out = make_case(tmp_path, manifest, {"o.yaml": "{}\n"})
    ok(args)
    s = load_summary(out)
    assert [r["run_id"] for r in s["runs"]] == ["r1", "r2"]
    assert s["total_runs"] == 2


def test_cli_flags_any_order(tmp_path):
    args, out = make_case(tmp_path, EX1_MANIFEST, EX1_FILES)
    order = ["--out", "--env", "--manifest", "--flags", "--fragments", "--overrides", "--base"]
    ok(args, order)
    assert load_summary(out)["succeeded"] == 2


def test_deterministic_outputs(tmp_path):
    results = []
    for i in range(2):
        sub = tmp_path / ("t%d" % i)
        sub.mkdir()
        args, out = make_case(sub, EX1_MANIFEST, EX1_FILES)
        ok(args)
        results.append(tuple((out / n).read_bytes() for n in
                             ("summary.json", "warnings.txt", "violations.ndjson",
                              "out/resnet_a.json", "out/resnet_b.json")))
    assert results[0] == results[1]


# ------------------------------------------------------------ paths


def test_paths_relative_to_manifest_dir_not_cwd(tmp_path):
    # Manifest lives in a subdirectory; paths are relative to it.
    manifest = "run_id,override_path,flags_path\nr1,ov/o.yaml,fl/f.json\n"
    args, out = make_case(tmp_path, "run_id,override_path\nunused,x.yaml\n", {
        "sub/ov/o.yaml": "training:\n  lr: 0.7\n",
        "sub/fl/f.json": '{"training": {"seed": 3}}',
        "sub/runs.csv": manifest,
    })
    args["--manifest"] = str(tmp_path / "in" / "sub" / "runs.csv")
    ok(args)
    spec = load_run(out, "r1")
    assert spec["training"]["lr"] == 0.7 and spec["training"]["seed"] == 3


def test_absolute_paths_in_manifest(tmp_path):
    ext = tmp_path / "elsewhere"
    ext.mkdir()
    (ext / "o.yaml").write_text("training:\n  lr: 0.9\n", encoding="utf-8")
    (ext / "f.json").write_text('{"training": {"seed": 9}}', encoding="utf-8")
    manifest = "run_id,override_path,flags_path\nr1,%s,%s\n" % (ext / "o.yaml", ext / "f.json")
    args, out = make_case(tmp_path, manifest)
    ok(args)
    spec = load_run(out, "r1")
    assert spec["training"]["lr"] == 0.9 and spec["training"]["seed"] == 9


# ------------------------------------------------------------ precedence


def test_precedence_full_chain(tmp_path):
    base = BASE.replace("training:\n", "training:\n  k: base\n  only_base: 1\n")
    defaults = "training:\n  k: defaults\n  only_defaults: 2\n"
    files = {
        "o.yaml": "training:\n  k: override\n  only_override: 3\n",
        "f.json": '{"training": {"k": "runflags", "only_runflags": 4}}',
    }
    manifest = "run_id,override_path,flags_path\nr1,o.yaml,f.json\nr2,o.yaml,\n"
    args, out = make_case(tmp_path, manifest, files, base=base, defaults=defaults,
                          global_flags='{"training": {"g": "global"}}')
    ok(args)
    t1 = load_run(out, "r1")["training"]
    assert t1["k"] == "runflags"
    assert t1["only_base"] == 1 and t1["only_defaults"] == 2
    assert t1["only_override"] == 3 and t1["only_runflags"] == 4
    assert t1["g"] == "global"
    t2 = load_run(out, "r2")["training"]
    assert t2["k"] == "override"
    assert "only_runflags" not in t2


def test_global_flags_beat_run_flags(tmp_path):
    files = {"o.yaml": "training:\n  lr: 0.2\n", "f.json": '{"training": {"lr": 0.3}}'}
    manifest = "run_id,override_path,flags_path\nr1,o.yaml,f.json\nr2,o.yaml,\n"
    args, out = make_case(tmp_path, manifest, files,
                          global_flags='{"training": {"lr": 0.05}}')
    ok(args)
    assert load_run(out, "r1")["training"]["lr"] == 0.05
    assert load_run(out, "r2")["training"]["lr"] == 0.05


def test_global_flags_missing_file_ok(tmp_path):
    manifest = "run_id,override_path\nr1,o.yaml\n"
    args, out = make_case(tmp_path, manifest, {"o.yaml": "training:\n  lr: 0.2\n"},
                          global_flags=None)
    ok(args)
    assert load_run(out, "r1")["training"]["lr"] == 0.2


def test_defaults_shared_across_runs(tmp_path):
    manifest = "run_id,override_path\nr1,a.yaml\nr2,b.yaml\n"
    files = {"a.yaml": "training:\n  lr: 1\n", "b.yaml": "training:\n  batch_size: 8\n"}
    args, out = make_case(tmp_path, manifest, files)
    ok(args)
    assert load_run(out, "r1")["training"]["batch_size"] == 64
    assert load_run(out, "r2")["training"]["batch_size"] == 8


def test_empty_run_flags_file_ok(tmp_path):
    manifest = "run_id,override_path,flags_path\nr1,o.yaml,f.json\n"
    args, out = make_case(tmp_path, manifest, {"o.yaml": "{}\n", "f.json": ""})
    ok(args)
    assert load_summary(out)["succeeded"] == 1


# ------------------------------------------------------------ fragments & env


def test_fragment_in_run_override(tmp_path):
    manifest = "run_id,override_path\nr1,o.yaml\n"
    files = {"o.yaml": 'logging: "{{fragment:logger}}"\n'}
    args, out = make_case(tmp_path, manifest, files,
                          fragments={"logger.yaml": "level: INFO\n"})
    ok(args)
    assert load_run(out, "r1")["logging"] == {"level": "INFO"}


def test_fragment_deprecation_includes_run_id(tmp_path):
    base = BASE + 'logging: "{{fragment:json_logger}}"\n'
    meta = 'json_logger:\n  deprecated_reason: "Use structured_logger"\n'
    manifest = "run_id,override_path\nr1,o.yaml\nr2,o.yaml\n"
    args, out = make_case(tmp_path, manifest, {"o.yaml": "{}\n"}, base=base,
                          fragments={"json_logger.yaml": "level: INFO\n"}, meta=meta)
    ok(args)
    assert warning_lines(out) == [
        "FRAGMENT_DEPRECATED r1 json_logger Use structured_logger",
        "FRAGMENT_DEPRECATED r2 json_logger Use structured_logger",
    ]
    s = load_summary(out)
    for rid in ("r1", "r2"):
        e = run_entry(s, rid)
        assert e["warnings"] == 1 and e["conflicts"] == 0


def test_fragment_deprecation_once_per_run(tmp_path):
    base = BASE + 'a: "{{fragment:old}}"\n'
    meta = 'old:\n  deprecated_reason: "gone"\n'
    manifest = "run_id,override_path\nr1,o.yaml\n"
    args, out = make_case(tmp_path, manifest, {"o.yaml": 'b: "{{fragment:old}}"\n'},
                          base=base, fragments={"old.yaml": "x: 1\n"}, meta=meta)
    ok(args)
    assert warning_lines(out) == ["FRAGMENT_DEPRECATED r1 old gone"]
    assert run_entry(load_summary(out), "r1")["warnings"] == 1


def test_env_interpolation_per_run(tmp_path):
    manifest = "run_id,override_path,flags_path\nr1,o.yaml,f.json\n"
    files = {"o.yaml": 'experiment_name: "exp-${ENV}"\n',
             "f.json": '{"training": {"tag": "${TAG}"}}'}
    args, out = make_case(tmp_path, manifest, files, env="ENV=prod\nTAG=t1\n",
                          global_flags='{"resources": {"profile": "${ENV}-pool"}}')
    ok(args)
    spec = load_run(out, "r1")
    assert spec["experiment_name"] == "exp-prod"
    assert spec["training"]["tag"] == "t1"
    assert spec["resources"]["profile"] == "prod-pool"


def test_unknown_env_var_fails_only_that_run(tmp_path):
    manifest = "run_id,override_path\ngood,a.yaml\nbad,b.yaml\n"
    files = {"a.yaml": "{}\n", "b.yaml": 'training:\n  tag: "${MISSING}"\n'}
    args, out = make_case(tmp_path, manifest, files)
    ok(args)
    assert (out / "out" / "good.json").is_file()
    assert not (out / "out" / "bad.json").exists()
    v = violations(out)
    assert len(v) == 1
    assert v[0]["run_id"] == "bad" and v[0]["code"] == "UNKNOWN_ENV_VAR"
    assert run_entry(load_summary(out), "bad")["status"] == "error"


def test_unknown_fragment_fails_only_that_run(tmp_path):
    manifest = "run_id,override_path\ngood,a.yaml\nbad,b.yaml\n"
    files = {"a.yaml": "{}\n", "b.yaml": 'x: "{{fragment:nope}}"\n'}
    args, out = make_case(tmp_path, manifest, files)
    ok(args)
    v = violations(out)
    assert [(x["run_id"], x["code"]) for x in v] == [("bad", "UNKNOWN_FRAGMENT")]


def test_fragment_cycle_fails_only_that_run(tmp_path):
    manifest = "run_id,override_path\ngood,a.yaml\nbad,b.yaml\n"
    files = {"a.yaml": "{}\n", "b.yaml": 'x: "{{fragment:c1}}"\n'}
    args, out = make_case(tmp_path, manifest, files, fragments={
        "c1.yaml": 'y: "{{fragment:c2}}"\n', "c2.yaml": 'z: "{{fragment:c1}}"\n'})
    ok(args)
    v = violations(out)
    assert [(x["run_id"], x["code"]) for x in v] == [("bad", "FRAGMENT_CYCLE")]
    assert (out / "out" / "good.json").is_file()


# ------------------------------------------------------------ conflicts


def test_conflict_override_vs_run_flags_labels(tmp_path):
    manifest = "run_id,override_path,flags_path\nr1,overrides/r1.yaml,flags/r1.json\n"
    files = {"overrides/r1.yaml": "training:\n  sched: [1, 2]\n",
             "flags/r1.json": '{"training": {"sched": "cosine"}}'}
    args, out = make_case(tmp_path, manifest, files)
    ok(args)
    assert warning_lines(out) == [
        "CONFLICT r1 /training/sched overrides/r1.yaml -> flags/r1.json"]


def test_conflict_from_global_flags_reported(tmp_path):
    manifest = "run_id,override_path\nr1,o.yaml\n"
    files = {"o.yaml": "training:\n  sched: cosine\n"}
    args, out = make_case(tmp_path, manifest, files,
                          global_flags='{"training": {"sched": {"kind": "step"}}}')
    ok(args)
    lines = warning_lines(out)
    assert len(lines) == 1
    assert lines[0].startswith("CONFLICT r1 /training/sched o.yaml -> ")
    e = run_entry(load_summary(out), "r1")
    assert e["warnings"] == 1 and e["conflicts"] == 1
    assert load_run(out, "r1")["training"]["sched"] == {"kind": "step"}


def test_conflict_against_base_has_run_id(tmp_path):
    manifest = "run_id,override_path\nr1,o.yaml\n"
    args, out = make_case(tmp_path, manifest, {"o.yaml": "training:\n  lr: fast\n"})
    ok(args)
    lines = warning_lines(out)
    assert len(lines) == 1
    assert lines[0].startswith("CONFLICT r1 /training/lr ")
    assert lines[0].endswith(" -> o.yaml")


def test_same_type_overwrite_no_conflict(tmp_path):
    manifest = "run_id,override_path,flags_path\nr1,o.yaml,f.json\n"
    files = {"o.yaml": "training:\n  optimizer: sgd\n",
             "f.json": '{"training": {"optimizer": "rmsprop"}}'}
    args, out = make_case(tmp_path, manifest, files)
    ok(args)
    assert warning_lines(out) == []


def test_warnings_sorted_by_pointer_within_run(tmp_path):
    manifest = "run_id,override_path,flags_path\nr1,o.yaml,f.json\n"
    files = {"o.yaml": "zz: 1\naa: 1\nmm:\n  q: 1\n",
             "f.json": '{"zz": "s", "mm": {"q": [1]}, "aa": {"x": 1}}'}
    args, out = make_case(tmp_path, manifest, files)
    ok(args)
    assert warning_lines(out) == [
        "CONFLICT r1 /aa o.yaml -> f.json",
        "CONFLICT r1 /mm/q o.yaml -> f.json",
        "CONFLICT r1 /zz o.yaml -> f.json",
    ]
    e = run_entry(load_summary(out), "r1")
    assert e["warnings"] == 3 and e["conflicts"] == 3


def test_warnings_grouped_by_manifest_row(tmp_path):
    manifest = ("run_id,override_path,flags_path\n"
                "zrun,o.yaml,f.json\n"
                "arun,o.yaml,f.json\n")
    files = {"o.yaml": "training:\n  sched: cosine\n",
             "f.json": '{"training": {"sched": 3}}'}
    args, out = make_case(tmp_path, manifest, files)
    ok(args)
    assert warning_lines(out) == [
        "CONFLICT zrun /training/sched o.yaml -> f.json",
        "CONFLICT arun /training/sched o.yaml -> f.json",
    ]


def test_warning_counts_mix_conflict_and_fragment(tmp_path):
    base = BASE + 'logging: "{{fragment:old}}"\n'
    meta = 'old:\n  deprecated_reason: "legacy"\n'
    manifest = "run_id,override_path,flags_path\nr1,o.yaml,f.json\n"
    files = {"o.yaml": "training:\n  sched: cosine\n",
             "f.json": '{"training": {"sched": false}}'}
    args, out = make_case(tmp_path, manifest, files, base=base,
                          fragments={"old.yaml": "level: INFO\n"}, meta=meta)
    ok(args)
    lines = warning_lines(out)
    assert sorted(lines) == sorted([
        "FRAGMENT_DEPRECATED r1 old legacy",
        "CONFLICT r1 /training/sched o.yaml -> f.json",
    ])
    e = run_entry(load_summary(out), "r1")
    assert e["warnings"] == 2 and e["conflicts"] == 1


def test_failed_run_still_ok_status_counts_other(tmp_path):
    manifest = "run_id,override_path,flags_path\ngood,o.yaml,f.json\nbad,missing.yaml,\n"
    files = {"o.yaml": "training:\n  sched: cosine\n",
             "f.json": '{"training": {"sched": 1}}'}
    args, out = make_case(tmp_path, manifest, files)
    ok(args)
    s = load_summary(out)
    assert run_entry(s, "good") == {"run_id": "good", "status": "ok", "warnings": 1,
                                    "conflicts": 1, "notes": None}
    assert run_entry(s, "bad")["status"] == "error"


# ------------------------------------------------------------ per-run failures


def test_missing_run_flags_file(tmp_path):
    manifest = "run_id,override_path,flags_path\nr1,o.yaml,\nr2,o.yaml,flags/nope.json\n"
    args, out = make_case(tmp_path, manifest, {"o.yaml": "{}\n"})
    ok(args)
    v = violations(out)
    assert len(v) == 1
    assert v[0]["run_id"] == "r2" and v[0]["code"] == "MISSING_FILE"
    assert v[0]["path"] == "flags/nope.json"
    assert not (out / "out" / "r2.json").exists()


def test_override_path_is_directory(tmp_path):
    manifest = "run_id,override_path\nr1,o.yaml\nr2,somedir\n"
    args, out = make_case(tmp_path, manifest, {"o.yaml": "{}\n", "somedir/x.yaml": "{}\n"})
    ok(args)
    v = violations(out)
    assert [(x["run_id"], x["code"]) for x in v] == [("r2", "MISSING_FILE")]


def test_flags_path_is_directory(tmp_path):
    manifest = "run_id,override_path,flags_path\nr1,o.yaml,\nr2,o.yaml,fdir\n"
    args, out = make_case(tmp_path, manifest, {"o.yaml": "{}\n", "fdir/x.json": "{}"})
    ok(args)
    v = violations(out)
    assert [(x["run_id"], x["code"]) for x in v] == [("r2", "MISSING_FILE")]


def test_parse_error_in_override(tmp_path):
    manifest = "run_id,override_path\nr1,good.yaml\nr2,bad.yaml\n"
    files = {"good.yaml": "{}\n", "bad.yaml": "training: [unclosed\n"}
    args, out = make_case(tmp_path, manifest, files)
    ok(args)
    v = violations(out)
    assert [(x["run_id"], x["code"]) for x in v] == [("r2", "PARSE_ERROR")]


def test_parse_error_in_run_flags(tmp_path):
    manifest = "run_id,override_path,flags_path\nr1,o.yaml,\nr2,o.yaml,bad.json\n"
    args, out = make_case(tmp_path, manifest, {"o.yaml": "{}\n", "bad.json": "{nope"})
    ok(args)
    v = violations(out)
    assert [(x["run_id"], x["code"]) for x in v] == [("r2", "PARSE_ERROR")]


def test_validation_error_in_run(tmp_path):
    manifest = "run_id,override_path\nr1,o.yaml\nr2,bad.yaml\n"
    files = {"o.yaml": "{}\n", "bad.yaml": "resources:\n  world_size: 0\n"}
    args, out = make_case(tmp_path, manifest, files)
    ok(args)
    v = violations(out)
    assert [(x["run_id"], x["code"]) for x in v] == [("r2", "INVALID_VALUE")]


def test_violation_object_shape(tmp_path):
    manifest = "run_id,override_path\nr1,o.yaml\nr2,bad.yaml\n"
    files = {"o.yaml": "{}\n", "bad.yaml": "experiment_name: null\n"}
    args, out = make_case(tmp_path, manifest, files)
    ok(args)
    v = violations(out)
    assert len(v) == 1
    assert set(v[0].keys()) == {"run_id", "code", "message", "path"}
    assert v[0]["run_id"] == "r2"
    assert v[0]["code"] == "MISSING_KEY"
    assert isinstance(v[0]["message"], str) and v[0]["message"]
    assert isinstance(v[0]["path"], str)


def test_violations_in_manifest_order(tmp_path):
    manifest = ("run_id,override_path\n"
                "z1,missing1.yaml\n"
                "ok1,o.yaml\n"
                "a1,missing2.yaml\n")
    args, out = make_case(tmp_path, manifest, {"o.yaml": "{}\n"})
    ok(args)
    v = violations(out)
    assert [x["run_id"] for x in v] == ["z1", "a1"]
    s = load_summary(out)
    assert s["succeeded"] == 1 and s["failed"] == 2
    assert [r["status"] for r in s["runs"]] == ["error", "ok", "error"]


def test_failed_run_warnings_not_in_output_spec(tmp_path):
    manifest = "run_id,override_path\nr1,o.yaml\nr2,missing.yaml\n"
    args, out = make_case(tmp_path, manifest, {"o.yaml": "{}\n"})
    ok(args)
    assert sorted(x.name for x in (out / "out").iterdir()) == ["r1.json"]


# ------------------------------------------------------------ all runs fail


def test_all_runs_fail_run_failure(tmp_path):
    manifest = "run_id,override_path\nr1,missing1.yaml\nr2,missing2.yaml\n"
    args, out = make_case(tmp_path, manifest)
    p = run_cli(args)
    assert_error(p, "RUN_FAILURE")
    assert not list((out / "out").glob("*.json")) if (out / "out").exists() else True


def test_all_runs_fail_validation(tmp_path):
    manifest = "run_id,override_path\nr1,o.yaml\n"
    args, out = make_case(tmp_path, manifest, {"o.yaml": "resources: []\n"})
    p = run_cli(args)
    assert_error(p, "RUN_FAILURE")


# ------------------------------------------------------------ manifest errors


def test_manifest_missing_required_column(tmp_path):
    manifest = "run_id,flags_path\nr1,f.json\n"
    args, out = make_case(tmp_path, manifest, {"f.json": "{}"})
    assert_error(run_cli(args), "INVALID_MANIFEST")


def test_manifest_missing_run_id_column(tmp_path):
    manifest = "override_path,notes\no.yaml,x\n"
    args, out = make_case(tmp_path, manifest, {"o.yaml": "{}\n"})
    assert_error(run_cli(args), "INVALID_MANIFEST")


def test_manifest_duplicate_run_id(tmp_path):
    manifest = "run_id,override_path\nr1,o.yaml\nr1,o.yaml\n"
    args, out = make_case(tmp_path, manifest, {"o.yaml": "{}\n"})
    assert_error(run_cli(args), "INVALID_MANIFEST")


@pytest.mark.parametrize("rid", ["bad id", "bad.id", "bad/id", "ünï"])
def test_manifest_invalid_run_id_chars(tmp_path, rid):
    manifest = "run_id,override_path\nok_1,o.yaml\n%s,o.yaml\n" % rid
    args, out = make_case(tmp_path, manifest, {"o.yaml": "{}\n"})
    assert_error(run_cli(args), "INVALID_MANIFEST")


def test_manifest_empty_run_id(tmp_path):
    manifest = "run_id,override_path\nr1,o.yaml\n,o.yaml\n"
    args, out = make_case(tmp_path, manifest, {"o.yaml": "{}\n"})
    assert_error(run_cli(args), "INVALID_MANIFEST")


def test_manifest_empty_file(tmp_path):
    args, out = make_case(tmp_path, "")
    assert_error(run_cli(args), "INVALID_MANIFEST")


def test_manifest_file_missing(tmp_path):
    args, out = make_case(tmp_path, "run_id,override_path\nr1,o.yaml\n", {"o.yaml": "{}\n"})
    args["--manifest"] = str(tmp_path / "in" / "no_such.csv")
    p = run_cli(args)
    assert p.returncode == 1
    env = json.loads([l for l in p.stderr.strip().splitlines() if l.strip()][-1])
    assert env["error"]["code"] in ("INVALID_MANIFEST", "MISSING_FILE")


def test_valid_run_id_characters_accepted(tmp_path):
    manifest = "run_id,override_path\nAbc_09-x,o.yaml\n"
    args, out = make_case(tmp_path, manifest, {"o.yaml": "{}\n"})
    ok(args)
    assert (out / "out" / "Abc_09-x.json").is_file()
