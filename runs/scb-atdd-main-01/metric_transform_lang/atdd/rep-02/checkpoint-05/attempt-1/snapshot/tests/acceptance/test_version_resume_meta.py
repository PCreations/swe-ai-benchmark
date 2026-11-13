"""Acceptance tests for checkpoint 5: DSL versioning, resumable state, metadata."""
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import MTL, TIMEOUT, assert_error

HDR = "timestamp,location,item,price,quantity,unit,category"

SCHEMA = """
schema BaseSale {
  timestamp: timestamp
  location: string
  item: string
  price: float
  quantity: float
  unit: string
  category: string
}
"""

A_ROWS = [
    "2025-09-14T08:05:00Z,Paris,apple,1.5,2,kg,fruit",
    "2025-09-14T08:30:00Z,Paris,banana,0.5,6,kg,fruit",
    "2025-09-14T08:45:00Z,Lyon,carrot,2.0,1,kg,vegetable",
]
B_ROWS = [
    "2025-09-14T09:10:00Z,Lyon,apple,1.0,4,kg,fruit",
    "2025-09-14T09:50:00Z,Paris,milk,3.0,3,l,dairy",
]

BODY = """
  window(1h)
  group_by(['location'])
  aggregate sum(price) as s,
            count(*) as n
"""

FIXED_MTIME = 1726358452  # seconds; makes mtime_size fingerprints deterministic

UUID4 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
ISOZ = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")


def csv_text(rows):
    return HDR + "\n" + "\n".join(rows) + "\n"


def write(path, text, mtime=FIXED_MTIME):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.utime(path, (mtime, mtime))
    return path


def dsl(body=BODY, version="1.5", name="Kpis", sources=None):
    src = ""
    if sources:
        src = "  sources {\n    " + sources + "\n  }\n"
    head = f"mtl_version {version}\n" if version is not None else ""
    return f"{head}{SCHEMA}\npipeline {name} using BaseSale {{\n{src}{body}\n}}\n"


class Res:
    def __init__(self, proc):
        self.returncode = proc.returncode
        self.stdout = proc.stdout
        self.stderr = proc.stderr


def mtl(tmp_path, args):
    cmd = [sys.executable, str(MTL)] + [str(a) for a in args]
    proc = subprocess.run(cmd, input="", capture_output=True, text=True,
                          timeout=TIMEOUT, cwd=str(tmp_path))
    return Res(proc)


def ok(res):
    assert res.returncode == 0, (res.returncode, res.stdout, res.stderr)
    return res


class Env:
    """A project dir with data/a.csv, data/b.csv, a DSL and an ingest config."""

    def __init__(self, tmp_path, dsl_text=None, config=None):
        self.tmp = tmp_path
        self.a = write(tmp_path / "data" / "a.csv", csv_text(A_ROWS))
        self.b = write(tmp_path / "data" / "b.csv", csv_text(B_ROWS))
        self.dsl_path = tmp_path / "kpis.mtl"
        self.dsl_path.write_text(dsl_text if dsl_text is not None else dsl(),
                                 encoding="utf-8")
        if config is None:
            config = {"sources": [{"name": "web",
                                   "inputs": [str(tmp_path / "data" / "*.csv")],
                                   "format": "auto", "schema": "BaseSale",
                                   "precedence": 10}]}
        self.cfg_path = tmp_path / "ingest.json"
        self.cfg_path.write_text(json.dumps(config), encoding="utf-8")
        self.out = tmp_path / "out.json"
        self.meta = tmp_path / "out.meta.json"
        self.state_dir = tmp_path / ".mtl_state"

    def state_file(self, name="Kpis"):
        return self.state_dir / f"{name}.state.json"

    def run(self, *extra, resume=False, meta=True, state=True, out=None):
        args = ["--dsl", self.dsl_path, "--ingest-config", self.cfg_path,
                "--out", out or self.out]
        if meta:
            args += ["--meta-out", self.meta]
        if state:
            args += ["--state-dir", self.state_dir]
        if resume:
            args.append("--resume")
        args += list(extra)
        return mtl(self.tmp, args)

    def out_json(self):
        return json.loads(self.out.read_text(encoding="utf-8"))

    def meta_json(self):
        return json.loads(self.meta.read_text(encoding="utf-8"))

    def state_json(self, name="Kpis"):
        return json.loads(self.state_file(name).read_text(encoding="utf-8"))


