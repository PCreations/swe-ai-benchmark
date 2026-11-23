"""Acceptance tests for checkpoint 5: DSL versioning, resumable state, metadata."""
import gzip
import hashlib
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
MTL = HERE.parent.parent / "mtl.py"

SCHEMA = """schema Sale {
  timestamp: timestamp
  location: string
  item: string
  price: float
}
"""
BODY = """pipeline Kpis using Sale {
  group_by(location)
  aggregate sum(price) as s, count(*) as n
}
"""
DSL = "mtl_version 1.5\n" + SCHEMA + BODY

HDR = "timestamp,location,item,price\n"
A_CSV = HDR + "2025-09-14T08:05:00Z,NYC,apple,1.5\n2025-09-14T08:20:00Z,SF,pear,2.0\n"
B_CSV = HDR + "2025-09-14T09:10:00Z,NYC,kiwi,3.0\n"
CONFIG = json.dumps({"sources": [{"name": "web", "inputs": ["data/*.csv"], "schema": "Sale"}]})


def run(cwd, args, stdin=""):
    p = subprocess.run([sys.executable, str(MTL)] + [str(a) for a in args], input=stdin,
                       capture_output=True, text=True, timeout=30, cwd=str(cwd))
    return p.returncode, p.stdout, p.stderr


def err_line(err, code_kind):
    lines = [l for l in err.splitlines() if l.strip()]
    assert len(lines) == 1, err
    assert lines[0].startswith(f"ERROR:{code_kind}:"), lines[0]


@pytest.fixture
def ws(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "a.csv").write_text(A_CSV, encoding="utf-8")
    (tmp_path / "data" / "b.csv").write_text(B_CSV, encoding="utf-8")
    (tmp_path / "p.mtl").write_text(DSL, encoding="utf-8")
    (tmp_path / "c.json").write_text(CONFIG, encoding="utf-8")
    return tmp_path


BASE = ["--dsl", "p.mtl", "--ingest-config", "c.json", "--out", "out.json",
        "--meta-out", "meta.json", "--state-dir", "st"]


def state(ws):
    return json.loads((ws / "st" / "Kpis.state.json").read_text(encoding="utf-8"))


def without_run(meta):
    return {k: v for k, v in meta.items() if k != "run"}


# ---------------- version header ----------------

def simple(ws, dsl, extra=()):
    (ws / "v.mtl").write_text(dsl, encoding="utf-8")
    return run(ws, ["--dsl", "v.mtl", "--input", "data/a.csv"] + list(extra))


def test_header_after_comments_ok(ws):
    code, out, err = simple(ws, "# hi\n\nmtl_version 1.5  # trailing\naggregate count(*) as n\n")
    assert code == 0, err
    assert json.loads(out) == {"n": 2}


def test_missing_header_is_version_error(ws):
    code, _, err = simple(ws, "aggregate count(*) as n\n")
    assert code == 6
    err_line(err, "artifact_error")


def test_unsupported_major(ws):
    code, _, err = simple(ws, "mtl_version 2.0\naggregate count(*) as n\n")
    assert code == 6
    err_line(err, "artifact_error")


def test_invalid_header_is_parse_error(ws):
    code, _, err = simple(ws, "mtl_version one\naggregate count(*) as n\n")
    assert code == 1
    err_line(err, "bad_dsl")


def test_higher_minor_with_known_constructs_ok(ws):
    code, out, err = simple(ws, "mtl_version 1.9\naggregate count(*) as n\n")
    assert code == 0, err
    assert json.loads(out) == {"n": 2}


def test_unknown_statement_with_higher_minor(ws):
    code, _, err = simple(ws, "mtl_version 1.9\nfrobnicate(x)\naggregate count(*) as n\n")
    assert code == 1
    err_line(err, "bad_dsl")


