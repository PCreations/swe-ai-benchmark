import copy
import sqlite3

import pytest

from conftest import USERS_V1


def assert_ok(res):
    assert res.returncode == 0, f"stdout={res.stdout!r} stderr={res.stderr!r}"


def assert_error(res, *fragments):
    assert res.returncode == 1, f"stdout={res.stdout!r} stderr={res.stderr!r}"
    assert "Error:" in res.stderr
    low = res.stderr.lower()
    for f in fragments:
        assert f.lower() in low, f"expected {f!r} in stderr {res.stderr!r}"


def mig(version, *ops, description="test migration"):
    return {"version": version, "description": description, "operations": list(ops)}


# ---------------------------------------------------------------- create_table


def test_create_table_example_output_and_schema(ws):
    assert not ws.db.exists()
    res = ws.migrate(USERS_V1)
    assert_ok(res)
    assert res.events == [
        {"event": "operation_applied", "type": "create_table", "table": "users", "version": 1},
        {"event": "migration_complete", "version": 1, "operations_count": 1},
    ]
    assert ws.db.exists()
    assert {"users", "_migrations"} <= ws.tables()
    cols = ws.columns("users")
    assert list(cols) == ["id", "email", "name"]
    assert cols["id"]["pk"] == 1
    assert cols["id"]["type"].upper() == "INTEGER"
    assert cols["email"]["notnull"] == 1
    assert cols["name"]["notnull"] == 1


def test_create_table_records_migration(ws):
    assert_ok(ws.migrate(USERS_V1))
    rows = ws.query("SELECT version, description, applied_at FROM _migrations")
    assert len(rows) == 1
    assert rows[0][0] == 1
    assert rows[0][1] == "Create users table"
    assert rows[0][2] is not None


def test_migrations_table_structure(ws):
    assert_ok(ws.migrate(USERS_V1))
    cols = ws.columns("_migrations")
    # Checkpoint 4 extends _migrations with an `operations` JSON column.
    assert set(cols) == {"version", "description", "applied_at", "operations"}
    assert cols["version"]["pk"] == 1


def test_create_table_constraints_enforced(ws):
    assert_ok(ws.migrate(USERS_V1))
    con = ws.connect()
    try:
        con.execute("INSERT INTO users (email, name) VALUES ('a@x', 'A')")
        con.commit()
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO users (email, name) VALUES ('a@x', 'B')")
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO users (email, name) VALUES (NULL, 'B')")
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO users (email, name) VALUES ('b@x', NULL)")
    finally:
        con.close()


def test_auto_increment_uses_autoincrement_keyword(ws):
    assert_ok(ws.migrate(USERS_V1))
    sql = ws.query("SELECT sql FROM sqlite_master WHERE type='table' AND name='users'")[0][0]
    assert "AUTOINCREMENT" in sql.upper()
    con = ws.connect()
    try:
        con.execute("INSERT INTO users (email, name) VALUES ('a@x', 'A')")
        con.execute("INSERT INTO users (email, name) VALUES ('b@x', 'B')")
        con.execute("DELETE FROM users WHERE email='b@x'")
        con.execute("INSERT INTO users (email, name) VALUES ('c@x', 'C')")
        con.commit()
        ids = [r[0] for r in con.execute("SELECT id FROM users ORDER BY id")]
    finally:
        con.close()
    # AUTOINCREMENT never reuses ids
    assert ids == [1, 3]


def test_create_table_all_types_and_defaults(ws):
    res = ws.migrate(
        mig(
            1,
            {
                "type": "create_table",
                "table": "things",
                "columns": [
                    {"name": "id", "type": "INTEGER", "primary_key": True},
                    {"name": "label", "type": "TEXT", "default": "'unnamed'"},
                    {"name": "score", "type": "REAL", "default": "1.5"},
                    {"name": "count", "type": "INTEGER", "default": "0", "not_null": True},
                    {"name": "data", "type": "BLOB"},
                    {"name": "created_at", "type": "TIMESTAMP", "default": "CURRENT_TIMESTAMP"},
                ],
            },
        )
    )
    assert_ok(res)
    cols = ws.columns("things")
    assert [c["type"].upper() for c in cols.values()] == [
        "INTEGER", "TEXT", "REAL", "INTEGER", "BLOB", "TIMESTAMP"
    ]
    con = ws.connect()
    try:
        con.execute("INSERT INTO things (id) VALUES (1)")
        con.commit()
        row = con.execute("SELECT label, score, count, data, created_at FROM things").fetchone()
    finally:
        con.close()
    assert row[0] == "unnamed"
    assert row[1] == 1.5
    assert row[2] == 0
    assert row[3] is None
    assert row[4] is not None


