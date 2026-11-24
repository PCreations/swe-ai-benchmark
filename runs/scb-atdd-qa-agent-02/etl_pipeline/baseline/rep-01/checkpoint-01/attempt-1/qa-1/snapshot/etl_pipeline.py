#!/usr/bin/env python3
"""ETL pipeline specification parser / normalizer.

Reads a JSON request from STDIN, validates and normalizes the pipeline,
and writes a JSON response to STDOUT. Exit code 0 on success, 1 on error.
"""
import json
import sys


class ETLError(Exception):
    def __init__(self, code, message, path):
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path


def schema_err(msg, path):
    return ETLError("SCHEMA_VALIDATION_FAILED", msg, path)


# ---------------------------------------------------------------------------
# Expression validation
# ---------------------------------------------------------------------------

KEYWORDS = {"and", "or", "not"}
LITERAL_WORDS = {"true", "false", "null", "none", "True", "False", "None"}
TWO_CHAR_OPS = {">=", "<=", "==", "!="}
ONE_CHAR_OPS = {"+", "-", "*", "/", ">", "<"}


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
            if j < n and src[j] in "eE":
                k = j + 1
                if k < n and src[k] in "+-":
                    k += 1
                if k < n and src[k].isdigit():
                    while k < n and src[k].isdigit():
                        k += 1
                    j = k
            if j < n and (src[j].isalpha() or src[j] == "_" or src[j] == "."):
                raise ValueError("malformed number at position %d" % i)
            tokens.append(("num", src[i:j]))
            i = j
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (src[j].isalnum() or src[j] == "_"):
                j += 1
            word = src[i:j]
            if word in KEYWORDS:
                tokens.append(("kw", word))
            elif word in LITERAL_WORDS:
                tokens.append(("lit", word))
            else:
                tokens.append(("ident", word))
            i = j
            continue
        if c in ("'", '"'):
            j = i + 1
            while j < n and src[j] != c:
                if src[j] == "\\":
                    j += 1
                j += 1
            if j >= n:
                raise ValueError("unterminated string literal")
            tokens.append(("str", src[i:j + 1]))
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
        if c in "()":
            tokens.append((c, c))
            i += 1
            continue
        raise ValueError("unexpected character %r at position %d" % (c, i))
    return tokens


class Parser:
    """Recursive-descent grammar:

    expr    := or
    or      := and ('or' and)*
    and     := not ('and' not)*
    not     := 'not' not | cmp
    cmp     := add (CMPOP add)*
    add     := mul (('+'|'-') mul)*
    mul     := unary (('*'|'/') unary)*
    unary   := ('-'|'+') unary | primary
    primary := NUM | STR | IDENT | LIT | '(' expr ')'
    """

    CMP = {">", ">=", "<", "<=", "==", "!="}

    def __init__(self, tokens):
        self.t = tokens
        self.i = 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else (None, None)

    def take(self):
        tok = self.peek()
        self.i += 1
        return tok

    def parse(self):
        if not self.t:
            raise ValueError("empty expression")
        self.parse_or()
        if self.i != len(self.t):
            raise ValueError("unexpected token %r" % (self.peek()[1],))

    def parse_or(self):
        self.parse_and()
        while self.peek() == ("kw", "or"):
            self.take()
            self.parse_and()

    def parse_and(self):
        self.parse_not()
        while self.peek() == ("kw", "and"):
            self.take()
            self.parse_not()

    def parse_not(self):
        if self.peek() == ("kw", "not"):
            self.take()
            self.parse_not()
        else:
            self.parse_cmp()

    def parse_cmp(self):
        self.parse_add()
        while self.peek()[0] == "op" and self.peek()[1] in self.CMP:
            self.take()
            self.parse_add()

    def parse_add(self):
        self.parse_mul()
        while self.peek()[0] == "op" and self.peek()[1] in ("+", "-"):
            self.take()
            self.parse_mul()

    def parse_mul(self):
        self.parse_unary()
        while self.peek()[0] == "op" and self.peek()[1] in ("*", "/"):
            self.take()
            self.parse_unary()

    def parse_unary(self):
        if self.peek()[0] == "op" and self.peek()[1] in ("+", "-"):
            self.take()
            self.parse_unary()
        else:
            self.parse_primary()

    def parse_primary(self):
        kind, val = self.take()
        if kind in ("num", "str", "ident", "lit"):
            return
        if kind == "(":
            self.parse_or()
            if self.take()[0] != ")":
                raise ValueError("missing closing parenthesis")
            return
        if kind is None:
            raise ValueError("unexpected end of expression")
        raise ValueError("unexpected token %r" % (val,))


def validate_expr(src, path):
    try:
        Parser(tokenize(src)).parse()
    except ValueError as e:
        raise ETLError("BAD_EXPR", "invalid expression %r: %s" % (src, e), path)


# ---------------------------------------------------------------------------
# Step validation / normalization
# ---------------------------------------------------------------------------

def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def require_trimmed_string(step, field, base):
    path = "%s.%s" % (base, field)
    if field not in step:
        raise schema_err("missing required field '%s'" % field, path)
    v = step[field]
    if not isinstance(v, str):
        raise schema_err("field '%s' must be a string" % field, path)
    v = v.strip()
    if not v:
        raise schema_err("field '%s' must not be empty" % field, path)
    return v


