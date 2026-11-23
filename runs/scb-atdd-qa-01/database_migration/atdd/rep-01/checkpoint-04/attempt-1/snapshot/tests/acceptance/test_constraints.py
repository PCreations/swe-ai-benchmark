"""Acceptance tests for Checkpoint 3: foreign keys, indexes and check constraints."""

import sqlite3

import pytest

from conftest import execute, query, table_info


def mig(version, *ops, description="checkpoint 3 migration"):
    return {"version": version, "description": description, "operations": list(ops)}


BASE = mig(
    1,
    {
        "type": "create_table",
        "table": "users",
        "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
            {"name": "name", "type": "TEXT", "not_null": True},
            {"name": "email", "type": "TEXT"},
            {"name": "age", "type": "INTEGER"},
        ],
    },
    {
        "type": "create_table",
        "table": "posts",
        "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
            {"name": "user_id", "type": "INTEGER", "not_null": True},
            {"name": "title", "type": "TEXT", "not_null": True},
            {"name": "created_at", "type": "TIMESTAMP"},
        ],
    },
    description="base schema",
)

USERS = [("Ada", "ada@x", 36), ("Alan", "alan@x", 41), ("Grace", None, 85)]
POSTS = [(1, "First", "2020-01-01"), (1, "Second", "2020-01-02"), (3, "Third", "2020-01-03")]


def fk(name="fk_posts_user_id", table="posts", columns=("user_id",), ref_table="users",
       ref_columns=("id",), **extra):
    op = {"type": "add_foreign_key", "table": table, "name": name, "columns": list(columns),
          "references": {"table": ref_table, "columns": list(ref_columns)}}
    op.update(extra)
    return op


def index(name, table, columns, **extra):
    op = {"type": "create_index", "name": name, "table": table, "columns": list(columns)}
    op.update(extra)
    return op


def check(name, expression, table="users"):
    return {"type": "add_check_constraint", "table": table, "name": name,
            "expression": expression}


def versions(db):
    return [r[0] for r in query(db, "SELECT version FROM _migrations ORDER BY version")]


def fk_list(db, table):
    # (id, seq, table, from, to, on_update, on_delete, match)
    return query(db, f'PRAGMA foreign_key_list("{table}")')


def index_names(db):
    return {r[0] for r in query(db, "SELECT name FROM sqlite_master WHERE type='index'")}


def index_columns(db, name):
    return [r[2] for r in query(db, f'PRAGMA index_info("{name}")')]


def index_is_unique(db, table, name):
    for r in query(db, f'PRAGMA index_list("{table}")'):
        if r[1] == name:
            return bool(r[2])
    raise AssertionError(f"index {name} not found on {table}")


def fk_conn(db):
    conn = sqlite3.connect(str(db))
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def assert_success(r, version, count):
    assert r.returncode == 0, (r.stdout, r.stderr)
    events = r.events
    assert events[-1] == {"event": "migration_complete", "version": version,
                          "operations_count": count}
    applied = [e for e in events if e.get("event") == "operation_applied"]
    assert len(applied) == count
    return applied


def assert_error(r, *substrings):
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "Error:" in r.stderr
    low = r.stderr.lower()
    for s in substrings:
        assert s.lower() in low, r.stderr
    assert r.stdout.strip() == ""


@pytest.fixture
def db(migrate, workdir):
    path = workdir / "app.db"
    r = migrate(BASE)
    assert r.returncode == 0, r.stderr
    for row in USERS:
        execute(path, "INSERT INTO users (name, email, age) VALUES (?, ?, ?)", row)
    for row in POSTS:
        execute(path, "INSERT INTO posts (user_id, title, created_at) VALUES (?, ?, ?)", row)
    return path


# ------------------------------------------------------------------ add_foreign_key


def test_add_foreign_key_event_and_schema(migrate, db):
    r = migrate(mig(2, fk(on_delete="CASCADE", on_update="RESTRICT")))
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "operation_applied", "type": "add_foreign_key", "table": "posts",
         "name": "fk_posts_user_id", "version": 2},
        {"event": "migration_complete", "version": 2, "operations_count": 1},
    ]
    fks = fk_list(db, "posts")
    assert len(fks) == 1
    assert fks[0][2] == "users"
    assert fks[0][3] == "user_id"
    assert fks[0][4] == "id"
    assert fks[0][5].upper() == "RESTRICT"
    assert fks[0][6].upper() == "CASCADE"
    assert versions(db) == [1, 2]


