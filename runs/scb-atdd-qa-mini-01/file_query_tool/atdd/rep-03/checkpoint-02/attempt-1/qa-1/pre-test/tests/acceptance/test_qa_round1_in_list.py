"""QA round 1: queries using ``column IN (...)`` lists were rejected with
"Error: Unexpected token 'IN'" (scenarios column_alias and order_by_multiple).
"""
from conftest import norm_rows, query_ok, read_csv


def test_column_alias_with_in_list(tmp_path):
    f = tmp_path / "query.sql"
    f.write_text(
        "SELECT first_name AS name, country AS nation\n"
        "FROM users\n"
        "WHERE country IN ('CH', 'FR')\n"
        "ORDER BY name\n"
    )
    out = tmp_path / "out.csv"
    header, rows = query_ok(f, out=out)
    assert header == ["name", "nation"]
    assert rows == [["Cristabel", "CH"], ["Darryl", "FR"], ["Sheilah", "CH"]]
    csv_header, csv_rows = read_csv(out)
    assert csv_header == ["name", "nation"]
    assert csv_rows == rows


def test_order_by_multiple_with_in_list(tmp_path):
    f = tmp_path / "query.sql"
    f.write_text(
        "SELECT country, car, first_name\n"
        "FROM users\n"
        "WHERE car IN ('Ford', 'Ferarri')\n"
        "ORDER BY country DESC, car ASC, first_name DESC\n"
    )
    header, rows = query_ok(f)
    assert header == ["country", "car", "first_name"]
    # Teodor's country is empty (NULL); only assert on non-NULL rows ordering
    non_null = [r for r in rows if r[0] != "NULL"]
    assert non_null == [
        ["DE", "Ford", "Joice"],
        ["CH", "Ferarri", "Cristabel"],
        ["CH", "Ford", "Sheilah"],
        ["AR", "Ferarri", "Othilia"],
        ["AR", "Ferarri", "Olivia"],
        ["AR", "Ferarri", "Darin"],
        ["AR", "Ford", "Wilden"],
        ["AR", "Ford", "Osmond"],
    ]
    assert len(rows) == 9
    assert ["NULL", "Ferarri", "Teodor"] in rows


def test_in_list_integers():
    header, rows = query_ok(
        "SELECT id, first_name FROM users WHERE id IN (2, 19, 50) ORDER BY id"
    )
    assert header == ["id", "first_name"]
    assert norm_rows(rows) == [(2, "Darin"), (19, "Darryl"), (50, "Olivia")]