def sha256_file(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def same_path(a, b):
    return os.path.realpath(a) == os.path.realpath(b)


EXPECTED_OUT = [
    {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
     "location": "Lyon", "n": 1, "s": 2.0},
    {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
     "location": "Paris", "n": 2, "s": 2.0},
    {"window_start": "2025-09-14T09:00:00Z", "window_end": "2025-09-14T10:00:00Z",
     "location": "Lyon", "n": 1, "s": 1.0},
    {"window_start": "2025-09-14T09:00:00Z", "window_end": "2025-09-14T10:00:00Z",
     "location": "Paris", "n": 1, "s": 3.0},
]


def strip_run(meta):
    m = dict(meta)
    m.pop("run", None)
    return m


# ===================================================================== version gating

def simple_run(tmp_path, text, extra=()):
    d = tmp_path / "events.csv"
    write(d, csv_text(A_ROWS + B_ROWS))
    p = tmp_path / "p.mtl"
    p.write_text(text, encoding="utf-8")
    return mtl(tmp_path, ["--dsl", p, "--input", d] + list(extra))


def test_version_header_1_5_accepted(tmp_path):
    res = ok(simple_run(tmp_path, dsl("  aggregate count(*) as n\n")))
    assert json.loads(res.stdout) == {"n": 5}


def test_version_header_after_comments_and_blank_lines(tmp_path):
    text = "# leading comment\n\n# another\nmtl_version 1.5\n" + \
        dsl("  aggregate count(*) as n\n", version=None)
    res = ok(simple_run(tmp_path, text))
    assert json.loads(res.stdout) == {"n": 5}


def test_version_header_part1_dsl_with_1_0(tmp_path):
    text = "mtl_version 1.0\nfilter(location == 'Paris')\naggregate count(*) as n\n"
    res = ok(simple_run(tmp_path, text))
    assert json.loads(res.stdout) == {"n": 3}


def test_missing_version_header_is_error(tmp_path):
    res = simple_run(tmp_path, dsl("  aggregate count(*) as n\n", version=None))
    # The spec lists this both under exit 1 and exit 6; accept either.
    assert res.returncode in (1, 6), (res.returncode, res.stderr)
    lines = [l for l in res.stderr.splitlines() if l.strip()]
    assert len(lines) == 1 and lines[0].startswith("ERROR:")
    assert res.stdout.strip() == ""


def test_version_header_not_first_statement_is_error(tmp_path):
    text = "filter(location == 'Paris')\nmtl_version 1.5\naggregate count(*) as n\n"
    res = simple_run(tmp_path, text)
    assert res.returncode in (1, 6), (res.returncode, res.stderr)
    lines = [l for l in res.stderr.splitlines() if l.strip()]
    assert len(lines) == 1 and lines[0].startswith("ERROR:")


@pytest.mark.parametrize("header", ["mtl_version abc", "mtl_version 1", "mtl_version 1.x",
                                    "mtl_version -1.5"])
def test_invalid_version_header_is_error(tmp_path, header):
    text = header + "\n" + dsl("  aggregate count(*) as n\n", version=None)
    res = simple_run(tmp_path, text)
    assert res.returncode in (1, 6), (res.returncode, res.stderr)
    lines = [l for l in res.stderr.splitlines() if l.strip()]
    assert len(lines) == 1 and lines[0].startswith("ERROR:")


@pytest.mark.parametrize("version", ["2.0", "3.5", "10.0"])
def test_unsupported_major_version_exit_6(tmp_path, version):
    res = simple_run(tmp_path, dsl("  aggregate count(*) as n\n", version=version))
    assert_error(res, 6, "artifact_error")
    assert res.stdout.strip() == ""


def test_higher_minor_with_known_constructs_allowed(tmp_path):
    res = ok(simple_run(tmp_path, dsl("  aggregate count(*) as n\n", version="1.9")))
    assert json.loads(res.stdout) == {"n": 5}


def test_schema_pipeline_requires_1_2(tmp_path):
    res = simple_run(tmp_path, dsl("  aggregate count(*) as n\n", version="1.0"))
    assert_error(res, 1, "bad_dsl")


def test_params_require_1_2(tmp_path):
    text = ("mtl_version 1.1\n" + SCHEMA +
            "pipeline P using BaseSale {\n  params {\n    pmin: float = 1.0\n  }\n"
            "  filter(price >= param(\"pmin\"))\n  aggregate count(*) as n\n}\n")
    res = simple_run(tmp_path, text)
    assert_error(res, 1, "bad_dsl")


def test_count_col_requires_1_3(tmp_path):
    res = simple_run(tmp_path, dsl("  aggregate count(price) as n\n", version="1.2"))
    assert_error(res, 1, "bad_dsl")


def test_count_col_ok_with_1_3(tmp_path):
    res = ok(simple_run(tmp_path, dsl("  aggregate count(price) as n\n", version="1.3")))
    assert json.loads(res.stdout) == {"n": 5}


JOIN_BODY = """
  join W with P
    on (W.item == P.item & W.location == P.location)
    type inner
    project {
      W.timestamp as timestamp,
      W.location as location,
      W.item as item,
      P.quantity as pos_qty
    }
  aggregate count(*) as n
"""


def join_env(tmp_path, version):
    w = write(tmp_path / "data" / "web" / "w.csv", csv_text(A_ROWS))
    p = write(tmp_path / "data" / "pos" / "p.csv", csv_text(A_ROWS[:1]))
    cfg = {"sources": [
        {"name": "web", "inputs": [str(w)], "format": "auto", "schema": "BaseSale",
         "precedence": 10},
        {"name": "pos", "inputs": [str(p)], "format": "auto", "schema": "BaseSale",
         "precedence": 20}]}
    cfg_path = tmp_path / "ingest.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    dp = tmp_path / "j.mtl"
    dp.write_text(dsl(JOIN_BODY, version=version, sources="web as W,\n    pos as P"),
                  encoding="utf-8")
    return mtl(tmp_path, ["--dsl", dp, "--ingest-config", cfg_path])


def test_join_requires_1_4(tmp_path):
    res = join_env(tmp_path, "1.3")
    assert_error(res, 1, "bad_dsl")


def test_join_ok_with_1_4(tmp_path):
    res = ok(join_env(tmp_path, "1.4"))
    assert json.loads(res.stdout) == {"n": 1}


def test_join_ok_with_1_5(tmp_path):
    res = ok(join_env(tmp_path, "1.5"))
    assert json.loads(res.stdout) == {"n": 1}


# ===================================================================== CLI / resume errors

def test_resume_without_state_dir_exit_6(tmp_path):
    env = Env(tmp_path)
    res = env.run("--resume", state=False)
    assert_error(res, 6, "artifact_error")
    assert not env.out.exists()


def test_resume_with_missing_state_file_exit_6(tmp_path):
    env = Env(tmp_path)
    res = env.run(resume=True)
    assert_error(res, 6, "artifact_error")


def test_resume_with_malformed_state_exit_6(tmp_path):
    env = Env(tmp_path)
    env.state_dir.mkdir()
    env.state_file().write_text("{not json", encoding="utf-8")
    res = env.run(resume=True)
    assert_error(res, 6, "artifact_error")


def test_resume_after_dsl_change_exit_6(tmp_path):
    env = Env(tmp_path)
    ok(env.run())
    before = env.state_file().read_bytes()
    env.dsl_path.write_text(dsl(BODY + "  # changed\n"), encoding="utf-8")
    res = env.run(resume=True)
    assert_error(res, 6, "artifact_error")
    assert env.state_file().read_bytes() == before


def test_resume_after_ingest_config_change_exit_6(tmp_path):
    env = Env(tmp_path)
    ok(env.run())
    cfg = json.loads(env.cfg_path.read_text(encoding="utf-8"))
    cfg["sources"][0]["precedence"] = 11
    env.cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    res = env.run(resume=True)
    assert_error(res, 6, "artifact_error")


def test_state_dir_created_if_missing(tmp_path):
    env = Env(tmp_path)
    env.state_dir = tmp_path / "deep" / "nested" / "state"
    ok(env.run())
    assert env.state_file().is_file()


@pytest.mark.parametrize("gran", ["file", "rowgroup", "line"])
def test_checkpoint_granularity_values_accepted(tmp_path, gran):
    env = Env(tmp_path)
    ok(env.run("--checkpoint-granularity", gran))
    assert env.out_json() == EXPECTED_OUT


def test_no_state_dir_no_meta_plain_run(tmp_path):
    env = Env(tmp_path)
    ok(env.run(meta=False, state=False))
    assert env.out_json() == EXPECTED_OUT
    assert not env.meta.exists()
    assert not env.state_dir.exists()


# ===================================================================== state file

def test_fresh_run_writes_state(tmp_path):
    env = Env(tmp_path)
    ok(env.run())
    assert env.out_json() == EXPECTED_OUT
    st = env.state_json()
    assert st["pipeline"] == "Kpis"
    assert st["dsl_version"] == "1.5"
    assert st["dsl_sha256"] == sha256_file(env.dsl_path)
    assert st["ingest_config_sha256"] == sha256_file(env.cfg_path)
    assert ISOZ.match(st["created_at"])
    lr = st["last_run"]
    assert UUID4.match(lr["run_id"])
    assert ISOZ.match(lr["completed_at"])
    files = lr["files"]
    assert len(files) == 2
    assert [f["path"] for f in files] == sorted(f["path"] for f in files)
    assert same_path(files[0]["path"], env.a)
    assert same_path(files[1]["path"], env.b)
    for f, p in zip(files, (env.a, env.b)):
        assert f["source"] == "web"
        assert f["status"] == "done"
        fp = f["fingerprint"]
        assert fp["scheme"] == "mtime_size"
        assert fp["mtime_epoch_ms"] == FIXED_MTIME * 1000
        assert fp["size_bytes"] == p.stat().st_size
        assert isinstance(fp["size_bytes"], int)


def test_state_watermark_if_present(tmp_path):
    env = Env(tmp_path)
    ok(env.run())
    wm = env.state_json()["last_run"].get("watermarks")
    if wm is not None and "web" in wm:
        assert wm["web"]["max_timestamp_utc"] == "2025-09-14T09:50:00Z"


def test_state_with_input_flag_has_null_ingest_sha(tmp_path):
    env = Env(tmp_path)
    args = ["--dsl", env.dsl_path, "--input", env.a, "--input", env.b,
            "--out", env.out, "--state-dir", env.state_dir]
    ok(mtl(tmp_path, args))
    st = env.state_json()
    assert st["ingest_config_sha256"] is None
    assert st["dsl_sha256"] == sha256_file(env.dsl_path)
    assert len(st["last_run"]["files"]) == 2
    ok(mtl(tmp_path, args + ["--resume"]))
    assert env.out_json() == EXPECTED_OUT


def test_state_file_named_after_pipeline(tmp_path):
    env = Env(tmp_path, dsl_text=dsl(name="DailyKpis"))
    ok(env.run())
    assert env.state_file("DailyKpis").is_file()
    assert env.state_json("DailyKpis")["pipeline"] == "DailyKpis"


def test_xxhash64_fingerprint_scheme(tmp_path):
    env = Env(tmp_path)
    ok(env.run("--fingerprint", "xxhash64"))
    files = env.state_json()["last_run"]["files"]
    assert all(f["fingerprint"]["scheme"] == "xxhash64" for f in files)
    first = env.out.read_bytes()
    ok(env.run("--fingerprint", "xxhash64", resume=True))
    assert env.out.read_bytes() == first


def test_xxhash64_detects_same_size_content_change(tmp_path):
    env = Env(tmp_path)
    ok(env.run("--fingerprint", "xxhash64"))
    # Same size, same mtime, different content (price 3.0 -> 4.0).
    write(env.b, csv_text([B_ROWS[0], B_ROWS[1].replace(",3.0,", ",4.0,")]))
    ok(env.run("--fingerprint", "xxhash64", resume=True))
    out = env.out_json()
    assert out[3]["s"] == pytest.approx(4.0)


def test_failed_run_keeps_previous_state(tmp_path):
    env = Env(tmp_path)
    ok(env.run())
    before = env.state_file().read_bytes()
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"sources": [{"name": "web",
                                            "inputs": [str(tmp_path / "nope.csv")],
                                            "format": "auto", "schema": "BaseSale",
                                            "precedence": 10}]}), encoding="utf-8")
    res = mtl(tmp_path, ["--dsl", env.dsl_path, "--ingest-config", bad, "--out",
                         tmp_path / "o2.json", "--state-dir", env.state_dir])
    assert res.returncode != 0
    assert env.state_file().read_bytes() == before
    leftovers = [p.name for p in env.state_dir.iterdir()]
    assert leftovers == ["Kpis.state.json"]


