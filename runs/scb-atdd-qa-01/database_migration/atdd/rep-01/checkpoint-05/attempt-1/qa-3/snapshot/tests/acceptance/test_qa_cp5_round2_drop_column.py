"""QA round 2 of checkpoint 5: regression "foreign keys disabled during drop column".

drop_column recreates the table; the remaining column definitions (including
inline REFERENCES clauses with their actions, COLLATE and CHECK constraints)
must be kept exactly as declared, and data must not be lost through cascades.
"""

import json
import sqlite3

from conftest import query, run_tool


def test_drop_column_keeps_original_definitions(workdir):
    db = workdir / "app.db"
    conn = sqlite3.connect(str(db))
    conn.executescript(
        "CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT COLLATE NOCASE, age INTEGER);"
        "CREATE TABLE posts (id INTEGER PRIMARY KEY, "
        "user_id INTEGER REFERENCES users(id) ON DELETE CASCADE, "
        "score INTEGER CHECK (score >= 0), extra TEXT);"
        "INSERT INTO users VALUES (1, 'A', 30);"
        "INSERT INTO posts VALUES (1, 1, 5, 'x'), (2, 99, 1, 'y');")
    conn.commit()
    conn.close()
    for n, (table, column) in enumerate([("posts", "extra"), ("users", "age")], 1):
        path = workdir / f"m{n}.json"
        path.write_text(json.dumps({"version": n, "description": "drop", "operations": [
            {"type": "drop_column", "table": table, "column": column}]}))
        r = run_tool(["migrate", path, db], workdir)
        assert r.returncode == 0, r.stderr
    posts_sql = query(db, "SELECT sql FROM sqlite_master WHERE name='posts'")[0][0]
    assert "user_id INTEGER REFERENCES users(id) ON DELETE CASCADE" in posts_sql
    assert "CHECK (score >= 0)" in posts_sql
    users_sql = query(db, "SELECT sql FROM sqlite_master WHERE name='users'")[0][0]
    assert "COLLATE NOCASE" in users_sql
    assert query(db, "SELECT id, user_id, score FROM posts ORDER BY id") == [(1, 1, 5), (2, 99, 1)]