def test_add_foreign_key_preserves_data(migrate, db):
    assert_success(migrate(mig(2, fk())), 2, 1)
    assert query(db, "SELECT id, user_id, title, created_at FROM posts ORDER BY id") == [
        (1, 1, "First", "2020-01-01"), (2, 1, "Second", "2020-01-02"),
        (3, 3, "Third", "2020-01-03")]
    assert [r[1] for r in table_info(db, "posts")] == ["id", "user_id", "title", "created_at"]


def test_add_foreign_key_is_enforced(migrate, db):
    assert_success(migrate(mig(2, fk())), 2, 1)
    conn = fk_conn(db)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO posts (user_id, title) VALUES (99, 'orphan')")
        conn.execute("INSERT INTO posts (user_id, title) VALUES (2, 'ok')")
        conn.commit()
    finally:
        conn.close()
    assert query(db, "SELECT COUNT(*) FROM posts") == [(4,)]


def test_add_foreign_key_on_delete_cascade_works(migrate, db):
    assert_success(migrate(mig(2, fk(on_delete="CASCADE"))), 2, 1)
    conn = fk_conn(db)
    try:
        conn.execute("DELETE FROM users WHERE id = 1")
        conn.commit()
    finally:
        conn.close()
    assert query(db, "SELECT title FROM posts ORDER BY id") == [("Third",)]


def test_add_foreign_key_on_delete_set_null(migrate, workdir):
    path = workdir / "app.db"
    m = mig(1,
            {"type": "create_table", "table": "users", "columns": [
                {"name": "id", "type": "INTEGER", "primary_key": True}]},
            {"type": "create_table", "table": "posts", "columns": [
                {"name": "id", "type": "INTEGER", "primary_key": True},
                {"name": "user_id", "type": "INTEGER"}]},
            fk(on_delete="SET NULL"))
    assert_success(migrate(m), 1, 3)
    execute(path, "INSERT INTO users (id) VALUES (1)")
    execute(path, "INSERT INTO posts (id, user_id) VALUES (10, 1)")
    conn = fk_conn(path)
    try:
        conn.execute("DELETE FROM users WHERE id = 1")
        conn.commit()
    finally:
        conn.close()
    assert query(path, "SELECT id, user_id FROM posts") == [(10, None)]
    assert fk_list(path, "posts")[0][6].upper() == "SET NULL"


def test_add_foreign_key_on_new_tables_example(migrate, workdir):
    path = workdir / "app.db"
    m1 = mig(5, {"type": "create_table", "table": "users", "columns": [
        {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
        {"name": "email", "type": "TEXT"}]})
    assert_success(migrate(m1), 5, 1)
    m2 = mig(6,
             {"type": "create_table", "table": "posts", "columns": [
                 {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
                 {"name": "user_id", "type": "INTEGER", "not_null": True},
                 {"name": "title", "type": "TEXT", "not_null": True},
                 {"name": "content", "type": "TEXT", "not_null": False}]},
             fk(on_delete="CASCADE"))
    r = migrate(m2)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "operation_applied", "type": "create_table", "table": "posts", "version": 6},
        {"event": "operation_applied", "type": "add_foreign_key", "table": "posts",
         "name": "fk_posts_user_id", "version": 6},
        {"event": "migration_complete", "version": 6, "operations_count": 2},
    ]
    assert len(fk_list(path, "posts")) == 1


def test_add_composite_foreign_key(migrate, workdir):
    path = workdir / "app.db"
    m = mig(1,
            {"type": "create_table", "table": "parents", "columns": [
                {"name": "a", "type": "INTEGER", "not_null": True},
                {"name": "b", "type": "INTEGER", "not_null": True}]},
            index("idx_parents_ab", "parents", ["a", "b"], unique=True),
            {"type": "create_table", "table": "children", "columns": [
                {"name": "id", "type": "INTEGER", "primary_key": True},
                {"name": "pa", "type": "INTEGER"},
                {"name": "pb", "type": "INTEGER"}]},
            fk(name="fk_children_parent", table="children", columns=["pa", "pb"],
               ref_table="parents", ref_columns=["a", "b"]))
    assert_success(migrate(m), 1, 4)
    fks = fk_list(path, "children")
    assert sorted((r[3], r[4]) for r in fks) == [("pa", "a"), ("pb", "b")]
    assert len({r[0] for r in fks}) == 1
    execute(path, "INSERT INTO parents (a, b) VALUES (1, 2)")
    conn = fk_conn(path)
    try:
        conn.execute("INSERT INTO children (id, pa, pb) VALUES (1, 1, 2)")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO children (id, pa, pb) VALUES (2, 2, 1)")
        conn.commit()
    finally:
        conn.close()


