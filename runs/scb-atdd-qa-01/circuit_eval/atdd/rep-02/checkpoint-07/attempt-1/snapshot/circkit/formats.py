"""Input format dispatch: .circ, .json and .bench circuit files."""
import json
import os
import re

from .circ import (
    Assign, Call, Decl, Ident, _LineParser, build_circuit,
    parse_statements, tokenize,
)
from .errors import (
    BenchParseError, CircParseError, CliUsageError, FileNotFoundErr,
    JsonParseError, JsonSchemaError, RedefinitionError, UndefinedNameError,
    UnknownInputFormatError,
)

FORMATS = ("auto", "circ", "json", "bench")
EXTENSIONS = {".circ": "circ", ".json": "json", ".bench": "bench"}
IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


def detect_format(path, fmt):
    if fmt not in FORMATS:
        raise CliUsageError(
            f"invalid --format '{fmt}' (expected auto, circ, json or bench)")
    if fmt != "auto":
        return fmt
    ext = os.path.splitext(path)[1].lower()
    if ext not in EXTENSIONS:
        raise UnknownInputFormatError(
            f"cannot determine input format from extension '{ext or '(none)'}' "
            f"(use --format circ|json|bench)", path)
    return EXTENSIONS[ext]


def _read_text(path, parse_error):
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except FileNotFoundError:
        raise FileNotFoundErr(f"file not found: {path}", path)
    except IsADirectoryError:
        raise FileNotFoundErr(f"not a file: {path}", path)
    except OSError as e:
        raise FileNotFoundErr(f"cannot read {path}: {e.strerror}", path)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise parse_error("file is not valid UTF-8 text", path, 1, 1)
    if text.startswith("﻿"):
        text = text[1:]
    return text


def load_circuit(path, fmt="auto"):
    """Return (Circuit, format_name)."""
    fmt = detect_format(path, fmt)
    if fmt == "circ":
        text = _read_text(path, CircParseError)
        return build_circuit(parse_statements(text, path), path), "circ"
    if fmt == "json":
        return _load_json(path, _read_text(path, JsonParseError)), "json"
    return _load_bench(path, _read_text(path, BenchParseError)), "bench"


# ---------------------------------------------------------------- JSON

def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _load_json(path, text):
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as e:
        raise JsonParseError(f"invalid JSON: {e.msg}", path, e.lineno, e.colno)
    except RecursionError:
        raise JsonParseError("invalid JSON: nesting too deep", path)

    def bad(msg):
        return JsonSchemaError(msg, path)

    if not isinstance(doc, dict):
        raise bad("top-level JSON value must be an object")
    if "format_version" not in doc:
        raise bad("missing required key 'format_version'")
    fv = doc["format_version"]
    if not _is_int(fv) or fv != 1:
        raise bad(f"unsupported format_version {json.dumps(fv)} (expected 1)")
    for key in ("inputs", "outputs", "wires", "assignments"):
        if key not in doc:
            raise bad(f"missing required key '{key}'")
        if not isinstance(doc[key], list):
            raise bad(f"'{key}' must be an array")

    stmts = []
    for kind, key in (("input", "inputs"), ("output", "outputs"), ("wire", "wires")):
        names = []
        for i, port in enumerate(doc[key]):
            where = f"{key}[{i}]"
            if not isinstance(port, dict):
                raise bad(f"{where} must be an object")
            for k in ("name", "msb", "lsb"):
                if k not in port:
                    raise bad(f"{where} is missing required key '{k}'")
            name, msb, lsb = port["name"], port["msb"], port["lsb"]
            if not isinstance(name, str) or not IDENT_RE.match(name):
                raise bad(f"{where}.name must be an identifier string")
            if not _is_int(msb) or not _is_int(lsb):
                raise bad(f"{where}.msb and {where}.lsb must be integers")
            if lsb < 0 or msb < lsb:
                raise bad(f"{where} has invalid range [{msb}:{lsb}] "
                          f"(need msb >= lsb >= 0)")
            names.append((name, None, None, msb, lsb))
        if names:
            stmts.append(Decl(kind, names, None))

    for i, a in enumerate(doc["assignments"]):
        where = f"assignments[{i}]"
        if not isinstance(a, dict):
            raise bad(f"{where} must be an object")
        for k in ("lhs", "rhs"):
            if k not in a:
                raise bad(f"{where} is missing required key '{k}'")
        lhs, rhs = a["lhs"], a["rhs"]
        if not isinstance(lhs, str) or not IDENT_RE.match(lhs):
            raise bad(f"{where}.lhs must be an identifier string")
        if not isinstance(rhs, str):
            raise bad(f"{where}.rhs must be a string")
        if "\n" in rhs or "\r" in rhs:
            raise CircParseError("expression must be on a single line", path, None, None)
        p = _LineParser(tokenize(rhs, None, path), None, path)
        if p.peek().kind == "EOL":
            raise CircParseError(f"{where}.rhs is empty", path, None, 1)
        expr = p.parse_expr()
        p.expect_eol()
        stmts.append(Assign(lhs, expr, None, None))
    return build_circuit(stmts, path)