def test_fresh_run_replaces_state(tmp_path):
    env = Env(tmp_path)
    ok(env.run())
    new_dsl = dsl("  aggregate count(*) as n\n")
    env.dsl_path.write_text(new_dsl, encoding="utf-8")
    ok(env.run())  # no --resume: start fresh, replace state
    assert env.out_json() == {"n": 5}
    assert env.state_json()["dsl_sha256"] == sha256_file(env.dsl_path)
    ok(env.run(resume=True))
    assert env.out_json() == {"n": 5}


# ===================================================================== resume semantics

def test_resume_no_changes_byte_identical_output(tmp_path):
    env = Env(tmp_path)
    ok(env.run())
    first = env.out.read_bytes()
    ok(env.run(resume=True))
    assert env.out.read_bytes() == first
    ok(env.run(resume=True))
    assert env.out.read_bytes() == first
    assert env.out_json() == EXPECTED_OUT


def test_resume_no_changes_state_files_stable(tmp_path):
    env = Env(tmp_path)
    ok(env.run())
    files1 = env.state_json()["last_run"]["files"]
    ok(env.run(resume=True))
    st = env.state_json()
    assert st["last_run"]["files"] == files1
    assert st["dsl_sha256"] == sha256_file(env.dsl_path)


def test_resume_stdout_output_identical(tmp_path):
    env = Env(tmp_path)
    r1 = ok(env.run(out="-"))
    r2 = ok(env.run(out="-", resume=True))
    assert r1.stdout == r2.stdout
    assert json.loads(r2.stdout) == EXPECTED_OUT


