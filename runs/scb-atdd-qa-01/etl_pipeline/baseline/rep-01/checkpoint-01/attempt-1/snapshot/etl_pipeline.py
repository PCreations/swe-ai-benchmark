#!/usr/bin/env python3
"""ETL pipeline specification parser / normalizer.

Reads a JSON request from STDIN, validates and normalizes the pipeline
steps, and writes a JSON response to STDOUT.
"""
import json
import sys

SUPPORTED_OPS = ("select", "filter", "map", "rename", "limit")


class ETLError(Exception):
    def __init__(self, code, message, path):
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path


def schema_error(message, path):
    return ETLError("SCHEMA_VALIDATION_FAILED", message, path)


# ---------------------------------------------------------------------------
# Expression tokenizer / parser (syntax validation only)
# ---------------------------------------------------------------------------

KEYWORDS = {"and", "or", "not", "true", "false", "null", "True", "False", "None"}
TWO_CHAR_OPS = (">=", "<=", "==", "!=")
ONE_CHAR_OPS = ("+", "-", "*", "/", ">", "<", "(", ")")


class ExprSyntaxError(Exception):
    pass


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
            if j < n and (src[j].isalpha() or src[j] == "_" or src[j] == "."):
                raise ExprSyntaxError("malformed number at position %d" % i)
            tokens.append(("num", src[i:j]))
            i = j
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (src[j].isalnum() or src[j] == "_"):
                j += 1
            word = src[i:j]
            if word in ("and", "or", "not"):
                tokens.append(("op", word))
            elif word in KEYWORDS:
                tokens.append(("lit", word))
            else:
                tokens.append(("ident", word))
            i = j
            continue
        if c in ("'", '"'):
            quote = c
            j = i + 1
            while j < n and src[j] != quote:
                if src[j] == "\\":
                    j += 1
                j += 1
            if j >= n:
                raise ExprSyntaxError("unterminated string literal")
            tokens.append(("str", src[i + 1:j]))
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
    """Grammar:
    expr    := or
    or      := and ('or' and)*
    and     := not ('and' not)*
    not     := 'not' not | cmp
    cmp     := add (CMPOP add)*
    add     := mul (('+'|'-') mul)*
    mul     := unary (('*'|'/') unary)*
    unary   := ('-'|'+') unary | primary
    primary := NUM | STR | LIT | IDENT | '(' expr ')'
    """

    CMP_OPS = (">", ">=", "<", "<=", "==", "!=")

    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0
        self.identifiers = []

    def peek(self):
        if self.pos < len(self.tokens):
            return self.tokens[self.pos]
        return None

    def accept_op(self, *ops):
        tok = self.peek()
        if tok is not None and tok[0] == "op" and tok[1] in ops:
            self.pos += 1
            return tok
        return None

    def parse(self):
        if not self.tokens:
            raise ExprSyntaxError("empty expression")
        self.parse_or()
        if self.pos != len(self.tokens):
            raise ExprSyntaxError("unexpected token %r" % (self.tokens[self.pos][1],))
        return self.identifiers

    def parse_or(self):
        self.parse_and()
        while self.accept_op("or"):
            self.parse_and()

    def parse_and(self):
        self.parse_not()
        while self.accept_op("and"):
            self.parse_not()

    def parse_not(self):
        if self.accept_op("not"):
            self.parse_not()
        else:
            self.parse_cmp()

    def parse_cmp(self):
        self.parse_add()
        while self.accept_op(*self.CMP_OPS):
            self.parse_add()

    def parse_add(self):
        self.parse_mul()
        while self.accept_op("+", "-"):
            self.parse_mul()

    def parse_mul(self):
        self.parse_unary()
        while self.accept_op("*", "/"):
            self.parse_unary()

    def parse_unary(self):
        if self.accept_op("-", "+"):
            self.parse_unary()
        else:
            self.parse_primary()

    def parse_primary(self):
        tok = self.peek()
        if tok is None:
            raise ExprSyntaxError("unexpected end of expression")
        kind, val = tok
        if kind in ("num", "str", "lit"):
            self.pos += 1
            return
        if kind == "ident":
            self.pos += 1
            self.identifiers.append(val)
            return
        if kind == "op" and val == "(":
            self.pos += 1
            self.parse_or()
            if not self.accept_op(")"):
                raise ExprSyntaxError("missing closing parenthesis")
            return
        raise ExprSyntaxError("unexpected token %r" % (val,))


