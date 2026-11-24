#!/usr/bin/env python3
"""ETL pipeline specification parser / normalizer.

Reads a JSON request from STDIN, validates and normalizes the pipeline
steps, and writes a JSON response to STDOUT.
"""
import json
import sys


class ETLError(Exception):
    def __init__(self, code, message, path):
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path


def schema_error(msg, path):
    return ETLError("SCHEMA_VALIDATION_FAILED", msg, path)


# --------------------------------------------------------------------------
# Expression validation
# --------------------------------------------------------------------------

KEYWORDS = {"and", "or", "not", "true", "false", "null", "none"}
COMPARE_OPS = {">", ">=", "<", "<=", "==", "!="}
SINGLE_CHAR_OPS = set("+-*/()")


def tokenize(expr):
    tokens = []
    i = 0
    n = len(expr)
    while i < n:
        c = expr[i]
        if c.isspace():
            i += 1
            continue
        if c.isdigit() or (c == "." and i + 1 < n and expr[i + 1].isdigit()):
            j = i
            seen_dot = False
            while j < n and (expr[j].isdigit() or (expr[j] == "." and not seen_dot)):
                if expr[j] == ".":
                    seen_dot = True
                j += 1
            if j < n and expr[j] in "eE":
                k = j + 1
                if k < n and expr[k] in "+-":
                    k += 1
                if k < n and expr[k].isdigit():
                    while k < n and expr[k].isdigit():
                        k += 1
                    j = k
            if j < n and (expr[j].isalpha() or expr[j] == "_" or expr[j] == "."):
                raise ValueError("malformed number at position %d" % i)
            tokens.append(("num", expr[i:j]))
            i = j
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (expr[j].isalnum() or expr[j] == "_"):
                j += 1
            word = expr[i:j]
            if word.lower() in KEYWORDS and word.lower() in ("and", "or", "not"):
                tokens.append(("kw", word.lower()))
            elif word.lower() in ("true", "false", "null", "none"):
                tokens.append(("lit", word))
            else:
                tokens.append(("ident", word))
            i = j
            continue
        if c in "'\"":
            quote = c
            j = i + 1
            closed = False
            while j < n:
                if expr[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if expr[j] == quote:
                    closed = True
                    break
                j += 1
            if not closed:
                raise ValueError("unterminated string literal at position %d" % i)
            tokens.append(("str", expr[i:j + 1]))
            i = j + 1
            continue
        two = expr[i:i + 2]
        if two in (">=", "<=", "==", "!="):
            tokens.append(("cmp", two))
            i += 2
            continue
        if c in "<>":
            tokens.append(("cmp", c))
            i += 1
            continue
        if c in SINGLE_CHAR_OPS:
            tokens.append(("op", c))
            i += 1
            continue
        raise ValueError("unexpected character '%s' at position %d" % (c, i))
    return tokens


class ExprParser:
    """Recursive-descent parser used purely for syntax validation.

    Grammar:
        or_expr   := and_expr ('or' and_expr)*
        and_expr  := not_expr ('and' not_expr)*
        not_expr  := 'not' not_expr | cmp_expr
        cmp_expr  := add_expr (CMP add_expr)*
        add_expr  := mul_expr (('+'|'-') mul_expr)*
        mul_expr  := unary (('*'|'/') unary)*
        unary     := '-' unary | '+' unary | primary
        primary   := NUM | STR | LIT | IDENT | '(' or_expr ')'
    """

    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0

    def peek(self):
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def advance(self):
        tok = self.peek()
        self.pos += 1
        return tok

    def parse(self):
        if not self.tokens:
            raise ValueError("empty expression")
        self.or_expr()
        if self.peek() is not None:
            raise ValueError("unexpected token '%s'" % self.peek()[1])

    def or_expr(self):
        self.and_expr()
        while self.peek() == ("kw", "or"):
            self.advance()
            self.and_expr()

    def and_expr(self):
        self.not_expr()
        while self.peek() == ("kw", "and"):
            self.advance()
            self.not_expr()

    def not_expr(self):
        if self.peek() == ("kw", "not"):
            self.advance()
            self.not_expr()
        else:
            self.cmp_expr()

    def cmp_expr(self):
        self.add_expr()
        while self.peek() is not None and self.peek()[0] == "cmp":
            self.advance()
            self.add_expr()

    def add_expr(self):
        self.mul_expr()
        while self.peek() in (("op", "+"), ("op", "-")):
            self.advance()
            self.mul_expr()

    def mul_expr(self):
        self.unary()
        while self.peek() in (("op", "*"), ("op", "/")):
            self.advance()
            self.unary()

    def unary(self):
        if self.peek() in (("op", "-"), ("op", "+")):
            self.advance()
            self.unary()
        else:
            self.primary()

    def primary(self):
        tok = self.peek()
        if tok is None:
            raise ValueError("unexpected end of expression")
        kind, val = tok
        if kind in ("num", "str", "lit", "ident"):
            self.advance()
            return
        if tok == ("op", "("):
            self.advance()
            self.or_expr()
            if self.peek() != ("op", ")"):
                raise ValueError("missing closing parenthesis")
            self.advance()
            return
        raise ValueError("unexpected token '%s'" % val)


def validate_expr(expr, path):
    try:
        ExprParser(tokenize(expr)).parse()
    except ValueError as e:
        raise ETLError("BAD_EXPR", "invalid expression: %s" % e, path)


# --------------------------------------------------------------------------
# Step normalization
# --------------------------------------------------------------------------

def require_trimmed_string(step, key, path):
    fpath = "%s.%s" % (path, key)
    if key not in step:
        raise schema_error("missing required field '%s'" % key, fpath)
    val = step[key]
    if not isinstance(val, str):
        raise schema_error("field '%s' must be a string" % key, fpath)
    val = val.strip()
    if not val:
        raise schema_error("field '%s' must not be empty" % key, fpath)
    return val


def norm_select(step, path):
    fpath = path + ".columns"
    if "columns" not in step:
        raise schema_error("missing required field 'columns'", fpath)
    cols = step["columns"]
    if not isinstance(cols, list):
        raise schema_error("field 'columns' must be an array of strings", fpath)
    for c in cols:
        if not isinstance(c, str):
            raise schema_error("field 'columns' must be an array of strings", fpath)
        if not c.strip():
            raise schema_error("column names must not be empty", fpath)
    return {"columns": list(cols)}


def norm_filter(step, path):
    where = require_trimmed_string(step, "where", path)
    validate_expr(where, path + ".where")
    return {"where": where}


def norm_map(step, path):
    as_ = require_trimmed_string(step, "as", path)
    expr = require_trimmed_string(step, "expr", path)
    validate_expr(expr, path + ".expr")
    return {"as": as_, "expr": expr}


def norm_rename(step, path):
    has_mapping = "mapping" in step
    has_from_to = "from" in step or "to" in step
    if has_mapping and has_from_to:
        raise schema_error("rename accepts either 'from'/'to' or 'mapping', not both",
                           path + ".mapping")
    if has_mapping:
        mpath = path + ".mapping"
        mapping = step["mapping"]
        if not isinstance(mapping, dict):
            raise schema_error("field 'mapping' must be an object", mpath)
        if not mapping:
            raise schema_error("field 'mapping' must not be empty", mpath)
        for k, v in mapping.items():
            if not isinstance(v, str):
                raise schema_error("mapping values must be strings", "%s.%s" % (mpath, k))
            if not k.strip():
                raise schema_error("mapping keys must not be empty", mpath)
            if not v.strip():
                raise schema_error("mapping values must not be empty", "%s.%s" % (mpath, k))
        return {"mapping": dict(mapping)}
    if not has_from_to:
        raise schema_error("rename requires 'from' and 'to' or 'mapping'", path + ".mapping")
    src = require_trimmed_string(step, "from", path)
    dst = require_trimmed_string(step, "to", path)
    return {"mapping": {src: dst}}


def norm_limit(step, path):
    fpath = path + ".n"
    if "n" not in step:
        raise schema_error("missing required field 'n'", fpath)
    n = step["n"]
    if isinstance(n, bool) or not isinstance(n, int):
        raise schema_error("field 'n' must be an integer", fpath)
    if n < 0:
        raise schema_error("field 'n' must be >= 0", fpath)
    return {"n": n}


OPS = {
    "select": norm_select,
    "filter": norm_filter,
    "map": norm_map,
    "rename": norm_rename,
    "limit": norm_limit,
}


def normalize_step(step, index):
    path = "pipeline.steps[%d]" % index
    if not isinstance(step, dict):
        raise schema_error("step must be an object", path)
    if "op" not in step:
        raise schema_error("missing required field 'op'", path + ".op")
    op = step["op"]
    if not isinstance(op, str):
        raise schema_error("field 'op' must be a string", path + ".op")
    op = op.strip().lower()
    if not op:
        raise schema_error("field 'op' must not be empty", path + ".op")
    if op not in OPS:
        raise ETLError("UNKNOWN_OP", "unsupported op '%s'" % op, path + ".op")
    fields = OPS[op](step, path)
    out = {"op": op}
    for k in sorted(fields):
        out[k] = fields[k]
    return out


def check_columns(steps, dataset):
    """Track available columns through the pipeline (only when data exists)."""
    if not dataset:
        return
    cols = set()
    for row in dataset:
        cols.update(row.keys())
    for i, step in enumerate(steps):
        path = "pipeline.steps[%d]" % i
        op = step["op"]
        if op == "select":
            for j, c in enumerate(step["columns"]):
                if c not in cols:
                    raise ETLError("MISSING_COLUMN", "column '%s' not found" % c,
                                   "%s.columns[%d]" % (path, j))
            cols = set(step["columns"])
        elif op == "map":
            cols.add(step["as"])
        elif op == "rename":
            mapping = step["mapping"]
            for src in mapping:
                if src not in cols:
                    raise ETLError("MISSING_COLUMN", "column '%s' not found" % src,
                                   path + ".mapping." + src)
            new_cols = set(c for c in cols if c not in mapping)
            new_cols.update(mapping.values())
            cols = new_cols


def process(raw):
    try:
        req = json.loads(raw)
    except ValueError as e:
        raise schema_error("invalid JSON input: %s" % e, "")
    if not isinstance(req, dict):
        raise schema_error("request must be a JSON object", "")
    if "pipeline" not in req:
        raise schema_error("missing required field 'pipeline'", "pipeline")
    pipeline = req["pipeline"]
    if not isinstance(pipeline, dict):
        raise schema_error("field 'pipeline' must be an object", "pipeline")
    if "steps" not in pipeline:
        raise schema_error("missing required field 'steps'", "pipeline.steps")
    steps = pipeline["steps"]
    if not isinstance(steps, list):
        raise schema_error("field 'steps' must be an array", "pipeline.steps")
    if "dataset" not in req:
        raise schema_error("missing required field 'dataset'", "dataset")
    dataset = req["dataset"]
    if not isinstance(dataset, list):
        raise schema_error("field 'dataset' must be an array", "dataset")
    for i, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_error("dataset rows must be objects", "dataset[%d]" % i)

    normalized = [normalize_step(s, i) for i, s in enumerate(steps)]
    check_columns(normalized, dataset)
    return {"status": "ok", "normalized": {"steps": normalized}}


def main():
    raw = sys.stdin.read()
    try:
        result = process(raw)
    except ETLError as e:
        out = {
            "status": "error",
            "error_code": e.code,
            "message": "ETL_ERROR: " + e.message,
            "path": e.path,
        }
        sys.stdout.write(json.dumps(out) + "\n")
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
