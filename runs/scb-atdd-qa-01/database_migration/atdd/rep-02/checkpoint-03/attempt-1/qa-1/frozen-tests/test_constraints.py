"""Acceptance tests for Checkpoint 3: foreign keys, indexes and check constraints."""

import sqlite3

import pytest

from test_data_migrations import assert_error, assert_ok, mig


# ------------------------------------------------------------------ helpers


def users_table():
    return {
        "type": "create_table",
        "table": "users",
        "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
            {"name": "email", "type": "TEXT", "not_null": True, "unique": True},
            {"name": "name", "type": "TEXT", "not_null": True},
            {"name": "age", "type": "INTEGER"},
        ],
    }


def posts_table():
    return {
        "type": "create_table",
        "table": "posts",
        "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
            {"name": "user_id", "type": "INTEGER", "not_null": True},
            {"name": "title", "type": "TEXT", "not_null": True},
            {"name": "content", "type": "TEXT", "not_null": False},
            {"name": "created_at", "type": "TIMESTAMP"},
        ],
    }


def fk_posts_user(**extra):
    op = {
        "type": "add_foreign_key",
        "table": "posts",
        "name": "fk_posts_user_id",
        "columns": ["user_id"],
        "references": {"table": "users", "columns": ["id"]},
    }
    op.update(extra)
    return op


def exec_sql(ws, *statements, fk=True):
    con = ws.connect()
    try:
        if fk:
            con.execute("PRAGMA foreign_keys = ON")
        for st in statements:
            if isinstance(st, tuple):
                con.execute(*st)
            else:
                con.execute(st)
        con.commit()
    finally:
        con.close()


def seed_users(ws):
    assert_ok(ws.migrate(mig(1, users_table())))
    exec_sql(
        ws,
        "INSERT INTO users (id, email, name, age) VALUES (1, 'a@x.org', 'Ada', 36)",
        "INSERT INTO users (id, email, name, age) VALUES (2, 'b@x.org', 'Bob', 41)",
    )


def seed_users_posts(ws):
    seed_users(ws)
    assert_ok(ws.migrate(mig(2, posts_table())))
    exec_sql(
        ws,
        "INSERT INTO posts (id, user_id, title, content) VALUES (10, 1, 'P1', 'c1')",
        "INSERT INTO posts (id, user_id, title, content) VALUES (11, 2, 'P2', NULL)",
    )


def fk_list(ws, table):
    return ws.query(
        "SELECT \"table\", \"from\", \"to\", on_update, on_delete, id, seq "
        "FROM pragma_foreign_key_list(?) ORDER BY id, seq",
        (table,),
    )


def index_names(ws):
    return {r[0] for r in ws.query("SELECT name FROM sqlite_master WHERE type='index'")}


def index_info(ws, name):
    return [r[0] for r in ws.query("SELECT name FROM pragma_index_info(?) ORDER BY seqno", (name,))]


def index_unique(ws, table, name):
    rows = ws.query("SELECT \"unique\" FROM pragma_index_list(?) WHERE name = ?", (table, name))
    assert rows, f"index {name} not found on {table}"
    return rows[0][0]


def insert_fails(ws, sql, fk=True):
    with pytest.raises(sqlite3.IntegrityError):
        exec_sql(ws, sql, fk=fk)


def ops_events(res):
    return [e for e in res.events if e.get("event") == "operation_applied"]


# --------------------------------------------------------------- add_foreign_key


def test_example1_create_table_and_add_foreign_key(ws):
    assert_ok(ws.migrate(mig(1, users_table())))
    res = ws.migrate(mig(6, posts_table(), fk_posts_user(on_delete="CASCADE"),
                         description="Create posts table with foreign key to users"))
    assert_ok(res)
    assert res.events == [
        {"event": "operation_applied", "type": "create_table", "table": "posts", "version": 6},
        {"event": "operation_applied", "type": "add_foreign_key", "table": "posts",
         "name": "fk_posts_user_id", "version": 6},
        {"event": "migration_complete", "version": 6, "operations_count": 2},
    ]
    fks = fk_list(ws, "posts")
    assert len(fks) == 1
    ref_table, frm, to, on_update, on_delete, _, _ = fks[0]
    assert (ref_table, frm, to) == ("users", "user_id", "id")
    assert on_delete == "CASCADE"
    assert ws.applied_versions() == [1, 6]


