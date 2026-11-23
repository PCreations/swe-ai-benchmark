"""Regenerates the committed Parquet fixtures (requires pyarrow). Not a test."""
import datetime as dt
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

HERE = Path(__file__).resolve().parent


def main():
    # Flat typed table with nulls.
    t = pa.table({
        "id": pa.array([3, 1, 2], pa.int64()),
        "score": pa.array([1.5, None, -2.25], pa.float64()),
        "name": pa.array(["carol", "alice", None], pa.string()),
        "active": pa.array([True, False, None], pa.bool_()),
    })
    pq.write_table(t, HERE / "flat.parquet")
    # Same bytes but with a non-standard extension (detected via magic bytes).
    (HERE / "flat_noext.bin").write_bytes((HERE / "flat.parquet").read_bytes())

    # Date / timestamp columns.
    t = pa.table({
        "id": pa.array([2, 1], pa.int64()),
        "d": pa.array([dt.date(2024, 3, 5), dt.date(2023, 12, 31)], pa.date32()),
        "ts": pa.array([dt.datetime(2024, 1, 2, 3, 4, 5), dt.datetime(2023, 6, 7, 8, 9, 10)],
                       pa.timestamp("s", tz="UTC")),
    })
    pq.write_table(t, HERE / "temporal.parquet")

    # String-typed column whose values look numeric (authoritative typing).
    t = pa.table({
        "code": pa.array(["10", "9"], pa.string()),
        "src": pa.array(["pq1", "pq2"], pa.string()),
    })
    pq.write_table(t, HERE / "string_codes.parquet")

    # Nested struct / list columns.
    t = pa.table({
        "id": pa.array([1], pa.int64()),
        "info": pa.array([{"a": 1}], pa.struct([("a", pa.int64())])),
    })
    pq.write_table(t, HERE / "nested_struct.parquet")
    t = pa.table({
        "id": pa.array([1], pa.int64()),
        "tags": pa.array([[1, 2]], pa.list_(pa.int64())),
    })
    pq.write_table(t, HERE / "nested_list.parquet")

    # Many row groups, deterministic pseudo-random ids.
    n = 30000
    ids = [(i * 7919) % n for i in range(n)]
    t = pa.table({
        "id": pa.array(ids, pa.int64()),
        "payload": pa.array([f"row-{i:06d}-" + "x" * 40 for i in range(n)], pa.string()),
    })
    pq.write_table(t, HERE / "many_groups.parquet", row_group_size=1000)

    # Stability fixture: equal keys.
    t = pa.table({
        "k": pa.array([1, 2, 1], pa.int64()),
        "tag": pa.array(["p1", "p2", "p3"], pa.string()),
    })
    pq.write_table(t, HERE / "stable.parquet")


if __name__ == "__main__":
    main()