def validate_expr(src, path):
    """Return the list of identifiers referenced by the expression."""
    try:
        return Parser(tokenize(src)).parse()
    except ExprSyntaxError as exc:
        raise ETLError("BAD_EXPR", "ETL_ERROR: invalid expression: %s" % exc, path)


# ---------------------------------------------------------------------------
# Step validation / normalization
# ---------------------------------------------------------------------------

def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def require_nonempty_str(step, field, base, trim=True):
    path = "%s.%s" % (base, field)
    if field not in step:
        raise schema_error("ETL_ERROR: missing required field '%s'" % field, path)
    val = step[field]
    if not isinstance(val, str):
        raise schema_error("ETL_ERROR: field '%s' must be a string" % field, path)
    stripped = val.strip()
    if not stripped:
        raise schema_error("ETL_ERROR: field '%s' must not be empty" % field, path)
    return stripped if trim else val


def normalize_select(step, base):
    path = base + ".columns"
    if "columns" not in step:
        raise schema_error("ETL_ERROR: missing required field 'columns'", path)
    cols = step["columns"]
    if not isinstance(cols, list):
        raise schema_error("ETL_ERROR: 'columns' must be an array of strings", path)
    if not cols:
        raise schema_error("ETL_ERROR: 'columns' must not be empty", path)
    for j, c in enumerate(cols):
        cpath = "%s[%d]" % (path, j)
        if not isinstance(c, str):
            raise schema_error("ETL_ERROR: column name must be a string", cpath)
        if not c.strip():
            raise schema_error("ETL_ERROR: column name must not be empty", cpath)
    return {"columns": list(cols)}


def normalize_filter(step, base):
    where = require_nonempty_str(step, "where", base)
    validate_expr(where, base + ".where")
    return {"where": where}


def normalize_map(step, base):
    as_ = require_nonempty_str(step, "as", base)
    expr = require_nonempty_str(step, "expr", base)
    validate_expr(expr, base + ".expr")
    return {"as": as_, "expr": expr}


def normalize_rename(step, base):
    has_mapping = "mapping" in step
    has_from_to = "from" in step or "to" in step
    if has_mapping and has_from_to:
        raise schema_error(
            "ETL_ERROR: rename requires either 'from'/'to' or 'mapping', not both",
            base + ".mapping",
        )
    if has_mapping:
        path = base + ".mapping"
        mapping = step["mapping"]
        if not isinstance(mapping, dict):
            raise schema_error("ETL_ERROR: 'mapping' must be an object", path)
        if not mapping:
            raise schema_error("ETL_ERROR: 'mapping' must not be empty", path)
        for k, v in mapping.items():
            kpath = "%s.%s" % (path, k)
            if not k.strip():
                raise schema_error("ETL_ERROR: mapping key must not be empty", kpath)
            if not isinstance(v, str):
                raise schema_error("ETL_ERROR: mapping value must be a string", kpath)
            if not v.strip():
                raise schema_error("ETL_ERROR: mapping value must not be empty", kpath)
        targets = list(mapping.values())
        if len(set(targets)) != len(targets):
            raise schema_error("ETL_ERROR: mapping has duplicate target names", path)
        return {"mapping": dict(mapping)}
    if not has_from_to:
        raise schema_error(
            "ETL_ERROR: rename requires 'from' and 'to' or 'mapping'", base + ".mapping"
        )
    src = require_nonempty_str(step, "from", base)
    dst = require_nonempty_str(step, "to", base)
    return {"mapping": {src: dst}}