def test_foreign_key_actions_recorded(ws):
    assert_ok(ws.migrate(mig(1, users_table(), posts_table())))
    assert_ok(ws.migrate(mig(2, fk_posts_user(on_delete="SET NULL", on_update="RESTRICT"))))
    fks = fk_list(ws, "posts")
    assert len(fks) == 1
    assert fks[0][3] == "RESTRICT"
    assert fks[0][4] == "SET NULL"


def test_foreign_key_default_action_is_no_action(ws):
    assert_ok(ws.migrate(mig(1, users_table(), posts_table(), fk_posts_user())))
    fks = fk_list(ws, "posts")
    assert len(fks) == 1
    assert fks[0][3] == "NO ACTION"
    assert fks[0][4] == "NO ACTION"


def test_foreign_key_enforced_on_insert(ws):
    seed_users(ws)
    assert_ok(ws.migrate(mig(2, posts_table(), fk_posts_user(on_delete="CASCADE"))))
    exec_sql(ws, "INSERT INTO posts (id, user_id, title) VALUES (1, 1, 'ok')")
    insert_fails(ws, "INSERT INTO posts (id, user_id, title) VALUES (2, 999, 'bad')")
    assert ws.query("SELECT id FROM posts ORDER BY id") == [(1,)]


def test_foreign_key_cascade_delete(ws):
    seed_users(ws)
    assert_ok(ws.migrate(mig(2, posts_table(), fk_posts_user(on_delete="CASCADE"))))
    exec_sql(
        ws,
        "INSERT INTO posts (id, user_id, title) VALUES (1, 1, 'a')",
        "INSERT INTO posts (id, user_id, title) VALUES (2, 2, 'b')",
        "DELETE FROM users WHERE id = 1",
    )
    assert ws.query("SELECT id, user_id FROM posts ORDER BY id") == [(2, 2)]


def test_add_foreign_key_to_table_with_valid_data_preserves_rows(ws):
    seed_users_posts(ws)
    res = ws.migrate(mig(3, fk_posts_user(on_delete="CASCADE")))
    assert_ok(res)
    assert ops_events(res) == [
        {"event": "operation_applied", "type": "add_foreign_key", "table": "posts",
         "name": "fk_posts_user_id", "version": 3},
    ]
    assert ws.query("SELECT id, user_id, title, content FROM posts ORDER BY id") == [
        (10, 1, "P1", "c1"), (11, 2, "P2", None),
    ]
    assert len(fk_list(ws, "posts")) == 1
    insert_fails(ws, "INSERT INTO posts (id, user_id, title) VALUES (12, 77, 'bad')")


def test_add_foreign_key_preserves_existing_indexes(ws):
    seed_users_posts(ws)
    assert_ok(ws.migrate(mig(3, {"type": "create_index", "name": "idx_posts_title",
                                 "table": "posts", "columns": ["title"]})))
    assert_ok(ws.migrate(mig(4, fk_posts_user())))
    assert "idx_posts_title" in index_names(ws)
    assert index_info(ws, "idx_posts_title") == ["title"]


def test_add_foreign_key_violation_with_existing_data(ws):
    seed_users_posts(ws)
    exec_sql(ws, "INSERT INTO posts (id, user_id, title) VALUES (12, 999, 'orphan')", fk=False)
    res = ws.migrate(mig(3, fk_posts_user()))
    assert_error(res, "foreign key violation")
    assert fk_list(ws, "posts") == []
    assert ws.applied_versions() == [1, 2]
    assert ws.query("SELECT id FROM posts ORDER BY id") == [(10,), (11,), (12,)]


def test_add_foreign_key_missing_referenced_table(ws):
    assert_ok(ws.migrate(mig(1, posts_table())))
    res = ws.migrate(mig(2, fk_posts_user()))
    assert_error(res, "users")
    assert fk_list(ws, "posts") == []
    assert ws.applied_versions() == [1]


def test_add_foreign_key_missing_referenced_column(ws):
    assert_ok(ws.migrate(mig(1, users_table(), posts_table())))
    op = fk_posts_user()
    op["references"] = {"table": "users", "columns": ["uid"]}
    res = ws.migrate(mig(2, op))
    assert_error(res, "users.uid", "does not exist")
    assert fk_list(ws, "posts") == []
    assert ws.applied_versions() == [1]


def test_add_foreign_key_missing_local_column(ws):
    assert_ok(ws.migrate(mig(1, users_table(), posts_table())))
    op = fk_posts_user(columns=["author_id"])
    res = ws.migrate(mig(2, op))
    assert_error(res, "author_id")
    assert ws.applied_versions() == [1]