def test_resume_reprocesses_modified_file(tmp_path):
    env = Env(tmp_path)
    ok(env.run())
    old_b_fp = env.state_json()["last_run"]["files"][1]["fingerprint"]
    extra = "2025-09-14T09:55:00Z,Paris,bread,2.5,1,unit,bakery"
    write(env.b, csv_text(B_ROWS + [extra]), mtime=FIXED_MTIME + 100)
    ok(env.run(resume=True))
    out = env.out_json()
    # unchanged a.csv rows still counted exactly once, b.csv recounted
    assert [(o["location"], o["n"]) for o in out] == [
        ("Lyon", 1), ("Paris", 2), ("Lyon", 1), ("Paris", 2)]
    assert out[3]["s"] == pytest.approx(5.5)
    files = env.state_json()["last_run"]["files"]
    assert len(files) == 2
    assert same_path(files[1]["path"], env.b)
    assert files[1]["fingerprint"] != old_b_fp
    assert files[1]["fingerprint"]["size_bytes"] == env.b.stat().st_size
    assert files[1]["fingerprint"]["mtime_epoch_ms"] == (FIXED_MTIME + 100) * 1000
    assert files[1]["status"] == "done"


def test_resume_modified_file_rows_replaced_not_duplicated(tmp_path):
    env = Env(tmp_path)
    ok(env.run())
    # rewrite b.csv with a single different row (rows of the old version must vanish)
    write(env.b, csv_text(["2025-09-14T09:20:00Z,Lyon,pear,7.0,1,kg,fruit"]),
          mtime=FIXED_MTIME + 5)
    ok(env.run(resume=True))
    assert env.out_json() == EXPECTED_OUT[:2] + [
        {"window_start": "2025-09-14T09:00:00Z", "window_end": "2025-09-14T10:00:00Z",
         "location": "Lyon", "n": 1, "s": 7.0}]


