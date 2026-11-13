"""Regenerates the static Parquet fixtures (needs pyarrow). Not run by tests."""
import datetime as dt
import os
import shutil

import pyarrow as pa
import pyarrow.parquet as pq

HERE = os.path.dirname(os.path.abspath(__file__))


def w(name, table, **kw):
    pq.write_table(table, os.path.join(HERE, name), **kw)


w("metrics.parquet", pa.table({
    "id": pa.array([3, 1, 4, 2, 5], pa.int64()),
    "score": pa.array([0.5, 1.5, None, 2.25, 3.0], pa.float64()),
    "label": pa.array(["c", "a", "d", None, "e"], pa.string()),
}), row_group_size=2)

w("typed.parquet", pa.table({
    "id": pa.array([2, 1], pa.int64()),
    "flag": pa.array([True, False], pa.bool_()),
    "day": pa.array([dt.date(2024, 1, 15), dt.date(2023, 12, 31)], pa.date32()),
    "ts": pa.array([dt.datetime(2024, 7, 1, 12, 0, 0), dt.datetime(2024, 7, 1, 11, 0, 0)],
                   pa.timestamp("us", tz="UTC")),
}))

w("composite.parquet", pa.table({
    "g": pa.array(["b", "a", "a"], pa.string()),
    "id": pa.array([1, 2, 1], pa.int64()),
    "src": pa.array(["p1", "p2", "p3"], pa.string()),
}))

w("nested_struct.parquet", pa.table({
    "id": pa.array([1], pa.int64()),
    "info": pa.array([{"a": 1}], pa.struct([("a", pa.int64())])),
}))

w("nested_list.parquet", pa.table({
    "id": pa.array([1], pa.int64()),
    "tags": pa.array([[1, 2]], pa.list_(pa.int64())),
}))

N = 150_000
w("big.parquet", pa.table({
    "id": pa.array([(i * 7919) % 50_000 for i in range(N)], pa.int64()),
    "src": pa.array([f"p-{i}" for i in range(N)], pa.string()),
}), row_group_size=10_000)

shutil.copyfile(os.path.join(HERE, "metrics.parquet"), os.path.join(HERE, "metrics_blob.dat"))