def test_add_foreign_key_missing_table(ws):
    assert_ok(ws.migrate(mig(1, users_table())))
    res = ws.migrate(mig(2, fk_posts_user()))
    assert_error(res, "posts")
    assert ws.applied_versions() == [1]


def test_add_foreign_key_column_count_mismatch(ws):
    assert_ok(ws.migrate(mig(1, users_table(), posts_table())))
    op = fk_posts_user()
    op["references"] = {"table": "users", "columns": ["id", "email"]}
    res = ws.migrate(mig(2, op))
    assert_error(res)
    assert fk_list(ws, "posts") == []
    assert ws.applied_versions() == [1]


def test_add_foreign_key_incompatible_types(ws):
    assert_ok(ws.migrate(mig(1, users_table(), {
        "type": "create_table", "table": "posts",
        "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True},
            {"name": "user_ref", "type": "BLOB"},
        ]})))
    op = fk_posts_user(columns=["user_ref"])
    res = ws.migrate(mig(2, op))
    assert_error(res)
    assert fk_list(ws, "posts") == []
    assert ws.applied_versions() == [1]


def test_add_foreign_key_invalid_action(ws):
    assert_ok(ws.migrate(mig(1, users_table(), posts_table())))
    res = ws.migrate(mig(2, fk_posts_user(on_delete="EXPLODE")))
    assert_error(res)
    assert fk_list(ws, "posts") == []
    assert ws.applied_versions() == [1]


def test_add_foreign_key_duplicate_name_on_table(ws):
    assert_ok(ws.migrate(mig(1, users_table(), posts_table(), fk_posts_user())))
    op = fk_posts_user(columns=["id"])
    res = ws.migrate(mig(2, op))
    assert_error(res, "fk_posts_user_id")
    assert len(fk_list(ws, "posts")) == 1
    assert ws.applied_versions() == [1]


def test_composite_foreign_key(ws):
    assert_ok(ws.migrate(mig(1, {
        "type": "create_table", "table": "parents",
        "columns": [
            {"name": "a", "type": "INTEGER", "not_null": True},
            {"name": "b", "type": "INTEGER", "not_null": True},
            {"name": "label", "type": "TEXT"},
        ]}, {
        "type": "create_index", "name": "idx_parents_ab", "table": "parents",
        "columns": ["a", "b"], "unique": True,
    }, {
        "type": "create_table", "table": "children",
        "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True},
            {"name": "pa", "type": "INTEGER"},
            {"name": "pb", "type": "INTEGER"},
        ]}, {
        "type": "add_foreign_key", "table": "children", "name": "fk_children_parent",
        "columns": ["pa", "pb"],
        "references": {"table": "parents", "columns": ["a", "b"]},
    })))
    fks = fk_list(ws, "children")
    assert [(r[0], r[1], r[2]) for r in fks] == [("parents", "pa", "a"), ("parents", "pb", "b")]
    exec_sql(ws, "INSERT INTO parents (a, b, label) VALUES (1, 2, 'p')",
             "INSERT INTO children (id, pa, pb) VALUES (1, 1, 2)")
    insert_fails(ws, "INSERT INTO children (id, pa, pb) VALUES (2, 2, 1)")


