"""Acceptance tests for Part 5: DSL version gating, resumable state, metadata."""
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

import test_ingest_joins as J

approx = pytest.approx

ROOT = Path(__file__).resolve().parents[2]
MTL = ROOT / "mtl.py"

HEADER = "timestamp,location,item,price,quantity,unit,category\n"
FILE_A = HEADER + (
    "2025-09-14T08:05:00Z,Paris,apple,1.5,10,kg,fruit\n"
    "2025-09-14T08:20:00Z,Lyon,banana,0.5,20,kg,fruit\n"
)
FILE_B = HEADER + (
    "2025-09-14T09:10:00Z,Paris,carrot,2.0,5,kg,vegetable\n"
    "2025-09-14T09:40:00Z,Lyon,apple,1.0,4,kg,fruit\n"
)
FILE_C = HEADER + "2025-09-15T10:00:00Z,Paris,milk,3.0,2,l,dairy\n"
FIXED_MTIME = 1726358452  # seconds

SCHEMA = """schema Sale {
  timestamp: timestamp
  location: string
  item: string
  price: float
  quantity: float
  unit: string
  category: string
}
"""


def kpis_dsl(version="1.5", body=None):
    if body is None:
        body = ("  group_by(location)\n"
                "  window(1h)\n"
                "  aggregate sum(quantity) as q, count(*) as n\n")
    return f"mtl_version {version}\n" + SCHEMA + "\npipeline Kpis using Sale {\n" + body + "}\n"


TOTALS_BODY = "  aggregate sum(quantity) as q, count(*) as n\n"

UUID4 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
ISOZ = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_data(path, text, mtime=FIXED_MTIME):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    os.utime(path, (mtime, mtime))
    return path


class Env:
    def __init__(self, root):
        self.root = root
        self.data = root / "data" / "web"
        self.state = root / "state"
        self.dsl_path = root / "kpis.mtl"
        self.cfg_path = root / "ingest.json"
        self.write_dsl(kpis_dsl())
        self.write_cfg()
        write_data(self.data / "a.csv", FILE_A)
        write_data(self.data / "b.csv", FILE_B)

    def write_dsl(self, text):
        self.dsl_path.write_text(text, encoding="utf-8")

    def write_cfg(self, extra=None):
        src = {"name": "web", "inputs": [str(self.data / "*.csv")], "format": "auto",
               "schema": "Sale", "precedence": 10}
        if extra:
            src.update(extra)
        self.cfg_path.write_text(json.dumps({"sources": [src]}), encoding="utf-8")

    @property
    def state_file(self):
        return self.state / "Kpis.state.json"

    def run(self, *args, out="out.json", meta="meta.json", state=True, resume=False,
            config=True):
        cmd = [sys.executable, str(MTL), "--dsl", str(self.dsl_path)]
        if config:
            cmd += ["--ingest-config", str(self.cfg_path)]
        if out is not None:
            cmd += ["--out", str(self.root / out)]
        if meta is not None:
            cmd += ["--meta-out", str(self.root / meta)]
        if state:
            cmd += ["--state-dir", str(self.state)]
        if resume:
            cmd += ["--resume"]
        cmd += [str(a) for a in args]
        return subprocess.run(cmd, input="", capture_output=True, text=True,
                              timeout=50, cwd=str(self.root))

    def read(self, name):
        return (self.root / name).read_bytes()

    def json(self, name):
        return json.loads((self.root / name).read_text(encoding="utf-8"))


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def ok(p):
    assert p.returncode == 0, f"exit {p.returncode}, stderr={p.stderr!r}"
    return p


def err(p, codes, kind=None):
    if isinstance(codes, int):
        codes = (codes,)
    assert p.returncode in codes, f"expected {codes}, got {p.returncode}; stderr={p.stderr!r}"
    lines = [l for l in p.stderr.splitlines() if l.strip()]
    assert len(lines) == 1, p.stderr
    if kind is not None:
        assert re.match(rf"^ERROR:{kind}:", lines[0]), lines[0]


