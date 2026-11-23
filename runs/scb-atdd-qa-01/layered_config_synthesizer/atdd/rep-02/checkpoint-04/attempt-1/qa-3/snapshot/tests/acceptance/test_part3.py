"""Acceptance tests for Part 3: run manifest fan-out, summary, warnings, violations."""
import json
from pathlib import Path

import pytest

from conftest import parse_error

BASE = """\
experiment_name: nightly-run
training:
  optimizer: adam
resources:
  profile: standard
  world_size: 4
"""

HEADER = "run_id,override_path,flags_path,notes\n"


class M:
    """Builds a Part 3 workspace inside a Case."""

    def __init__(self, case):
        self.case = case
        self.manifest = case.root / "runs_manifest.csv"
        self.global_flags = case.root / "global_flags.json"
        self.fragments = case.root / "fragments"
        self.fragments.mkdir(exist_ok=True)

    def setup(self, manifest, files=None, base=BASE, defaults="", global_flags="{}",
              env="", fragments=None, meta=None, manifest_path=None):
        c = self.case
        c.write("base.yaml", base)
        c.write("overrides/defaults.yaml", defaults)
        if global_flags is not None:
            self.global_flags.write_text(global_flags, encoding="utf-8")
        c.write("env.list", env)
        for name, text in (fragments or {}).items():
            c.write(f"fragments/{name}.yaml", text)
        if meta is not None:
            c.write("fragments/meta.yaml", meta)
        for rel, text in (files or {}).items():
            c.write(rel, text)
        if manifest_path is not None:
            self.manifest = c.root / manifest_path
        self.manifest.parent.mkdir(parents=True, exist_ok=True)
        self.manifest.write_text(manifest, encoding="utf-8")

    def args(self):
        c = self.case
        return [
            "--base", str(c.base),
            "--overrides", str(c.overrides),
            "--fragments", str(self.fragments),
            "--manifest", str(self.manifest),
            "--flags", str(self.global_flags),
            "--env", str(c.env),
            "--out", str(c.out),
        ]

    def run(self, args=None):
        return self.case.run(args if args is not None else self.args())

    # outputs
    def summary(self):
        return json.loads((self.case.out / "summary.json").read_text(encoding="utf-8"))

    def run_entry(self, run_id):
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

    def violations(self):
        text = (self.case.out / "violations.ndjson").read_text(encoding="utf-8")
        return [json.loads(l) for l in text.splitlines() if l.strip()]


@pytest.fixture
def m(case):
    return M(case)


def ok(proc):
    assert proc.returncode == 0, (proc.returncode, proc.stdout, proc.stderr)
    return proc


def fail(proc, code):
    assert proc.returncode == 1, (proc.returncode, proc.stdout, proc.stderr)
    err = parse_error(proc.stderr)
    assert err["code"] == code, err
    return err


def assert_outputs_exist(m):
    out = m.case.out
    for name in ("summary.json", "warnings.txt", "violations.ndjson"):
        assert (out / name).is_file(), name


# ---------------------------------------------------------------- spec examples


def test_example1_two_runs_one_conflict(m):
    m.setup(
        "run_id,override_path,flags_path,notes\n"
        "resnet_a,overrides/resnet_a.yaml,,baseline\n"
        "resnet_b,overrides/resnet_b.yaml,flags/resnet_b.json,\n",
        files={
            "overrides/resnet_a.yaml": "training:\n  batch_size: 32\n",
            "overrides/resnet_b.yaml": "training:\n  optimizer: sgd\n",
            "flags/resnet_b.json": '{"training": {"optimizer": {"name": "lamb"}}}',
        },
    )
    ok(m.run())
    assert_outputs_exist(m)
    assert m.summary() == {
        "total_runs": 2,
        "succeeded": 2,
        "failed": 0,
        "runs": [
            {"run_id": "resnet_a", "status": "ok", "warnings": 0, "conflicts": 0, "notes": "baseline"},
            {"run_id": "resnet_b", "status": "ok", "warnings": 1, "conflicts": 1, "notes": None},
        ],
    }
    assert m.warning_lines() == [
        "CONFLICT resnet_b /training/optimizer overrides/resnet_b.yaml -> flags/resnet_b.json"
    ]
    assert m.violations() == []
    assert m.spec("resnet_a")["training"] == {"batch_size": 32, "optimizer": "adam"}
    assert m.spec("resnet_b")["training"] == {"optimizer": {"name": "lamb"}}


