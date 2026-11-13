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


def schema_error(msg, path):
    return ETLError("SCHEMA_VALIDATION_FAILED", msg, path)


# ---------------------------------------------------------------------------
# Expression tokenizer / parser
# ---------------------------------------------------------------------------

KEYWORDS = {"and", "or", "not", "true", "false", "null", "none", "True", "False", "None"}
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
            if word in ("and", "or", "not"):
                tokens.append(("kw", word))
            elif word in KEYWORDS:
                tokens.append(("lit", word))
            else:
                tokens.append(("ident", word))
            i = j
            continue
        if c in ("'", '"'):
            q = c
            j = i + 1
            while j < n and src[j] != q:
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
    """Recursive-descent parser. Grammar:

    or_expr   := and_expr ('or' and_expr)*
    and_expr  := not_expr ('and' not_expr)*
    not_expr  := 'not' not_expr | cmp_expr
    cmp_expr  := add_expr (CMP add_expr)*
    add_expr  := mul_expr (('+'|'-') mul_expr)*
    mul_expr  := unary (('*'|'/') unary)*
    unary     := ('+'|'-') unary | primary
    primary   := NUM | STR | LIT | IDENT | '(' or_expr ')'
    """

    CMP = {">", ">=", "<", "<=", "==", "!="}

    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0
        self.idents = []

    def peek(self):
        if self.pos < len(self.tokens):
            return self.tokens[self.pos]
        return None

    def take(self):
        tok = self.peek()
        self.pos += 1
        return tok

    def is_tok(self, kind, value=None):
        tok = self.peek()
        if tok is None or tok[0] != kind:
            return False
        return value is None or tok[1] == value

    def parse(self):
        if not self.tokens:
            raise ValueError("empty expression")
        self.or_expr()
        if self.peek() is not None:
            raise ValueError("unexpected token %r" % self.peek()[1])

    def or_expr(self):
        self.and_expr()
        while self.is_tok("kw", "or"):
            self.take()
            self.and_expr()

    def and_expr(self):
        self.not_expr()
        while self.is_tok("kw", "and"):
            self.take()
            self.not_expr()

    def not_expr(self):
        if self.is_tok("kw", "not"):
            self.take()
            self.not_expr()
        else:
            self.cmp_expr()

    def cmp_expr(self):
        self.add_expr()
        while self.peek() is not None and self.peek()[0] == "op" and self.peek()[1] in self.CMP:
            self.take()
            self.add_expr()

    def add_expr(self):
        self.mul_expr()
        while self.is_tok("op", "+") or self.is_tok("op", "-"):
            self.take()
            self.mul_expr()

    def mul_expr(self):
        self.unary()
        while self.is_tok("op", "*") or self.is_tok("op", "/"):
            self.take()
            self.unary()

    def unary(self):
        if self.is_tok("op", "+") or self.is_tok("op", "-"):
            self.take()
            self.unary()
        else:
            self.primary()

    def primary(self):
        tok = self.take()
        if tok is None:
            raise ValueError("unexpected end of expression")
        kind, val = tok
        if kind in ("num", "str", "lit"):
            return
        if kind == "ident":
            self.idents.append(val)
            return
        if kind == "op" and val == "(":
            self.or_expr()
            if not self.is_tok("op", ")"):
                raise ValueError("missing closing parenthesis")
            self.take()
            return
        raise ValueError("unexpected token %r" % val)


def validate_expr(src, path):
    try:
        parser = Parser(tokenize(src))
        parser.parse()
    except ValueError as e:
        raise ETLError("BAD_EXPR", "invalid expression %r: %s" % (src, e), path)
    return parser.idents


# ---------------------------------------------------------------------------
# Step validation / normalization
# ---------------------------------------------------------------------------

def require_string(step, field, path, trim=True):
    fpath = "%s.%s" % (path, field)
    if field not in step:
        raise schema_error("missing required field '%s'" % field, fpath)
    val = step[field]
    if not isinstance(val, str):
        raise schema_error("field '%s' must be a string" % field, fpath)
    if trim:
        val = val.strip()
    if val.strip() == "":
        raise schema_error("field '%s' must not be empty" % field, fpath)
    return val


def norm_select(step, path):
    fpath = path + ".columns"
    if "columns" not in step:
        raise schema_error("missing required field 'columns'", fpath)
    cols = step["columns"]
    if not isinstance(cols, list):
        raise schema_error("field 'columns' must be an array of strings", fpath)
    if len(cols) == 0:
        raise schema_error("field 'columns' must not be empty", fpath)
    for i, c in enumerate(cols):
        if not isinstance(c, str):
            raise schema_error("columns[%d] must be a string" % i, "%s[%d]" % (fpath, i))
        if c.strip() == "":
            raise schema_error("columns[%d] must not be empty" % i, "%s[%d]" % (fpath, i))
    return {"columns": list(cols)}


