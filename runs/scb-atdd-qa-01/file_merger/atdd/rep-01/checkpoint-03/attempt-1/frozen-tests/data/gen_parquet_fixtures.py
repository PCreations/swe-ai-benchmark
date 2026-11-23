"""Regenerates the Parquet fixtures used by test_multiformat.py.

Not a test module. Run with an interpreter that has pyarrow installed:
    python tests/acceptance/data/gen_parquet_fixtures.py
"""
import datetime as dt
import os
import shutil

import pyarrow as pa
import pyarrow.parquet as pq

HERE = os.path.dirname(os.path.abspath(__file__))


def w(name, table, **kw):
    pq.write_table(table, os.path.join(HERE, name), **kw)


def main():
    w("users.parquet", pa.table({
        "id": pa.array([3, 1], pa.int64()),
        "name": pa.array(["c", "a"], pa.string()),
        "score": pa.array([1.5, -2.25], pa.float64()),
        "active": pa.array([True, False], pa.bool_()),
        "d": pa.array([dt.date(2024, 1, 3), dt.date(2024, 1, 1)], pa.date32()),
    }))
    shutil.copy(os.path.join(HERE, "users.parquet"), os.path.join(HERE, "users_magic.dat"))
    w("codes.parquet", pa.table({
        "code": pa.array(["007", "10"], pa.string()),
        "src": pa.array(["pq1", "pq2"], pa.string()),
    }))
    w("nulls.parquet", pa.table({
        "id": pa.array([2, 1], pa.int64()),
        "v": pa.array([None, "x"], pa.string()),
    }))
    w("ts.parquet", pa.table({
        "id": pa.array([2, 1], pa.int64()),
        "ts": pa.array([dt.datetime(2024, 7, 1, 12, 0, 0, tzinfo=dt.timezone.utc),
                        dt.datetime(2024, 7, 1, 9, 30, 0, tzinfo=dt.timezone.utc)],
                       pa.timestamp("us", tz="UTC")),
    }))
    w("nested_list.parquet", pa.table({
        "id": pa.array([1], pa.int64()),
        "tags": pa.array([["a", "b"]], pa.list_(pa.string())),
    }))
    w("nested_struct.parquet", pa.table({
        "id": pa.array([1], pa.int64()),
        "s": pa.array([{"x": 1}], pa.struct([("x", pa.int64())])),
    }))
    n = 30000
    w("big.parquet", pa.table({
        "id": pa.array([(i * 7919) % n for i in range(n)], pa.int64()),
        "seq": pa.array(list(range(n)), pa.int64()),
    }), row_group_size=1000)


if __name__ == "__main__":
    main()
