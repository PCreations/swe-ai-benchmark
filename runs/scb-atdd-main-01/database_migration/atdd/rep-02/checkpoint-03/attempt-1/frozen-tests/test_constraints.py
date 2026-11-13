"""Acceptance tests for checkpoint 3: foreign keys, indexes and check constraints."""

import sqlite3

import pytest

from conftest import parse_jsonl


# ------------------------------------------------------------------ helpers


def mig(version, *ops, description="constraints migration"):
    return {"version": version, "description": description, "operations": list(ops)}


def assert_error(res):
    assert res.returncode == 1, f"stdout={res.stdout!r} stderr={res.stderr!r}"
    assert "Error" in res.stderr
    assert not any(
        e.get("event") == "migration_complete" for e in parse_jsonl(res.stdout)
    ), res.stdout


USERS = {
    "type": "create_table",
    "table": "users",
    "columns": [
        {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
        {"name": "email", "type": "TEXT", "not_null": True},
        {"name": "name", "type": "TEXT", "not_null": True},
        {"name": "age", "type": "INTEGER", "not_null": False},
    ],
}

POSTS = {
    "type": "create_table",
    "table": "posts",
    "columns": [
        {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
        {"name": "user_id", "type": "INTEGER", "not_null": True},
        {"name": "title", "type": "TEXT", "not_null": True},
        {"name": "content", "type": "TEXT", "not_null": False},
        {"name": "created_at", "type": "TIMESTAMP", "default": "CURRENT_TIMESTAMP"},
    ],
}


def fk_op(name="fk_posts_user_id", table="posts", columns=("user_id",),
          ref_table="users", ref_columns=("id",), **extra):
    op = {
        "type": "add_foreign_key",
        "table": table,
        "name": name,
        "columns": list(columns),
        "references": {"table": ref_table, "columns": list(ref_columns)},
    }
    op.update(extra)
    return op


def index_op(name, table, columns, unique=None):
    op = {"type": "create_index", "name": name, "table": table, "columns": list(columns)}
    if unique is not None:
        op["unique"] = unique
    return op


def check_op(name="chk_users_age", table="users", expression="age >= 0 AND age <= 150"):
    return {"type": "add_check_constraint", "table": table, "name": name, "expression": expression}


def setup_base(runner, with_data=True):
    runner.migrate_ok(mig(1, USERS, POSTS, description="base"))
    if with_data:
        con = runner.connect()
        con.executemany(
            "INSERT INTO users (id, email, name, age) VALUES (?, ?, ?, ?)",
            [(1, "a@x.com", "Ada", 36), (2, "b@x.com", "Bob", 40)],
        )
        con.executemany(
            "INSERT INTO posts (id, user_id, title, content) VALUES (?, ?, ?, ?)",
            [(1, 1, "first", "hello"), (2, 1, "second", None), (3, 2, "third", "x")],
        )
        con.commit()
        con.close()


def fk_connect(runner):
    con = runner.connect()
    con.execute("PRAGMA foreign_keys = ON")
    return con


def fk_list(runner, table):
    # id, seq, table, from, to, on_update, on_delete, match
    return runner.query(f'PRAGMA foreign_key_list("{table}")')


def index_names(runner, table=None):
    sql = "SELECT name FROM sqlite_master WHERE type='index' AND name NOT LIKE 'sqlite_autoindex%'"
    params = ()
    if table:
        sql += " AND tbl_name=?"
        params = (table,)
    return {r[0] for r in runner.query(sql, params)}


def index_columns(runner, name):
    return [r[2] for r in runner.query(f'PRAGMA index_info("{name}")')]


def index_is_unique(runner, name, table):
    for row in runner.query(f'PRAGMA index_list("{table}")'):
        if row[1] == name:
            return bool(row[2])
    raise AssertionError(f"index {name} not found on {table}")


def versions(runner):
    return [r[0] for r in runner.query("SELECT version FROM _migrations ORDER BY version")]


# ---------------------------------------------------------------- add_foreign_key


def test_example1_create_table_and_add_foreign_key(runner):
    runner.migrate_ok(mig(1, USERS))
    posts = {
        "type": "create_table",
        "table": "posts",
        "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
            {"name": "user_id", "type": "INTEGER", "not_null": True},
            {"name": "title", "type": "TEXT", "not_null": True},
            {"name": "content", "type": "TEXT", "not_null": False},
        ],
    }
    res = runner.migrate_ok(
        mig(6, posts, fk_op(on_delete="CASCADE"),
            description="Create posts table with foreign key to users")
    )
    assert parse_jsonl(res.stdout) == [
        {"event": "operation_applied", "type": "create_table", "table": "posts", "version": 6},
        {"event": "operation_applied", "type": "add_foreign_key", "table": "posts",
         "name": "fk_posts_user_id", "version": 6},
        {"event": "migration_complete", "version": 6, "operations_count": 2},
    ]
    fks = fk_list(runner, "posts")
    assert len(fks) == 1
    assert fks[0][2] == "users"
    assert fks[0][3] == "user_id"
    assert fks[0][4] == "id"
    assert fks[0][6] == "CASCADE"
    assert versions(runner) == [1, 6]


def test_foreign_key_enforced_on_insert(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, fk_op()))
    con = fk_connect(runner)
    try:
        con.execute("INSERT INTO posts (user_id, title) VALUES (1, 'ok')")
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO posts (user_id, title) VALUES (999, 'bad')")
    finally:
        con.close()