def test_null_default_is_allowed(ws):
    res = ws.migrate(
        mig(
            1,
            {
                "type": "create_table",
                "table": "t",
                "columns": [
                    {"name": "a", "type": "TEXT", "default": None},
                    {"name": "b", "type": "INTEGER"},
                ],
            },
        )
    )
    assert_ok(res)
    assert list(ws.columns("t")) == ["a", "b"]


def test_reserved_word_identifiers_are_quoted(ws):
    res = ws.migrate(
        mig(
            1,
            {
                "type": "create_table",
                "table": "order",
                "columns": [
                    {"name": "select", "type": "INTEGER", "primary_key": True},
                    {"name": "group", "type": "TEXT"},
                    {"name": "where", "type": "TEXT"},
                ],
            },
            {"type": "add_column", "table": "order", "column": {"name": "from", "type": "TEXT"}},
            {"type": "drop_column", "table": "order", "column": "where"},
        )
    )
    assert_ok(res)
    assert "order" in ws.tables()
    assert list(ws.columns("order")) == ["select", "group", "from"]


def test_table_names_are_case_sensitive_in_output(ws):
    res = ws.migrate(
        mig(1, {"type": "create_table", "table": "MyTable",
                "columns": [{"name": "Id", "type": "INTEGER"}]})
    )
    assert_ok(res)
    assert res.events[0] == {
        "event": "operation_applied", "type": "create_table", "table": "MyTable", "version": 1
    }
    assert "MyTable" in ws.tables()
    assert list(ws.columns("MyTable")) == ["Id"]


def test_create_table_already_exists_fails(ws):
    assert_ok(ws.migrate(USERS_V1))
    second = copy.deepcopy(USERS_V1)
    second["version"] = 2
    res = ws.migrate(second)
    assert_error(res, "users", "already exists")
    assert ws.applied_versions() == [1]


def test_create_table_twice_in_same_migration_fails(ws):
    op = USERS_V1["operations"][0]
    res = ws.migrate(mig(1, op, op))
    assert_error(res, "already exists")
    assert 1 not in ws.applied_versions()


# ---------------------------------------------------------------- add_column


def test_add_column_example(ws):
    assert_ok(ws.migrate(USERS_V1))
    con = ws.connect()
    con.execute("INSERT INTO users (email, name) VALUES ('a@x', 'A')")
    con.commit()
    con.close()
    res = ws.migrate(
        {
            "version": 2,
            "description": "Add age column to users",
            "operations": [
                {
                    "type": "add_column",
                    "table": "users",
                    "column": {"name": "age", "type": "INTEGER", "not_null": False, "default": "0"},
                }
            ],
        }
    )
    assert_ok(res)
    assert res.events == [
        {"event": "operation_applied", "type": "add_column", "table": "users",
         "column": "age", "version": 2},
        {"event": "migration_complete", "version": 2, "operations_count": 1},
    ]
    assert list(ws.columns("users")) == ["id", "email", "name", "age"]
    assert ws.query("SELECT email, age FROM users") == [("a@x", 0)]
    assert ws.applied_versions() == [1, 2]


def test_add_column_not_null_with_default(ws):
    assert_ok(ws.migrate(USERS_V1))
    res = ws.migrate(
        mig(2, {"type": "add_column", "table": "users",
                "column": {"name": "status", "type": "TEXT", "not_null": True,
                           "default": "'active'"}})
    )
    assert_ok(res)
    col = ws.columns("users")["status"]
    assert col["notnull"] == 1
    con = ws.connect()
    con.execute("INSERT INTO users (email, name) VALUES ('a@x', 'A')")
    con.commit()
    con.close()
    assert ws.query("SELECT status FROM users") == [("active",)]


def test_add_column_table_missing_fails(ws):
    assert_ok(ws.migrate(USERS_V1))
    res = ws.migrate(
        mig(2, {"type": "add_column", "table": "nonexistent",
                "column": {"name": "x", "type": "TEXT"}})
    )
    assert_error(res, "nonexistent")
    assert ws.applied_versions() == [1]


