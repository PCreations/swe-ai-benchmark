#!/usr/bin/env python3
"""ETL pipeline spec parser: validates and normalizes a pipeline from STDIN."""
import json
import sys


class ETLError(Exception):
    def __init__(self, code, message, path):
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path


SCHEMA = "SCHEMA_VALIDATION_FAILED"
UNKNOWN_OP = "UNKNOWN_OP"
MISSING_COLUMN = "MISSING_COLUMN"
BAD_EXPR = "BAD_EXPR"


def fail(code, msg, path):
    raise ETLError(code, "ETL_ERROR: " + msg, path)


# ---------------------------------------------------------------- expressions

KEYWORDS = {"and", "or", "not"}
LITERAL_WORDS = {"true", "false", "null", "none"}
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
            low = word.lower()
            if low in KEYWORDS:
                tokens.append(("kw", low))
            elif low in LITERAL_WORDS:
                tokens.append(("lit", word))
            else:
                tokens.append(("ident", word))
            i = j
            continue
        if c in "'\"":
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
        if src[i:i + 2] in TWO_CHAR_OPS:
            tokens.append(("op", src[i:i + 2]))
            i += 2
            continue
        if c in ONE_CHAR_OPS:
            tokens.append(("op", c))
            i += 1
            continue
        raise ValueError("unexpected character %r at position %d" % (c, i))
    return tokens


class Parser:
    def __init__(self, tokens):
        self.toks = tokens
        self.pos = 0

    def peek(self):
        return self.toks[self.pos] if self.pos < len(self.toks) else (None, None)

    def take(self):
        t = self.peek()
        self.pos += 1
        return t

    def parse(self):
        if not self.toks:
            raise ValueError("empty expression")
        self.or_expr()
        if self.pos != len(self.toks):
            raise ValueError("unexpected token %r" % (self.peek()[1],))

    def or_expr(self):
        self.and_expr()
        while self.peek() == ("kw", "or"):
            self.take()
            self.and_expr()

    def and_expr(self):
        self.not_expr()
        while self.peek() == ("kw", "and"):
            self.take()
            self.not_expr()

    def not_expr(self):
        if self.peek() == ("kw", "not"):
            self.take()
            self.not_expr()
        else:
            self.comparison()

    def comparison(self):
        self.additive()
        while self.peek()[0] == "op" and self.peek()[1] in (">", ">=", "<", "<=", "==", "!="):
            self.take()
            self.additive()

    def additive(self):
        self.term()
        while self.peek() in (("op", "+"), ("op", "-")):
            self.take()
            self.term()

    def term(self):
        self.unary()
        while self.peek() in (("op", "*"), ("op", "/")):
            self.take()
            self.unary()

    def unary(self):
        if self.peek() == ("op", "-"):
            self.take()
            # disallow '--' style consecutive operators
            if self.peek() in (("op", "-"), ("op", "+")):
                raise ValueError("consecutive operators")
            self.unary()
        else:
            self.primary()

    def primary(self):
        kind, val = self.take()
        if kind in ("num", "str", "ident", "lit"):
            return
        if (kind, val) == ("op", "("):
            self.or_expr()
            if self.take() != ("op", ")"):
                raise ValueError("missing closing parenthesis")
            return
        if kind is None:
            raise ValueError("unexpected end of expression")
        raise ValueError("unexpected token %r" % (val,))


def validate_expr(src):
    Parser(tokenize(src)).parse()


# ---------------------------------------------------------------- validation

def require_nonempty_str(step, key, path, trim=True):
    if key not in step:
        fail(SCHEMA, "missing required field '%s'" % key, path + "." + key)
    v = step[key]
    if not isinstance(v, str):
        fail(SCHEMA, "field '%s' must be a string" % key, path + "." + key)
    t = v.strip()
    if t == "":
        fail(SCHEMA, "field '%s' must not be empty" % key, path + "." + key)
    return t if trim else v


def check_expr(step, key, path):
    expr = require_nonempty_str(step, key, path)
    try:
        validate_expr(expr)
    except ValueError as e:
        fail(BAD_EXPR, "invalid expression in '%s': %s" % (key, e), path + "." + key)
    return expr


def norm_select(step, path, cols):
    if "columns" not in step:
        fail(SCHEMA, "missing required field 'columns'", path + ".columns")
    c = step["columns"]
    if not isinstance(c, list):
        fail(SCHEMA, "'columns' must be an array of strings", path + ".columns")
    if not c:
        fail(SCHEMA, "'columns' must not be empty", path + ".columns")
    for j, name in enumerate(c):
        p = "%s.columns[%d]" % (path, j)
        if not isinstance(name, str):
            fail(SCHEMA, "column names must be strings", p)
        if name.strip() == "":
            fail(SCHEMA, "column names must not be empty", p)
    if cols is not None:
        for j, name in enumerate(c):
            if name not in cols:
                fail(MISSING_COLUMN, "unknown column '%s'" % name, "%s.columns[%d]" % (path, j))
        cols = [x for x in c]
    return {"op": "select", "columns": list(c)}, cols