@pytest.mark.parametrize("ver,body", [
    ("1.0", SCHEMA + BODY),
    ("1.2", "aggregate count(price) as n\n"),
    ("1.0", "apply(coalesce(item, 'x'), y)\naggregate count(*) as n\n"),
])
def test_feature_requires_newer_minor(ws, ver, body):
    code, _, err = simple(ws, f"mtl_version {ver}\n" + body)
    assert code == 1
    err_line(err, "bad_dsl")


def test_join_gated_to_1_4(ws):
    body = SCHEMA + """pipeline J using Sale {
  sources { web as W, pos as P }
  join W with P
    on (W.item == P.item)
    type inner
    project { W.timestamp as timestamp, W.item as item, P.price as price }
  aggregate count(*) as n
}
"""
    (ws / "j.json").write_text(json.dumps({"sources": [
        {"name": "web", "inputs": ["data/a.csv"], "schema": "Sale"},
        {"name": "pos", "inputs": ["data/b.csv"], "schema": "Sale"}]}), encoding="utf-8")
    (ws / "j.mtl").write_text("mtl_version 1.3\n" + body, encoding="utf-8")
    code, _, err = run(ws, ["--dsl", "j.mtl", "--ingest-config", "j.json"])
    assert code == 1
    err_line(err, "bad_dsl")
    (ws / "j.mtl").write_text("mtl_version 1.4\n" + body, encoding="utf-8")
    code, out, err = run(ws, ["--dsl", "j.mtl", "--ingest-config", "j.json"])
    assert code == 0, err
    assert json.loads(out) == {"n": 0}


# ---------------- resume argument errors ----------------

def test_resume_without_state_dir(ws):
    code, _, err = run(ws, ["--dsl", "p.mtl", "--ingest-config", "c.json", "--resume"])
    assert code == 6
    err_line(err, "artifact_error")


def test_resume_without_state_file(ws):
    code, _, err = run(ws, BASE + ["--resume"])
    assert code == 6
    err_line(err, "artifact_error")
    assert not (ws / "out.json").exists()


def test_resume_malformed_state(ws):
    (ws / "st").mkdir()
    (ws / "st" / "Kpis.state.json").write_text("{not json", encoding="utf-8")
    code, _, err = run(ws, BASE + ["--resume"])
    assert code == 6
    err_line(err, "artifact_error")


# ---------------- fresh run / state file ----------------

def test_fresh_run_writes_state(ws):
    code, out, err = run(ws, BASE)
    assert code == 0, err
    assert json.loads((ws / "out.json").read_text()) == [
        {"location": "NYC", "n": 2, "s": 4.5}, {"location": "SF", "n": 1, "s": 2.0}]
    st = state(ws)
    assert st["pipeline"] == "Kpis"
    assert st["dsl_version"] == "1.5"
    assert st["dsl_sha256"] == hashlib.sha256((ws / "p.mtl").read_bytes()).hexdigest()
    assert st["ingest_config_sha256"] == hashlib.sha256((ws / "c.json").read_bytes()).hexdigest()
    assert st["created_at"].endswith("Z")
    lr = st["last_run"]
    assert uuid.UUID(lr["run_id"]).version == 4
    assert lr["completed_at"].endswith("Z")
    files = lr["files"]
    assert [f["path"] for f in files] == sorted(f["path"] for f in files)
    assert [os.path.basename(f["path"]) for f in files] == ["a.csv", "b.csv"]
    for f in files:
        assert os.path.isabs(f["path"])
        assert f["source"] == "web"
        assert f["status"] == "done"
        fp = f["fingerprint"]
        assert fp["scheme"] == "mtime_size"
        assert fp["size_bytes"] == os.path.getsize(f["path"])
        assert isinstance(fp["mtime_epoch_ms"], int)
    assert lr["watermarks"]["web"]["max_timestamp_utc"].startswith("2025-09-14T09:10:00")