def test_example2_missing_override_for_one_run(m):
    m.setup(
        "run_id,override_path\nalpha,overrides/alpha.yaml\nbeta,overrides/beta.yaml\n",
        files={"overrides/alpha.yaml": "training:\n  epochs: 3\n"},
    )
    ok(m.run())
    assert_outputs_exist(m)
    assert m.spec_path("alpha").is_file()
    assert not m.spec_path("beta").exists()
    s = m.summary()
    assert (s["total_runs"], s["succeeded"], s["failed"]) == (2, 1, 1)
    assert [(r["run_id"], r["status"]) for r in s["runs"]] == [("alpha", "ok"), ("beta", "error")]
    assert s["runs"][0]["notes"] is None and s["runs"][1]["notes"] is None
    v = m.violations()
    assert len(v) == 1
    assert v[0]["run_id"] == "beta"
    assert v[0]["code"] == "MISSING_FILE"
    assert v[0]["path"] == "overrides/beta.yaml"
    assert "overrides/beta.yaml" in v[0]["message"]
    assert set(v[0]) == {"run_id", "code", "message", "path"}


# ---------------------------------------------------------------- outputs format


def test_per_run_spec_is_canonical_json(m):
    m.setup(
        HEADER + "r1,overrides/r1.yaml,,\n",
        files={"overrides/r1.yaml": "training:\n  lr: 0.5\n  batch_size: 8\nzeta: é\n"},
    )
    ok(m.run())
    data = m.spec_path("r1").read_bytes()
    assert data == (
        '{"experiment_name":"nightly-run","resources":{"profile":"standard","world_size":4},'
        '"training":{"batch_size":8,"lr":0.5,"optimizer":"adam"},"zeta":"é"}\n'
    ).encode("utf-8")


def test_summary_runs_in_manifest_order_and_notes_echoed(m):
    m.setup(
        HEADER
        + "zeta,overrides/z.yaml,,last letter\n"
        + 'alpha,overrides/a.yaml,,"note, with comma"\n'
        + "mid,overrides/m.yaml,,\n",
        files={"overrides/z.yaml": "", "overrides/a.yaml": "", "overrides/m.yaml": ""},
    )
    ok(m.run())
    s = m.summary()
    assert s["total_runs"] == 3 and s["succeeded"] == 3 and s["failed"] == 0
    assert [r["run_id"] for r in s["runs"]] == ["zeta", "alpha", "mid"]
    assert [r["notes"] for r in s["runs"]] == ["last letter", "note, with comma", None]
    for r in s["runs"]:
        assert set(r) == {"run_id", "status", "warnings", "conflicts", "notes"}


def test_no_warnings_and_no_violations_files_still_exist(m):
    m.setup(HEADER + "r1,overrides/r1.yaml,,\n", files={"overrides/r1.yaml": ""})
    ok(m.run())
    assert_outputs_exist(m)
    assert m.warning_lines() == []
    assert m.violations() == []
    assert sorted(p.name for p in (m.case.out / "out").iterdir()) == ["r1.json"]


def test_manifest_comments_and_blank_lines_skipped(m):
    m.setup(
        HEADER
        + "# a comment line\n"
        + "\n"
        + "r1,overrides/r1.yaml,,\n"
        + "#r2,overrides/missing.yaml,,\n"
        + "\n"
        + "r3,overrides/r3.yaml,,\n",
        files={"overrides/r1.yaml": "", "overrides/r3.yaml": ""},
    )
    ok(m.run())
    s = m.summary()
    assert [r["run_id"] for r in s["runs"]] == ["r1", "r3"]
    assert s["total_runs"] == 2 and s["failed"] == 0


