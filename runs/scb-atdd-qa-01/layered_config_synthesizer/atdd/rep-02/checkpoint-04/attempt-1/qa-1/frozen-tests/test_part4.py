"""Acceptance tests for Part 4: hardware profiles and JSON Schema validation."""
import json

import pytest

from conftest import parse_error

HEADER = "run_id,override_path,flags_path,notes\n"

BASE = """\
experiment_name: nightly-run
training:
  optimizer: adam
resources:
  profile: gpu_xlarge
"""

HARDWARE = """\
gpu_xlarge:
  accelerators:
    - type: a100
      count: 8
  max_world_size: 32
  defaults:
    resources:
      world_size: 16
    training:
      launcher: torchrun
  constraints:
    world_size_multiple_of: 4
small:
  accelerators:
    - type: t4
      count: 1
  max_world_size: 2
"""

SCHEMA = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "type": "object",
    "required": ["experiment_name", "training", "resources"],
    "properties": {
        "experiment_name": {"type": "string"},
        "training": {
            "type": "object",
            "required": ["optimizer"],
            "properties": {
                "batch_size": {"type": "integer"},
                "lr": {"type": "number"},
                "launcher": {"type": "string", "enum": ["torchrun", "mpirun"]},
            },
        },
        "resources": {
            "type": "object",
            "properties": {"world_size": {"type": "integer"}},
        },
    },
}


class W:
    """Builds a Part 4 workspace inside a Case."""

    def __init__(self, case):
        self.case = case
        self.root = case.root
        self.manifest = case.root / "runs_manifest.csv"
        self.global_flags = case.root / "global_flags.json"
        self.fragments = case.root / "fragments"
        self.fragments.mkdir(exist_ok=True)
        self.schema = case.root / "schema.json"
        self.hardware = case.root / "hardware.yaml"

    def setup(self, manifest, files=None, base=BASE, defaults="", global_flags="{}",
              env="", hardware=HARDWARE, schema=SCHEMA):
        c = self.case
        c.write("base.yaml", base)
        c.write("overrides/defaults.yaml", defaults)
        self.global_flags.write_text(global_flags, encoding="utf-8")
        c.write("env.list", env)
        if hardware is not None:
            self.hardware.write_text(hardware, encoding="utf-8")
        if schema is not None:
            self.schema.write_text(json.dumps(schema), encoding="utf-8")
        for rel, text in (files or {}).items():
            c.write(rel, text)
        self.manifest.write_text(manifest, encoding="utf-8")

    def args(self):
        c = self.case
        return [
            "--base", str(c.base),
            "--overrides", str(c.overrides),
            "--fragments", str(self.fragments),
            "--manifest", str(self.manifest),
            "--flags", str(self.global_flags),
            "--schema", str(self.schema),
            "--hardware", str(self.hardware),
            "--env", str(c.env),
            "--out", str(c.out),
        ]

    def run(self):
        return self.case.run(self.args())

    def summary(self):
        return json.loads((self.case.out / "summary.json").read_text(encoding="utf-8"))

    def entry(self, run_id):
        for r in self.summary()["runs"]:
            if r["run_id"] == run_id:
                return r
        raise AssertionError("run %s missing from summary" % run_id)

    def spec_path(self, run_id):
        return self.case.out / "out" / (run_id + ".json")

    def spec(self, run_id):
        return json.loads(self.spec_path(run_id).read_text(encoding="utf-8"))

    def warning_lines(self):
        text = (self.case.out / "warnings.txt").read_text(encoding="utf-8")
        return [l for l in text.splitlines() if l.strip()]

    def violations(self, run_id=Ellipsis):
        text = (self.case.out / "violations.ndjson").read_text(encoding="utf-8")
        vs = [json.loads(l) for l in text.splitlines() if l.strip()]
        if run_id is Ellipsis:
            return vs
        return [v for v in vs if v.get("run_id") == run_id]


@pytest.fixture
def w(case):
    return W(case)


def ok(proc):
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
    return proc


def fail(proc, code):
    assert proc.returncode == 1, (proc.returncode, proc.stdout, proc.stderr)
    err = parse_error(proc.stderr)
    assert err["code"] == code, err
    return err


def two_runs(w, bad_override, good_override="training:\n  batch_size: 8\n", **kw):
    files = dict(kw.pop("files", {}))
    files["overrides/alpha.yaml"] = good_override
    files["overrides/beta.yaml"] = bad_override
    w.setup(HEADER + "alpha,overrides/alpha.yaml,,\nbeta,overrides/beta.yaml,,\n",
            files=files, **kw)