def test_add_column_already_exists_fails(ws):
    assert_ok(ws.migrate(USERS_V1))
    res = ws.migrate(
        mig(2, {"type": "add_column", "table": "users",
                "column": {"name": "email", "type": "TEXT"}})
    )
    assert_error(res, "email", "already exists")
    assert ws.applied_versions() == [1]


# ---------------------------------------------------------------- multiple ops


def test_multiple_operations_example(ws):
    assert_ok(ws.migrate(USERS_V1))
    res = ws.migrate(
        {
            "version": 3,
            "description": "Create posts table and add user_id to users",
            "operations": [
                {"type": "add_column", "table": "users",
                 "column": {"name": "user_id", "type": "TEXT", "not_null": False}},
                {
                    "type": "create_table",
                    "table": "posts",
                    "columns": [
                        {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
                        {"name": "title", "type": "TEXT", "not_null": True},
                        {"name": "content", "type": "TEXT", "not_null": False},
                        {"name": "created_at", "type": "TIMESTAMP", "default": "CURRENT_TIMESTAMP"},
                    ],
                },
            ],
        }
    )
    assert_ok(res)
    assert res.events == [
        {"event": "operation_applied", "type": "add_column", "table": "users",
         "column": "user_id", "version": 3},
        {"event": "operation_applied", "type": "create_table", "table": "posts", "version": 3},
        {"event": "migration_complete", "version": 3, "operations_count": 2},
    ]
    assert "user_id" in ws.columns("users")
    assert list(ws.columns("posts")) == ["id", "title", "content", "created_at"]


def test_operations_applied_in_order(ws):
    res = ws.migrate(
        mig(
            1,
            {"type": "create_table", "table": "a",
             "columns": [{"name": "id", "type": "INTEGER", "primary_key": True}]},
            {"type": "add_column", "table": "a", "column": {"name": "x", "type": "TEXT"}},
            {"type": "add_column", "table": "a", "column": {"name": "y", "type": "REAL"}},
            {"type": "drop_column", "table": "a", "column": "x"},
        )
    )
    assert_ok(res)
    assert [(e.get("type"), e.get("column")) for e in res.events[:-1]] == [
        ("create_table", None), ("add_column", "x"), ("add_column", "y"), ("drop_column", "x")
    ]
    assert res.events[-1] == {"event": "migration_complete", "version": 1, "operations_count": 4}
    assert list(ws.columns("a")) == ["id", "y"]


# ---------------------------------------------------------------- drop_column


def _setup_users_with_data(ws):
    assert_ok(ws.migrate(USERS_V1))
    assert_ok(ws.migrate(mig(2, {"type": "add_column", "table": "users",
                                 "column": {"name": "user_id", "type": "TEXT"}})))
    con = ws.connect()
    con.execute("INSERT INTO users (email, name, user_id) VALUES ('a@x', 'Alice', 'u1')")
    con.execute("INSERT INTO users (email, name, user_id) VALUES ('b@x', 'Bob', 'u2')")
    con.commit()
    con.close()


def test_drop_column_example_preserves_data(ws):
    _setup_users_with_data(ws)
    res = ws.migrate(
        {
            "version": 4,
            "description": "Remove user_id from users",
            "operations": [{"type": "drop_column", "table": "users", "column": "user_id"}],
        }
    )
    assert_ok(res)
    assert res.events == [
        {"event": "operation_applied", "type": "drop_column", "table": "users",
         "column": "user_id", "version": 4},
        {"event": "migration_complete", "version": 4, "operations_count": 1},
    ]
    assert list(ws.columns("users")) == ["id", "email", "name"]
    assert ws.query("SELECT id, email, name FROM users ORDER BY id") == [
        (1, "a@x", "Alice"), (2, "b@x", "Bob")
    ]
    assert ws.applied_versions() == [1, 2, 4]
    # no leftover temporary tables
    assert ws.tables() - {"sqlite_sequence"} == {"users", "_migrations"}


def test_drop_column_keeps_remaining_constraints(ws):
    _setup_users_with_data(ws)
    assert_ok(ws.migrate(mig(3, {"type": "drop_column", "table": "users", "column": "user_id"})))
    cols = ws.columns("users")
    assert cols["id"]["pk"] == 1
    assert cols["email"]["notnull"] == 1
    con = ws.connect()
    try:
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO users (email, name) VALUES ('a@x', 'Dup')")
        con.execute("INSERT INTO users (email, name) VALUES ('c@x', 'Carol')")
        con.commit()
        assert con.execute("SELECT id FROM users WHERE email='c@x'").fetchone()[0] == 3
    finally:
        con.close()


def test_drop_column_preserves_defaults(ws):
    res = ws.migrate(
        mig(1, {"type": "create_table", "table": "t", "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True},
            {"name": "label", "type": "TEXT", "default": "'none'"},
            {"name": "junk", "type": "TEXT"},
        ]})
    )
    assert_ok(res)
    assert_ok(ws.migrate(mig(2, {"type": "drop_column", "table": "t", "column": "junk"})))
    con = ws.connect()
    con.execute("INSERT INTO t (id) VALUES (7)")
    con.commit()
    con.close()
    assert ws.query("SELECT id, label FROM t") == [(7, "none")]