def join_env(tmp_path):
    """Writes the Part 4 web/pos fixture files; returns an object with run()."""
    J.write(tmp_path / "data" / "web" / "web.csv", J.HEADER + J.WEB_ROWS)
    J.write(tmp_path / "data" / "pos" / "pos.csv", J.HEADER + J.POS_ROWS)

    class JEnv:
        @staticmethod
        def run(dsl, args=()):
            dsl_path = J.write(tmp_path / "prog.mtl", dsl)
            cfg = {"sources": [
                J.source("web", [tmp_path / "data" / "web" / "*.csv"], schema="WebSale",
                         precedence=10),
                J.source("pos", [tmp_path / "data" / "pos" / "*.csv"], schema="BaseSale",
                         precedence=20)]}
            cfg_path = J.write(tmp_path / "ingest.json", json.dumps(cfg))
            cmd = [sys.executable, str(MTL), "--dsl", str(dsl_path),
                   "--ingest-config", str(cfg_path)] + [str(a) for a in args]
            proc = subprocess.run(cmd, input="", capture_output=True, text=True,
                                  timeout=50, cwd=str(tmp_path))
            return J.Result(proc)
    return JEnv


def without_run(meta):
    return {k: v for k, v in meta.items() if k != "run"}


# Expected grouped/windowed output over files a+b
EXPECTED_AB = [
    {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
     "location": "Lyon", "n": 1, "q": approx(20.0)},
    {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
     "location": "Paris", "n": 1, "q": approx(10.0)},
    {"window_start": "2025-09-14T09:00:00Z", "window_end": "2025-09-14T10:00:00Z",
     "location": "Lyon", "n": 1, "q": approx(4.0)},
    {"window_start": "2025-09-14T09:00:00Z", "window_end": "2025-09-14T10:00:00Z",
     "location": "Paris", "n": 1, "q": approx(5.0)},
]


# ======================= version header / gating =======================

def test_versioned_dsl_runs(env):
    ok(env.run(state=False, meta=None))
    assert env.json("out.json") == EXPECTED_AB


def test_version_header_after_comments_and_blank_lines(env):
    env.write_dsl("# leading comment\n\n# another\n" + kpis_dsl())
    ok(env.run(state=False, meta=None))
    assert env.json("out.json") == EXPECTED_AB


def test_missing_version_header_is_error(env):
    env.write_dsl(kpis_dsl().split("\n", 1)[1])
    err(env.run(state=False, meta=None), (1, 6))


def test_version_header_not_first_statement_is_error(env):
    text = kpis_dsl()
    header, rest = text.split("\n", 1)
    env.write_dsl(rest + header + "\n")
    err(env.run(state=False, meta=None), (1, 6))


def test_malformed_version_header_is_error(env):
    env.write_dsl(kpis_dsl(version="one.five"))
    err(env.run(state=False, meta=None), (1, 6))


def test_unsupported_major_version_exit_6(env):
    env.write_dsl(kpis_dsl(version="2.0"))
    err(env.run(state=False, meta=None), 6, "artifact_error")


def test_higher_minor_with_known_constructs_is_accepted(env):
    env.write_dsl(kpis_dsl(version="1.9"))
    ok(env.run(state=False, meta=None))
    assert env.json("out.json") == EXPECTED_AB


def test_part2_constructs_allowed_at_1_2(env):
    env.write_dsl(kpis_dsl(version="1.2"))
    ok(env.run(state=False, meta=None))
    assert env.json("out.json") == EXPECTED_AB


def test_schema_pipeline_rejected_below_1_2(env):
    env.write_dsl(kpis_dsl(version="1.1"))
    err(env.run(state=False, meta=None), 1, "bad_dsl")