def norm_filter(step, path, cols):
    return {"op": "filter", "where": check_expr(step, "where", path)}, cols


def norm_map(step, path, cols):
    as_ = require_nonempty_str(step, "as", path)
    expr = check_expr(step, "expr", path)
    if cols is not None and as_ not in cols:
        cols = cols + [as_]
    return {"op": "map", "as": as_, "expr": expr}, cols


def norm_rename(step, path, cols):
    has_ft = "from" in step or "to" in step
    has_map = "mapping" in step
    if has_ft and has_map:
        fail(SCHEMA, "rename accepts either 'from'/'to' or 'mapping', not both", path)
    if has_map:
        m = step["mapping"]
        if not isinstance(m, dict):
            fail(SCHEMA, "'mapping' must be an object", path + ".mapping")
        if not m:
            fail(SCHEMA, "'mapping' must not be empty", path + ".mapping")
        for k, v in m.items():
            if k.strip() == "":
                fail(SCHEMA, "mapping keys must not be empty", path + ".mapping")
            if not isinstance(v, str):
                fail(SCHEMA, "mapping values must be strings", path + ".mapping." + k)
            if v.strip() == "":
                fail(SCHEMA, "mapping values must not be empty", path + ".mapping." + k)
        mapping = dict(m)
        src_path = path + ".mapping"
    elif has_ft:
        f = require_nonempty_str(step, "from", path)
        t = require_nonempty_str(step, "to", path)
        mapping = {f: t}
        src_path = path + ".from"
    else:
        fail(SCHEMA, "rename requires 'from'/'to' or 'mapping'", path)
    if cols is not None:
        for k in mapping:
            if k not in cols:
                fail(MISSING_COLUMN, "unknown column '%s'" % k,
                     src_path + "." + k if has_map else src_path)
        new = []
        for c in cols:
            nc = mapping.get(c, c)
            if nc not in new:
                new.append(nc)
        cols = new
    return {"op": "rename", "mapping": mapping}, cols


def norm_limit(step, path, cols):
    if "n" not in step:
        fail(SCHEMA, "missing required field 'n'", path + ".n")
    n = step["n"]
    if isinstance(n, bool) or not isinstance(n, int):
        fail(SCHEMA, "'n' must be an integer", path + ".n")
    if n < 0:
        fail(SCHEMA, "'n' must be >= 0", path + ".n")
    return {"op": "limit", "n": n}, cols


HANDLERS = {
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
        fail(SCHEMA, "request must be a JSON object", "")
    if "pipeline" not in req:
        fail(SCHEMA, "missing required field 'pipeline'", "pipeline")
    pipeline = req["pipeline"]
    if not isinstance(pipeline, dict):
        fail(SCHEMA, "'pipeline' must be an object", "pipeline")
    if "steps" not in pipeline:
        fail(SCHEMA, "missing required field 'steps'", "pipeline.steps")
    steps = pipeline["steps"]
    if not isinstance(steps, list):
        fail(SCHEMA, "'steps' must be an array", "pipeline.steps")
    if "dataset" not in req:
        fail(SCHEMA, "missing required field 'dataset'", "dataset")
    dataset = req["dataset"]
    if not isinstance(dataset, list):
        fail(SCHEMA, "'dataset' must be an array", "dataset")
    cols = None
    for i, row in enumerate(dataset):
        if not isinstance(row, dict):
            fail(SCHEMA, "dataset rows must be objects", "dataset[%d]" % i)
        if cols is None:
            cols = []
        for k in row:
            if k not in cols:
                cols.append(k)

    out = []
    for i, step in enumerate(steps):
        path = "pipeline.steps[%d]" % i
        if not isinstance(step, dict):
            fail(SCHEMA, "step must be an object", path)
        if "op" not in step:
            fail(SCHEMA, "missing required field 'op'", path + ".op")
        op = step["op"]
        if not isinstance(op, str):
            fail(SCHEMA, "'op' must be a string", path + ".op")
        op = op.strip().lower()
        if op == "":
            fail(SCHEMA, "'op' must not be empty", path + ".op")
        if op not in HANDLERS:
            fail(UNKNOWN_OP, "unsupported op '%s'" % op, path + ".op")
        norm, cols = HANDLERS[op](step, path, cols)
        out.append(order_step(norm))
    return {"status": "ok", "normalized": {"steps": out}}


def main():
    try:
        raw = sys.stdin.read()
        try:
            req = json.loads(raw)
        except ValueError as e:
            fail(SCHEMA, "invalid JSON input: %s" % e, "")
        result = process(req)
    except ETLError as e:
        sys.stdout.write(json.dumps({
            "status": "error",
            "error_code": e.code,
            "message": e.message,
            "path": e.path,
        }) + "\n")
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