def assert_run_failed(w, run_id, code):
    assert not w.spec_path(run_id).exists()
    e = w.entry(run_id)
    assert e["status"] == "error"
    vs = w.violations(run_id)
    assert vs, "expected violation for %s" % run_id
    assert all(v["code"] == code for v in vs), vs
    for v in vs:
        assert set(v) >= {"run_id", "code", "message", "path"}
        assert isinstance(v["message"], str) and v["message"]
    return vs


# ------------------------------------------------------------ hardware defaults


def test_example1_hardware_defaults_injected(w):
    w.setup(HEADER + "alpha,overrides/alpha.yaml,,\n",
            files={"overrides/alpha.yaml": "training:\n  batch_size: 8\n"})
    ok(w.run())
    spec = w.spec("alpha")
    assert spec["resources"]["world_size"] == 16
    assert spec["resources"]["profile"] == "gpu_xlarge"
    assert spec["training"]["launcher"] == "torchrun"
    assert spec["training"]["optimizer"] == "adam"
    assert spec["training"]["batch_size"] == 8
    assert w.warning_lines() == []
    assert w.violations() == []
    s = w.summary()
    assert s["total_runs"] == 1 and s["succeeded"] == 1 and s["failed"] == 0
    assert s["runs"][0] == {"run_id": "alpha", "status": "ok", "warnings": 0,
                            "conflicts": 0, "notes": None}


def test_hardware_defaults_override_shared_defaults(w):
    w.setup(HEADER + "alpha,overrides/alpha.yaml,,\n",
            defaults="resources:\n  world_size: 8\ntraining:\n  launcher: mpirun\n",
            files={"overrides/alpha.yaml": "training:\n  batch_size: 8\n"})
    ok(w.run())
    spec = w.spec("alpha")
    assert spec["resources"]["world_size"] == 16
    assert spec["training"]["launcher"] == "torchrun"


def test_hardware_defaults_override_base(w):
    base = BASE + "  world_size: 4\n"
    w.setup(HEADER + "alpha,overrides/alpha.yaml,,\n", base=base,
            files={"overrides/alpha.yaml": "training:\n  batch_size: 8\n"})
    ok(w.run())
    assert w.spec("alpha")["resources"]["world_size"] == 16


def test_run_override_beats_hardware_defaults(w):
    w.setup(HEADER + "alpha,overrides/alpha.yaml,,\n",
            files={"overrides/alpha.yaml":
                   "resources:\n  world_size: 8\ntraining:\n  launcher: mpirun\n"})
    ok(w.run())
    spec = w.spec("alpha")
    assert spec["resources"]["world_size"] == 8
    assert spec["training"]["launcher"] == "mpirun"


def test_run_flags_and_global_flags_beat_hardware_defaults(w):
    w.setup(HEADER + "alpha,overrides/alpha.yaml,flags/alpha.json,\n",
            global_flags='{"resources": {"world_size": 24}}',
            files={"overrides/alpha.yaml": "training:\n  batch_size: 8\n",
                   "flags/alpha.json": '{"training": {"launcher": "mpirun"}}'})
    ok(w.run())
    spec = w.spec("alpha")
    assert spec["resources"]["world_size"] == 24
    assert spec["training"]["launcher"] == "mpirun"


def test_profile_selected_by_run_override(w):
    w.setup(HEADER + "alpha,overrides/alpha.yaml,,\nbeta,overrides/beta.yaml,,\n",
            hardware=HARDWARE + "  defaults:\n    resources:\n      world_size: 2\n",
            files={"overrides/alpha.yaml": "training:\n  batch_size: 8\n",
                   "overrides/beta.yaml": "resources:\n  profile: small\n"})
    ok(w.run())
    assert w.spec("alpha")["resources"]["world_size"] == 16
    beta = w.spec("beta")
    assert beta["resources"]["profile"] == "small"
    assert beta["resources"]["world_size"] == 2
    assert "launcher" not in beta["training"]


