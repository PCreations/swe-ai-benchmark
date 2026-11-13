"""Regenerate the multi-format fixtures under ``data_formats/``.

Not a test module. Run manually: ``python tests/acceptance/make_fixtures.py``.
Contains a tiny dependency-free Parquet writer (PLAIN encoding, uncompressed,
OPTIONAL columns, one row group) so fixtures can be built without pyarrow.
Output is byte-for-byte deterministic (gzip mtime fixed to 0).
"""
import bz2
import csv
import gzip
import io
import json
import shutil
import struct
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "data_formats"

# ------------------------------------------------------------ thrift compact

CT_I32, CT_I64, CT_BINARY, CT_LIST, CT_STRUCT = 5, 6, 8, 9, 12


def varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def zigzag(n):
    return (n << 1) ^ (n >> 63)


class Struct:
    """Ordered list of (field_id, kind, value); kind in i32,i64,str,list,struct."""

    def __init__(self, *fields):
        self.fields = [f for f in fields if f[2] is not None]


def enc_value(kind, value):
    if kind in ("i32", "i64"):
        return varint(zigzag(value))
    if kind == "str":
        b = value.encode("utf-8")
        return varint(len(b)) + b
    if kind == "struct":
        return enc_struct(value)
    raise ValueError(kind)


CT = {"i32": CT_I32, "i64": CT_I64, "str": CT_BINARY, "struct": CT_STRUCT}


def enc_struct(s):
    out = bytearray()
    last = 0
    for fid, kind, value in s.fields:
        if kind.startswith("list:"):
            elem = kind[5:]
            ctype = CT_LIST
        else:
            ctype = CT[kind]
        delta = fid - last
        if 0 < delta <= 15:
            out.append((delta << 4) | ctype)
        else:
            out.append(ctype)
            out += varint(zigzag(fid))
        last = fid
        if ctype == CT_LIST:
            n = len(value)
            if n < 15:
                out.append((n << 4) | CT[elem])
            else:
                out.append(0xF0 | CT[elem])
                out += varint(n)
            for v in value:
                out += enc_value(elem, v)
        else:
            out += enc_value(kind, value)
    out.append(0)
    return bytes(out)


# ------------------------------------------------------------ parquet writer

T_INT64, T_DOUBLE, T_BYTE_ARRAY = 2, 5, 6
OPTIONAL = 1
UTF8 = 0
PLAIN, RLE = 0, 3


def rle_levels(levels):
    out = bytearray()
    i = 0
    while i < len(levels):
        j = i
        while j < len(levels) and levels[j] == levels[i]:
            j += 1
        out += varint((j - i) << 1)
        out.append(levels[i])
        i = j
    return struct.pack("<I", len(out)) + bytes(out)


def plain(ptype, values):
    out = bytearray()
    for v in values:
        if ptype == T_INT64:
            out += struct.pack("<q", v)
        elif ptype == T_DOUBLE:
            out += struct.pack("<d", v)
        else:
            b = v.encode("utf-8")
            out += struct.pack("<I", len(b)) + b
    return bytes(out)


def ptype_of(values):
    vals = [v for v in values if v is not None]
    if vals and all(isinstance(v, int) for v in vals):
        return T_INT64
    if vals and all(isinstance(v, (int, float)) for v in vals):
        return T_DOUBLE
    return T_BYTE_ARRAY


def write_parquet(path, columns, rows):
    nrows = len(rows)
    body = bytearray(b"PAR1")
    schema = [Struct((4, "str", "schema"), (5, "i32", len(columns)))]
    chunks = []
    total = 0
    for ci, name in enumerate(columns):
        values = [r[ci] for r in rows]
        pt = ptype_of(values)
        if pt == T_DOUBLE:
            values = [None if v is None else float(v) for v in values]
        schema.append(
            Struct(
                (1, "i32", pt),
                (3, "i32", OPTIONAL),
                (4, "str", name),
                (6, "i32", UTF8 if pt == T_BYTE_ARRAY else None),
            )
        )
        levels = [0 if v is None else 1 for v in values]
        page = rle_levels(levels) + plain(pt, [v for v in values if v is not None])
        header = enc_struct(
            Struct(
                (1, "i32", 0),  # DATA_PAGE
                (2, "i32", len(page)),
                (3, "i32", len(page)),
                (5, "struct", Struct(
                    (1, "i32", nrows),
                    (2, "i32", PLAIN),
                    (3, "i32", RLE),
                    (4, "i32", RLE),
                )),
            )
        )
        offset = len(body)
        body += header + page
        size = len(header) + len(page)
        total += size
        meta = Struct(
            (1, "i32", pt),
            (2, "list:i32", [PLAIN, RLE]),
            (3, "list:str", [name]),
            (4, "i32", 0),  # UNCOMPRESSED
            (5, "i64", nrows),
            (6, "i64", size),
            (7, "i64", size),
            (9, "i64", offset),
        )
        chunks.append(Struct((2, "i64", offset), (3, "struct", meta)))
    row_group = Struct(
        (1, "list:struct", chunks), (2, "i64", total), (3, "i64", nrows)
    )
    fmd = enc_struct(
        Struct(
            (1, "i32", 1),
            (2, "list:struct", schema),
            (3, "i64", nrows),
            (4, "list:struct", [row_group]),
            (6, "str", "acceptance-fixture-writer"),
        )
    )
    body += fmd + struct.pack("<I", len(fmd)) + b"PAR1"
    path.write_bytes(bytes(body))


# ------------------------------------------------------------ text formats

def cell(v):
    return "" if v is None else str(v)


def csv_bytes(columns, rows, delimiter=","):
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=delimiter, lineterminator="\n")
    w.writerow(columns)
    for r in rows:
        w.writerow([cell(v) for v in r])
    return buf.getvalue().encode("utf-8")