def test_add_foreign_key_orphan_data_fails_and_rolls_back(migrate, db):
    execute(db, "INSERT INTO posts (user_id, title) VALUES (42, 'orphan')")
    r = migrate(mig(2, index("idx_posts_title", "posts", ["title"]), fk()))
    assert_error(r, "foreign key violation")
    assert fk_list(db, "posts") == []
    assert "idx_posts_title" not in index_names(db)
    assert query(db, "SELECT COUNT(*) FROM posts") == [(4,)]
    assert versions(db) == [1]


def test_add_foreign_key_referenced_table_missing(migrate, db):
    r = migrate(mig(2, fk(ref_table="accounts")))
    assert_error(r, "accounts")
    assert fk_list(db, "posts") == []
    assert versions(db) == [1]


def test_add_foreign_key_referenced_column_missing(migrate, db):
    r = migrate(mig(2, fk(ref_columns=["uid"])))
    assert_error(r, "uid", "does not exist")
    assert fk_list(db, "posts") == []
    assert versions(db) == [1]


def test_add_foreign_key_referencing_column_missing(migrate, db):
    r = migrate(mig(2, fk(columns=["author_id"])))
    assert_error(r, "author_id")
    assert fk_list(db, "posts") == []
    assert versions(db) == [1]


def test_add_foreign_key_table_missing(migrate, db):
    r = migrate(mig(2, fk(table="articles")))
    assert_error(r, "articles")
    assert versions(db) == [1]


def test_add_foreign_key_column_count_mismatch(migrate, db):
    r = migrate(mig(2, fk(columns=["user_id"], ref_columns=["id", "name"])))
    assert_error(r)
    assert fk_list(db, "posts") == []
    assert versions(db) == [1]


def test_add_foreign_key_incompatible_types(migrate, db):
    r = migrate(mig(2, fk(columns=["title"], ref_columns=["id"])))
    assert_error(r)
    assert fk_list(db, "posts") == []
    assert versions(db) == [1]


def test_add_foreign_key_invalid_on_delete(migrate, db):
    r = migrate(mig(2, fk(on_delete="EXPLODE")))
    assert_error(r)
    assert fk_list(db, "posts") == []
    assert versions(db) == [1]


def test_add_foreign_key_duplicate_name_fails(migrate, db):
    assert_success(migrate(mig(2, fk())), 2, 1)
    r = migrate(mig(3, fk()))
    assert_error(r, "fk_posts_user_id")
    assert len(fk_list(db, "posts")) == 1
    assert versions(db) == [1, 2]


def test_add_foreign_key_preserves_indexes(migrate, db):
    assert_success(migrate(mig(2, index("idx_posts_title", "posts", ["title"]))), 2, 1)
    assert_success(migrate(mig(3, fk())), 3, 1)
    assert "idx_posts_title" in index_names(db)
    assert index_columns(db, "idx_posts_title") == ["title"]


# ------------------------------------------------------------------ drop_foreign_key


def test_drop_foreign_key_event_and_effect(migrate, db):
    assert_success(migrate(mig(2, fk(on_delete="CASCADE"))), 2, 1)
    r = migrate(mig(3, {"type": "drop_foreign_key", "table": "posts",
                        "name": "fk_posts_user_id"}))
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "operation_applied", "type": "drop_foreign_key", "table": "posts",
         "name": "fk_posts_user_id", "version": 3},
        {"event": "migration_complete", "version": 3, "operations_count": 1},
    ]
    assert fk_list(db, "posts") == []
    assert query(db, "SELECT id, user_id, title, created_at FROM posts ORDER BY id") == [
        (1, 1, "First", "2020-01-01"), (2, 1, "Second", "2020-01-02"),
        (3, 3, "Third", "2020-01-03")]
    conn = fk_conn(db)
    try:
        conn.execute("INSERT INTO posts (user_id, title) VALUES (99, 'orphan ok')")
        conn.commit()
    finally:
        conn.close()
    assert versions(db) == [1, 2, 3]


