#!/usr/bin/env python3
"""ETL pipeline specification parser / validator / normalizer.

Reads a JSON request from STDIN, writes a JSON response to STDOUT.
Exit code 0 on success, 1 on error.
"""
import json
import sys


class ETLError(Exception):
    def __init__(self, code, message, path):
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path


def schema_error(message, path):
    return ETLError("SCHEMA_VALIDATION_FAILED", message, path)


# ---------------------------------------------------------------------------
# Expression parsing
# ---------------------------------------------------------------------------

class ExprSyntaxError(Exception):
    pass


KEYWORDS = {"and", "or", "not"}
TWO_CHAR_OPS = {">=", "<=", "==", "!="}
ONE_CHAR_OPS = {"+", "-", "*", "/", ">", "<", "(", ")"}


def tokenize(src):
    tokens = []
    i = 0
    n = len(src)
    while i < n:
        c = src[i]
        if c.isspace():
            i += 1
            continue
        if c.isdigit() or (c == "." and i + 1 < n and src[i + 1].isdigit()):
            j = i
            seen_dot = False
            while j < n and (src[j].isdigit() or (src[j] == "." and not seen_dot)):
                if src[j] == ".":
                    seen_dot = True
                j += 1
            # exponent
            if j < n and src[j] in "eE":
                k = j + 1
                if k < n and src[k] in "+-":
                    k += 1
                if k < n and src[k].isdigit():
                    while k < n and src[k].isdigit():
                        k += 1
                    j = k
            if j < n and (src[j].isalnum() or src[j] in "_."):
                raise ExprSyntaxError("malformed number at position %d" % i)
            tokens.append(("num", src[i:j]))
            i = j
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (src[j].isalnum() or src[j] == "_"):
                j += 1
            word = src[i:j]
            if word in KEYWORDS:
                tokens.append(("op", word))
            else:
                tokens.append(("ident", word))
            i = j
            continue
        if c in "'\"":
            q = c
            j = i + 1
            buf = []
            while j < n and src[j] != q:
                if src[j] == "\\" and j + 1 < n:
                    buf.append(src[j + 1])
                    j += 2
                    continue
                buf.append(src[j])
                j += 1
            if j >= n:
                raise ExprSyntaxError("unterminated string literal")
            tokens.append(("str", "".join(buf)))
            i = j + 1
            continue
        two = src[i:i + 2]
        if two in TWO_CHAR_OPS:
            tokens.append(("op", two))
            i += 2
            continue
        if c in ONE_CHAR_OPS:
            tokens.append(("op", c))
            i += 1
            continue
        raise ExprSyntaxError("unexpected character %r at position %d" % (c, i))
    return tokens


class Parser:
    """Recursive-descent parser.

    expr    := or
    or      := and ('or' and)*
    and     := not ('and' not)*
    not     := 'not' not | cmp
    cmp     := add (cmpop add)*
    add     := mul (('+'|'-') mul)*
    mul     := unary (('*'|'/') unary)*
    unary   := ('-'|'+') unary | atom
    atom    := num | str | ident | '(' expr ')'
    """

    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0
        self.idents = []

    def peek(self):
        if self.pos < len(self.tokens):
            return self.tokens[self.pos]
        return None

    def accept(self, *ops):
        t = self.peek()
        if t is not None and t[0] == "op" and t[1] in ops:
            self.pos += 1
            return t[1]
        return None

    def parse(self):
        if not self.tokens:
            raise ExprSyntaxError("empty expression")
        self.parse_or()
        if self.pos != len(self.tokens):
            raise ExprSyntaxError("unexpected token %r" % (self.tokens[self.pos][1],))

    def parse_or(self):
        self.parse_and()
        while self.accept("or"):
            self.parse_and()

    def parse_and(self):
        self.parse_not()
        while self.accept("and"):
            self.parse_not()

    def parse_not(self):
        if self.accept("not"):
            self.parse_not()
        else:
            self.parse_cmp()

    def parse_cmp(self):
        self.parse_add()
        while self.accept(">", ">=", "<", "<=", "==", "!="):
            self.parse_add()

    def parse_add(self):
        self.parse_mul()
        while self.accept("+", "-"):
            self.parse_mul()

    def parse_mul(self):
        self.parse_unary()
        while self.accept("*", "/"):
            self.parse_unary()

    def parse_unary(self):
        if self.accept("-", "+"):
            self.parse_unary()
        else:
            self.parse_atom()

    def parse_atom(self):
        t = self.peek()
        if t is None:
            raise ExprSyntaxError("unexpected end of expression")
        kind, val = t
        if kind in ("num", "str"):
            self.pos += 1
            return
        if kind == "ident":
            self.pos += 1
            self.idents.append(val)
            return
        if kind == "op" and val == "(":
            self.pos += 1
            self.parse_or()
            if not self.accept(")"):
                raise ExprSyntaxError("missing closing parenthesis")
            return
        raise ExprSyntaxError("unexpected token %r" % (val,))