def test_resume_processes_new_file(tmp_path):
    env = Env(tmp_path)
    ok(env.run())
    c = write(tmp_path / "data" / "c.csv",
              csv_text(["2025-09-14T10:15:00Z,Nice,fig,4.0,1,kg,fruit"]))
    ok(env.run(resume=True))
    out = env.out_json()
    assert out == EXPECTED_OUT + [
        {"window_start": "2025-09-14T10:00:00Z", "window_end": "2025-09-14T11:00:00Z",
         "location": "Nice", "n": 1, "s": 4.0}]
    files = env.state_json()["last_run"]["files"]
    assert len(files) == 3
    assert [f["path"] for f in files] == sorted(f["path"] for f in files)
    assert same_path(files[2]["path"], c)
    assert all(f["status"] == "done" for f in files)


def test_resume_result_equals_fresh_result(tmp_path):
    env = Env(tmp_path)
    ok(env.run())
    write(tmp_path / "data" / "c.csv",
          csv_text(["2025-09-14T08:15:00Z,Paris,fig,4.0,1,kg,fruit"]))
    ok(env.run(resume=True))
    resumed = env.out.read_bytes()
    fresh_out = tmp_path / "fresh.json"
    ok(env.run(out=fresh_out, state=False, meta=False))
    assert fresh_out.read_bytes() == resumed


