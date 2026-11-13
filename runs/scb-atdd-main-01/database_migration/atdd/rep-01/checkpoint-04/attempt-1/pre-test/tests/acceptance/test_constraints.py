"""Acceptance tests for checkpoint 3: foreign keys, indexes and check constraints."""
import sqlite3

import pytest


def mig(version, ops, description="desc"):
    return {"version": version, "description": description, "operations": ops}


def assert_error(result, *fragments):
    assert result.returncode == 1, (result.stdout, result.stderr)
    assert "Error:" in result.stderr
    low = result.stderr.lower()
    for f in fragments:
        assert f.lower() in low, result.stderr
    assert not any(l.strip().startswith('{"event": "migration_complete"')
                   for l in result.stdout.splitlines())


USERS = mig(1, [{
    "type": "create_table", "table": "users",
    "columns": [
        {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
        {"name": "email", "type": "TEXT", "not_null": True, "unique": True},
        {"name": "name", "type": "TEXT", "not_null": True},
        {"name": "age", "type": "INTEGER"},
    ],
}], "Create users")

POSTS = {
    "type": "create_table", "table": "posts",
    "columns": [
        {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
        {"name": "user_id", "type": "INTEGER", "not_null": True},
        {"name": "title", "type": "TEXT", "not_null": True},
        {"name": "content", "type": "TEXT", "not_null": False},
        {"name": "created_at", "type": "TIMESTAMP"},
    ],
}

FK_POSTS = {
    "type": "add_foreign_key", "table": "posts", "name": "fk_posts_user_id",
    "columns": ["user_id"], "references": {"table": "users", "columns": ["id"]},
    "on_delete": "CASCADE",
}


def sql(runner, statement, params=(), fk=False):
    con = runner.connect()
    try:
        if fk:
            con.execute("PRAGMA foreign_keys = ON")
        rows = con.execute(statement, params).fetchall()
        con.commit()
        return rows
    finally:
        con.close()


def ok(runner, migration):
    r = runner.migrate(migration)
    assert r.returncode == 0, (r.stdout, r.stderr)
    return r


def setup_users(runner, rows=((1, "a@x", "Ann", 30), (2, "b@x", "Bob", 40))):
    ok(runner, USERS)
    con = runner.connect()
    con.executemany("INSERT INTO users (id, email, name, age) VALUES (?,?,?,?)", rows)
    con.commit()
    con.close()


def setup_posts(runner, posts=((1, 1, "p1"), (2, 2, "p2"), (3, 1, "p3"))):
    setup_users(runner)
    ok(runner, mig(2, [POSTS]))
    con = runner.connect()
    con.executemany("INSERT INTO posts (id, user_id, title) VALUES (?,?,?)", posts)
    con.commit()
    con.close()


def fk_list(runner, table):
    # rows: id, seq, table, from, to, on_update, on_delete, match
    return sql(runner, f'PRAGMA foreign_key_list("{table}")')


def index_names(runner):
    return {r[0] for r in sql(runner, "SELECT name FROM sqlite_master WHERE type='index'")}


def index_cols(runner, name):
    return [r[2] for r in sql(runner, f'PRAGMA index_info("{name}")')]


def index_unique(runner, table, name):
    for r in sql(runner, f'PRAGMA index_list("{table}")'):
        if r[1] == name:
            return bool(r[2])
    raise AssertionError(f"index {name} not found")


def versions(runner):
    return [v for v, _ in runner.migrations()]


# ---------------------------------------------------------------- add_foreign_key

def test_example1_create_table_and_add_foreign_key(runner):
    setup_users(runner)
    posts = dict(POSTS)
    posts["columns"] = POSTS["columns"][:4]
    r = ok(runner, mig(6, [posts, FK_POSTS], "Create posts table with foreign key to users"))
    assert runner.events(r) == [
        {"event": "operation_applied", "type": "create_table", "table": "posts", "version": 6},
        {"event": "operation_applied", "type": "add_foreign_key", "table": "posts",
         "name": "fk_posts_user_id", "version": 6},
        {"event": "migration_complete", "version": 6, "operations_count": 2},
    ]
    fks = fk_list(runner, "posts")
    assert len(fks) == 1
    assert fks[0][2] == "users" and fks[0][3] == "user_id" and fks[0][4] == "id"
    assert fks[0][6].upper() == "CASCADE"


def test_foreign_key_preserves_existing_data_and_cascades(runner):
    setup_posts(runner)
    ok(runner, mig(3, [FK_POSTS]))
    assert sql(runner, "SELECT id, user_id, title FROM posts ORDER BY id") == [
        (1, 1, "p1"), (2, 2, "p2"), (3, 1, "p3")]
    sql(runner, "DELETE FROM users WHERE id = 1", fk=True)
    assert sql(runner, "SELECT id FROM posts ORDER BY id") == [(2,)]


def test_foreign_key_enforced_on_insert(runner):
    setup_posts(runner)
    ok(runner, mig(3, [FK_POSTS]))
    with pytest.raises(sqlite3.IntegrityError):
        sql(runner, "INSERT INTO posts (user_id, title) VALUES (99, 'x')", fk=True)


def test_foreign_key_on_update_and_on_delete_actions(runner):
    setup_posts(runner)
    fk = dict(FK_POSTS, on_delete="SET NULL", on_update="RESTRICT")
    # user_id is NOT NULL in POSTS; use a nullable column table instead
    ok(runner, mig(3, [{
        "type": "create_table", "table": "notes",
        "columns": [{"name": "id", "type": "INTEGER", "primary_key": True},
                    {"name": "owner", "type": "INTEGER"}],
    }, dict(fk, table="notes", name="fk_notes_owner", columns=["owner"])]))
    fks = fk_list(runner, "notes")
    assert len(fks) == 1
    assert fks[0][5].upper() == "RESTRICT"
    assert fks[0][6].upper() == "SET NULL"
    sql(runner, "INSERT INTO notes (id, owner) VALUES (1, 2)")
    sql(runner, "DELETE FROM users WHERE id = 2", fk=True)
    assert sql(runner, "SELECT id, owner FROM notes") == [(1, None)]


def test_foreign_key_default_action_restricts_delete(runner):
    setup_posts(runner)
    fk = {k: v for k, v in FK_POSTS.items() if k != "on_delete"}
    ok(runner, mig(3, [fk]))
    fks = fk_list(runner, "posts")
    assert len(fks) == 1 and fks[0][6].upper() == "NO ACTION"
    with pytest.raises(sqlite3.IntegrityError):
        sql(runner, "DELETE FROM users WHERE id = 1", fk=True)


def test_composite_foreign_key(runner):
    ok(runner, mig(1, [
        {"type": "create_table", "table": "parents",
         "columns": [{"name": "a", "type": "INTEGER", "not_null": True},
                     {"name": "b", "type": "INTEGER", "not_null": True}]},
        {"type": "create_index", "name": "uq_parents_ab", "table": "parents",
         "columns": ["a", "b"], "unique": True},
        {"type": "create_table", "table": "children",
         "columns": [{"name": "id", "type": "INTEGER", "primary_key": True},
                     {"name": "pa", "type": "INTEGER"},
                     {"name": "pb", "type": "INTEGER"}]},
        {"type": "add_foreign_key", "table": "children", "name": "fk_children_parent",
         "columns": ["pa", "pb"], "references": {"table": "parents", "columns": ["a", "b"]},
         "on_delete": "CASCADE"},
    ]))
    fks = sorted(fk_list(runner, "children"), key=lambda r: r[1])
    assert [(r[3], r[4]) for r in fks] == [("pa", "a"), ("pb", "b")]
    assert len({r[0] for r in fks}) == 1
    sql(runner, "INSERT INTO parents VALUES (1, 2)")
    sql(runner, "INSERT INTO children VALUES (1, 1, 2)", fk=True)
    with pytest.raises(sqlite3.IntegrityError):
        sql(runner, "INSERT INTO children VALUES (2, 1, 3)", fk=True)


def test_two_foreign_keys_example4(runner):
    setup_posts(runner)
    ok(runner, mig(3, [FK_POSTS]))
    r = ok(runner, mig(9, [
        {"type": "create_table", "table": "comments", "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True, "auto_increment": True},
            {"name": "post_id", "type": "INTEGER", "not_null": True},
            {"name": "user_id", "type": "INTEGER", "not_null": True},
            {"name": "content", "type": "TEXT", "not_null": True},
            {"name": "created_at", "type": "TIMESTAMP", "default": "CURRENT_TIMESTAMP"}]},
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
    ]))
    assert runner.events(r) == [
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
    assert {(r[2], r[3]) for r in fk_list(runner, "comments")} == {("posts", "post_id"), ("users", "user_id")}
    assert {"idx_comments_post_id", "idx_comments_user_id"} <= index_names(runner)
    sql(runner, "INSERT INTO comments (id, post_id, user_id, content) VALUES (1, 2, 2, 'c')", fk=True)
    sql(runner, "DELETE FROM users WHERE id = 2", fk=True)
    assert sql(runner, "SELECT COUNT(*) FROM comments") == [(0,)]


def test_add_foreign_key_violation_with_existing_data(runner):
    setup_posts(runner, posts=((1, 1, "p1"), (2, 99, "orphan")))
    r = runner.migrate(mig(3, [FK_POSTS]))
    assert_error(r, "foreign key violation")
    assert fk_list(runner, "posts") == []
    assert sql(runner, "SELECT id FROM posts ORDER BY id") == [(1,), (2,)]
    assert versions(runner) == [1, 2]


def test_add_foreign_key_missing_referenced_table(runner):
    setup_posts(runner)
    fk = dict(FK_POSTS, references={"table": "accounts", "columns": ["id"]})
    assert_error(runner.migrate(mig(3, [fk])), "accounts")
    assert fk_list(runner, "posts") == []


def test_add_foreign_key_missing_referenced_column(runner):
    setup_posts(runner)
    fk = dict(FK_POSTS, references={"table": "users", "columns": ["uid"]})
    assert_error(runner.migrate(mig(3, [fk])), "users.uid", "does not exist")


def test_add_foreign_key_missing_referencing_column(runner):
    setup_posts(runner)
    fk = dict(FK_POSTS, columns=["author_id"])
    assert_error(runner.migrate(mig(3, [fk])), "author_id")


def test_add_foreign_key_missing_table(runner):
    setup_users(runner)
    assert_error(runner.migrate(mig(2, [FK_POSTS])), "posts")


def test_add_foreign_key_column_count_mismatch(runner):
    setup_posts(runner)
    fk = dict(FK_POSTS, columns=["user_id", "id"])
    assert_error(runner.migrate(mig(3, [fk])))
    assert fk_list(runner, "posts") == []


def test_add_foreign_key_incompatible_types(runner):
    setup_posts(runner)
    fk = dict(FK_POSTS, columns=["title"])
    assert_error(runner.migrate(mig(3, [fk])))
    assert fk_list(runner, "posts") == []


@pytest.mark.parametrize("field", ["on_delete", "on_update"])
def test_add_foreign_key_invalid_action(runner, field):
    setup_posts(runner)
    fk = dict(FK_POSTS, **{field: "EXPLODE"})
    assert_error(runner.migrate(mig(3, [fk])))
    assert fk_list(runner, "posts") == []


def test_add_foreign_key_duplicate_name(runner):
    setup_posts(runner)
    ok(runner, mig(3, [FK_POSTS]))
    assert_error(runner.migrate(mig(4, [FK_POSTS])), "fk_posts_user_id")
    assert len(fk_list(runner, "posts")) == 1


def test_add_foreign_key_missing_required_field(runner):
    setup_posts(runner)
    fk = {k: v for k, v in FK_POSTS.items() if k != "references"}
    assert_error(runner.migrate(mig(3, [fk])))


# ---------------------------------------------------------------- drop_foreign_key

def test_drop_foreign_key_example5(runner):
    setup_posts(runner)
    ok(runner, mig(3, [FK_POSTS]))
    ok(runner, mig(4, [{"type": "create_index", "name": "idx_posts_title",
                        "table": "posts", "columns": ["title"]}]))
    r = ok(runner, mig(10, [{"type": "drop_foreign_key", "table": "posts", "name": "fk_posts_user_id"}]))
    assert runner.events(r) == [
        {"event": "operation_applied", "type": "drop_foreign_key", "table": "posts",
         "name": "fk_posts_user_id", "version": 10},
        {"event": "migration_complete", "version": 10, "operations_count": 1},
    ]
    assert fk_list(runner, "posts") == []
    assert sql(runner, "SELECT id, user_id, title FROM posts ORDER BY id") == [
        (1, 1, "p1"), (2, 2, "p2"), (3, 1, "p3")]
    assert [c[1] for c in runner.columns("posts")] == ["id", "user_id", "title", "content", "created_at"]
    assert "idx_posts_title" in index_names(runner)
    # FK no longer enforced
    sql(runner, "INSERT INTO posts (user_id, title) VALUES (99, 'x')", fk=True)
    assert versions(runner) == [1, 2, 3, 4, 10]


def test_drop_one_of_two_foreign_keys_keeps_other(runner):
    setup_posts(runner)
    ok(runner, mig(3, [
        {"type": "add_column", "table": "posts", "column": {"name": "editor_id", "type": "INTEGER"}},
        FK_POSTS,
        {"type": "add_foreign_key", "table": "posts", "name": "fk_posts_editor_id",
         "columns": ["editor_id"], "references": {"table": "users", "columns": ["id"]}},
    ]))
    assert len(fk_list(runner, "posts")) == 2
    ok(runner, mig(4, [{"type": "drop_foreign_key", "table": "posts", "name": "fk_posts_user_id"}]))
    fks = fk_list(runner, "posts")
    assert [(r[3], r[4]) for r in fks] == [("editor_id", "id")]


def test_drop_foreign_key_nonexistent(runner):
    setup_posts(runner)
    assert_error(runner.migrate(mig(3, [{"type": "drop_foreign_key", "table": "posts",
                                         "name": "fk_nope"}])), "fk_nope")


def test_drop_foreign_key_missing_table(runner):
    setup_users(runner)
    assert_error(runner.migrate(mig(2, [{"type": "drop_foreign_key", "table": "ghost",
                                         "name": "fk_x"}])), "ghost")


def test_add_then_drop_foreign_key_same_migration(runner):
    setup_posts(runner)
    ok(runner, mig(3, [FK_POSTS, {"type": "drop_foreign_key", "table": "posts",
                                   "name": "fk_posts_user_id"}]))
    assert fk_list(runner, "posts") == []


# ---------------------------------------------------------------- create_index / drop_index

def test_example2_composite_index(runner):
    setup_posts(runner)
    r = ok(runner, mig(7, [{"type": "create_index", "name": "idx_posts_user_created",
                            "table": "posts", "columns": ["user_id", "created_at"], "unique": False}],
                       "Add index for user posts queries"))
    assert runner.events(r) == [
        {"event": "operation_applied", "type": "create_index", "name": "idx_posts_user_created",
         "table": "posts", "version": 7},
        {"event": "migration_complete", "version": 7, "operations_count": 1},
    ]
    assert index_cols(runner, "idx_posts_user_created") == ["user_id", "created_at"]
    assert index_unique(runner, "posts", "idx_posts_user_created") is False


def test_create_index_default_not_unique(runner):
    setup_users(runner)
    ok(runner, mig(2, [{"type": "create_index", "name": "idx_users_name",
                        "table": "users", "columns": ["name"]}]))
    assert index_cols(runner, "idx_users_name") == ["name"]
    assert index_unique(runner, "users", "idx_users_name") is False
    sql(runner, "INSERT INTO users (email, name) VALUES ('c@x', 'Ann')")


def test_create_unique_index_enforces_uniqueness(runner):
    setup_users(runner)
    ok(runner, mig(2, [{"type": "create_index", "name": "uq_users_name",
                        "table": "users", "columns": ["name"], "unique": True}]))
    assert index_unique(runner, "users", "uq_users_name") is True
    with pytest.raises(sqlite3.IntegrityError):
        sql(runner, "INSERT INTO users (email, name) VALUES ('c@x', 'Ann')")


def test_create_unique_index_fails_on_duplicate_data(runner):
    setup_users(runner, rows=((1, "a@x", "Ann", 1), (2, "b@x", "Ann", 2)))
    r = runner.migrate(mig(2, [{"type": "create_index", "name": "uq_users_name",
                                "table": "users", "columns": ["name"], "unique": True}]))
    assert_error(r)
    assert "uq_users_name" not in index_names(runner)
    assert versions(runner) == [1]


def test_create_index_duplicate_name(runner):
    setup_users(runner)
    idx = {"type": "create_index", "name": "idx_users_email", "table": "users", "columns": ["email"]}
    ok(runner, mig(2, [idx]))
    assert_error(runner.migrate(mig(3, [dict(idx, columns=["name"])])),
                 "index 'idx_users_email' already exists")
    assert index_cols(runner, "idx_users_email") == ["email"]


def test_create_index_duplicate_name_across_tables(runner):
    setup_posts(runner)
    ok(runner, mig(3, [{"type": "create_index", "name": "idx_shared", "table": "users",
                        "columns": ["name"]}]))
    assert_error(runner.migrate(mig(4, [{"type": "create_index", "name": "idx_shared",
                                         "table": "posts", "columns": ["title"]}])),
                 "already exists")


def test_create_index_missing_table(runner):
    setup_users(runner)
    assert_error(runner.migrate(mig(2, [{"type": "create_index", "name": "idx_g",
                                         "table": "ghost", "columns": ["x"]}])), "ghost")


def test_create_index_missing_column(runner):
    setup_users(runner)
    assert_error(runner.migrate(mig(2, [{"type": "create_index", "name": "idx_g",
                                         "table": "users", "columns": ["name", "nope"]}])), "nope")
    assert "idx_g" not in index_names(runner)


def test_drop_index(runner):
    setup_users(runner)
    ok(runner, mig(2, [{"type": "create_index", "name": "idx_users_name",
                        "table": "users", "columns": ["name"]}]))
    r = ok(runner, mig(3, [{"type": "drop_index", "name": "idx_users_name"}]))
    evs = runner.events(r)
    assert evs[-1] == {"event": "migration_complete", "version": 3, "operations_count": 1}
    assert evs[0]["event"] == "operation_applied"
    assert evs[0]["type"] == "drop_index" and evs[0]["name"] == "idx_users_name"
    assert evs[0]["version"] == 3
    assert "idx_users_name" not in index_names(runner)


def test_drop_index_nonexistent(runner):
    setup_users(runner)
    assert_error(runner.migrate(mig(2, [{"type": "drop_index", "name": "idx_missing"}])),
                 "idx_missing")


def test_unique_index_drop_allows_duplicates(runner):
    setup_users(runner)
    ok(runner, mig(2, [{"type": "create_index", "name": "uq_users_name",
                        "table": "users", "columns": ["name"], "unique": True}]))
    ok(runner, mig(3, [{"type": "drop_index", "name": "uq_users_name"}]))
    sql(runner, "INSERT INTO users (email, name) VALUES ('c@x', 'Ann')")


# ---------------------------------------------------------------- check constraints

CHK_AGE = {"type": "add_check_constraint", "table": "users", "name": "chk_users_age",
           "expression": "age >= 0 AND age <= 150"}


def test_example3_add_check_constraint(runner):
    setup_users(runner)
    r = ok(runner, mig(8, [CHK_AGE], "Add age validation constraint"))
    assert runner.events(r) == [
        {"event": "operation_applied", "type": "add_check_constraint", "table": "users",
         "name": "chk_users_age", "version": 8},
        {"event": "migration_complete", "version": 8, "operations_count": 1},
    ]
    assert sql(runner, "SELECT id, email, name, age FROM users ORDER BY id") == [
        (1, "a@x", "Ann", 30), (2, "b@x", "Bob", 40)]
    with pytest.raises(sqlite3.IntegrityError):
        sql(runner, "INSERT INTO users (email, name, age) VALUES ('c@x', 'C', 200)")
    with pytest.raises(sqlite3.IntegrityError):
        sql(runner, "UPDATE users SET age = -1 WHERE id = 1")
    sql(runner, "INSERT INTO users (email, name, age) VALUES ('c@x', 'C', 100)")


def test_check_constraint_preserves_schema_indexes_and_constraints(runner):
    setup_users(runner)
    ok(runner, mig(2, [{"type": "create_index", "name": "idx_users_name",
                        "table": "users", "columns": ["name"]}]))
    ok(runner, mig(3, [CHK_AGE]))
    cols = runner.columns("users")
    assert [c[1] for c in cols] == ["id", "email", "name", "age"]
    by = {c[1]: c for c in cols}
    assert by["id"][5] == 1 and by["email"][3] == 1 and by["name"][3] == 1
    assert "idx_users_name" in index_names(runner)
    # email still unique
    with pytest.raises(sqlite3.IntegrityError):
        sql(runner, "INSERT INTO users (email, name, age) VALUES ('a@x', 'Z', 5)")


def test_check_constraint_preserves_foreign_keys(runner):
    setup_posts(runner)
    ok(runner, mig(3, [FK_POSTS]))
    ok(runner, mig(4, [{"type": "add_check_constraint", "table": "posts", "name": "chk_title",
                        "expression": "length(title) > 0"}]))
    fks = fk_list(runner, "posts")
    assert len(fks) == 1 and fks[0][2] == "users" and fks[0][6].upper() == "CASCADE"
    with pytest.raises(sqlite3.IntegrityError):
        sql(runner, "INSERT INTO posts (user_id, title) VALUES (1, '')")
    ok(runner, mig(5, [{"type": "drop_foreign_key", "table": "posts", "name": "fk_posts_user_id"}]))
    assert fk_list(runner, "posts") == []
    with pytest.raises(sqlite3.IntegrityError):
        sql(runner, "INSERT INTO posts (user_id, title) VALUES (1, '')")


def test_recreating_referenced_table_keeps_child_data(runner):
    setup_posts(runner)
    ok(runner, mig(3, [FK_POSTS]))
    ok(runner, mig(4, [CHK_AGE]))
    assert sql(runner, "SELECT COUNT(*) FROM posts") == [(3,)]
    assert fk_list(runner, "posts")[0][2] == "users"
    sql(runner, "DELETE FROM users WHERE id = 1", fk=True)
    assert sql(runner, "SELECT id FROM posts ORDER BY id") == [(2,)]


def test_add_check_constraint_violated_by_existing_data(runner):
    setup_users(runner, rows=((1, "a@x", "Ann", 30), (2, "b@x", "Bob", 200)))
    r = runner.migrate(mig(2, [CHK_AGE]))
    assert_error(r, "check constraint")
    sql(runner, "INSERT INTO users (email, name, age) VALUES ('c@x', 'C', 999)")
    assert versions(runner) == [1]


def test_add_check_constraint_duplicate_name(runner):
    setup_users(runner)
    ok(runner, mig(2, [CHK_AGE]))
    assert_error(runner.migrate(mig(3, [dict(CHK_AGE, expression="age < 100")])), "chk_users_age")
    sql(runner, "INSERT INTO users (email, name, age) VALUES ('c@x', 'C', 120)")


def test_add_check_constraint_missing_table(runner):
    setup_users(runner)
    assert_error(runner.migrate(mig(2, [dict(CHK_AGE, table="ghost")])), "ghost")


def test_two_check_constraints_and_drop_one(runner):
    setup_users(runner)
    ok(runner, mig(2, [CHK_AGE, {"type": "add_check_constraint", "table": "users",
                                  "name": "chk_users_name", "expression": "length(name) > 1"}]))
    with pytest.raises(sqlite3.IntegrityError):
        sql(runner, "INSERT INTO users (email, name, age) VALUES ('c@x', 'C', 10)")
    r = ok(runner, mig(3, [{"type": "drop_check_constraint", "table": "users", "name": "chk_users_age"}]))
    assert runner.events(r) == [
        {"event": "operation_applied", "type": "drop_check_constraint", "table": "users",
         "name": "chk_users_age", "version": 3},
        {"event": "migration_complete", "version": 3, "operations_count": 1},
    ]
    sql(runner, "INSERT INTO users (email, name, age) VALUES ('c@x', 'Cc', 999)")
    with pytest.raises(sqlite3.IntegrityError):
        sql(runner, "INSERT INTO users (email, name, age) VALUES ('d@x', 'D', 10)")
    assert sql(runner, "SELECT COUNT(*) FROM users") == [(3,)]


def test_drop_check_constraint_nonexistent(runner):
    setup_users(runner)
    assert_error(runner.migrate(mig(2, [{"type": "drop_check_constraint", "table": "users",
                                         "name": "chk_nope"}])), "chk_nope")


def test_drop_check_constraint_missing_table(runner):
    setup_users(runner)
    assert_error(runner.migrate(mig(2, [{"type": "drop_check_constraint", "table": "ghost",
                                         "name": "chk_x"}])), "ghost")


# ---------------------------------------------------------------- transactions / compat

def test_failure_rolls_back_all_constraint_operations(runner):
    setup_posts(runner)
    r = runner.migrate(mig(3, [
        FK_POSTS,
        {"type": "create_index", "name": "idx_posts_title", "table": "posts", "columns": ["title"]},
        CHK_AGE,
        {"type": "drop_index", "name": "idx_does_not_exist"},
    ]))
    assert_error(r, "idx_does_not_exist")
    assert fk_list(runner, "posts") == []
    assert "idx_posts_title" not in index_names(runner)
    sql(runner, "INSERT INTO users (email, name, age) VALUES ('c@x', 'C', 999)")
    assert versions(runner) == [1, 2]
    assert sql(runner, "SELECT COUNT(*) FROM posts") == [(3,)]


def test_drop_column_keeps_foreign_key_and_index(runner):
    setup_posts(runner)
    ok(runner, mig(3, [FK_POSTS, {"type": "create_index", "name": "idx_posts_title",
                                   "table": "posts", "columns": ["title"]}]))
    ok(runner, mig(4, [{"type": "drop_column", "table": "posts", "column": "content"}]))
    assert [c[1] for c in runner.columns("posts")] == ["id", "user_id", "title", "created_at"]
    assert fk_list(runner, "posts")[0][2] == "users"
    assert "idx_posts_title" in index_names(runner)
    ok(runner, mig(5, [{"type": "drop_foreign_key", "table": "posts", "name": "fk_posts_user_id"}]))
    assert fk_list(runner, "posts") == []


def test_constraint_migration_skipped_when_already_applied(runner):
    setup_users(runner)
    m = mig(2, [{"type": "create_index", "name": "idx_users_name", "table": "users", "columns": ["name"]}])
    ok(runner, m)
    r = ok(runner, m)
    assert runner.events(r) == [{"event": "migration_skipped", "version": 2, "reason": "already_applied"}]