def test_foreign_key_preserves_existing_data(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, fk_op()))
    assert runner.query("SELECT id, user_id, title, content FROM posts ORDER BY id") == [
        (1, 1, "first", "hello"),
        (2, 1, "second", None),
        (3, 2, "third", "x"),
    ]
    cols = runner.columns("posts")
    assert list(cols) == ["id", "user_id", "title", "content", "created_at"]
    assert cols["user_id"]["notnull"] == 1
    assert cols["id"]["pk"] == 1
    sql = runner.query("SELECT sql FROM sqlite_master WHERE name='posts'")[0][0]
    assert "AUTOINCREMENT" in sql.upper()


def test_foreign_key_on_delete_cascade(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, fk_op(on_delete="CASCADE")))
    con = fk_connect(runner)
    try:
        con.execute("DELETE FROM users WHERE id=1")
        con.commit()
        assert con.execute("SELECT id FROM posts ORDER BY id").fetchall() == [(3,)]
    finally:
        con.close()


def test_foreign_key_on_delete_restrict(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, fk_op(on_delete="RESTRICT")))
    assert fk_list(runner, "posts")[0][6] == "RESTRICT"
    con = fk_connect(runner)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("DELETE FROM users WHERE id=1")
    finally:
        con.close()


def test_foreign_key_on_delete_set_null(runner):
    runner.migrate_ok(mig(1, USERS, {
        "type": "create_table",
        "table": "posts",
        "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True},
            {"name": "user_id", "type": "INTEGER", "not_null": False},
        ],
    }))
    con = runner.connect()
    con.execute("INSERT INTO users (id, email, name) VALUES (1, 'a', 'A')")
    con.execute("INSERT INTO posts (id, user_id) VALUES (10, 1)")
    con.commit()
    con.close()
    runner.migrate_ok(mig(2, fk_op(on_delete="SET NULL")))
    con = fk_connect(runner)
    try:
        con.execute("DELETE FROM users WHERE id=1")
        con.commit()
        assert con.execute("SELECT id, user_id FROM posts").fetchall() == [(10, None)]
    finally:
        con.close()


def test_foreign_key_on_update_action_recorded(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, fk_op(on_delete="CASCADE", on_update="RESTRICT")))
    fk = fk_list(runner, "posts")[0]
    assert fk[5] == "RESTRICT"
    assert fk[6] == "CASCADE"


def test_foreign_key_on_update_cascade(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, fk_op(on_update="CASCADE")))
    con = fk_connect(runner)
    try:
        con.execute("UPDATE users SET id=50 WHERE id=1")
        con.commit()
        assert con.execute("SELECT id, user_id FROM posts ORDER BY id").fetchall() == [
            (1, 50), (2, 50), (3, 2)
        ]
    finally:
        con.close()


@pytest.mark.parametrize("action", ["CASCADE", "RESTRICT", "SET NULL", "NO ACTION", "SET DEFAULT"])
def test_foreign_key_all_valid_actions_accepted(runner, action):
    setup_base(runner, with_data=False)
    res = runner.migrate_ok(mig(2, fk_op(on_delete=action, on_update=action)))
    assert parse_jsonl(res.stdout)[-1] == {
        "event": "migration_complete", "version": 2, "operations_count": 1
    }
    fk = fk_list(runner, "posts")[0]
    assert fk[5] == action
    assert fk[6] == action


def test_foreign_key_default_action_is_no_action(runner):
    setup_base(runner, with_data=False)
    runner.migrate_ok(mig(2, fk_op()))
    fk = fk_list(runner, "posts")[0]
    assert fk[5] == "NO ACTION"
    assert fk[6] == "NO ACTION"


def test_foreign_key_invalid_action_rejected(runner):
    setup_base(runner, with_data=False)
    res = runner.migrate(mig(2, fk_op(on_delete="EXPLODE")))
    assert_error(res)
    assert fk_list(runner, "posts") == []
    assert versions(runner) == [1]


def test_composite_foreign_key(runner):
    runner.migrate_ok(mig(1, {
        "type": "create_table",
        "table": "regions",
        "columns": [
            {"name": "country", "type": "TEXT", "not_null": True},
            {"name": "code", "type": "TEXT", "not_null": True},
            {"name": "label", "type": "TEXT"},
        ],
    }, {
        "type": "create_table",
        "table": "shops",
        "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True},
            {"name": "country", "type": "TEXT", "not_null": True},
            {"name": "region_code", "type": "TEXT", "not_null": True},
        ],
    }, index_op("idx_regions_pk", "regions", ["country", "code"], unique=True)))
    con = runner.connect()
    con.execute("INSERT INTO regions VALUES ('FR', 'IDF', 'Paris')")
    con.execute("INSERT INTO shops VALUES (1, 'FR', 'IDF')")
    con.commit()
    con.close()
    res = runner.migrate_ok(mig(2, fk_op(
        name="fk_shops_region", table="shops", columns=["country", "region_code"],
        ref_table="regions", ref_columns=["country", "code"],
    )))
    assert parse_jsonl(res.stdout)[0] == {
        "event": "operation_applied", "type": "add_foreign_key", "table": "shops",
        "name": "fk_shops_region", "version": 2,
    }
    fks = sorted(fk_list(runner, "shops"), key=lambda r: r[1])
    assert [(r[3], r[4]) for r in fks] == [("country", "country"), ("region_code", "code")]
    assert {r[0] for r in fks} == {fks[0][0]}  # single constraint
    con = fk_connect(runner)
    try:
        con.execute("INSERT INTO shops VALUES (2, 'FR', 'IDF')")
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO shops VALUES (3, 'FR', 'NOPE')")
    finally:
        con.close()