def test_part1_dsl_runs_at_1_0(tmp_path):
    write_data(tmp_path / "events.csv", FILE_A + FILE_B[len(HEADER):])
    (tmp_path / "p.mtl").write_text(
        "mtl_version 1.0\ngroup_by(location)\naggregate sum(quantity) as q\n", encoding="utf-8")
    p = subprocess.run([sys.executable, str(MTL), "--input", str(tmp_path / "events.csv"),
                        "--dsl", str(tmp_path / "p.mtl")],
                       input="", capture_output=True, text=True, timeout=50, cwd=str(tmp_path))
    ok(p)
    assert json.loads(p.stdout) == [{"location": "Lyon", "q": approx(24.0)},
                                    {"location": "Paris", "q": approx(15.0)}]


def test_join_rejected_when_declared_version_is_1_3(tmp_path):
    jenv = join_env(tmp_path)
    p = jenv.run("mtl_version 1.3\n" + J.join_dsl("inner"))
    assert p.code == 1, p.stderr
    lines = [l for l in p.stderr.splitlines() if l.strip()]
    assert len(lines) == 1 and lines[0].startswith("ERROR:bad_dsl:"), p.stderr


def test_join_allowed_at_1_4(tmp_path):
    jenv = join_env(tmp_path)
    p = jenv.run("mtl_version 1.4\n" + J.join_dsl("inner"))
    assert p.code == 0, p.stderr
    assert p.json()["n"] == 2


# ======================= resume argument errors =======================

def test_resume_without_state_dir_exit_6(env):
    err(env.run(state=False, resume=True), 6, "artifact_error")


def test_resume_with_missing_state_file_exit_6(env):
    env.state.mkdir()
    err(env.run(resume=True), 6, "artifact_error")


def test_resume_with_malformed_state_exit_6(env):
    env.state.mkdir()
    env.state_file.write_text("{not json", encoding="utf-8")
    err(env.run(resume=True), 6, "artifact_error")


def test_resume_after_dsl_change_exit_6_and_state_kept(env):
    ok(env.run())
    before = env.state_file.read_bytes()
    env.write_dsl(kpis_dsl(body="  group_by(location)\n  window(1h)\n"
                                "  aggregate sum(quantity) as qq, count(*) as n\n"))
    err(env.run(resume=True), 6, "artifact_error")
    assert env.state_file.read_bytes() == before


def test_resume_after_ingest_config_change_exit_6(env):
    ok(env.run())
    before = env.state_file.read_bytes()
    env.write_cfg({"precedence": 11})
    err(env.run(resume=True), 6, "artifact_error")
    assert env.state_file.read_bytes() == before


# ======================= state file =======================

def test_fresh_run_writes_state_file(env):
    ok(env.run())
    st = json.loads(env.state_file.read_text(encoding="utf-8"))
    assert list(st.keys())[:6] == ["pipeline", "dsl_version", "dsl_sha256",
                                   "ingest_config_sha256", "created_at", "last_run"]
    assert st["pipeline"] == "Kpis"
    assert st["dsl_version"] == "1.5"
    assert st["dsl_sha256"] == sha(env.dsl_path)
    assert st["ingest_config_sha256"] == sha(env.cfg_path)
    assert ISOZ.match(st["created_at"])
    lr = st["last_run"]
    assert UUID4.match(lr["run_id"])
    assert ISOZ.match(lr["completed_at"])
    files = lr["files"]
    assert len(files) == 2
    paths = [f["path"] for f in files]
    assert paths == sorted(paths)
    assert [Path(p).resolve() for p in paths] == [(env.data / "a.csv").resolve(),
                                                  (env.data / "b.csv").resolve()]
    for f, name in zip(files, ["a.csv", "b.csv"]):
        assert f["source"] == "web"
        assert f["status"] == "done"
        assert f["fingerprint"] == {"scheme": "mtime_size",
                                    "mtime_epoch_ms": FIXED_MTIME * 1000,
                                    "size_bytes": (env.data / name).stat().st_size}


def test_state_watermark_is_max_event_timestamp(env):
    ok(env.run())
    st = json.loads(env.state_file.read_text(encoding="utf-8"))
    wm = st["last_run"].get("watermarks")
    if wm is not None and "web" in wm:
        assert wm["web"]["max_timestamp_utc"] == "2025-09-14T09:40:00Z"