def test_example4_comments_with_foreign_keys_and_indexes(ws):
    assert_ok(ws.migrate(mig(1, users_table(), posts_table())))
    res = ws.migrate(mig(
        9,
        {
            "type": "create_table", "table": "comments",
            "columns": [
                {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
                {"name": "post_id", "type": "INTEGER", "not_null": True},
                {"name": "user_id", "type": "INTEGER", "not_null": True},
                {"name": "content", "type": "TEXT", "not_null": True},
                {"name": "created_at", "type": "TIMESTAMP", "default": "CURRENT_TIMESTAMP"},
            ],
        },
        {"type": "add_foreign_key", "table": "comments", "name": "fk_comments_post_id",
         "columns": ["post_id"], "references": {"table": "posts", "columns": ["id"]},
         "on_delete": "CASCADE"},
        {"type": "add_foreign_key", "table": "comments", "name": "fk_comments_user_id",
         "columns": ["user_id"], "references": {"table": "users", "columns": ["id"]},
         "on_delete": "CASCADE"},
        {"type": "create_index", "name": "idx_comments_post_id", "table": "comments",
         "columns": ["post_id"], "unique": False},
        {"type": "create_index", "name": "idx_comments_user_id", "table": "comments",
         "columns": ["user_id"], "unique": False},
        description="Add comments table with foreign keys and indexes",
    ))
    assert_ok(res)
    assert res.events == [
        {"event": "operation_applied", "type": "create_table", "table": "comments", "version": 9},
        {"event": "operation_applied", "type": "add_foreign_key", "table": "comments",
         "name": "fk_comments_post_id", "version": 9},
        {"event": "operation_applied", "type": "add_foreign_key", "table": "comments",
         "name": "fk_comments_user_id", "version": 9},
        {"event": "operation_applied", "type": "create_index", "name": "idx_comments_post_id",
         "table": "comments", "version": 9},
        {"event": "operation_applied", "type": "create_index", "name": "idx_comments_user_id",
         "table": "comments", "version": 9},
        {"event": "migration_complete", "version": 9, "operations_count": 5},
    ]
    fks = {(r[0], r[1], r[2], r[4]) for r in fk_list(ws, "comments")}
    assert fks == {("posts", "post_id", "id", "CASCADE"), ("users", "user_id", "id", "CASCADE")}
    assert {"idx_comments_post_id", "idx_comments_user_id"} <= index_names(ws)
    assert index_info(ws, "idx_comments_post_id") == ["post_id"]
    assert index_info(ws, "idx_comments_user_id") == ["user_id"]


# -------------------------------------------------------------- drop_foreign_key


def test_example5_drop_foreign_key(ws):
    seed_users_posts(ws)
    assert_ok(ws.migrate(mig(3, fk_posts_user(on_delete="CASCADE"))))
    res = ws.migrate(mig(10, {"type": "drop_foreign_key", "table": "posts",
                              "name": "fk_posts_user_id"},
                         description="Remove foreign key constraint"))
    assert_ok(res)
    assert res.events == [
        {"event": "operation_applied", "type": "drop_foreign_key", "table": "posts",
         "name": "fk_posts_user_id", "version": 10},
        {"event": "migration_complete", "version": 10, "operations_count": 1},
    ]
    assert fk_list(ws, "posts") == []
    assert ws.query("SELECT id, user_id, title, content FROM posts ORDER BY id") == [
        (10, 1, "P1", "c1"), (11, 2, "P2", None),
    ]
    # No longer enforced
    exec_sql(ws, "INSERT INTO posts (id, user_id, title) VALUES (12, 999, 'free')")
    assert ws.query("SELECT user_id FROM posts WHERE id = 12") == [(999,)]


def test_drop_foreign_key_keeps_other_foreign_keys_indexes_and_columns(ws):
    seed_users_posts(ws)
    assert_ok(ws.migrate(mig(3, {
        "type": "create_table", "table": "comments",
        "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
            {"name": "post_id", "type": "INTEGER", "not_null": True},
            {"name": "user_id", "type": "INTEGER", "not_null": True},
            {"name": "body", "type": "TEXT", "default": "'empty'"},
        ]},
        {"type": "add_foreign_key", "table": "comments", "name": "fk_comments_post_id",
         "columns": ["post_id"], "references": {"table": "posts", "columns": ["id"]},
         "on_delete": "CASCADE"},
        {"type": "add_foreign_key", "table": "comments", "name": "fk_comments_user_id",
         "columns": ["user_id"], "references": {"table": "users", "columns": ["id"]}},
        {"type": "create_index", "name": "idx_comments_post_id", "table": "comments",
         "columns": ["post_id"]},
    )))
    exec_sql(ws, "INSERT INTO comments (id, post_id, user_id) VALUES (1, 10, 2)")
    res = ws.migrate(mig(4, {"type": "drop_foreign_key", "table": "comments",
                             "name": "fk_comments_user_id"}))
    assert_ok(res)
    fks = fk_list(ws, "comments")
    assert [(r[0], r[1], r[2], r[4]) for r in fks] == [("posts", "post_id", "id", "CASCADE")]
    assert "idx_comments_post_id" in index_names(ws)
    assert ws.query("SELECT id, post_id, user_id, body FROM comments") == [(1, 10, 2, "empty")]
    cols = ws.columns("comments")
    assert cols["post_id"]["notnull"] == 1
    assert cols["id"]["pk"] == 1
    # the remaining fk can still be dropped by name
    assert_ok(ws.migrate(mig(5, {"type": "drop_foreign_key", "table": "comments",
                                 "name": "fk_comments_post_id"})))
    assert fk_list(ws, "comments") == []


