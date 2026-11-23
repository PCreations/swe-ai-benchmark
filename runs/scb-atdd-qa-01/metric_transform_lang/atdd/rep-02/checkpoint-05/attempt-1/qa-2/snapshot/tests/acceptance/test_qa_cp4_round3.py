"""QA round 3 (checkpoint 4): every checkpoint-1 scenario fails, including
the error scenarios (01_dsl_syntax_error, 02_type_error_numeric_on_string).
A failure that uniform points at the CLI invocation itself: checkpoint 1's
interface is `python mtl.py --csv <path> --dsl <path> [--out] [--tz]
[--timestamp-format]`, and the current program rejects `--csv` with exit 3.
"""
import json
import subprocess
import sys

from conftest import MTL, SALES, with_header

HEADER = "timestamp,location,item,price,quantity,unit,category"


def _run(tmp_path, dsl, extra=(), csv_text=None):
    csv_path = tmp_path / "sales.csv"
    csv_path.write_text(csv_text if csv_text is not None
                        else SALES.read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "p.mtl").write_text(with_header(dsl), encoding="utf-8")
    p = subprocess.run(
        [sys.executable, str(MTL), "--csv", str(csv_path), "--dsl", "p.mtl"] + list(extra),
        input="", capture_output=True, text=True, timeout=30, cwd=str(tmp_path))
    return p.returncode, p.stdout, p.stderr


def _one_error_line(err, kind):
    lines = [l for l in err.splitlines() if l.strip()]
    assert len(lines) == 1, err
    assert lines[0].startswith(f"ERROR:{kind}:"), lines[0]


def test_csv_flag_all_rows_aggregates(tmp_path):
    code, out, err = _run(tmp_path, "aggregate count(*) as n, sum(price) as s\n")
    assert code == 0, err
    assert json.loads(out) == {"n": 5, "s": 6.25}


def test_csv_flag_group_by_category(tmp_path):
    code, out, err = _run(tmp_path, "group_by(category)\naggregate count(*) as n\n")
    assert code == 0, err
    assert json.loads(out) == [{"category": "fruit", "n": 3},
                               {"category": "vegetable", "n": 2}]


def test_csv_flag_with_out_file(tmp_path):
    code, out, err = _run(tmp_path, "aggregate count(*) as n\n", extra=["--out", "o.json"])
    assert code == 0, err
    assert json.loads((tmp_path / "o.json").read_text(encoding="utf-8")) == {"n": 5}


def test_csv_flag_custom_timestamp_format(tmp_path):
    csv_text = (HEADER + "\n14/09/2025 08:05,NYC,apple,1.5,10,kg,fruit\n"
                "14/09/2025 09:10,SF,apple,2.0,5,kg,fruit\n")
    code, out, err = _run(tmp_path, "window(1h)\naggregate count(*) as n\n",
                          extra=["--timestamp-format", "%d/%m/%Y %H:%M"], csv_text=csv_text)
    assert code == 0, err
    rows = json.loads(out)
    assert [r["n"] for r in rows] == [1, 1]


def test_csv_flag_dsl_syntax_error(tmp_path):
    code, out, err = _run(tmp_path, "aggregate sum(price as s\n")
    assert code == 1, (code, err)
    _one_error_line(err, "bad_dsl")


def test_csv_flag_type_error_numeric_on_string(tmp_path):
    code, out, err = _run(tmp_path, "aggregate sum(location) as s\n")
    assert code == 2, (code, err)
    _one_error_line(err, "type_error")
