"""Part 4: hardware profiles and JSON Schema validation."""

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
  profile: gpu_small
"""

HARDWARE = """\
gpu_small:
  accelerators:
    - type: a100
      count: 4
  max_world_size: 8
gpu_xlarge:
  accelerators:
    - type: a100
      count: 8
  max_world_size: 64
  defaults:
    resources:
      world_size: 16
    training:
      launcher: torchrun
  constraints:
    world_size_multiple_of: 8
"""

PERMISSIVE_SCHEMA = '{"$schema": "http://json-schema.org/draft-07/schema#", "type": "object"}'

STRICT_SCHEMA = json.dumps({
    "$schema": "http://json-schema.org/draft-07/schema#",
    "type": "object",
    "required": ["experiment_name", "training", "resources"],
    "properties": {
        "experiment_name": {"type": "string"},
        "training": {
            "type": "object",
            "required": ["optimizer", "lr"],
            "properties": {
                "lr": {"type": "number"},
                "optimizer": {"type": "string"},
            },
        },
        "resources": {"type": "object"},
    },
})


class HRes:
    def __init__(self, proc, out):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr
        self.out = Path(out)

    def summary(self):
        return json.loads((self.out / "summary.json").read_text(encoding="utf-8"))

    def warning_lines(self):
        text = (self.out / "warnings.txt").read_bytes().decode("utf-8")
        return [l for l in text.split("\n") if l.strip()]

    def graded_warnings(self):
        return [l for l in self.warning_lines()
                if l.startswith("CONFLICT ") or l.startswith("FRAGMENT_DEPRECATED ")]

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
        err = json.loads(lines[0])["error"]
        assert isinstance(err["code"], str)
        assert isinstance(err["message"], str) and err["message"].strip()
        return err

    def run_entry(self, run_id):
        for r in self.summary()["runs"]:
            if r["run_id"] == run_id:
                return r
        raise AssertionError(f"run {run_id} not in summary")


class HCase:
    def __init__(self, tmp):
        self.tmp = tmp
        self.write("base.yaml", BASE)
        (tmp / "overrides").mkdir()
        self.write("overrides/defaults.yaml", "{}\n")
        (tmp / "fragments").mkdir()
        self.write("env.list", "")
        self.write("global_flags.json", "{}")
        self.write("schema.json", PERMISSIVE_SCHEMA)
        self.write("hardware.yaml", HARDWARE)
        self.out = tmp / "result"
        self.out.mkdir()
        self.manifest = tmp / "runs_manifest.csv"

    def write(self, rel, text):
        p = self.tmp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        return p

    def set_manifest(self, text):
        self.manifest = self.write("runs_manifest.csv", text)

    def args(self):
        return [
            "--base", str(self.tmp / "base.yaml"),
            "--overrides", str(self.tmp / "overrides"),
            "--fragments", str(self.tmp / "fragments"),
            "--manifest", str(self.manifest),
            "--flags", str(self.tmp / "global_flags.json"),
            "--schema", str(self.tmp / "schema.json"),
            "--hardware", str(self.tmp / "hardware.yaml"),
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
        return HRes(proc, self.out)


@pytest.fixture
def hc(tmp_path):
    return HCase(tmp_path)


def assert_ok(res):
    assert res.returncode == 0, f"rc={res.returncode} stderr={res.stderr}"
    for name in ("summary.json", "warnings.txt", "violations.ndjson"):
        assert (res.out / name).is_file(), name


def assert_violation_shape(v):
    assert set(v) == {"run_id", "code", "message", "path"}, v
    assert isinstance(v["message"], str) and v["message"].strip()
    assert isinstance(v["path"], str)


# ---------- basic acceptance of the full invocation ----------

def test_full_invocation_succeeds(hc):
    hc.write("overrides/a.yaml", "training:\n  epochs: 2\n")
    hc.set_manifest("run_id,override_path\na,overrides/a.yaml\n")
    res = hc.run()
    assert_ok(res)
    assert res.spec_ids() == ["a"]
    spec = res.spec("a")
    assert spec["experiment_name"] == "exp"
    assert spec["training"]["epochs"] == 2
    assert spec["resources"]["profile"] == "gpu_small"
    assert res.violations() == []
    s = res.summary()
    assert s["total_runs"] == 1 and s["succeeded"] == 1 and s["failed"] == 0
    assert res.run_entry("a")["status"] == "ok"


def test_flag_order_independent(hc):
    hc.write("overrides/a.yaml", "training:\n  x: 1\n")
    hc.set_manifest("run_id,override_path\na,overrides/a.yaml\n")
    args = hc.args()
    pairs = [args[i:i + 2] for i in range(0, len(args), 2)]
    res = hc.run([x for p in reversed(pairs) for x in p])
    assert_ok(res)
    assert res.spec("a")["training"]["x"] == 1


# ---------- example 1: hardware default injection ----------

def test_example1_hardware_defaults_injected(hc):
    hc.write("overrides/big.yaml", "resources:\n  profile: gpu_xlarge\n")
    hc.set_manifest("run_id,override_path\nbig,overrides/big.yaml\n")
    res = hc.run()
    assert_ok(res)
    spec = res.spec("big")
    assert spec["resources"]["profile"] == "gpu_xlarge"
    assert spec["resources"]["world_size"] == 16
    assert spec["training"]["launcher"] == "torchrun"
    assert spec["training"]["optimizer"] == "adam"
    assert res.graded_warnings() == []
    assert res.violations() == []


def test_hardware_defaults_profile_from_base(hc):
    hc.write("base.yaml", BASE.replace("gpu_small", "gpu_xlarge"))
    hc.write("overrides/a.yaml", "{}\n")
    hc.set_manifest("run_id,override_path\na,overrides/a.yaml\n")
    res = hc.run()
    assert_ok(res)
    spec = res.spec("a")
    assert spec["resources"]["world_size"] == 16
    assert spec["training"]["launcher"] == "torchrun"


def test_hardware_defaults_override_shared_defaults(hc):
    hc.write("base.yaml", BASE.replace("gpu_small", "gpu_xlarge"))
    hc.write("overrides/defaults.yaml", "training:\n  launcher: mpirun\n  batch: 32\n")
    hc.write("overrides/a.yaml", "{}\n")
    hc.set_manifest("run_id,override_path\na,overrides/a.yaml\n")
    res = hc.run()
    assert_ok(res)
    t = res.spec("a")["training"]
    assert t["launcher"] == "torchrun"
    assert t["batch"] == 32


def test_run_override_beats_hardware_defaults(hc):
    hc.write("overrides/a.yaml",
             "resources:\n  profile: gpu_xlarge\n  world_size: 32\n"
             "training:\n  launcher: deepspeed\n")
    hc.set_manifest("run_id,override_path\na,overrides/a.yaml\n")
    res = hc.run()
    assert_ok(res)
    spec = res.spec("a")
    assert spec["resources"]["world_size"] == 32
    assert spec["training"]["launcher"] == "deepspeed"


def test_run_flags_and_global_flags_beat_hardware_defaults(hc):
    hc.write("overrides/a.yaml", "resources:\n  profile: gpu_xlarge\n")
    hc.write("flags/a.json", '{"training": {"launcher": "fromflags"}}')
    hc.write("global_flags.json", '{"resources": {"world_size": 24}}')
    hc.set_manifest("run_id,override_path,flags_path\na,overrides/a.yaml,flags/a.json\n")
    res = hc.run()
    assert_ok(res)
    spec = res.spec("a")
    assert spec["training"]["launcher"] == "fromflags"
    assert spec["resources"]["world_size"] == 24


def test_hardware_defaults_are_per_run(hc):
    hc.write("overrides/big.yaml", "resources:\n  profile: gpu_xlarge\n")
    hc.write("overrides/small.yaml", "training:\n  x: 1\n")
    hc.set_manifest("run_id,override_path\nbig,overrides/big.yaml\nsmall,overrides/small.yaml\n")
    res = hc.run()
    assert_ok(res)
    assert res.spec("big")["training"]["launcher"] == "torchrun"
    small = res.spec("small")
    assert "launcher" not in small["training"]
    assert "world_size" not in small["resources"]
    assert small["resources"]["profile"] == "gpu_small"


# ---------- profile resolution ----------

def test_unknown_profile_fails_run(hc):
    hc.write("overrides/good.yaml", "{}\n")
    hc.write("overrides/bad.yaml", "resources:\n  profile: tpu_v9\n")
    hc.set_manifest("run_id,override_path\ngood,overrides/good.yaml\nbad,overrides/bad.yaml\n")
    res = hc.run()
    assert_ok(res)
    assert res.spec_ids() == ["good"]
    assert res.run_entry("bad")["status"] == "error"
    assert res.run_entry("good")["status"] == "ok"
    s = res.summary()
    assert s["succeeded"] == 1 and s["failed"] == 1
    v = res.violations()
    assert len(v) == 1, v
    assert_violation_shape(v[0])
    assert v[0]["run_id"] == "bad"
    assert v[0]["code"] == "UNKNOWN_PROFILE"


def test_default_profile_fallback(hc):
    hc.write("base.yaml", "experiment_name: exp\ntraining:\n  optimizer: adam\nresources: {}\n")
    hc.write("hardware.yaml", "default_profile: gpu_xlarge\n" + HARDWARE)
    hc.write("overrides/a.yaml", "{}\n")
    hc.set_manifest("run_id,override_path\na,overrides/a.yaml\n")
    res = hc.run()
    assert_ok(res)
    spec = res.spec("a")
    assert spec["resources"]["world_size"] == 16
    assert spec["training"]["launcher"] == "torchrun"
    assert res.violations() == []


def test_no_profile_and_no_default_profile_is_unknown_profile(hc):
    hc.write("base.yaml", "experiment_name: exp\ntraining:\n  optimizer: adam\nresources: {}\n")
    hc.write("overrides/ok.yaml", "resources:\n  profile: gpu_small\n")
    hc.write("overrides/none.yaml", "{}\n")
    hc.set_manifest("run_id,override_path\nok,overrides/ok.yaml\nnone,overrides/none.yaml\n")
    res = hc.run()
    assert_ok(res)
    assert res.spec_ids() == ["ok"]
    v = res.violations()
    assert [(x["run_id"], x["code"]) for x in v] == [("none", "UNKNOWN_PROFILE")]
    assert res.run_entry("none")["status"] == "error"


def test_profile_from_env_interpolation(hc):
    hc.write("env.list", "HW=gpu_xlarge\n")
    hc.write("overrides/a.yaml", "resources:\n  profile: ${HW}\n")
    hc.set_manifest("run_id,override_path\na,overrides/a.yaml\n")
    res = hc.run()
    assert_ok(res)
    spec = res.spec("a")
    assert spec["resources"]["profile"] == "gpu_xlarge"
    assert spec["resources"]["world_size"] == 16
    assert spec["training"]["launcher"] == "torchrun"


def test_profile_from_env_unknown(hc):
    hc.write("env.list", "HW=nope\n")
    hc.write("overrides/ok.yaml", "{}\n")
    hc.write("overrides/a.yaml", "resources:\n  profile: ${HW}\n")
    hc.set_manifest("run_id,override_path\nok,overrides/ok.yaml\na,overrides/a.yaml\n")
    res = hc.run()
    assert_ok(res)
    assert res.spec_ids() == ["ok"]
    assert [(x["run_id"], x["code"]) for x in res.violations()] == [("a", "UNKNOWN_PROFILE")]


# ---------- hardware constraints ----------

def test_max_world_size_exceeded(hc):
    hc.write("overrides/ok.yaml", "resources:\n  world_size: 8\n")
    hc.write("overrides/big.yaml", "resources:\n  world_size: 9\n")
    hc.set_manifest("run_id,override_path\nok,overrides/ok.yaml\nbig,overrides/big.yaml\n")
    res = hc.run()
    assert_ok(res)
    assert res.spec_ids() == ["ok"]
    assert res.spec("ok")["resources"]["world_size"] == 8
    v = res.violations()
    assert len(v) == 1, v
    assert_violation_shape(v[0])
    assert v[0]["run_id"] == "big"
    assert v[0]["code"] == "HARDWARE_CONSTRAINT"
    assert res.run_entry("big")["status"] == "error"


def test_world_size_multiple_of_violated(hc):
    hc.write("overrides/ok.yaml", "resources:\n  profile: gpu_xlarge\n  world_size: 24\n")
    hc.write("overrides/bad.yaml", "resources:\n  profile: gpu_xlarge\n  world_size: 12\n")
    hc.set_manifest("run_id,override_path\nok,overrides/ok.yaml\nbad,overrides/bad.yaml\n")
    res = hc.run()
    assert_ok(res)
    assert res.spec_ids() == ["ok"]
    v = res.violations()
    assert [(x["run_id"], x["code"]) for x in v] == [("bad", "HARDWARE_CONSTRAINT")]
    assert_violation_shape(v[0])


def test_constraint_checked_after_final_merge(hc):
    # Hardware default (16) is valid, but global flags push it past the max.
    hc.write("overrides/a.yaml", "resources:\n  profile: gpu_xlarge\n")
    hc.write("overrides/b.yaml", "resources:\n  profile: gpu_small\n")
    hc.write("global_flags.json", '{"resources": {"world_size": 128}}')
    hc.set_manifest("run_id,override_path\na,overrides/a.yaml\nb,overrides/b.yaml\n")
    res = hc.run()
    assert res.returncode == 1, res.stderr
    assert res.error()["code"] == "RUN_FAILURE"
    assert res.spec_ids() == []
    v = res.violations()
    assert [(x["run_id"], x["code"]) for x in v] == [
        ("a", "HARDWARE_CONSTRAINT"), ("b", "HARDWARE_CONSTRAINT")]
    s = res.summary()
    assert s["succeeded"] == 0 and s["failed"] == 2


# ---------- schema validation ----------

def test_example2_schema_violation_two_errors(hc):
    hc.write("schema.json", STRICT_SCHEMA)
    hc.write("base.yaml", "experiment_name: exp\ntraining: {}\nresources:\n  profile: gpu_small\n")
    hc.write("overrides/alpha.yaml", "training:\n  optimizer: sgd\n  lr: 0.1\n")
    hc.write("overrides/beta.yaml", "training:\n  lr: fast\n")
    hc.set_manifest("run_id,override_path\nalpha,overrides/alpha.yaml\nbeta,overrides/beta.yaml\n")
    res = hc.run()
    assert_ok(res)
    assert res.spec_ids() == ["alpha"]
    assert not res.spec_path("beta").exists()
    assert res.run_entry("beta")["status"] == "error"
    assert res.run_entry("alpha")["status"] == "ok"
    s = res.summary()
    assert s["total_runs"] == 2 and s["succeeded"] == 1 and s["failed"] == 1
    v = res.violations()
    assert len(v) == 2, v
    for x in v:
        assert_violation_shape(x)
        assert x["run_id"] == "beta"
        assert x["code"] == "SCHEMA_ERROR"
    paths = sorted(x["path"] for x in v)
    assert "/training/lr" in paths
    other = [p for p in paths if p != "/training/lr"]
    assert len(other) == 1 and other[0] in ("/training", "/training/optimizer"), paths


def test_schema_type_error_pointer(hc):
    hc.write("schema.json", STRICT_SCHEMA)
    hc.write("overrides/ok.yaml", "{}\n")
    hc.write("overrides/bad.yaml", "experiment_name:\n  nested: true\n")
    hc.set_manifest("run_id,override_path\nok,overrides/ok.yaml\nbad,overrides/bad.yaml\n")
    res = hc.run()
    assert_ok(res)
    v = res.violations()
    assert [(x["run_id"], x["code"], x["path"]) for x in v] == [
        ("bad", "SCHEMA_ERROR", "/experiment_name")]


def test_schema_pointer_into_array(hc):
    hc.write("schema.json", json.dumps({
        "type": "object",
        "properties": {"tags": {"type": "array", "items": {"type": "string"}}},
    }))
    hc.write("overrides/ok.yaml", "tags: [a, b]\n")
    hc.write("overrides/bad.yaml", "tags: [a, 3]\n")
    hc.set_manifest("run_id,override_path\nok,overrides/ok.yaml\nbad,overrides/bad.yaml\n")
    res = hc.run()
    assert_ok(res)
    assert res.spec_ids() == ["ok"]
    v = res.violations()
    assert [(x["run_id"], x["code"], x["path"]) for x in v] == [("bad", "SCHEMA_ERROR", "/tags/1")]


def test_schema_validated_after_hardware_injection(hc):
    schema = json.loads(STRICT_SCHEMA)
    schema["properties"]["training"]["required"].append("launcher")
    hc.write("schema.json", json.dumps(schema))
    hc.write("overrides/big.yaml", "resources:\n  profile: gpu_xlarge\n")
    hc.write("overrides/small.yaml", "{}\n")
    hc.set_manifest("run_id,override_path\nbig,overrides/big.yaml\nsmall,overrides/small.yaml\n")
    res = hc.run()
    assert_ok(res)
    assert res.spec_ids() == ["big"]
    v = res.violations()
    assert [(x["run_id"], x["code"]) for x in v] == [("small", "SCHEMA_ERROR")]


def test_schema_validated_after_env_interpolation(hc):
    hc.write("schema.json", json.dumps({
        "type": "object",
        "properties": {"tracking": {"type": "object", "properties": {
            "env": {"type": "string", "enum": ["prod", "dev"]}}}},
    }))
    hc.write("env.list", "ENV=prod\n")
    hc.write("overrides/a.yaml", "tracking:\n  env: ${ENV}\n")
    hc.set_manifest("run_id,override_path\na,overrides/a.yaml\n")
    res = hc.run()
    assert_ok(res)
    assert res.spec("a")["tracking"]["env"] == "prod"
    assert res.violations() == []


def test_schema_additional_properties_false(hc):
    hc.write("schema.json", json.dumps({
        "type": "object",
        "properties": {"training": {"type": "object", "additionalProperties": False,
                                    "properties": {"lr": {}, "optimizer": {}}}},
    }))
    hc.write("overrides/ok.yaml", "{}\n")
    hc.write("overrides/bad.yaml", "training:\n  bogus: 1\n")
    hc.set_manifest("run_id,override_path\nok,overrides/ok.yaml\nbad,overrides/bad.yaml\n")
    res = hc.run()
    assert_ok(res)
    assert res.spec_ids() == ["ok"]
    v = res.violations()
    assert len(v) == 1 and v[0]["code"] == "SCHEMA_ERROR" and v[0]["run_id"] == "bad"
    assert v[0]["path"] in ("/training", "/training/bogus")


def test_all_runs_fail_schema_exit_1(hc):
    hc.write("schema.json", json.dumps({"type": "object", "required": ["must_have"]}))
    hc.write("overrides/a.yaml", "{}\n")
    hc.write("overrides/b.yaml", "{}\n")
    hc.set_manifest("run_id,override_path\na,overrides/a.yaml\nb,overrides/b.yaml\n")
    res = hc.run()
    assert res.returncode == 1
    assert res.error()["code"] == "RUN_FAILURE"
    assert res.spec_ids() == []
    v = res.violations()
    assert [(x["run_id"], x["code"]) for x in v] == [("a", "SCHEMA_ERROR"), ("b", "SCHEMA_ERROR")]
    assert all(x["message"].strip() for x in v)
    s = res.summary()
    assert s["succeeded"] == 0 and s["failed"] == 2
    assert [r["status"] for r in s["runs"]] == ["error", "error"]


def test_failed_schema_run_keeps_warning_counts(hc):
    hc.write("schema.json", json.dumps({
        "type": "object",
        "properties": {"training": {"type": "object",
                                    "properties": {"optimizer": {"type": "string"}}}},
    }))
    hc.write("overrides/ok.yaml", "{}\n")
    hc.write("overrides/bad.yaml", "training:\n  optimizer: sgd\n")
    hc.write("flags/bad.json", '{"training": {"optimizer": {"name": "adamw"}}}')
    hc.set_manifest("run_id,override_path,flags_path\n"
                    "ok,overrides/ok.yaml,\nbad,overrides/bad.yaml,flags/bad.json\n")
    res = hc.run()
    assert_ok(res)
    assert res.spec_ids() == ["ok"]
    entry = res.run_entry("bad")
    assert entry["status"] == "error"
    assert entry["conflicts"] == 1
    assert entry["warnings"] >= 1
    assert res.graded_warnings() == [
        "CONFLICT bad /training/optimizer overrides/bad.yaml -> flags/bad.json"]
    v = res.violations()
    assert [(x["run_id"], x["code"], x["path"]) for x in v] == [
        ("bad", "SCHEMA_ERROR", "/training/optimizer")]


def test_prior_validations_still_apply(hc):
    hc.write("overrides/ok.yaml", "{}\n")
    hc.write("overrides/bad.yaml", "resources:\n  world_size: 0\n")
    hc.set_manifest("run_id,override_path\nok,overrides/ok.yaml\nbad,overrides/bad.yaml\n")
    res = hc.run()
    assert_ok(res)
    assert res.spec_ids() == ["ok"]
    v = res.violations()
    assert len(v) == 1 and v[0]["run_id"] == "bad"
    assert res.run_entry("bad")["status"] == "error"


def test_violations_ordered_by_manifest_row(hc):
    hc.write("schema.json", STRICT_SCHEMA)
    hc.write("overrides/ok.yaml", "{}\n")
    hc.write("overrides/c.yaml", "resources:\n  profile: missing_one\n")
    hc.write("overrides/a.yaml", "training:\n  lr: bad\n")
    hc.set_manifest("run_id,override_path\nc,overrides/c.yaml\nok,overrides/ok.yaml\na,overrides/a.yaml\n")
    res = hc.run()
    assert_ok(res)
    v = res.violations()
    assert [(x["run_id"], x["code"]) for x in v] == [
        ("c", "UNKNOWN_PROFILE"), ("a", "SCHEMA_ERROR")]


# ---------- missing / invalid inputs ----------

@pytest.mark.parametrize("which", ["schema.json", "hardware.yaml"])
def test_missing_schema_or_hardware_file(hc, which):
    hc.write("overrides/a.yaml", "{}\n")
    hc.set_manifest("run_id,override_path\na,overrides/a.yaml\n")
    (hc.tmp / which).unlink()
    res = hc.run()
    assert res.returncode == 1
    assert res.error()["code"] in ("MISSING_FILE", "RUN_FAILURE")
    assert res.spec_ids() == []


@pytest.mark.parametrize("which,content", [
    ("schema.json", "{not json"),
    ("hardware.yaml", "a: [unclosed\n"),
])
def test_unparseable_schema_or_hardware(hc, which, content):
    hc.write(which, content)
    hc.write("overrides/a.yaml", "{}\n")
    hc.set_manifest("run_id,override_path\na,overrides/a.yaml\n")
    res = hc.run()
    assert res.returncode == 1
    res.error()
    assert res.spec_ids() == []


def test_deterministic_outputs(hc):
    hc.write("schema.json", STRICT_SCHEMA)
    hc.write("overrides/big.yaml", "resources:\n  profile: gpu_xlarge\n")
    hc.write("overrides/bad.yaml", "training:\n  lr: x\n  optimizer: 3\n")
    hc.write("overrides/unk.yaml", "resources:\n  profile: zzz\n")
    hc.set_manifest("run_id,override_path\nbig,overrides/big.yaml\n"
                    "bad,overrides/bad.yaml\nunk,overrides/unk.yaml\n")
    res1 = hc.run()
    assert_ok(res1)
    snap1 = {p.relative_to(hc.out).as_posix(): p.read_bytes()
             for p in sorted(hc.out.rglob("*")) if p.is_file()}
    res2 = hc.run()
    assert_ok(res2)
    snap2 = {p.relative_to(hc.out).as_posix(): p.read_bytes()
             for p in sorted(hc.out.rglob("*")) if p.is_file()}
    assert snap1 == snap2
    codes = sorted((x["run_id"], x["code"], x["path"]) for x in res1.violations())
    assert codes == [
        ("bad", "SCHEMA_ERROR", "/training/lr"),
        ("bad", "SCHEMA_ERROR", "/training/optimizer"),
        ("unk", "UNKNOWN_PROFILE", codes[2][2]),
    ]