# ---------------------------------------------------------------- BENCH

_DECL_RE = re.compile(r"\s*([A-Za-z]+)\s*\((.*)\)\s*\Z")
_ASSIGN_RE = re.compile(r"\s*([^=\s]+)\s*=\s*([A-Za-z_][A-Za-z0-9_]*)\s*\((.*)\)\s*\Z")
_BENCH_OPS = ("NOT", "BUF", "AND", "OR", "XOR", "NAND", "NOR", "XNOR")


def _load_bench(path, text):
    inputs = {}     # name -> (line, col)
    outputs = {}    # name -> (line, col)
    assigns = []    # (lhs, op, [(name, col)], line, col)
    assigned = {}

    def check_ident(name, line, col):
        if "[" in name or "]" in name:
            raise BenchParseError(f"vector signal '{name}' is not allowed in BENCH "
                                  f"(scalar-only)", path, line, col)
        if not IDENT_RE.match(name):
            raise BenchParseError(f"invalid identifier '{name}'", path, line, col)

    for lineno, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("#", 1)[0]
        if not line.strip():
            continue
        if "[" in line or "]" in line:
            col = min(i for i in (line.find("["), line.find("]")) if i >= 0) + 1
            raise BenchParseError("'[' and ']' are not allowed in BENCH (scalar-only)",
                                  path, lineno, col)
        m = _ASSIGN_RE.match(line)
        if m:
            lhs, op, body = m.group(1), m.group(2), m.group(3)
            lcol = m.start(1) + 1
            check_ident(lhs, lineno, lcol)
            if op.upper() not in _BENCH_OPS:
                raise BenchParseError(f"unknown BENCH operator '{op}'",
                                      path, lineno, m.start(2) + 1)
            args = []
            offset = m.start(3)
            for part in body.split(","):
                name = part.strip()
                col = offset + (len(part) - len(part.lstrip())) + 1
                offset += len(part) + 1
                if not name:
                    raise BenchParseError("empty operand", path, lineno, col)
                if name[0].isdigit() or name.startswith("'"):
                    raise BenchParseError(f"literal '{name}' is not allowed in BENCH",
                                          path, lineno, col)
                check_ident(name, lineno, col)
                args.append((name, col))
            if lhs in inputs or lhs in assigned:
                raise RedefinitionError(f"'{lhs}' is already defined", path, lineno, lcol)
            assigned[lhs] = (lineno, lcol)
            assigns.append((lhs, op.upper(), args, lineno, lcol, m.start(2) + 1))
            continue
        m = _DECL_RE.match(line)
        if m and m.group(1).upper() in ("INPUT", "OUTPUT"):
            kw = m.group(1).upper()
            name = m.group(2).strip()
            col = m.start(2) + (len(m.group(2)) - len(m.group(2).lstrip())) + 1
            if not name or name[0].isdigit():
                raise BenchParseError(f"invalid name in {kw}(...)", path, lineno, col)
            check_ident(name, lineno, col)
            if kw == "INPUT":
                if name in inputs or name in assigned:
                    raise RedefinitionError(f"'{name}' is already defined",
                                            path, lineno, col)
                inputs[name] = (lineno, col)
            else:
                outputs.setdefault(name, (lineno, col))
            continue
        stripped = line.lstrip()
        col = len(line) - len(stripped) + 1
        if "=" in line:
            rhs = line.split("=", 1)[1].strip()
            if rhs and (rhs[0].isdigit() or rhs[0] == "'"):
                raise BenchParseError(f"literal '{rhs}' is not allowed in BENCH",
                                      path, lineno, line.index("=") + 2)
        raise BenchParseError("invalid BENCH statement", path, lineno, col)

    for name, (line, col) in outputs.items():
        if name not in inputs and name not in assigned:
            raise UndefinedNameError(f"OUTPUT '{name}' is not an input or a defined wire",
                                     path, line, col)

    stmts = []
    if inputs:
        stmts.append(Decl("input", [(n, l, c, 0, 0) for n, (l, c) in inputs.items()], None))
    outs = [(n, l, c, 0, 0) for n, (l, c) in outputs.items() if n in assigned]
    if outs:
        stmts.append(Decl("output", outs, None))
    wires = [(n, l, c, 0, 0) for n, (l, c) in assigned.items() if n not in outputs]
    if wires:
        stmts.append(Decl("wire", wires, None))
    for lhs, op, args, line, col, opcol in assigns:
        expr = Call(op, [Ident(n, line, c) for n, c in args], line, opcol)
        stmts.append(Assign(lhs, expr, line, col))
    circ = build_circuit(stmts, path)
    # outputs that directly reference inputs
    for name in outputs:
        if name in inputs:
            circ.outputs.append(name)
    return circ
