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
# Expression validation
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<number>(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?)
  | (?P<string>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op>>=|<=|==|!=|[+\-*/<>])
  | (?P<lparen>\()
  | (?P<rparen>\))
    """,
    re.VERBOSE,
)

_KEYWORDS = {"and", "or", "not"}
_COMPARISONS = {">", ">=", "<", "<=", "==", "!="}


class _BadExpr(Exception):
    pass


def _tokenize(text):
    tokens = []
    pos = 0
    while pos < len(text):
        m = _TOKEN_RE.match(text, pos)
        if not m:
            raise _BadExpr(f"unexpected character {text[pos]!r} at position {pos}")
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
            raise _BadExpr("empty expression")
        self.parse_or()
        if self.i != len(self.tokens):
            raise _BadExpr(f"unexpected token {self.peek()[1]!r}")

    def parse_or(self):
        self.parse_and()
        while self.accept("kw", {"or"}):
            self.parse_and()

    def parse_and(self):
        self.parse_not()
        while self.accept("kw", {"and"}):
            self.parse_not()

    def parse_not(self):
        if self.accept("kw", {"not"}):
            self.parse_not()
        else:
            self.parse_comparison()

    def parse_comparison(self):
        self.parse_additive()
        while self.accept("op", _COMPARISONS):
            self.parse_additive()

    def parse_additive(self):
        self.parse_term()
        while self.accept("op", {"+", "-"}):
            self.parse_term()

    def parse_term(self):
        self.parse_unary()
        while self.accept("op", {"*", "/"}):
            self.parse_unary()

    def parse_unary(self):
        if self.accept("op", {"-", "+"}):
            self.parse_primary()
        else:
            self.parse_primary()

    def parse_primary(self):
        kind, value = self.peek()
        if kind in ("number", "string", "ident"):
            self.i += 1
            return
        if kind == "lparen":
            self.i += 1
            self.parse_or()
            if not self.accept("rparen"):
                raise _BadExpr("unbalanced parentheses")
            return
        if kind is None:
            raise _BadExpr("unexpected end of expression")
        raise _BadExpr(f"unexpected token {value!r}")


def validate_expr(text, path):
    try:
        _Parser(_tokenize(text)).parse()
    except _BadExpr as exc:
        raise ETLError("BAD_EXPR", f"ETL_ERROR: invalid expression: {exc}", path)


# ---------------------------------------------------------------------------
# Step normalization
# ---------------------------------------------------------------------------

def _require(step, key, path):
    if key not in step:
        raise schema_error(f"ETL_ERROR: missing required field '{key}'", f"{path}.{key}")
    return step[key]


def _trimmed_string(step, key, path):
    value = _require(step, key, path)
    if not isinstance(value, str):
        raise schema_error(f"ETL_ERROR: field '{key}' must be a string", f"{path}.{key}")
    value = value.strip()
    if not value:
        raise schema_error(f"ETL_ERROR: field '{key}' must not be empty", f"{path}.{key}")
    return value


def _norm_select(step, path):
    cols = _require(step, "columns", path)
    if not isinstance(cols, list):
        raise schema_error("ETL_ERROR: 'columns' must be an array of strings", f"{path}.columns")
    for j, c in enumerate(cols):
        if not isinstance(c, str):
            raise schema_error("ETL_ERROR: column names must be strings", f"{path}.columns[{j}]")
        if not c.strip():
            raise schema_error("ETL_ERROR: column names must not be empty", f"{path}.columns[{j}]")
    return {"columns": list(cols)}


def _norm_filter(step, path):
    where = _trimmed_string(step, "where", path)
    validate_expr(where, f"{path}.where")
    return {"where": where}


def _norm_map(step, path):
    as_ = _trimmed_string(step, "as", path)
    expr = _trimmed_string(step, "expr", path)
    validate_expr(expr, f"{path}.expr")
    return {"as": as_, "expr": expr}


def _norm_rename(step, path):
    if "mapping" in step:
        mapping = step["mapping"]
        if not isinstance(mapping, dict):
            raise schema_error("ETL_ERROR: 'mapping' must be an object", f"{path}.mapping")
        for k, v in mapping.items():
            if not isinstance(v, str):
                raise schema_error(
                    f"ETL_ERROR: mapping value for '{k}' must be a string",
                    f"{path}.mapping.{k}",
                )
            if not k.strip() or not v.strip():
                raise schema_error(
                    "ETL_ERROR: mapping keys/values must not be empty",
                    f"{path}.mapping.{k}",
                )
        return {"mapping": dict(mapping)}
    if "from" in step or "to" in step:
        src = _trimmed_string(step, "from", path)
        dst = _trimmed_string(step, "to", path)
        return {"mapping": {src: dst}}
    raise schema_error(
        "ETL_ERROR: rename requires 'mapping' or 'from'/'to'", f"{path}.mapping"
    )


def _norm_limit(step, path):
    n = _require(step, "n", path)
    if isinstance(n, bool) or not isinstance(n, int):
        raise schema_error("ETL_ERROR: 'n' must be an integer", f"{path}.n")
    if n < 0:
        raise schema_error("ETL_ERROR: 'n' must be >= 0", f"{path}.n")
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
        raise schema_error("ETL_ERROR: step must be an object", path)
    if "op" not in step:
        raise schema_error("ETL_ERROR: step is missing 'op'", f"{path}.op")
    op = step["op"]
    if not isinstance(op, str):
        raise schema_error("ETL_ERROR: 'op' must be a string", f"{path}.op")
    op = op.strip().lower()
    if not op:
        raise schema_error("ETL_ERROR: 'op' must not be empty", f"{path}.op")
    handler = _OPS.get(op)
    if handler is None:
        raise ETLError("UNKNOWN_OP", f"ETL_ERROR: unsupported op '{op}'", f"{path}.op")
    fields = handler(step, path)
    out = {"op": op}
    for key in sorted(fields):
        out[key] = fields[key]
    return out


def process(request):
    if not isinstance(request, dict):
        raise schema_error("ETL_ERROR: request must be a JSON object", "")
    if "pipeline" not in request:
        raise schema_error("ETL_ERROR: missing 'pipeline'", "pipeline")
    pipeline = request["pipeline"]
    if not isinstance(pipeline, dict):
        raise schema_error("ETL_ERROR: 'pipeline' must be an object", "pipeline")
    if "steps" not in pipeline:
        raise schema_error("ETL_ERROR: missing 'pipeline.steps'", "pipeline.steps")
    steps = pipeline["steps"]
    if not isinstance(steps, list):
        raise schema_error("ETL_ERROR: 'pipeline.steps' must be an array", "pipeline.steps")

    if "dataset" not in request:
        raise schema_error("ETL_ERROR: missing 'dataset'", "dataset")
    dataset = request["dataset"]
    if not isinstance(dataset, list):
        raise schema_error("ETL_ERROR: 'dataset' must be an array", "dataset")
    for i, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_error("ETL_ERROR: dataset rows must be objects", f"dataset[{i}]")

    normalized = [normalize_step(s, f"pipeline.steps[{i}]") for i, s in enumerate(steps)]
    return {"status": "ok", "normalized": {"steps": normalized}}


def main():
    try:
        raw = sys.stdin.read()
        try:
            request = json.loads(raw)
        except ValueError as exc:
            raise schema_error(f"ETL_ERROR: invalid JSON input: {exc}", "")
        result = process(request)
    except ETLError as err:
        out = {
            "status": "error",
            "error_code": err.code,
            "message": err.message,
            "path": err.path,
        }
        sys.stdout.write(json.dumps(out) + "\n")
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
