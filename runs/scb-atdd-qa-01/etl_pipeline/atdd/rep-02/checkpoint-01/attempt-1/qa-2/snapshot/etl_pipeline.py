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


def schema_error(message, path):
    return ETLError("SCHEMA_VALIDATION_FAILED", message, path)


# ---------------------------------------------------------------------------
# Expression validation
# ---------------------------------------------------------------------------

KEYWORDS = {"and", "or", "not"}
LITERAL_WORDS = {"true", "false", "null", "none"}
TWO_CHAR_OPS = {">=", "<=", "==", "!="}
ONE_CHAR_OPS = {"+", "-", "*", "/", ">", "<", "(", ")"}
COMPARISON_OPS = {">", ">=", "<", "<=", "==", "!="}


class ExprSyntaxError(Exception):
    pass


def tokenize(text):
    tokens = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
            continue
        if c.isdigit() or (c == "." and i + 1 < n and text[i + 1].isdigit()):
            j = i
            seen_dot = False
            while j < n and (text[j].isdigit() or (text[j] == "." and not seen_dot)):
                if text[j] == ".":
                    seen_dot = True
                j += 1
            if j < n and (text[j].isalpha() or text[j] == "_"):
                raise ExprSyntaxError("invalid number literal at position %d" % i)
            tokens.append(("num", text[i:j]))
            i = j
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (text[j].isalnum() or text[j] == "_"):
                j += 1
            word = text[i:j]
            low = word.lower()
            if low in KEYWORDS:
                tokens.append(("kw", low))
            elif low in LITERAL_WORDS:
                tokens.append(("lit", word))
            else:
                tokens.append(("ident", word))
            i = j
            continue
        if c in ("'", '"'):
            j = i + 1
            while j < n and text[j] != c:
                if text[j] == "\\":
                    j += 1
                j += 1
            if j >= n:
                raise ExprSyntaxError("unterminated string literal")
            tokens.append(("str", text[i:j + 1]))
            i = j + 1
            continue
        two = text[i:i + 2]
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
    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0

    def peek(self):
        if self.pos < len(self.tokens):
            return self.tokens[self.pos]
        return None

    def accept(self, kind, value=None):
        tok = self.peek()
        if tok is not None and tok[0] == kind and (value is None or tok[1] == value):
            self.pos += 1
            return tok
        return None

    def parse(self):
        if not self.tokens:
            raise ExprSyntaxError("empty expression")
        self.parse_or()
        if self.peek() is not None:
            raise ExprSyntaxError("unexpected token %r" % self.peek()[1])

    def parse_or(self):
        self.parse_and()
        while self.accept("kw", "or"):
            self.parse_and()

    def parse_and(self):
        self.parse_not()
        while self.accept("kw", "and"):
            self.parse_not()

    def parse_not(self):
        if self.accept("kw", "not"):
            self.parse_not()
            return
        self.parse_comparison()

    def parse_comparison(self):
        self.parse_additive()
        while True:
            tok = self.peek()
            if tok is not None and tok[0] == "op" and tok[1] in COMPARISON_OPS:
                self.pos += 1
                self.parse_additive()
            else:
                break

    def parse_additive(self):
        self.parse_multiplicative()
        while True:
            if self.accept("op", "+") or self.accept("op", "-"):
                self.parse_multiplicative()
            else:
                break

    def parse_multiplicative(self):
        self.parse_unary()
        while True:
            if self.accept("op", "*") or self.accept("op", "/"):
                self.parse_unary()
            else:
                break

    def parse_unary(self):
        if self.accept("op", "-"):
            self.parse_unary()
            return
        self.parse_primary()

    def parse_primary(self):
        tok = self.peek()
        if tok is None:
            raise ExprSyntaxError("unexpected end of expression")
        if tok[0] in ("num", "ident", "str", "lit"):
            self.pos += 1
            return
        if tok == ("op", "("):
            self.pos += 1
            self.parse_or()
            if not self.accept("op", ")"):
                raise ExprSyntaxError("missing closing parenthesis")
            return
        raise ExprSyntaxError("unexpected token %r" % tok[1])


def validate_expression(text):
    Parser(tokenize(text)).parse()


# ---------------------------------------------------------------------------
# Step normalization
# ---------------------------------------------------------------------------

def require_nonblank_string(step, field, base):
    path = "%s.%s" % (base, field)
    if field not in step:
        raise schema_error("missing required field '%s'" % field, path)
    value = step[field]
    if not isinstance(value, str):
        raise schema_error("field '%s' must be a string" % field, path)
    trimmed = value.strip()
    if not trimmed:
        raise schema_error("field '%s' must not be empty" % field, path)
    return trimmed


def require_expression(step, field, base):
    expr = require_nonblank_string(step, field, base)
    try:
        validate_expression(expr)
    except ExprSyntaxError as exc:
        raise ETLError("BAD_EXPR", "invalid expression in '%s': %s" % (field, exc),
                       "%s.%s" % (base, field))
    return expr


def norm_select(step, base):
    path = base + ".columns"
    if "columns" not in step:
        raise schema_error("missing required field 'columns'", path)
    cols = step["columns"]
    if not isinstance(cols, list):
        raise schema_error("field 'columns' must be an array of strings", path)
    for j, col in enumerate(cols):
        if not isinstance(col, str):
            raise schema_error("column names must be strings", "%s[%d]" % (path, j))
        if not col.strip():
            raise schema_error("column names must not be empty", "%s[%d]" % (path, j))
    return {"columns": list(cols)}


