#!/usr/bin/env python3
"""ETL pipeline spec parser: validates and normalizes a pipeline read from STDIN."""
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

KEYWORDS = {"and", "or", "not", "true", "false", "null", "none"}
TWO_CHAR_OPS = {">=", "<=", "==", "!="}
ONE_CHAR_OPS = {"+", "-", "*", "/", ">", "<", "(", ")"}


def tokenize(src):
    tokens = []
    i, n = 0, len(src)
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
            if j < n and (src[j].isalnum() or src[j] in "_."):
                raise ValueError("malformed number at position %d" % i)
            tokens.append(("num", src[i:j]))
            i = j
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (src[j].isalnum() or src[j] == "_"):
                j += 1
            word = src[i:j]
            low = word.lower()
            if low in ("and", "or", "not"):
                tokens.append(("op", low))
            elif low in ("true", "false", "null", "none"):
                tokens.append(("lit", low))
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
        raise ValueError("unexpected character %r at position %d" % (c, i))
    return tokens


class Parser:
    """Grammar:
    expr    := or
    or      := and ('or' and)*
    and     := not ('and' not)*
    not     := 'not' not | cmp
    cmp     := add (cmpop add)*
    add     := mul (('+'|'-') mul)*
    mul     := unary (('*'|'/') unary)*
    unary   := ('-'|'+') unary | primary
    primary := num | str | lit | ident | '(' expr ')'
    """

    def __init__(self, tokens):
        self.toks = tokens
        self.pos = 0

    def peek(self):
        return self.toks[self.pos] if self.pos < len(self.toks) else None

    def is_op(self, *ops):
        t = self.peek()
        return t is not None and t[0] == "op" and t[1] in ops

    def advance(self):
        t = self.peek()
        self.pos += 1
        return t

    def parse(self):
        if not self.toks:
            raise ValueError("empty expression")
        self.parse_or()
        if self.peek() is not None:
            raise ValueError("unexpected token %r" % self.peek()[1])

    def parse_or(self):
        self.parse_and()
        while self.is_op("or"):
            self.advance()
            self.parse_and()

    def parse_and(self):
        self.parse_not()
        while self.is_op("and"):
            self.advance()
            self.parse_not()

    def parse_not(self):
        if self.is_op("not"):
            self.advance()
            self.parse_not()
        else:
            self.parse_cmp()

    def parse_cmp(self):
        self.parse_add()
        while self.is_op(">", ">=", "<", "<=", "==", "!="):
            self.advance()
            self.parse_add()

    def parse_add(self):
        self.parse_mul()
        while self.is_op("+", "-"):
            self.advance()
            self.parse_mul()

    def parse_mul(self):
        self.parse_unary()
        while self.is_op("*", "/"):
            self.advance()
            self.parse_unary()

    def parse_unary(self):
        if self.is_op("-", "+"):
            self.advance()
            self.parse_unary()
        else:
            self.parse_primary()

    def parse_primary(self):
        t = self.peek()
        if t is None:
            raise ValueError("unexpected end of expression")
        kind, val = t
        if kind in ("num", "str", "lit", "ident"):
            self.advance()
            return
        if kind == "op" and val == "(":
            self.advance()
            self.parse_or()
            if not self.is_op(")"):
                raise ValueError("missing closing parenthesis")
            self.advance()
            return
        raise ValueError("unexpected token %r" % val)


def validate_expr(src, path):
    try:
        Parser(tokenize(src)).parse()
    except ValueError as e:
        raise ETLError("BAD_EXPR", "ETL_ERROR: invalid expression: %s" % e, path)


# ---------------------------------------------------------------------------
# Step validation / normalization
# ---------------------------------------------------------------------------

def require_nonempty_trimmed(step, field, path):
    fpath = "%s.%s" % (path, field)
    if field not in step:
        raise schema_err("ETL_ERROR: missing required field '%s'" % field, fpath)
    val = step[field]
    if not isinstance(val, str):
        raise schema_err("ETL_ERROR: field '%s' must be a string" % field, fpath)
    val = val.strip()
    if not val:
        raise schema_err("ETL_ERROR: field '%s' must not be empty" % field, fpath)
    return val


def norm_select(step, path, cols):
    fpath = path + ".columns"
    if "columns" not in step:
        raise schema_err("ETL_ERROR: missing required field 'columns'", fpath)
    columns = step["columns"]
    if not isinstance(columns, list):
        raise schema_err("ETL_ERROR: 'columns' must be an array of strings", fpath)
    if not columns:
        raise schema_err("ETL_ERROR: 'columns' must not be empty", fpath)
    for i, c in enumerate(columns):
        cpath = fpath
        if not isinstance(c, str):
            raise schema_err("ETL_ERROR: column names must be strings", cpath)
        if not c.strip():
            raise schema_err("ETL_ERROR: column name must not be empty", cpath)
    if cols is not None:
        for i, c in enumerate(columns):
            if c not in cols:
                raise ETLError("MISSING_COLUMN",
                               "ETL_ERROR: column '%s' not found" % c,
                               "%s[%d]" % (fpath, i))
        cols = list(dict.fromkeys(columns))
    return {"op": "select", "columns": list(columns)}, cols


def norm_filter(step, path, cols):
    where = require_nonempty_trimmed(step, "where", path)
    validate_expr(where, path + ".where")
    return {"op": "filter", "where": where}, cols