def test_resume_gz_file(tmp_path):
    import gzip
    env = Env(tmp_path)
    gz = tmp_path / "data" / "d.csv.gz"
    gz.write_bytes(gzip.compress(csv_text(["2025-09-14T10:15:00Z,Nice,fig,4.0,1,kg,fruit"])
                                 .encode(), mtime=0))
    os.utime(gz, (FIXED_MTIME, FIXED_MTIME))
    cfg = json.loads(env.cfg_path.read_text(encoding="utf-8"))
    cfg["sources"][0]["inputs"].append(str(gz))
    env.cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    ok(env.run("--fingerprint", "xxhash64"))
    first = env.out.read_bytes()
    assert len(env.out_json()) == 5
    ok(env.run("--fingerprint", "xxhash64", resume=True))
    assert env.out.read_bytes() == first


# ===================================================================== metadata

TOP_KEYS = ["run", "versions", "inputs", "pipeline", "udfs", "quality", "output"]


def test_meta_top_level_and_run_section(tmp_path):
    env = Env(tmp_path)
    ok(env.run())
    raw = env.meta.read_text(encoding="utf-8")
    meta = json.loads(raw)
    assert list(meta.keys()) == TOP_KEYS
    run = meta["run"]
    assert list(run.keys()) == ["run_id", "started_at", "completed_at", "duration_ms",
                                "resume"]
    assert UUID4.match(run["run_id"])
    assert ISOZ.match(run["started_at"]) and ISOZ.match(run["completed_at"])
    assert isinstance(run["duration_ms"], int) and run["duration_ms"] >= 0
    assert run["resume"] is False
    ok(env.run(resume=True))
    assert env.meta_json()["run"]["resume"] is True


def test_meta_versions(tmp_path):
    env = Env(tmp_path)
    ok(env.run())
    v = env.meta_json()["versions"]
    assert list(v.keys()) == ["mtl_runtime", "dsl_version", "dsl_sha256",
                              "ingest_config_sha256"]
    assert isinstance(v["mtl_runtime"], str) and re.match(r"^\d+\.\d+\.\d+", v["mtl_runtime"])
    assert v["dsl_version"] == "1.5"
    assert v["dsl_sha256"] == sha256_file(env.dsl_path)
    assert v["ingest_config_sha256"] == sha256_file(env.cfg_path)


def test_meta_declared_older_version_reported(tmp_path):
    env = Env(tmp_path, dsl_text=dsl(version="1.4"))
    ok(env.run())
    assert env.meta_json()["versions"]["dsl_version"] == "1.4"


