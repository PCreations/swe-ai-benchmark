"""QA round 2 (checkpoint 4): checkpoint-1 scenarios run through
--ingest-config (sources without a DSL schema), CLI defaults inherited by
config sources, [05_join_full_outer], [33_recursive_directory]."""
import json
import subprocess
import sys

from conftest import MTL, with_header, SALES

HEADER = "timestamp,location,item,price,quantity,unit,category"


def _run(cwd, args):
    for a in args:  # Part 5: DSL files need an mtl_version header
        if str(a).endswith(".mtl"):
            fp = cwd / str(a)
            fp.write_text(with_header(fp.read_text(encoding="utf-8")), encoding="utf-8")
    p = subprocess.run([sys.executable, str(MTL)] + [str(a) for a in args],
                       input="", capture_output=True, text=True, timeout=30, cwd=str(cwd))
    return p.returncode, p.stdout, p.stderr


def _cp1(tmp_path, dsl, extra=(), csv_text=None, cfg_ext="yaml"):
    if csv_text is None:
        csv_text = SALES.read_text(encoding="utf-8")
    (tmp_path / "sales.csv").write_text(csv_text, encoding="utf-8")
    if cfg_ext == "yaml":
        (tmp_path / "c.yaml").write_text(
            "sources:\n  - name: main\n    inputs: [\"sales.csv\"]\n", encoding="utf-8")
    else:
        (tmp_path / "c.json").write_text(
            '{"sources": [{"name": "main", "inputs": ["sales.csv"]}]}', encoding="utf-8")
    (tmp_path / "p.mtl").write_text(dsl, encoding="utf-8")
    return _run(tmp_path, ["--dsl", "p.mtl", "--ingest-config", f"c.{cfg_ext}"] + list(extra))


def test_cp1_all_rows_via_schema_less_config(tmp_path):
    code, out, err = _cp1(tmp_path, "aggregate count(*) as n, sum(price) as s\n")
    assert code == 0, err
    assert json.loads(out) == {"n": 5, "s": 6.25}


def test_cp1_group_by_via_json_config_with_comments(tmp_path):
    dsl = "# comment\n\ngroup_by(category)\n\naggregate count(*) as n, sum(price) as s # tail\n"
    code, out, err = _cp1(tmp_path, dsl, cfg_ext="json")
    assert code == 0, err
    assert json.loads(out) == [{"category": "fruit", "n": 3, "s": 4.0},
                               {"category": "vegetable", "n": 2, "s": 2.25}]


def test_cp1_window_with_cli_timestamp_format(tmp_path):
    csv_text = (HEADER + "\n14/09/2025 08:05,NYC,apple,1.5,10,kg,fruit\n"
                "14/09/2025 09:10,SF,apple,2.0,5,kg,fruit\n")
    code, out, err = _cp1(tmp_path, "window(1h)\naggregate count(*) as n\n",
                          ["--timestamp-format", "%d/%m/%Y %H:%M"], csv_text=csv_text)
    assert code == 0, err
    assert json.loads(out) == [
        {"window_start": "2025-09-14T08:00:00Z", "window_end": "2025-09-14T09:00:00Z", "n": 1},
        {"window_start": "2025-09-14T09:00:00Z", "window_end": "2025-09-14T10:00:00Z", "n": 1}]


def test_cp1_cli_tz_applies_to_config_source(tmp_path):
    csv_text = HEADER + "\n2025-09-14T08:05:00,NYC,apple,1.5,10,kg,fruit\n"
    code, out, err = _cp1(tmp_path, "window(1h)\naggregate count(*) as n\n",
                          ["--tz", "America/New_York"], csv_text=csv_text)
    assert code == 0, err
    assert json.loads(out) == [
        {"window_start": "2025-09-14T12:00:00Z", "window_end": "2025-09-14T13:00:00Z", "n": 1}]


def test_cp1_type_error_via_config(tmp_path):
    code, out, err = _cp1(tmp_path, "filter(location > 1)\naggregate count(*) as n\n")
    assert code == 2, (code, out, err)
    assert err.startswith("ERROR:type_error:")


def test_cp1_syntax_error_via_config(tmp_path):
    code, out, err = _cp1(tmp_path, "aggregate count(*) as n,\n")
    assert code == 1, (code, out, err)
    assert err.startswith("ERROR:bad_dsl:")


def test_cli_recursive_inherited_by_config_source(tmp_path):
    d = tmp_path / "data"
    (d / "sub").mkdir(parents=True)
    (d / "a.csv").write_text(HEADER + "\n2025-09-14T08:05:00Z,NYC,apple,1.5,10,kg,fruit\n")
    (d / "sub" / "b.csv").write_text(HEADER + "\n2025-09-14T08:20:00Z,SF,pear,2.5,3,kg,fruit\n")
    (tmp_path / "c.yaml").write_text("sources:\n  - name: main\n    inputs: [\"data\"]\n")
    (tmp_path / "p.mtl").write_text("aggregate count(*) as n, sum(price) as s\n")
    code, out, err = _run(tmp_path, ["--dsl", "p.mtl", "--ingest-config", "c.yaml",
                                     "--recursive"])
    assert code == 0, err
    assert json.loads(out) == {"n": 2, "s": 4.0}
    # without --recursive (and no per-source key) only the top level is read
    code, out, err = _run(tmp_path, ["--dsl", "p.mtl", "--ingest-config", "c.yaml"])
    assert code == 0, err
    assert json.loads(out) == {"n": 1, "s": 1.5}
