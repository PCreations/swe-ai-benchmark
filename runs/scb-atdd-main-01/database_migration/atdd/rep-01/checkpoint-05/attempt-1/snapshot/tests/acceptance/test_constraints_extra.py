"""Additional checkpoint 3 tests: circular FKs, self references, FK checks on data ops."""
from test_constraints import FK_POSTS, assert_error, fk_list, mig, ok, setup_posts, sql, versions


def test_circular_foreign_key_rejected(runner):
    setup_posts(runner)
    ok(runner, mig(3, [FK_POSTS]))
    ok(runner, mig(4, [{"type": "add_column", "table": "users",
                        "column": {"name": "fav_post", "type": "INTEGER"}}]))
    r = runner.migrate(mig(5, [{"type": "add_foreign_key", "table": "users", "name": "fk_users_fav",
                                "columns": ["fav_post"],
                                "references": {"table": "posts", "columns": ["id"]}}]))
    assert_error(r, "circular")
    assert fk_list(runner, "users") == []


def test_self_referencing_foreign_key_allowed(runner):
    ok(runner, mig(1, [
        {"type": "create_table", "table": "nodes",
         "columns": [{"name": "id", "type": "INTEGER", "primary_key": True},
                     {"name": "parent_id", "type": "INTEGER"}]},
        {"type": "add_foreign_key", "table": "nodes", "name": "fk_nodes_parent",
         "columns": ["parent_id"], "references": {"table": "nodes", "columns": ["id"]}},
    ]))
    assert fk_list(runner, "nodes")[0][2] == "nodes"


def test_data_operation_creating_orphans_rolls_back(runner):
    setup_posts(runner)
    ok(runner, mig(3, [FK_POSTS]))
    r = runner.migrate(mig(4, [{"type": "backfill_data", "table": "posts",
                                "column": "user_id", "value": 99}]))
    assert_error(r, "foreign key violation")
    assert sql(runner, "SELECT user_id FROM posts ORDER BY id") == [(1,), (2,), (1,)]
    assert versions(runner) == [1, 2, 3]


def test_non_unique_referenced_column_rejected(runner):
    setup_posts(runner)
    fk = dict(FK_POSTS, columns=["title"], references={"table": "users", "columns": ["name"]})
    assert_error(runner.migrate(mig(3, [fk])), "unique")