def test_profile_resolved_after_env_interpolation(w):
    base = BASE.replace("profile: gpu_xlarge", 'profile: "${PROFILE}"')
    w.setup(HEADER + "alpha,overrides/alpha.yaml,,\n", base=base,
            env="PROFILE=gpu_xlarge\n",
            files={"overrides/alpha.yaml": "training:\n  batch_size: 8\n"})
    ok(w.run())
    spec = w.spec("alpha")
    assert spec["resources"]["profile"] == "gpu_xlarge"
    assert spec["resources"]["world_size"] == 16
    assert spec["training"]["launcher"] == "torchrun"


def test_default_profile_used_when_profile_absent(w):
    base = ("experiment_name: nightly-run\ntraining:\n  optimizer: adam\n"
            "resources:\n  accelerators:\n    - type: a100\n      count: 8\n")
    w.setup(HEADER + "alpha,overrides/alpha.yaml,,\n", base=base,
            hardware=HARDWARE + "default_profile: gpu_xlarge\n",
            files={"overrides/alpha.yaml": "training:\n  batch_size: 8\n"})
    ok(w.run())
    spec = w.spec("alpha")
    assert spec["resources"]["world_size"] == 16
    assert spec["training"]["launcher"] == "torchrun"


# ------------------------------------------------------------ UNKNOWN_PROFILE


def test_unknown_profile_is_run_failure(w):
    two_runs(w, "resources:\n  profile: tpu_mega\n")
    ok(w.run())
    assert w.spec_path("alpha").is_file()
    vs = assert_run_failed(w, "beta", "UNKNOWN_PROFILE")
    assert len(vs) == 1
    s = w.summary()
    assert s["total_runs"] == 2 and s["succeeded"] == 1 and s["failed"] == 1
    assert w.entry("alpha")["status"] == "ok"


def test_unknown_profile_via_env(w):
    two_runs(w, 'resources:\n  profile: "${BAD}"\n', env="BAD=nope\n")
    ok(w.run())
    assert_run_failed(w, "beta", "UNKNOWN_PROFILE")


def test_no_profile_and_no_default_profile_is_unknown_profile(w):
    base = ("experiment_name: nightly-run\ntraining:\n  optimizer: adam\n"
            "resources:\n  accelerators:\n    - type: a100\n      count: 8\n")
    w.setup(HEADER + "alpha,overrides/alpha.yaml,,\nbeta,overrides/beta.yaml,,\n",
            base=base,
            files={"overrides/alpha.yaml": "resources:\n  profile: gpu_xlarge\n",
                   "overrides/beta.yaml": "training:\n  batch_size: 8\n"})
    ok(w.run())
    assert w.spec("alpha")["resources"]["world_size"] == 16
    assert_run_failed(w, "beta", "UNKNOWN_PROFILE")


def test_all_runs_unknown_profile_is_run_failure_exit(w):
    w.setup(HEADER + "alpha,overrides/alpha.yaml,,\n",
            files={"overrides/alpha.yaml": "resources:\n  profile: ghost\n"})
    fail(w.run(), "RUN_FAILURE")
    assert_run_failed(w, "alpha", "UNKNOWN_PROFILE")
    s = w.summary()
    assert s["succeeded"] == 0 and s["failed"] == 1


# ------------------------------------------------------------ HARDWARE_CONSTRAINT


def test_max_world_size_exceeded(w):
    two_runs(w, "resources:\n  world_size: 64\n")
    ok(w.run())
    vs = assert_run_failed(w, "beta", "HARDWARE_CONSTRAINT")
    assert len(vs) >= 1
    assert w.spec("alpha")["resources"]["world_size"] == 16


def test_max_world_size_boundary_is_allowed(w):
    w.setup(HEADER + "alpha,overrides/alpha.yaml,,\n",
            files={"overrides/alpha.yaml": "resources:\n  world_size: 32\n"})
    ok(w.run())
    assert w.spec("alpha")["resources"]["world_size"] == 32
    assert w.violations() == []


def test_world_size_multiple_of_violated(w):
    two_runs(w, "resources:\n  world_size: 6\n")
    ok(w.run())
    assert_run_failed(w, "beta", "HARDWARE_CONSTRAINT")


def test_constraint_checked_after_global_flags(w):
    w.setup(HEADER + "alpha,overrides/alpha.yaml,,\nbeta,overrides/beta.yaml,,\n",
            global_flags='{"resources": {"world_size": 3}}',
            files={"overrides/alpha.yaml": "resources:\n  profile: small\n",
                   "overrides/beta.yaml": "training:\n  batch_size: 8\n"})
    proc = w.run()
    # alpha: small allows max 2 -> fails; beta: gpu_xlarge needs multiple of 4 -> fails
    fail(proc, "RUN_FAILURE")
    assert_run_failed(w, "alpha", "HARDWARE_CONSTRAINT")
    assert_run_failed(w, "beta", "HARDWARE_CONSTRAINT")