def validate_expr(src, path):
    try:
        p = Parser(tokenize(src))
        p.parse()
    except ExprSyntaxError as e:
        raise ETLError("BAD_EXPR", "ETL_ERROR: invalid expression %r: %s" % (src, e), path)
    return p.idents


# ---------------------------------------------------------------------------
# Step validation / normalization
# ---------------------------------------------------------------------------

SUPPORTED_OPS = ("select", "filter", "map", "rename", "limit")


def require_trimmed_string(step, field, base):
    path = "%s.%s" % (base, field)
    if field not in step:
        raise schema_error("ETL_ERROR: missing required field '%s'" % field, path)
    val = step[field]
    if not isinstance(val, str):
        raise schema_error("ETL_ERROR: field '%s' must be a string" % field, path)
    val = val.strip()
    if not val:
        raise schema_error("ETL_ERROR: field '%s' must not be empty" % field, path)
    return val


def ordered(op, fields):
    out = {"op": op}
    for k in sorted(fields):
        out[k] = fields[k]
    return out


def norm_select(step, base):
    path = base + ".columns"
    if "columns" not in step:
        raise schema_error("ETL_ERROR: missing required field 'columns'", path)
    cols = step["columns"]
    if not isinstance(cols, list):
        raise schema_error("ETL_ERROR: field 'columns' must be an array of strings", path)
    if not cols:
        raise schema_error("ETL_ERROR: field 'columns' must not be empty", path)
    for j, c in enumerate(cols):
        cpath = path
        if not isinstance(c, str):
            raise schema_error("ETL_ERROR: column names must be strings", cpath)
        if not c.strip():
            raise schema_error("ETL_ERROR: column names must not be empty", cpath)
    return ordered("select", {"columns": list(cols)})


def norm_filter(step, base):
    where = require_trimmed_string(step, "where", base)
    validate_expr(where, base + ".where")
    return ordered("filter", {"where": where})


def norm_map(step, base):
    as_ = require_trimmed_string(step, "as", base)
    expr = require_trimmed_string(step, "expr", base)
    validate_expr(expr, base + ".expr")
    return ordered("map", {"as": as_, "expr": expr})


def norm_rename(step, base):
    has_mapping = "mapping" in step
    has_from = "from" in step
    has_to = "to" in step
    if has_mapping and (has_from or has_to):
        raise schema_error(
            "ETL_ERROR: rename accepts either 'mapping' or 'from'/'to', not both",
            base + ".mapping")
    if has_mapping:
        path = base + ".mapping"
        mapping = step["mapping"]
        if not isinstance(mapping, dict):
            raise schema_error("ETL_ERROR: field 'mapping' must be an object", path)
        if not mapping:
            raise schema_error("ETL_ERROR: field 'mapping' must not be empty", path)
        for k, v in mapping.items():
            kpath = "%s.%s" % (path, k)
            if not k.strip():
                raise schema_error("ETL_ERROR: mapping keys must not be empty", kpath)
            if not isinstance(v, str):
                raise schema_error("ETL_ERROR: mapping values must be strings", kpath)
            if not v.strip():
                raise schema_error("ETL_ERROR: mapping values must not be empty", kpath)
        return ordered("rename", {"mapping": dict(mapping)})
    if not has_from and not has_to:
        raise schema_error(
            "ETL_ERROR: rename requires 'mapping' or 'from' and 'to'", base + ".mapping")
    frm = require_trimmed_string(step, "from", base)
    to = require_trimmed_string(step, "to", base)
    return ordered("rename", {"mapping": {frm: to}})


