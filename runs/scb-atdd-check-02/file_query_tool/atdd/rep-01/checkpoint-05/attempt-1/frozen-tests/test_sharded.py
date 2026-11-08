"""Acceptance tests for checkpoint 3: --sharded tables built from glob patterns."""

import gzip
import json

import pyarrow as pa
import pyarrow.parquet as pq

from conftest import ACCEPTANCE_DIR, norm_rows, parse_markdown, run_cli

SHARD_DATA = ACCEPTANCE_DIR / "data_sharded"


def ok(res):
    assert res.returncode == 0, f"exit {res.returncode}\nstdout:{res.stdout}\nstderr:{res.stderr}"
    return parse_markdown(res.stdout)


def write_csv(path, header, rows):
    lines = [",".join(header)] + [",".join(str(c) for c in r) for r in rows]
    path.write_text("\n".join(lines) + "\n")


def make_data(tmp_path, name="other.csv", header=("x",), rows=((1,),)):
    data = tmp_path / "data"
    data.mkdir()
    write_csv(data / name, list(header), [list(r) for r in rows])
    return data


# ---------------------------------------------------------------- spec example


def test_spec_example_sharded_users_join():
    sql = (
        "SELECT p.id, sum(p.price) as spent, u.first_name FROM pampas as p "
        "INNER JOIN users as u on p.id = u.id GROUP BY p.id, u.first_name ORDER BY spent desc"
    )
    res = run_cli(
        "--data", "data_sharded",
        "--sharded", "users=data_sharded/shards/shard-*.csv",
        "--sql", sql,
        cwd=ACCEPTANCE_DIR,
    )
    header, rows = ok(res)
    assert header == ["id", "spent", "first_name"]
    assert norm_rows(rows) == norm_rows([
        ["4", "335.93", "Teodor"],
        ["33", "108.96", "Osmond"],
        ["3", "74.46", "Sheilah"],
        ["19", "54.97", "Darryl"],
        ["31", "53.47", "Othilia"],
        ["2", "48.97", "Darin"],
        ["5", "39.48", "Mirelle"],
        ["32", "6.78", "Gaylene"],
        ["1", "5.49", "Rori"],
    ])


def test_glob_only_includes_matching_files_not_duplicates():
    res = run_cli(
        "--data", "data_sharded",
        "--sharded", "users=data_sharded/shards/shard-*.csv",
        "--sql", "SELECT COUNT(*) AS n, COUNT(DISTINCT id) AS d FROM users",
        cwd=ACCEPTANCE_DIR,
    )
    header, rows = ok(res)
    assert header == ["n", "d"]
    assert norm_rows(rows) == norm_rows([["17", "17"]])


def test_absolute_glob_path():
    pattern = str(SHARD_DATA / "shards" / "shard-*.csv")
    res = run_cli(
        "--data", SHARD_DATA,
        "--sharded", f"users={pattern}",
        "--sql", "SELECT id, first_name FROM users WHERE country = 'DE' ORDER BY id",
    )
    header, rows = ok(res)
    assert header == ["id", "first_name"]
    assert norm_rows(rows) == norm_rows([["43", "Willard"], ["46", "Joice"]])


# ---------------------------------------------------------------- ordering


def test_shards_concatenated_in_lexicographic_path_order(tmp_path):
    data = make_data(tmp_path)
    shards = tmp_path / "shards"
    shards.mkdir()
    # Lexicographic order: part-1, part-10, part-2 (not numeric order)
    write_csv(shards / "part-2.csv", ["k", "v"], [["c", 3]])
    write_csv(shards / "part-10.csv", ["k", "v"], [["b", 2], ["b2", 22]])
    write_csv(shards / "part-1.csv", ["k", "v"], [["a", 1]])
    res = run_cli("--data", data, "--sharded", f"t={shards}/part-*.csv", "--sql", "SELECT k, v FROM t")
    header, rows = ok(res)
    assert header == ["k", "v"]
    assert norm_rows(rows) == norm_rows([["a", "1"], ["b", "2"], ["b2", "22"], ["c", "3"]])


def test_limit_without_order_follows_shard_order(tmp_path):
    data = make_data(tmp_path)
    shards = tmp_path / "shards"
    shards.mkdir()
    write_csv(shards / "b.csv", ["k"], [["from_b"]])
    write_csv(shards / "a.csv", ["k"], [["from_a"]])
    res = run_cli("--data", data, "--sharded", f"t={shards}/*.csv", "--sql", "SELECT k FROM t LIMIT 1")
    header, rows = ok(res)
    assert rows == [["from_a"]]


# ---------------------------------------------------------------- formats


