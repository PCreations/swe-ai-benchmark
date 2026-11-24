#!/usr/bin/env python3
"""ETL pipeline specification parser: validates and normalizes a pipeline read from STDIN."""
import json
import re
import sys

SUPPORTED_OPS = ("select", "filter", "map", "rename", "limit")


class ETLError(Exception):
    def __init__(self, code, message, path):
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path


def schema_error(message, path):
    return ETLError("SCHEMA_VALIDATION_FAILED", message, path)


# ---------------------------------------------------------------- expressions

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
_COMPARISON = {">", ">=", "<", "<=", "==", "!="}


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

    def accept(self, kind, values=None):
        k, v = self.peek()
        if k == kind and (values is None or v in values):
            self.i += 1
            return v
        return None

    def parse(self):
        if not self.tokens:
            raise _ExprSyntaxError("empty expression")
        self.or_expr()
        if self.i != len(self.tokens):
            raise _ExprSyntaxError(f"unexpected token {self.peek()[1]!r}")

    def or_expr(self):
        self.and_expr()
        while self.accept("kw", {"or"}):
            self.and_expr()

    def and_expr(self):
        self.not_expr()
        while self.accept("kw", {"and"}):
            self.not_expr()

    def not_expr(self):
        if self.accept("kw", {"not"}):
            self.not_expr()
        else:
            self.comparison()

    def comparison(self):
        self.additive()
        while self.accept("op", _COMPARISON):
            self.additive()

    def additive(self):
        self.multiplicative()
        while self.accept("op", {"+", "-"}):
            self.multiplicative()

    def multiplicative(self):
        self.unary()
        while self.accept("op", {"*", "/"}):
            self.unary()

    def unary(self):
        if self.accept("op", {"-", "+"}):
            self.unary()
        else:
            self.primary()

    def primary(self):
        k, v = self.peek()
        if k in ("num", "str", "ident"):
            self.i += 1
            return
        if k == "lparen":
            self.i += 1
            self.or_expr()
            if not self.accept("rparen"):
                raise _ExprSyntaxError("missing closing parenthesis")
            return
        if k is None:
            raise _ExprSyntaxError("unexpected end of expression")
        raise _ExprSyntaxError(f"unexpected token {v!r}")


def validate_expression(text, path):
    try:
        _Parser(_tokenize(text)).parse()
    except _ExprSyntaxError as exc:
        raise ETLError("BAD_EXPR", f"invalid expression {text!r}: {exc}", path)


# ---------------------------------------------------------------- steps

def _require(step, field, path):
    if field not in step:
        raise schema_error(f"missing required field '{field}'", f"{path}.{field}")
    return step[field]


def _trimmed_string(step, field, path):
    value = _require(step, field, path)
    fpath = f"{path}.{field}"
    if not isinstance(value, str):
        raise schema_error(f"field '{field}' must be a string", fpath)
    value = value.strip()
    if not value:
        raise schema_error(f"field '{field}' must not be empty", fpath)
    return value


def _norm_select(step, path):
    cols = _require(step, "columns", path)
    cpath = f"{path}.columns"
    if not isinstance(cols, list):
        raise schema_error("field 'columns' must be an array of strings", cpath)
    for j, c in enumerate(cols):
        if not isinstance(c, str):
            raise schema_error("column names must be strings", f"{cpath}[{j}]")
        if not c.strip():
            raise schema_error("column names must not be empty", f"{cpath}[{j}]")
    return {"columns": list(cols)}


def _norm_filter(step, path):
    where = _trimmed_string(step, "where", path)
    validate_expression(where, f"{path}.where")
    return {"where": where}


def _norm_map(step, path):
    as_ = _trimmed_string(step, "as", path)
    expr = _trimmed_string(step, "expr", path)
    validate_expression(expr, f"{path}.expr")
    return {"as": as_, "expr": expr}


def _norm_rename(step, path):
    if "mapping" in step:
        mapping = step["mapping"]
        mpath = f"{path}.mapping"
        if not isinstance(mapping, dict):
            raise schema_error("field 'mapping' must be an object", mpath)
        for k, v in mapping.items():
            if not isinstance(v, str):
                raise schema_error("mapping values must be strings", f"{mpath}.{k}")
        return {"mapping": dict(mapping)}
    if "from" not in step and "to" not in step:
        raise schema_error("rename requires 'mapping' or 'from'/'to'", f"{path}.mapping")
    src = _trimmed_string(step, "from", path)
    dst = _trimmed_string(step, "to", path)
    return {"mapping": {src: dst}}


def _norm_limit(step, path):
    n = _require(step, "n", path)
    if isinstance(n, bool) or not isinstance(n, int) or n < 0:
        raise schema_error("field 'n' must be an integer >= 0", f"{path}.n")
    return {"n": n}


_NORMALIZERS = {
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
    if op not in _NORMALIZERS:
        raise ETLError("UNKNOWN_OP", f"unsupported op '{op}'", f"{path}.op")
    fields = _NORMALIZERS[op](step, path)
    out = {"op": op}
    for key in sorted(fields):
        out[key] = fields[key]
    return out


def _track_columns(step, columns, path):
    """Check column references against known columns and return the
    column set after the step (None means unknown / unchecked)."""
    if columns is None:
        return None
    op = step["op"]
    if op == "rename":
        mapping = step["mapping"]
        for src in mapping:
            if src not in columns:
                raise ETLError("MISSING_COLUMN",
                               f"rename source column '{src}' not found in dataset",
                               f"{path}.mapping.{src}")
        out = set(columns)
        for src in mapping:
            out.discard(src)
        out.update(mapping.values())
        return out
    if op == "select":
        return set(step["columns"])
    if op == "map":
        return columns | {step["as"]}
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
    # Columns known from the dataset (union of row keys). With an empty
    # dataset there is nothing to check columns against.
    columns = None
    if dataset:
        columns = set()
        for row in dataset:
            columns.update(row.keys())
    normalized = []
    for i, s in enumerate(steps):
        path = f"pipeline.steps[{i}]"
        step = normalize_step(s, path)
        columns = _track_columns(step, columns, path)
        normalized.append(step)
    return {"status": "ok", "normalized": {"steps": normalized}}


def main():
    try:
        raw = sys.stdin.read()
        try:
            request = json.loads(raw)
        except ValueError as exc:
            raise schema_error(f"invalid JSON input: {exc}", "")
        result = process(request)
    except ETLError as err:
        out = {
            "status": "error",
            "error_code": err.code,
            "message": f"ETL_ERROR: {err.message}",
            "path": err.path,
        }
        sys.stdout.write(json.dumps(out) + "\n")
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