def test_optional_columns_may_be_absent(m):
    m.setup(
        "run_id,override_path\nr1,overrides/r1.yaml\n",
        files={"overrides/r1.yaml": "training:\n  epochs: 2\n"},
    )
    ok(m.run())
    assert m.spec("r1")["training"]["epochs"] == 2
    assert m.run_entry("r1")["notes"] is None


def test_columns_in_any_order(m):
    m.setup(
        "notes,flags_path,override_path,run_id\nhello,flags/r1.json,overrides/r1.yaml,r1\n",
        files={"overrides/r1.yaml": "training:\n  epochs: 2\n",
               "flags/r1.json": '{"training": {"epochs": 9}}'},
    )
    ok(m.run())
    assert m.spec("r1")["training"]["epochs"] == 9
    assert m.run_entry("r1")["notes"] == "hello"


def test_cli_flags_in_any_order(m):
    m.setup(HEADER + "r1,overrides/r1.yaml,,\n", files={"overrides/r1.yaml": "training:\n  epochs: 2\n"})
    a = m.args()
    pairs = [a[i:i + 2] for i in range(0, len(a), 2)]
    ok(m.run([x for pr in reversed(pairs) for x in pr]))
    assert m.spec("r1")["training"]["epochs"] == 2


# ---------------------------------------------------------------- path resolution


def test_paths_resolved_relative_to_manifest_directory(m):
    m.setup(
        HEADER + "r1,ov/r1.yaml,fl/r1.json,\n",
        files={
            "manifests/ov/r1.yaml": "training:\n  epochs: 4\n",
            "manifests/fl/r1.json": '{"training": {"lr": 0.1}}',
            # decoys relative to cwd (case root) which must NOT be used
            "ov/r1.yaml": "training:\n  epochs: 99\n",
            "fl/r1.json": '{"training": {"lr": 99}}',
        },
        manifest_path="manifests/runs_manifest.csv",
    )
    ok(m.run())
    assert m.spec("r1")["training"] == {"epochs": 4, "lr": 0.1, "optimizer": "adam"}


def test_absolute_paths_in_manifest(m):
    ov = m.case.root / "elsewhere" / "r1.yaml"
    fl = m.case.root / "elsewhere" / "r1.json"
    m.setup(
        HEADER + f"r1,{ov},{fl},\n",
        files={"elsewhere/r1.yaml": "training:\n  epochs: 5\n",
               "elsewhere/r1.json": '{"training": {"lr": 0.2}}'},
        manifest_path="m/runs_manifest.csv",
    )
    ok(m.run())
    assert m.spec("r1")["training"] == {"epochs": 5, "lr": 0.2, "optimizer": "adam"}


# ---------------------------------------------------------------- layering


def test_full_precedence_order(m):
    base = BASE + (
        'logging: "{{fragment:log}}"\n'
        "layers:\n  a: base\n  b: base\n  c: base\n  d: base\n  e: base\n  f: base\n"
    )
    m.setup(
        HEADER + "r1,overrides/r1.yaml,flags/r1.json,\n",
        base=base,
        fragments={"log": "level: INFO\n"},
        defaults="layers:\n  b: defaults\n  c: defaults\n  d: defaults\n  e: defaults\n",
        files={
            "overrides/r1.yaml": "layers:\n  c: run\n  d: run\n  e: run\n",
            "flags/r1.json": '{"layers": {"d": "runflags", "e": "runflags"}}',
        },
        global_flags='{"layers": {"e": "global-${STAGE}"}, "logging": {"level": "DEBUG"}}',
        env="STAGE=prod\n",
    )
    ok(m.run())
    spec = m.spec("r1")
    assert spec["layers"] == {"a": "base", "b": "defaults", "c": "run", "d": "runflags",
                              "e": "global-prod", "f": "base"}
    assert spec["logging"] == {"level": "DEBUG"}


