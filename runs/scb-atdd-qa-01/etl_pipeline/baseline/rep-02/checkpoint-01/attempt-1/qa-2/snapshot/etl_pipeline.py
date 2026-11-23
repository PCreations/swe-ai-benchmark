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

_TWO_CHAR_OPS = (">=", "<=", "==", "!=")
_ONE_CHAR_OPS = ("+", "-", "*", "/", ">", "<", "(", ")")
_KEYWORDS = ("and", "or", "not")
_LITERALS = ("true", "false", "null")


class ExprError(Exception):
    pass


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
            if j < n and (expr[j] in "eE"):
                k = j + 1
                if k < n and expr[k] in "+-":
                    k += 1
                if k < n and expr[k].isdigit():
                    while k < n and expr[k].isdigit():
                        k += 1
                    j = k
            if j < n and (expr[j].isalpha() or expr[j] == "_" or expr[j] == "."):
                raise ExprError("malformed number at position %d" % i)
            tokens.append(("num", expr[i:j]))
            i = j
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (expr[j].isalnum() or expr[j] == "_"):
                j += 1
            word = expr[i:j]
            low = word.lower()
            if low in _KEYWORDS:
                tokens.append((low, word))
            elif low in _LITERALS:
                tokens.append(("lit", word))
            else:
                tokens.append(("ident", word))
            i = j
            continue
        if c in ("'", '"'):
            j = i + 1
            while j < n and expr[j] != c:
                if expr[j] == "\\":
                    j += 1
                j += 1
            if j >= n:
                raise ExprError("unterminated string literal at position %d" % i)
            tokens.append(("str", expr[i:j + 1]))
            i = j + 1
            continue
        if expr[i:i + 2] in _TWO_CHAR_OPS:
            tokens.append(("op", expr[i:i + 2]))
            i += 2
            continue
        if c in _ONE_CHAR_OPS:
            tokens.append(("op", c))
            i += 1
            continue
        raise ExprError("unexpected character %r at position %d" % (c, i))
    return tokens


class Parser:
    """Recursive-descent validator.

    or_expr   := and_expr ('or' and_expr)*
    and_expr  := not_expr ('and' not_expr)*
    not_expr  := 'not' not_expr | cmp_expr
    cmp_expr  := add_expr (CMP add_expr)*
    add_expr  := mul_expr (('+'|'-') mul_expr)*
    mul_expr  := unary (('*'|'/') unary)*
    unary     := ('-'|'+') unary | primary
    primary   := NUMBER | STRING | IDENT | LITERAL | '(' or_expr ')'
    """

    CMP = (">", ">=", "<", "<=", "==", "!=")

    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0

    def peek(self):
        if self.pos < len(self.tokens):
            return self.tokens[self.pos]
        return None

    def is_op(self, *vals):
        t = self.peek()
        return t is not None and t[0] == "op" and t[1] in vals

    def is_kw(self, kw):
        t = self.peek()
        return t is not None and t[0] == kw

    def parse(self):
        if not self.tokens:
            raise ExprError("empty expression")
        self.or_expr()
        if self.pos != len(self.tokens):
            raise ExprError("unexpected token %r" % self.tokens[self.pos][1])

    def or_expr(self):
        self.and_expr()
        while self.is_kw("or"):
            self.pos += 1
            self.and_expr()

    def and_expr(self):
        self.not_expr()
        while self.is_kw("and"):
            self.pos += 1
            self.not_expr()

    def not_expr(self):
        if self.is_kw("not"):
            self.pos += 1
            self.not_expr()
        else:
            self.cmp_expr()

    def cmp_expr(self):
        self.add_expr()
        while self.is_op(*self.CMP):
            self.pos += 1
            self.add_expr()

    def add_expr(self):
        self.mul_expr()
        while self.is_op("+", "-"):
            self.pos += 1
            self.mul_expr()

    def mul_expr(self):
        self.unary()
        while self.is_op("*", "/"):
            self.pos += 1
            self.unary()

    def unary(self):
        if self.is_op("-", "+"):
            self.pos += 1
            self.unary()
        else:
            self.primary()

    def primary(self):
        t = self.peek()
        if t is None:
            raise ExprError("unexpected end of expression")
        kind, val = t
        if kind in ("num", "str", "ident", "lit"):
            self.pos += 1
            return
        if kind == "op" and val == "(":
            self.pos += 1
            self.or_expr()
            if not self.is_op(")"):
                raise ExprError("missing closing parenthesis")
            self.pos += 1
            return
        raise ExprError("unexpected token %r" % val)


def validate_expr(expr, path):
    try:
        Parser(tokenize(expr)).parse()
    except ExprError as e:
        raise ETLError("BAD_EXPR", "invalid expression: %s" % e, path)