def norm_map(step, path, cols):
    as_ = require_nonempty_trimmed(step, "as", path)
    expr = require_nonempty_trimmed(step, "expr", path)
    validate_expr(expr, path + ".expr")
    if cols is not None and as_ not in cols:
        cols = cols + [as_]
    return {"op": "map", "as": as_, "expr": expr}, cols


def norm_rename(step, path, cols):
    has_mapping = "mapping" in step
    has_from_to = "from" in step or "to" in step
    if has_mapping and has_from_to:
        raise schema_err("ETL_ERROR: rename accepts either 'mapping' or 'from'/'to', not both",
                         path + ".mapping")
    if has_mapping:
        mpath = path + ".mapping"
        mapping = step["mapping"]
        if not isinstance(mapping, dict):
            raise schema_err("ETL_ERROR: 'mapping' must be an object", mpath)
        if not mapping:
            raise schema_err("ETL_ERROR: 'mapping' must not be empty", mpath)
        for k, v in mapping.items():
            kpath = "%s.%s" % (mpath, k)
            if not k.strip():
                raise schema_err("ETL_ERROR: mapping keys must not be empty", kpath)
            if not isinstance(v, str):
                raise schema_err("ETL_ERROR: mapping values must be strings", kpath)
            if not v.strip():
                raise schema_err("ETL_ERROR: mapping values must not be empty", kpath)
        mapping = dict(mapping)
        key_paths = {k: "%s.%s" % (mpath, k) for k in mapping}
    elif has_from_to:
        src = require_nonempty_trimmed(step, "from", path)
        dst = require_nonempty_trimmed(step, "to", path)
        mapping = {src: dst}
        key_paths = {src: path + ".from"}
    else:
        raise schema_err("ETL_ERROR: rename requires 'mapping' or 'from'/'to'", path + ".mapping")

    if cols is not None:
        for k in mapping:
            if k not in cols:
                raise ETLError("MISSING_COLUMN",
                               "ETL_ERROR: column '%s' not found" % k, key_paths[k])
        cols = list(dict.fromkeys(mapping.get(c, c) for c in cols))
    return {"op": "rename", "mapping": mapping}, cols


def norm_limit(step, path, cols):
    fpath = path + ".n"
    if "n" not in step:
        raise schema_err("ETL_ERROR: missing required field 'n'", fpath)
    n = step["n"]
    if isinstance(n, bool) or not isinstance(n, int):
        raise schema_err("ETL_ERROR: 'n' must be an integer", fpath)
    if n < 0:
        raise schema_err("ETL_ERROR: 'n' must be >= 0", fpath)
    return {"op": "limit", "n": n}, cols


OPS = {
    "select": norm_select,
    "filter": norm_filter,
    "map": norm_map,
    "rename": norm_rename,
    "limit": norm_limit,
}


def order_step(step):
    out = {"op": step["op"]}
    for k in sorted(k for k in step if k != "op"):
        out[k] = step[k]
    return out


def process(req):
    if not isinstance(req, dict):
        raise schema_err("ETL_ERROR: request must be a JSON object", "")
    if "pipeline" not in req:
        raise schema_err("ETL_ERROR: missing required field 'pipeline'", "pipeline")
    pipeline = req["pipeline"]
    if not isinstance(pipeline, dict):
        raise schema_err("ETL_ERROR: 'pipeline' must be an object", "pipeline")
    if "steps" not in pipeline:
        raise schema_err("ETL_ERROR: missing required field 'steps'", "pipeline.steps")
    steps = pipeline["steps"]
    if not isinstance(steps, list):
        raise schema_err("ETL_ERROR: 'steps' must be an array", "pipeline.steps")
    if "dataset" not in req:
        raise schema_err("ETL_ERROR: missing required field 'dataset'", "dataset")
    dataset = req["dataset"]
    if not isinstance(dataset, list):
        raise schema_err("ETL_ERROR: 'dataset' must be an array", "dataset")
    for i, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_err("ETL_ERROR: dataset rows must be objects", "dataset[%d]" % i)

    # Column tracking only when the dataset gives us a known schema.
    cols = None
    if dataset:
        cols = list(dict.fromkeys(k for row in dataset for k in row))

    normalized = []
    for i, step in enumerate(steps):
        path = "pipeline.steps[%d]" % i
        if not isinstance(step, dict):
            raise schema_err("ETL_ERROR: step must be an object", path)
        if "op" not in step:
            raise schema_err("ETL_ERROR: step is missing 'op'", path + ".op")
        op = step["op"]
        if not isinstance(op, str):
            raise schema_err("ETL_ERROR: 'op' must be a string", path + ".op")
        op = op.strip().lower()
        if not op:
            raise schema_err("ETL_ERROR: 'op' must not be empty", path + ".op")
        if op not in OPS:
            raise ETLError("UNKNOWN_OP", "ETL_ERROR: unsupported op '%s'" % op, path + ".op")
        norm, cols = OPS[op](step, path, cols)
        normalized.append(order_step(norm))
    return {"status": "ok", "normalized": {"steps": normalized}}


def main():
    raw = sys.stdin.read()
    try:
        try:
            req = json.loads(raw)
        except ValueError as e:
            raise schema_err("ETL_ERROR: invalid JSON input: %s" % e, "")
        result = process(req)
    except ETLError as e:
        out = {"status": "error", "error_code": e.code, "message": e.message, "path": e.path}
        sys.stdout.write(json.dumps(out) + "\n")
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
