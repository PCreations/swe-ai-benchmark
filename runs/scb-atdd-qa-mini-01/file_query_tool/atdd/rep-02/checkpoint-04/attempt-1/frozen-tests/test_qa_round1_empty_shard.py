"""QA round 1: an "empty" shard file is a completely empty (0-byte) file.

QA's checkpoint-3 `basic` and `multiple_sharded` scenarios failed with
"Error: Invalid file (missing header): .../shard-0002.csv". The spec example
lists `shard-0002.csv (empty)`; an empty shard contributes no rows and must
not abort the query. The existing tests only used a header-only shard.
"""
import shutil

from conftest import norm_rows
from test_sharded import (
    PAMPAS_CSV,
    SPEC_EXPECTED,
    SPEC_SQL,
    ok,
    users_lines,
)


def write_shards_zero_byte(shard_dir):
    header, body = users_lines()
    shard_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy(PAMPAS_CSV.parent.parent / "users.csv", shard_dir / "not_a_shard.csv")
    (shard_dir / "shard-0001.csv").write_text("\n".join([header] + body[:4]) + "\n")
    (shard_dir / "shard-0002.csv").write_bytes(b"")
    (shard_dir / "shard-0003.csv").write_text("\n".join([header] + body[4:8]) + "\n")
    (shard_dir / "shard-0014.csv").write_text("\n".join([header] + body[8:]) + "\n")


def test_basic_spec_example_with_zero_byte_shard(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    shutil.copy(PAMPAS_CSV, data / "pampas.csv")
    write_shards_zero_byte(tmp_path / "u_z_")
    header, rows = ok(data, SPEC_SQL, [f"users={tmp_path}/u_z_/shard-*.csv"])
    assert header == ["id", "spent", "first_name"]
    assert norm_rows(rows) == norm_rows(SPEC_EXPECTED)


def test_zero_byte_shard_contributes_no_rows(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    write_shards_zero_byte(tmp_path / "u_z_")
    header, rows = ok(
        data,
        "SELECT COUNT(*) AS n FROM users",
        [f"users={tmp_path}/u_z_/shard-*.csv"],
    )
    assert header == ["n"]
    assert rows == [["17"]]


def test_multiple_sharded_with_zero_byte_shard(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    write_shards_zero_byte(tmp_path / "u_z_")
    pdir = tmp_path / "p_z_"
    pdir.mkdir()
    lines = PAMPAS_CSV.read_text(encoding="utf-8").splitlines()
    ph, pb = lines[0], lines[1:]
    half = len(pb) // 2
    (pdir / "part-1.csv").write_text("\n".join([ph] + pb[:half]) + "\n")
    (pdir / "part-2.csv").write_bytes(b"")
    (pdir / "part-3.csv").write_text("\n".join([ph] + pb[half:]) + "\n")
    header, rows = ok(
        data,
        SPEC_SQL,
        [
            f"users={tmp_path}/u_z_/shard-*.csv",
            f"pampas={tmp_path}/p_z_/part-*.csv",
        ],
    )
    assert header == ["id", "spent", "first_name"]
    assert norm_rows(rows) == norm_rows(SPEC_EXPECTED)