def test_two_foreign_keys_on_same_table(runner):
    setup_base(runner, with_data=False)
    comments = {
        "type": "create_table",
        "table": "comments",
        "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
            {"name": "post_id", "type": "INTEGER", "not_null": True},
            {"name": "user_id", "type": "INTEGER", "not_null": True},
            {"name": "content", "type": "TEXT", "not_null": True},
            {"name": "created_at", "type": "TIMESTAMP", "default": "CURRENT_TIMESTAMP"},
        ],
    }
    res = runner.migrate_ok(mig(
        9,
        comments,
        fk_op("fk_comments_post_id", "comments", ["post_id"], "posts", ["id"], on_delete="CASCADE"),
        fk_op("fk_comments_user_id", "comments", ["user_id"], "users", ["id"], on_delete="CASCADE"),
        index_op("idx_comments_post_id", "comments", ["post_id"], unique=False),
        index_op("idx_comments_user_id", "comments", ["user_id"], unique=False),
        description="Add comments table with foreign keys and indexes",
    ))
    assert parse_jsonl(res.stdout) == [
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
    targets = {(r[2], r[3], r[4], r[6]) for r in fk_list(runner, "comments")}
    assert targets == {
        ("posts", "post_id", "id", "CASCADE"),
        ("users", "user_id", "id", "CASCADE"),
    }
    assert index_names(runner, "comments") == {"idx_comments_post_id", "idx_comments_user_id"}
    # cascade through users -> comments
    con = fk_connect(runner)
    try:
        con.execute("INSERT INTO users (id, email, name) VALUES (1, 'a', 'A')")
        con.execute("INSERT INTO posts (id, user_id, title) VALUES (1, 1, 't')")
        con.execute("INSERT INTO comments (post_id, user_id, content) VALUES (1, 1, 'c')")
        con.commit()
        con.execute("DELETE FROM posts WHERE id=1")
        con.commit()
        assert con.execute("SELECT COUNT(*) FROM comments").fetchone() == (0,)
    finally:
        con.close()


def test_foreign_key_violation_in_existing_data_fails(runner):
    setup_base(runner)
    con = runner.connect()
    con.execute("INSERT INTO posts (id, user_id, title) VALUES (4, 999, 'orphan')")
    con.commit()
    con.close()
    res = runner.migrate(mig(2, fk_op()))
    assert_error(res)
    assert "foreign key" in res.stderr.lower()
    assert fk_list(runner, "posts") == []
    assert runner.query("SELECT COUNT(*) FROM posts") == [(4,)]
    assert versions(runner) == [1]


def test_foreign_key_missing_referenced_table(runner):
    setup_base(runner)
    res = runner.migrate(mig(2, fk_op(ref_table="accounts")))
    assert_error(res)
    assert "accounts" in res.stderr
    assert fk_list(runner, "posts") == []


def test_foreign_key_missing_referenced_column(runner):
    setup_base(runner)
    res = runner.migrate(mig(2, fk_op(ref_columns=["uid"])))
    assert_error(res)
    assert "uid" in res.stderr
    assert fk_list(runner, "posts") == []


def test_foreign_key_missing_local_column(runner):
    setup_base(runner)
    res = runner.migrate(mig(2, fk_op(columns=["author_id"])))
    assert_error(res)
    assert "author_id" in res.stderr
    assert fk_list(runner, "posts") == []


def test_foreign_key_missing_table(runner):
    setup_base(runner)
    res = runner.migrate(mig(2, fk_op(table="articles")))
    assert_error(res)
    assert "articles" in res.stderr


def test_foreign_key_column_count_mismatch(runner):
    setup_base(runner)
    res = runner.migrate(mig(2, fk_op(columns=["user_id", "id"], ref_columns=["id"])))
    assert_error(res)
    assert fk_list(runner, "posts") == []


def test_foreign_key_incompatible_types(runner):
    setup_base(runner)
    # posts.title is TEXT, users.id is INTEGER
    res = runner.migrate(mig(2, fk_op(columns=["title"])))
    assert_error(res)
    assert fk_list(runner, "posts") == []


def test_foreign_key_duplicate_name_rejected(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, fk_op()))
    res = runner.migrate(mig(3, fk_op()))
    assert_error(res)
    assert "fk_posts_user_id" in res.stderr
    assert len(fk_list(runner, "posts")) == 1
    assert versions(runner) == [1, 2]