def test_state_dir_created_if_missing(env):
    env.state = env.root / "deep" / "nested" / "state"
    ok(env.run())
    assert env.state_file.is_file()


def test_state_null_config_sha_without_ingest_config(tmp_path):
    write_data(tmp_path / "events.csv", FILE_A)
    (tmp_path / "p.mtl").write_text(kpis_dsl(), encoding="utf-8")
    p = subprocess.run([sys.executable, str(MTL), "--input", str(tmp_path / "events.csv"),
                        "--dsl", str(tmp_path / "p.mtl"), "--state-dir", str(tmp_path / "st")],
                       input="", capture_output=True, text=True, timeout=50, cwd=str(tmp_path))
    ok(p)
    st = json.loads((tmp_path / "st" / "Kpis.state.json").read_text(encoding="utf-8"))
    assert st["ingest_config_sha256"] is None
    assert st["dsl_sha256"] == sha(tmp_path / "p.mtl")
    assert len(st["last_run"]["files"]) == 1


def test_xxhash64_fingerprint_scheme_in_state(env):
    ok(env.run("--fingerprint", "xxhash64"))
    st = json.loads(env.state_file.read_text(encoding="utf-8"))
    for f in st["last_run"]["files"]:
        assert f["fingerprint"]["scheme"] == "xxhash64"


def test_failed_fresh_run_keeps_previous_state(env):
    ok(env.run())
    before = env.state_file.read_bytes()
    write_data(env.data / "c.csv", HEADER + "2025-09-15T10:00:00Z,Paris,milk,3.0,oops,l,dairy\n")
    p = env.run("--strict")
    assert p.returncode != 0
    assert env.state_file.read_bytes() == before


def test_fresh_run_replaces_state_after_dsl_change(env):
    ok(env.run())
    env.write_dsl(kpis_dsl(body=TOTALS_BODY))
    ok(env.run())
    st = json.loads(env.state_file.read_text(encoding="utf-8"))
    assert st["dsl_sha256"] == sha(env.dsl_path)
    assert env.json("out.json") == {"n": 4, "q": approx(39.0)}


def test_no_temp_files_left_in_state_dir(env):
    ok(env.run())
    ok(env.run(resume=True))
    assert sorted(p.name for p in env.state.iterdir()) == ["Kpis.state.json"]


# ======================= resume behaviour =======================

def test_resume_no_changes_output_byte_identical(env):
    ok(env.run())
    first = env.read("out.json")
    ok(env.run(resume=True))
    assert env.read("out.json") == first
    ok(env.run(resume=True))
    assert env.read("out.json") == first
    assert env.json("out.json") == EXPECTED_AB


def test_resume_no_changes_stdout_identical(env):
    p1 = ok(env.run(out=None))
    p2 = ok(env.run(out=None, resume=True))
    assert p2.stdout == p1.stdout
    assert json.loads(p1.stdout) == EXPECTED_AB


def test_resume_skips_done_file_with_matching_mtime_size(env):
    ok(env.run(out=None, meta=None))
    # Same size and mtime but different content: mtime_size fingerprint matches,
    # so the file must not be reprocessed and the old contribution is kept.
    write_data(env.data / "a.csv", FILE_A.replace(",10,kg", ",99,kg"))
    p = ok(env.run(out=None, meta=None, resume=True))
    assert json.loads(p.stdout) == EXPECTED_AB


def test_resume_with_xxhash64_detects_same_size_content_change(env):
    ok(env.run("--fingerprint", "xxhash64", out=None, meta=None))
    write_data(env.data / "a.csv", FILE_A.replace(",10,kg", ",99,kg"))
    p = ok(env.run("--fingerprint", "xxhash64", out=None, meta=None, resume=True))
    out = json.loads(p.stdout)
    expected = [dict(r) for r in EXPECTED_AB]
    expected[1]["q"] = approx(99.0)
    assert out == expected