def test_drop_column_table_missing_fails(ws):
    assert_ok(ws.migrate(USERS_V1))
    res = ws.migrate(mig(2, {"type": "drop_column", "table": "nonexistent", "column": "x"}))
    assert_error(res, "nonexistent")
    assert ws.applied_versions() == [1]


def test_drop_column_missing_column_fails(ws):
    assert_ok(ws.migrate(USERS_V1))
    res = ws.migrate(mig(2, {"type": "drop_column", "table": "users", "column": "ghost"}))
    assert_error(res, "ghost")
    assert ws.applied_versions() == [1]


def test_drop_primary_key_column_fails(ws):
    assert_ok(ws.migrate(USERS_V1))
    res = ws.migrate(mig(2, {"type": "drop_column", "table": "users", "column": "id"}))
    assert_error(res)
    assert "id" in ws.columns("users")
    assert ws.applied_versions() == [1]


def test_drop_only_column_fails(ws):
    assert_ok(ws.migrate(mig(1, {"type": "create_table", "table": "solo",
                                 "columns": [{"name": "only", "type": "TEXT"}]})))
    res = ws.migrate(mig(2, {"type": "drop_column", "table": "solo", "column": "only"}))
    assert_error(res)
    assert list(ws.columns("solo")) == ["only"]
    assert ws.applied_versions() == [1]


# ---------------------------------------------------------------- tracking


def test_already_applied_migration_is_skipped(ws):
    assert_ok(ws.migrate(USERS_V1))
    res = ws.migrate(USERS_V1)
    assert res.returncode == 0, res.stderr
    assert res.events == [{"event": "migration_skipped", "version": 1, "reason": "already_applied"}]
    assert "Warning: Migration version 1 already applied, skipping" in res.stderr
    assert ws.applied_versions() == [1]


def test_skip_does_not_run_operations(ws):
    assert_ok(ws.migrate(USERS_V1))
    # Same version, different (would-fail) content must be skipped, not executed
    res = ws.migrate(mig(1, {"type": "drop_column", "table": "nope", "column": "x"}))
    assert res.returncode == 0, res.stderr
    assert res.events == [{"event": "migration_skipped", "version": 1, "reason": "already_applied"}]
    assert "Warning: Migration version 1 already applied, skipping" in res.stderr


def test_versions_can_be_applied_out_of_order(ws):
    assert_ok(ws.migrate(mig(5, {"type": "create_table", "table": "a",
                                 "columns": [{"name": "x", "type": "TEXT"}]})))
    assert_ok(ws.migrate(mig(2, {"type": "create_table", "table": "b",
                                 "columns": [{"name": "x", "type": "TEXT"}]})))
    assert ws.applied_versions() == [2, 5]


def test_existing_database_file_is_used(ws):
    con = ws.connect()
    con.execute("CREATE TABLE legacy (v TEXT)")
    con.execute("INSERT INTO legacy VALUES ('keep')")
    con.commit()
    con.close()
    res = ws.migrate(mig(1, {"type": "add_column", "table": "legacy",
                             "column": {"name": "w", "type": "INTEGER", "default": "5"}}))
    assert_ok(res)
    assert ws.query("SELECT v, w FROM legacy") == [("keep", 5)]
    assert ws.applied_versions() == [1]


