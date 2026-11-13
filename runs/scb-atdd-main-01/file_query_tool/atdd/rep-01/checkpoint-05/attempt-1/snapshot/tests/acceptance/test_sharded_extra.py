"""Extra --sharded edge cases (empty globs, zero-byte shards, overrides)."""
from test_sharded import q, run_sharded


def test_select_star_from_empty_glob_table_succeeds():
    res = run_sharded("SELECT * FROM ghosts", ["ghosts=nowhere/*.csv"])
    assert res.returncode == 0, res.stderr


def test_count_from_empty_glob_table_is_zero():
    _, rows = q("SELECT COUNT(*) AS n FROM ghosts", ["ghosts=nowhere/*.csv"])
    assert rows == [["0"]]


def test_zero_byte_shard_is_skipped(tmp_path):
    (tmp_path / "s-1.csv").write_text("x\n1\n")
    (tmp_path / "s-2.csv").write_text("")
    (tmp_path / "s-3.jsonl").write_text('{"x": 2}\n')
    _, rows = q("SELECT x FROM t", [f"t={tmp_path}/s-*"])
    assert rows == [["1"], ["2"]]


def test_table_name_is_case_insensitive():
    _, rows = q("SELECT COUNT(*) AS n FROM NUMS", ["Nums=order/shard-*.csv"])
    assert rows == [["4"]]
