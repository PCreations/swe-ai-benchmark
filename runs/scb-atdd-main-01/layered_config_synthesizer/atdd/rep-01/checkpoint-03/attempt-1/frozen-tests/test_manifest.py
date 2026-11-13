"""Part 3: run manifest fan-out, summary, warnings, violations."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
PROGRAM = ROOT / "synth_configs.py"
TIMEOUT = 30

BASE = """\
experiment_name: exp
training:
  lr: 0.1
  optimizer: adam
resources:
  profile: standard
"""


class MRes:
    def __init__(self, proc, out):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        self.out = Path(out)

    def summary(self):
        return json.loads((self.out / "summary.json").read_text(encoding="utf-8"))

    def warnings_text(self):
        return (self.out / "warnings.txt").read_bytes().decode("utf-8")

    def warning_lines(self):
        return [l for l in self.warnings_text().split("\n") if l.strip()]

    def violations(self):
        text = (self.out / "violations.ndjson").read_bytes().decode("utf-8")
        return [json.loads(l) for l in text.split("\n") if l.strip()]

    def spec_path(self, run_id):
        return self.out / "out" / f"{run_id}.json"

    def spec(self, run_id):
        return json.loads(self.spec_path(run_id).read_text(encoding="utf-8"))

    def spec_ids(self):
        d = self.out / "out"
        if not d.is_dir():
            return []
        return sorted(p.stem for p in d.iterdir() if p.suffix == ".json")

    def error(self):
        lines = [l for l in self.stderr.splitlines() if l.strip()]
        assert len(lines) == 1, f"expected single-line stderr envelope: {self.stderr!r}"
        env = json.loads(lines[0])
        err = env["error"]
        assert isinstance(err["code"], str)
        assert isinstance(err["message"], str) and err["message"].strip()
        return err

    def run_entry(self, run_id):
        for r in self.summary()["runs"]:
            if r["run_id"] == run_id:
                return r
        raise AssertionError(f"run {run_id} not in summary")


class MCase:
    def __init__(self, tmp):
        self.tmp = tmp
        self.write("base.yaml", BASE)
        (tmp / "overrides").mkdir()
        self.write("overrides/defaults.yaml", "{}\n")
        (tmp / "fragments").mkdir()
        self.write("env.list", "")
        self.out = tmp / "result"
        self.out.mkdir()
        self.manifest = tmp / "runs_manifest.csv"
        self.global_flags = tmp / "global_flags.json"

    def write(self, rel, text):
        p = self.tmp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def set_manifest(self, text, rel="runs_manifest.csv"):
        self.manifest = self.write(rel, text)

    def args(self):
        return [
            "--base", str(self.tmp / "base.yaml"),
            "--overrides", str(self.tmp / "overrides"),
            "--fragments", str(self.tmp / "fragments"),
            "--manifest", str(self.manifest),
            "--flags", str(self.global_flags),
            "--env", str(self.tmp / "env.list"),
            "--out", str(self.out),
        ]

    def run(self, args=None):
        proc = subprocess.run(
            [sys.executable, str(PROGRAM), *(args if args is not None else self.args())],
            cwd=str(self.tmp),
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            stdin=subprocess.DEVNULL,
            env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        )
        return MRes(proc, self.out)


@pytest.fixture
def mc(tmp_path):
    return MCase(tmp_path)


def assert_ok(res):
    assert res.returncode == 0, f"rc={res.returncode} stderr={res.stderr}"
    for name in ("summary.json", "warnings.txt", "violations.ndjson"):
        assert (res.out / name).is_file(), name


# ---------- spec example 1 ----------

def test_example1_two_runs_one_conflict(mc):
    mc.write("base.yaml",
             "experiment_name: exp\ntraining:\n  lr: 0.1\nresources:\n  profile: standard\n")
    mc.write("overrides/resnet_a.yaml", "training:\n  optimizer: sgd\n")
    mc.write("overrides/resnet_b.yaml", "training:\n  optimizer: adam\n")
    mc.write("flags/resnet_b.json", '{"training": {"optimizer": {"name": "adamw"}}}')
    mc.write("global_flags.json", "{}")
    mc.set_manifest(
        "run_id,override_path,flags_path,notes\n"
        "resnet_a,overrides/resnet_a.yaml,,baseline\n"
        "resnet_b,overrides/resnet_b.yaml,flags/resnet_b.json,\n"
    )
    res = mc.run()
    assert_ok(res)
    assert res.summary() == {
        "total_runs": 2,
        "succeeded": 2,
        "failed": 0,
        "runs": [
            {"run_id": "resnet_a", "status": "ok", "warnings": 0, "conflicts": 0, "notes": "baseline"},
            {"run_id": "resnet_b", "status": "ok", "warnings": 1, "conflicts": 1, "notes": None},
        ],
    }
    assert res.warning_lines() == [
        "CONFLICT resnet_b /training/optimizer overrides/resnet_b.yaml -> flags/resnet_b.json"
    ]
    assert res.warnings_text().endswith("\n")
    assert res.violations() == []
    assert res.spec_ids() == ["resnet_a", "resnet_b"]
    assert res.spec("resnet_a") == {
        "experiment_name": "exp",
        "resources": {"profile": "standard"},
        "training": {"lr": 0.1, "optimizer": "sgd"},
    }
    assert res.spec("resnet_b")["training"]["optimizer"] == {"name": "adamw"}


# ---------- spec example 2 ----------

def test_example2_missing_override_for_one_run(mc):
    mc.write("overrides/alpha.yaml", "training:\n  epochs: 3\n")
    mc.set_manifest(
        "run_id,override_path\n"
        "alpha,overrides/alpha.yaml\n"
        "beta,overrides/beta.yaml\n"
    )
    res = mc.run()
    assert_ok(res)
    assert res.spec_ids() == ["alpha"]
    assert res.spec("alpha")["training"]["epochs"] == 3
    s = res.summary()
    assert s["total_runs"] == 2
    assert s["succeeded"] == 1
    assert s["failed"] == 1
    assert [r["run_id"] for r in s["runs"]] == ["alpha", "beta"]
    assert res.run_entry("alpha")["status"] == "ok"
    assert res.run_entry("beta")["status"] == "error"
    assert res.run_entry("alpha")["notes"] is None
    v = res.violations()
    assert len(v) == 1, v
    assert v[0]["run_id"] == "beta"
    assert v[0]["code"] == "MISSING_FILE"
    assert v[0]["path"] == "overrides/beta.yaml"
    assert "overrides/beta.yaml" in v[0]["message"]
    assert set(v[0]) == {"run_id", "code", "message", "path"}


# ---------- output format ----------

def test_per_run_spec_canonical_json(mc):
    mc.write("overrides/r1.yaml", "zeta: 1\nalpha:\n  b: 2\n  a: 1\n")
    mc.set_manifest("run_id,override_path\nr1,overrides/r1.yaml\n")
    res = mc.run()
    assert_ok(res)
    raw = res.spec_path("r1").read_bytes()
    text = raw.decode("utf-8")
    assert text.endswith("\n")
    data = json.loads(text)
    assert json.dumps(data, sort_keys=True) == json.dumps(json.loads(text), sort_keys=True)
    # keys appear in sorted order in the file
    assert list(data.keys()) == sorted(data.keys())
    assert list(data["alpha"].keys()) == ["a", "b"]


def test_summary_runs_in_manifest_order_with_notes(mc):
    for rid in ("zz", "aa", "mm"):
        mc.write(f"overrides/{rid}.yaml", f"training:\n  tag: {rid}\n")
    mc.set_manifest(
        "run_id,override_path,flags_path,notes\n"
        "zz,overrides/zz.yaml,,first\n"
        'aa,overrides/aa.yaml,,"has, comma"\n'
        "mm,overrides/mm.yaml,,\n"
    )
    res = mc.run()
    assert_ok(res)
    s = res.summary()
    assert [r["run_id"] for r in s["runs"]] == ["zz", "aa", "mm"]
    assert [r["notes"] for r in s["runs"]] == ["first", "has, comma", None]
    assert s["total_runs"] == 3 and s["succeeded"] == 3 and s["failed"] == 0
    for rid in ("zz", "aa", "mm"):
        assert res.spec(rid)["training"]["tag"] == rid


def test_empty_and_comment_lines_skipped(mc):
    mc.write("overrides/a.yaml", "{}\n")
    mc.write("overrides/b.yaml", "{}\n")
    mc.set_manifest(
        "run_id,override_path\n"
        "\n"
        "# a comment line\n"
        "a,overrides/a.yaml\n"
        "\n"
        "#b,overrides/missing.yaml\n"
        "b,overrides/b.yaml\n"
    )
    res = mc.run()
    assert_ok(res)
    s = res.summary()
    assert s["total_runs"] == 2
    assert [r["run_id"] for r in s["runs"]] == ["a", "b"]
    assert res.violations() == []


def test_column_order_independent(mc):
    mc.write("overrides/a.yaml", "training:\n  x: 1\n")
    mc.set_manifest("notes,override_path,run_id\nhello,overrides/a.yaml,a\n")
    res = mc.run()
    assert_ok(res)
    assert res.spec("a")["training"]["x"] == 1
    assert res.run_entry("a")["notes"] == "hello"


def test_flag_order_independent(mc):
    mc.write("overrides/a.yaml", "training:\n  x: 1\n")
    mc.set_manifest("run_id,override_path\na,overrides/a.yaml\n")
    args = mc.args()
    pairs = [args[i:i + 2] for i in range(0, len(args), 2)]
    reordered = [x for p in reversed(pairs) for x in p]
    res = mc.run(reordered)
    assert_ok(res)
    assert res.spec("a")["training"]["x"] == 1


# ---------- path resolution ----------

def test_paths_resolved_relative_to_manifest_dir(mc):
    mc.write("cfg/runs/ov/a.yaml", "training:\n  x: 7\n")
    mc.write("cfg/runs/fl/a.json", '{"training": {"y": 8}}')
    # decoy files relative to cwd that must NOT be used
    mc.write("ov/a.yaml", "training:\n  x: 999\n")
    mc.write("fl/a.json", '{"training": {"y": 999}}')
    mc.set_manifest("run_id,override_path,flags_path\na,ov/a.yaml,fl/a.json\n",
                    rel="cfg/runs/runs_manifest.csv")
    res = mc.run()
    assert_ok(res)
    t = res.spec("a")["training"]
    assert t["x"] == 7 and t["y"] == 8


def test_absolute_paths_in_manifest(mc):
    ov = mc.write("elsewhere/a.yaml", "training:\n  x: 5\n")
    fl = mc.write("elsewhere/a.json", '{"training": {"y": 6}}')
    mc.set_manifest(f"run_id,override_path,flags_path\na,{ov},{fl}\n",
                    rel="m/runs_manifest.csv")
    res = mc.run()
    assert_ok(res)
    t = res.spec("a")["training"]
    assert t["x"] == 5 and t["y"] == 6


# ---------- layering ----------

def test_layer_precedence(mc):
    mc.write("base.yaml",
             "experiment_name: exp\n"
             "training:\n  a: base\n  b: base\n  c: base\n  d: base\n  e: base\n"
             "resources:\n  profile: standard\n")
    mc.write("overrides/defaults.yaml", "training:\n  b: defaults\n  c: defaults\n  d: defaults\n  e: defaults\n")
    mc.write("overrides/r.yaml", "training:\n  c: run\n  d: run\n  e: run\n")
    mc.write("flags/r.json", '{"training": {"d": "runflags", "e": "runflags"}}')
    mc.write("global_flags.json", '{"training": {"e": "global"}}')
    mc.set_manifest("run_id,override_path,flags_path\nr,overrides/r.yaml,flags/r.json\n")
    res = mc.run()
    assert_ok(res)
    assert res.spec("r")["training"] == {
        "a": "base", "b": "defaults", "c": "run", "d": "runflags", "e": "global",
    }
    assert res.warning_lines() == []


def test_shared_defaults_and_global_flags_apply_to_every_run(mc):
    mc.write("overrides/defaults.yaml", "training:\n  batch_size: 64\n")
    mc.write("global_flags.json", '{"tracking": {"enabled": true}}')
    mc.write("overrides/a.yaml", "training:\n  x: 1\n")
    mc.write("overrides/b.yaml", "training:\n  x: 2\n")
    mc.set_manifest("run_id,override_path\na,overrides/a.yaml\nb,overrides/b.yaml\n")
    res = mc.run()
    assert_ok(res)
    for rid, x in (("a", 1), ("b", 2)):
        spec = res.spec(rid)
        assert spec["training"] == {"lr": 0.1, "optimizer": "adam", "batch_size": 64, "x": x}
        assert spec["tracking"] == {"enabled": True}


def test_runs_are_isolated(mc):
    mc.write("overrides/a.yaml", "training:\n  only_a: 1\n")
    mc.write("overrides/b.yaml", "training:\n  only_b: 2\n")
    mc.write("flags/a.json", '{"extra_a": true}')
    mc.set_manifest("run_id,override_path,flags_path\n"
                    "a,overrides/a.yaml,flags/a.json\nb,overrides/b.yaml,\n")
    res = mc.run()
    assert_ok(res)
    a, b = res.spec("a"), res.spec("b")
    assert "only_b" not in a["training"] and a["extra_a"] is True
    assert "only_a" not in b["training"] and "extra_a" not in b


def test_missing_global_flags_file_is_ok(mc):
    mc.write("overrides/a.yaml", "training:\n  x: 1\n")
    mc.set_manifest("run_id,override_path\na,overrides/a.yaml\n")
    assert not mc.global_flags.exists()
    res = mc.run()
    assert_ok(res)
    assert res.spec("a")["training"]["x"] == 1


def test_env_interpolation_in_run_layers(mc):
    mc.write("env.list", "ENV=prod\nUSER_TAG=nightly\n")
    mc.write("base.yaml",
             "experiment_name: exp-${ENV}\ntraining:\n  lr: 0.1\nresources:\n  profile: standard\n")
    mc.write("overrides/a.yaml", "training:\n  tag: ${USER_TAG}\n")
    mc.write("flags/a.json", '{"output": "/data/${ENV}/a"}')
    mc.write("global_flags.json", '{"cluster": "c-${ENV}"}')
    mc.set_manifest("run_id,override_path,flags_path\na,overrides/a.yaml,flags/a.json\n")
    res = mc.run()
    assert_ok(res)
    spec = res.spec("a")
    assert spec["experiment_name"] == "exp-prod"
    assert spec["training"]["tag"] == "nightly"
    assert spec["output"] == "/data/prod/a"
    assert spec["cluster"] == "c-prod"


def test_fragments_expand_per_run(mc):
    mc.write("base.yaml", BASE + 'logging: "{{fragment:log}}"\n')
    mc.write("fragments/log.yaml", "level: INFO\n")
    mc.write("fragments/big.yaml", "profile: big\nworld_size: 8\n")
    mc.write("overrides/a.yaml", 'resources: "{{fragment:big}}"\n')
    mc.write("overrides/b.yaml", "{}\n")
    mc.set_manifest("run_id,override_path\na,overrides/a.yaml\nb,overrides/b.yaml\n")
    res = mc.run()
    assert_ok(res)
    assert res.spec("a")["logging"] == {"level": "INFO"}
    assert res.spec("a")["resources"] == {"profile": "big", "world_size": 8}
    assert res.spec("b")["resources"] == {"profile": "standard"}


# ---------- warnings ----------

def test_fragment_deprecated_includes_run_id_once_per_run(mc):
    mc.write("base.yaml", BASE + 'logging: "{{fragment:old_log}}"\nlogging2: "{{fragment:old_log}}"\n')
    mc.write("fragments/old_log.yaml", "level: INFO\n")
    mc.write("fragments/meta.yaml", 'old_log:\n  deprecated_reason: "Use new_log"\n')
    mc.write("overrides/a.yaml", "{}\n")
    mc.write("overrides/b.yaml", "{}\n")
    mc.set_manifest("run_id,override_path,notes\na,overrides/a.yaml,\nb,overrides/b.yaml,x\n")
    res = mc.run()
    assert_ok(res)
    assert res.warning_lines() == [
        "FRAGMENT_DEPRECATED a old_log Use new_log",
        "FRAGMENT_DEPRECATED b old_log Use new_log",
    ]
    for rid in ("a", "b"):
        e = res.run_entry(rid)
        assert e["warnings"] == 1 and e["conflicts"] == 0


def test_conflict_counts_and_total_warnings(mc):
    mc.write("base.yaml", BASE + 'logging: "{{fragment:old_log}}"\n')
    mc.write("fragments/old_log.yaml", "level: INFO\n")
    mc.write("fragments/meta.yaml", 'old_log:\n  deprecated_reason: "gone"\n')
    mc.write("overrides/a.yaml", "training:\n  lr: fast\n  optimizer: [adam]\n")
    mc.set_manifest("run_id,override_path\na,overrides/a.yaml\n")
    res = mc.run()
    assert_ok(res)
    e = res.run_entry("a")
    assert e["conflicts"] == 2
    assert e["warnings"] == 3
    lines = res.warning_lines()
    assert len(lines) == 3
    assert "FRAGMENT_DEPRECATED a old_log gone" in lines
    conflicts = [l for l in lines if l.startswith("CONFLICT ")]
    assert len(conflicts) == 2
    assert all(l.startswith("CONFLICT a /training/") for l in conflicts)
    assert all("overrides/a.yaml" in l for l in conflicts)


def test_conflict_from_global_flags_names_run(mc):
    mc.write("overrides/a.yaml", "{}\n")
    mc.write("global_flags.json", '{"training": {"lr": "auto"}}')
    mc.set_manifest("run_id,override_path\na,overrides/a.yaml\n")
    res = mc.run()
    assert_ok(res)
    lines = res.warning_lines()
    assert len(lines) == 1, lines
    assert lines[0].startswith("CONFLICT a /training/lr ")
    assert " -> " in lines[0]
    assert res.spec("a")["training"]["lr"] == "auto"


def test_warnings_ordered_by_manifest_row_then_pointer(mc):
    mc.write("base.yaml",
             "experiment_name: exp\n"
             "training:\n  a: 1\n  m: 1\n  z: 1\n"
             "resources:\n  profile: standard\n")
    # within run "second", conflicts produced by different layers in non-sorted order
    mc.write("overrides/second.yaml", "training:\n  z: zz\n")
    mc.write("flags/second.json", '{"training": {"a": "aa", "m": "mm"}}')
    mc.write("overrides/first.yaml", "training:\n  m: [1]\n")
    mc.set_manifest(
        "run_id,override_path,flags_path\n"
        "second,overrides/second.yaml,flags/second.json\n"
        "first,overrides/first.yaml,\n"
    )
    res = mc.run()
    assert_ok(res)
    lines = res.warning_lines()
    prefixes = [" ".join(l.split(" ")[:3]) for l in lines]
    assert prefixes == [
        "CONFLICT second /training/a",
        "CONFLICT second /training/m",
        "CONFLICT second /training/z",
        "CONFLICT first /training/m",
    ]
    assert res.run_entry("second")["conflicts"] == 3
    assert res.run_entry("first")["conflicts"] == 1


def test_no_warnings_file_empty(mc):
    mc.write("overrides/a.yaml", "training:\n  x: 1\n")
    mc.set_manifest("run_id,override_path\na,overrides/a.yaml\n")
    res = mc.run()
    assert_ok(res)
    assert res.warnings_text() in ("", "\n")
    assert res.violations() == []


# ---------- per-run failures ----------

def test_missing_flags_file_for_run(mc):
    mc.write("overrides/a.yaml", "{}\n")
    mc.write("overrides/b.yaml", "{}\n")
    mc.set_manifest("run_id,override_path,flags_path\n"
                    "a,overrides/a.yaml,\nb,overrides/b.yaml,flags/nope.json\n")
    res = mc.run()
    assert_ok(res)
    assert res.spec_ids() == ["a"]
    v = res.violations()
    assert len(v) == 1
    assert v[0]["run_id"] == "b" and v[0]["code"] == "MISSING_FILE"
    assert "flags/nope.json" in v[0]["path"]


def test_override_path_is_directory(mc):
    mc.write("overrides/a.yaml", "{}\n")
    (mc.tmp / "overrides" / "dir.yaml").mkdir()
    mc.set_manifest("run_id,override_path\na,overrides/a.yaml\nb,overrides/dir.yaml\n")
    res = mc.run()
    assert_ok(res)
    assert res.spec_ids() == ["a"]
    v = res.violations()
    assert [(x["run_id"], x["code"]) for x in v] == [("b", "MISSING_FILE")]
    assert res.run_entry("b")["status"] == "error"


def test_flags_path_is_directory(mc):
    mc.write("overrides/a.yaml", "{}\n")
    (mc.tmp / "flags" / "dir.json").mkdir(parents=True)
    mc.set_manifest("run_id,override_path,flags_path\n"
                    "a,overrides/a.yaml,\nb,overrides/a.yaml,flags/dir.json\n")
    res = mc.run()
    assert_ok(res)
    assert res.spec_ids() == ["a"]
    v = res.violations()
    assert [(x["run_id"], x["code"]) for x in v] == [("b", "MISSING_FILE")]


@pytest.mark.parametrize(
    "override,flags,code",
    [
        ("training: [unclosed\n", None, "PARSE_ERROR"),
        ("{}\n", "{not json", "PARSE_ERROR"),
        ("resources:\n  world_size: -1\n", None, "INVALID_VALUE"),
        ("experiment_name: \"\"\n", None, "MISSING_KEY"),
        ("training:\n  tag: ${NOPE}\n", None, "UNKNOWN_ENV_VAR"),
        ('logging: "{{fragment:missing_one}}"\n', None, "UNKNOWN_FRAGMENT"),
    ],
)
def test_run_failure_codes_logged(mc, override, flags, code):
    mc.write("overrides/good.yaml", "{}\n")
    mc.write("overrides/bad.yaml", override)
    flags_col = ""
    if flags is not None:
        mc.write("flags/bad.json", flags)
        flags_col = "flags/bad.json"
    mc.set_manifest("run_id,override_path,flags_path\n"
                    f"bad,overrides/bad.yaml,{flags_col}\n"
                    "good,overrides/good.yaml,\n")
    res = mc.run()
    assert_ok(res)
    assert res.spec_ids() == ["good"]
    v = res.violations()
    assert len(v) == 1, v
    assert v[0]["run_id"] == "bad"
    assert v[0]["code"] == code
    assert isinstance(v[0]["message"], str) and v[0]["message"]
    assert isinstance(v[0]["path"], str)
    s = res.summary()
    assert s["succeeded"] == 1 and s["failed"] == 1
    assert res.run_entry("bad")["status"] == "error"
    assert res.run_entry("good")["status"] == "ok"


def test_fragment_cycle_in_run_override(mc):
    mc.write("fragments/x.yaml", 'k: "{{fragment:y}}"\n')
    mc.write("fragments/y.yaml", 'k: "{{fragment:x}}"\n')
    mc.write("overrides/ok.yaml", "{}\n")
    mc.write("overrides/cyc.yaml", 'extra: "{{fragment:x}}"\n')
    mc.set_manifest("run_id,override_path\nok,overrides/ok.yaml\ncyc,overrides/cyc.yaml\n")
    res = mc.run()
    assert_ok(res)
    assert res.spec_ids() == ["ok"]
    v = res.violations()
    assert [(x["run_id"], x["code"]) for x in v] == [("cyc", "FRAGMENT_CYCLE")]


def test_violations_ordered_by_manifest_row(mc):
    mc.write("overrides/ok.yaml", "{}\n")
    mc.set_manifest("run_id,override_path\n"
                    "c,overrides/c.yaml\nok,overrides/ok.yaml\na,overrides/a.yaml\n")
    res = mc.run()
    assert_ok(res)
    v = res.violations()
    assert [x["run_id"] for x in v] == ["c", "a"]
    assert all(x["code"] == "MISSING_FILE" for x in v)


def test_all_runs_fail_exit_1_run_failure(mc):
    mc.set_manifest("run_id,override_path\na,overrides/a.yaml\nb,overrides/b.yaml\n")
    res = mc.run()
    assert res.returncode == 1, res.stderr
    assert res.error()["code"] == "RUN_FAILURE"
    assert res.spec_ids() == []


def test_failed_run_warnings_do_not_produce_spec(mc):
    mc.write("overrides/ok.yaml", "{}\n")
    mc.write("overrides/bad.yaml", "resources:\n  profile: 5\n")
    mc.set_manifest("run_id,override_path\nok,overrides/ok.yaml\nbad,overrides/bad.yaml\n")
    res = mc.run()
    assert_ok(res)
    assert not res.spec_path("bad").exists()
    assert res.spec_path("ok").exists()
    assert res.run_entry("bad")["status"] == "error"


# ---------- manifest-wide errors ----------

def assert_manifest_error(res):
    assert res.returncode == 1, f"rc={res.returncode} stderr={res.stderr}"
    assert res.error()["code"] == "INVALID_MANIFEST"
    assert res.spec_ids() == []
    vpath = res.out / "violations.ndjson"
    if vpath.is_file():
        v = res.violations()
        for entry in v:
            assert entry["code"] == "INVALID_MANIFEST"


def test_duplicate_run_ids(mc):
    mc.write("overrides/a.yaml", "{}\n")
    mc.set_manifest("run_id,override_path\na,overrides/a.yaml\na,overrides/a.yaml\n")
    res = mc.run()
    assert_manifest_error(res)
    vpath = res.out / "violations.ndjson"
    if vpath.is_file() and res.violations():
        assert any(e["run_id"] is None for e in res.violations())


def test_missing_required_column_override_path(mc):
    mc.write("overrides/a.yaml", "{}\n")
    mc.set_manifest("run_id,flags_path\na,\n")
    assert_manifest_error(mc.run())


def test_missing_required_column_run_id(mc):
    mc.write("overrides/a.yaml", "{}\n")
    mc.set_manifest("override_path,notes\noverrides/a.yaml,x\n")
    assert_manifest_error(mc.run())


@pytest.mark.parametrize("rid", ["bad id", "bad.id", "bad/id", "ünï"])
def test_invalid_run_id_characters(mc, rid):
    mc.write("overrides/a.yaml", "{}\n")
    mc.set_manifest(f"run_id,override_path\nok,overrides/a.yaml\n{rid},overrides/a.yaml\n")
    assert_manifest_error(mc.run())


def test_empty_run_id(mc):
    mc.write("overrides/a.yaml", "{}\n")
    mc.set_manifest("run_id,override_path\nok,overrides/a.yaml\n,overrides/a.yaml\n")
    assert_manifest_error(mc.run())


def test_valid_run_id_characters(mc):
    mc.write("overrides/a.yaml", "{}\n")
    mc.set_manifest("run_id,override_path\nAb-9_x,overrides/a.yaml\n")
    res = mc.run()
    assert_ok(res)
    assert res.spec_ids() == ["Ab-9_x"]


def test_manifest_file_missing(mc):
    mc.manifest = mc.tmp / "nope.csv"
    res = mc.run()
    assert res.returncode == 1
    assert res.error()["code"] in {"INVALID_MANIFEST", "MISSING_FILE"}
    assert res.spec_ids() == []


# ---------- determinism ----------

def test_outputs_deterministic(mc):
    mc.write("base.yaml", BASE + 'logging: "{{fragment:old_log}}"\n')
    mc.write("fragments/old_log.yaml", "level: INFO\n")
    mc.write("fragments/meta.yaml", 'old_log:\n  deprecated_reason: "r"\n')
    mc.write("overrides/a.yaml", "training:\n  lr: x\n  optimizer: {n: 1}\n")
    mc.write("overrides/b.yaml", "{}\n")
    mc.set_manifest("run_id,override_path\na,overrides/a.yaml\nb,overrides/b.yaml\nc,overrides/c.yaml\n")
    first = mc.run()
    assert_ok(first)
    names = ["summary.json", "warnings.txt", "violations.ndjson", "out/a.json", "out/b.json"]
    snap = {n: (first.out / n).read_bytes() for n in names}
    import shutil
    shutil.rmtree(mc.out)
    mc.out.mkdir()
    second = mc.run()
    assert_ok(second)
    for n in names:
        assert (second.out / n).read_bytes() == snap[n], n