def test_runs_are_isolated_from_each_other(m):
    m.setup(
        HEADER + "r1,overrides/r1.yaml,flags/r1.json,\nr2,overrides/r2.yaml,,\n",
        files={
            "overrides/r1.yaml": "training:\n  epochs: 1\nonly_r1: true\n",
            "flags/r1.json": '{"flag_r1": 1}',
            "overrides/r2.yaml": "training:\n  batch_size: 2\n",
        },
    )
    ok(m.run())
    r2 = m.spec("r2")
    assert "only_r1" not in r2 and "flag_r1" not in r2
    assert r2["training"] == {"batch_size": 2, "optimizer": "adam"}
    r1 = m.spec("r1")
    assert r1["only_r1"] is True and r1["flag_r1"] == 1
    assert r1["training"] == {"epochs": 1, "optimizer": "adam"}


def test_global_flags_file_absent_is_ok(m):
    m.setup(HEADER + "r1,overrides/r1.yaml,,\n", files={"overrides/r1.yaml": ""}, global_flags=None)
    ok(m.run())
    assert m.spec("r1")["experiment_name"] == "nightly-run"


def test_env_interpolation_in_run_override_and_fragment_in_run_override(m):
    m.setup(
        HEADER + "r1,overrides/r1.yaml,,\n",
        files={"overrides/r1.yaml": 'experiment_name: "exp-${STAGE}"\nlogging: "{{fragment:log}}"\n'},
        fragments={"log": "level: ${LEVEL}\n"},
        env="STAGE=canary\nLEVEL=WARN\n",
    )
    ok(m.run())
    spec = m.spec("r1")
    assert spec["experiment_name"] == "exp-canary"
    assert spec["logging"] == {"level": "WARN"}


# ---------------------------------------------------------------- warnings


def test_conflict_warning_from_global_flags_counts(m):
    m.setup(
        HEADER + "r1,overrides/r1.yaml,,\n",
        files={"overrides/r1.yaml": "training:\n  optimizer: sgd\n"},
        global_flags='{"training": {"optimizer": 5}}',
    )
    ok(m.run())
    lines = m.warning_lines()
    assert len(lines) == 1
    assert lines[0].startswith("CONFLICT r1 /training/optimizer ")
    assert " -> " in lines[0]
    e = m.run_entry("r1")
    assert (e["warnings"], e["conflicts"]) == (1, 1)


def test_warnings_ordered_by_manifest_row_then_pointer(m):
    m.setup(
        HEADER + "zz,overrides/zz.yaml,flags/zz.json,\naa,overrides/aa.yaml,,\n",
        base=BASE + "alpha: 1\nzulu: 1\n",
        files={
            # zulu conflict comes from the earlier layer, alpha from the later one
            "overrides/zz.yaml": "zulu: [1]\n",
            "flags/zz.json": '{"alpha": "x"}',
            "overrides/aa.yaml": "alpha: {k: 1}\n",
        },
    )
    ok(m.run())
    lines = m.warning_lines()
    assert len(lines) == 3, lines
    # Corrected in cp4 QA round 3: within a run, lines follow merge order
    # (override layer before flags layer), not JSON Pointer order.
    assert lines[0].startswith("CONFLICT zz /zulu ")
    assert lines[1].startswith("CONFLICT zz /alpha ")
    assert lines[2].startswith("CONFLICT aa /alpha ")
    assert m.run_entry("zz")["conflicts"] == 2
    assert m.run_entry("aa")["conflicts"] == 1