def norm_filter(step, base):
    return {"where": require_expression(step, "where", base)}


def norm_map(step, base):
    as_ = require_nonblank_string(step, "as", base)
    expr = require_expression(step, "expr", base)
    return {"as": as_, "expr": expr}


def norm_rename(step, base):
    if "mapping" in step:
        path = base + ".mapping"
        mapping = step["mapping"]
        if not isinstance(mapping, dict):
            raise schema_error("field 'mapping' must be an object", path)
        for k, v in mapping.items():
            if not k.strip():
                raise schema_error("mapping keys must not be empty", path)
            if not isinstance(v, str):
                raise schema_error("mapping values must be strings", "%s.%s" % (path, k))
            if not v.strip():
                raise schema_error("mapping values must not be empty", "%s.%s" % (path, k))
        return {"mapping": dict(mapping)}
    if "from" in step or "to" in step:
        src = require_nonblank_string(step, "from", base)
        dst = require_nonblank_string(step, "to", base)
        return {"mapping": {src: dst}}
    raise schema_error("rename requires 'mapping' or 'from'/'to'", base + ".mapping")


def norm_limit(step, base):
    path = base + ".n"
    if "n" not in step:
        raise schema_error("missing required field 'n'", path)
    n = step["n"]
    if isinstance(n, bool) or not isinstance(n, int):
        raise schema_error("field 'n' must be an integer", path)
    if n < 0:
        raise schema_error("field 'n' must be >= 0", path)
    return {"n": n}


OPS = {
    "select": norm_select,
    "filter": norm_filter,
    "map": norm_map,
    "rename": norm_rename,
    "limit": norm_limit,
}


def normalize_step(step, index):
    base = "pipeline.steps[%d]" % index
    if not isinstance(step, dict):
        raise schema_error("step must be an object", base)
    if "op" not in step:
        raise schema_error("missing required field 'op'", base + ".op")
    op = step["op"]
    if not isinstance(op, str):
        raise schema_error("field 'op' must be a string", base + ".op")
    op = op.strip().lower()
    if not op:
        raise schema_error("field 'op' must not be empty", base + ".op")
    handler = OPS.get(op)
    if handler is None:
        raise ETLError("UNKNOWN_OP", "unsupported op '%s'" % op, base + ".op")
    fields = handler(step, base)
    out = {"op": op}
    for key in sorted(fields):
        out[key] = fields[key]
    return out


def track_columns(norm, step, index, known):
    """Update the known column set after a normalized step.

    Raises MISSING_COLUMN when a rename references a column that is known
    not to exist. `known` is None when the column set is not determined.
    """
    base = "pipeline.steps[%d]" % index
    op = norm["op"]
    if op == "select":
        return set(norm["columns"])
    if known is None:
        return None
    if op == "map":
        return known | {norm["as"]}
    if op == "rename":
        mapping = norm["mapping"]
        uses_from = "mapping" not in step
        for src in mapping:
            if src not in known:
                if uses_from:
                    path = base + ".from"
                else:
                    path = "%s.mapping.%s" % (base, src)
                raise ETLError("MISSING_COLUMN",
                               "rename source column '%s' does not exist" % src,
                               path)
        result = known - set(mapping)
        result.update(mapping.values())
        return result
    return known


def process(request):
    if not isinstance(request, dict):
        raise schema_error("request must be a JSON object", "")
    if "pipeline" not in request:
        raise schema_error("missing required field 'pipeline'", "pipeline")
    pipeline = request["pipeline"]
    if not isinstance(pipeline, dict):
        raise schema_error("'pipeline' must be an object", "pipeline")
    if "steps" not in pipeline:
        raise schema_error("missing required field 'steps'", "pipeline.steps")
    steps = pipeline["steps"]
    if not isinstance(steps, list):
        raise schema_error("'steps' must be an array", "pipeline.steps")

    if "dataset" not in request:
        raise schema_error("missing required field 'dataset'", "dataset")
    dataset = request["dataset"]
    if not isinstance(dataset, list):
        raise schema_error("'dataset' must be an array", "dataset")
    for j, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_error("dataset rows must be objects", "dataset[%d]" % j)

    # Track the set of available columns when it is known: from the dataset
    # rows (if any), or once a `select` step has fixed the column set.
    known = None
    if dataset:
        known = set()
        for row in dataset:
            known.update(row.keys())

    normalized = []
    for i, step in enumerate(steps):
        norm = normalize_step(step, i)
        known = track_columns(norm, step, i, known)
        normalized.append(norm)
    return {"status": "ok", "normalized": {"steps": normalized}}


def main():
    raw = sys.stdin.read()
    try:
        try:
            request = json.loads(raw)
        except ValueError as exc:
            raise schema_error("invalid JSON input: %s" % exc, "")
        result = process(request)
    except ETLError as err:
        out = {
            "status": "error",
            "error_code": err.code,
            "message": "ETL_ERROR: " + err.message,
            "path": err.path,
        }
        sys.stdout.write(json.dumps(out) + "\n")
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
