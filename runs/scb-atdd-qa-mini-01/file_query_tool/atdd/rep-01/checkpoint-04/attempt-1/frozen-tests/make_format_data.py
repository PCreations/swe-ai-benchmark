"""Generator for the multi-format fixtures used by test_formats.py.

The generated files are committed; this script is only kept for documentation
and regeneration (requires pyarrow). Run: python make_format_data.py
"""
import bz2
import csv
import gzip
import io
import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

HERE = Path(__file__).resolve().parent
COLS = ["id", "first_name", "job", "country", "car", "phone"]
USERS_CSV = [
    (1, "Rori", "Mechanical Systems Engineer", "AR", "Chevy", "Cat"),
    (2, "Darin", "Marketing Assistant", "AR", "Ferarri", "BlackBerry"),
    (3, "Sheilah", "VP Accounting", "CH", "Ford", "Samsung"),
    (4, "Teodor", "Compensation Analyst", None, "Ferarri", "TCL"),
    (5, "Mirelle", "Assistant Manager", "AR", "Toyota", "Acer"),
    (19, "Darryl", "Physical Therapy Assistant", "FR", "Dodge", "ZTE"),
    (31, "Othilia", "Chemical Engineer", "AR", "Ferarri", "Sewon"),
    (32, "Gaylene", "Accounting Assistant I", "AR", "Toyota", "Microsoft"),
]
USERS_PQ = [
    (33, "Osmond", "Nuclear Power Engineer", "AR", "Ford", "verykool"),
    (43, "Willard", "Speech Pathologist", "DE", "Honda", "Motorola"),
    (44, "Brady", "Editor", "AR", "Mazda", "Sony"),
    (45, "Cristabel", "Web Designer II", "CH", "Ferarri", "Samsung"),
    (46, "Joice", "Senior Quality Engineer", "DE", "Ford", "LG"),
    (47, "Wilden", "Financial Advisor", "AR", "Ford", "Motorola"),
    (48, "Irita", "Senior Developer", "AR", "Mazda", None),
    (49, "Juanita", "Account Coordinator", "AR", "Chevy", "Maxon"),
    (50, "Olivia", "Cost Accountant", "AR", "Ferarri", "Samsung"),
]


def csv_text(cols, rows, delim=","):
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=delim, lineterminator="\n")
    w.writerow(cols)
    for r in rows:
        w.writerow(["" if v is None else v for v in r])
    return buf.getvalue()


def write_parquet(path, cols, rows):
    table = pa.table({c: [r[i] for r in rows] for i, c in enumerate(cols)})
    pq.write_table(table, path)


def gz(path, text):
    with open(path, "wb") as fh:
        with gzip.GzipFile(filename="", mode="wb", fileobj=fh, mtime=0) as g:
            g.write(text.encode())


def bz(path, text):
    Path(path).write_bytes(bz2.compress(text.encode()))


def main():
    # 1. spec example: users.csv + users.parquet
    d = HERE / "data_mixed"
    d.mkdir(exist_ok=True)
    (d / "users.csv").write_text(csv_text(COLS, USERS_CSV))
    write_parquet(d / "users.parquet", COLS, USERS_PQ)

    # 2. individual formats, each its own table
    d = HERE / "data_formats"
    (d / "nested").mkdir(parents=True, exist_ok=True)
    (d / "data.json").write_text(json.dumps(
        {"name": ["A", "B", None], "country": ["AR", None, "AR"]}, indent=4))
    write_parquet(d / "scores.parquet", ["id", "score", "team"],
                  [(1, 10.5, "red"), (2, 7.25, "blue"), (3, 3.0, "red"), (4, None, "blue")])
    (d / "cities.tsv").write_text(csv_text(
        ["city", "country", "pop"],
        [("Buenos Aires", "AR", 3075), ("Cordoba, Capital", "AR", 1330),
         ("Zurich", "CH", 421), ("Paris", "FR", 2161)], delim="\t"))
    events = [
        {"id": 1, "kind": "click", "value": 3},
        {"id": 2, "kind": "view", "value": 10},
        {"id": 3, "kind": "click", "value": 4},
        {"id": 4, "kind": "view", "value": None},
    ]
    (d / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    gz(d / "sales.csv.gz", csv_text(["sku", "qty"], [("a1", 2), ("b2", 5), ("c3", 1)]))
    bz(d / "regions.tsv.bz2", csv_text(["code", "label"], [("N", "North"), ("S", "South")], "\t"))
    gz(d / "logs.jsonl.gz", "".join(json.dumps(r) + "\n" for r in [
        {"lvl": "info", "n": 1}, {"lvl": "warn", "n": 2}, {"lvl": "info", "n": 3}]))
    bz(d / "colors.json.bz2", json.dumps({"color": ["red", "green"], "hex": ["f00", "0f0"]}))
    bz(d / "tags.csv.bz2", csv_text(["tag"], [("x",), ("y",)]))
    gz(d / "pets.tsv.gz", csv_text(["pet", "legs"], [("dog", 4), ("bird", 2)], "\t"))
    write_parquet(d / "nested" / "points.parquet", ["px", "py"], [(1, 2), (3, 4)])
    (d / "readme.md").write_text("not a table\n")

    # 3. same name across several formats / compressions, same columns
    d = HERE / "data_union"
    d.mkdir(exist_ok=True)
    cols = ["id", "item", "price"]
    (d / "orders.csv").write_text(csv_text(cols, [(1, "pen", 1.5), (2, "cup", 4.0)]))
    (d / "orders.tsv").write_text(csv_text(cols, [(3, "hat", 12.0)], "\t"))
    gz(d / "orders.csv.gz", csv_text(cols, [(4, "mug", 6.5)]))
    bz(d / "orders.jsonl.bz2", json.dumps({"id": 5, "item": "map", "price": 9.0}) + "\n")
    write_parquet(d / "orders.parquet", cols, [(6, "box", 2.25)])
    (d / "orders.json").write_text(json.dumps(
        {"id": [7], "item": ["bag"], "price": [20.0]}))

    # 4. same name, mismatched columns
    for name, files in {
        "data_mismatch_tsv": {"t.csv": ("csv", ["a", "b"]), "t.tsv": ("tsv", ["a", "c"])},
        "data_mismatch_gz": {"t.csv": ("csv", ["a", "b"]), "t.csv.gz": ("csvgz", ["a", "b", "c"])},
        "data_mismatch_pq": {"t.csv": ("csv", ["a", "b"]), "t.parquet": ("pq", ["a"])},
        "data_mismatch_json": {"t.csv": ("csv", ["a", "b"]), "t.jsonl": ("jsonl", ["a", "B"])},
    }.items():
        d = HERE / name
        d.mkdir(exist_ok=True)
        for fname, (kind, cols) in files.items():
            rows = [tuple(range(1, len(cols) + 1))]
            if kind == "csv":
                (d / fname).write_text(csv_text(cols, rows))
            elif kind == "tsv":
                (d / fname).write_text(csv_text(cols, rows, "\t"))
            elif kind == "csvgz":
                gz(d / fname, csv_text(cols, rows))
            elif kind == "pq":
                write_parquet(d / fname, cols, rows)
            elif kind == "jsonl":
                (d / fname).write_text(json.dumps(dict(zip(cols, rows[0]))) + "\n")
        (d / "ok.csv").write_text("z\n1\n")


if __name__ == "__main__":
    main()