def normalize_limit(step, base):
    path = base + ".n"
    if "n" not in step:
        raise schema_error("ETL_ERROR: missing required field 'n'", path)
    n = step["n"]
    if isinstance(n, float) and n.is_integer():
        n = int(n)
    if not is_int(n):
        raise schema_error("ETL_ERROR: 'n' must be an integer", path)
    if n < 0:
        raise schema_error("ETL_ERROR: 'n' must be >= 0", path)
    return {"n": n}


NORMALIZERS = {
    "select": normalize_select,
    "filter": normalize_filter,
    "map": normalize_map,
    "rename": normalize_rename,
    "limit": normalize_limit,
}


def normalize_step(step, index):
    base = "pipeline.steps[%d]" % index
    if not isinstance(step, dict):
        raise schema_error("ETL_ERROR: step must be an object", base)
    op_path = base + ".op"
    if "op" not in step:
        raise schema_error("ETL_ERROR: missing required field 'op'", op_path)
    op = step["op"]
    if not isinstance(op, str):
        raise schema_error("ETL_ERROR: 'op' must be a string", op_path)
    op = op.strip().lower()
    if not op:
        raise schema_error("ETL_ERROR: 'op' must not be empty", op_path)
    if op not in NORMALIZERS:
        raise ETLError("UNKNOWN_OP", "ETL_ERROR: unsupported op '%s'" % op, op_path)
    fields = NORMALIZERS[op](step, base)
    out = {"op": op}
    for key in sorted(fields):
        out[key] = fields[key]
    return out


# ---------------------------------------------------------------------------
# Column tracking (only meaningful when the dataset has rows)
# ---------------------------------------------------------------------------

def check_columns(steps, dataset):
    if not dataset:
        return
    columns = []
    seen = set()
    for row in dataset:
        for k in row:
            if k not in seen:
                seen.add(k)
                columns.append(k)
    available = set(columns)

    def missing(name, path):
        return ETLError(
            "MISSING_COLUMN", "ETL_ERROR: unknown column '%s'" % name, path
        )

    for i, step in enumerate(steps):
        base = "pipeline.steps[%d]" % i
        op = step["op"]
        if op == "select":
            for j, c in enumerate(step["columns"]):
                if c not in available:
                    raise missing(c, "%s.columns[%d]" % (base, j))
            available = set(step["columns"])
        elif op == "filter":
            for ident in Parser(tokenize(step["where"])).parse():
                if ident not in available:
                    raise missing(ident, base + ".where")
        elif op == "map":
            for ident in Parser(tokenize(step["expr"])).parse():
                if ident not in available:
                    raise missing(ident, base + ".expr")
            available.add(step["as"])
        elif op == "rename":
            mapping = step["mapping"]
            for src in mapping:
                if src not in available:
                    raise missing(src, "%s.mapping.%s" % (base, src))
            new_avail = set(c for c in available if c not in mapping)
            new_avail.update(mapping.values())
            available = new_avail


# ---------------------------------------------------------------------------
# Request handling
# ---------------------------------------------------------------------------

def process(raw):
    try:
        req = json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise schema_error("ETL_ERROR: invalid JSON input: %s" % exc, "")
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
            raise schema_error(
                "ETL_ERROR: dataset rows must be objects", "dataset[%d]" % i
            )

    normalized = [normalize_step(step, i) for i, step in enumerate(steps)]
    check_columns(normalized, dataset)
    return {"status": "ok", "normalized": {"steps": normalized}}


def main():
    raw = sys.stdin.read()
    try:
        result = process(raw)
    except ETLError as err:
        out = {
            "status": "error",
            "error_code": err.code,
            "message": err.message,
            "path": err.path,
        }
        sys.stdout.write(json.dumps(out) + "\n")
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
