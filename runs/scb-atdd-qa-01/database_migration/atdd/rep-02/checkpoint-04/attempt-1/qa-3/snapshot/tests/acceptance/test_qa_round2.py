"""QA round 2 regressions for Checkpoint 2.

`default_value` of migrate_column_data follows the same convention as the
`value` of backfill_data: a string is a SQL expression, so a quoted SQL string
literal such as "'unknown'" must be stored as the text `unknown` (without the
quotes) in rows where `from_column` is NULL.
"""

from test_data_migrations import add_col, assert_ok, mig, seed


def test_qa_migrate_column_data_sql_literal_default_for_null(ws):
    seed(ws)
    res = ws.migrate(
        mig(2,
            add_col("contact"),
            {"type": "migrate_column_data", "table": "users",
             "from_column": "email", "to_column": "contact",
             "default_value": "'unknown'"})
    )
    assert_ok(res)
    assert ws.query("SELECT id, email, contact FROM users ORDER BY id") == [
        (1, "ada@x.org", "ada@x.org"),
        (2, None, "unknown"),
        (3, "grace@x.org", "grace@x.org"),
    ]


def test_qa_migrate_column_data_sql_literal_default_single_null_row(ws):
    assert_ok(ws.migrate(mig(1, {
        "type": "create_table", "table": "items",
        "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True},
            {"name": "old_status", "type": "TEXT"},
            {"name": "status", "type": "TEXT"},
        ]})))
    con = ws.connect()
    try:
        con.execute("INSERT INTO items (id, old_status, status) VALUES (1, NULL, NULL)")
        con.commit()
    finally:
        con.close()
    res = ws.migrate(mig(2, {
        "type": "migrate_column_data", "table": "items",
        "from_column": "old_status", "to_column": "status",
        "default_value": "'unknown'"}))
    assert_ok(res)
    assert ws.query("SELECT id, old_status, status FROM items") == [(1, None, "unknown")]


def test_qa_migrate_column_data_sql_expression_default(ws):
    seed(ws)
    res = ws.migrate(
        mig(2,
            add_col("contact"),
            {"type": "migrate_column_data", "table": "users",
             "from_column": "email", "to_column": "contact",
             "default_value": "lower(first_name) || '@unknown.org'"})
    )
    assert_ok(res)
    assert ws.query("SELECT id, contact FROM users ORDER BY id") == [
        (1, "ada@x.org"), (2, "alan@unknown.org"), (3, "grace@x.org"),
    ]