def test_drop_foreign_key_keeps_other_constraints_and_indexes(migrate, db):
    m = mig(2,
            {"type": "create_table", "table": "comments", "columns": [
                {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
                {"name": "post_id", "type": "INTEGER", "not_null": True},
                {"name": "user_id", "type": "INTEGER", "not_null": True},
                {"name": "content", "type": "TEXT", "not_null": True}]},
            fk(name="fk_comments_post_id", table="comments", columns=["post_id"],
               ref_table="posts", ref_columns=["id"], on_delete="CASCADE"),
            fk(name="fk_comments_user_id", table="comments", columns=["user_id"],
               ref_table="users", ref_columns=["id"], on_delete="CASCADE"),
            index("idx_comments_post_id", "comments", ["post_id"]),
            check("chk_comments_content", "length(content) > 0", table="comments"))
    assert_success(migrate(m), 2, 5)
    execute(db, "INSERT INTO comments (post_id, user_id, content) VALUES (1, 2, 'hi')")
    r = migrate(mig(3, {"type": "drop_foreign_key", "table": "comments",
                        "name": "fk_comments_user_id"}))
    assert_success(r, 3, 1)
    fks = fk_list(db, "comments")
    assert [(f[2], f[3], f[4]) for f in fks] == [("posts", "post_id", "id")]
    assert "idx_comments_post_id" in index_names(db)
    assert query(db, "SELECT id, post_id, user_id, content FROM comments") == [
        (1, 1, 2, "hi")]
    info = {c[1]: c for c in table_info(db, "comments")}
    assert info["content"][3] == 1  # NOT NULL kept
    assert info["id"][5] == 1  # primary key kept
    with pytest.raises(sqlite3.IntegrityError):
        execute(db, "INSERT INTO comments (post_id, user_id, content) VALUES (1, 1, '')")


def test_drop_foreign_key_not_exists(migrate, db):
    r = migrate(mig(2, {"type": "drop_foreign_key", "table": "posts", "name": "fk_nope"}))
    assert_error(r, "fk_nope")
    assert versions(db) == [1]


def test_drop_foreign_key_table_not_exists(migrate, db):
    r = migrate(mig(2, {"type": "drop_foreign_key", "table": "articles", "name": "fk_x"}))
    assert_error(r, "articles")
    assert versions(db) == [1]


def test_drop_foreign_key_failure_rolls_back(migrate, db):
    assert_success(migrate(mig(2, fk())), 2, 1)
    r = migrate(mig(3,
                    {"type": "drop_foreign_key", "table": "posts", "name": "fk_posts_user_id"},
                    {"type": "drop_index", "name": "idx_missing"}))
    assert_error(r, "idx_missing")
    assert len(fk_list(db, "posts")) == 1
    assert versions(db) == [1, 2]


# ------------------------------------------------------------------ create_index


def test_create_index_event_and_schema(migrate, db):
    r = migrate(mig(2, index("idx_users_email", "users", ["email"], unique=False)))
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "operation_applied", "type": "create_index", "name": "idx_users_email",
         "table": "users", "version": 2},
        {"event": "migration_complete", "version": 2, "operations_count": 1},
    ]
    assert "idx_users_email" in index_names(db)
    assert index_columns(db, "idx_users_email") == ["email"]
    assert index_is_unique(db, "users", "idx_users_email") is False
    assert versions(db) == [1, 2]


def test_create_composite_index_column_order(migrate, db):
    r = migrate(mig(7, index("idx_posts_user_created", "posts", ["user_id", "created_at"],
                             unique=False)))
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "operation_applied", "type": "create_index",
         "name": "idx_posts_user_created", "table": "posts", "version": 7},
        {"event": "migration_complete", "version": 7, "operations_count": 1},
    ]
    assert index_columns(db, "idx_posts_user_created") == ["user_id", "created_at"]