def test_meta_inputs(tmp_path):
    env = Env(tmp_path)
    bad_b = B_ROWS + ["2025-09-14T09:59:00Z,Paris,milk,notanumber,3,l,dairy"]
    write(env.b, csv_text(bad_b))
    ok(env.run("--param", "foo=bar"))
    inp = env.meta_json()["inputs"]
    assert list(inp.keys()) == ["sources", "params", "tz", "timestamp_format",
                                "null_markers"]
    assert len(inp["sources"]) == 1
    s = inp["sources"][0]
    assert list(s.keys()) == ["name", "files"]
    assert s["name"] == "web"
    files = s["files"]
    assert [f["path"] for f in files] == sorted(f["path"] for f in files)
    assert same_path(files[0]["path"], env.a) and same_path(files[1]["path"], env.b)
    for f in files:
        assert list(f.keys()) == ["path", "fingerprint", "format", "rows_read",
                                  "rows_valid", "rows_bad"]
        assert f["format"] == "csv"
        assert f["fingerprint"]["scheme"] == "mtime_size"
        assert f["fingerprint"]["mtime_epoch_ms"] == FIXED_MTIME * 1000
    assert (files[0]["rows_read"], files[0]["rows_valid"], files[0]["rows_bad"]) == (3, 3, 0)
    assert (files[1]["rows_read"], files[1]["rows_valid"], files[1]["rows_bad"]) == (3, 2, 1)
    assert files[1]["fingerprint"]["size_bytes"] == env.b.stat().st_size
    assert inp["tz"] == "UTC"
    assert inp["timestamp_format"] is None
    assert isinstance(inp["null_markers"], list)
    assert isinstance(inp["params"], dict)


def test_meta_inputs_tz_tsformat_params(tmp_path):
    body = """
  params {
    pmin: float = 0.0
  }
  filter(price >= param("pmin"))
  aggregate count(*) as n
"""
    env = Env(tmp_path, dsl_text=dsl(body))
    write(env.a, csv_text([r.replace("Z,", ",", 1) for r in A_ROWS]))
    write(env.b, csv_text([r.replace("Z,", ",", 1) for r in B_ROWS]))
    ok(env.run("--tz", "Europe/Paris", "--timestamp-format", "%Y-%m-%dT%H:%M:%S",
               "--param", "pmin=1.0"))
    assert env.out_json() == {"n": 4}
    inp = env.meta_json()["inputs"]
    assert inp["tz"] == "Europe/Paris"
    assert inp["timestamp_format"] == "%Y-%m-%dT%H:%M:%S"
    assert float(inp["params"]["pmin"]) == pytest.approx(1.0)


def test_meta_pipeline_section(tmp_path):
    body = """
  window(1h)
  group_by(['location', 'category'])
  aggregate sum(price) as zeta,
            count(*) as alpha,
            average(price) as mid
  calc z2 = zeta * 2 : float @stage(post_agg)
  calc a2 = alpha * 2 : int @stage(post_agg)
"""
    env = Env(tmp_path, dsl_text=dsl(body))
    ok(env.run())
    p = env.meta_json()["pipeline"]
    assert p["name"] == "Kpis"
    assert p["schema"] == "BaseSale"
    assert p["group_by"] == ["location", "category"]
    assert p["window"] == {"duration": "1h", "aligned_to_epoch": True}
    assert list(p["window"].keys()) == ["duration", "aligned_to_epoch"]
    assert p["aggregates"] == ["alpha", "mid", "zeta"]
    assert p["post_agg_calcs"] == ["a2", "z2"]
    assert p.get("joins", []) == []
    keys = list(p.keys())
    expected = ["name", "schema", "group_by", "window", "aggregates", "post_agg_calcs",
                "joins"]
    assert keys == [k for k in expected if k in keys]
    assert keys[:6] == expected[:6]


def test_meta_quality_and_output_array(tmp_path):
    env = Env(tmp_path)
    write(env.b, csv_text(B_ROWS + ["2025-09-14T09:59:00Z,Paris,milk,notanumber,3,l,dairy",
                                    "not-a-time,Paris,milk,1.0,3,l,dairy"]))
    ok(env.run())
    m = env.meta_json()
    q = m["quality"]
    assert list(q.keys()) == ["strict", "bad_record_counts"]
    assert q["strict"] is False
    counts = q["bad_record_counts"]
    assert counts["PARSE_TYPE_MISMATCH"] == 1
    assert counts["TIMESTAMP_PARSE_ERROR"] == 1
    for k, v in counts.items():
        assert isinstance(v, int)
        if k not in ("PARSE_TYPE_MISMATCH", "TIMESTAMP_PARSE_ERROR"):
            assert v == 0
    o = m["output"]
    assert list(o.keys()) == ["shape", "row_count", "ordering", "key_ordering"]
    assert o["shape"] == "array"
    assert o["row_count"] == 4
    assert o["ordering"]["primary"] == "window_start"
    assert list(o["key_ordering"].keys()) == ["window_keys_first", "aggregate_aliases_lex",
                                              "post_agg_calcs_lex"]
    assert all(v is True for v in o["key_ordering"].values())
    assert m["udfs"] == []