def test_drop_foreign_key_missing_constraint(ws):
    assert_ok(ws.migrate(mig(1, users_table(), posts_table())))
    res = ws.migrate(mig(2, {"type": "drop_foreign_key", "table": "posts",
                             "name": "fk_nope"}))
    assert_error(res, "fk_nope")
    assert ws.applied_versions() == [1]


def test_drop_foreign_key_missing_table(ws):
    assert_ok(ws.migrate(mig(1, users_table())))
    res = ws.migrate(mig(2, {"type": "drop_foreign_key", "table": "posts",
                             "name": "fk_posts_user_id"}))
    assert_error(res, "posts")
    assert ws.applied_versions() == [1]


# ------------------------------------------------------------------ create_index


def test_example2_composite_index(ws):
    assert_ok(ws.migrate(mig(1, users_table(), posts_table())))
    res = ws.migrate(mig(7, {"type": "create_index", "name": "idx_posts_user_created",
                             "table": "posts", "columns": ["user_id", "created_at"],
                             "unique": False},
                         description="Add index for user posts queries"))
    assert_ok(res)
    assert res.events == [
        {"event": "operation_applied", "type": "create_index", "name": "idx_posts_user_created",
         "table": "posts", "version": 7},
        {"event": "migration_complete", "version": 7, "operations_count": 1},
    ]
    assert index_info(ws, "idx_posts_user_created") == ["user_id", "created_at"]
    assert index_unique(ws, "posts", "idx_posts_user_created") == 0


def test_create_index_unique_defaults_to_false(ws):
    assert_ok(ws.migrate(mig(1, users_table(), posts_table())))
    assert_ok(ws.migrate(mig(2, {"type": "create_index", "name": "idx_posts_title",
                                 "table": "posts", "columns": ["title"]})))
    assert index_unique(ws, "posts", "idx_posts_title") == 0
    exec_sql(ws, "INSERT INTO posts (user_id, title) VALUES (1, 'same')",
             "INSERT INTO posts (user_id, title) VALUES (2, 'same')", fk=False)


def test_unique_index_enforces_uniqueness(ws):
    assert_ok(ws.migrate(mig(1, users_table(), posts_table())))
    assert_ok(ws.migrate(mig(2, {"type": "create_index", "name": "idx_posts_title_u",
                                 "table": "posts", "columns": ["title"], "unique": True})))
    assert index_unique(ws, "posts", "idx_posts_title_u") == 1
    exec_sql(ws, "INSERT INTO posts (user_id, title) VALUES (1, 'same')", fk=False)
    insert_fails(ws, "INSERT INTO posts (user_id, title) VALUES (2, 'same')", fk=False)


def test_unique_index_on_duplicate_data_fails_and_rolls_back(ws):
    seed_users_posts(ws)
    exec_sql(ws, "INSERT INTO posts (id, user_id, title) VALUES (12, 1, 'P1')")
    res = ws.migrate(mig(3, {"type": "create_index", "name": "idx_posts_title_u",
                             "table": "posts", "columns": ["title"], "unique": True}))
    assert_error(res)
    assert "idx_posts_title_u" not in index_names(ws)
    assert ws.applied_versions() == [1, 2]


def test_create_index_on_existing_data(ws):
    seed_users_posts(ws)
    assert_ok(ws.migrate(mig(3, {"type": "create_index", "name": "idx_posts_user",
                                 "table": "posts", "columns": ["user_id"]})))
    assert index_info(ws, "idx_posts_user") == ["user_id"]
    assert ws.query("SELECT COUNT(*) FROM posts") == [(2,)]


def test_duplicate_index_name_error(ws):
    assert_ok(ws.migrate(mig(1, users_table(), posts_table(), {
        "type": "create_index", "name": "idx_users_email", "table": "users",
        "columns": ["email"]})))
    res = ws.migrate(mig(2, {
        "type": "create_table", "table": "tags",
        "columns": [{"name": "id", "type": "INTEGER", "primary_key": True},
                    {"name": "email", "type": "TEXT"}]},
        {"type": "create_index", "name": "idx_users_email", "table": "posts",
         "columns": ["title"]}))
    assert_error(res, "index 'idx_users_email' already exists")
    assert "tags" not in ws.tables()
    assert index_info(ws, "idx_users_email") == ["email"]
    assert ws.applied_versions() == [1]


