"""QA round 1: in an ascending ORDER BY (explicit ASC or default), rows whose
sort key is NULL must come after every non-NULL value (team decision)."""
import json

from test_query_files import ok, rows_of, run

EXPECTED = rows_of(("A", "AR"), ("B", "NULL"), ("NULL", "AR"))


def _query(tmp_path, sql):
    q = tmp_path / "query.sql"
    q.write_text(sql + "\n")
    return q


def _json_dir(tmp_path):
    d = tmp_path / "test_data"
    d.mkdir()
    (d / "data.json").write_text(json.dumps([
        {"name": "A", "country": "AR"},
        {"name": "B", "country": None},
        {"name": None, "country": "AR"},
    ]))
    return d


def test_json_nulls_sort_last_default_order(tmp_path):
    d = _json_dir(tmp_path)
    q = _query(tmp_path, "SELECT name, country FROM data ORDER BY name")
    header, rows = ok(run(q, data=d))
    assert header == ["name", "country"]
    assert rows == EXPECTED


def test_json_nulls_sort_last_explicit_asc(tmp_path):
    d = _json_dir(tmp_path)
    q = _query(tmp_path, "SELECT name, country FROM data ORDER BY name ASC")
    header, rows = ok(run(q, data=d))
    assert rows == EXPECTED


def test_json_columnar_nulls_sort_last(tmp_path):
    d = tmp_path / "test_data"
    d.mkdir()
    (d / "data.json").write_text(json.dumps({
        "name": [None, "B", "A"],
        "country": ["AR", None, "AR"],
    }))
    q = _query(tmp_path, "SELECT name, country FROM data ORDER BY name")
    header, rows = ok(run(q, data=d))
    assert rows == EXPECTED


def test_csv_empty_fields_sort_last(tmp_path):
    d = tmp_path / "test_data"
    d.mkdir()
    (d / "data.csv").write_text("name,country\nA,AR\nB,\n,AR\n")
    q = _query(tmp_path, "SELECT name, country FROM data ORDER BY name")
    header, rows = ok(run(q, data=d))
    assert rows == EXPECTED


def test_jsonl_nulls_sort_last(tmp_path):
    d = tmp_path / "test_data"
    d.mkdir()
    (d / "data.jsonl").write_text(
        '{"name": null, "country": "AR"}\n'
        '{"name": "B", "country": null}\n'
        '{"name": "A", "country": "AR"}\n'
    )
    q = _query(tmp_path, "SELECT name, country FROM data ORDER BY name")
    header, rows = ok(run(q, data=d))
    assert rows == EXPECTED


def test_numeric_nulls_sort_last(tmp_path):
    d = tmp_path / "test_data"
    d.mkdir()
    (d / "data.jsonl").write_text(
        '{"id": 1, "v": 10}\n{"id": 2, "v": null}\n{"id": 3, "v": -5}\n'
    )
    q = _query(tmp_path, "SELECT id, v FROM data ORDER BY v")
    header, rows = ok(run(q, data=d))
    assert rows == rows_of((3, -5), (1, 10), (2, "NULL"))


def test_nulls_last_as_secondary_key(tmp_path):
    d = tmp_path / "test_data"
    d.mkdir()
    (d / "data.csv").write_text("g,name\nx,\nx,b\ny,a\nx,a\n")
    q = _query(tmp_path, "SELECT g, name FROM data ORDER BY g, name ASC")
    header, rows = ok(run(q, data=d))
    assert rows == rows_of(("x", "a"), ("x", "b"), ("x", "NULL"), ("y", "a"))