def test_resume_modified_file_reprocessed_and_state_updated(env):
    ok(env.run())
    write_data(env.data / "b.csv", FILE_B.replace(",5,kg", ",50,kg"), mtime=FIXED_MTIME + 100)
    ok(env.run(resume=True))
    expected = [dict(r) for r in EXPECTED_AB]
    expected[3]["q"] = approx(50.0)
    assert env.json("out.json") == expected
    st = json.loads(env.state_file.read_text(encoding="utf-8"))
    files = st["last_run"]["files"]
    assert len(files) == 2
    fb = [f for f in files if Path(f["path"]).name == "b.csv"][0]
    assert fb["fingerprint"]["mtime_epoch_ms"] == (FIXED_MTIME + 100) * 1000
    assert fb["fingerprint"]["size_bytes"] == (env.data / "b.csv").stat().st_size
    assert fb["status"] == "done"


def test_resume_new_file_processed_and_added_to_state(env):
    ok(env.run())
    write_data(env.data / "c.csv", FILE_C)
    ok(env.run(resume=True))
    out = env.json("out.json")
    assert out == EXPECTED_AB + [
        {"window_start": "2025-09-15T10:00:00Z", "window_end": "2025-09-15T11:00:00Z",
         "location": "Paris", "n": 1, "q": approx(2.0)}]
    st = json.loads(env.state_file.read_text(encoding="utf-8"))
    names = [Path(f["path"]).name for f in st["last_run"]["files"]]
    assert names == ["a.csv", "b.csv", "c.csv"]
    wm = st["last_run"].get("watermarks")
    if wm is not None and "web" in wm:
        assert wm["web"]["max_timestamp_utc"] == "2025-09-15T10:00:00Z"


def test_resume_output_matches_fresh_run_after_new_file(env, tmp_path):
    ok(env.run(out="o1.json"))
    write_data(env.data / "c.csv", FILE_C)
    ok(env.run(out="o2.json", resume=True))
    # a brand new state dir => fresh run over the same files
    env.state = tmp_path / "state2"
    ok(env.run(out="o3.json", meta="m3.json"))
    assert env.read("o2.json") == env.read("o3.json")


def test_resume_totals_object_output(env):
    env.write_dsl(kpis_dsl(body=TOTALS_BODY))
    ok(env.run())
    assert env.json("out.json") == {"n": 4, "q": approx(39.0)}
    write_data(env.data / "c.csv", FILE_C)
    ok(env.run(resume=True))
    assert env.json("out.json") == {"n": 5, "q": approx(41.0)}
    ok(env.run(resume=True))
    assert env.json("out.json") == {"n": 5, "q": approx(41.0)}


def test_checkpoint_granularity_values_accepted(env):
    for g in ("file", "rowgroup", "line"):
        ok(env.run("--checkpoint-granularity", g, out=f"o_{g}.json", meta=None, state=False))
        assert env.json(f"o_{g}.json") == EXPECTED_AB


# ======================= metadata =======================

def test_metadata_top_level_and_nested_key_order(env):
    ok(env.run())
    m = env.json("meta.json")
    assert list(m.keys()) == ["run", "versions", "inputs", "pipeline", "udfs", "quality", "output"]
    assert list(m["run"].keys()) == ["run_id", "started_at", "completed_at", "duration_ms", "resume"]
    assert list(m["versions"].keys()) == ["mtl_runtime", "dsl_version", "dsl_sha256",
                                          "ingest_config_sha256"]
    assert list(m["inputs"].keys()) == ["sources", "params", "tz", "timestamp_format",
                                        "null_markers"]
    assert list(m["pipeline"].keys()) == ["name", "schema", "group_by", "window", "aggregates",
                                          "post_agg_calcs", "joins"]
    assert list(m["quality"].keys()) == ["strict", "bad_record_counts"]
    assert list(m["output"].keys()) == ["shape", "row_count", "ordering", "key_ordering"]
    f = m["inputs"]["sources"][0]["files"][0]
    assert list(f.keys()) == ["path", "fingerprint", "format", "rows_read", "rows_valid",
                              "rows_bad"]
    assert list(f["fingerprint"].keys()) == ["scheme", "mtime_epoch_ms", "size_bytes"]


