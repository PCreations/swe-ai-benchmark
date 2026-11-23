#!/usr/bin/env python3
"""ETL pipeline CLI: reads a pipeline request from STDIN, validates and
normalizes it, and writes a JSON response to STDOUT."""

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


# --------------------------------------------------------------- expressions

_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<num>\d+(?:\.\d*)?(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?)
  | (?P<str>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op>>=|<=|==|!=|>|<|\+|-|\*|/)
  | (?P<lparen>\()
  | (?P<rparen>\))
    """,
    re.VERBOSE,
)

_KEYWORDS = {"and", "or", "not"}
_CMP_OPS = {">", ">=", "<", "<=", "==", "!="}


def tokenize(text):
    tokens = []
    pos = 0
    while pos < len(text):
        m = _TOKEN_RE.match(text, pos)
        if not m:
            raise ValueError(f"unexpected character {text[pos]!r} at position {pos}")
        pos = m.end()
        kind = m.lastgroup
        value = m.group(kind)
        if kind == "ws":
            continue
        if kind == "ident" and value in _KEYWORDS:
            kind = "kw"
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
            raise ValueError("empty expression")
        self.or_expr()
        if self.i != len(self.tokens):
            raise ValueError(f"unexpected token {self.peek()[1]!r}")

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
        if kind == "op" and value in _CMP_OPS:
            self.take()
            self.additive()

    def additive(self):
        self.multiplicative()
        while self.peek() in (("op", "+"), ("op", "-")):
            self.take()
            self.multiplicative()

    def multiplicative(self):
        self.unary()
        while self.peek() in (("op", "*"), ("op", "/")):
            self.take()
            self.unary()

    def unary(self):
        if self.peek() == ("op", "-"):
            self.take()
            self.unary()
        else:
            self.primary()

    def primary(self):
        kind, value = self.take()
        if kind in ("num", "str", "ident"):
            return
        if kind == "lparen":
            self.or_expr()
            if self.take()[0] != "rparen":
                raise ValueError("missing closing parenthesis")
            return
        if kind is None:
            raise ValueError("unexpected end of expression")
        raise ValueError(f"unexpected token {value!r}")


def validate_expr(text, path):
    try:
        _Parser(tokenize(text)).parse()
    except ValueError as exc:
        raise ETLError("BAD_EXPR", f"ETL_ERROR: invalid expression: {exc}", path)


# --------------------------------------------------------------- steps


def _require(step, key, base):
    if key not in step:
        raise schema_error(f"ETL_ERROR: missing required field '{key}'", f"{base}.{key}")
    return step[key]


def _trimmed_string(step, key, base):
    value = _require(step, key, base)
    path = f"{base}.{key}"
    if not isinstance(value, str):
        raise schema_error(f"ETL_ERROR: field '{key}' must be a string", path)
    value = value.strip()
    if not value:
        raise schema_error(f"ETL_ERROR: field '{key}' must not be empty", path)
    return value


def _norm_select(step, base):
    columns = _require(step, "columns", base)
    path = f"{base}.columns"
    if not isinstance(columns, list):
        raise schema_error("ETL_ERROR: 'columns' must be an array of strings", path)
    for j, col in enumerate(columns):
        if not isinstance(col, str):
            raise schema_error("ETL_ERROR: column names must be strings", f"{path}[{j}]")
        if not col.strip():
            raise schema_error("ETL_ERROR: column names must not be empty", f"{path}[{j}]")
    return {"columns": list(columns)}


def _norm_filter(step, base):
    where = _trimmed_string(step, "where", base)
    validate_expr(where, f"{base}.where")
    return {"where": where}


def _norm_map(step, base):
    as_ = _trimmed_string(step, "as", base)
    expr = _trimmed_string(step, "expr", base)
    validate_expr(expr, f"{base}.expr")
    return {"as": as_, "expr": expr}


def _norm_rename(step, base):
    if "mapping" in step:
        mapping = step["mapping"]
        path = f"{base}.mapping"
        if not isinstance(mapping, dict):
            raise schema_error("ETL_ERROR: 'mapping' must be an object", path)
        for k, v in mapping.items():
            if not isinstance(v, str):
                raise schema_error("ETL_ERROR: mapping values must be strings", f"{path}.{k}")
            if not k.strip() or not v.strip():
                raise schema_error("ETL_ERROR: mapping keys/values must not be empty", f"{path}.{k}")
        return {"mapping": dict(mapping)}
    if "from" not in step and "to" not in step:
        raise schema_error(
            "ETL_ERROR: rename requires 'mapping' or 'from'/'to'", base
        )
    src = _trimmed_string(step, "from", base)
    dst = _trimmed_string(step, "to", base)
    return {"mapping": {src: dst}}


def _norm_limit(step, base):
    n = _require(step, "n", base)
    path = f"{base}.n"
    if isinstance(n, bool) or not isinstance(n, int):
        raise schema_error("ETL_ERROR: 'n' must be an integer", path)
    if n < 0:
        raise schema_error("ETL_ERROR: 'n' must be >= 0", path)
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
        raise schema_error("ETL_ERROR: step must be an object", base)
    if "op" not in step:
        raise schema_error("ETL_ERROR: missing required field 'op'", f"{base}.op")
    op = step["op"]
    if not isinstance(op, str):
        raise schema_error("ETL_ERROR: 'op' must be a string", f"{base}.op")
    op = op.strip().lower()
    if not op:
        raise schema_error("ETL_ERROR: 'op' must not be empty", f"{base}.op")
    handler = _OPS.get(op)
    if handler is None:
        raise ETLError("UNKNOWN_OP", f"ETL_ERROR: unsupported op '{op}'", f"{base}.op")
    fields = handler(step, base)
    result = {"op": op}
    for key in sorted(fields):
        result[key] = fields[key]
    return result


def apply_schema(step, columns, base):
    """Track the known column list through the pipeline (None = unknown)."""
    op = step["op"]
    if op == "select":
        return list(step["columns"])
    if op == "map":
        if columns is None:
            return None
        return columns + ([step["as"]] if step["as"] not in columns else [])
    if op == "rename":
        mapping = step["mapping"]
        if columns is None:
            return None
        for src in mapping:
            if src not in columns:
                raise ETLError(
                    "MISSING_COLUMN",
                    f"ETL_ERROR: cannot rename missing column '{src}'",
                    f"{base}.mapping.{src}",
                )
        result = []
        for col in columns:
            new = mapping.get(col, col)
            if new not in result:
                result.append(new)
        return result
    return columns


def process(request):
    if not isinstance(request, dict):
        raise schema_error("ETL_ERROR: request must be a JSON object", "")
    if "pipeline" not in request:
        raise schema_error("ETL_ERROR: missing required field 'pipeline'", "pipeline")
    pipeline = request["pipeline"]
    if not isinstance(pipeline, dict):
        raise schema_error("ETL_ERROR: 'pipeline' must be an object", "pipeline")
    if "steps" not in pipeline:
        raise schema_error("ETL_ERROR: missing required field 'steps'", "pipeline.steps")
    steps = pipeline["steps"]
    if not isinstance(steps, list):
        raise schema_error("ETL_ERROR: 'steps' must be an array", "pipeline.steps")
    if "dataset" not in request:
        raise schema_error("ETL_ERROR: missing required field 'dataset'", "dataset")
    dataset = request["dataset"]
    if not isinstance(dataset, list):
        raise schema_error("ETL_ERROR: 'dataset' must be an array", "dataset")
    for j, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_error("ETL_ERROR: dataset rows must be objects", f"dataset[{j}]")
    columns = None
    if dataset:
        columns = []
        for row in dataset:
            for key in row:
                if key not in columns:
                    columns.append(key)
    normalized = []
    for i, step in enumerate(steps):
        norm = normalize_step(step, i)
        columns = apply_schema(norm, columns, f"pipeline.steps[{i}]")
        normalized.append(norm)
    return {"status": "ok", "normalized": {"steps": normalized}}


def main():
    try:
        raw = sys.stdin.read()
        try:
            request = json.loads(raw)
        except (json.JSONDecodeError, ValueError) as exc:
            raise schema_error(f"ETL_ERROR: invalid JSON input: {exc}", "")
        response = process(request)
    except ETLError as err:
        out = {
            "status": "error",
            "error_code": err.code,
            "message": err.message,
            "path": err.path,
        }
        sys.stdout.write(json.dumps(out) + "\n")
        return 1
    sys.stdout.write(json.dumps(response) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