@pytest.mark.parametrize("missing", ["name", "columns", "references", "table"])
def test_foreign_key_missing_required_field(runner, missing):
    setup_base(runner, with_data=False)
    op = fk_op()
    del op[missing]
    res = runner.migrate(mig(2, op))
    assert_error(res)
    assert versions(runner) == [1]


def test_foreign_key_failure_rolls_back_whole_migration(runner):
    setup_base(runner)
    res = runner.migrate(mig(
        2,
        index_op("idx_posts_title", "posts", ["title"]),
        fk_op(),
        fk_op(name="fk_bad", ref_table="nope"),
    ))
    assert_error(res)
    assert fk_list(runner, "posts") == []
    assert index_names(runner, "posts") == set()
    assert versions(runner) == [1]
    assert runner.query("SELECT COUNT(*) FROM posts") == [(3,)]


# ---------------------------------------------------------------- drop_foreign_key


def test_example5_drop_foreign_key(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, fk_op(on_delete="CASCADE")))
    res = runner.migrate_ok(mig(10, {
        "type": "drop_foreign_key", "table": "posts", "name": "fk_posts_user_id",
    }, description="Remove foreign key constraint"))
    assert parse_jsonl(res.stdout) == [
        {"event": "operation_applied", "type": "drop_foreign_key", "table": "posts",
         "name": "fk_posts_user_id", "version": 10},
        {"event": "migration_complete", "version": 10, "operations_count": 1},
    ]
    assert fk_list(runner, "posts") == []
    # data and schema preserved
    assert runner.query("SELECT id, user_id, title, content FROM posts ORDER BY id") == [
        (1, 1, "first", "hello"),
        (2, 1, "second", None),
        (3, 2, "third", "x"),
    ]
    assert list(runner.columns("posts")) == ["id", "user_id", "title", "content", "created_at"]
    assert runner.columns("posts")["title"]["notnull"] == 1
    # no longer enforced
    con = fk_connect(runner)
    try:
        con.execute("INSERT INTO posts (user_id, title) VALUES (999, 'orphan')")
        con.commit()
        con.execute("DELETE FROM users WHERE id=1")
        con.commit()
        assert con.execute("SELECT COUNT(*) FROM posts").fetchone() == (4,)
    finally:
        con.close()


def test_drop_foreign_key_keeps_other_foreign_keys(runner):
    setup_base(runner, with_data=False)
    runner.migrate_ok(mig(2, {
        "type": "create_table",
        "table": "comments",
        "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True},
            {"name": "post_id", "type": "INTEGER", "not_null": True},
            {"name": "user_id", "type": "INTEGER", "not_null": True},
        ],
    },
        fk_op("fk_comments_post_id", "comments", ["post_id"], "posts", ["id"]),
        fk_op("fk_comments_user_id", "comments", ["user_id"], "users", ["id"], on_delete="CASCADE"),
    ))
    runner.migrate_ok(mig(3, {
        "type": "drop_foreign_key", "table": "comments", "name": "fk_comments_post_id",
    }))
    fks = fk_list(runner, "comments")
    assert [(r[2], r[3], r[4], r[6]) for r in fks] == [("users", "user_id", "id", "CASCADE")]


def test_drop_foreign_key_preserves_indexes_and_checks(runner):
    setup_base(runner)
    runner.migrate_ok(mig(
        2,
        fk_op(),
        index_op("idx_posts_user_id", "posts", ["user_id"]),
        check_op(name="chk_posts_title", table="posts", expression="length(title) > 0"),
    ))
    runner.migrate_ok(mig(3, {
        "type": "drop_foreign_key", "table": "posts", "name": "fk_posts_user_id",
    }))
    assert fk_list(runner, "posts") == []
    assert "idx_posts_user_id" in index_names(runner, "posts")
    assert index_columns(runner, "idx_posts_user_id") == ["user_id"]
    con = runner.connect()
    try:
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO posts (user_id, title) VALUES (1, '')")
    finally:
        con.close()


def test_drop_foreign_key_preserves_autoincrement(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, fk_op()))
    runner.migrate_ok(mig(3, {
        "type": "drop_foreign_key", "table": "posts", "name": "fk_posts_user_id",
    }))
    sql = runner.query("SELECT sql FROM sqlite_master WHERE name='posts'")[0][0]
    assert "AUTOINCREMENT" in sql.upper()
    con = runner.connect()
    con.execute("INSERT INTO posts (user_id, title) VALUES (1, 'new')")
    con.commit()
    con.close()
    assert runner.query("SELECT id FROM posts WHERE title='new'") == [(4,)]


def test_drop_foreign_key_nonexistent(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, fk_op()))
    res = runner.migrate(mig(3, {
        "type": "drop_foreign_key", "table": "posts", "name": "fk_nope",
    }))
    assert_error(res)
    assert "fk_nope" in res.stderr
    assert len(fk_list(runner, "posts")) == 1
    assert versions(runner) == [1, 2]