def test_metadata_run_and_versions(env):
    ok(env.run())
    m = env.json("meta.json")
    r = m["run"]
    assert UUID4.match(r["run_id"])
    assert ISOZ.match(r["started_at"]) and ISOZ.match(r["completed_at"])
    assert isinstance(r["duration_ms"], int) and r["duration_ms"] >= 0
    assert r["resume"] is False
    v = m["versions"]
    assert re.match(r"^\d+\.\d+\.\d+", v["mtl_runtime"])
    assert v["dsl_version"] == "1.5"
    assert v["dsl_sha256"] == sha(env.dsl_path)
    assert v["ingest_config_sha256"] == sha(env.cfg_path)


def test_metadata_inputs(env):
    write_data(env.data / "c.csv", HEADER +
               "2025-09-15T10:00:00Z,Paris,milk,3.0,oops,l,dairy\n"
               "2025-09-15T10:10:00Z,Paris,milk,3.0,2,l,dairy\n")
    ok(env.run())
    m = env.json("meta.json")
    srcs = m["inputs"]["sources"]
    assert [s["name"] for s in srcs] == ["web"]
    files = srcs[0]["files"]
    paths = [f["path"] for f in files]
    assert paths == sorted(paths)
    assert [Path(p).name for p in paths] == ["a.csv", "b.csv", "c.csv"]
    for f in files:
        name = Path(f["path"]).name
        assert f["format"] == "csv"
        assert f["fingerprint"] == {"scheme": "mtime_size", "mtime_epoch_ms": FIXED_MTIME * 1000,
                                    "size_bytes": (env.data / name).stat().st_size}
        if name == "c.csv":
            assert (f["rows_read"], f["rows_valid"], f["rows_bad"]) == (2, 1, 1)
        else:
            assert (f["rows_read"], f["rows_valid"], f["rows_bad"]) == (2, 2, 0)
    assert m["inputs"]["params"] == {}
    assert m["inputs"]["tz"] == "UTC"
    assert m["inputs"]["timestamp_format"] is None
    nm = m["inputs"]["null_markers"]
    assert isinstance(nm, list) and all(isinstance(x, str) for x in nm)


def test_metadata_quality_counts(env):
    write_data(env.data / "c.csv", HEADER +
               "2025-09-15T10:00:00Z,Paris,milk,3.0,oops,l,dairy\n"
               "not-a-time,Paris,milk,3.0,2,l,dairy\n")
    ok(env.run())
    q = env.json("meta.json")["quality"]
    assert q["strict"] is False
    counts = q["bad_record_counts"]
    assert counts["PARSE_TYPE_MISMATCH"] == 1
    assert counts["TIMESTAMP_PARSE_ERROR"] == 1
    assert sum(counts.values()) == 2
    assert all(isinstance(v, int) for v in counts.values())


def test_metadata_params_tz_and_timestamp_format(env):
    env.write_dsl(kpis_dsl(body="  params {\n    min_qty: float = 0.0\n  }\n"
                                "  filter(quantity >= param(\"min_qty\"))\n" + TOTALS_BODY))
    ok(env.run("--param", "min_qty=5", "--tz", "Europe/Paris",
               "--timestamp-format", "%Y-%m-%dT%H:%M:%SZ"))
    m = env.json("meta.json")
    assert m["inputs"]["params"] == {"min_qty": approx(5.0)}
    assert isinstance(m["inputs"]["params"]["min_qty"], (int, float))
    assert m["inputs"]["tz"] == "Europe/Paris"
    assert m["inputs"]["timestamp_format"] == "%Y-%m-%dT%H:%M:%SZ"


