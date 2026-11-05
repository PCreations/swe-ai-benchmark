"""Acceptance tests for checkpoint 3: --sharded <table>=<glob>.

Data fixtures (static, under data/sharded/):
  main/             pampas.csv + shards/{not_a_shard.csv (full users table),
                    shard-0001.csv, shard-0002.csv (header only), shard-0003.csv,
                    shard-0014.csv}  (spec example)
  order/            part-1.csv, part-10.csv, part-2.csv (lexicographic order check)
  mixed/            chunk-01.csv, chunk-02.parquet, chunk-03.jsonl, chunk-04.tsv.gz,
                    other-01.csv (not matched by chunk-*)
  regions/          r-a.csv, r-b.jsonl
  mismatch/         m-1.csv, m-2.csv with different columns -> error
"""
import subprocess
import sys

from test_query_files import HERE, ROOT, SCRIPT, SPENT_BY_USER, norm_rows, parse_markdown

SH = HERE / "data" / "sharded"
MAIN = SH / "main"
SMALL = HERE / "data" / "small"


def run(sql, data=MAIN, sharded=(), out=None):
    cmd = [sys.executable, str(SCRIPT), "--data", str(data), "--sql", str(sql)]
    for s in sharded:
        cmd += ["--sharded", s]
    if out is not None:
        cmd += ["--out", str(out)]
    return subprocess.run(cmd, capture_output=True, text=True, timeout=60, cwd=str(ROOT))


def query(sql, data=MAIN, sharded=()):
    res = run(sql, data=data, sharded=sharded)
    assert res.returncode == 0, "exit %s\nstdout:\n%s\nstderr:\n%s" % (res.returncode, res.stdout, res.stderr)
    return parse_markdown(res.stdout)


def users_shards():
    return "users=%s" % (MAIN / "shards" / "shard-*.csv")


def mixed_shards(name="items"):
    return "%s=%s" % (name, SH / "mixed" / "chunk-*")


SPEC_SQL = ("SELECT p.id, sum(p.price) as spent, u.first_name FROM pampas as p "
            "INNER JOIN users as u on p.id = u.id GROUP BY p.id, u.first_name ORDER BY spent desc")


# --------------------------------------------------------------------------- spec example
def test_spec_example_join_with_sharded_users():
    h, r = query(SPEC_SQL, sharded=[users_shards()])
    assert h == ["id", "spent", "first_name"]
    assert norm_rows(r) == norm_rows(SPENT_BY_USER)


def test_spec_example_with_relative_glob_path():
    rel = (MAIN / "shards" / "shard-*.csv").relative_to(ROOT)
    h, r = query(SPEC_SQL, sharded=["users=%s" % rel])
    assert norm_rows(r) == norm_rows(SPENT_BY_USER)


def test_sharded_count_excludes_non_matching_file():
    # not_a_shard.csv duplicates all 17 rows; it must not be included.
    h, r = query("SELECT COUNT(*) AS n FROM users", sharded=[users_shards()])
    assert h == ["n"]
    assert norm_rows(r) == norm_rows([["17"]])


def test_sharded_select_star_columns_and_rows():
    h, r = query("SELECT * FROM users WHERE id = 33", sharded=[users_shards()])
    assert h == ["id", "first_name", "job", "country", "car", "phone"]
    assert norm_rows(r) == norm_rows([["33", "Osmond", "Nuclear Power Engineer", "AR", "Ford", "verykool"]])


def test_sharded_concatenation_preserves_file_then_row_order():
    h, r = query("SELECT id FROM users", sharded=[users_shards()])
    ids = [row[0] for row in r]
    assert ids == ["1", "2", "3", "4", "5", "19", "31", "32", "33", "43",
                   "44", "45", "46", "47", "48", "49", "50"]


def test_sharded_out_file(tmp_path):
    out = tmp_path / "out.csv"
    res = run(SPEC_SQL, sharded=[users_shards()], out=out)
    assert res.returncode == 0, res.stderr
    assert out.exists()
    lines = out.read_text().strip().splitlines()
    assert lines[0].replace('"', "") == "id,spent,first_name"
    assert len(lines) == 1 + len(SPENT_BY_USER)


# --------------------------------------------------------------------------- ordering
def test_files_concatenated_in_lexicographic_path_order():
    h, r = query("SELECT n, label FROM parts", data=SMALL,
                 sharded=["parts=%s" % (SH / "order" / "part-*.csv")])
    assert h == ["n", "label"]
    assert norm_rows(r) == norm_rows([["1", "one"], ["10", "ten"], ["2", "two"]])


# --------------------------------------------------------------------------- mixed formats
def test_mixed_format_shards_combined():
    h, r = query("SELECT id, name, amount FROM items", data=SMALL, sharded=[mixed_shards()])
    assert h == ["id", "name", "amount"]
    assert norm_rows(r) == norm_rows([
        ["1", "alpha", "10"], ["2", "beta", "20"],
        ["3", "gamma", "30"], ["4", "delta", "40"],
        ["5", "epsilon", "50"], ["6", "zeta", "60"],
        ["7", "eta", "70"],
    ])


def test_mixed_format_shards_aggregate():
    h, r = query("SELECT COUNT(*) AS n, SUM(amount) AS total FROM items", data=SMALL,
                 sharded=[mixed_shards()])
    assert h == ["n", "total"]
    assert norm_rows(r) == norm_rows([["7", "280"]])


def test_mixed_format_shards_filter_and_order():
    h, r = query("SELECT name FROM items WHERE amount > 25 ORDER BY amount DESC", data=SMALL,
                 sharded=[mixed_shards()])
    assert [row[0] for row in r] == ["eta", "zeta", "epsilon", "delta", "gamma"]


# --------------------------------------------------------------------------- multiple flags
def test_multiple_sharded_flags_joined_together():
    sql = ("SELECT i.name, r.region FROM items AS i INNER JOIN regions AS r "
           "ON i.id = r.region_id ORDER BY i.id")
    h, r = query(sql, data=SMALL, sharded=[
        mixed_shards(),
        "regions=%s" % (SH / "regions" / "r-*"),
    ])
    assert h == ["name", "region"]
    assert norm_rows(r) == norm_rows([["alpha", "North"], ["beta", "South"]])


def test_data_dir_tables_still_available_alongside_sharded():
    h, r = query("SELECT COUNT(*) AS n FROM pampas", sharded=[users_shards()])
    assert norm_rows(r) == norm_rows([["30"]])


# --------------------------------------------------------------------------- zero matches
def test_glob_matching_zero_files_does_not_affect_other_tables():
    h, r = query("SELECT COUNT(*) AS n FROM pampas",
                 sharded=["ghost=%s" % (SH / "nothing-here-*.csv")])
    assert h == ["n"]
    assert norm_rows(r) == norm_rows([["30"]])


def test_zero_match_glob_together_with_real_sharded_table():
    h, r = query(SPEC_SQL, sharded=[
        "ghost=%s" % (SH / "nothing-here-*.csv"),
        users_shards(),
    ])
    assert norm_rows(r) == norm_rows(SPENT_BY_USER)


# --------------------------------------------------------------------------- errors
def test_shards_with_mismatched_schemas_is_error():
    res = run("SELECT id FROM m", data=SMALL, sharded=["m=%s" % (SH / "mismatch" / "m-*.csv")])
    assert res.returncode != 0


def test_without_sharded_flag_table_is_unknown():
    res = run("SELECT COUNT(*) FROM items", data=SMALL)
    assert res.returncode != 0
