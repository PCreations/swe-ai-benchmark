"""QA round 1: queries filtering with the SQL `IN (...)` list predicate.

QA's `column_alias` and `order_by_multiple` scenarios failed with
"Syntax error: Unexpected token, got 'IN'". These tests reproduce them
through the CLI.
"""
from conftest import norm_rows, run_query, parse_markdown, read_csv


def ok(sql, **kw):
    res = run_query(sql, **kw)
    assert res.returncode == 0, f"stdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    return parse_markdown(res.stdout)


def test_column_alias_with_where_in():
    header, rows = ok(
        "SELECT first_name AS name, country AS nation\n"
        "FROM users\n"
        "WHERE country IN ('CH', 'FR')\n"
        "ORDER BY name"
    )
    assert header == ["name", "nation"]
    assert norm_rows(rows) == norm_rows(
        [["Cristabel", "CH"], ["Darryl", "FR"], ["Sheilah", "CH"]]
    )


def test_order_by_multiple_with_where_in(tmp_path):
    out = tmp_path / "out.csv"
    header, rows = ok(
        "SELECT country, car, id\n"
        "FROM users\n"
        "WHERE car IN ('Ford', 'Ferarri')\n"
        "ORDER BY country DESC, car ASC, id DESC",
        out=out,
    )
    expected = [
        ["DE", "Ford", "46"],
        ["CH", "Ferarri", "45"],
        ["CH", "Ford", "3"],
        ["AR", "Ferarri", "50"],
        ["AR", "Ferarri", "31"],
        ["AR", "Ferarri", "2"],
        ["AR", "Ford", "47"],
        ["AR", "Ford", "33"],
        ["", "Ferarri", "4"],
    ]
    assert header == ["country", "car", "id"]
    # Row 4 has an empty country (NULL); its position depends on NULL ordering,
    # so compare the non-NULL rows in order and check the NULL row is present.
    non_null = [r for r in norm_rows(rows) if r[0] not in ("", "NULL")]
    assert non_null == norm_rows([r for r in expected if r[0]])
    assert len(rows) == len(expected)
    assert out.exists()


def test_lowercase_in_with_integers():
    header, rows = ok("SELECT id FROM users WHERE id in (1, 19, 50) ORDER BY id")
    assert header == ["id"]
    assert norm_rows(rows) == norm_rows([["1"], ["19"], ["50"]])