def test_failed_migration_not_recorded_and_can_be_retried(ws):
    res = ws.migrate(mig(1, {"type": "add_column", "table": "missing",
                             "column": {"name": "x", "type": "TEXT"}}))
    assert_error(res)
    assert ws.applied_versions() == []
    res = ws.migrate(USERS_V1)
    assert_ok(res)
    assert res.events[-1] == {"event": "migration_complete", "version": 1, "operations_count": 1}


# ---------------------------------------------------------------- file / schema errors


def test_missing_migration_file(ws):
    res = ws.run("migrate", ws.path / "does_not_exist.json", ws.db)
    assert_error(res, "not found")


def test_invalid_json(ws):
    p = ws.write_migration("{not valid json")
    res = ws.run("migrate", p, ws.db)
    assert_error(res)


def test_missing_operations_field(ws):
    res = ws.migrate({"version": 1, "description": "x"})
    assert_error(res, "invalid migration schema", "operations")


@pytest.mark.parametrize(
    "data",
    [
        pytest.param({"description": "x", "operations": []}, id="missing-version"),
        pytest.param({"version": 1, "operations": []}, id="missing-description"),
        pytest.param({"version": 0, "description": "x", "operations": []}, id="zero-version"),
        pytest.param({"version": -3, "description": "x", "operations": []}, id="negative-version"),
        pytest.param({"version": "1", "description": "x", "operations": []}, id="string-version"),
        pytest.param({"version": 1.5, "description": "x", "operations": []}, id="float-version"),
        pytest.param({"version": 1, "description": "x", "operations": {}}, id="operations-not-list"),
        pytest.param([1, 2], id="top-level-not-object"),
        pytest.param(mig(1, {"type": "rename_universe", "table": "t"}), id="unknown-op-type"),
        pytest.param(mig(1, {"table": "t", "columns": []}), id="missing-op-type"),
        pytest.param(mig(1, {"type": "create_table",
                             "columns": [{"name": "a", "type": "TEXT"}]}), id="create-missing-table"),
        pytest.param(mig(1, {"type": "create_table", "table": "t"}), id="create-missing-columns"),
        pytest.param(mig(1, {"type": "create_table", "table": "t",
                             "columns": [{"type": "TEXT"}]}), id="column-missing-name"),
        pytest.param(mig(1, {"type": "create_table", "table": "t",
                             "columns": [{"name": "a"}]}), id="column-missing-type"),
        pytest.param(mig(1, {"type": "create_table", "table": "t",
                             "columns": [{"name": "a", "type": "VARCHAR"}]}), id="column-bad-type"),
        pytest.param(mig(1, {"type": "create_table", "table": "1bad",
                             "columns": [{"name": "a", "type": "TEXT"}]}), id="bad-table-name"),
        pytest.param(mig(1, {"type": "create_table", "table": "t; DROP TABLE x",
                             "columns": [{"name": "a", "type": "TEXT"}]}), id="injection-table-name"),
        pytest.param(mig(1, {"type": "create_table", "table": "t",
                             "columns": [{"name": "a-b", "type": "TEXT"}]}), id="bad-column-name"),
        pytest.param(mig(1, {"type": "create_table", "table": "t", "columns": [
            {"name": "a", "type": "INTEGER", "primary_key": True},
            {"name": "b", "type": "INTEGER", "primary_key": True},
        ]}), id="two-primary-keys"),
        pytest.param(mig(1, {"type": "create_table", "table": "t", "columns": [
            {"name": "a", "type": "TEXT", "primary_key": True, "auto_increment": True},
        ]}), id="autoincrement-text"),
        pytest.param(mig(1, {"type": "create_table", "table": "t", "columns": [
            {"name": "a", "type": "INTEGER", "auto_increment": True},
        ]}), id="autoincrement-without-pk"),
        pytest.param(mig(1, {"type": "add_column", "table": "t"}), id="add-missing-column"),
        pytest.param(mig(1, {"type": "drop_column", "table": "t"}), id="drop-missing-column"),
    ],
)
def test_invalid_schema_rejected(ws, data):
    res = ws.migrate(data)
    assert_error(res)
    if ws.db.exists():
        assert ws.applied_versions() == []
        assert ws.tables() - {"_migrations", "sqlite_sequence"} == set()