def test_metadata_pipeline_section(env):
    env.write_dsl(kpis_dsl(body="  group_by(location)\n  window(1h)\n"
                                "  aggregate sum(quantity) as zq, count(*) as an, max(price) as mp\n"))
    ok(env.run())
    p = env.json("meta.json")["pipeline"]
    assert p["name"] == "Kpis"
    assert p["schema"] == "Sale"
    assert p["group_by"] == ["location"]
    assert p["window"] == {"duration": "1h", "aligned_to_epoch": True}
    assert p["aggregates"] == ["an", "mp", "zq"]
    assert p["post_agg_calcs"] == []
    assert p["joins"] == []
    assert env.json("meta.json")["udfs"] == []


def test_metadata_output_section_array(env):
    ok(env.run())
    o = env.json("meta.json")["output"]
    assert o["shape"] == "array"
    assert o["row_count"] == 4
    assert o["ordering"] == {"primary": "window_start", "secondary": ["location"]}
    assert o["key_ordering"] == {"window_keys_first": True, "aggregate_aliases_lex": True,
                                 "post_agg_calcs_lex": True}


def test_metadata_output_section_object(env):
    env.write_dsl(kpis_dsl(body=TOTALS_BODY))
    ok(env.run())
    o = env.json("meta.json")["output"]
    assert o["shape"] == "object"
    assert o["row_count"] == 1


def test_metadata_joins(tmp_path):
    jenv = join_env(tmp_path)
    p = jenv.run("mtl_version 1.5\n" + J.join_dsl("inner", extra_join="within 10m"),
                 args=["--meta-out", str(tmp_path / "m.json")])
    assert p.code == 0, p.stderr
    m = json.loads((tmp_path / "m.json").read_text(encoding="utf-8"))
    assert m["pipeline"]["name"] == "CrossStream"
    assert m["pipeline"]["joins"] == [{
        "left": "W", "right": "P", "type": "inner", "temporal_within": "10m",
        "on_keys": ["W.item==P.item", "W.location==P.location"]}]
    names = [s["name"] for s in m["inputs"]["sources"]]
    assert sorted(names) == ["pos", "web"]


def test_metadata_resume_flag_and_idempotence(env):
    ok(env.run(meta="m1.json"))
    ok(env.run(meta="m2.json", resume=True))
    ok(env.run(meta="m3.json", resume=True))
    m1, m2, m3 = env.json("m1.json"), env.json("m2.json"), env.json("m3.json")
    assert m1["run"]["resume"] is False
    assert m2["run"]["resume"] is True
    assert without_run(m1) == without_run(m2) == without_run(m3)
    # file-level stats carry over for skipped files
    f = m2["inputs"]["sources"][0]["files"]
    assert [(x["rows_read"], x["rows_valid"]) for x in f] == [(2, 2), (2, 2)]


def test_metadata_deterministic_across_fresh_runs(env, tmp_path):
    ok(env.run(meta="m1.json"))
    env.state = tmp_path / "other_state"
    ok(env.run(meta="m2.json"))
    m1, m2 = env.json("m1.json"), env.json("m2.json")
    assert m1["run"]["run_id"] != m2["run"]["run_id"]
    assert without_run(m1) == without_run(m2)


def test_metadata_without_state_dir(env):
    ok(env.run(state=False))
    m = env.json("meta.json")
    assert m["run"]["resume"] is False
    assert m["output"]["row_count"] == 4


def test_metadata_reflects_modified_file_on_resume(env):
    ok(env.run(meta="m1.json"))
    write_data(env.data / "b.csv", FILE_B + "2025-09-14T09:50:00Z,Lyon,pear,1.0,1,kg,fruit\n",
               mtime=FIXED_MTIME + 5)
    ok(env.run(meta="m2.json", resume=True))
    m = env.json("m2.json")
    fb = [f for f in m["inputs"]["sources"][0]["files"] if Path(f["path"]).name == "b.csv"][0]
    assert fb["rows_read"] == 3
    assert fb["fingerprint"]["mtime_epoch_ms"] == (FIXED_MTIME + 5) * 1000
    assert m["output"]["row_count"] == 4
    lyon9 = [r for r in env.json("out.json")
             if r["location"] == "Lyon" and r["window_start"] == "2025-09-14T09:00:00Z"][0]
    assert lyon9["n"] == 2