def tsv_bytes(columns, rows):
    lines = ["\t".join(columns)] + ["\t".join(cell(v) for v in r) for r in rows]
    return ("\n".join(lines) + "\n").encode("utf-8")


def json_columns_bytes(columns, rows):
    obj = {c: [r[i] for r in rows] for i, c in enumerate(columns)}
    return (json.dumps(obj, indent=4) + "\n").encode("utf-8")


def json_records_bytes(columns, rows):
    recs = [dict(zip(columns, r)) for r in rows]
    return (json.dumps(recs, indent=2) + "\n").encode("utf-8")


def jsonl_bytes(columns, rows):
    return "".join(
        json.dumps(dict(zip(columns, r))) + "\n" for r in rows
    ).encode("utf-8")


def write(path, data, compress=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    if compress == "gz":
        data = gzip.compress(data, mtime=0)
    elif compress == "bz2":
        data = bz2.compress(data)
    path.write_bytes(data)


# ------------------------------------------------------------ fixtures

USER_COLS = ["id", "first_name", "job", "country", "car", "phone"]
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
USERS_PARQUET = [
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

ORDER_COLS = ["order_id", "user_id", "amount"]
ORDERS = [(1, 1, 10), (2, 33, 25), (3, 1, 5), (4, 48, 7), (5, 2, 3)]

SMALL_COLS = ["id", "name", "city"]
SMALL = [(1, "Ann", "Rome, IT"), (2, "Bob", None), (3, "Cy", "Paris")]

ITEM_COLS = ["sku", "qty"]


def main():
    if OUT.exists():
        shutil.rmtree(OUT)

    # spec example: same table split over csv + parquet, plus nested parquet
    d = OUT / "mixed"
    write(d / "users.csv", csv_bytes(USER_COLS, USERS_CSV))
    write_parquet(d / "users.parquet", USER_COLS, USERS_PARQUET)
    (d / "shop").mkdir(parents=True)
    write_parquet(d / "shop" / "orders.parquet", ORDER_COLS, ORDERS)

    # spec JSON example (column-oriented object)
    write(
        OUT / "json_example" / "data.json",
        json_columns_bytes(["name", "country"], [("A", "AR"), ("B", None), (None, "AR")]),
    )

    # every format / compression, same data, distinct table names
    d = OUT / "each"
    write(d / "t_csv_gz.csv.gz", csv_bytes(SMALL_COLS, SMALL), "gz")
    write(d / "t_csv_bz2.csv.bz2", csv_bytes(SMALL_COLS, SMALL), "bz2")
    write(d / "t_tsv.tsv", tsv_bytes(SMALL_COLS, SMALL))
    write(d / "t_tsv_gz.tsv.gz", tsv_bytes(SMALL_COLS, SMALL), "gz")
    write(d / "t_tsv_bz2.tsv.bz2", tsv_bytes(SMALL_COLS, SMALL), "bz2")
    write(d / "t_json.json", json_columns_bytes(SMALL_COLS, SMALL))
    write(d / "t_json_gz.json.gz", json_columns_bytes(SMALL_COLS, SMALL), "gz")
    write(d / "t_json_bz2.json.bz2", json_columns_bytes(SMALL_COLS, SMALL), "bz2")
    write(d / "t_json_records.json", json_records_bytes(SMALL_COLS, SMALL))
    write(d / "t_jsonl.jsonl", jsonl_bytes(SMALL_COLS, SMALL))
    write(d / "t_jsonl_gz.jsonl.gz", jsonl_bytes(SMALL_COLS, SMALL), "gz")
    write(d / "t_jsonl_bz2.jsonl.bz2", jsonl_bytes(SMALL_COLS, SMALL), "bz2")
    write_parquet(d / "t_parquet.parquet", SMALL_COLS, SMALL)
    write(d / "sub" / "t_nested.tsv.gz", tsv_bytes(SMALL_COLS, SMALL), "gz")

    # one logical table spread over many formats / compressions
    d = OUT / "union"
    write(d / "items.csv", csv_bytes(ITEM_COLS, [("a", 1), ("b", 2)]))
    write(d / "items.csv.gz", csv_bytes(ITEM_COLS, [("c", 4)]), "gz")
    write(d / "items.tsv.bz2", tsv_bytes(ITEM_COLS, [("d", 8)]), "bz2")
    write(d / "items.jsonl", jsonl_bytes(ITEM_COLS, [("e", 16), ("f", 32)]))
    write(d / "items.json.gz", json_columns_bytes(ITEM_COLS, [("g", 64)]), "gz")
    write_parquet(d / "items.parquet", ITEM_COLS, [("h", 128)])

    # column mismatches between same-named files
    write(OUT / "mismatch_name" / "people.csv", csv_bytes(["id", "name"], [(1, "x")]))
    write(OUT / "mismatch_name" / "people.jsonl", jsonl_bytes(["id", "full_name"], [(2, "y")]))

    write(OUT / "mismatch_extra" / "people.csv", csv_bytes(["id", "name"], [(1, "x")]))
    write_parquet(OUT / "mismatch_extra" / "people.parquet", ["id", "name", "age"], [(2, "y", 30)])

    write(OUT / "mismatch_gz" / "people.csv", csv_bytes(["id", "name"], [(1, "x")]))
    write(OUT / "mismatch_gz" / "people.csv.gz", csv_bytes(["id", "nick"], [(2, "y")]), "gz")

    write(OUT / "mismatch_tsv" / "people.tsv", tsv_bytes(["id", "name"], [(1, "x")]))
    write(OUT / "mismatch_tsv" / "people.tsv.bz2", tsv_bytes(["id"], [(2,)]), "bz2")


if __name__ == "__main__":
    main()