def test_create_index_missing_column(ws):
    assert_ok(ws.migrate(mig(1, users_table())))
    res = ws.migrate(mig(2, {"type": "create_index", "name": "idx_users_x",
                             "table": "users", "columns": ["nickname"]}))
    assert_error(res, "nickname")
    assert "idx_users_x" not in index_names(ws)
    assert ws.applied_versions() == [1]


def test_create_index_missing_table(ws):
    assert_ok(ws.migrate(mig(1, users_table())))
    res = ws.migrate(mig(2, {"type": "create_index", "name": "idx_ghost",
                             "table": "ghosts", "columns": ["id"]}))
    assert_error(res, "ghosts")
    assert ws.applied_versions() == [1]


# -------------------------------------------------------------------- drop_index


def test_drop_index(ws):
    assert_ok(ws.migrate(mig(1, users_table(), {
        "type": "create_index", "name": "idx_users_name", "table": "users",
        "columns": ["name"]})))
    assert "idx_users_name" in index_names(ws)
    res = ws.migrate(mig(2, {"type": "drop_index", "name": "idx_users_name"}))
    assert_ok(res)
    ops = ops_events(res)
    assert len(ops) == 1
    assert ops[0]["type"] == "drop_index"
    assert ops[0]["name"] == "idx_users_name"
    assert ops[0]["version"] == 2
    assert res.events[-1] == {"event": "migration_complete", "version": 2, "operations_count": 1}
    assert "idx_users_name" not in index_names(ws)


def test_drop_missing_index_error(ws):
    assert_ok(ws.migrate(mig(1, users_table())))
    res = ws.migrate(mig(2, {"type": "drop_index", "name": "idx_nope"}))
    assert_error(res, "idx_nope")
    assert ws.applied_versions() == [1]


def test_drop_index_then_recreate_same_name(ws):
    assert_ok(ws.migrate(mig(1, users_table(), {
        "type": "create_index", "name": "idx_users_name", "table": "users",
        "columns": ["name"]})))
    assert_ok(ws.migrate(mig(2, {"type": "drop_index", "name": "idx_users_name"},
                             {"type": "create_index", "name": "idx_users_name",
                              "table": "users", "columns": ["name", "age"]})))
    assert index_info(ws, "idx_users_name") == ["name", "age"]


# ---------------------------------------------------------- add_check_constraint


def chk_age():
    return {"type": "add_check_constraint", "table": "users", "name": "chk_users_age",
            "expression": "age >= 0 AND age <= 150"}


def test_example3_add_check_constraint(ws):
    seed_users(ws)
    res = ws.migrate(mig(8, chk_age(), description="Add age validation constraint"))
    assert_ok(res)
    assert res.events == [
        {"event": "operation_applied", "type": "add_check_constraint", "table": "users",
         "name": "chk_users_age", "version": 8},
        {"event": "migration_complete", "version": 8, "operations_count": 1},
    ]
    assert ws.query("SELECT id, email, name, age FROM users ORDER BY id") == [
        (1, "a@x.org", "Ada", 36), (2, "b@x.org", "Bob", 41),
    ]
    insert_fails(ws, "INSERT INTO users (email, name, age) VALUES ('c@x.org', 'C', 200)")
    insert_fails(ws, "UPDATE users SET age = -1 WHERE id = 1")
    exec_sql(ws, "INSERT INTO users (email, name, age) VALUES ('d@x.org', 'D', 150)")


def test_add_check_constraint_preserves_schema(ws):
    seed_users(ws)
    assert_ok(ws.migrate(mig(2, {"type": "create_index", "name": "idx_users_name",
                                 "table": "users", "columns": ["name"]})))
    before = ws.columns("users")
    assert_ok(ws.migrate(mig(3, chk_age())))
    after = ws.columns("users")
    assert {k: (v["notnull"], v["pk"]) for k, v in after.items()} == \
        {k: (v["notnull"], v["pk"]) for k, v in before.items()}
    assert "idx_users_name" in index_names(ws)
    # column-level UNIQUE preserved
    insert_fails(ws, "INSERT INTO users (email, name, age) VALUES ('a@x.org', 'dup', 1)")


def test_add_check_constraint_keeps_referencing_rows(ws):
    """Recreating a referenced table must not cascade-delete dependent rows."""
    seed_users_posts(ws)
    assert_ok(ws.migrate(mig(3, fk_posts_user(on_delete="CASCADE"))))
    assert_ok(ws.migrate(mig(4, chk_age())))
    assert ws.query("SELECT id, user_id FROM posts ORDER BY id") == [(10, 1), (11, 2)]
    fks = fk_list(ws, "posts")
    assert [(r[0], r[1], r[2]) for r in fks] == [("users", "user_id", "id")]
    insert_fails(ws, "INSERT INTO posts (id, user_id, title) VALUES (20, 999, 'bad')")