def test_fragment_deprecation_includes_run_id_once_per_run(m):
    m.setup(
        HEADER + "r1,overrides/r1.yaml,,\nr2,overrides/r2.yaml,,\n",
        base=BASE + 'logging: "{{fragment:old_log}}"\naudit: "{{fragment:old_log}}"\n',
        fragments={"old_log": "level: INFO\n"},
        meta='old_log:\n  deprecated_reason: "Use structured_logger"\n',
        files={"overrides/r1.yaml": "", "overrides/r2.yaml": ""},
    )
    ok(m.run())
    assert m.warning_lines() == [
        "FRAGMENT_DEPRECATED r1 old_log Use structured_logger",
        "FRAGMENT_DEPRECATED r2 old_log Use structured_logger",
    ]
    for rid in ("r1", "r2"):
        e = m.run_entry(rid)
        assert (e["warnings"], e["conflicts"]) == (1, 0)
        assert m.spec(rid)["logging"] == {"level": "INFO"}


def test_warning_counts_mix_conflicts_and_deprecations(m):
    m.setup(
        HEADER + "r1,overrides/r1.yaml,,\n",
        base=BASE + 'logging: "{{fragment:old_log}}"\n',
        fragments={"old_log": "level: INFO\n"},
        meta='old_log:\n  deprecated_reason: "gone"\n',
        files={"overrides/r1.yaml": "logging: plain\n"},
    )
    ok(m.run())
    lines = m.warning_lines()
    assert "FRAGMENT_DEPRECATED r1 old_log gone" in lines
    assert any(l.startswith("CONFLICT r1 /logging ") for l in lines)
    assert len(lines) == 2
    e = m.run_entry("r1")
    assert (e["warnings"], e["conflicts"]) == (2, 1)


# ---------------------------------------------------------------- per-run failures


def _two_runs_one_bad(m, bad_files, bad_flags="", extra=None, **kw):
    files = {"overrides/good.yaml": ""}
    files.update(bad_files)
    m.setup(HEADER + "good,overrides/good.yaml,,\n" + f"bad,overrides/bad.yaml,{bad_flags},\n",
            files=files, **kw)
    ok(m.run())
    assert_outputs_exist(m)
    assert m.spec_path("good").is_file()
    assert not m.spec_path("bad").exists()
    s = m.summary()
    assert (s["total_runs"], s["succeeded"], s["failed"]) == (2, 1, 1)
    assert m.run_entry("bad")["status"] == "error"
    assert m.run_entry("good")["status"] == "ok"
    v = [x for x in m.violations() if x["run_id"] == "bad"]
    assert len(v) >= 1
    for x in m.violations():
        assert set(x) == {"run_id", "code", "message", "path"}
        assert isinstance(x["message"], str)
    return v


def test_parse_error_in_run_override(m):
    v = _two_runs_one_bad(m, {"overrides/bad.yaml": "training: [unclosed\n"})
    assert v[0]["code"] == "PARSE_ERROR"


def test_validation_failure_in_one_run(m):
    v = _two_runs_one_bad(m, {"overrides/bad.yaml": "resources:\n  world_size: 0\n"})
    assert v[0]["code"] == "INVALID_VALUE"


def test_unknown_env_var_in_one_run(m):
    v = _two_runs_one_bad(m, {"overrides/bad.yaml": "experiment_name: ${NOPE}\n"})
    assert v[0]["code"] == "UNKNOWN_ENV_VAR"
    assert "NOPE" in v[0]["message"]


def test_fragment_cycle_in_one_run(m):
    v = _two_runs_one_bad(
        m, {"overrides/bad.yaml": 'loop: "{{fragment:a}}"\n'},
        fragments={"a": 'x: "{{fragment:b}}"\n', "b": 'y: "{{fragment:a}}"\n'},
    )
    assert v[0]["code"] == "FRAGMENT_CYCLE"


def test_missing_run_flags_file(m):
    v = _two_runs_one_bad(m, {"overrides/bad.yaml": ""}, bad_flags="flags/nope.json")
    assert v[0]["code"] == "MISSING_FILE"
    assert v[0]["path"] == "flags/nope.json"


