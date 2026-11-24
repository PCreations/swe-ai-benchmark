#!/usr/bin/env python3
"""ETL pipeline specification parser: validates and normalizes a pipeline read from STDIN."""
import json
import re
import sys

SCHEMA = "SCHEMA_VALIDATION_FAILED"
UNKNOWN_OP = "UNKNOWN_OP"
BAD_EXPR = "BAD_EXPR"
MISSING_COLUMN = "MISSING_COLUMN"


class ETLError(Exception):
    def __init__(self, code, message, path):
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path


# ---------------------------------------------------------------- expressions

_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<num>(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?)
  | (?P<str>'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op>>=|<=|==|!=|>|<|\+|-|\*|/|\(|\))
    """,
    re.VERBOSE,
)

_KEYWORDS = {"and", "or", "not"}
_CMP = {">", ">=", "<", "<=", "==", "!="}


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
            kind = "kw"
        tokens.append((kind, value))
    return tokens


class _Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.i = 0

    def peek(self):
        return self.tokens[self.i] if self.i < len(self.tokens) else (None, None)

    def accept(self, kind, values):
        k, v = self.peek()
        if k == kind and v in values:
            self.i += 1
            return True
        return False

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
        while self.accept("op", _CMP):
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
        k, v = self.peek()
        if k in ("num", "str", "ident"):
            self.i += 1
            return
        if self.accept("op", {"("}):
            self.or_expr()
            if not self.accept("op", {")"}):
                raise ValueError("missing closing parenthesis")
            return
        if k is None:
            raise ValueError("unexpected end of expression")
        raise ValueError(f"unexpected token {v!r}")


def validate_expr(text, path):
    try:
        _Parser(_tokenize(text)).parse()
    except ValueError as e:
        raise ETLError(BAD_EXPR, f"invalid expression {text!r}: {e}", path)


# ---------------------------------------------------------------- validation

def _type_name(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    return "object"


def _require(step, key, path):
    if key not in step:
        raise ETLError(SCHEMA, f"missing required field '{key}'", f"{path}.{key}")
    return step[key]


def _trimmed_string(step, key, path):
    value = _require(step, key, path)
    fpath = f"{path}.{key}"
    if not isinstance(value, str):
        raise ETLError(SCHEMA, f"field '{key}' must be a string, got {_type_name(value)}", fpath)
    value = value.strip()
    if not value:
        raise ETLError(SCHEMA, f"field '{key}' must not be empty", fpath)
    return value


def _norm_select(step, path):
    cols = _require(step, "columns", path)
    cpath = f"{path}.columns"
    if not isinstance(cols, list):
        raise ETLError(SCHEMA, f"field 'columns' must be an array, got {_type_name(cols)}", cpath)
    for j, c in enumerate(cols):
        if not isinstance(c, str):
            raise ETLError(SCHEMA, f"column must be a string, got {_type_name(c)}", f"{cpath}[{j}]")
        if not c.strip():
            raise ETLError(SCHEMA, "column name must not be empty", f"{cpath}[{j}]")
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
        mpath = f"{path}.mapping"
        if not isinstance(mapping, dict):
            raise ETLError(SCHEMA, f"field 'mapping' must be an object, got {_type_name(mapping)}", mpath)
        for k, v in mapping.items():
            if not k.strip():
                raise ETLError(SCHEMA, "mapping key must not be empty", mpath)
            if not isinstance(v, str):
                raise ETLError(SCHEMA, f"mapping value for '{k}' must be a string, got {_type_name(v)}",
                               f"{mpath}.{k}")
            if not v.strip():
                raise ETLError(SCHEMA, f"mapping value for '{k}' must not be empty", f"{mpath}.{k}")
        return {"mapping": dict(mapping)}
    if "from" not in step and "to" not in step:
        raise ETLError(SCHEMA, "rename requires 'mapping' or 'from'/'to'", f"{path}.mapping")
    src = _trimmed_string(step, "from", path)
    dst = _trimmed_string(step, "to", path)
    return {"mapping": {src: dst}}


def _norm_limit(step, path):
    n = _require(step, "n", path)
    npath = f"{path}.n"
    if isinstance(n, bool) or not isinstance(n, int):
        raise ETLError(SCHEMA, f"field 'n' must be an integer, got {_type_name(n)}", npath)
    if n < 0:
        raise ETLError(SCHEMA, "field 'n' must be >= 0", npath)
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
        raise ETLError(SCHEMA, f"step must be an object, got {_type_name(step)}", path)
    op = _trimmed_string(step, "op", path).lower()
    handler = _OPS.get(op)
    if handler is None:
        raise ETLError(UNKNOWN_OP, f"unsupported op '{op}'", f"{path}.op")
    fields = handler(step, path)
    out = {"op": op}
    for key in sorted(fields):
        out[key] = fields[key]
    return out


def _apply_columns(step, raw_step, available, path):
    """Check column references of a normalized step and return the columns available after it."""
    op = step["op"]
    if op == "map":
        return available | {step["as"]}
    if op == "select":
        return set(step["columns"])
    if op == "rename":
        mapping = step["mapping"]
        uses_mapping = "mapping" in raw_step
        for src in mapping:
            if src not in available:
                epath = f"{path}.mapping.{src}" if uses_mapping else f"{path}.from"
                raise ETLError(MISSING_COLUMN, f"cannot rename missing column '{src}'", epath)
        return (available - set(mapping)) | set(mapping.values())
    return available


def process(request):
    if not isinstance(request, dict):
        raise ETLError(SCHEMA, "request must be a JSON object", "")
    if "pipeline" not in request:
        raise ETLError(SCHEMA, "missing required field 'pipeline'", "pipeline")
    pipeline = request["pipeline"]
    if not isinstance(pipeline, dict):
        raise ETLError(SCHEMA, "'pipeline' must be an object", "pipeline")
    if "steps" not in pipeline:
        raise ETLError(SCHEMA, "missing required field 'steps'", "pipeline.steps")
    steps = pipeline["steps"]
    if not isinstance(steps, list):
        raise ETLError(SCHEMA, "'steps' must be an array", "pipeline.steps")

    if "dataset" not in request:
        raise ETLError(SCHEMA, "missing required field 'dataset'", "dataset")
    dataset = request["dataset"]
    if not isinstance(dataset, list):
        raise ETLError(SCHEMA, "'dataset' must be an array", "dataset")
    for i, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise ETLError(SCHEMA, f"dataset row must be an object, got {_type_name(row)}", f"dataset[{i}]")

    # Column availability is only tracked when there is data to derive it from.
    available = None
    if dataset:
        available = set()
        for row in dataset:
            available.update(row.keys())

    normalized = []
    for i, s in enumerate(steps):
        path = f"pipeline.steps[{i}]"
        step = normalize_step(s, path)
        if available is not None:
            available = _apply_columns(step, s, available, path)
        normalized.append(step)
    return {"status": "ok", "normalized": {"steps": normalized}}


def main():
    raw = sys.stdin.read()
    try:
        try:
            request = json.loads(raw)
        except (ValueError, RecursionError) as e:
            raise ETLError(SCHEMA, f"invalid JSON input: {e}", "")
        result = process(request)
    except ETLError as e:
        out = {
            "status": "error",
            "error_code": e.code,
            "message": f"ETL_ERROR: {e.message}",
            "path": e.path,
        }
        sys.stdout.write(json.dumps(out) + "\n")
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