def test_create_index_unique_defaults_to_false(migrate, db):
    assert_success(migrate(mig(2, index("idx_posts_user", "posts", ["user_id"]))), 2, 1)
    assert index_is_unique(db, "posts", "idx_posts_user") is False
    # duplicate values still allowed
    execute(db, "INSERT INTO posts (user_id, title) VALUES (1, 'Again')")


def test_create_unique_index_enforces_uniqueness(migrate, db):
    assert_success(migrate(mig(2, index("idx_users_name", "users", ["name"], unique=True))),
                   2, 1)
    assert index_is_unique(db, "users", "idx_users_name") is True
    with pytest.raises(sqlite3.IntegrityError):
        execute(db, "INSERT INTO users (name) VALUES ('Ada')")
    execute(db, "INSERT INTO users (name) VALUES ('Linus')")


def test_create_unique_index_on_duplicate_data_fails(migrate, db):
    r = migrate(mig(2, index("idx_posts_user_u", "posts", ["user_id"], unique=True)))
    assert_error(r)
    assert "idx_posts_user_u" not in index_names(db)
    assert versions(db) == [1]


def test_create_index_duplicate_name_fails(migrate, db):
    assert_success(migrate(mig(2, index("idx_users_email", "users", ["email"]))), 2, 1)
    r = migrate(mig(3, index("idx_users_email", "users", ["email"])))
    assert_error(r, "index 'idx_users_email' already exists")
    assert versions(db) == [1, 2]


def test_create_index_duplicate_name_across_tables_fails(migrate, db):
    assert_success(migrate(mig(2, index("idx_shared", "users", ["email"]))), 2, 1)
    r = migrate(mig(3, index("idx_shared", "posts", ["title"])))
    assert_error(r, "idx_shared", "already exists")
    assert index_columns(db, "idx_shared") == ["email"]
    assert versions(db) == [1, 2]


def test_create_index_duplicate_name_within_migration_rolls_back(migrate, db):
    r = migrate(mig(2, index("idx_a", "users", ["email"]), index("idx_a", "posts", ["title"])))
    assert_error(r, "idx_a", "already exists")
    assert "idx_a" not in index_names(db)
    assert versions(db) == [1]


def test_create_index_table_missing(migrate, db):
    r = migrate(mig(2, index("idx_x", "articles", ["title"])))
    assert_error(r, "articles")
    assert "idx_x" not in index_names(db)
    assert versions(db) == [1]


def test_create_index_column_missing(migrate, db):
    r = migrate(mig(2, index("idx_x", "users", ["email", "phone"])))
    assert_error(r, "phone")
    assert "idx_x" not in index_names(db)
    assert versions(db) == [1]


def test_create_index_on_new_table_in_same_migration(migrate, db):
    m = mig(9,
            {"type": "create_table", "table": "comments", "columns": [
                {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
                {"name": "post_id", "type": "INTEGER", "not_null": True},
                {"name": "user_id", "type": "INTEGER", "not_null": True},
                {"name": "content", "type": "TEXT", "not_null": True},
                {"name": "created_at", "type": "TIMESTAMP", "default": "CURRENT_TIMESTAMP"}]},
            fk(name="fk_comments_post_id", table="comments", columns=["post_id"],
               ref_table="posts", ref_columns=["id"], on_delete="CASCADE"),
            fk(name="fk_comments_user_id", table="comments", columns=["user_id"],
               ref_table="users", ref_columns=["id"], on_delete="CASCADE"),
            index("idx_comments_post_id", "comments", ["post_id"], unique=False),
            index("idx_comments_user_id", "comments", ["user_id"], unique=False))
    r = migrate(m)
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "operation_applied", "type": "create_table", "table": "comments",
         "version": 9},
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
    assert len(fk_list(db, "comments")) == 2
    assert {"idx_comments_post_id", "idx_comments_user_id"} <= index_names(db)
    # deleting a user cascades to its comments (posts has no FK in this scenario)
    execute(db, "INSERT INTO comments (post_id, user_id, content) VALUES (3, 3, 'c')")
    conn = fk_conn(db)
    try:
        conn.execute("DELETE FROM users WHERE id = 3")
        conn.commit()
    finally:
        conn.close()
    assert query(db, "SELECT COUNT(*) FROM comments") == [(0,)]
    assert query(db, "SELECT COUNT(*) FROM posts") == [(3,)]


