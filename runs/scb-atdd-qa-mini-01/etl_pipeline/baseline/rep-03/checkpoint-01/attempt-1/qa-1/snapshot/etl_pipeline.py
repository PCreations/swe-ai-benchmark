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

KEYWORDS = {"and", "or", "not", "true", "false", "null", "True", "False", "None"}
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
            seen_exp = False
            while j < n:
                ch = src[j]
                if ch.isdigit():
                    j += 1
                elif ch == "." and not seen_dot and not seen_exp:
                    seen_dot = True
                    j += 1
                elif ch in "eE" and not seen_exp and j + 1 < n and (
                    src[j + 1].isdigit()
                    or (src[j + 1] in "+-" and j + 2 < n and src[j + 2].isdigit())
                ):
                    seen_exp = True
                    j += 2
                else:
                    break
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
            if word in ("and", "or", "not"):
                tokens.append(("op", word))
            elif word in KEYWORDS:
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
        return self.toks[self.pos] if self.pos < len(self.toks) else None

    def accept(self, *ops):
        t = self.peek()
        if t is not None and t[0] == "op" and t[1] in ops:
            self.pos += 1
            return t
        return None

    def parse(self):
        if not self.toks:
            raise ValueError("empty expression")
        self.or_expr()
        if self.pos != len(self.toks):
            raise ValueError("unexpected token %r" % self.peek()[1])

    def or_expr(self):
        self.and_expr()
        while self.accept("or"):
            self.and_expr()

    def and_expr(self):
        self.not_expr()
        while self.accept("and"):
            self.not_expr()

    def not_expr(self):
        if self.accept("not"):
            self.not_expr()
        else:
            self.comparison()

    def comparison(self):
        self.additive()
        while self.accept(">", ">=", "<", "<=", "==", "!="):
            self.additive()

    def additive(self):
        self.term()
        while self.accept("+", "-"):
            self.term()

    def term(self):
        self.unary()
        while self.accept("*", "/"):
            self.unary()

    def unary(self):
        if self.accept("-", "+"):
            self.unary()
        else:
            self.primary()

    def primary(self):
        t = self.peek()
        if t is None:
            raise ValueError("unexpected end of expression")
        if t[0] in ("num", "ident", "str", "lit"):
            self.pos += 1
            return
        if t == ("op", "("):
            self.pos += 1
            self.or_expr()
            if not self.accept(")"):
                raise ValueError("missing closing parenthesis")
            return
        raise ValueError("unexpected token %r" % t[1])


def validate_expr(expr, path):
    try:
        Parser(tokenize(expr)).parse()
    except ValueError as e:
        raise ETLError("BAD_EXPR", "invalid expression %r: %s" % (expr, e), path)


# ---------------------------------------------------------------------------
# Step validation / normalization
# ---------------------------------------------------------------------------

def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def get_trimmed_str(step, field, path):
    if field not in step:
        raise schema_err("missing required field '%s'" % field, path)
    v = step[field]
    if not isinstance(v, str):
        raise schema_err("field '%s' must be a string" % field, path)
    v = v.strip()
    if not v:
        raise schema_err("field '%s' must not be empty" % field, path)
    return v


def check_name(v, desc, path):
    if not isinstance(v, str):
        raise schema_err("%s must be a string" % desc, path)
    if not v.strip():
        raise schema_err("%s must not be empty" % desc, path)


def norm_select(step, base, cols):
    path = base + ".columns"
    if "columns" not in step:
        raise schema_err("select requires 'columns'", path)
    columns = step["columns"]
    if not isinstance(columns, list):
        raise schema_err("'columns' must be an array of strings", path)
    if not columns:
        raise schema_err("'columns' must not be empty", path)
    for j, c in enumerate(columns):
        check_name(c, "column name", path)
    if cols is not None:
        for j, c in enumerate(columns):
            if c not in cols:
                raise ETLError("MISSING_COLUMN", "column '%s' not found" % c,
                               "%s[%d]" % (path, j))
        cols = set(columns)
    return {"columns": list(columns)}, cols


def norm_filter(step, base, cols):
    path = base + ".where"
    where = get_trimmed_str(step, "where", path)
    validate_expr(where, path)
    return {"where": where}, cols


def norm_map(step, base, cols):
    as_ = get_trimmed_str(step, "as", base + ".as")
    expr = get_trimmed_str(step, "expr", base + ".expr")
    validate_expr(expr, base + ".expr")
    if cols is not None:
        cols = set(cols)
        cols.add(as_)
    return {"as": as_, "expr": expr}, cols