def test_no_state_without_state_dir(ws):
    code, out, err = run(ws, ["--dsl", "p.mtl", "--ingest-config", "c.json"])
    assert code == 0, err
    assert not (ws / "st").exists()


def test_resume_no_changes_is_identical(ws):
    assert run(ws, BASE)[0] == 0
    out1 = (ws / "out.json").read_bytes()
    meta1 = json.loads((ws / "meta.json").read_text())
    code, _, err = run(ws, BASE + ["--resume"])
    assert code == 0, err
    assert (ws / "out.json").read_bytes() == out1
    meta2 = json.loads((ws / "meta.json").read_text())
    assert without_run(meta2) == without_run(meta1)
    assert meta2["run"]["resume"] is True and meta1["run"]["resume"] is False


def test_resume_skips_done_files_with_same_fingerprint(ws):
    # content changes but size and mtime are preserved: the mtime_size
    # fingerprint matches, so the file is not reprocessed.
    assert run(ws, BASE)[0] == 0
    out1 = (ws / "out.json").read_bytes()
    a = ws / "data" / "a.csv"
    st = os.stat(a)
    a.write_text(A_CSV.replace("1.5", "9.5"), encoding="utf-8")
    os.utime(a, ns=(st.st_atime_ns, st.st_mtime_ns))
    code, _, err = run(ws, BASE + ["--resume"])
    assert code == 0, err
    assert (ws / "out.json").read_bytes() == out1


def test_resume_reprocesses_modified_file(ws):
    assert run(ws, BASE)[0] == 0
    (ws / "data" / "a.csv").write_text(A_CSV + "2025-09-14T10:00:00Z,SF,fig,4.0\n",
                                       encoding="utf-8")
    code, _, err = run(ws, BASE + ["--resume"])
    assert code == 0, err
    assert json.loads((ws / "out.json").read_text()) == [
        {"location": "NYC", "n": 2, "s": 4.5}, {"location": "SF", "n": 2, "s": 6.0}]
    files = {os.path.basename(f["path"]): f for f in state(ws)["last_run"]["files"]}
    assert files["a.csv"]["fingerprint"]["size_bytes"] == (ws / "data" / "a.csv").stat().st_size
    assert state(ws)["last_run"]["watermarks"]["web"]["max_timestamp_utc"].startswith(
        "2025-09-14T10:00:00")


def test_resume_processes_new_file(ws):
    assert run(ws, BASE)[0] == 0
    (ws / "data" / "c.csv").write_text(HDR + "2025-09-14T11:00:00Z,LA,fig,1.0\n",
                                       encoding="utf-8")
    code, _, err = run(ws, BASE + ["--resume"])
    assert code == 0, err
    assert json.loads((ws / "out.json").read_text())[0] == {"location": "LA", "n": 1, "s": 1.0}
    assert [os.path.basename(f["path"]) for f in state(ws)["last_run"]["files"]] == [
        "a.csv", "b.csv", "c.csv"]


def test_xxhash_detects_same_size_same_mtime_change(ws):
    args = BASE + ["--fingerprint", "xxhash64"]
    assert run(ws, args)[0] == 0
    assert all(f["fingerprint"]["scheme"] == "xxhash64" for f in state(ws)["last_run"]["files"])
    a = ws / "data" / "a.csv"
    st = os.stat(a)
    a.write_text(A_CSV.replace("1.5", "9.5"), encoding="utf-8")
    os.utime(a, ns=(st.st_atime_ns, st.st_mtime_ns))
    code, _, err = run(ws, args + ["--resume"])
    assert code == 0, err
    assert json.loads((ws / "out.json").read_text())[0] == {"location": "NYC", "n": 2, "s": 12.5}