def test_add_check_constraint_violated_by_existing_data(ws):
    seed_users(ws)
    exec_sql(ws, "INSERT INTO users (id, email, name, age) VALUES (3, 'c@x.org', 'Old', 200)")
    res = ws.migrate(mig(2, chk_age()))
    assert_error(res, "check constraint")
    assert ws.applied_versions() == [1]
    assert ws.query("SELECT id, age FROM users ORDER BY id") == [(1, 36), (2, 41), (3, 200)]
    # constraint not applied
    exec_sql(ws, "INSERT INTO users (email, name, age) VALUES ('z@x.org', 'Z', 999)")


def test_add_check_constraint_duplicate_name(ws):
    seed_users(ws)
    assert_ok(ws.migrate(mig(2, chk_age())))
    res = ws.migrate(mig(3, {"type": "add_check_constraint", "table": "users",
                             "name": "chk_users_age", "expression": "age < 100"}))
    assert_error(res, "chk_users_age")
    assert ws.applied_versions() == [1, 2]


def test_add_check_constraint_missing_table(ws):
    assert_ok(ws.migrate(mig(1, users_table())))
    res = ws.migrate(mig(2, {"type": "add_check_constraint", "table": "ghosts",
                             "name": "chk_x", "expression": "1"}))
    assert_error(res, "ghosts")
    assert ws.applied_versions() == [1]


def test_multiple_check_constraints(ws):
    seed_users(ws)
    assert_ok(ws.migrate(mig(2, chk_age(), {
        "type": "add_check_constraint", "table": "users", "name": "chk_users_name",
        "expression": "length(name) > 0"})))
    insert_fails(ws, "INSERT INTO users (email, name, age) VALUES ('e@x.org', '', 5)")
    insert_fails(ws, "INSERT INTO users (email, name, age) VALUES ('e@x.org', 'E', 500)")


def test_check_constraint_rollback_on_later_failure(ws):
    seed_users(ws)
    res = ws.migrate(mig(2, chk_age(), {"type": "drop_index", "name": "idx_missing"}))
    assert_error(res)
    assert ws.applied_versions() == [1]
    exec_sql(ws, "INSERT INTO users (email, name, age) VALUES ('z@x.org', 'Z', 999)")


# --------------------------------------------------------- drop_check_constraint


def test_drop_check_constraint(ws):
    seed_users(ws)
    assert_ok(ws.migrate(mig(2, chk_age(), {
        "type": "add_check_constraint", "table": "users", "name": "chk_users_name",
        "expression": "length(name) > 0"})))
    res = ws.migrate(mig(3, {"type": "drop_check_constraint", "table": "users",
                             "name": "chk_users_age"}))
    assert_ok(res)
    assert res.events == [
        {"event": "operation_applied", "type": "drop_check_constraint", "table": "users",
         "name": "chk_users_age", "version": 3},
        {"event": "migration_complete", "version": 3, "operations_count": 1},
    ]
    exec_sql(ws, "INSERT INTO users (id, email, name, age) VALUES (3, 'c@x.org', 'C', 500)")
    # other constraint still enforced
    insert_fails(ws, "INSERT INTO users (email, name, age) VALUES ('e@x.org', '', 5)")
    assert ws.query("SELECT id, age FROM users ORDER BY id") == [(1, 36), (2, 41), (3, 500)]


def test_drop_check_constraint_missing(ws):
    seed_users(ws)
    res = ws.migrate(mig(2, {"type": "drop_check_constraint", "table": "users",
                             "name": "chk_nope"}))
    assert_error(res, "chk_nope")
    assert ws.applied_versions() == [1]


def test_drop_check_constraint_missing_table(ws):
    assert_ok(ws.migrate(mig(1, users_table())))
    res = ws.migrate(mig(2, {"type": "drop_check_constraint", "table": "ghosts",
                             "name": "chk_x"}))
    assert_error(res, "ghosts")
    assert ws.applied_versions() == [1]


