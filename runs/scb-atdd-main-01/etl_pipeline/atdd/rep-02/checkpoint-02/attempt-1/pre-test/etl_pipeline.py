#!/usr/bin/env python3
"""ETL pipeline specification parser/normalizer.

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
  | (?P<op>>=|<=|==|!=|[-+*/<>()])
    """,
    re.VERBOSE,
)

_KEYWORDS = {"and", "or", "not"}
_COMPARISONS = {">", ">=", "<", "<=", "==", "!="}


def tokenize(expr):
    tokens = []
    pos = 0
    while pos < len(expr):
        m = _TOKEN_RE.match(expr, pos)
        if not m:
            raise ValueError(f"unexpected character {expr[pos]!r} at position {pos}")
        kind = m.lastgroup
        text = m.group()
        pos = m.end()
        if kind == "ws":
            continue
        if kind == "ident" and text in _KEYWORDS:
            kind = "kw"
        tokens.append((kind, text))
    return tokens


class _Parser:
    """Recursive descent parser; validates syntax only.

    Grammar:
        or_expr   := and_expr ("or" and_expr)*
        and_expr  := not_expr ("and" not_expr)*
        not_expr  := "not" not_expr | comparison
        comparison:= additive (CMP additive)*
        additive  := term (("+"|"-") term)*
        term      := unary (("*"|"/") unary)*
        unary     := ("-"|"+") unary | primary
        primary   := NUMBER | STRING | IDENT | "(" or_expr ")"
    """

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
            raise ValueError("empty expression")
        self.or_expr()
        if self.i != len(self.tokens):
            raise ValueError(f"unexpected token {self.peek()[1]!r}")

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
        while self.accept("op", _COMPARISONS):
            self.additive()

    def additive(self):
        self.term()
        while self.accept("op", {"+", "-"}):
            self.term()

    def term(self):
        self.unary()
        while self.accept("op", {"*", "/"}):
            self.unary()

    def unary(self):
        if self.accept("op", {"-", "+"}):
            self.unary()
        else:
            self.primary()

    def primary(self):
        kind, val = self.peek()
        if kind in ("number", "string", "ident"):
            self.i += 1
            return
        if self.accept("op", {"("}):
            self.or_expr()
            if not self.accept("op", {")"}):
                raise ValueError("unbalanced parentheses")
            return
        if kind is None:
            raise ValueError("unexpected end of expression")
        raise ValueError(f"unexpected token {val!r}")


def validate_expr(expr):
    _Parser(tokenize(expr)).parse()


# ---------------------------------------------------------------------------
# Step normalization
# ---------------------------------------------------------------------------

def _require_trimmed_string(step, field, path):
    fpath = f"{path}.{field}"
    if field not in step:
        raise schema_error(f"missing required field '{field}'", fpath)
    value = step[field]
    if not isinstance(value, str):
        raise schema_error(f"field '{field}' must be a string", fpath)
    value = value.strip()
    if not value:
        raise schema_error(f"field '{field}' must not be empty", fpath)
    return value


def _require_expr(step, field, path):
    value = _require_trimmed_string(step, field, path)
    try:
        validate_expr(value)
    except ValueError as exc:
        raise ETLError("BAD_EXPR", f"invalid expression in '{field}': {exc}",
                       f"{path}.{field}")
    return value


def _norm_select(step, path):
    fpath = f"{path}.columns"
    if "columns" not in step:
        raise schema_error("missing required field 'columns'", fpath)
    cols = step["columns"]
    if not isinstance(cols, list):
        raise schema_error("field 'columns' must be an array of strings", fpath)
    for j, c in enumerate(cols):
        if not isinstance(c, str):
            raise schema_error("column names must be strings", f"{fpath}[{j}]")
        if not c.strip():
            raise schema_error("column names must not be empty", f"{fpath}[{j}]")
    return {"columns": list(cols)}


def _norm_filter(step, path):
    return {"where": _require_expr(step, "where", path)}


def _norm_map(step, path):
    as_ = _require_trimmed_string(step, "as", path)
    expr = _require_expr(step, "expr", path)
    return {"as": as_, "expr": expr}


def _norm_rename(step, path):
    if "mapping" in step:
        fpath = f"{path}.mapping"
        mapping = step["mapping"]
        if not isinstance(mapping, dict):
            raise schema_error("field 'mapping' must be an object", fpath)
        for k, v in mapping.items():
            if not isinstance(v, str):
                raise schema_error(f"mapping value for '{k}' must be a string",
                                   f"{fpath}.{k}")
            if not k.strip() or not v.strip():
                raise schema_error("mapping keys/values must not be empty",
                                   f"{fpath}.{k}")
        return {"mapping": dict(mapping)}
    if "from" not in step and "to" not in step:
        raise schema_error("rename requires 'mapping' or 'from'/'to'", path)
    src = _require_trimmed_string(step, "from", path)
    dst = _require_trimmed_string(step, "to", path)
    return {"mapping": {src: dst}}


def _norm_limit(step, path):
    fpath = f"{path}.n"
    if "n" not in step:
        raise schema_error("missing required field 'n'", fpath)
    n = step["n"]
    if isinstance(n, bool) or not isinstance(n, int):
        raise schema_error("field 'n' must be an integer", fpath)
    if n < 0:
        raise schema_error("field 'n' must be >= 0", fpath)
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

    normalized = [normalize_step(s, f"pipeline.steps[{i}]")
                  for i, s in enumerate(steps)]
    return {"status": "ok", "normalized": {"steps": normalized}}


def main():
    raw = sys.stdin.read()
    try:
        try:
            request = json.loads(raw)
        except (json.JSONDecodeError, ValueError) as exc:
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
