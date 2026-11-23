"""QA round 1 regressions for checkpoint 2 (multiple formats / compression).

- cross_type_join: a query chaining several JOINs over tables stored in
  different formats failed with "Error: Unexpected token 'LEFT'" because only
  a single JOIN clause was parsed.
- json_null_values: JSON nulls sorted *before* non-null values in ascending
  ORDER BY; NULLs must sort last ("Row 0 field name ... got None, expected A").
- split-json-tsv: rows of a table split over users.json + users.tsv were
  combined tsv-first; same-named files are combined in file-name order
  (users.json before users.tsv, as users.csv before users.parquet in the spec).
"""
import json

from test_query_files import ok, run, assert_ordered, assert_unordered


def _mkdir(tmp_path, name="d"):
    d = tmp_path / name
    d.mkdir()
    return d


# --------------------------------------------------------------------------
# cross_type_join
# --------------------------------------------------------------------------

def _cross_type_data(tmp_path):
    d = _mkdir(tmp_path)
    (d / "users.csv").write_text(
        "id,first_name\n1,Rori\n2,Darin\n3,Sheilah\n")
    (d / "cities.tsv").write_text("id\tcity\n1\tLima\n2\tParis\n3\tBern\n")
    (d / "payments.jsonl").write_text(
        '{"id": 1, "amount": 5.5}\n{"id": 3, "amount": 2}\n')
    return d


def test_inner_then_left_join_across_csv_tsv_jsonl(tmp_path):
    d = _cross_type_data(tmp_path)
    sql = ("SELECT u.id, u.first_name, c.city, p.amount\n"
           "FROM users AS u\n"
           "INNER JOIN cities AS c ON u.id = c.id\n"
           "LEFT JOIN payments AS p ON u.id = p.id\n"
           "ORDER BY u.id")
    header, rows = ok(sql, data=d)
    assert header == ["id", "first_name", "city", "amount"]
    assert_ordered(rows, [
        (1, "Rori", "Lima", 5.5),
        (2, "Darin", "Paris", "NULL"),
        (3, "Sheilah", "Bern", 2),
    ])


def test_two_inner_joins_across_formats(tmp_path):
    d = _cross_type_data(tmp_path)
    sql = ("SELECT u.first_name, c.city, p.amount\n"
           "FROM users u JOIN cities c ON u.id = c.id\n"
           "JOIN payments p ON p.id = u.id")
    header, rows = ok(sql, data=d)
    assert header == ["first_name", "city", "amount"]
    assert_unordered(rows, [("Rori", "Lima", 5.5), ("Sheilah", "Bern", 2)])


# --------------------------------------------------------------------------
# json_null_values
# --------------------------------------------------------------------------

def _spec_json(tmp_path):
    d = _mkdir(tmp_path)
    (d / "data.json").write_text(json.dumps(
        {"name": ["A", "B", None], "country": ["AR", None, "AR"]}, indent=4))
    return d


def test_json_nulls_sort_last_ascending(tmp_path):
    d = _spec_json(tmp_path)
    header, rows = ok("SELECT * FROM data ORDER BY name", data=d)
    assert header == ["name", "country"]
    assert_ordered(rows, [("A", "AR"), ("B", "NULL"), ("NULL", "AR")])


def test_json_nulls_sort_last_explicit_asc(tmp_path):
    d = _spec_json(tmp_path)
    header, rows = ok("SELECT name, country FROM data ORDER BY country ASC, name ASC",
                      data=d)
    assert header == ["name", "country"]
    assert_ordered(rows, [("A", "AR"), ("NULL", "AR"), ("B", "NULL")])


# --------------------------------------------------------------------------
# split-json-tsv
# --------------------------------------------------------------------------

def _split_users(tmp_path):
    d = _mkdir(tmp_path)
    (d / "users.json").write_text(json.dumps([
        {"id": 1, "first_name": "Rori", "car": "Chevy"},
        {"id": 2, "first_name": "Darin", "car": "Ferarri"},
    ]))
    (d / "users.tsv").write_text(
        "id\tfirst_name\tcar\n3\tSheilah\tFord\n4\tTeodor\tFerarri\n")
    return d


def test_split_json_tsv_distinct_limit_follows_file_order(tmp_path):
    d = _split_users(tmp_path)
    header, rows = ok("SELECT DISTINCT car FROM users LIMIT 1", data=d)
    assert header == ["car"]
    assert_ordered(rows, [("Chevy",)])


def test_split_json_tsv_rows_in_file_order(tmp_path):
    d = _split_users(tmp_path)
    header, rows = ok("SELECT id, car FROM users", data=d)
    assert header == ["id", "car"]
    assert_ordered(rows, [(1, "Chevy"), (2, "Ferarri"), (3, "Ford"), (4, "Ferarri")])
