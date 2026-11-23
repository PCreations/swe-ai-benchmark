"""QA round 1 (checkpoint 2): edge cases.

cross_type_join: QA got "Error: Unexpected token 'LEFT'" when joining tables
stored in different formats. The parser only accepts a single JOIN clause, so a
query chaining joins across several file types (e.g. csv INNER JOIN tsv LEFT
JOIN jsonl) is rejected at the second JOIN.

json_null_values: QA got "Row 0 field name mismatch: got None, expected A" on
the spec's data.json (name = ["A", "B", null]). Our output puts NULL first when
ordering ascending; standard SQL engines (Postgres/DuckDB) default to NULLS
LAST for ascending order, so row 0 must be "A".
"""
import json

from test_query_files import assert_rows, query_ok


def _write_cross_type(tmp_path):
    (tmp_path / "users.csv").write_text("id,name\n1,ann\n2,bob\n3,cid\n")
    (tmp_path / "cities.tsv").write_text("id\tcity\n1\tParis\n2\tLyon\n3\tNice\n")
    (tmp_path / "pets.jsonl").write_text(
        json.dumps({"id": 1, "pet": "dog"}) + "\n" + json.dumps({"id": 3, "pet": "cat"}) + "\n"
    )


def test_cross_type_inner_then_left_join(tmp_path):
    _write_cross_type(tmp_path)
    sql = (
        "SELECT u.name, c.city, p.pet\n"
        "FROM users AS u INNER JOIN cities AS c ON u.id = c.id\n"
        "LEFT JOIN pets AS p ON u.id = p.id\n"
        "ORDER BY u.name"
    )
    header, rows = query_ok(sql, data=tmp_path)
    assert header == ["name", "city", "pet"]
    assert_rows(rows, [["ann", "Paris", "dog"], ["bob", "Lyon", "NULL"], ["cid", "Nice", "cat"]])


def test_cross_type_two_left_joins_with_where(tmp_path):
    _write_cross_type(tmp_path)
    sql = (
        "SELECT u.id, p.pet FROM users u LEFT JOIN pets p ON u.id = p.id "
        "LEFT JOIN cities c ON c.id = u.id WHERE c.city != 'Lyon' ORDER BY u.id"
    )
    header, rows = query_ok(sql, data=tmp_path)
    assert header == ["id", "pet"]
    assert_rows(rows, [["1", "dog"], ["3", "cat"]])


def _write_spec_json(tmp_path):
    (tmp_path / "data.json").write_text(
        '{\n    "name":["A","B",null],\n    "country":["AR",null,"AR"]\n}\n'
    )


def test_json_nulls_sort_last_ascending(tmp_path):
    _write_spec_json(tmp_path)
    header, rows = query_ok("SELECT * FROM data ORDER BY name", data=tmp_path)
    assert header == ["name", "country"]
    assert_rows(rows, [["A", "AR"], ["B", "NULL"], ["NULL", "AR"]])


def test_json_nulls_sort_last_on_other_column(tmp_path):
    _write_spec_json(tmp_path)
    header, rows = query_ok("SELECT name, country FROM data ORDER BY country ASC, name", data=tmp_path)
    assert_rows(rows, [["A", "AR"], ["NULL", "AR"], ["B", "NULL"]])