def test_drop_foreign_key_missing_table(runner):
    setup_base(runner)
    res = runner.migrate(mig(2, {
        "type": "drop_foreign_key", "table": "articles", "name": "fk_posts_user_id",
    }))
    assert_error(res)
    assert "articles" in res.stderr


def test_drop_then_readd_foreign_key_same_migration(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, fk_op()))
    runner.migrate_ok(mig(
        3,
        {"type": "drop_foreign_key", "table": "posts", "name": "fk_posts_user_id"},
        fk_op(on_delete="CASCADE"),
    ))
    fks = fk_list(runner, "posts")
    assert len(fks) == 1
    assert fks[0][6] == "CASCADE"


def test_drop_foreign_key_on_referenced_side_row_with_children_ok(runner):
    """Recreating the referencing table must not trip FK checks of other tables."""
    setup_base(runner)
    runner.migrate_ok(mig(2, {
        "type": "create_table",
        "table": "comments",
        "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True},
            {"name": "post_id", "type": "INTEGER", "not_null": True},
        ],
    }, fk_op("fk_comments_post_id", "comments", ["post_id"], "posts", ["id"], on_delete="CASCADE"),
        fk_op()))
    con = runner.connect()
    con.execute("INSERT INTO comments VALUES (1, 1)")
    con.commit()
    con.close()
    # posts is rebuilt; comments referencing posts must keep their rows
    runner.migrate_ok(mig(3, {
        "type": "drop_foreign_key", "table": "posts", "name": "fk_posts_user_id",
    }))
    assert runner.query("SELECT id, post_id FROM comments") == [(1, 1)]
    assert len(fk_list(runner, "comments")) == 1


# ---------------------------------------------------------------- create_index


def test_create_index_single_column(runner):
    setup_base(runner)
    res = runner.migrate_ok(mig(2, index_op("idx_users_email", "users", ["email"], unique=False)))
    assert parse_jsonl(res.stdout) == [
        {"event": "operation_applied", "type": "create_index", "name": "idx_users_email",
         "table": "users", "version": 2},
        {"event": "migration_complete", "version": 2, "operations_count": 1},
    ]
    assert "idx_users_email" in index_names(runner, "users")
    assert index_columns(runner, "idx_users_email") == ["email"]
    assert index_is_unique(runner, "idx_users_email", "users") is False


def test_example2_composite_index(runner):
    setup_base(runner)
    res = runner.migrate_ok(mig(
        7, index_op("idx_posts_user_created", "posts", ["user_id", "created_at"], unique=False),
        description="Add index for user posts queries",
    ))
    assert parse_jsonl(res.stdout) == [
        {"event": "operation_applied", "type": "create_index", "name": "idx_posts_user_created",
         "table": "posts", "version": 7},
        {"event": "migration_complete", "version": 7, "operations_count": 1},
    ]
    assert index_columns(runner, "idx_posts_user_created") == ["user_id", "created_at"]


def test_create_index_unique_default_false(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, index_op("idx_users_name", "users", ["name"])))
    assert index_is_unique(runner, "idx_users_name", "users") is False
    con = runner.connect()
    con.execute("INSERT INTO users (email, name) VALUES ('c@x.com', 'Ada')")
    con.commit()
    con.close()


def test_create_unique_index_enforced(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, index_op("idx_users_email", "users", ["email"], unique=True)))
    assert index_is_unique(runner, "idx_users_email", "users") is True
    con = runner.connect()
    try:
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO users (email, name) VALUES ('a@x.com', 'Dup')")
    finally:
        con.close()


def test_create_unique_composite_index_enforced(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, index_op("idx_posts_user_title", "posts", ["user_id", "title"],
                                      unique=True)))
    con = runner.connect()
    try:
        con.execute("INSERT INTO posts (user_id, title) VALUES (2, 'first')")
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO posts (user_id, title) VALUES (1, 'first')")
    finally:
        con.close()


def test_create_unique_index_on_duplicate_data_fails(runner):
    setup_base(runner)
    con = runner.connect()
    con.execute("INSERT INTO users (email, name) VALUES ('a@x.com', 'Dup')")
    con.commit()
    con.close()
    res = runner.migrate(mig(2, index_op("idx_users_email", "users", ["email"], unique=True)))
    assert_error(res)
    assert "idx_users_email" not in index_names(runner)
    assert versions(runner) == [1]


def test_create_index_duplicate_name(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, index_op("idx_users_email", "users", ["email"])))
    res = runner.migrate(mig(3, index_op("idx_users_email", "users", ["name"])))
    assert_error(res)
    assert "index 'idx_users_email' already exists" in res.stderr
    assert index_columns(runner, "idx_users_email") == ["email"]
    assert versions(runner) == [1, 2]


def test_create_index_duplicate_name_across_tables(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, index_op("idx_shared", "users", ["email"])))
    res = runner.migrate(mig(3, index_op("idx_shared", "posts", ["title"])))
    assert_error(res)
    assert "already exists" in res.stderr
    assert index_names(runner, "posts") == set()


def test_create_index_duplicate_name_in_same_migration(runner):
    setup_base(runner)
    res = runner.migrate(mig(
        2,
        index_op("idx_a", "users", ["email"]),
        index_op("idx_a", "users", ["name"]),
    ))
    assert_error(res)
    assert "already exists" in res.stderr
    assert "idx_a" not in index_names(runner)