# ------------------------------------------------------------------ drop_index


def test_drop_index_removes_index(migrate, db):
    assert_success(migrate(mig(2, index("idx_users_email", "users", ["email"]))), 2, 1)
    r = migrate(mig(3, {"type": "drop_index", "name": "idx_users_email"}))
    assert r.returncode == 0, r.stderr
    events = r.events
    assert len(events) == 2
    assert events[0]["event"] == "operation_applied"
    assert events[0]["type"] == "drop_index"
    assert events[0]["name"] == "idx_users_email"
    assert events[0]["version"] == 3
    assert events[1] == {"event": "migration_complete", "version": 3, "operations_count": 1}
    assert "idx_users_email" not in index_names(db)
    assert query(db, "SELECT COUNT(*) FROM users") == [(3,)]
    assert versions(db) == [1, 2, 3]


def test_drop_unique_index_removes_uniqueness(migrate, db):
    assert_success(migrate(mig(2, index("idx_users_name", "users", ["name"], unique=True))),
                   2, 1)
    assert_success(migrate(mig(3, {"type": "drop_index", "name": "idx_users_name"})), 3, 1)
    execute(db, "INSERT INTO users (name) VALUES ('Ada')")
    assert query(db, "SELECT COUNT(*) FROM users WHERE name = 'Ada'") == [(2,)]


def test_drop_index_not_exists(migrate, db):
    r = migrate(mig(2, {"type": "drop_index", "name": "idx_nope"}))
    assert_error(r, "idx_nope")
    assert versions(db) == [1]


def test_drop_index_then_recreate_same_name(migrate, db):
    m = mig(2, index("idx_tmp", "users", ["email"]),
            {"type": "drop_index", "name": "idx_tmp"},
            index("idx_tmp", "users", ["name", "age"]))
    assert_success(migrate(m), 2, 3)
    assert index_columns(db, "idx_tmp") == ["name", "age"]


# ------------------------------------------------------------------ check constraints


def test_add_check_constraint_event_and_enforcement(migrate, db):
    r = migrate(mig(8, check("chk_users_age", "age >= 0 AND age <= 150")))
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "operation_applied", "type": "add_check_constraint", "table": "users",
         "name": "chk_users_age", "version": 8},
        {"event": "migration_complete", "version": 8, "operations_count": 1},
    ]
    with pytest.raises(sqlite3.IntegrityError):
        execute(db, "INSERT INTO users (name, age) VALUES ('Old', 200)")
    with pytest.raises(sqlite3.IntegrityError):
        execute(db, "UPDATE users SET age = -1 WHERE id = 1")
    execute(db, "INSERT INTO users (name, age) VALUES ('Young', 20)")
    assert versions(db) == [1, 8]


def test_add_check_constraint_preserves_data_and_schema(migrate, db):
    assert_success(migrate(mig(2, index("idx_users_email", "users", ["email"]))), 2, 1)
    before = table_info(db, "users")
    assert_success(migrate(mig(3, check("chk_users_age", "age >= 0"))), 3, 1)
    assert table_info(db, "users") == before
    assert query(db, "SELECT id, name, email, age FROM users ORDER BY id") == [
        (1, "Ada", "ada@x", 36), (2, "Alan", "alan@x", 41), (3, "Grace", None, 85)]
    assert "idx_users_email" in index_names(db)
    with pytest.raises(sqlite3.IntegrityError):
        execute(db, "INSERT INTO users (email, age) VALUES ('x', 1)")  # NOT NULL name kept


def test_add_check_constraint_preserves_foreign_keys(migrate, db):
    assert_success(migrate(mig(2, fk(on_delete="CASCADE"))), 2, 1)
    assert_success(migrate(mig(3, check("chk_posts_title", "length(title) > 0",
                                        table="posts"))), 3, 1)
    fks = fk_list(db, "posts")
    assert [(f[2], f[3], f[4], f[6].upper()) for f in fks] == [
        ("users", "user_id", "id", "CASCADE")]
    with pytest.raises(sqlite3.IntegrityError):
        execute(db, "INSERT INTO posts (user_id, title) VALUES (1, '')")


