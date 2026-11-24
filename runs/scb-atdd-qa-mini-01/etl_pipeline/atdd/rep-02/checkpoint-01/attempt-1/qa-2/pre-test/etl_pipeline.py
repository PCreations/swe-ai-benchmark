"""ETL pipeline specification parser: validates and normalizes a pipeline from STDIN."""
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


# ---------------------------------------------------------------------------
# Expression validation
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<number>\d+(?:\.\d*)?|\.\d+)
  | (?P<string>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op>>=|<=|==|!=|[+\-*/<>()])
    """,
    re.VERBOSE,
)

_KEYWORDS = {"and", "or", "not"}
_CMP_OPS = {">", ">=", "<", "<=", "==", "!="}


def _tokenize(expr):
    tokens = []
    pos = 0
    while pos < len(expr):
        m = _TOKEN_RE.match(expr, pos)
        if not m:
            raise ValueError(f"unexpected character {expr[pos]!r} at position {pos}")
        pos = m.end()
        kind = m.lastgroup
        text = m.group()
        if kind == "ws":
            continue
        if kind == "ident" and text in _KEYWORDS:
            kind = "kw"
        tokens.append((kind, text))
    return tokens


class _Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.i = 0

    def peek(self):
        return self.tokens[self.i] if self.i < len(self.tokens) else (None, None)

    def accept(self, kind, text=None):
        k, t = self.peek()
        if k == kind and (text is None or t == text):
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
        while self.accept("kw", "or"):
            self.and_expr()

    def and_expr(self):
        self.not_expr()
        while self.accept("kw", "and"):
            self.not_expr()

    def not_expr(self):
        if self.accept("kw", "not"):
            self.not_expr()
        else:
            self.cmp_expr()

    def cmp_expr(self):
        self.add_expr()
        k, t = self.peek()
        if k == "op" and t in _CMP_OPS:
            self.i += 1
            self.add_expr()

    def add_expr(self):
        self.mul_expr()
        while True:
            k, t = self.peek()
            if k == "op" and t in ("+", "-"):
                self.i += 1
                self.mul_expr()
            else:
                break

    def mul_expr(self):
        self.unary()
        while True:
            k, t = self.peek()
            if k == "op" and t in ("*", "/"):
                self.i += 1
                self.unary()
            else:
                break

    def unary(self):
        if self.accept("op", "-"):
            self.unary()
        else:
            self.primary()

    def primary(self):
        k, t = self.peek()
        if k in ("number", "string", "ident"):
            self.i += 1
            return
        if k == "op" and t == "(":
            self.i += 1
            self.or_expr()
            if not self.accept("op", ")"):
                raise ValueError("missing closing parenthesis")
            return
        if k is None:
            raise ValueError("unexpected end of expression")
        raise ValueError(f"unexpected token {t!r}")


def validate_expr(expr, path):
    try:
        _Parser(_tokenize(expr)).parse()
    except ValueError as exc:
        raise ETLError("BAD_EXPR", f"invalid expression {expr!r}: {exc}", path)


# ---------------------------------------------------------------------------
# Step normalization
# ---------------------------------------------------------------------------

def _required_trimmed_string(step, field, path):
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


def normalize_step(step, path):
    if not isinstance(step, dict):
        raise schema_error("step must be an object", path)
    op_path = f"{path}.op"
    if "op" not in step:
        raise schema_error("missing required field 'op'", op_path)
    if not isinstance(step["op"], str):
        raise schema_error("field 'op' must be a string", op_path)
    op = step["op"].strip().lower()
    if not op:
        raise schema_error("field 'op' must not be empty", op_path)
    if op not in SUPPORTED_OPS:
        raise ETLError("UNKNOWN_OP", f"unsupported op '{op}'", op_path)

    fields = {}
    if op == "select":
        cpath = f"{path}.columns"
        if "columns" not in step:
            raise schema_error("missing required field 'columns'", cpath)
        cols = step["columns"]
        if not isinstance(cols, list):
            raise schema_error("field 'columns' must be an array of strings", cpath)
        for j, c in enumerate(cols):
            if not isinstance(c, str):
                raise schema_error("column names must be strings", f"{cpath}[{j}]")
            if not c.strip():
                raise schema_error("column names must not be empty", f"{cpath}[{j}]")
        fields["columns"] = list(cols)
    elif op == "filter":
        where = _required_trimmed_string(step, "where", path)
        validate_expr(where, f"{path}.where")
        fields["where"] = where
    elif op == "map":
        fields["as"] = _required_trimmed_string(step, "as", path)
        expr = _required_trimmed_string(step, "expr", path)
        validate_expr(expr, f"{path}.expr")
        fields["expr"] = expr
    elif op == "rename":
        has_mapping = "mapping" in step
        has_from_to = "from" in step or "to" in step
        if has_mapping and has_from_to:
            raise schema_error("rename accepts either 'mapping' or 'from'/'to', not both", path)
        if has_mapping:
            mpath = f"{path}.mapping"
            mapping = step["mapping"]
            if not isinstance(mapping, dict):
                raise schema_error("field 'mapping' must be an object", mpath)
            for k, v in mapping.items():
                if not isinstance(v, str):
                    raise schema_error("mapping values must be strings", f"{mpath}.{k}")
                if not k.strip() or not v.strip():
                    raise schema_error("mapping keys/values must not be empty", f"{mpath}.{k}")
            fields["mapping"] = dict(mapping)
        elif has_from_to:
            src = _required_trimmed_string(step, "from", path)
            dst = _required_trimmed_string(step, "to", path)
            fields["mapping"] = {src: dst}
        else:
            raise schema_error("rename requires 'mapping' or 'from' and 'to'", path)
    elif op == "limit":
        npath = f"{path}.n"
        if "n" not in step:
            raise schema_error("missing required field 'n'", npath)
        n = step["n"]
        if isinstance(n, bool) or not isinstance(n, int):
            raise schema_error("field 'n' must be an integer", npath)
        if n < 0:
            raise schema_error("field 'n' must be >= 0", npath)
        fields["n"] = n

    normalized = {"op": op}
    for key in sorted(fields):
        normalized[key] = fields[key]
    return normalized


def apply_schema(step, raw_step, columns, path):
    """Track the set of available columns through a step and check that
    columns referenced by `rename` exist. Returns the updated column list."""
    if columns is None:
        return None
    op = step["op"]
    if op == "select":
        return list(step["columns"])
    if op == "map":
        return columns + ([step["as"]] if step["as"] not in columns else [])
    if op == "rename":
        mapping = step["mapping"]
        field = "mapping" if "mapping" in raw_step else "from"
        for src in mapping:
            if src not in columns:
                raise ETLError(
                    "MISSING_COLUMN",
                    f"rename source column '{src}' does not exist",
                    f"{path}.{field}",
                )
        renamed = []
        for col in columns:
            new = mapping.get(col, col)
            if new not in renamed:
                renamed.append(new)
        return renamed
    return columns


def process(request):
    if not isinstance(request, dict):
        raise schema_error("request must be an object", "")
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

    # Known columns are derived from the dataset rows; with an empty dataset
    # the schema is unknown and column existence is not checked.
    columns = None
    if dataset:
        columns = []
        for row in dataset:
            for key in row:
                if key not in columns:
                    columns.append(key)

    normalized = []
    for i, s in enumerate(steps):
        path = f"pipeline.steps[{i}]"
        step = normalize_step(s, path)
        columns = apply_schema(step, s, columns, path)
        normalized.append(step)
    return {"status": "ok", "normalized": {"steps": normalized}}


def main():
    try:
        raw = sys.stdin.read()
        try:
            request = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise schema_error(f"invalid JSON input: {exc.msg}", "")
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