def test_create_index_missing_table(runner):
    setup_base(runner)
    res = runner.migrate(mig(2, index_op("idx_x", "articles", ["id"])))
    assert_error(res)
    assert "articles" in res.stderr


def test_create_index_missing_column(runner):
    setup_base(runner)
    res = runner.migrate(mig(2, index_op("idx_x", "users", ["email", "phone"])))
    assert_error(res)
    assert "phone" in res.stderr
    assert "idx_x" not in index_names(runner)


@pytest.mark.parametrize("missing", ["name", "table", "columns"])
def test_create_index_missing_required_field(runner, missing):
    setup_base(runner)
    op = index_op("idx_x", "users", ["email"])
    del op[missing]
    res = runner.migrate(mig(2, op))
    assert_error(res)
    assert versions(runner) == [1]


def test_create_index_empty_columns_rejected(runner):
    setup_base(runner)
    res = runner.migrate(mig(2, index_op("idx_x", "users", [])))
    assert_error(res)
    assert "idx_x" not in index_names(runner)


def test_create_index_on_empty_table_then_insert(runner):
    setup_base(runner, with_data=False)
    runner.migrate_ok(mig(2, index_op("idx_users_email", "users", ["email"], unique=True)))
    con = runner.connect()
    con.execute("INSERT INTO users (email, name) VALUES ('z@x.com', 'Z')")
    con.commit()
    try:
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO users (email, name) VALUES ('z@x.com', 'Z2')")
    finally:
        con.close()


def test_create_index_on_table_created_in_same_migration(runner):
    res = runner.migrate_ok(mig(1, USERS, index_op("idx_users_email", "users", ["email"])))
    assert [e["type"] for e in parse_jsonl(res.stdout)[:-1]] == ["create_table", "create_index"]
    assert "idx_users_email" in index_names(runner, "users")


# ---------------------------------------------------------------- drop_index


def test_drop_index(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, index_op("idx_users_email", "users", ["email"], unique=True)))
    res = runner.migrate_ok(mig(3, {"type": "drop_index", "name": "idx_users_email"}))
    events = parse_jsonl(res.stdout)
    assert len(events) == 2
    assert events[0]["event"] == "operation_applied"
    assert events[0]["type"] == "drop_index"
    assert events[0]["name"] == "idx_users_email"
    assert events[0]["version"] == 3
    assert events[1] == {"event": "migration_complete", "version": 3, "operations_count": 1}
    assert "idx_users_email" not in index_names(runner)
    # uniqueness no longer enforced
    con = runner.connect()
    con.execute("INSERT INTO users (email, name) VALUES ('a@x.com', 'Dup')")
    con.commit()
    con.close()
    assert versions(runner) == [1, 2, 3]


def test_drop_index_nonexistent(runner):
    setup_base(runner)
    res = runner.migrate(mig(2, {"type": "drop_index", "name": "idx_nope"}))
    assert_error(res)
    assert "idx_nope" in res.stderr
    assert versions(runner) == [1]


def test_drop_index_missing_name_rejected(runner):
    setup_base(runner)
    res = runner.migrate(mig(2, {"type": "drop_index"}))
    assert_error(res)
    assert versions(runner) == [1]


def test_drop_index_then_recreate_with_same_name(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, index_op("idx_u", "users", ["email"])))
    runner.migrate_ok(mig(3, {"type": "drop_index", "name": "idx_u"},
                          index_op("idx_u", "users", ["name", "email"])))
    assert index_columns(runner, "idx_u") == ["name", "email"]


def test_drop_index_rolled_back_on_failure(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, index_op("idx_u", "users", ["email"])))
    res = runner.migrate(mig(3, {"type": "drop_index", "name": "idx_u"},
                             {"type": "drop_index", "name": "idx_missing"}))
    assert_error(res)
    assert "idx_u" in index_names(runner)
    assert versions(runner) == [1, 2]


# ---------------------------------------------------------------- add_check_constraint


def test_example3_add_check_constraint(runner):
    setup_base(runner)
    res = runner.migrate_ok(mig(8, check_op(), description="Add age validation constraint"))
    assert parse_jsonl(res.stdout) == [
        {"event": "operation_applied", "type": "add_check_constraint", "table": "users",
         "name": "chk_users_age", "version": 8},
        {"event": "migration_complete", "version": 8, "operations_count": 1},
    ]
    # data preserved
    assert runner.query("SELECT id, email, name, age FROM users ORDER BY id") == [
        (1, "a@x.com", "Ada", 36), (2, "b@x.com", "Bob", 40),
    ]
    assert list(runner.columns("users")) == ["id", "email", "name", "age"]
    sql = runner.query("SELECT sql FROM sqlite_master WHERE name='users'")[0][0]
    assert "chk_users_age" in sql
    con = runner.connect()
    try:
        con.execute("INSERT INTO users (email, name, age) VALUES ('ok', 'ok', 150)")
        con.execute("INSERT INTO users (email, name, age) VALUES ('n', 'n', NULL)")
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO users (email, name, age) VALUES ('bad', 'bad', 151)")
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("UPDATE users SET age=-1 WHERE id=1")
    finally:
        con.close()


