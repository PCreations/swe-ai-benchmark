"""Checkpoint 5: DSL version gating, resumable state, metadata emission.

All input data is generated inside tmp_path so mtimes/sizes are controlled by the test.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import uuid

import pytest

from conftest import DATA, MTL, ROOT, Result

ISO_Z = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")

SCHEMA = """schema Sale {
  timestamp: timestamp
  location: string
  item: string
  price: float
  quantity: float
}
"""

BODY = """  params {
    price_min: float = 0.0
  }
  filter(price >= param("price_min"))
  window(1h)
  group_by(['location'])
  aggregate sum(price) as total, count(*) as n
  calc avg_price = total / n : float @stage(post_agg)
"""


def dsl_text(version="1.5", body=BODY, name="Kpis"):
    return f"# leading comment\nmtl_version {version}\n{SCHEMA}\npipeline {name} using Sale {{\n{body}}}\n"


FILE_A = (
    "timestamp,location,item,price,quantity\n"
    "2025-09-14T08:05:00Z,NYC,apple,1.5,10\n"
    "2025-09-14T08:20:00Z,NYC,banana,0.5,20\n"
    "2025-09-14T09:10:00Z,SF,milk,3.0,2\n"
)
FILE_B = (
    "timestamp,location,item,price,quantity\n"
    "2025-09-14T08:45:00Z,SF,apple,2.0,5\n"
    "2025-09-14T10:30:00Z,NYC,tea,4.0,1\n"
)
FILE_C = (
    "timestamp,location,item,price,quantity\n"
    "2025-09-14T11:15:00Z,LA,bread,2.5,3\n"
)
FILE_A_MODIFIED = (
    "timestamp,location,item,price,quantity\n"
    "2025-09-14T08:05:00Z,NYC,apple,10.0,10\n"
    "2025-09-14T08:20:00Z,NYC,banana,0.5,20\n"
    "2025-09-14T09:10:00Z,SF,milk,3.0,2\n"
    "2025-09-14T09:55:00Z,SF,milk,1.0,2\n"
)

FIXED_MTIME = 1726358452  # seconds


class Env:
    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.data = tmp_path / "data"
        self.data.mkdir()
        self.state = tmp_path / "state"
        self.dsl = tmp_path / "kpis.mtl"
        self.cfg = tmp_path / "ingest.json"
        self.out = tmp_path / "out.json"
        self.meta = tmp_path / "out.meta.json"
        self.write_dsl(dsl_text())
        self.write_cfg()

    def write_dsl(self, text):
        self.dsl.write_text(text, encoding="utf-8")

    def write_cfg(self, **extra):
        src = {"name": "sales", "inputs": [str(self.data / "*.csv")],
               "format": "csv", "schema": "Sale"}
        src.update(extra)
        self.cfg.write_text(json.dumps({"sources": [src]}), encoding="utf-8")

    def add(self, name, text, mtime=FIXED_MTIME):
        p = self.data / name
        p.write_text(text, encoding="utf-8")
        os.utime(p, (mtime, mtime))
        return p

    def run(self, *extra, state=True, meta=True, cfg=True, out=True):
        args = [sys.executable, str(MTL), "--dsl", str(self.dsl)]
        if cfg:
            args += ["--ingest-config", str(self.cfg)]
        if out:
            args += ["--out", str(self.out)]
        if meta:
            args += ["--meta-out", str(self.meta)]
        if state:
            args += ["--state-dir", str(self.state)]
        args += list(extra)
        return Result(subprocess.run(args, capture_output=True, text=True, timeout=50,
                                     cwd=str(ROOT), input=""))

    def state_file(self, name="Kpis"):
        return self.state / f"{name}.state.json"

    def load_state(self, name="Kpis"):
        return json.loads(self.state_file(name).read_text(encoding="utf-8"))

    def load_meta(self):
        return json.loads(self.meta.read_text(encoding="utf-8"))

    def out_bytes(self):
        return self.out.read_bytes()


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def ok(res):
    assert res.code == 0, f"exit={res.code} stdout={res.stdout!r} stderr={res.stderr!r}"
    return res


def assert_error(res, code, kind=None):
    assert res.code == code, f"exit={res.code} stdout={res.stdout!r} stderr={res.stderr!r}"
    lines = [l for l in res.stderr.splitlines() if l.strip()]
    assert len(lines) == 1, f"expected exactly one stderr line, got {res.stderr!r}"
    assert lines[0].startswith("ERROR:"), lines[0]
    if kind:
        assert re.match(rf"^ERROR:{kind}:", lines[0], re.IGNORECASE), lines[0]
    assert res.stdout.strip() == ""


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_csv(tmp_path, dsl, csv="sales.csv", extra=()):
    p = tmp_path / "prog.mtl"
    p.write_text(dsl, encoding="utf-8")
    args = [sys.executable, str(MTL), "--input", str(DATA / csv), "--dsl", str(p)] + list(extra)
    return Result(subprocess.run(args, capture_output=True, text=True, timeout=50,
                                 cwd=str(ROOT), input=""))


# ================================================================ version gating

def test_part1_dsl_with_version_1_0(tmp_path):
    res = ok(run_csv(tmp_path, "mtl_version 1.0\nfilter(category == 'fruit')\naggregate count(*) as n\n"))
    assert res.json() == {"n": 3}


def test_header_after_comments_and_blank_lines(tmp_path):
    dsl = "# a comment\n\n   # another\nmtl_version 1.5\naggregate count(*) as n\n"
    assert ok(run_csv(tmp_path, dsl)).json() == {"n": 5}


def test_header_via_stdin(tmp_path):
    args = [sys.executable, str(MTL), "--input", str(DATA / "sales.csv"), "--dsl", "-"]
    proc = subprocess.run(args, input="mtl_version 1.5\naggregate count(*) as n\n",
                          capture_output=True, text=True, timeout=50, cwd=str(ROOT))
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {"n": 5}


def test_missing_header_rejected(tmp_path):
    res = run_csv(tmp_path, "aggregate count(*) as n\n")
    # Spec lists missing header both under exit 1 and exit 6; accept either.
    assert res.code in (1, 6), res.stderr
    lines = [l for l in res.stderr.splitlines() if l.strip()]
    assert len(lines) == 1 and lines[0].startswith("ERROR:")
    assert res.stdout.strip() == ""


@pytest.mark.parametrize("header", ["mtl_version 1", "mtl_version x.y", "mtl_version 1.5.2",
                                    "mtl_version", "mtl_version -1.5"])
def test_malformed_header_rejected(tmp_path, header):
    res = run_csv(tmp_path, f"{header}\naggregate count(*) as n\n")
    assert res.code in (1, 6), res.stderr
    lines = [l for l in res.stderr.splitlines() if l.strip()]
    assert len(lines) == 1 and lines[0].startswith("ERROR:")


def test_header_not_first_statement_rejected(tmp_path):
    res = run_csv(tmp_path, "aggregate count(*) as n\nmtl_version 1.5\n")
    assert res.code in (1, 6), res.stderr


@pytest.mark.parametrize("version", ["2.0", "3.5", "10.0"])
def test_unsupported_major_version(tmp_path, version):
    assert_error(run_csv(tmp_path, f"mtl_version {version}\naggregate count(*) as n\n"),
                 6, "artifact_error")


def test_higher_minor_with_known_constructs_allowed(tmp_path):
    res = ok(run_csv(tmp_path, "mtl_version 1.9\naggregate count(*) as n\n"))
    assert res.json() == {"n": 5}


def test_schema_requires_1_2(tmp_path):
    dsl = ("mtl_version 1.0\n" + SCHEMA.replace("Sale", "S") +
           "pipeline P using S {\n  aggregate count(*) as n\n}\n")
    assert_error(run_csv(tmp_path, dsl), 1, "bad_dsl")


def test_schema_allowed_at_1_2(tmp_path):
    dsl = ("mtl_version 1.2\n" + SCHEMA.replace("Sale", "S") +
           "pipeline P using S {\n  aggregate count(*) as n\n}\n")
    assert ok(run_csv(tmp_path, dsl)).json() == {"n": 5}


def test_count_column_requires_1_3(tmp_path):
    assert_error(run_csv(tmp_path, "mtl_version 1.2\naggregate count(price) as c\n"), 1, "bad_dsl")
    assert ok(run_csv(tmp_path, "mtl_version 1.3\naggregate count(price) as c\n")).json() == {"c": 5}


def test_lag_requires_1_2(tmp_path):
    dsl = ("mtl_version 1.0\nwindow(1h)\naggregate count(*) as n\n"
           "calc p = lag(n, 1) : int @stage(post_agg)\n")
    res = run_csv(tmp_path, dsl)
    assert res.code == 1, res.stderr


JOIN_DSL = """schema BaseSale {
  timestamp: timestamp
  location: string
  item: string
  price: float
  quantity: float
}
pipeline J using BaseSale {
  sources { web as W, pos as P }
  join W with P
    on (W.item == P.item & W.location == P.location)
    type inner
  project {
    W.timestamp as timestamp,
    W.item as item,
    P.quantity as pos_qty
  }
  aggregate count(*) as n
}
"""


def _join_cfg(tmp_path):
    v4 = DATA / "v4"
    cfg = {"sources": [
        {"name": "web", "inputs": [str(v4 / "web" / "w1.csv")], "format": "csv",
         "schema": "BaseSale", "mapping": {"rename": {"qty": "quantity"}, "drop": ["debug_col"]}},
        {"name": "pos", "inputs": [str(v4 / "pos" / "p1.csv")], "format": "csv",
         "schema": "BaseSale"},
    ]}
    p = tmp_path / "ingest.json"
    p.write_text(json.dumps(cfg), encoding="utf-8")
    return p


def _run_join(tmp_path, version, extra=()):
    dsl = tmp_path / "j.mtl"
    dsl.write_text(f"mtl_version {version}\n{JOIN_DSL}", encoding="utf-8")
    args = [sys.executable, str(MTL), "--dsl", str(dsl),
            "--ingest-config", str(_join_cfg(tmp_path))] + list(extra)
    return Result(subprocess.run(args, capture_output=True, text=True, timeout=50,
                                 cwd=str(ROOT), input=""))


def test_join_requires_1_4(tmp_path):
    assert_error(_run_join(tmp_path, "1.3"), 1, "bad_dsl")


def test_join_allowed_at_1_4(tmp_path):
    res = ok(_run_join(tmp_path, "1.4"))
    assert res.json() == {"n": 3}


# ================================================================ resume errors

def test_resume_without_state_dir(env):
    env.add("a.csv", FILE_A)
    assert_error(env.run("--resume", state=False), 6, "artifact_error")
    assert not env.out.exists()


def test_resume_with_missing_state_file(env):
    env.add("a.csv", FILE_A)
    assert_error(env.run("--resume"), 6, "artifact_error")


def test_resume_with_malformed_state_file(env):
    env.add("a.csv", FILE_A)
    env.state.mkdir()
    env.state_file().write_text("{not json", encoding="utf-8")
    assert_error(env.run("--resume"), 6, "artifact_error")


def test_resume_after_dsl_change_is_breaking(env):
    env.add("a.csv", FILE_A)
    ok(env.run())
    before = env.state_file().read_bytes()
    env.write_dsl(dsl_text(body=BODY.replace("count(*) as n", "count(*) as n, max(price) as mx")))
    assert_error(env.run("--resume"), 6, "artifact_error")
    assert env.state_file().read_bytes() == before


def test_resume_after_ingest_config_change_is_breaking(env):
    env.add("a.csv", FILE_A)
    ok(env.run())
    before = env.state_file().read_bytes()
    env.write_cfg(tz="UTC")
    assert_error(env.run("--resume"), 6, "artifact_error")
    assert env.state_file().read_bytes() == before


def test_resume_without_config_after_run_with_config_is_breaking(env):
    env.add("a.csv", FILE_A)
    ok(env.run())
    args = ["--input", str(env.data / "a.csv"), "--resume"]
    assert_error(env.run(*args, cfg=False), 6, "artifact_error")


# ================================================================ state file

def test_fresh_run_writes_state(env):
    a = env.add("a.csv", FILE_A)
    b = env.add("b.csv", FILE_B, mtime=FIXED_MTIME + 60)
    ok(env.run())
    assert env.state_file().exists()
    st = env.load_state()
    assert st["pipeline"] == "Kpis"
    assert st["dsl_version"] == "1.5"
    assert st["dsl_sha256"] == sha(env.dsl)
    assert st["ingest_config_sha256"] == sha(env.cfg)
    assert ISO_Z.match(st["created_at"])
    lr = st["last_run"]
    assert uuid.UUID(lr["run_id"]).version == 4
    assert ISO_Z.match(lr["completed_at"])
    files = lr["files"]
    assert len(files) == 2
    paths = [f["path"] for f in files]
    assert paths == sorted(paths)
    assert [os.path.basename(p) for p in paths] == ["a.csv", "b.csv"]
    for f, src in zip(files, (a, b)):
        assert os.path.realpath(f["path"]) == os.path.realpath(str(src))
        assert f["source"] == "sales"
        assert f["status"] == "done"
        fp = f["fingerprint"]
        assert fp["scheme"] == "mtime_size"
        assert fp["size_bytes"] == src.stat().st_size
        assert fp["mtime_epoch_ms"] == int(src.stat().st_mtime * 1000)
        assert isinstance(fp["mtime_epoch_ms"], int)


def test_state_watermarks_if_present(env):
    env.add("a.csv", FILE_A)
    env.add("b.csv", FILE_B)
    ok(env.run())
    wm = env.load_state()["last_run"].get("watermarks")
    if wm is not None:
        assert wm["sales"]["max_timestamp_utc"] == "2025-09-14T10:30:00Z"


def test_state_dir_created_if_missing(env):
    env.add("a.csv", FILE_A)
    env.state = env.tmp / "nested" / "deeper" / "state"
    ok(env.run())
    assert env.state_file().exists()


def test_state_without_ingest_config_has_null_hash(env):
    env.add("a.csv", FILE_A)
    ok(env.run("--input", str(env.data), cfg=False))
    st = env.load_state()
    assert st["ingest_config_sha256"] is None
    assert len(st["last_run"]["files"]) == 1
    assert st["last_run"]["files"][0]["status"] == "done"


def test_fresh_run_replaces_state(env):
    env.add("a.csv", FILE_A)
    ok(env.run())
    env.write_dsl(dsl_text(body=BODY.replace("count(*) as n", "count(*) as n, max(price) as mx")))
    env.add("b.csv", FILE_B)
    ok(env.run())
    st = env.load_state()
    assert st["dsl_sha256"] == sha(env.dsl)
    assert len(st["last_run"]["files"]) == 2


def test_failed_run_leaves_state_intact(env):
    env.add("a.csv", FILE_A)
    ok(env.run())
    before = env.state_file().read_bytes()
    env.add("bad.csv", "timestamp,location,item,price,quantity\nnot-a-time,NYC,x,1.0,1\n")
    res = env.run("--strict")
    assert res.code != 0
    assert env.state_file().read_bytes() == before
    res = env.run("--resume", "--strict")
    assert res.code != 0
    assert env.state_file().read_bytes() == before


def test_no_leftover_temp_files_in_state_dir(env):
    env.add("a.csv", FILE_A)
    ok(env.run())
    ok(env.run("--resume"))
    assert sorted(p.name for p in env.state.iterdir()) == ["Kpis.state.json"]


def test_state_file_named_after_pipeline(env):
    env.add("a.csv", FILE_A)
    env.write_dsl(dsl_text(name="OtherName"))
    ok(env.run())
    assert (env.state / "OtherName.state.json").exists()
    assert env.load_state("OtherName")["pipeline"] == "OtherName"


# ================================================================ resume behaviour

def _fresh_output(env, tmp_name="fresh"):
    """Output of a stateless full run over the current files."""
    out = env.tmp / f"{tmp_name}.json"
    args = [sys.executable, str(MTL), "--dsl", str(env.dsl), "--ingest-config", str(env.cfg),
            "--out", str(out)]
    proc = subprocess.run(args, capture_output=True, text=True, timeout=50, cwd=str(ROOT), input="")
    assert proc.returncode == 0, proc.stderr
    return out.read_bytes()


def test_resume_no_changes_output_identical(env):
    env.add("a.csv", FILE_A)
    env.add("b.csv", FILE_B)
    ok(env.run())
    first = env.out_bytes()
    env.out.unlink()
    ok(env.run("--resume"))
    assert env.out_bytes() == first
    ok(env.run("--resume"))
    assert env.out_bytes() == first
    data = json.loads(first)
    assert data == [
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
         "location": "NYC", "avg_price": 1.0, "n": 2, "total": 2.0},
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z",
         "location": "SF", "avg_price": 2.0, "n": 1, "total": 2.0},
        {"window_start": "2025-09-14T09:00:00Z", "window_end": "2025-09-14T10:00:00Z",
         "location": "SF", "avg_price": 3.0, "n": 1, "total": 3.0},
        {"window_start": "2025-09-14T10:00:00Z", "window_end": "2025-09-14T11:00:00Z",
         "location": "NYC", "avg_price": 4.0, "n": 1, "total": 4.0},
    ]
    assert all(list(r.keys())[:3] == ["window_start", "window_end", "location"] for r in data)


def test_resume_output_values(env):
    env.add("a.csv", FILE_A)
    env.add("b.csv", FILE_B)
    ok(env.run())
    ok(env.run("--resume"))
    rows = json.loads(env.out_bytes())
    simple = [(r["window_start"], r["location"], r["n"], r["total"]) for r in rows]
    assert simple == [
        ("2025-09-14T08:00:00Z", "NYC", 2, 2.0),
        ("2025-09-14T08:00:00Z", "SF", 1, 2.0),
        ("2025-09-14T09:00:00Z", "SF", 1, 3.0),
        ("2025-09-14T10:00:00Z", "NYC", 1, 4.0),
    ]


def test_resume_to_stdout_identical(env):
    env.add("a.csv", FILE_A)
    first = ok(env.run(out=False)).stdout
    second = ok(env.run("--resume", out=False)).stdout
    assert first == second
    assert json.loads(first)


def test_resume_with_new_file(env):
    env.add("a.csv", FILE_A)
    ok(env.run())
    env.add("b.csv", FILE_B)
    ok(env.run("--resume"))
    assert env.out_bytes() == _fresh_output(env)
    files = env.load_state()["last_run"]["files"]
    assert [os.path.basename(f["path"]) for f in files] == ["a.csv", "b.csv"]
    assert all(f["status"] == "done" for f in files)


def test_resume_with_modified_file(env):
    a = env.add("a.csv", FILE_A)
    env.add("b.csv", FILE_B)
    ok(env.run())
    env.add("a.csv", FILE_A_MODIFIED, mtime=FIXED_MTIME + 3600)
    ok(env.run("--resume"))
    assert env.out_bytes() == _fresh_output(env)
    rows = json.loads(env.out_bytes())
    nyc8 = [r for r in rows if r["location"] == "NYC" and r["window_start"].endswith("08:00:00Z")]
    assert nyc8[0]["total"] == 10.5
    files = env.load_state()["last_run"]["files"]
    assert len(files) == 2
    fa = [f for f in files if os.path.basename(f["path"]) == "a.csv"][0]
    assert fa["fingerprint"]["size_bytes"] == a.stat().st_size
    assert fa["fingerprint"]["mtime_epoch_ms"] == (FIXED_MTIME + 3600) * 1000


def test_resume_multiple_increments_match_fresh(env):
    env.add("a.csv", FILE_A)
    ok(env.run())
    env.add("b.csv", FILE_B)
    ok(env.run("--resume"))
    env.add("c.csv", FILE_C)
    ok(env.run("--resume"))
    assert env.out_bytes() == _fresh_output(env)
    assert len(env.load_state()["last_run"]["files"]) == 3


def test_resume_with_params_matches(env):
    env.add("a.csv", FILE_A)
    env.add("b.csv", FILE_B)
    ok(env.run("--param", "price_min=1.0"))
    first = env.out_bytes()
    ok(env.run("--resume", "--param", "price_min=1.0"))
    assert env.out_bytes() == first
    assert all(r["location"] != "NYC" or r["total"] != 2.0 for r in json.loads(first))


@pytest.mark.parametrize("gran", ["file", "rowgroup", "line"])
def test_checkpoint_granularity_accepted(env, gran):
    env.add("a.csv", FILE_A)
    ok(env.run("--checkpoint-granularity", gran))
    first = env.out_bytes()
    ok(env.run("--resume", "--checkpoint-granularity", gran))
    assert env.out_bytes() == first


def test_xxhash64_fingerprint(env):
    env.add("a.csv", FILE_A)
    ok(env.run("--fingerprint", "xxhash64"))
    first = env.out_bytes()
    files = env.load_state()["last_run"]["files"]
    assert files[0]["fingerprint"]["scheme"] == "xxhash64"
    assert files[0]["status"] == "done"
    ok(env.run("--resume", "--fingerprint", "xxhash64"))
    assert env.out_bytes() == first


def test_xxhash64_detects_same_size_content_change(env):
    env.add("a.csv", FILE_A)
    ok(env.run("--fingerprint", "xxhash64"))
    fp1 = env.load_state()["last_run"]["files"][0]["fingerprint"]
    changed = FILE_A.replace("1.5,10", "2.5,10")
    assert len(changed) == len(FILE_A)
    env.add("a.csv", changed)  # same size, same mtime
    ok(env.run("--resume", "--fingerprint", "xxhash64"))
    fp2 = env.load_state()["last_run"]["files"][0]["fingerprint"]
    assert fp1 != fp2
    assert env.out_bytes() == _fresh_output(env)


def _content_fp(fp):
    return {k: v for k, v in fp.items() if "size" not in k and "mtime" not in k}


def test_xxhash64_gzip_transparent(env):
    import gzip
    p = env.data / "a.csv.gz"
    p.write_bytes(gzip.compress(FILE_A.encode(), mtime=0))
    env.write_cfg(inputs=[str(env.data / "*.csv*")], format="auto")
    ok(env.run("--fingerprint", "xxhash64"))
    fp1 = _content_fp(env.load_state()["last_run"]["files"][0]["fingerprint"])
    # Same decompressed content in a differently-compressed archive -> same hash.
    p.write_bytes(gzip.compress(FILE_A.encode(), compresslevel=1, mtime=12345))
    ok(env.run("--fingerprint", "xxhash64"))
    fp2 = _content_fp(env.load_state()["last_run"]["files"][0]["fingerprint"])
    assert fp1 == fp2
    assert fp1["scheme"] == "xxhash64" and len(fp1) >= 2


def test_invalid_fingerprint_scheme(env):
    env.add("a.csv", FILE_A)
    res = env.run("--fingerprint", "md5")
    assert res.code != 0


# ================================================================ metadata

TOP_KEYS = ["run", "versions", "inputs", "pipeline", "udfs", "quality", "output"]
BAD_CLASSES = {"PARSE_TYPE_MISMATCH", "TIMESTAMP_PARSE_ERROR", "RUNTIME_ERROR",
               "TYPE_ERROR", "MISSING_REQUIRED_FIELD", "PARQUET_TYPE_MISMATCH"}


def test_meta_top_level_shape(env):
    env.add("a.csv", FILE_A)
    env.add("b.csv", FILE_B)
    ok(env.run("--param", "price_min=0.5"))
    m = env.load_meta()
    assert list(m.keys()) == TOP_KEYS
    run = m["run"]
    assert list(run.keys()) == ["run_id", "started_at", "completed_at", "duration_ms", "resume"]
    assert uuid.UUID(run["run_id"]).version == 4
    assert ISO_Z.match(run["started_at"]) and ISO_Z.match(run["completed_at"])
    assert isinstance(run["duration_ms"], int) and run["duration_ms"] >= 0
    assert run["resume"] is False

    v = m["versions"]
    assert list(v.keys()) == ["mtl_runtime", "dsl_version", "dsl_sha256", "ingest_config_sha256"]
    assert re.match(r"^\d+\.\d+\.\d+", v["mtl_runtime"])
    assert v["dsl_version"] == "1.5"
    assert v["dsl_sha256"] == sha(env.dsl)
    assert v["ingest_config_sha256"] == sha(env.cfg)


def test_meta_inputs(env):
    env.add("b.csv", FILE_B)
    env.add("a.csv", FILE_A)
    env.add("bad.csv", "timestamp,location,item,price,quantity\n"
                       "2025-09-14T08:00:00Z,NYC,x,1.0,1\nnot-a-time,NYC,x,1.0,1\n")
    ok(env.run("--param", "price_min=0.5", "--tz", "America/New_York"))
    inp = env.load_meta()["inputs"]
    assert list(inp.keys()) == ["sources", "params", "tz", "timestamp_format", "null_markers"]
    assert len(inp["sources"]) == 1
    src = inp["sources"][0]
    assert list(src.keys()) == ["name", "files"]
    assert src["name"] == "sales"
    names = [os.path.basename(f["path"]) for f in src["files"]]
    assert names == ["a.csv", "b.csv", "bad.csv"]
    by = {os.path.basename(f["path"]): f for f in src["files"]}
    for f in src["files"]:
        assert list(f.keys()) == ["path", "fingerprint", "format", "rows_read", "rows_valid",
                                  "rows_bad"]
        assert f["format"] == "csv"
        assert f["fingerprint"]["scheme"] == "mtime_size"
    assert (by["a.csv"]["rows_read"], by["a.csv"]["rows_valid"], by["a.csv"]["rows_bad"]) == (3, 3, 0)
    assert (by["b.csv"]["rows_read"], by["b.csv"]["rows_valid"], by["b.csv"]["rows_bad"]) == (2, 2, 0)
    assert (by["bad.csv"]["rows_read"], by["bad.csv"]["rows_valid"], by["bad.csv"]["rows_bad"]) == (2, 1, 1)
    assert inp["params"] == {"price_min": 0.5}
    assert inp["tz"] == "America/New_York"
    assert inp["timestamp_format"] is None
    assert isinstance(inp["null_markers"], list)
    assert all(isinstance(x, str) for x in inp["null_markers"])


def test_meta_params_default_and_timestamp_format(env):
    env.add("a.csv", FILE_A.replace("2025-09-14T", "14/09/2025 ").replace(":00Z,", ","))
    ok(env.run("--timestamp-format", "%d/%m/%Y %H:%M"))
    inp = env.load_meta()["inputs"]
    assert inp["params"] == {"price_min": 0.0}
    assert inp["tz"] == "UTC"
    assert inp["timestamp_format"] == "%d/%m/%Y %H:%M"


def test_meta_pipeline_section(env):
    env.add("a.csv", FILE_A)
    body = BODY.replace("aggregate sum(price) as total, count(*) as n",
                        "aggregate sum(price) as total, count(*) as n, max(price) as amax") + \
        "  calc delta = total - n : float @stage(post_agg)\n"
    env.write_dsl(dsl_text(body=body))
    ok(env.run())
    p = env.load_meta()["pipeline"]
    assert list(p.keys())[:6] == ["name", "schema", "group_by", "window", "aggregates",
                                  "post_agg_calcs"]
    assert p["name"] == "Kpis"
    assert p["schema"] == "Sale"
    assert p["group_by"] == ["location"]
    assert p["window"] == {"duration": "1h", "aligned_to_epoch": True}
    assert p["aggregates"] == ["amax", "n", "total"]
    assert p["post_agg_calcs"] == ["avg_price", "delta"]
    assert p.get("joins", []) == []


def test_meta_join_pipeline(tmp_path):
    dsl = tmp_path / "j.mtl"
    text = JOIN_DSL.replace("type inner", "within 10m\n    type left")
    dsl.write_text("mtl_version 1.5\n" + text, encoding="utf-8")
    meta = tmp_path / "m.json"
    args = [sys.executable, str(MTL), "--dsl", str(dsl), "--ingest-config",
            str(_join_cfg(tmp_path)), "--out", str(tmp_path / "o.json"), "--meta-out", str(meta)]
    proc = subprocess.run(args, capture_output=True, text=True, timeout=50, cwd=str(ROOT), input="")
    assert proc.returncode == 0, proc.stderr
    m = json.loads(meta.read_text())
    assert sorted(s["name"] for s in m["inputs"]["sources"]) == ["pos", "web"]
    joins = m["pipeline"]["joins"]
    assert len(joins) == 1
    j = joins[0]
    assert list(j.keys()) == ["left", "right", "type", "temporal_within", "on_keys"]
    assert (j["left"], j["right"], j["type"], j["temporal_within"]) == ("W", "P", "left", "10m")
    assert j["on_keys"] == ["W.item==P.item", "W.location==P.location"]
    assert m["output"]["shape"] == "object"
    assert m["output"]["row_count"] == 1


def test_meta_udfs_empty_and_quality(env):
    env.add("a.csv", FILE_A)
    env.add("bad.csv", "timestamp,location,item,price,quantity\n"
                       "not-a-time,NYC,x,1.0,1\n2025-09-14T08:00:00Z,NYC,x,abc,1\n")
    ok(env.run())
    m = env.load_meta()
    assert m["udfs"] == []
    q = m["quality"]
    assert list(q.keys()) == ["strict", "bad_record_counts"]
    assert q["strict"] is False
    counts = q["bad_record_counts"]
    assert set(counts) == BAD_CLASSES
    assert all(isinstance(v, int) for v in counts.values())
    assert counts["TIMESTAMP_PARSE_ERROR"] == 1
    assert counts["PARSE_TYPE_MISMATCH"] == 1
    assert sum(counts.values()) == 2


def test_meta_quality_strict_true(env):
    env.add("a.csv", FILE_A)
    ok(env.run("--strict"))
    q = env.load_meta()["quality"]
    assert q["strict"] is True
    assert all(v == 0 for v in q["bad_record_counts"].values())


def test_meta_output_section_array(env):
    env.add("a.csv", FILE_A)
    env.add("b.csv", FILE_B)
    ok(env.run())
    o = env.load_meta()["output"]
    assert list(o.keys()) == ["shape", "row_count", "ordering", "key_ordering"]
    assert o["shape"] == "array"
    assert o["row_count"] == len(json.loads(env.out_bytes())) == 4
    assert o["ordering"]["primary"] == "window_start"
    assert o["ordering"]["secondary"] == ["location"]
    assert o["key_ordering"] == {"window_keys_first": True, "aggregate_aliases_lex": True,
                                 "post_agg_calcs_lex": True}


def test_meta_not_written_without_flag(env):
    env.add("a.csv", FILE_A)
    ok(env.run(meta=False))
    assert not env.meta.exists()
    assert sorted(p.name for p in env.tmp.iterdir()) == sorted(
        ["data", "state", "kpis.mtl", "ingest.json", "out.json"])


def test_meta_without_state_dir(env):
    env.add("a.csv", FILE_A)
    ok(env.run(state=False))
    m = env.load_meta()
    assert m["run"]["resume"] is False
    assert not env.state.exists()


def _strip_volatile(m):
    m = json.loads(json.dumps(m))
    del m["run"]
    return m


def test_meta_deterministic_across_fresh_runs(env):
    env.add("a.csv", FILE_A)
    env.add("b.csv", FILE_B)
    ok(env.run())
    m1 = env.load_meta()
    ok(env.run())
    m2 = env.load_meta()
    assert _strip_volatile(m1) == _strip_volatile(m2)
    assert m1["run"]["resume"] == m2["run"]["resume"] is False


def test_meta_resume_matches_fresh(env):
    env.add("a.csv", FILE_A)
    env.add("b.csv", FILE_B)
    ok(env.run())
    m1 = env.load_meta()
    ok(env.run("--resume"))
    m2 = env.load_meta()
    assert m2["run"]["resume"] is True
    assert _strip_volatile(m1) == _strip_volatile(m2)


def test_meta_after_resume_with_new_file(env):
    env.add("a.csv", FILE_A)
    ok(env.run())
    env.add("b.csv", FILE_B)
    ok(env.run("--resume"))
    m = env.load_meta()
    files = m["inputs"]["sources"][0]["files"]
    assert [os.path.basename(f["path"]) for f in files] == ["a.csv", "b.csv"]
    assert m["output"]["row_count"] == 4
