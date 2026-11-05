"""sith - a small static Python code intelligence tool.

Usage:
    python sith.py complete <file> <line> <col> [--fuzzy]
    python sith.py infer <file> <line> <col>
    python sith.py goto <file> <line> <col>
"""

import ast
import builtins
import json
import keyword
import os
import sys

from sith_engine import (SithError, Analysis, Loader, Inferer, build_scopes,
                         py_value, describe_value, _indent_of,
                         is_ident_char, extract_receiver)
from sith_nav import navigate, read_source

KEYWORDS = sorted(k for k in keyword.kwlist if not k.startswith("_"))


# --------------------------------------------------------------------------- completion

def matches(name, prefix, fuzzy):
    if not prefix:
        return True
    n = name.lower()
    p = prefix.lower()
    if not fuzzy:
        return n.startswith(p)
    i = 0
    for ch in n:
        if i < len(p) and ch == p[i]:
            i += 1
    return i == len(p)


def sort_key(item):
    name, typ = item["name"], item["type"]
    if typ == "keyword":
        group = 3
    elif name.startswith("__") and name.endswith("__") and len(name) > 4:
        group = 2
    elif name.startswith("_"):
        group = 1
    else:
        group = 0
    return (group, name.lower(), name)


def complete(path, line_no, col, fuzzy):
    lines = read_source(path, line_no, col)
    cur = lines[line_no - 1]

    before = cur[:col]
    start = col
    while start > 0 and is_ident_char(before[start - 1]):
        start -= 1
    prefix = before[start:]
    if prefix and prefix[0].isdigit():
        # numbers are not identifiers
        return []

    if before.strip() == "":
        indent = len(before.expandtabs())
    else:
        indent = _indent_of(cur)
    patched = list(lines)
    patched[line_no - 1] = " " * indent + "pass"

    loader = Loader(os.path.dirname(os.path.abspath(path)))
    analysis = Analysis("\n".join(patched), path, loader)
    inferer = Inferer(loader)
    scopes = build_scopes(analysis, lines, line_no, indent)

    results = []
    seen = set()

    def add(name, typ, desc):
        if name in seen or not matches(name, prefix, fuzzy):
            return
        seen.add(name)
        results.append({"name": name, "complete": name[len(prefix):],
                        "type": typ, "description": desc})

    is_attr = start > 0 and before[start - 1] == "."
    if is_attr:
        receiver_text = before[:start - 1]
        node = extract_receiver(receiver_text)
        values = inferer.infer_values(node, scopes) if node is not None else []
        for name, (b, bscopes) in inferer.union_attributes(values).items():
            if not matches(name, prefix, fuzzy):
                continue
            typ, desc = inferer.describe(name, b, bscopes)
            add(name, typ, desc)
    else:
        for i, s in enumerate(scopes):
            for b in reversed(s.bindings):
                if b.name in seen or not matches(b.name, prefix, fuzzy):
                    continue
                typ, desc = inferer.describe(b.name, b, scopes[i:])
                add(b.name, typ, desc)
        kwset = set(keyword.kwlist)
        for n in dir(builtins):
            if n in kwset or n in seen or not matches(n, prefix, fuzzy):
                continue
            typ, desc = describe_value(n, py_value(getattr(builtins, n)))
            add(n, typ, desc)
        for kw in KEYWORDS:
            if matches(kw, prefix, fuzzy):
                results.append({"name": kw, "complete": kw[len(prefix):],
                                "type": "keyword", "description": kw})

    results.sort(key=sort_key)
    return results


USAGE = ("usage: sith.py complete <file> <line> <col> [--fuzzy]\n"
         "       sith.py infer <file> <line> <col>\n"
         "       sith.py goto <file> <line> <col>\n")


def main(argv):
    args = [a for a in argv if a != "--fuzzy"]
    fuzzy = len(args) != len(argv)
    if len(args) != 4 or args[0] not in ("complete", "infer", "goto") or \
            (fuzzy and args[0] != "complete"):
        sys.stderr.write(USAGE)
        return 1
    try:
        line_no = int(args[2])
        col = int(args[3])
    except ValueError:
        sys.stderr.write("error: line and column must be integers\n")
        return 1
    try:
        if args[0] == "complete":
            out = {"completions": complete(args[1], line_no, col, fuzzy)}
        else:
            out = {"definitions": navigate(args[0], args[1], line_no, col)}
    except SithError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 1
    sys.stdout.write(json.dumps(out, separators=(",", ":")) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