def test_check_constraint_violation_in_existing_data(runner):
    setup_base(runner)
    con = runner.connect()
    con.execute("INSERT INTO users (email, name, age) VALUES ('old', 'Old', 200)")
    con.commit()
    con.close()
    res = runner.migrate(mig(2, check_op()))
    assert_error(res)
    assert "check constraint" in res.stderr.lower()
    sql = runner.query("SELECT sql FROM sqlite_master WHERE name='users'")[0][0]
    assert "chk_users_age" not in sql
    assert runner.query("SELECT COUNT(*) FROM users") == [(3,)]
    assert versions(runner) == [1]


def test_check_constraint_duplicate_name(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, check_op()))
    res = runner.migrate(mig(3, check_op(expression="age < 100")))
    assert_error(res)
    assert "chk_users_age" in res.stderr
    assert versions(runner) == [1, 2]
    con = runner.connect()
    con.execute("INSERT INTO users (email, name, age) VALUES ('c', 'c', 120)")
    con.commit()
    con.close()


def test_check_constraint_same_name_on_different_tables_allowed(runner):
    setup_base(runner)
    runner.migrate_ok(mig(
        2,
        check_op(name="chk_nonempty", table="users", expression="length(name) > 0"),
        check_op(name="chk_nonempty", table="posts", expression="length(title) > 0"),
    ))
    con = runner.connect()
    try:
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO users (email, name) VALUES ('e', '')")
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO posts (user_id, title) VALUES (1, '')")
    finally:
        con.close()


def test_check_constraint_missing_table(runner):
    setup_base(runner)
    res = runner.migrate(mig(2, check_op(table="accounts")))
    assert_error(res)
    assert "accounts" in res.stderr


def test_check_constraint_invalid_expression(runner):
    setup_base(runner)
    res = runner.migrate(mig(2, check_op(expression="age >= AND")))
    assert_error(res)
    assert versions(runner) == [1]
    assert runner.query("SELECT COUNT(*) FROM users") == [(2,)]


@pytest.mark.parametrize("missing", ["name", "table", "expression"])
def test_check_constraint_missing_required_field(runner, missing):
    setup_base(runner)
    op = check_op()
    del op[missing]
    res = runner.migrate(mig(2, op))
    assert_error(res)
    assert versions(runner) == [1]


def test_multiple_check_constraints_on_table(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, check_op()))
    runner.migrate_ok(mig(3, check_op(name="chk_users_name", expression="length(name) >= 2")))
    con = runner.connect()
    try:
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO users (email, name, age) VALUES ('e', 'X', 10)")
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO users (email, name, age) VALUES ('e', 'Xy', 500)")
    finally:
        con.close()


def test_add_check_constraint_preserves_indexes_and_foreign_keys(runner):
    setup_base(runner)
    runner.migrate_ok(mig(
        2,
        fk_op(on_delete="CASCADE"),
        index_op("idx_posts_user_id", "posts", ["user_id"]),
        index_op("idx_users_email", "users", ["email"], unique=True),
    ))
    runner.migrate_ok(mig(
        3,
        check_op(),
        check_op(name="chk_posts_title", table="posts", expression="length(title) > 0"),
    ))
    assert index_names(runner) == {"idx_posts_user_id", "idx_users_email"}
    assert index_is_unique(runner, "idx_users_email", "users") is True
    fks = fk_list(runner, "posts")
    assert [(r[2], r[3], r[4], r[6]) for r in fks] == [("users", "user_id", "id", "CASCADE")]
    # posts must still be intact after users was rebuilt
    assert runner.query("SELECT COUNT(*) FROM posts") == [(3,)]
    con = fk_connect(runner)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO posts (user_id, title) VALUES (999, 'x')")
        con.execute("DELETE FROM users WHERE id=1")
        con.commit()
        assert con.execute("SELECT id FROM posts").fetchall() == [(3,)]
    finally:
        con.close()


# ---------------------------------------------------------------- drop_check_constraint


def test_drop_check_constraint(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, check_op()))
    res = runner.migrate_ok(mig(3, {
        "type": "drop_check_constraint", "table": "users", "name": "chk_users_age",
    }))
    assert parse_jsonl(res.stdout) == [
        {"event": "operation_applied", "type": "drop_check_constraint", "table": "users",
         "name": "chk_users_age", "version": 3},
        {"event": "migration_complete", "version": 3, "operations_count": 1},
    ]
    sql = runner.query("SELECT sql FROM sqlite_master WHERE name='users'")[0][0]
    assert "chk_users_age" not in sql
    con = runner.connect()
    con.execute("INSERT INTO users (email, name, age) VALUES ('c', 'c', 999)")
    con.commit()
    con.close()
    assert runner.query("SELECT COUNT(*) FROM users") == [(3,)]
    assert list(runner.columns("users")) == ["id", "email", "name", "age"]


