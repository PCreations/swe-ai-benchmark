"""QA round 3 regression test (checkpoint 3 [04_many_files])."""
import json

HEADER = "timestamp,location,item,price,quantity,unit,category"


def test_many_files_directory_with_zero_byte_partitions(mtl, tmp_path):
    # A directory of many partition files where some partitions are
    # completely empty (zero bytes, e.g. placeholders written by a producer
    # that had no data). Such files hold no rows and contribute nothing to
    # the union; the remaining files must still be aggregated and the run
    # must succeed.
    d = tmp_path / "many"
    d.mkdir()
    expected_n = 0
    expected_s = 0.0
    for i in range(50):
        p = d / f"part-{i:03d}.csv"
        if i % 10 == 3:
            p.write_bytes(b"")
            continue
        price = i + 0.5
        expected_n += 1
        expected_s += price
        p.write_text(
            f"{HEADER}\n2025-09-14T08:{i:02d}:00Z,NYC,apple,{price},1,kg,fruit\n",
            encoding="utf-8")
    res = mtl("aggregate count(*) as n, sum(price) as s\n", [str(d)])
    assert res.code == 0, (res.code, res.stdout, res.stderr)
    assert json.loads(res.stdout) == {"n": expected_n, "s": expected_s}