def test_override_path_is_directory(m):
    m.case.write("overrides/bad.yaml/inner.txt", "x")
    v = _two_runs_one_bad(m, {})
    assert v[0]["code"] == "MISSING_FILE"


def test_failed_run_does_not_stop_later_runs(m):
    m.setup(
        HEADER + "r1,overrides/missing.yaml,,\nr2,overrides/r2.yaml,,\nr3,overrides/r3.yaml,,\n",
        files={"overrides/r2.yaml": "training:\n  epochs: 2\n", "overrides/r3.yaml": "x: [\n"},
    )
    ok(m.run())
    s = m.summary()
    assert [(r["run_id"], r["status"]) for r in s["runs"]] == [
        ("r1", "error"), ("r2", "ok"), ("r3", "error")]
    assert (s["succeeded"], s["failed"]) == (1, 2)
    assert [v["run_id"] for v in m.violations()] == ["r1", "r3"]
    assert sorted(p.name for p in (m.case.out / "out").iterdir()) == ["r2.json"]


# ---------------------------------------------------------------- exit 1 paths


def test_all_runs_fail_is_run_failure(m):
    m.setup(HEADER + "r1,overrides/missing1.yaml,,\nr2,overrides/r2.yaml,,\n",
            files={"overrides/r2.yaml": "resources:\n  world_size: -1\n"})
    fail(m.run(), "RUN_FAILURE")
    out_dir = m.case.out / "out"
    assert not out_dir.exists() or list(out_dir.iterdir()) == []


def test_duplicate_run_id_is_invalid_manifest(m):
    m.setup(HEADER + "r1,overrides/r1.yaml,,\nr1,overrides/r1.yaml,,\n",
            files={"overrides/r1.yaml": ""})
    fail(m.run(), "INVALID_MANIFEST")


def test_missing_required_column_is_invalid_manifest(m):
    m.setup("run_id,flags_path\nr1,\n", files={"overrides/r1.yaml": ""})
    fail(m.run(), "INVALID_MANIFEST")


def test_missing_run_id_column_is_invalid_manifest(m):
    m.setup("override_path\noverrides/r1.yaml\n", files={"overrides/r1.yaml": ""})
    fail(m.run(), "INVALID_MANIFEST")


@pytest.mark.parametrize("bad_id", ["has space", "dot.id", "slash/id", "ünï"])
def test_invalid_run_id_characters(m, bad_id):
    m.setup(HEADER + f'"{bad_id}",overrides/r1.yaml,,\n', files={"overrides/r1.yaml": ""})
    fail(m.run(), "INVALID_MANIFEST")


def test_empty_run_id_is_invalid_manifest(m):
    m.setup(HEADER + ",overrides/r1.yaml,,\nr2,overrides/r1.yaml,,\n",
            files={"overrides/r1.yaml": ""})
    fail(m.run(), "INVALID_MANIFEST")


def test_valid_run_id_charset_accepted(m):
    m.setup(HEADER + "Run-01_x,overrides/r1.yaml,,\n", files={"overrides/r1.yaml": ""})
    ok(m.run())
    assert m.spec_path("Run-01_x").is_file()


def test_runs_produce_deterministic_outputs(m, tmp_path):
    m.setup(
        HEADER + "r1,overrides/r1.yaml,flags/r1.json,n1\nr2,overrides/missing.yaml,,\n",
        files={"overrides/r1.yaml": "training:\n  optimizer: sgd\n",
               "flags/r1.json": '{"training": {"optimizer": 1}}'},
    )
    ok(m.run())
    out = m.case.out
    first = {p.relative_to(out).as_posix(): p.read_bytes() for p in sorted(out.rglob("*")) if p.is_file()}
    ok(m.run())
    second = {p.relative_to(out).as_posix(): p.read_bytes() for p in sorted(out.rglob("*")) if p.is_file()}
    assert first == second
