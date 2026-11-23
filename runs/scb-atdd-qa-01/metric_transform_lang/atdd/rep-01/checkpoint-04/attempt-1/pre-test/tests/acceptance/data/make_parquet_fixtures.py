"""Generator for the committed Parquet fixtures (needs pyarrow; NOT run by tests)."""
import sys
from datetime import datetime, timezone
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).parent
U = timezone.utc


def write(name, cols, schema):
    pq.write_table(pa.table(cols, schema=schema), OUT / name)


BASE = [
    (datetime(2025, 9, 14, 8, 5, tzinfo=U), "Paris", "apple", 1.5, 10, "kg", "fruit"),
    (datetime(2025, 9, 14, 8, 20, tzinfo=U), "Lyon", "banana", 0.5, 20, "kg", "fruit"),
    (datetime(2025, 9, 14, 9, 10, tzinfo=U), "Paris", "carrot", 2.0, 5, "kg", "vegetable"),
    (datetime(2025, 9, 14, 9, 40, tzinfo=U), "Lyon", "apple", 1.0, 4, "kg", "fruit"),
    (datetime(2025, 9, 15, 10, 0, tzinfo=U), "Paris", "milk", 3.0, 2, "l", "dairy"),
]
NAMES = ["timestamp", "location", "item", "price", "quantity", "unit", "category"]


def columns(rows):
    return {n: [r[i] for r in rows] for i, n in enumerate(NAMES)}


# 1. same data as BASE_CSV; tz-aware us timestamps; quantity stored as INT64; extra column
s1 = pa.schema([("timestamp", pa.timestamp("us", tz="UTC")), ("location", pa.string()),
                ("item", pa.string()), ("price", pa.float64()), ("quantity", pa.int64()),
                ("unit", pa.string()), ("category", pa.string()), ("store", pa.string())])
c = columns(BASE)
c["store"] = ["s1", "s2", "s3", "s4", "s5"]
write("sales_utc.parquet", c, s1)

# 2. naive ms timestamp 2025-09-14 10:30 (local); with --tz Europe/Paris -> 08:30Z
s2 = pa.schema([("timestamp", pa.timestamp("ms")), ("location", pa.string()),
                ("item", pa.string()), ("price", pa.float64()), ("quantity", pa.float64()),
                ("unit", pa.string()), ("category", pa.string())])
write("sales_naive.parquet", columns([(datetime(2025, 9, 14, 10, 30), "Nice", "fig", 7.0, 1.0, "kg", "fruit")]), s2)

# 3. price stored as non-numeric strings -> PARQUET_TYPE_MISMATCH for every row
s3 = pa.schema([("timestamp", pa.timestamp("us", tz="UTC")), ("location", pa.string()),
                ("item", pa.string()), ("price", pa.string()), ("quantity", pa.float64()),
                ("unit", pa.string()), ("category", pa.string())])
write("sales_bad_type.parquet", columns([
    (datetime(2025, 9, 14, 8, 0, tzinfo=U), "Brest", "kiwi", "abc", 1.0, "kg", "fruit"),
    (datetime(2025, 9, 14, 8, 1, tzinfo=U), "Brest", "kiwi", "xyz", 1.0, "kg", "fruit"),
]), s3)

# 4. ns timestamps with non-UTC zone, one null price (float32), INT32 quantity
s4 = pa.schema([("timestamp", pa.timestamp("ns", tz="Europe/Paris")), ("location", pa.string()),
                ("item", pa.string()), ("price", pa.float32()), ("quantity", pa.int32()),
                ("unit", pa.string()), ("category", pa.string())])
write("sales_nulls.parquet", columns([
    (datetime(2025, 9, 14, 8, 10, tzinfo=U), "Lille", "pear", 4.0, 3, "kg", "fruit"),
    (datetime(2025, 9, 14, 8, 50, tzinfo=U), "Lille", "pear", None, 6, "kg", "fruit"),
]), s4)

# 5. typed int/bool columns
s5 = pa.schema([("timestamp", pa.timestamp("us", tz="UTC")), ("location", pa.string()),
                ("n", pa.int64()), ("flag", pa.bool_())])
write("typed.parquet", {
    "timestamp": [datetime(2025, 9, 14, 8, 0, tzinfo=U)] * 3,
    "location": ["A", "A", "B"], "n": [1, 2, 40], "flag": [True, False, True]}, s5)