def test_run_override_can_fix_hardware_default(w):
    hw = HARDWARE.replace("world_size: 16", "world_size: 64")
    two_runs(w, "training:\n  batch_size: 4\n",
             good_override="resources:\n  world_size: 8\n", hardware=hw)
    ok(w.run())
    assert w.spec("alpha")["resources"]["world_size"] == 8
    assert_run_failed(w, "beta", "HARDWARE_CONSTRAINT")


# ------------------------------------------------------------ schema validation


def test_example2_schema_violation_two_errors(w):
    two_runs(w, 'training:\n  batch_size: "big"\n  lr: "fast"\n')
    ok(w.run())
    assert w.spec_path("alpha").is_file()
    vs = assert_run_failed(w, "beta", "SCHEMA_ERROR")
    assert len(vs) == 2
    assert sorted(v["path"] for v in vs) == ["/training/batch_size", "/training/lr"]
    assert w.entry("alpha")["status"] == "ok"
    s = w.summary()
    assert s["succeeded"] == 1 and s["failed"] == 1


def test_schema_missing_required_field(w):
    base = ("experiment_name: nightly-run\ntraining:\n  epochs: 3\n"
            "resources:\n  profile: gpu_xlarge\n")
    two_runs(w, "training:\n  batch_size: 8\n",
             good_override="training:\n  optimizer: sgd\n", base=base)
    ok(w.run())
    assert w.spec("alpha")["training"]["optimizer"] == "sgd"
    vs = assert_run_failed(w, "beta", "SCHEMA_ERROR")
    assert len(vs) == 1
    assert vs[0]["path"].startswith("/training")
    assert "optimizer" in vs[0]["message"]


def test_schema_error_violation_line_shape(w):
    two_runs(w, 'training:\n  batch_size: "big"\n')
    ok(w.run())
    vs = w.violations("beta")
    assert len(vs) == 1
    assert vs[0]["run_id"] == "beta"
    assert vs[0]["code"] == "SCHEMA_ERROR"
    assert vs[0]["path"] == "/training/batch_size"
    assert isinstance(vs[0]["message"], str) and vs[0]["message"]


def test_schema_validates_hardware_injected_values(w):
    hw = HARDWARE.replace("launcher: torchrun", "launcher: slurm")
    w.setup(HEADER + "alpha,overrides/alpha.yaml,,\nbeta,overrides/beta.yaml,,\n",
            hardware=hw,
            files={"overrides/alpha.yaml": "training:\n  launcher: mpirun\n",
                   "overrides/beta.yaml": "training:\n  batch_size: 8\n"})
    ok(w.run())
    assert w.spec("alpha")["training"]["launcher"] == "mpirun"
    vs = assert_run_failed(w, "beta", "SCHEMA_ERROR")
    assert [v["path"] for v in vs] == ["/training/launcher"]


def test_schema_validated_after_env_interpolation(w):
    two_runs(w, 'training:\n  launcher: "${BAD_LAUNCHER}"\n',
             good_override='training:\n  launcher: "${LAUNCHER}"\n',
             env="LAUNCHER=mpirun\nBAD_LAUNCHER=srun\n")
    ok(w.run())
    assert w.spec("alpha")["training"]["launcher"] == "mpirun"
    vs = assert_run_failed(w, "beta", "SCHEMA_ERROR")
    assert [v["path"] for v in vs] == ["/training/launcher"]


def test_schema_applies_to_global_flags(w):
    w.setup(HEADER + "alpha,overrides/alpha.yaml,,\n",
            global_flags='{"training": {"batch_size": 1.5}}',
            files={"overrides/alpha.yaml": "training:\n  batch_size: 8\n"})
    fail(w.run(), "RUN_FAILURE")
    vs = assert_run_failed(w, "alpha", "SCHEMA_ERROR")
    assert [v["path"] for v in vs] == ["/training/batch_size"]
    lines = (w.case.out / "violations.ndjson").read_text(encoding="utf-8").splitlines()
    last = json.loads(lines[-1])
    assert last["code"] == "RUN_FAILURE"


