"""QA round 2 (checkpoint 5) regressions.

1. "[this checkpoint, core] simple dependency": QA looked for a
   `dependency_check` event for version 3 (depends_on [1, 2], status "ok")
   and found none. `validate` already emits it, so the missing event comes from
   applying the migration: the spec requires dependencies to be validated
   before a migration is applied ("Validate dependencies before applying any
   migration"), and that check is reported with the same `dependency_check`
   event the validate command uses.

2. "[checkpoint 1, regression] foreign keys disabled during drop column":
   drop_column rebuilds the table with foreign key enforcement off and has to
   keep every foreign key the table had. If the stored CREATE TABLE contains
   SQL comments (common in hand-written schemas), a comment placed before a
   column or constraint definition makes the foreign key on that definition
   disappear after the rebuild. Foreign key enforcement on the table is then
   lost for good.
"""

import json
import sqlite3


def dmig(version, *ops, depends_on=None, description=None):
    data = {
        "version": version,
        "description": description or f"Migration {version}",
        "operations": list(ops),
    }
    if depends_on is not None:
        data["depends_on"] = depends_on
    return data


def users_op():
    return {"type": "create_table", "table": "users", "columns": [
        {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
        {"name": "email", "type": "TEXT", "not_null": True, "unique": True}]}


def posts_op():
    return {"type": "create_table", "table": "posts", "columns": [
        {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
        {"name": "user_id", "type": "INTEGER", "not_null": True},
        {"name": "title", "type": "TEXT", "not_null": True}]}


def fk_op():
    return {"type": "add_foreign_key", "table": "posts", "name": "fk_posts_user_id",
            "columns": ["user_id"], "references": {"table": "users", "columns": ["id"]}}


def chain():
    return [
        dmig(1, users_op(), description="Create users table"),
        dmig(2, posts_op(), depends_on=[1], description="Create posts table"),
        dmig(3, fk_op(), depends_on=[1, 2], description="Add foreign key"),
    ]


def write_dir(ws, migrations, dirname="migrations"):
    d = ws.path / dirname
    d.mkdir(exist_ok=True)
    for m in migrations:
        (d / f"migration_v{m['version']}.json").write_text(json.dumps(m, indent=2))
    return d


EXPECTED_CHECK = {"event": "dependency_check", "version": 3, "depends_on": [1, 2],
                  "status": "ok"}


def _index(events, pred):
    return next((i for i, e in enumerate(events) if pred(e)), None)


def _assert_check_before_v3_applied(res):
    assert res.returncode == 0, res.stderr
    events = res.events
    check = _index(events, lambda e: e.get("event") == "dependency_check"
                   and e.get("version") == 3)
    assert check is not None, res.stdout
    assert events[check] == EXPECTED_CHECK
    applied = _index(events, lambda e: e.get("event") == "operation_applied"
                     and e.get("version") == 3)
    assert applied is not None, res.stdout
    assert check < applied


# ------------------------------------------------------- simple dependency


def test_qa5r2_simple_dependency_migrate_reports_dependency_check(ws):
    d = write_dir(ws, chain())
    for v in (1, 2):
        r = ws.run("migrate", d / f"migration_v{v}.json", ws.db)
        assert r.returncode == 0, r.stderr
    res = ws.run("migrate", d / "migration_v3.json", ws.db)
    _assert_check_before_v3_applied(res)
    assert ws.applied_versions() == [1, 2, 3]


def test_qa5r2_simple_dependency_migrate_with_dir_reports_dependency_check(ws):
    d = write_dir(ws, chain())
    res = ws.run("migrate", d / "migration_v3.json", ws.db, "--migrations-dir", d)
    _assert_check_before_v3_applied(res)
    assert ws.applied_versions() == [1, 2, 3]


# ------------------------------- checkpoint 1: drop_column keeps foreign keys


def _exec(ws, script):
    con = sqlite3.connect(str(ws.db))
    try:
        con.executescript(script)
        con.commit()
    finally:
        con.close()


def _fks(ws):
    return ws.query('SELECT "table", "from", "to", on_delete '
                    "FROM pragma_foreign_key_list('posts')")


def _assert_fk_enforced(ws):
    con = sqlite3.connect(str(ws.db))
    try:
        con.execute("PRAGMA foreign_keys = ON")
        try:
            con.execute("INSERT INTO posts (id, user_id) VALUES (50, 999)")
            con.commit()
        except sqlite3.IntegrityError:
            return
    finally:
        con.close()
    raise AssertionError("foreign key on posts.user_id is no longer enforced")


def test_qa5r2_drop_column_keeps_column_fk_after_sql_comment(ws):
    _exec(ws, """
        CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE posts (
            id INTEGER PRIMARY KEY, -- surrogate key
            user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
            title TEXT
        );
        INSERT INTO users VALUES (1, 'A');
        INSERT INTO posts VALUES (1, 1, 't');
    """)
    res = ws.migrate(dmig(1, {"type": "drop_column", "table": "posts", "column": "title"}))
    assert res.returncode == 0, res.stderr
    assert ws.query("SELECT id, user_id FROM posts") == [(1, 1)]
    assert _fks(ws) == [("users", "user_id", "id", "CASCADE")]
    _assert_fk_enforced(ws)


def test_qa5r2_drop_column_keeps_table_fk_after_sql_comment(ws):
    _exec(ws, """
        CREATE TABLE users (id INTEGER PRIMARY KEY, name TEXT);
        CREATE TABLE posts (
            id INTEGER PRIMARY KEY,
            user_id INTEGER,
            title TEXT,
            -- every post belongs to a user
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        );
        INSERT INTO users VALUES (1, 'A');
        INSERT INTO posts VALUES (1, 1, 't');
    """)
    res = ws.migrate(dmig(1, {"type": "drop_column", "table": "posts", "column": "title"}))
    assert res.returncode == 0, res.stderr
    assert ws.query("SELECT id, user_id FROM posts") == [(1, 1)]
    assert _fks(ws) == [("users", "user_id", "id", "CASCADE")]
    _assert_fk_enforced(ws)