def norm_rename(step, base, cols):
    has_pair = "from" in step or "to" in step
    has_mapping = "mapping" in step
    if has_pair and has_mapping:
        raise schema_err("rename accepts either 'from'/'to' or 'mapping', not both",
                         base)
    if has_mapping:
        path = base + ".mapping"
        mapping = step["mapping"]
        if not isinstance(mapping, dict):
            raise schema_err("'mapping' must be an object", path)
        if not mapping:
            raise schema_err("'mapping' must not be empty", path)
        for k, v in mapping.items():
            check_name(k, "mapping key", path)
            check_name(v, "mapping value for '%s'" % k, path)
        mapping = dict(mapping)
        key_paths = {k: path + "." + k for k in mapping}
    elif has_pair:
        src = get_trimmed_str(step, "from", base + ".from")
        dst = get_trimmed_str(step, "to", base + ".to")
        mapping = {src: dst}
        key_paths = {src: base + ".from"}
    else:
        raise schema_err("rename requires 'from'/'to' or 'mapping'", base + ".mapping")
    if cols is not None:
        for k in mapping:
            if k not in cols:
                raise ETLError("MISSING_COLUMN", "column '%s' not found" % k,
                               key_paths[k])
        cols = (set(cols) - set(mapping)) | set(mapping.values())
    return {"mapping": mapping}, cols


def norm_limit(step, base, cols):
    path = base + ".n"
    if "n" not in step:
        raise schema_err("limit requires 'n'", path)
    n = step["n"]
    if isinstance(n, float) and not isinstance(n, bool) and n.is_integer():
        n = int(n)
    if not is_int(n):
        raise schema_err("'n' must be an integer", path)
    if n < 0:
        raise schema_err("'n' must be >= 0", path)
    return {"n": n}, cols


OPS = {
    "select": norm_select,
    "filter": norm_filter,
    "map": norm_map,
    "rename": norm_rename,
    "limit": norm_limit,
}


def normalize_step(step, idx, cols):
    base = "pipeline.steps[%d]" % idx
    if not isinstance(step, dict):
        raise schema_err("step must be an object", base)
    if "op" not in step:
        raise schema_err("step is missing 'op'", base + ".op")
    op = step["op"]
    if not isinstance(op, str):
        raise schema_err("'op' must be a string", base + ".op")
    op = op.strip().lower()
    if not op:
        raise schema_err("'op' must not be empty", base + ".op")
    if op not in OPS:
        raise ETLError("UNKNOWN_OP", "unsupported op '%s'" % op, base + ".op")
    fields, cols = OPS[op](step, base, cols)
    out = {"op": op}
    for k in sorted(fields):
        out[k] = fields[k]
    return out, cols


def process(req):
    if not isinstance(req, dict):
        raise schema_err("request must be a JSON object", "")
    if "pipeline" not in req:
        raise schema_err("missing 'pipeline'", "pipeline")
    pipeline = req["pipeline"]
    if not isinstance(pipeline, dict):
        raise schema_err("'pipeline' must be an object", "pipeline")
    if "steps" not in pipeline:
        raise schema_err("missing 'steps'", "pipeline.steps")
    steps = pipeline["steps"]
    if not isinstance(steps, list):
        raise schema_err("'steps' must be an array", "pipeline.steps")
    if "dataset" not in req:
        raise schema_err("missing 'dataset'", "dataset")
    dataset = req["dataset"]
    if not isinstance(dataset, list):
        raise schema_err("'dataset' must be an array", "dataset")
    for i, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_err("dataset rows must be objects", "dataset[%d]" % i)

    # Column tracking only possible when the dataset provides rows.
    cols = None
    if dataset:
        cols = set()
        for row in dataset:
            cols.update(row.keys())

    normalized = []
    for i, step in enumerate(steps):
        out, cols = normalize_step(step, i, cols)
        normalized.append(out)
    return {"status": "ok", "normalized": {"steps": normalized}}


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False))
    sys.stdout.write("\n")
    sys.stdout.flush()


def main():
    raw = sys.stdin.read()
    try:
        try:
            req = json.loads(raw)
        except ValueError as e:
            raise schema_err("invalid JSON input: %s" % e, "")
        result = process(req)
    except ETLError as e:
        emit({
            "status": "error",
            "error_code": e.code,
            "message": "ETL_ERROR: " + e.message,
            "path": e.path,
        })
        return 1
    emit(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