def test_drop_check_constraint_keeps_other_checks(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, check_op(), check_op(name="chk_users_name",
                                                  expression="length(name) >= 2")))
    runner.migrate_ok(mig(3, {
        "type": "drop_check_constraint", "table": "users", "name": "chk_users_age",
    }))
    con = runner.connect()
    try:
        con.execute("INSERT INTO users (email, name, age) VALUES ('e', 'Xy', 500)")
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO users (email, name, age) VALUES ('e', 'X', 10)")
    finally:
        con.close()


def test_drop_check_constraint_preserves_indexes_and_foreign_keys(runner):
    setup_base(runner)
    runner.migrate_ok(mig(
        2,
        fk_op(),
        index_op("idx_posts_user_created", "posts", ["user_id", "created_at"]),
        check_op(name="chk_posts_title", table="posts", expression="length(title) > 0"),
    ))
    runner.migrate_ok(mig(3, {
        "type": "drop_check_constraint", "table": "posts", "name": "chk_posts_title",
    }))
    assert index_columns(runner, "idx_posts_user_created") == ["user_id", "created_at"]
    assert len(fk_list(runner, "posts")) == 1
    con = fk_connect(runner)
    try:
        con.execute("INSERT INTO posts (user_id, title) VALUES (1, '')")
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO posts (user_id, title) VALUES (999, 'x')")
    finally:
        con.close()


def test_drop_check_constraint_nonexistent(runner):
    setup_base(runner)
    res = runner.migrate(mig(2, {
        "type": "drop_check_constraint", "table": "users", "name": "chk_nope",
    }))
    assert_error(res)
    assert "chk_nope" in res.stderr
    assert versions(runner) == [1]


def test_drop_check_constraint_missing_table(runner):
    setup_base(runner)
    res = runner.migrate(mig(2, {
        "type": "drop_check_constraint", "table": "accounts", "name": "chk_users_age",
    }))
    assert_error(res)
    assert "accounts" in res.stderr


def test_check_constraint_failure_rolls_back_whole_migration(runner):
    setup_base(runner)
    res = runner.migrate(mig(
        2,
        check_op(),
        index_op("idx_users_email", "users", ["email"]),
        {"type": "drop_check_constraint", "table": "users", "name": "chk_nope"},
    ))
    assert_error(res)
    sql = runner.query("SELECT sql FROM sqlite_master WHERE name='users'")[0][0]
    assert "chk_users_age" not in sql
    assert index_names(runner) == set()
    assert versions(runner) == [1]
    con = runner.connect()
    con.execute("INSERT INTO users (email, name, age) VALUES ('c', 'c', 999)")
    con.commit()
    con.close()


# ---------------------------------------------------------------- interaction with earlier ops


def test_drop_column_preserves_foreign_keys_and_checks(runner):
    setup_base(runner)
    runner.migrate_ok(mig(
        2,
        fk_op(on_delete="CASCADE"),
        check_op(name="chk_posts_title", table="posts", expression="length(title) > 0"),
    ))
    runner.migrate_ok(mig(3, {"type": "drop_column", "table": "posts", "column": "content"}))
    assert list(runner.columns("posts")) == ["id", "user_id", "title", "created_at"]
    fks = fk_list(runner, "posts")
    assert [(r[2], r[3], r[4], r[6]) for r in fks] == [("users", "user_id", "id", "CASCADE")]
    con = fk_connect(runner)
    try:
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO posts (user_id, title) VALUES (1, '')")
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("INSERT INTO posts (user_id, title) VALUES (999, 'x')")
    finally:
        con.close()


def test_drop_column_preserves_indexes_on_remaining_columns(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, index_op("idx_posts_title", "posts", ["title"], unique=True)))
    runner.migrate_ok(mig(3, {"type": "drop_column", "table": "posts", "column": "content"}))
    assert index_columns(runner, "idx_posts_title") == ["title"]
    assert index_is_unique(runner, "idx_posts_title", "posts") is True


def test_previous_checkpoint_ops_still_work_with_constraints(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, fk_op(), check_op()))
    res = runner.migrate_ok(mig(
        3,
        {"type": "add_column", "table": "users",
         "column": {"name": "status", "type": "TEXT", "not_null": False}},
        {"type": "backfill_data", "table": "users", "column": "status", "value": "'active'"},
    ))
    assert parse_jsonl(res.stdout)[-1] == {
        "event": "migration_complete", "version": 3, "operations_count": 2
    }
    assert runner.query("SELECT status FROM users ORDER BY id") == [("active",), ("active",)]


def test_data_update_violating_check_in_migration_fails(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, check_op()))
    res = runner.migrate(mig(3, {
        "type": "backfill_data", "table": "users", "column": "age", "value": 500,
    }))
    assert_error(res)
    assert runner.query("SELECT age FROM users ORDER BY id") == [(36,), (40,)]


def test_foreign_keys_enforced_during_migration_data_ops(runner):
    setup_base(runner)
    runner.migrate_ok(mig(2, fk_op()))
    res = runner.migrate(mig(3, {
        "type": "backfill_data", "table": "posts", "column": "user_id", "value": 999,
    }))
    assert_error(res)
    assert "foreign key" in res.stderr.lower()
    assert runner.query("SELECT user_id FROM posts ORDER BY id") == [(1,), (1,), (2,)]
