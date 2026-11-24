#!/usr/bin/env python3
"""ETL pipeline specification parser: validates and normalizes a pipeline read from STDIN."""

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
# Expression validation
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<number>\d+(?:\.\d*)?(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?)
  | (?P<string>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op>>=|<=|==|!=|>|<|\+|-|\*|/)
  | (?P<lparen>\()
  | (?P<rparen>\))
    """,
    re.VERBOSE,
)

_KEYWORDS = {"and", "or", "not"}


def _tokenize(text):
    tokens = []
    pos = 0
    while pos < len(text):
        m = _TOKEN_RE.match(text, pos)
        if not m:
            raise ValueError(f"unexpected character {text[pos]!r} at position {pos}")
        kind = m.lastgroup
        value = m.group()
        pos = m.end()
        if kind == "ws":
            continue
        if kind == "ident" and value in _KEYWORDS:
            kind = value
        tokens.append((kind, value))
    tokens.append(("eof", ""))
    return tokens


class _Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.i = 0

    def peek(self):
        return self.tokens[self.i]

    def advance(self):
        tok = self.tokens[self.i]
        self.i += 1
        return tok

    def parse(self):
        self.or_expr()
        kind, value = self.peek()
        if kind != "eof":
            raise ValueError(f"unexpected token {value!r}")

    def or_expr(self):
        self.and_expr()
        while self.peek()[0] == "or":
            self.advance()
            self.and_expr()

    def and_expr(self):
        self.not_expr()
        while self.peek()[0] == "and":
            self.advance()
            self.not_expr()

    def not_expr(self):
        if self.peek()[0] == "not":
            self.advance()
            self.not_expr()
        else:
            self.comparison()

    def comparison(self):
        self.additive()
        if self.peek()[0] == "op" and self.peek()[1] in (">", ">=", "<", "<=", "==", "!="):
            self.advance()
            self.additive()
            if self.peek()[0] == "op" and self.peek()[1] in (">", ">=", "<", "<=", "==", "!="):
                raise ValueError("chained comparisons are not supported")

    def additive(self):
        self.multiplicative()
        while self.peek()[0] == "op" and self.peek()[1] in ("+", "-"):
            self.advance()
            self.multiplicative()

    def multiplicative(self):
        self.unary()
        while self.peek()[0] == "op" and self.peek()[1] in ("*", "/"):
            self.advance()
            self.unary()

    def unary(self):
        if self.peek()[0] == "op" and self.peek()[1] == "-":
            self.advance()
            self.unary()
        else:
            self.primary()

    def primary(self):
        kind, value = self.advance()
        if kind in ("number", "string", "ident"):
            return
        if kind == "lparen":
            self.or_expr()
            if self.peek()[0] != "rparen":
                raise ValueError("missing closing parenthesis")
            self.advance()
            return
        if kind == "eof":
            raise ValueError("unexpected end of expression")
        raise ValueError(f"unexpected token {value!r}")


def validate_expr(text, path):
    try:
        _Parser(_tokenize(text)).parse()
    except ValueError as exc:
        raise ETLError("BAD_EXPR", f"invalid expression {text!r}: {exc}", path)


# ---------------------------------------------------------------------------
# Step normalization
# ---------------------------------------------------------------------------


def _require(step, field, path):
    if field not in step:
        raise schema_error(f"missing required field '{field}'", f"{path}.{field}")
    return step[field]


def _trimmed_string(step, field, path):
    value = _require(step, field, path)
    if not isinstance(value, str):
        raise schema_error(f"field '{field}' must be a string", f"{path}.{field}")
    value = value.strip()
    if not value:
        raise schema_error(f"field '{field}' must not be empty", f"{path}.{field}")
    return value


def _expr_field(step, field, path):
    value = _trimmed_string(step, field, path)
    validate_expr(value, f"{path}.{field}")
    return value


def _norm_select(step, path):
    cols = _require(step, "columns", path)
    if not isinstance(cols, list):
        raise schema_error("field 'columns' must be an array of strings", f"{path}.columns")
    for j, col in enumerate(cols):
        if not isinstance(col, str):
            raise schema_error("column names must be strings", f"{path}.columns[{j}]")
        if not col.strip():
            raise schema_error("column names must not be empty", f"{path}.columns[{j}]")
    return {"columns": list(cols)}


def _norm_filter(step, path):
    return {"where": _expr_field(step, "where", path)}


def _norm_map(step, path):
    as_ = _trimmed_string(step, "as", path)
    expr = _expr_field(step, "expr", path)
    return {"as": as_, "expr": expr}


def _norm_rename(step, path):
    if "mapping" in step:
        mapping = step["mapping"]
        if not isinstance(mapping, dict):
            raise schema_error("field 'mapping' must be an object", f"{path}.mapping")
        for k, v in mapping.items():
            if not isinstance(v, str):
                raise schema_error(f"mapping value for {k!r} must be a string", f"{path}.mapping.{k}")
            if not k.strip():
                raise schema_error("mapping keys must not be empty", f"{path}.mapping")
            if not v.strip():
                raise schema_error(f"mapping value for {k!r} must not be empty", f"{path}.mapping.{k}")
        return {"mapping": dict(mapping)}
    if "from" not in step and "to" not in step:
        raise schema_error("rename requires 'mapping' or 'from' and 'to'", f"{path}.mapping")
    src = _trimmed_string(step, "from", path)
    dst = _trimmed_string(step, "to", path)
    return {"mapping": {src: dst}}


def _norm_limit(step, path):
    n = _require(step, "n", path)
    if isinstance(n, bool) or not isinstance(n, int):
        raise schema_error("field 'n' must be an integer", f"{path}.n")
    if n < 0:
        raise schema_error("field 'n' must be >= 0", f"{path}.n")
    return {"n": n}


_OPS = {
    "select": _norm_select,
    "filter": _norm_filter,
    "map": _norm_map,
    "rename": _norm_rename,
    "limit": _norm_limit,
}


def normalize_step(step, path):
    if not isinstance(step, dict):
        raise schema_error("step must be an object", path)
    if "op" not in step:
        raise schema_error("missing required field 'op'", f"{path}.op")
    op = step["op"]
    if not isinstance(op, str):
        raise schema_error("field 'op' must be a string", f"{path}.op")
    op = op.strip().lower()
    if not op:
        raise schema_error("field 'op' must not be empty", f"{path}.op")
    if op not in _OPS:
        raise ETLError("UNKNOWN_OP", f"unsupported op '{op}'", f"{path}.op")
    fields = _OPS[op](step, path)
    out = {"op": op}
    for key in sorted(fields):
        out[key] = fields[key]
    return out


def _initial_columns(dataset):
    """Return the set of known columns, or None when they cannot be inferred (empty dataset)."""
    if not dataset:
        return None
    cols = set()
    for row in dataset:
        cols.update(row.keys())
    return cols


def _track_columns(norm, raw_step, path, columns):
    """Check column references of a normalized step and return the resulting column set."""
    op = norm["op"]
    if op == "select":
        if columns is not None:
            for j, col in enumerate(norm["columns"]):
                if col not in columns:
                    raise ETLError("MISSING_COLUMN", f"unknown column '{col}'", f"{path}.columns[{j}]")
        return set(norm["columns"])
    if op == "rename":
        mapping = norm["mapping"]
        if columns is None:
            return None
        use_mapping = "mapping" in raw_step
        for src in mapping:
            if src not in columns:
                err_path = f"{path}.mapping.{src}" if use_mapping else f"{path}.from"
                raise ETLError("MISSING_COLUMN", f"unknown column '{src}'", err_path)
        return {mapping.get(c, c) for c in columns}
    if op == "map":
        if columns is None:
            return None
        return columns | {norm["as"]}
    return columns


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
    for i, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_error("dataset rows must be objects", f"dataset[{i}]")
    columns = _initial_columns(dataset)
    normalized = []
    for i, step in enumerate(steps):
        path = f"pipeline.steps[{i}]"
        norm = normalize_step(step, path)
        normalized.append(norm)
        columns = _track_columns(norm, step, path, columns)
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
        out = {"status": "error", "error_code": err.code, "message": msg, "path": err.path}
        sys.stdout.write(json.dumps(out) + "\n")
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