def test_xxhash_gzip_transparent(ws):
    (ws / "data" / "b.csv").unlink()
    with gzip.open(ws / "data" / "b.csv.gz", "wt", encoding="utf-8") as f:
        f.write(B_CSV)
    (ws / "c.json").write_text(json.dumps({"sources": [
        {"name": "web", "inputs": ["data/*.csv", "data/*.csv.gz"], "schema": "Sale"}]}))
    code, _, err = run(ws, BASE + ["--fingerprint", "xxhash64"])
    assert code == 0, err
    fps = [f["fingerprint"] for f in state(ws)["last_run"]["files"]]
    assert len(fps) == 2
    # gzip-transparent: same decompressed content -> same hash as the plain file
    (ws / "plain.csv").write_text(B_CSV, encoding="utf-8")
    (ws / "c2.json").write_text(json.dumps({"sources": [
        {"name": "web", "inputs": ["plain.csv"], "schema": "Sale"}]}))
    code, _, err = run(ws, ["--dsl", "p.mtl", "--ingest-config", "c2.json", "--state-dir",
                            "st2", "--fingerprint", "xxhash64"])
    assert code == 0, err
    plain = json.loads((ws / "st2" / "Kpis.state.json").read_text())["last_run"]["files"][0]
    assert plain["fingerprint"] == fps[1]


@pytest.mark.parametrize("change", ["dsl", "config"])
def test_resume_breaking_change(ws, change):
    assert run(ws, BASE)[0] == 0
    before = (ws / "st" / "Kpis.state.json").read_bytes()
    if change == "dsl":
        (ws / "p.mtl").write_text(DSL + "# edited\n", encoding="utf-8")
    else:
        (ws / "c.json").write_text(CONFIG + "\n", encoding="utf-8")
    code, _, err = run(ws, BASE + ["--resume"])
    assert code == 6
    err_line(err, "artifact_error")
    assert (ws / "st" / "Kpis.state.json").read_bytes() == before
    # a fresh run (no --resume) replaces the state
    code, _, err = run(ws, BASE)
    assert code == 0, err
    assert state(ws)["dsl_sha256"] == hashlib.sha256((ws / "p.mtl").read_bytes()).hexdigest()


def test_failed_run_keeps_state(ws):
    assert run(ws, BASE)[0] == 0
    before = (ws / "st" / "Kpis.state.json").read_bytes()
    (ws / "data" / "c.csv").write_text(HDR + "garbage,LA,fig,1.0\n", encoding="utf-8")
    code, _, err = run(ws, BASE + ["--resume", "--strict"])
    assert code == 2
    assert (ws / "st" / "Kpis.state.json").read_bytes() == before


@pytest.mark.parametrize("gran", ["file", "line", "rowgroup"])
def test_checkpoint_granularity_accepted(ws, gran):
    code, _, err = run(ws, BASE + ["--checkpoint-granularity", gran])
    assert code == 0, err
    assert json.loads((ws / "out.json").read_text())[0]["n"] == 2


def test_input_flag_path_uses_default_source(ws):
    code, _, err = run(ws, ["--dsl", "p.mtl", "--input", "data", "--out", "o.json",
                            "--state-dir", "st"])
    assert code == 0, err
    assert {f["source"] for f in state(ws)["last_run"]["files"]} == {"default"}
    code, _, err = run(ws, ["--dsl", "p.mtl", "--input", "data", "--out", "o.json",
                            "--state-dir", "st", "--resume"])
    assert code == 0, err


# ---------------- metadata ----------------