def test_add_check_constraint_on_referenced_table_keeps_relationship(migrate, db):
    assert_success(migrate(mig(2, fk(on_delete="CASCADE"))), 2, 1)
    assert_success(migrate(mig(3, check("chk_users_age", "age >= 0"))), 3, 1)
    assert query(db, "SELECT COUNT(*) FROM posts") == [(3,)]
    conn = fk_conn(db)
    try:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        conn.execute("DELETE FROM users WHERE id = 1")
        conn.commit()
    finally:
        conn.close()
    assert query(db, "SELECT title FROM posts") == [("Third",)]


def test_add_check_constraint_preserves_autoincrement(migrate, db):
    execute(db, "DELETE FROM users WHERE id = 3")
    assert_success(migrate(mig(2, check("chk_users_age", "age >= 0"))), 2, 1)
    execute(db, "INSERT INTO users (name, age) VALUES ('New', 1)")
    assert query(db, "SELECT id FROM users WHERE name = 'New'") == [(4,)]


def test_add_check_constraint_violating_data_fails(migrate, db):
    execute(db, "UPDATE users SET age = 200 WHERE id = 2")
    r = migrate(mig(2, check("chk_users_age", "age >= 0 AND age <= 150")))
    assert_error(r, "check constraint")
    # constraint was not added
    execute(db, "INSERT INTO users (name, age) VALUES ('Old', 500)")
    assert query(db, "SELECT COUNT(*) FROM users") == [(4,)]
    assert versions(db) == [1]


def test_add_check_constraint_duplicate_name_fails(migrate, db):
    assert_success(migrate(mig(2, check("chk_users_age", "age >= 0"))), 2, 1)
    r = migrate(mig(3, check("chk_users_age", "age <= 150")))
    assert_error(r, "chk_users_age")
    execute(db, "INSERT INTO users (name, age) VALUES ('Old', 500)")  # second not added
    assert versions(db) == [1, 2]


def test_add_check_constraint_same_name_different_tables_ok(migrate, db):
    m = mig(2, check("chk_positive", "age >= 0"),
            check("chk_positive", "user_id > 0", table="posts"))
    assert_success(migrate(m), 2, 2)
    with pytest.raises(sqlite3.IntegrityError):
        execute(db, "INSERT INTO posts (user_id, title) VALUES (0, 'x')")


def test_add_check_constraint_table_missing(migrate, db):
    r = migrate(mig(2, check("chk_x", "1 = 1", table="articles")))
    assert_error(r, "articles")
    assert versions(db) == [1]


def test_add_multiple_check_constraints(migrate, db):
    m = mig(2, check("chk_users_age_min", "age >= 0"),
            check("chk_users_age_max", "age <= 150"))
    assert_success(migrate(m), 2, 2)
    with pytest.raises(sqlite3.IntegrityError):
        execute(db, "INSERT INTO users (name, age) VALUES ('a', -1)")
    with pytest.raises(sqlite3.IntegrityError):
        execute(db, "INSERT INTO users (name, age) VALUES ('b', 151)")


def test_drop_check_constraint_event_and_effect(migrate, db):
    assert_success(migrate(mig(2, check("chk_users_age", "age >= 0 AND age <= 150"))), 2, 1)
    r = migrate(mig(3, {"type": "drop_check_constraint", "table": "users",
                        "name": "chk_users_age"}))
    assert r.returncode == 0, r.stderr
    assert r.events == [
        {"event": "operation_applied", "type": "drop_check_constraint", "table": "users",
         "name": "chk_users_age", "version": 3},
        {"event": "migration_complete", "version": 3, "operations_count": 1},
    ]
    execute(db, "INSERT INTO users (name, age) VALUES ('Old', 500)")
    assert query(db, "SELECT id, name, email, age FROM users ORDER BY id") == [
        (1, "Ada", "ada@x", 36), (2, "Alan", "alan@x", 41), (3, "Grace", None, 85),
        (4, "Old", None, 500)]
    assert versions(db) == [1, 2, 3]


