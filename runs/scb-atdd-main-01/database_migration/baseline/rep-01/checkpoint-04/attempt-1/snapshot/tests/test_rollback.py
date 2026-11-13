"""Ad-hoc tests for rollback support. Run: python tests/test_rollback.py"""
import json
import os
import sqlite3
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "migration_tool.py")

M = {
    1: {"description": "Create users table", "operations": [
        {"type": "create_table", "table": "users", "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True},
            {"name": "email", "type": "TEXT", "not_null": True, "default": "'x'"},
            {"name": "first_name", "type": "TEXT"},
            {"name": "last_name", "type": "TEXT"}]}]},
    2: {"description": "Add age column", "operations": [
        {"type": "add_column", "table": "users",
         "column": {"name": "age", "type": "INTEGER", "default": "0"}}]},
    3: {"description": "Create posts table", "operations": [
        {"type": "create_table", "table": "posts", "columns": [
            {"name": "id", "type": "INTEGER", "primary_key": True},
            {"name": "user_id", "type": "INTEGER"}]}]},
    4: {"description": "Add foreign key", "operations": [
        {"type": "add_foreign_key", "table": "posts", "name": "fk_posts_user_id",
         "columns": ["user_id"], "references": {"table": "users", "columns": ["id"]}}]},
    5: {"description": "Add computed column", "operations": [
        {"type": "add_column", "table": "users", "column": {"name": "full_name", "type": "TEXT"}},
        {"type": "transform_data", "table": "users", "transformations": [
            {"column": "full_name", "expression": "first_name || ' ' || last_name"}]}]},
    6: {"description": "Add and compute full_name", "operations": [
        {"type": "add_column", "table": "users", "column": {"name": "full_name", "type": "TEXT"}},
        {"type": "transform_data", "table": "users", "transformations": [
            {"column": "full_name", "expression": "first_name || ' ' || last_name"}]}],
        "rollback_operations": [{"type": "drop_column", "table": "users", "column": "full_name"}]},
    7: {"description": "Migrate email to email_address", "operations": [
        {"type": "create_index", "table": "users", "name": "idx_email", "columns": ["email"],
         "unique": True},
        {"type": "add_column", "table": "users",
         "column": {"name": "email_address", "type": "TEXT"}},
        {"type": "migrate_column_data", "table": "users", "from_column": "email",
         "to_column": "email_address"},
        {"type": "drop_column", "table": "users", "column": "email"}]},
    8: {"description": "drops", "operations": [
        {"type": "drop_foreign_key", "table": "posts", "name": "fk_posts_user_id"},
        {"type": "add_check_constraint", "table": "users", "name": "ck_age",
         "expression": "age >= 0"},
        {"type": "create_index", "table": "users", "name": "idx_age", "columns": ["age"]},
        {"type": "drop_index", "name": "idx_age"},
        {"type": "drop_check_constraint", "table": "users", "name": "ck_age"},
        {"type": "drop_column", "table": "users", "column": "age"}]},
}

tmp = tempfile.mkdtemp(dir=os.environ.get("TMPDIR"))
db = os.path.join(tmp, "app.db")


def run(*args):
    p = subprocess.run([sys.executable, TOOL] + list(args), capture_output=True, text=True)
    return p.returncode, [json.loads(l) for l in p.stdout.splitlines()], p.stderr.strip()


def migrate(v):
    path = os.path.join(tmp, "m%d.json" % v)
    with open(path, "w") as fh:
        json.dump(dict(M[v], version=v), fh)
    rc, out, err = run("migrate", path, db)
    assert rc == 0, (v, err)


def sql(q):
    c = sqlite3.connect(db)
    try:
        r = c.execute(q).fetchall()
        c.commit()
        return r
    finally:
        c.close()


def schema(t):
    return sql("SELECT sql FROM sqlite_master WHERE name='%s'" % t)


def show(label, res):
    print("---", label, "rc=%d" % res[0], res[2])
    for e in res[1]:
        print("  ", json.dumps(e))


show("empty db", run("rollback", db))
for v in (1, 2, 3, 4):
    migrate(v)
sql("INSERT INTO users(id,email,first_name,last_name,age) VALUES "
    "(1,'a@x','A','B',30),(2,'b@x','C','D',NULL)")
sql("INSERT INTO posts VALUES (1,1)")
show("rollback last", run("rollback", db))
print(schema("posts"))
migrate(4)
show("count 2", run("rollback", db, "--count", "2"))
for v in (3, 4, 5):
    migrate(v)
show("irreversible", run("rollback", db))
show("not found", run("rollback", db, "--to-version", "10"))
sql("DELETE FROM _migrations WHERE version=5")
sql("ALTER TABLE users DROP COLUMN full_name")
show("to-version 2", run("rollback", db, "--to-version", "2"))
for v in (3, 4, 6, 7, 8):
    migrate(v)
print(sql("SELECT * FROM users"))
print(json.loads(sql("SELECT operations FROM _migrations WHERE version=8")[0][0])[-1])
show("rollback 8", run("rollback", db))
print(schema("users"), schema("posts"), sql("SELECT * FROM users"))
print(sql("SELECT name FROM sqlite_master WHERE type='index'"))
show("rollback 7", run("rollback", db))
print(schema("users"), sql("SELECT * FROM users"))
print(sql("SELECT name FROM sqlite_master WHERE type='index'"))
show("rollback 6", run("rollback", db))
show("re-apply 6..8", (0, [], ""))
for v in (6, 7, 8):
    migrate(v)
show("rollback to 4", run("rollback", db, "--to-version", "4"))
migrate(8)  # drops fk
sql("INSERT INTO posts VALUES (2, 99)")
show("fk violation restoring dropped fk", run("rollback", db))
print(sql("SELECT version FROM _migrations"))
sql("DELETE FROM posts WHERE id=2")
sql("CREATE TABLE other (id INTEGER, uid INTEGER REFERENCES users(id))")
show("fk violation dropping referenced table", run("rollback", db, "--to-version", "0"))
print(sql("SELECT version FROM _migrations"), schema("users"))
sql("DROP TABLE other")
sql("DROP TABLE posts")
show("table missing", run("rollback", db, "--to-version", "2"))
show("bad args", run("rollback", db, "--count", "x"))
show("re-apply after rollback", run("rollback", db, "--to-version", "7"))
migrate(8)