def test_meta_output_object_shape(tmp_path):
    env = Env(tmp_path, dsl_text=dsl("  aggregate count(*) as n\n"))
    ok(env.run())
    o = env.meta_json()["output"]
    assert o["shape"] == "object"
    assert o["row_count"] == 1


def test_meta_quality_strict_true(tmp_path):
    env = Env(tmp_path)
    ok(env.run("--strict"))
    assert env.meta_json()["quality"]["strict"] is True


def test_meta_without_state_dir(tmp_path):
    env = Env(tmp_path)
    ok(env.run(state=False))
    meta = env.meta_json()
    assert list(meta.keys()) == TOP_KEYS
    assert meta["run"]["resume"] is False
    assert not env.state_dir.exists()


def test_meta_stable_between_fresh_and_resume(tmp_path):
    env = Env(tmp_path)
    ok(env.run())
    m1 = env.meta_json()
    ok(env.run(resume=True))
    m2 = env.meta_json()
    assert strip_run(m1) == strip_run(m2)
    ok(env.run(resume=True))
    m3 = env.meta_json()
    assert env.meta.read_text(encoding="utf-8").startswith("{")
    assert strip_run(m2) == strip_run(m3)
    assert m2["run"]["resume"] is True and m3["run"]["resume"] is True


def test_meta_stable_between_two_fresh_runs(tmp_path):
    env = Env(tmp_path)
    ok(env.run())
    m1 = env.meta_json()
    ok(env.run())
    m2 = env.meta_json()
    assert strip_run(m1) == strip_run(m2)
    assert json.dumps(strip_run(m1)) == json.dumps(strip_run(m2))


def test_meta_reflects_modified_file_on_resume(tmp_path):
    env = Env(tmp_path)
    ok(env.run())
    extra = "2025-09-14T09:55:00Z,Paris,bread,2.5,1,unit,bakery"
    write(env.b, csv_text(B_ROWS + [extra]), mtime=FIXED_MTIME + 100)
    ok(env.run(resume=True))
    files = env.meta_json()["inputs"]["sources"][0]["files"]
    assert files[1]["rows_read"] == 3
    assert files[1]["fingerprint"]["mtime_epoch_ms"] == (FIXED_MTIME + 100) * 1000
    assert files[0]["rows_read"] == 3


def test_meta_joins_section(tmp_path):
    w = write(tmp_path / "data" / "web" / "w.csv", csv_text(A_ROWS))
    p = write(tmp_path / "data" / "pos" / "p.csv", csv_text(A_ROWS[:1]))
    cfg = {"sources": [
        {"name": "web", "inputs": [str(w)], "format": "auto", "schema": "BaseSale",
         "precedence": 10},
        {"name": "pos", "inputs": [str(p)], "format": "auto", "schema": "BaseSale",
         "precedence": 20}]}
    cfg_path = tmp_path / "ingest.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    dp = tmp_path / "j.mtl"
    dp.write_text(dsl(JOIN_BODY, sources="web as W,\n    pos as P"), encoding="utf-8")
    meta = tmp_path / "m.json"
    ok(mtl(tmp_path, ["--dsl", dp, "--ingest-config", cfg_path, "--meta-out", meta]))
    m = json.loads(meta.read_text(encoding="utf-8"))
    names = [s["name"] for s in m["inputs"]["sources"]]
    assert sorted(names) == ["pos", "web"]
    joins = m["pipeline"]["joins"]
    assert len(joins) == 1
    j = joins[0]
    assert j["left"] == "W" and j["right"] == "P" and j["type"] == "inner"
    assert j["on_keys"] == ["W.item==P.item", "W.location==P.location"]
