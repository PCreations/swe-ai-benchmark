"""Unit tests for the state store API (options + migration history)."""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import state_db  # noqa: E402


def make(tmp_path):
    return state_db.StateDB(str(tmp_path / "db")).connect()


def test_options_roundtrip_and_upsert(tmp_path):
    db = make(tmp_path)
    assert db.get_option("missing") is False
    db.update_option("k", 5)
    assert db.get_option("k") == "5"
    db.update_option("k", "x'; DROP TABLE options; --")
    assert db.get_option("k") == "x'; DROP TABLE options; --"
    row = db.conn.execute("SELECT modified_on FROM options WHERE key='k'").fetchone()
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", row[0])
    db.close()
    db = make(tmp_path)
    assert db.get_option("k") == "x'; DROP TABLE options; --"
    db.close()


def test_migration_history(tmp_path):
    db = make(tmp_path)
    db.insert_migration("b_mig", "db")
    db.insert_migration("a_mig", "db")
    db.insert_migration("c_mig", "file")
    assert [m["migration"] for m in db.get_migrations()] == ["a_mig", "b_mig", "c_mig"]
    assert [m["migration"] for m in db.get_migrations("db")] == ["a_mig", "b_mig"]
    assert db.is_migration_applied("a_mig")
    db.delete_migration("a_mig")
    assert not db.is_migration_applied("a_mig")
    db.close()
