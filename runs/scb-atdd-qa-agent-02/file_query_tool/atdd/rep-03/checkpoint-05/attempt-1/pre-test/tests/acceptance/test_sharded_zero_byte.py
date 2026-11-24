"""QA round 1: a 0-byte shard file (the spec's "shard-0002.csv (empty)") must
contribute no rows and cause no error; the schema comes from the other shards."""
import shutil
from pathlib import Path

from conftest import check, run_query

HERE = Path(__file__).resolve().parent
SD = HERE / "sharded_data"
SHARDS = SD / "shards"
MIXED = SD / "mixed"

SPEC_SQL = (
    "SELECT p.id, sum(p.price) as spent, u.first_name FROM pampas as p "
    "INNER JOIN users as u on p.id = u.id GROUP BY p.id, u.first_name "
    "ORDER BY spent desc"
)
SPEC_ROWS = [
    ["4", "335.93", "Teodor"],
    ["33", "108.96", "Osmond"],
    ["3", "74.46", "Sheilah"],
    ["19", "54.97", "Darryl"],
    ["31", "53.47", "Othilia"],
    ["2", "48.97", "Darin"],
    ["5", "39.48", "Mirelle"],
    ["32", "6.78", "Gaylene"],
    ["1", "5.49", "Rori"],
]


def sharded(*specs):
    out = []
    for s in specs:
        out += ["--sharded", s]
    return out


def make_spec_layout(tmp_path):
    """Copy the spec example data, but make shard-0002.csv a 0-byte file."""
    data = tmp_path / "data"
    data.mkdir()
    shutil.copy(SD / "pampas.csv", data / "pampas.csv")
    shards = data / "shards"
    shutil.copytree(SHARDS, shards)
    (shards / "shard-0002.csv").write_bytes(b"")
    assert (shards / "shard-0002.csv").stat().st_size == 0
    return data, shards


def test_qa_minimal_zero_byte_shard(tmp_path):
    data = tmp_path / "data"
    shards = data / "shards"
    shards.mkdir(parents=True)
    (data / "pampas.csv").write_text("id,price\n1,5.49\n2,8.99\n", encoding="utf-8")
    (shards / "shard-0001.csv").write_text("id,first_name\n1,Rori\n", encoding="utf-8")
    (shards / "shard-0002.csv").write_bytes(b"")
    (shards / "shard-0003.csv").write_text("id,first_name\n2,Darin\n", encoding="utf-8")
    res = run_query(
        "SELECT p.id, u.first_name FROM pampas as p INNER JOIN users as u "
        "on p.id = u.id ORDER BY p.id",
        data=data,
        extra=sharded(f"users={shards}/shard-*.csv"),
    )
    check(res, ["id", "first_name"], [["1", "Rori"], ["2", "Darin"]], ordered=True)


def test_spec_example_with_zero_byte_shard(tmp_path):
    data, shards = make_spec_layout(tmp_path)
    res = run_query(SPEC_SQL, data=data, extra=sharded(f"users={shards}/shard-*.csv"))
    check(res, ["id", "spent", "first_name"], SPEC_ROWS, ordered=True)


def test_zero_byte_shard_adds_no_rows(tmp_path):
    data, shards = make_spec_layout(tmp_path)
    res = run_query(
        "SELECT COUNT(*) AS n, SUM(id) AS s FROM users",
        data=data,
        extra=sharded(f"users={shards}/shard-*.csv"),
    )
    check(res, ["n", "s"], [["17", "502"]])


def test_zero_byte_shard_with_multiple_sharded_flags(tmp_path):
    data, shards = make_spec_layout(tmp_path)
    sql = (
        "SELECT u.id, p.first_name FROM users AS u INNER JOIN people AS p "
        "ON u.id = p.id WHERE u.id > 45 ORDER BY u.id"
    )
    res = run_query(
        sql,
        data=data,
        extra=sharded(f"users={shards}/shard-*.csv", f"people={MIXED}/chunk-*"),
    )
    check(
        res,
        ["id", "first_name"],
        [["46", "Joice"], ["47", "Wilden"], ["48", "Irita"], ["49", "Juanita"], ["50", "Olivia"]],
        ordered=True,
    )


def test_spec_example_zero_byte_shard_with_second_sharded_flag(tmp_path):
    data, shards = make_spec_layout(tmp_path)
    res = run_query(
        SPEC_SQL,
        data=data,
        extra=sharded(f"users={shards}/shard-*.csv", f"people={MIXED}/chunk-*"),
    )
    check(res, ["id", "spent", "first_name"], SPEC_ROWS, ordered=True)