def test_drop_check_constraint_keeps_foreign_keys_and_indexes(ws):
    seed_users_posts(ws)
    assert_ok(ws.migrate(mig(3, fk_posts_user(on_delete="CASCADE"), {
        "type": "add_check_constraint", "table": "posts", "name": "chk_posts_title",
        "expression": "length(title) > 1"}, {
        "type": "create_index", "name": "idx_posts_user", "table": "posts",
        "columns": ["user_id"]})))
    assert_ok(ws.migrate(mig(4, {"type": "drop_check_constraint", "table": "posts",
                                 "name": "chk_posts_title"})))
    assert [(r[0], r[1], r[2], r[4]) for r in fk_list(ws, "posts")] == \
        [("users", "user_id", "id", "CASCADE")]
    assert index_info(ws, "idx_posts_user") == ["user_id"]
    exec_sql(ws, "INSERT INTO posts (id, user_id, title) VALUES (12, 1, 'x')")
    insert_fails(ws, "INSERT INTO posts (id, user_id, title) VALUES (13, 999, 'xx')")
    assert ws.query("SELECT id FROM posts ORDER BY id") == [(10,), (11,), (12,)]


# ------------------------------------------------------------ regression / misc


def test_previous_operations_still_work_with_new_ones(ws):
    seed_users_posts(ws)
    res = ws.migrate(mig(
        3,
        fk_posts_user(),
        {"type": "add_column", "table": "posts",
         "column": {"name": "status", "type": "TEXT"}},
        {"type": "backfill_data", "table": "posts", "column": "status", "value": "'draft'"},
        {"type": "create_index", "name": "idx_posts_status", "table": "posts",
         "columns": ["status"]},
    ))
    assert_ok(res)
    assert [e["type"] for e in ops_events(res)] == [
        "add_foreign_key", "add_column", "backfill_data", "create_index"]
    assert ws.query("SELECT DISTINCT status FROM posts") == [("draft",)]
    assert len(fk_list(ws, "posts")) == 1


def test_circular_foreign_key_dependency_rejected(ws):
    assert_ok(ws.migrate(mig(1, users_table(), posts_table(), fk_posts_user(),
                             {"type": "add_column", "table": "users",
                              "column": {"name": "fav_post", "type": "INTEGER"}})))
    res = ws.migrate(mig(2, {"type": "add_foreign_key", "table": "users", "name": "fk_users_fav",
                             "columns": ["fav_post"],
                             "references": {"table": "posts", "columns": ["id"]}}))
    assert_error(res, "circular")
    assert fk_list(ws, "users") == []
    assert ws.applied_versions() == [1]


def test_self_referencing_foreign_key_allowed(ws):
    assert_ok(ws.migrate(mig(1, {
        "type": "create_table", "table": "nodes",
        "columns": [{"name": "id", "type": "INTEGER", "primary_key": True},
                    {"name": "parent_id", "type": "INTEGER"}]},
        {"type": "add_foreign_key", "table": "nodes", "name": "fk_nodes_parent",
         "columns": ["parent_id"], "references": {"table": "nodes", "columns": ["id"]}})))
    exec_sql(ws, "INSERT INTO nodes VALUES (1, NULL)", "INSERT INTO nodes VALUES (2, 1)")
    insert_fails(ws, "INSERT INTO nodes VALUES (3, 99)")


def test_data_operation_breaking_foreign_key_rolls_back(ws):
    seed_users_posts(ws)
    assert_ok(ws.migrate(mig(3, fk_posts_user())))
    res = ws.migrate(mig(4, {"type": "backfill_data", "table": "posts",
                             "column": "user_id", "value": 999}))
    assert_error(res, "foreign key violation")
    assert ws.query("SELECT id, user_id FROM posts ORDER BY id") == [(10, 1), (11, 2)]
    assert ws.applied_versions() == [1, 2, 3]


def test_drop_column_keeps_foreign_keys_and_checks(ws):
    seed_users_posts(ws)
    assert_ok(ws.migrate(mig(3, fk_posts_user(on_delete="CASCADE"), {
        "type": "add_check_constraint", "table": "posts", "name": "chk_posts_title",
        "expression": "length(title) > 1"})))
    assert_ok(ws.migrate(mig(4, {"type": "drop_column", "table": "posts", "column": "content"})))
    assert [(r[0], r[1], r[2], r[4]) for r in fk_list(ws, "posts")] == \
        [("users", "user_id", "id", "CASCADE")]
    insert_fails(ws, "INSERT INTO posts (id, user_id, title) VALUES (12, 1, 'x')")
    assert_ok(ws.migrate(mig(5, {"type": "drop_check_constraint", "table": "posts",
                                 "name": "chk_posts_title"})))
