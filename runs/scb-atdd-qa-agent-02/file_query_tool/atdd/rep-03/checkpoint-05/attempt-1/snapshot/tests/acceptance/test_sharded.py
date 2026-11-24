"""Checkpoint 3: --sharded <table>=<glob> merges all files matching the glob
(lexicographic path order, any supported format) into a single table."""
from pathlib import Path

from conftest import ROOT, check, parse_csv_file, assert_rows, run_query

HERE = Path(__file__).resolve().parent
SD = HERE / "sharded_data"
SHARDS = SD / "shards"
MIXED = SD / "mixed"
ORDER = SD / "order"
BAD = SD / "bad"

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


def fails(res):
    assert res.returncode != 0, (
        f"expected failure\nstdout:\n{res.stdout}\nstderr:\n{res.stderr}"
    )


def test_spec_example_join_with_sharded_users():
    res = run_query(SPEC_SQL, data=SD, extra=sharded(f"users={SHARDS}/shard-*.csv"))
    check(res, ["id", "spent", "first_name"], SPEC_ROWS, ordered=True)


def test_spec_example_relative_glob():
    rel = SHARDS.relative_to(ROOT)
    res = run_query(SPEC_SQL, data=SD, extra=sharded(f"users={rel}/shard-*.csv"))
    check(res, ["id", "spent", "first_name"], SPEC_ROWS, ordered=True)


def test_shards_concatenated_non_matching_file_excluded():
    res = run_query(
        "SELECT COUNT(*) AS n, SUM(id) AS s FROM users",
        data=SD,
        extra=sharded(f"users={SHARDS}/shard-*.csv"),
    )
    # 17 users split over shard-0001/0003/0014 (0002 has only a header);
    # not_a_shard.csv must not be included.
    check(res, ["n", "s"], [["17", "502"]])


def test_sharded_rows_filterable():
    res = run_query(
        "SELECT id, first_name FROM users WHERE country = 'DE' ORDER BY id",
        data=SD,
        extra=sharded(f"users={SHARDS}/shard-*.csv"),
    )
    check(res, ["id", "first_name"], [["43", "Willard"], ["46", "Joice"]], ordered=True)


def test_sharded_select_star_header():
    res = run_query(
        "SELECT * FROM users WHERE id = 44",
        data=SD,
        extra=sharded(f"users={SHARDS}/shard-*.csv"),
    )
    check(
        res,
        ["id", "first_name", "job", "country", "car", "phone"],
        [["44", "Brady", "Editor", "AR", "Mazda", "Sony"]],
    )


def test_glob_matching_all_files_includes_duplicate():
    res = run_query(
        "SELECT COUNT(*) AS n FROM users",
        data=SD,
        extra=sharded(f"users={SHARDS}/*.csv"),
    )
    check(res, ["n"], [["34"]])


def test_lexicographic_order_of_shards():
    res = run_query(
        "SELECT tag FROM parts", data=SD, extra=sharded(f"parts={ORDER}/part-*.csv")
    )
    check(res, ["tag"], [["one"], ["ten"], ["two"], ["bee"]], ordered=True)


def test_mixed_format_shards_combined():
    res = run_query(
        "SELECT COUNT(*) AS n, SUM(id) AS s, COUNT(phone) AS p FROM people",
        data=SD,
        extra=sharded(f"people={MIXED}/chunk-*"),
    )
    # csv (8 rows) + parquet (9 rows) + jsonl (2 rows) + csv.gz (1 row)
    check(res, ["n", "s", "p"], [["20", "693", "18"]])


def test_mixed_format_shards_rows_from_each_format():
    res = run_query(
        "SELECT id, first_name FROM people WHERE id = 2 OR id = 43 OR id >= 60 ORDER BY id",
        data=SD,
        extra=sharded(f"people={MIXED}/chunk-*"),
    )
    check(
        res,
        ["id", "first_name"],
        [["2", "Darin"], ["43", "Willard"], ["60", "Zed"], ["61", "Yara"], ["70", "Xavi"]],
        ordered=True,
    )


def test_mixed_format_shards_null_from_json():
    res = run_query(
        "SELECT first_name, phone FROM people WHERE id = 61",
        data=SD,
        extra=sharded(f"people={MIXED}/chunk-*"),
    )
    check(res, ["first_name", "phone"], [["Yara", "NULL"]])


def test_multiple_sharded_flags_joined():
    sql = (
        "SELECT u.id, p.first_name FROM users AS u INNER JOIN people AS p "
        "ON u.id = p.id WHERE u.id > 45 ORDER BY u.id"
    )
    res = run_query(
        sql,
        data=SD,
        extra=sharded(f"users={SHARDS}/shard-*.csv", f"people={MIXED}/chunk-*"),
    )
    check(
        res,
        ["id", "first_name"],
        [["46", "Joice"], ["47", "Wilden"], ["48", "Irita"], ["49", "Juanita"], ["50", "Olivia"]],
        ordered=True,
    )


def test_sharded_with_out_file(tmp_path):
    out = tmp_path / "o.csv"
    res = run_query(
        "SELECT tag FROM parts ORDER BY tag",
        data=SD,
        out=out,
        extra=sharded(f"parts={ORDER}/part-*.csv"),
    )
    expected = [["bee"], ["one"], ["ten"], ["two"]]
    check(res, ["tag"], expected, ordered=True)
    header, rows = parse_csv_file(out)
    assert header == ["tag"]
    assert_rows(rows, expected, ordered=True)


def test_empty_glob_does_not_affect_other_tables():
    res = run_query(
        "SELECT COUNT(*) AS n FROM pampas",
        data=SD,
        extra=sharded(f"ghost={SD}/nothing-here-*.csv"),
    )
    check(res, ["n"], [["30"]])


def test_empty_glob_alongside_real_sharded_table():
    res = run_query(
        "SELECT COUNT(*) AS n FROM users",
        data=SD,
        extra=sharded(f"ghost={SD}/nothing-here-*.csv", f"users={SHARDS}/shard-*.csv"),
    )
    check(res, ["n"], [["17"]])


def test_shard_schema_mismatch_is_error():
    res = run_query(
        "SELECT * FROM t", data=SD, extra=sharded(f"t={BAD}/s-*.csv")
    )
    fails(res)