def norm_limit(step, base):
    path = base + ".n"
    if "n" not in step:
        raise schema_error("ETL_ERROR: missing required field 'n'", path)
    n = step["n"]
    if isinstance(n, bool) or not isinstance(n, int):
        raise schema_error("ETL_ERROR: field 'n' must be an integer", path)
    if n < 0:
        raise schema_error("ETL_ERROR: field 'n' must be >= 0", path)
    return ordered("limit", {"n": n})


NORMALIZERS = {
    "select": norm_select,
    "filter": norm_filter,
    "map": norm_map,
    "rename": norm_rename,
    "limit": norm_limit,
}


def check_columns(norm, base, available):
    """Track available columns (only when known) and report MISSING_COLUMN."""
    if available is None:
        return None
    op = norm["op"]
    if op == "select":
        for j, c in enumerate(norm["columns"]):
            if c not in available:
                raise ETLError("MISSING_COLUMN",
                               "ETL_ERROR: column '%s' not found" % c,
                               "%s.columns" % base)
        return list(dict.fromkeys(norm["columns"]))
    if op == "rename":
        for k in norm["mapping"]:
            if k not in available:
                raise ETLError("MISSING_COLUMN",
                               "ETL_ERROR: column '%s' not found" % k,
                               "%s.mapping" % base)
        mapping = norm["mapping"]
        return list(dict.fromkeys(mapping.get(c, c) for c in available))
    if op == "map":
        cols = list(available)
        if norm["as"] not in cols:
            cols.append(norm["as"])
        return cols
    return available


def process(req):
    if not isinstance(req, dict):
        raise schema_error("ETL_ERROR: request must be a JSON object", "")
    if "pipeline" not in req:
        raise schema_error("ETL_ERROR: missing required field 'pipeline'", "pipeline")
    pipeline = req["pipeline"]
    if not isinstance(pipeline, dict):
        raise schema_error("ETL_ERROR: 'pipeline' must be an object", "pipeline")
    if "steps" not in pipeline:
        raise schema_error("ETL_ERROR: missing required field 'steps'", "pipeline.steps")
    steps = pipeline["steps"]
    if not isinstance(steps, list):
        raise schema_error("ETL_ERROR: 'steps' must be an array", "pipeline.steps")
    if "dataset" not in req:
        raise schema_error("ETL_ERROR: missing required field 'dataset'", "dataset")
    dataset = req["dataset"]
    if not isinstance(dataset, list):
        raise schema_error("ETL_ERROR: 'dataset' must be an array", "dataset")
    for i, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_error("ETL_ERROR: dataset rows must be objects", "dataset[%d]" % i)

    available = None
    if dataset:
        available = list(dict.fromkeys(k for row in dataset for k in row))

    normalized = []
    for i, step in enumerate(steps):
        base = "pipeline.steps[%d]" % i
        if not isinstance(step, dict):
            raise schema_error("ETL_ERROR: step must be an object", base)
        if "op" not in step:
            raise schema_error("ETL_ERROR: missing required field 'op'", base + ".op")
        op = step["op"]
        if not isinstance(op, str):
            raise schema_error("ETL_ERROR: field 'op' must be a string", base + ".op")
        op = op.strip().lower()
        if not op:
            raise schema_error("ETL_ERROR: field 'op' must not be empty", base + ".op")
        if op not in NORMALIZERS:
            raise ETLError("UNKNOWN_OP", "ETL_ERROR: unsupported op '%s'" % op, base + ".op")
        norm = NORMALIZERS[op](step, base)
        available = check_columns(norm, base, available)
        normalized.append(norm)
    return {"status": "ok", "normalized": {"steps": normalized}}


def main():
    raw = sys.stdin.read()
    try:
        try:
            req = json.loads(raw)
        except (ValueError, RecursionError) as e:
            raise schema_error("ETL_ERROR: invalid JSON input: %s" % e, "")
        result = process(req)
    except ETLError as e:
        out = {
            "status": "error",
            "error_code": e.code,
            "message": e.message,
            "path": e.path,
        }
        sys.stdout.write(json.dumps(out) + "\n")
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