def test_failed_schema_run_keeps_warning_counts(w):
    w.setup(HEADER + "alpha,overrides/alpha.yaml,,\nbeta,overrides/beta.yaml,flags/beta.json,\n",
            files={"overrides/alpha.yaml": "training:\n  batch_size: 8\n",
                   "overrides/beta.yaml": 'training:\n  batch_size: "big"\n',
                   "flags/beta.json": '{"training": {"optimizer": {"name": "lamb"}}}'})
    ok(w.run())
    assert_run_failed(w, "beta", "SCHEMA_ERROR")
    e = w.entry("beta")
    assert e["warnings"] == 1
    assert e["conflicts"] == 1
    assert w.warning_lines() == [
        # optimizer's scalar value originates in base.yaml (beta.yaml sets only batch_size)
        "CONFLICT beta /training/optimizer base.yaml -> flags/beta.json"
    ]


def test_conflict_with_success_still_reported(w):
    w.setup(HEADER + "alpha,overrides/alpha.yaml,flags/alpha.json,\n",
            files={"overrides/alpha.yaml": "training:\n  optimizer: sgd\n",
                   "flags/alpha.json": '{"training": {"optimizer": {"name": "lamb"}}}'})
    ok(w.run())
    assert w.spec("alpha")["training"]["optimizer"] == {"name": "lamb"}
    assert w.warning_lines() == [
        "CONFLICT alpha /training/optimizer overrides/alpha.yaml -> flags/alpha.json"
    ]
    assert w.entry("alpha")["conflicts"] == 1


def test_prior_validations_still_apply(w):
    two_runs(w, "resources:\n  world_size: 0\n")
    ok(w.run())
    assert not w.spec_path("beta").exists()
    assert w.entry("beta")["status"] == "error"
    codes = [v["code"] for v in w.violations("beta")]
    assert codes, "expected a violation for beta"


def test_failures_listed_in_manifest_order(w):
    w.setup(HEADER + "a1,overrides/a1.yaml,,\na2,overrides/a2.yaml,,\n"
            "a3,overrides/a3.yaml,,\na4,overrides/a4.yaml,,\n",
            files={"overrides/a1.yaml": 'training:\n  batch_size: "x"\n',
                   "overrides/a2.yaml": "resources:\n  profile: ghost\n",
                   "overrides/a3.yaml": "resources:\n  world_size: 64\n",
                   "overrides/a4.yaml": "training:\n  batch_size: 8\n"})
    ok(w.run())
    vs = w.violations()
    assert [(v["run_id"], v["code"]) for v in vs] == [
        ("a1", "SCHEMA_ERROR"), ("a2", "UNKNOWN_PROFILE"), ("a3", "HARDWARE_CONSTRAINT"),
    ]
    s = w.summary()
    assert [r["status"] for r in s["runs"]] == ["error", "error", "error", "ok"]
    assert s["succeeded"] == 1 and s["failed"] == 3
    assert sorted(p.name for p in (w.case.out / "out").iterdir()) == ["a4.json"]


# ------------------------------------------------------------ missing inputs


@pytest.mark.parametrize("which", ["schema", "hardware"])
def test_missing_schema_or_hardware_file_is_deterministic_error(w, which):
    kw = {which: None}
    w.setup(HEADER + "alpha,overrides/alpha.yaml,,\n",
            files={"overrides/alpha.yaml": "training:\n  batch_size: 8\n"}, **kw)
    p1 = w.run()
    assert p1.returncode == 1, (p1.stdout, p1.stderr)
    e1 = parse_error(p1.stderr)
    assert e1["code"] == "MISSING_FILE", e1
    assert not w.spec_path("alpha").exists()
    p2 = w.run()
    assert p2.returncode == 1
    assert parse_error(p2.stderr) == e1


def test_outputs_deterministic_across_runs(w):
    w.setup(HEADER + "alpha,overrides/alpha.yaml,,\nbeta,overrides/beta.yaml,,\n",
            files={"overrides/alpha.yaml": "training:\n  batch_size: 8\n",
                   "overrides/beta.yaml": 'training:\n  batch_size: "big"\n  lr: "x"\n'})
    ok(w.run())
    out = w.case.out
    names = ["summary.json", "warnings.txt", "violations.ndjson", "out/alpha.json"]
    first = {n: (out / n).read_bytes() for n in names}
    ok(w.run())
    assert {n: (out / n).read_bytes() for n in names} == first
