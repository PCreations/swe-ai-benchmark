"""Tests for the appctl_db options and migration-history API."""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import appctl_db  # noqa: E402


def _db(tmp_path):
    return appctl_db.Database(str(tmp_path / "db" / "appctl.sqlite")).connect()


def test_options_roundtrip_and_upsert(tmp_path):
    db = _db(tmp_path)
    assert db.get_option("missing") is False
    db.set_option("k", 5)
    assert db.get_option("k") == "5"
    evil = "x'; DROP TABLE options;--"
    db.set_option("k", evil)
    assert db.get_option("k") == evil
    db.close()
    assert _db(tmp_path).get_option("k") == evil


def test_migration_history(tmp_path):
    db = _db(tmp_path)
    db.add_migration("b", "db")
    db.add_migration("a", "db")
    db.add_migration("c", "other")
    assert db.get_migrations("db") == ["a", "b"]
    assert db.is_migrated("b", "db")
    stamp = db.conn.execute(
        "SELECT modified_on FROM migrations WHERE migration='a'").fetchone()[0]
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", stamp)
    db.remove_migration("b", "db")
    assert not db.is_migrated("b", "db")
    assert db.get_migrations() == ["a", "c"]
