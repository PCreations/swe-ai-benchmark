"""QA round 1: WHERE must accept `column_ref IN (literal [, literal ...])`."""
from test_query_files import ok, rows_of, run

AR_CH_ORDERED = rows_of(
    ("CH", "Cristabel", 45), ("CH", "Sheilah", 3),
    ("AR", "Brady", 44), ("AR", "Darin", 2), ("AR", "Gaylene", 32),
    ("AR", "Irita", 48), ("AR", "Juanita", 49), ("AR", "Mirelle", 5),
    ("AR", "Olivia", 50), ("AR", "Osmond", 33), ("AR", "Othilia", 31),
    ("AR", "Rori", 1), ("AR", "Wilden", 47),
)


def test_in_string_list_with_order_by_multiple(tmp_path):
    q = tmp_path / "query.sql"
    q.write_text(
        "SELECT country, first_name, id FROM users "
        "WHERE country IN ('AR', 'CH') ORDER BY country DESC, first_name ASC\n"
    )
    header, rows = ok(run(q))
    assert header == ["country", "first_name", "id"]
    assert rows == AR_CH_ORDERED


def test_in_matches_equivalent_or_query():
    in_res = ok(run(
        "SELECT country, first_name, id FROM users "
        "WHERE country IN ('AR', 'CH') ORDER BY country DESC, first_name ASC"
    ))
    or_res = ok(run(
        "SELECT country, first_name, id FROM users "
        "WHERE country = 'AR' OR country = 'CH' ORDER BY country DESC, first_name ASC"
    ))
    assert in_res == or_res


def test_in_integer_list():
    header, rows = ok(run("SELECT id, first_name FROM users WHERE id IN (1, 2) ORDER BY id"))
    assert header == ["id", "first_name"]
    assert rows == rows_of((1, "Rori"), (2, "Darin"))


def test_in_lowercase_keyword():
    header, rows = ok(run(
        "select id from users where country in ('FR', 'DE') order by id"
    ))
    assert header == ["id"]
    assert rows == rows_of((19,), (43,), (46,))


def test_in_single_literal():
    header, rows = ok(run("SELECT first_name FROM users WHERE id IN (3)"))
    assert rows == rows_of(("Sheilah",))


def test_in_combined_with_and_not_parentheses():
    header, rows = ok(run(
        "SELECT id FROM users WHERE (country IN ('AR', 'CH') AND NOT id IN (1, 2, 3)) "
        "AND car = 'Ford' ORDER BY id"
    ))
    assert rows == rows_of((33,), (47,))


def test_in_with_column_alias_order_by():
    header, rows = ok(run(
        "SELECT first_name AS name, country AS c FROM users "
        "WHERE country IN ('CH') ORDER BY name"
    ))
    assert header == ["name", "c"]
    assert rows == rows_of(("Cristabel", "CH"), ("Sheilah", "CH"))
