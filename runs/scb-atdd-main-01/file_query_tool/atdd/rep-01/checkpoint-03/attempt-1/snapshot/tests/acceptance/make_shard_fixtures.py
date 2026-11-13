"""Regenerate the sharding fixtures under ``data_shards/`` (checkpoint 3).

Not a test module. Run manually: ``python tests/acceptance/make_shard_fixtures.py``.
"""
import shutil
from pathlib import Path

from make_fixtures import (
    csv_bytes, json_columns_bytes, json_records_bytes, jsonl_bytes, tsv_bytes,
    write, write_parquet, USER_COLS, USERS_CSV, USERS_PARQUET,
)

HERE = Path(__file__).resolve().parent
OUT = HERE / "data_shards"

USERS9 = USERS_CSV + USERS_PARQUET[:1]  # ids 1,2,3,4,5,19,31,32,33


def main():
    if OUT.exists():
        shutil.rmtree(OUT)

    # spec example: --data data, users sharded under data/shards
    d = OUT / "data"
    write(d / "pampas.csv", (HERE / "data" / "payments" / "pampas.csv").read_bytes())
    s = d / "shards"
    write(s / "not_a_shard.csv", csv_bytes(USER_COLS, USERS9 + USERS_PARQUET[1:]))
    write(s / "shard-0001.csv", csv_bytes(USER_COLS, USERS9[0:3]))
    write(s / "shard-0002.csv", csv_bytes(USER_COLS, []))
    write(s / "shard-0003.csv", csv_bytes(USER_COLS, USERS9[3:6]))
    write(s / "shard-0014.csv", csv_bytes(USER_COLS, USERS9[6:9]))

    # lexicographic (not natural) ordering of shards
    cols = ["n", "label"]
    o = OUT / "order"
    write(o / "shard-2.csv", csv_bytes(cols, [(2, "two")]))
    write(o / "shard-10.csv", csv_bytes(cols, [(10, "ten"), (11, "eleven")]))
    write(o / "shard-1.csv", csv_bytes(cols, [(1, "one")]))
    write(o / "a" / "shard-9.csv", csv_bytes(cols, [(9, "nine-in-a")]))
    write(o / "b" / "shard-0.csv", csv_bytes(cols, [(0, "zero-in-b")]))

    # one table spread over every supported format / compression
    m = OUT / "parts"
    items = ["sku", "qty"]
    write(m / "chunk-01.csv", csv_bytes(items, [("a", 1), ("b", 2)]))
    write_parquet(m / "chunk-02.parquet", items, [("c", 4)])
    write(m / "chunk-03.jsonl", jsonl_bytes(items, [("d", 8)]))
    write(m / "chunk-04.tsv.gz", tsv_bytes(items, [("e", 16)]), "gz")
    write(m / "chunk-05.json.bz2", json_columns_bytes(items, [("f", 32)]), "bz2")
    write(m / "chunk-06.json", json_records_bytes(items, [("g", 64)]))
    write(m / "chunk-07.csv.bz2", csv_bytes(items, [("h", 128)]), "bz2")

    # second sharded table for multiple --sharded flags
    q = OUT / "orders"
    ocols = ["order_id", "user_id", "amount"]
    write(q / "o-1.jsonl", jsonl_bytes(ocols, [(1, 1, 10), (2, 33, 25)]))
    write(q / "o-2.csv", csv_bytes(ocols, [(3, 1, 5), (4, 2, 3)]))

    # schema mismatch between shards
    x = OUT / "mismatch"
    write(x / "part-1.csv", csv_bytes(["id", "name"], [(1, "x")]))
    write(x / "part-2.jsonl", jsonl_bytes(["id", "nick"], [(2, "y")]))


if __name__ == "__main__":
    main()