def test_drop_one_of_several_check_constraints(migrate, db):
    m = mig(2, check("chk_users_age_min", "age >= 0"),
            check("chk_users_age_max", "age <= 150"))
    assert_success(migrate(m), 2, 2)
    assert_success(migrate(mig(3, {"type": "drop_check_constraint", "table": "users",
                                   "name": "chk_users_age_max"})), 3, 1)
    execute(db, "INSERT INTO users (name, age) VALUES ('Old', 500)")
    with pytest.raises(sqlite3.IntegrityError):
        execute(db, "INSERT INTO users (name, age) VALUES ('Neg', -1)")


def test_drop_check_constraint_then_readd_same_name(migrate, db):
    m = mig(2, check("chk_users_age", "age >= 0"),
            {"type": "drop_check_constraint", "table": "users", "name": "chk_users_age"},
            check("chk_users_age", "age <= 100"))
    assert_success(migrate(m), 2, 3)
    execute(db, "INSERT INTO users (name, age) VALUES ('Neg', -1)")
    with pytest.raises(sqlite3.IntegrityError):
        execute(db, "INSERT INTO users (name, age) VALUES ('Old', 101)")


def test_drop_check_constraint_not_exists(migrate, db):
    r = migrate(mig(2, {"type": "drop_check_constraint", "table": "users",
                        "name": "chk_nope"}))
    assert_error(r, "chk_nope")
    assert versions(db) == [1]


def test_drop_check_constraint_table_not_exists(migrate, db):
    r = migrate(mig(2, {"type": "drop_check_constraint", "table": "articles",
                        "name": "chk_x"}))
    assert_error(r, "articles")
    assert versions(db) == [1]


def test_drop_check_constraint_preserves_indexes_and_fks(migrate, db):
    m = mig(2, fk(on_delete="CASCADE"),
            index("idx_posts_user_created", "posts", ["user_id", "created_at"]),
            check("chk_posts_title", "length(title) > 0", table="posts"))
    assert_success(migrate(m), 2, 3)
    assert_success(migrate(mig(3, {"type": "drop_check_constraint", "table": "posts",
                                   "name": "chk_posts_title"})), 3, 1)
    assert index_columns(db, "idx_posts_user_created") == ["user_id", "created_at"]
    assert [(f[2], f[3], f[4]) for f in fk_list(db, "posts")] == [("users", "user_id", "id")]
    execute(db, "INSERT INTO posts (user_id, title) VALUES (1, '')")


# ------------------------------------------------------------------ transactions / misc


def test_failure_rolls_back_all_checkpoint3_operations(migrate, db):
    m = mig(2, fk(), index("idx_users_email", "users", ["email"]),
            check("chk_users_age", "age >= 0"),
            {"type": "drop_index", "name": "idx_does_not_exist"})
    r = migrate(m)
    assert_error(r, "idx_does_not_exist")
    assert fk_list(db, "posts") == []
    assert "idx_users_email" not in index_names(db)
    execute(db, "INSERT INTO users (name, age) VALUES ('Neg', -5)")  # no check added
    assert query(db, "SELECT COUNT(*) FROM posts") == [(3,)]
    assert versions(db) == [1]


def test_checkpoint3_migration_rerun_is_skipped(migrate, db):
    m = mig(2, index("idx_users_email", "users", ["email"]))
    assert_success(migrate(m), 2, 1)
    r = migrate(m)
    assert r.returncode == 0, r.stderr
    assert r.events == [{"event": "migration_skipped", "version": 2,
                         "reason": "already_applied"}]


def test_missing_required_field_create_index(migrate, db):
    r = migrate(mig(2, {"type": "create_index", "name": "idx_x", "table": "users"}))
    assert_error(r)
    assert versions(db) == [1]


def test_missing_references_field_add_foreign_key(migrate, db):
    r = migrate(mig(2, {"type": "add_foreign_key", "table": "posts", "name": "fk_x",
                        "columns": ["user_id"]}))
    assert_error(r)
    assert versions(db) == [1]


def test_drop_column_still_works_with_constraints(migrate, db):
    m = mig(2, fk(), index("idx_posts_title", "posts", ["title"]))
    assert_success(migrate(m), 2, 2)
    assert_success(migrate(mig(3, {"type": "drop_column", "table": "posts",
                                   "column": "created_at"})), 3, 1)
    assert [c[1] for c in table_info(db, "posts")] == ["id", "user_id", "title"]
    assert "idx_posts_title" in index_names(db)
    assert query(db, "SELECT COUNT(*) FROM posts") == [(3,)]