# ---------------------------------------------------------------------------
# Step validation
# ---------------------------------------------------------------------------

def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def require_trimmed_string(step, key, base):
    path = "%s.%s" % (base, key)
    if key not in step:
        raise schema_err("missing required field '%s'" % key, path)
    v = step[key]
    if not isinstance(v, str):
        raise schema_err("field '%s' must be a string" % key, path)
    v = v.strip()
    if not v:
        raise schema_err("field '%s' must not be empty" % key, path)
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
        cpath = "%s[%d]" % (path, j)
        if not isinstance(c, str):
            raise schema_err("column names must be strings", cpath)
        if not c.strip():
            raise schema_err("column names must not be empty", cpath)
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
        raise schema_err(
            "rename accepts either 'mapping' or 'from'/'to', not both",
            base + ".mapping")
    if has_mapping:
        path = base + ".mapping"
        mapping = step["mapping"]
        if not isinstance(mapping, dict):
            raise schema_err("field 'mapping' must be an object", path)
        if not mapping:
            raise schema_err("field 'mapping' must not be empty", path)
        for k, v in mapping.items():
            kpath = "%s.%s" % (path, k)
            if not k.strip():
                raise schema_err("mapping keys must not be empty", kpath)
            if not isinstance(v, str):
                raise schema_err("mapping values must be strings", kpath)
            if not v.strip():
                raise schema_err("mapping values must not be empty", kpath)
        return {"mapping": dict(mapping)}
    if not has_from_to:
        raise schema_err(
            "rename requires 'mapping' or 'from' and 'to'", base + ".mapping")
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


HANDLERS = {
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
    op_path = base + ".op"
    if "op" not in step:
        raise schema_err("missing required field 'op'", op_path)
    op = step["op"]
    if not isinstance(op, str):
        raise schema_err("field 'op' must be a string", op_path)
    op = op.strip().lower()
    if not op:
        raise schema_err("field 'op' must not be empty", op_path)
    handler = HANDLERS.get(op)
    if handler is None:
        raise ETLError("UNKNOWN_OP", "unsupported op '%s'" % op, op_path)
    fields = handler(step, base)
    out = {"op": op}
    for k in sorted(fields):
        out[k] = fields[k]
    return out


def check_columns(steps, dataset):
    """Track the set of known columns through the pipeline and report
    references to columns that cannot exist.

    The initial schema is the union of keys of the dataset rows; when the
    dataset is empty the schema is unknown until a ``select`` defines it.
    """
    known = None
    if dataset:
        known = []
        for row in dataset:
            for k in row:
                if k not in known:
                    known.append(k)
    for i, step in enumerate(steps):
        base = "pipeline.steps[%d]" % i
        op = step["op"]
        if op == "select":
            if known is not None:
                for j, c in enumerate(step["columns"]):
                    if c not in known:
                        raise ETLError(
                            "MISSING_COLUMN", "unknown column '%s'" % c,
                            base + ".columns[%d]" % j)
            known = list(step["columns"])
        elif op == "map":
            if known is not None and step["as"] not in known:
                known.append(step["as"])
        elif op == "rename":
            mapping = step["mapping"]
            if known is not None:
                for src in mapping:
                    if src not in known:
                        raise ETLError(
                            "MISSING_COLUMN", "unknown column '%s'" % src,
                            base + ".mapping." + src)
                known = [mapping.get(c, c) for c in known]


def process(request):
    if not isinstance(request, dict):
        raise schema_err("request must be a JSON object", "")
    if "pipeline" not in request:
        raise schema_err("missing required field 'pipeline'", "pipeline")
    pipeline = request["pipeline"]
    if not isinstance(pipeline, dict):
        raise schema_err("field 'pipeline' must be an object", "pipeline")
    if "steps" not in pipeline:
        raise schema_err("missing required field 'steps'", "pipeline.steps")
    steps = pipeline["steps"]
    if not isinstance(steps, list):
        raise schema_err("field 'steps' must be an array", "pipeline.steps")
    if "dataset" not in request:
        raise schema_err("missing required field 'dataset'", "dataset")
    dataset = request["dataset"]
    if not isinstance(dataset, list):
        raise schema_err("field 'dataset' must be an array", "dataset")
    for j, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_err("dataset rows must be objects", "dataset[%d]" % j)
    normalized = []
    for i, s in enumerate(steps):
        normalized.append(normalize_step(s, i))
        check_columns(normalized, dataset)
    return {"status": "ok", "normalized": {"steps": normalized}}


def main():
    raw = sys.stdin.read()
    try:
        try:
            request = json.loads(raw)
        except ValueError as e:
            raise schema_err("invalid JSON input: %s" % e, "")
        result = process(request)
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
