#!/usr/bin/env python3
"""ETL pipeline specification parser / normalizer.

Reads a JSON request from STDIN, validates and normalizes the pipeline,
and writes a JSON response to STDOUT. Exit code 0 on success, 1 on error.
"""
import json
import re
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
# Expression validation (tokenizer + recursive-descent parser)
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<number>(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?)
  | (?P<string>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op>>=|<=|==|!=|>|<|\+|-|\*|/)
  | (?P<lparen>\()
  | (?P<rparen>\))
    """,
    re.VERBOSE,
)

_KEYWORDS = {"and", "or", "not"}
_LITERAL_WORDS = {"true", "false", "null"}


class _ExprSyntaxError(Exception):
    pass


def _tokenize(text):
    tokens = []
    pos = 0
    while pos < len(text):
        m = _TOKEN_RE.match(text, pos)
        if not m:
            raise _ExprSyntaxError(f"unexpected character {text[pos]!r} at position {pos}")
        kind = m.lastgroup
        value = m.group()
        pos = m.end()
        if kind == "ws":
            continue
        if kind == "ident":
            low = value.lower()
            if low in _KEYWORDS:
                kind, value = "kw", low
        tokens.append((kind, value))
    return tokens


class _Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.i = 0

    def peek(self):
        return self.tokens[self.i] if self.i < len(self.tokens) else (None, None)

    def take(self):
        tok = self.peek()
        self.i += 1
        return tok

    def parse(self):
        if not self.tokens:
            raise _ExprSyntaxError("empty expression")
        self.or_expr()
        if self.i < len(self.tokens):
            raise _ExprSyntaxError(f"unexpected token {self.peek()[1]!r}")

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
        kind, value = self.peek()
        if kind == "op" and value in (">", ">=", "<", "<=", "==", "!="):
            self.take()
            self.additive()
            kind, value = self.peek()
            if kind == "op" and value in (">", ">=", "<", "<=", "==", "!="):
                raise _ExprSyntaxError("chained comparisons are not supported")

    def additive(self):
        self.multiplicative()
        while self.peek()[0] == "op" and self.peek()[1] in ("+", "-"):
            self.take()
            self.multiplicative()

    def multiplicative(self):
        self.unary()
        while self.peek()[0] == "op" and self.peek()[1] in ("*", "/"):
            self.take()
            self.unary()

    def unary(self):
        kind, value = self.peek()
        if kind == "op" and value == "-":
            self.take()
            nk, nv = self.peek()
            if nk == "op":
                raise _ExprSyntaxError(f"unexpected operator {nv!r}")
            self.unary()
        else:
            self.primary()

    def primary(self):
        kind, value = self.take()
        if kind in ("number", "string", "ident"):
            return
        if kind == "lparen":
            self.or_expr()
            k, v = self.take()
            if k != "rparen":
                raise _ExprSyntaxError("missing closing parenthesis")
            return
        if kind is None:
            raise _ExprSyntaxError("unexpected end of expression")
        raise _ExprSyntaxError(f"unexpected token {value!r}")


def validate_expression(text, path):
    try:
        _Parser(_tokenize(text)).parse()
    except _ExprSyntaxError as exc:
        raise ETLError("BAD_EXPR", f"invalid expression {text!r}: {exc}", path)


# ---------------------------------------------------------------------------
# Step normalization
# ---------------------------------------------------------------------------

def _require_trimmed_string(step, field, base):
    path = f"{base}.{field}"
    if field not in step:
        raise schema_error(f"missing required field '{field}'", path)
    value = step[field]
    if not isinstance(value, str):
        raise schema_error(f"field '{field}' must be a string", path)
    value = value.strip()
    if not value:
        raise schema_error(f"field '{field}' must not be empty", path)
    return value


def _check_exact_string(value, path, what):
    if not isinstance(value, str):
        raise schema_error(f"{what} must be a string", path)
    if not value.strip():
        raise schema_error(f"{what} must not be empty", path)


def _norm_select(step, base):
    path = f"{base}.columns"
    if "columns" not in step:
        raise schema_error("missing required field 'columns'", path)
    columns = step["columns"]
    if not isinstance(columns, list):
        raise schema_error("field 'columns' must be an array of strings", path)
    for j, col in enumerate(columns):
        _check_exact_string(col, f"{path}[{j}]", "column name")
    return {"columns": list(columns)}


def _norm_filter(step, base):
    where = _require_trimmed_string(step, "where", base)
    validate_expression(where, f"{base}.where")
    return {"where": where}


def _norm_map(step, base):
    as_ = _require_trimmed_string(step, "as", base)
    expr = _require_trimmed_string(step, "expr", base)
    validate_expression(expr, f"{base}.expr")
    return {"as": as_, "expr": expr}


def _norm_rename(step, base):
    if "mapping" in step:
        path = f"{base}.mapping"
        mapping = step["mapping"]
        if not isinstance(mapping, dict):
            raise schema_error("field 'mapping' must be an object", path)
        for key, val in mapping.items():
            _check_exact_string(key, path, "mapping key")
            _check_exact_string(val, f"{path}.{key}", "mapping value")
        return {"mapping": dict(mapping)}
    if "from" in step or "to" in step:
        src = _require_trimmed_string(step, "from", base)
        dst = _require_trimmed_string(step, "to", base)
        return {"mapping": {src: dst}}
    raise schema_error("rename requires 'mapping' or 'from' and 'to'", f"{base}.mapping")


def _norm_limit(step, base):
    path = f"{base}.n"
    if "n" not in step:
        raise schema_error("missing required field 'n'", path)
    n = step["n"]
    if isinstance(n, bool) or not isinstance(n, int):
        raise schema_error("field 'n' must be an integer", path)
    if n < 0:
        raise schema_error("field 'n' must be >= 0", path)
    return {"n": n}


_OPS = {
    "select": _norm_select,
    "filter": _norm_filter,
    "map": _norm_map,
    "rename": _norm_rename,
    "limit": _norm_limit,
}


def normalize_step(step, index):
    base = f"pipeline.steps[{index}]"
    if not isinstance(step, dict):
        raise schema_error("step must be an object", base)
    if "op" not in step:
        raise schema_error("missing required field 'op'", f"{base}.op")
    op = step["op"]
    if not isinstance(op, str):
        raise schema_error("field 'op' must be a string", f"{base}.op")
    op = op.strip().lower()
    if not op:
        raise schema_error("field 'op' must not be empty", f"{base}.op")
    handler = _OPS.get(op)
    if handler is None:
        raise ETLError("UNKNOWN_OP", f"unsupported op '{op}'", f"{base}.op")
    fields = handler(step, base)
    out = {"op": op}
    for key in sorted(fields):
        out[key] = fields[key]
    return out


def _apply_columns(norm, columns, base):
    """Check column references of a normalized step against the available
    columns and return the set of columns available after the step."""
    op = norm["op"]
    if op == "rename":
        mapping = norm["mapping"]
        for src in mapping:
            if src not in columns:
                raise ETLError(
                    "MISSING_COLUMN",
                    f"rename source column '{src}' not found in dataset",
                    f"{base}.mapping.{src}",
                )
        result = {c for c in columns if c not in mapping}
        result.update(mapping.values())
        return result
    if op == "select":
        return {c for c in norm["columns"] if c in columns}
    if op == "map":
        return columns | {norm["as"]}
    return columns


def process(request):
    if not isinstance(request, dict):
        raise schema_error("request must be a JSON object", "")
    if "pipeline" not in request:
        raise schema_error("missing required field 'pipeline'", "pipeline")
    pipeline = request["pipeline"]
    if not isinstance(pipeline, dict):
        raise schema_error("field 'pipeline' must be an object", "pipeline")
    if "steps" not in pipeline:
        raise schema_error("missing required field 'steps'", "pipeline.steps")
    steps = pipeline["steps"]
    if not isinstance(steps, list):
        raise schema_error("field 'steps' must be an array", "pipeline.steps")

    if "dataset" not in request:
        raise schema_error("missing required field 'dataset'", "dataset")
    dataset = request["dataset"]
    if not isinstance(dataset, list):
        raise schema_error("field 'dataset' must be an array", "dataset")
    for i, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_error("dataset rows must be objects", f"dataset[{i}]")

    # Track the set of columns available at each step (only when the dataset
    # is non-empty; with an empty dataset there is nothing to check against).
    columns = None
    if dataset:
        columns = set()
        for row in dataset:
            columns.update(row.keys())

    normalized = []
    for i, step in enumerate(steps):
        norm = normalize_step(step, i)
        normalized.append(norm)
        if columns is not None:
            columns = _apply_columns(norm, columns, f"pipeline.steps[{i}]")
    return {"status": "ok", "normalized": {"steps": normalized}}


def main():
    raw = sys.stdin.read()
    try:
        try:
            request = json.loads(raw)
        except ValueError as exc:
            raise schema_error(f"invalid JSON input: {exc}", "")
        result = process(request)
    except ETLError as err:
        msg = err.message
        if not msg.startswith("ETL_ERROR:"):
            msg = f"ETL_ERROR: {msg}"
        out = {
            "status": "error",
            "error_code": err.code,
            "message": msg,
            "path": err.path,
        }
        sys.stdout.write(json.dumps(out) + "\n")
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