def norm_select(step, base):
    path = base + ".columns"
    if "columns" not in step:
        raise schema_err("missing required field 'columns'", path)
    cols = step["columns"]
    if not isinstance(cols, list):
        raise schema_err("field 'columns' must be an array of strings", path)
    if not cols:
        raise schema_err("field 'columns' must not be empty", path)
    for j, c in enumerate(cols):
        if not isinstance(c, str):
            raise schema_err("columns[%d] must be a string" % j, path)
        if not c.strip():
            raise schema_err("columns[%d] must not be empty" % j, path)
    return {"columns": list(cols)}


def norm_filter(step, base):
    where = require_trimmed_string(step, "where", base)
    validate_expr(where, base + ".where")
    return {"where": where}


def norm_map(step, base):
    as_ = require_trimmed_string(step, "as", base)
    expr = require_trimmed_string(step, "expr", base)
    validate_expr(expr, base + ".expr")
    return {"as": as_, "expr": expr}


def norm_rename(step, base):
    has_mapping = "mapping" in step
    has_from_to = "from" in step or "to" in step
    if has_mapping and has_from_to:
        raise schema_err("rename accepts either 'mapping' or 'from'/'to', not both",
                         base + ".mapping")
    if has_mapping:
        path = base + ".mapping"
        mapping = step["mapping"]
        if not isinstance(mapping, dict):
            raise schema_err("field 'mapping' must be an object", path)
        if not mapping:
            raise schema_err("field 'mapping' must not be empty", path)
        for k, v in mapping.items():
            if not k.strip():
                raise schema_err("mapping keys must not be empty", path)
            if not isinstance(v, str):
                raise schema_err("mapping value for %r must be a string" % k, path)
            if not v.strip():
                raise schema_err("mapping value for %r must not be empty" % k, path)
        return {"mapping": dict(mapping)}
    if not has_from_to:
        raise schema_err("rename requires 'mapping' or 'from' and 'to'", base + ".mapping")
    src = require_trimmed_string(step, "from", base)
    dst = require_trimmed_string(step, "to", base)
    return {"mapping": {src: dst}}


def norm_limit(step, base):
    path = base + ".n"
    if "n" not in step:
        raise schema_err("missing required field 'n'", path)
    n = step["n"]
    if not is_int(n):
        raise schema_err("field 'n' must be an integer", path)
    if n < 0:
        raise schema_err("field 'n' must be >= 0", path)
    return {"n": n}


OPS = {
    "select": norm_select,
    "filter": norm_filter,
    "map": norm_map,
    "rename": norm_rename,
    "limit": norm_limit,
}


def normalize_step(step, i):
    base = "pipeline.steps[%d]" % i
    if not isinstance(step, dict):
        raise schema_err("step must be an object", base)
    if "op" not in step:
        raise schema_err("missing required field 'op'", base + ".op")
    op = step["op"]
    if not isinstance(op, str):
        raise schema_err("field 'op' must be a string", base + ".op")
    op = op.strip().lower()
    if not op:
        raise schema_err("field 'op' must not be empty", base + ".op")
    if op not in OPS:
        raise ETLError("UNKNOWN_OP", "unsupported op '%s'" % op, base + ".op")
    fields = OPS[op](step, base)
    out = {"op": op}
    for k in sorted(fields):
        out[k] = fields[k]
    return out


def track_columns(step, columns, base):
    if columns is None:
        return None
    op = step["op"]
    if op == "rename":
        mapping = step["mapping"]
        for src in mapping:
            if src not in columns:
                raise ETLError("MISSING_COLUMN",
                               "rename source column '%s' not found" % src,
                               base + ".mapping." + src)
        out = {}
        for c in columns:
            out.setdefault(mapping.get(c, c), None)
        return out
    if op == "select":
        return {c: None for c in step["columns"]}
    if op == "map":
        out = dict(columns)
        out.setdefault(step["as"], None)
        return out
    return columns


def process(req):
    if not isinstance(req, dict):
        raise schema_err("request must be a JSON object", "")
    if "pipeline" not in req:
        raise schema_err("missing required field 'pipeline'", "pipeline")
    pipeline = req["pipeline"]
    if not isinstance(pipeline, dict):
        raise schema_err("'pipeline' must be an object", "pipeline")
    if "steps" not in pipeline:
        raise schema_err("missing required field 'steps'", "pipeline.steps")
    steps = pipeline["steps"]
    if not isinstance(steps, list):
        raise schema_err("'steps' must be an array", "pipeline.steps")
    if "dataset" not in req:
        raise schema_err("missing required field 'dataset'", "dataset")
    dataset = req["dataset"]
    if not isinstance(dataset, list):
        raise schema_err("'dataset' must be an array", "dataset")
    for j, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_err("dataset[%d] must be an object" % j, "dataset[%d]" % j)
    # Columns known from the dataset rows (union of keys, in first-seen order).
    # Only checked when the dataset has rows; tracked through the pipeline.
    columns = None
    if dataset:
        columns = {}
        for row in dataset:
            for k in row:
                columns.setdefault(k, None)
    normalized = []
    for i, s in enumerate(steps):
        ns = normalize_step(s, i)
        columns = track_columns(ns, columns, "pipeline.steps[%d]" % i)
        normalized.append(ns)
    return {"status": "ok", "normalized": {"steps": normalized}}


def main():
    try:
        raw = sys.stdin.read()
        try:
            req = json.loads(raw)
        except ValueError as e:
            raise schema_err("invalid JSON input: %s" % e, "")
        result = process(req)
    except ETLError as e:
        sys.stdout.write(json.dumps({
            "status": "error",
            "error_code": e.code,
            "message": "ETL_ERROR: " + e.message,
            "path": e.path,
        }) + "\n")
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