def test_mixed_format_shards_combined(tmp_path):
    data = make_data(tmp_path)
    parts = tmp_path / "parts"
    parts.mkdir()
    write_csv(parts / "chunk-01.csv", ["id", "name"], [[1, "alpha"], [2, "beta"]])
    pq.write_table(pa.table({"id": [3, 4], "name": ["gamma", "delta"]}), parts / "chunk-02.parquet")
    (parts / "chunk-03.jsonl").write_text(
        json.dumps({"id": 5, "name": "epsilon"}) + "\n" + json.dumps({"id": 6, "name": "zeta"}) + "\n"
    )
    res = run_cli("--data", data, "--sharded", f"items={parts}/chunk-*", "--sql", "SELECT id, name FROM items")
    header, rows = ok(res)
    assert header == ["id", "name"]
    assert norm_rows(rows) == norm_rows([
        ["1", "alpha"], ["2", "beta"], ["3", "gamma"],
        ["4", "delta"], ["5", "epsilon"], ["6", "zeta"],
    ])


def test_compressed_and_jsonl_shards(tmp_path):
    data = make_data(tmp_path)
    shards = tmp_path / "shards"
    shards.mkdir()
    with gzip.open(shards / "s-1.csv.gz", "wt") as fh:
        fh.write("a,b\n1,10\n2,20\n")
    (shards / "s-2.jsonl").write_text(json.dumps({"a": 3, "b": 30}) + "\n")
    res = run_cli(
        "--data", data, "--sharded", f"t={shards}/s-*",
        "--sql", "SELECT SUM(b) AS total, COUNT(*) AS n FROM t",
    )
    header, rows = ok(res)
    assert header == ["total", "n"]
    assert norm_rows(rows) == norm_rows([["60", "3"]])


# ---------------------------------------------------------------- multiple flags


def test_multiple_sharded_flags_join(tmp_path):
    data = make_data(tmp_path)
    a = tmp_path / "a"
    a.mkdir()
    b = tmp_path / "b"
    b.mkdir()
    write_csv(a / "1.csv", ["id", "name"], [[1, "one"]])
    write_csv(a / "2.csv", ["id", "name"], [[2, "two"]])
    write_csv(b / "x.csv", ["id", "qty"], [[1, 5], [2, 7]])
    write_csv(b / "y.csv", ["id", "qty"], [[1, 3]])
    res = run_cli(
        "--data", data,
        "--sharded", f"names={a}/*.csv",
        "--sharded", f"orders={b}/*.csv",
        "--sql",
        "SELECT n.name, SUM(o.qty) AS q FROM names AS n JOIN orders AS o ON n.id = o.id "
        "GROUP BY n.name ORDER BY n.name",
    )
    header, rows = ok(res)
    assert header == ["name", "q"]
    assert norm_rows(rows) == norm_rows([["one", "8"], ["two", "7"]])


def test_sharded_table_joins_data_dir_table(tmp_path):
    data = make_data(tmp_path, "labels.csv", ("id", "label"), ((1, "L1"), (2, "L2")))
    shards = tmp_path / "shards"
    shards.mkdir()
    write_csv(shards / "s1.csv", ["id", "v"], [[1, 100]])
    write_csv(shards / "s2.csv", ["id", "v"], [[2, 200]])
    res = run_cli(
        "--data", data,
        "--sharded", f"vals={shards}/s*.csv",
        "--sql",
        "SELECT l.label, v.v FROM labels AS l JOIN vals AS v ON l.id = v.id ORDER BY v.v DESC",
    )
    header, rows = ok(res)
    assert header == ["label", "v"]
    assert norm_rows(rows) == norm_rows([["L2", "200"], ["L1", "100"]])


# ---------------------------------------------------------------- empty glob


def test_glob_matching_nothing_does_not_affect_other_tables(tmp_path):
    data = make_data(tmp_path, rows=((1,), (2,)))
    res = run_cli(
        "--data", data,
        "--sharded", f"ghost={tmp_path}/nope/shard-*.csv",
        "--sql", "SELECT SUM(x) AS s FROM other",
    )
    header, rows = ok(res)
    assert header == ["s"]
    assert norm_rows(rows) == norm_rows([["3"]])


# ---------------------------------------------------------------- --out


def test_sharded_with_out_writes_csv(tmp_path):
    data = make_data(tmp_path)
    shards = tmp_path / "shards"
    shards.mkdir()
    write_csv(shards / "p1.csv", ["k"], [["a"]])
    write_csv(shards / "p2.csv", ["k"], [["b"]])
    out = tmp_path / "out.csv"
    res = run_cli(
        "--data", data, "--sharded", f"t={shards}/p*.csv",
        "--sql", "SELECT k FROM t ORDER BY k", "--out", out,
    )
    ok(res)
    assert out.read_text().splitlines() == ["k", "a", "b"]