def test_metadata_shape(ws):
    (ws / "data" / "c.csv").write_text(HDR + "bad,LA,fig,1.0\n", encoding="utf-8")
    code, _, err = run(ws, BASE + ["--param", "x=1"])
    assert code == 0, err
    meta = json.loads((ws / "meta.json").read_text())
    assert list(meta) == ["run", "versions", "inputs", "pipeline", "udfs", "quality", "output"]
    r = meta["run"]
    assert list(r) == ["run_id", "started_at", "completed_at", "duration_ms", "resume"]
    assert uuid.UUID(r["run_id"]).version == 4
    assert r["started_at"].endswith("Z") and r["completed_at"].endswith("Z")
    assert isinstance(r["duration_ms"], int) and r["resume"] is False
    v = meta["versions"]
    assert list(v) == ["mtl_runtime", "dsl_version", "dsl_sha256", "ingest_config_sha256"]
    assert v["dsl_version"] == "1.5"
    assert v["dsl_sha256"] == hashlib.sha256((ws / "p.mtl").read_bytes()).hexdigest()
    i = meta["inputs"]
    assert list(i) == ["sources", "params", "tz", "timestamp_format", "null_markers"]
    assert [s["name"] for s in i["sources"]] == ["web"]
    files = i["sources"][0]["files"]
    assert [os.path.basename(f["path"]) for f in files] == ["a.csv", "b.csv", "c.csv"]
    assert list(files[0]) == ["path", "fingerprint", "format", "rows_read", "rows_valid",
                              "rows_bad"]
    assert files[0]["format"] == "csv"
    assert (files[0]["rows_read"], files[0]["rows_valid"], files[0]["rows_bad"]) == (2, 2, 0)
    assert (files[2]["rows_read"], files[2]["rows_valid"], files[2]["rows_bad"]) == (1, 0, 1)
    assert i["tz"] == "UTC" and i["timestamp_format"] is None
    assert isinstance(i["null_markers"], list)
    p = meta["pipeline"]
    assert list(p) == ["name", "schema", "group_by", "window", "aggregates", "post_agg_calcs",
                       "joins"]
    assert p["name"] == "Kpis" and p["schema"] == "Sale"
    assert p["group_by"] == ["location"]
    assert p["window"] is None
    assert p["aggregates"] == ["n", "s"]
    assert p["joins"] == []
    assert meta["udfs"] == []
    q = meta["quality"]
    assert q["strict"] is False
    assert q["bad_record_counts"]["TIMESTAMP_PARSE_ERROR"] == 1
    assert q["bad_record_counts"]["PARSE_TYPE_MISMATCH"] == 0
    o = meta["output"]
    assert list(o) == ["shape", "row_count", "ordering", "key_ordering"]
    assert o["shape"] == "array" and o["row_count"] == 2
    assert o["ordering"]["secondary"] == ["location"]


def test_metadata_window_and_object_shape(ws):
    (ws / "w.mtl").write_text("mtl_version 1.5\nwindow(1h)\naggregate count(*) as n\n",
                              encoding="utf-8")
    code, _, err = run(ws, ["--dsl", "w.mtl", "--input", "data/a.csv", "--meta-out", "m.json"])
    assert code == 0, err
    meta = json.loads((ws / "m.json").read_text())
    assert meta["pipeline"]["window"] == {"duration": "1h", "aligned_to_epoch": True}
    assert meta["output"]["ordering"]["primary"] == "window_start"
    assert meta["inputs"]["sources"][0]["name"] == "default"
    assert meta["versions"]["ingest_config_sha256"] is None

    (ws / "o.mtl").write_text("mtl_version 1.5\naggregate count(*) as n\n", encoding="utf-8")
    code, _, err = run(ws, ["--dsl", "o.mtl", "--input", "data/a.csv", "--meta-out", "m.json"])
    assert code == 0, err
    meta = json.loads((ws / "m.json").read_text())
    assert meta["output"]["shape"] == "object" and meta["output"]["row_count"] == 1


def test_metadata_not_written_on_error(ws):
    (ws / "p.mtl").write_text("mtl_version 1.5\naggregate sum(item) as s\n", encoding="utf-8")
    code, _, err = run(ws, ["--dsl", "p.mtl", "--input", "data", "--meta-out", "meta.json",
                            "--state-dir", "st"])
    assert code == 2
    err_line(err, "type_error")
    assert not (ws / "meta.json").exists()
    assert not list((ws / "st").glob("*.state.json")) if (ws / "st").exists() else True
