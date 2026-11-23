"""Regenerates the static Parquet fixtures used by test_multi_input.py.

Not run by the test suite (fixtures are committed); requires pyarrow.
"""
import datetime as dt
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

HERE = Path(__file__).resolve().parent
UTC = dt.timezone.utc


def ts(h, m):
    return dt.datetime(2025, 9, 14, h, m, tzinfo=UTC)


# Same 5 rows as sales.csv; quantity stored as INT64 (widened to float),
# timestamp as TIMESTAMP(us, UTC), plus an extra undeclared column.
pq.write_table(pa.table({
    "timestamp": pa.array([ts(8, 5), ts(8, 20), ts(9, 10), ts(9, 40), ts(10, 15)],
                          type=pa.timestamp("us", tz="UTC")),
    "location": ["NYC", "NYC", "SF", "SF", "NYC"],
    "item": ["apple", "banana", "apple", "carrot", "carrot"],
    "price": pa.array([1.5, 0.5, 2.0, 1.0, 1.25], type=pa.float64()),
    "quantity": pa.array([10, 20, 5, 8, 4], type=pa.int64()),
    "unit": ["kg"] * 5,
    "category": ["fruit", "fruit", "fruit", "vegetable", "vegetable"],
    "extra_col": pa.array([1, 2, 3, 4, 5], type=pa.int32()),
}), HERE / "sales.parquet")

# Naive timestamps (no tz), stored in ms; interpreted per --tz.
pq.write_table(pa.table({
    "timestamp": pa.array([dt.datetime(2025, 9, 14, 8, 30), dt.datetime(2025, 9, 14, 8, 45)],
                          type=pa.timestamp("ms")),
    "location": ["LA", "LA"],
    "item": ["apple", "apple"],
    "price": pa.array([2.0, 3.0], type=pa.float32()),
    "quantity": pa.array([1, 1], type=pa.int32()),
    "unit": ["kg", "kg"],
    "category": ["fruit", "fruit"],
}), HERE / "naive.parquet")

# Timestamp with a non-UTC zone, ns precision: 2025-09-14T10:30+02:00 == 08:30Z.
paris = dt.timezone(dt.timedelta(hours=2))
pq.write_table(pa.table({
    "timestamp": pa.array([dt.datetime(2025, 9, 14, 10, 30, tzinfo=paris)],
                          type=pa.timestamp("ns", tz="Europe/Paris")),
    "location": ["PAR"],
    "item": ["apple"],
    "price": [4.0],
    "quantity": [2.0],
    "unit": ["kg"],
    "category": ["fruit"],
}), HERE / "paris_ns.parquet")

# Real parquet nulls in price / category.
pq.write_table(pa.table({
    "timestamp": pa.array([ts(8, 0), ts(8, 10), ts(8, 20)], type=pa.timestamp("us", tz="UTC")),
    "location": ["NYC", "NYC", "NYC"],
    "item": ["a", "b", "c"],
    "price": pa.array([1.0, None, 3.0], type=pa.float64()),
    "quantity": pa.array([1.0, 1.0, 1.0]),
    "unit": ["kg", "kg", "kg"],
    "category": pa.array(["x", None, "x"], type=pa.string()),
}), HERE / "nulls.parquet")

# quantity stored as BOOLEAN: cannot be reconciled with float.
pq.write_table(pa.table({
    "timestamp": pa.array([ts(8, 0), ts(8, 30)], type=pa.timestamp("us", tz="UTC")),
    "location": ["BAD", "BAD"],
    "item": ["a", "b"],
    "price": [1.0, 2.0],
    "quantity": pa.array([True, False], type=pa.bool_()),
    "unit": ["kg", "kg"],
    "category": ["x", "x"],
}), HERE / "mismatch.parquet")

# Missing the 'category' column entirely.
pq.write_table(pa.table({
    "timestamp": pa.array([ts(8, 0), ts(9, 0)], type=pa.timestamp("us", tz="UTC")),
    "location": ["BOS", "BOS"],
    "item": ["a", "b"],
    "price": [1.0, 2.0],
    "quantity": [1.0, 1.0],
    "unit": ["kg", "kg"],
}), HERE / "missing_category.parquet")