def norm_filter(step, path):
    where = require_string(step, "where", path)
    validate_expr(where, path + ".where")
    return {"where": where}


def norm_map(step, path):
    as_ = require_string(step, "as", path)
    expr = require_string(step, "expr", path)
    validate_expr(expr, path + ".expr")
    return {"as": as_, "expr": expr}


def norm_rename(step, path):
    has_mapping = "mapping" in step
    has_from_to = "from" in step or "to" in step
    if has_mapping and has_from_to:
        raise schema_error("rename accepts either 'from'/'to' or 'mapping', not both", path)
    if has_mapping:
        fpath = path + ".mapping"
        mapping = step["mapping"]
        if not isinstance(mapping, dict):
            raise schema_error("field 'mapping' must be an object", fpath)
        if len(mapping) == 0:
            raise schema_error("field 'mapping' must not be empty", fpath)
        for k, v in mapping.items():
            if k.strip() == "":
                raise schema_error("mapping keys must not be empty", fpath)
            if not isinstance(v, str):
                raise schema_error("mapping value for %r must be a string" % k, "%s.%s" % (fpath, k))
            if v.strip() == "":
                raise schema_error("mapping value for %r must not be empty" % k, "%s.%s" % (fpath, k))
        return {"mapping": dict(mapping)}
    if not has_from_to:
        raise schema_error("rename requires 'from' and 'to', or 'mapping'", path + ".mapping")
    frm = require_string(step, "from", path)
    to = require_string(step, "to", path)
    return {"mapping": {frm: to}}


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


def normalize_step(step, path):
    if not isinstance(step, dict):
        raise schema_error("step must be an object", path)
    if "op" not in step:
        raise schema_error("missing required field 'op'", path + ".op")
    op = step["op"]
    if not isinstance(op, str):
        raise schema_error("field 'op' must be a string", path + ".op")
    op = op.strip().lower()
    if op == "":
        raise schema_error("field 'op' must not be empty", path + ".op")
    if op not in OPS:
        raise ETLError("UNKNOWN_OP", "unsupported op '%s'" % op, path + ".op")
    fields = OPS[op](step, path)
    out = {"op": op}
    for k in sorted(fields):
        out[k] = fields[k]
    return out


# ---------------------------------------------------------------------------
# Column tracking (only when the dataset provides rows to infer columns from)
# ---------------------------------------------------------------------------

def check_columns(steps, dataset):
    if not dataset:
        return
    columns = set()
    for row in dataset:
        columns.update(row.keys())
    for i, step in enumerate(steps):
        path = "pipeline.steps[%d]" % i
        op = step["op"]
        if op == "select":
            for j, c in enumerate(step["columns"]):
                if c not in columns:
                    raise ETLError("MISSING_COLUMN", "unknown column '%s'" % c,
                                   "%s.columns[%d]" % (path, j))
            columns = set(step["columns"])
        elif op == "filter":
            for ident in validate_expr(step["where"], path + ".where"):
                if ident not in columns:
                    raise ETLError("MISSING_COLUMN", "unknown column '%s'" % ident, path + ".where")
        elif op == "map":
            for ident in validate_expr(step["expr"], path + ".expr"):
                if ident not in columns:
                    raise ETLError("MISSING_COLUMN", "unknown column '%s'" % ident, path + ".expr")
            columns.add(step["as"])
        elif op == "rename":
            mapping = step["mapping"]
            for src in mapping:
                if src not in columns:
                    raise ETLError("MISSING_COLUMN", "unknown column '%s'" % src,
                                   "%s.mapping.%s" % (path, src))
            columns = set(mapping.get(c, c) for c in columns)


# ---------------------------------------------------------------------------
# Request handling
# ---------------------------------------------------------------------------

def process(raw):
    try:
        req = json.loads(raw)
    except (ValueError, TypeError) as e:
        raise schema_error("invalid JSON input: %s" % e, "")
    if not isinstance(req, dict):
        raise schema_error("request must be a JSON object", "")
    if "pipeline" not in req:
        raise schema_error("missing required field 'pipeline'", "pipeline")
    pipeline = req["pipeline"]
    if not isinstance(pipeline, dict):
        raise schema_error("'pipeline' must be an object", "pipeline")
    if "steps" not in pipeline:
        raise schema_error("missing required field 'steps'", "pipeline.steps")
    steps = pipeline["steps"]
    if not isinstance(steps, list):
        raise schema_error("'steps' must be an array", "pipeline.steps")
    if "dataset" not in req:
        raise schema_error("missing required field 'dataset'", "dataset")
    dataset = req["dataset"]
    if not isinstance(dataset, list):
        raise schema_error("'dataset' must be an array", "dataset")
    for i, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_error("dataset[%d] must be an object" % i, "dataset[%d]" % i)

    normalized = [normalize_step(s, "pipeline.steps[%d]" % i) for i, s in enumerate(steps)]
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
