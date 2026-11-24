#!/usr/bin/env python3
"""ETL pipeline: validates/normalizes a pipeline read from STDIN and optionally executes it."""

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
# Expression language: tokenizer, parser (to AST) and evaluator
# ---------------------------------------------------------------------------

# Operators that look plausible but are not part of the language; checked
# before the supported ones so that e.g. '**' is not read as two '*'.
_UNSUPPORTED_OP_RE = re.compile(r"===|!==|\*\*|\^\^|\^|%|~|&(?!&)|\|(?!\|)|=(?!=)")

_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<number>\d+(?:\.\d*)?(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?)
  | (?P<string>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op>>=|<=|==|!=|&&|\|\||>|<|\+|-|\*|/|!)
  | (?P<dot>\.)
  | (?P<lparen>\()
  | (?P<rparen>\))
    """,
    re.VERBOSE,
)

# Word aliases kept for backwards compatibility with checkpoint 1.
_WORD_OPS = {"and": "&&", "or": "||", "not": "!"}
_LITERALS = {"true": True, "false": False, "null": None}
_COMPARISONS = (">", ">=", "<", "<=", "==", "!=")
PARAMS = "params"


class ExprSyntaxError(ValueError):
    pass


class ExprRuntimeError(ValueError):
    pass


_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "/": "/", "\\": "\\", '"': '"', "'": "'"}


def _unquote(text):
    body = text[1:-1]
    out = []
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            if nxt == "u" and re.fullmatch(r"[0-9a-fA-F]{4}", body[i + 2:i + 6]):
                out.append(chr(int(body[i + 2:i + 6], 16)))
                i += 6
                continue
            out.append(_ESCAPES.get(nxt, nxt))
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _tokenize(text):
    tokens = []
    pos = 0
    while pos < len(text):
        bad = _UNSUPPORTED_OP_RE.match(text, pos)
        if bad:
            raise ExprSyntaxError(f"unsupported operator '{bad.group()}'")
        m = _TOKEN_RE.match(text, pos)
        if not m:
            raise ExprSyntaxError(f"unexpected character {text[pos]!r} at position {pos}")
        kind = m.lastgroup
        value = m.group()
        pos = m.end()
        if kind == "ws":
            continue
        if kind == "ident":
            if value in _WORD_OPS:
                kind, value = "op", _WORD_OPS[value]
            elif value in _LITERALS:
                kind = "literal"
        tokens.append((kind, value))
    tokens.append(("eof", ""))
    return tokens


class _Parser:
    """Recursive-descent parser producing a tuple-based AST.

    Nodes: ("lit", value) | ("var", name) | ("not", x) | ("neg", x)
           | ("and", a, b) | ("or", a, b) | ("bin", op, a, b)
    """

    def __init__(self, tokens):
        self.tokens = tokens
        self.i = 0

    def peek(self):
        return self.tokens[self.i]

    def advance(self):
        tok = self.tokens[self.i]
        self.i += 1
        return tok

    def _at_op(self, *ops):
        kind, value = self.peek()
        return kind == "op" and value in ops

    def parse(self):
        node = self.or_expr()
        kind, value = self.peek()
        if kind != "eof":
            raise ExprSyntaxError(f"unexpected token {value!r}")
        return node

    def or_expr(self):
        node = self.and_expr()
        while self._at_op("||"):
            self.advance()
            node = ("or", node, self.and_expr())
        return node

    def and_expr(self):
        node = self.not_expr()
        while self._at_op("&&"):
            self.advance()
            node = ("and", node, self.not_expr())
        return node

    def not_expr(self):
        if self._at_op("!"):
            self.advance()
            return ("not", self.not_expr())
        return self.comparison()

    def comparison(self):
        node = self.additive()
        if self._at_op(*_COMPARISONS):
            op = self.advance()[1]
            node = ("bin", op, node, self.additive())
            if self._at_op(*_COMPARISONS):
                raise ExprSyntaxError("chained comparisons are not supported")
        return node

    def additive(self):
        node = self.multiplicative()
        while self._at_op("+", "-"):
            op = self.advance()[1]
            node = ("bin", op, node, self.multiplicative())
        return node

    def multiplicative(self):
        node = self.unary()
        while self._at_op("*", "/"):
            op = self.advance()[1]
            node = ("bin", op, node, self.unary())
        return node

    def unary(self):
        if self._at_op("-"):
            self.advance()
            return ("neg", self.unary())
        if self._at_op("!"):
            self.advance()
            return ("not", self.unary())
        return self.primary()

    def primary(self):
        kind, value = self.advance()
        if kind == "number":
            if re.fullmatch(r"\d+", value):
                return ("lit", int(value))
            return ("lit", float(value))
        if kind == "string":
            return ("lit", _unquote(value))
        if kind == "literal":
            return ("lit", _LITERALS[value])
        if kind == "ident":
            if value == PARAMS:
                if self.peek()[0] == "dot":
                    self.advance()
                    k2, key = self.advance()
                    if k2 not in ("ident", "literal") or (k2 == "ident" and key in _WORD_OPS):
                        raise ExprSyntaxError("expected parameter name after 'params.'")
                    return ("param", key)
                return ("params",)
            return ("var", value)
        if kind == "lparen":
            node = self.or_expr()
            if self.peek()[0] != "rparen":
                raise ExprSyntaxError("missing closing parenthesis")
            self.advance()
            return node
        if kind == "eof":
            raise ExprSyntaxError("unexpected end of expression")
        raise ExprSyntaxError(f"unexpected token {value!r}")


def parse_expr(text, path):
    try:
        return _Parser(_tokenize(text)).parse()
    except ExprSyntaxError as exc:
        msg = str(exc)
        if not msg.startswith("unsupported operator"):
            msg = f"invalid expression {text!r}: {msg}"
        raise ETLError("BAD_EXPR", msg, path)


def validate_expr(text, path):
    parse_expr(text, path)


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _truthy(v):
    if v is None or v is False:
        return False
    if v is True:
        return True
    return bool(v)


def _same_kind(a, b):
    if _is_number(a) and _is_number(b):
        return True
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool)
    return type(a) is type(b)


def _type_name(v):
    if isinstance(v, bool):
        return "boolean"
    if _is_number(v):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    if isinstance(v, dict):
        return "object"
    return "null"


def _arith(op, a, b):
    if a is None or b is None:
        return None
    if _is_number(a) and _is_number(b):
        if op == "+":
            return a + b
        if op == "-":
            return a - b
        if op == "*":
            return a * b
        if b == 0:
            return None
        if isinstance(a, int) and isinstance(b, int) and a % b == 0:
            return a // b
        return a / b
    if op == "+" and isinstance(a, str) and isinstance(b, str):
        return a + b
    raise ExprRuntimeError(
        f"cannot apply '{op}' to {_type_name(a)} and {_type_name(b)}"
    )


def _compare(op, a, b):
    if a is None or b is None:
        return False
    if not _same_kind(a, b):
        return False
    if op == "==":
        return a == b
    if op == "!=":
        return a != b
    if not (_is_number(a) or isinstance(a, str)):
        return False
    if op == "<":
        return a < b
    if op == "<=":
        return a <= b
    if op == ">":
        return a > b
    return a >= b


def evaluate(node, row, params=None):
    params = {} if params is None else params
    tag = node[0]
    if tag == "lit":
        return node[1]
    if tag == "var":
        return row.get(node[1])
    if tag == "param":
        return params.get(node[1])
    if tag == "params":
        return None
    if tag == "not":
        return not _truthy(evaluate(node[1], row, params))
    if tag == "neg":
        v = evaluate(node[1], row, params)
        if v is None:
            return None
        if not _is_number(v):
            raise ExprRuntimeError(f"cannot negate {_type_name(v)}")
        return -v
    if tag == "and":
        return _truthy(evaluate(node[1], row, params)) and _truthy(evaluate(node[2], row, params))
    if tag == "or":
        return _truthy(evaluate(node[1], row, params)) or _truthy(evaluate(node[2], row, params))
    op, left, right = node[1], node[2], node[3]
    a = evaluate(left, row, params)
    b = evaluate(right, row, params)
    if op in _COMPARISONS:
        return _compare(op, a, b)
    return _arith(op, a, b)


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


OTHERWISE = "otherwise"
_MERGE_STRATEGIES = ("concat",)


def _is_otherwise(when):
    return isinstance(when, str) and when.strip() == OTHERWISE


def _norm_branch(step, path, ctx):
    bpath = f"{path}.branches"
    branches = _require(step, "branches", path)
    if not isinstance(branches, list):
        raise schema_error("field 'branches' must be an array", bpath)
    if not branches:
        raise ETLError("MALFORMED_STEP", "field 'branches' must not be empty", bpath)

    # Shape checks needed to locate 'otherwise' branches.
    for j, br in enumerate(branches):
        jpath = f"{bpath}[{j}]"
        if not isinstance(br, dict):
            raise schema_error("branch must be an object", jpath)
        if "when" not in br:
            raise schema_error("missing required field 'when'", f"{jpath}.when")
        if not isinstance(br["when"], str):
            raise schema_error("field 'when' must be a string", f"{jpath}.when")

    otherwise_idx = [j for j, br in enumerate(branches) if _is_otherwise(br["when"])]
    if len(otherwise_idx) > 1:
        raise ETLError("MALFORMED_STEP", "at most one 'otherwise' branch is allowed", bpath)
    if otherwise_idx and otherwise_idx[0] != len(branches) - 1:
        raise ETLError("MALFORMED_STEP", "the 'otherwise' branch must be last", bpath)

    out_branches = []
    for j, br in enumerate(branches):
        jpath = f"{bpath}[{j}]"
        out = {}
        if "id" in br and br["id"] is not None:
            if not isinstance(br["id"], str):
                raise schema_error("field 'id' must be a string", f"{jpath}.id")
            out["id"] = br["id"]
        if _is_otherwise(br["when"]):
            out["when"] = OTHERWISE
        else:
            out["when"] = _expr_field(br, "when", jpath)
        sub_steps = _require(br, "steps", jpath)
        if not isinstance(sub_steps, list):
            raise schema_error("field 'steps' must be an array", f"{jpath}.steps")
        out["steps"] = [
            normalize_step(sub, f"{jpath}.steps[{k}]", ctx) for k, sub in enumerate(sub_steps)
        ]
        out_branches.append(out)

    strategy = "concat"
    if "merge" in step and step["merge"] is not None:
        merge = step["merge"]
        if not isinstance(merge, dict):
            raise schema_error("field 'merge' must be an object", f"{path}.merge")
        if "strategy" in merge and merge["strategy"] is not None:
            strategy = merge["strategy"]
            if not isinstance(strategy, str):
                raise schema_error("field 'strategy' must be a string", f"{path}.merge.strategy")
            strategy = strategy.strip().lower()
            if strategy not in _MERGE_STRATEGIES:
                raise schema_error(
                    f"unsupported merge strategy {merge['strategy']!r}", f"{path}.merge.strategy"
                )
    return {"branches": out_branches, "merge": {"strategy": strategy}}


_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class Context:
    """Holds top-level sub-pipeline definitions and their normalized steps."""

    def __init__(self, defs):
        self.defs = defs
        self.normalized = {}
        self.stack = []

    @staticmethod
    def base_path(name):
        return f"defs[{name}].steps"

    def raw_steps(self, name):
        return self.defs[name]["steps"]

    def resolve(self, name, path):
        """Validate (once) the definition ``name`` called from ``path``."""
        if name not in self.defs:
            raise ETLError("UNKNOWN_DEF", f"unknown definition '{name}'", f"{path}.name")
        if name in self.stack:
            raise ETLError("RECURSION_FORBIDDEN", f"recursive call to '{name}'", f"{path}.name")
        if name in self.normalized:
            return
        definition = self.defs[name]
        dpath = f"defs[{name}]"
        if not isinstance(definition, dict):
            raise schema_error("definition must be an object", dpath)
        if "steps" not in definition:
            raise schema_error("missing required field 'steps'", f"{dpath}.steps")
        steps = definition["steps"]
        if not isinstance(steps, list):
            raise schema_error("field 'steps' must be an array", f"{dpath}.steps")
        self.stack.append(name)
        try:
            norm = [normalize_step(st, f"{dpath}.steps[{k}]", self) for k, st in enumerate(steps)]
        finally:
            self.stack.pop()
        self.normalized[name] = norm


def _is_scalar(v):
    return v is None or isinstance(v, (bool, int, float, str))


def _norm_call(step, path, ctx):
    name = _require(step, "name", path)
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
        raise schema_error("field 'name' must be an identifier string", f"{path}.name")
    params = step.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise schema_error("field 'params' must be an object", f"{path}.params")
    for key, value in params.items():
        ok = _is_scalar(value) or (isinstance(value, list) and all(_is_scalar(x) for x in value))
        if not ok:
            raise schema_error(
                f"parameter {key!r} must be a scalar or an array of scalars", f"{path}.params.{key}"
            )
    ctx.resolve(name, path)
    return {"name": name, "params": dict(params)}


_OPS = {
    "call": _norm_call,
    "select": _norm_select,
    "filter": _norm_filter,
    "map": _norm_map,
    "rename": _norm_rename,
    "limit": _norm_limit,
    "branch": _norm_branch,
}


_CTX_OPS = ("branch", "call")


def normalize_step(step, path, ctx):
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
    if op in _CTX_OPS:
        fields = _OPS[op](step, path, ctx)
    else:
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


def _track_columns(norm, raw_step, path, columns, ctx):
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
    if op == "branch":
        result = set()
        for j, br in enumerate(norm["branches"]):
            raw_subs = raw_step["branches"][j]["steps"]
            cols = None if columns is None else set(columns)
            for k, sub in enumerate(br["steps"]):
                cols = _track_columns(sub, raw_subs[k], f"{path}.branches[{j}].steps[{k}]", cols, ctx)
            if cols is None or result is None:
                result = None
            else:
                result |= cols
        return result
    if op == "call":
        name = norm["name"]
        base = ctx.base_path(name)
        for k, (sub, raw) in enumerate(zip(ctx.normalized[name], ctx.raw_steps(name))):
            columns = _track_columns(sub, raw, f"{base}[{k}]", columns, ctx)
        return columns
    return columns


def _validate_dataset(request):
    if "dataset" not in request:
        raise schema_error("missing required field 'dataset'", "dataset")
    dataset = request["dataset"]
    if not isinstance(dataset, list):
        raise schema_error("'dataset' must be an array", "dataset")
    for i, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_error("dataset rows must be objects", f"dataset[{i}]")
    return dataset


def _normalize_segment(steps, base, ctx):
    """Normalize a list of raw steps whose paths are ``{base}[k]``."""
    if not isinstance(steps, list):
        raise schema_error("field 'steps' must be an array", base)
    return [normalize_step(st, f"{base}[{k}]", ctx) for k, st in enumerate(steps)]


def _resolve_ref(item, path, library, ctx, cache):
    ref = item["ref"]
    rpath = f"{path}.ref"
    if not isinstance(ref, str) or ref.count(":") != 1:
        raise schema_error("field 'ref' must be a string of the form 'ns:name'", rpath)
    ns, name = ref.split(":")
    if not ns or not name:
        raise schema_error("field 'ref' must be a string of the form 'ns:name'", rpath)
    if ns not in library:
        raise ETLError("UNKNOWN_NAMESPACE", f"unknown namespace '{ns}'", rpath)
    nspath = f"library.{ns}"
    namespace = library[ns]
    if not isinstance(namespace, dict):
        raise schema_error("namespace must be an object", nspath)
    defs = namespace.get("defs", {})
    if not isinstance(defs, dict):
        raise schema_error("field 'defs' must be an object", f"{nspath}.defs")
    if name not in defs:
        raise ETLError("UNKNOWN_LIB_REF", f"unknown library definition '{ref}'", rpath)
    params = item.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise schema_error("field 'params' must be an object", f"{path}.params")
    dpath = f"{nspath}.defs.{name}"
    if (ns, name) not in cache:
        definition = defs[name]
        if not isinstance(definition, dict):
            raise schema_error("definition must be an object", dpath)
        if "steps" not in definition:
            raise schema_error("missing required field 'steps'", f"{dpath}.steps")
        raw = definition["steps"]
        cache[(ns, name)] = (_normalize_segment(raw, f"{dpath}.steps", ctx), raw)
    norm, raw = cache[(ns, name)]
    return (norm, raw, f"{dpath}.steps", dict(params))


def _parse_source(request):
    """Return ``(None, pipeline_steps)`` or ``(compose_items, library)``."""
    if "compose" not in request:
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
        return None, steps
    if "pipeline" in request:
        raise schema_error("'compose' and 'pipeline' are mutually exclusive", "compose")
    compose = request["compose"]
    if not isinstance(compose, list):
        raise schema_error("'compose' must be an array", "compose")
    library = request.get("library")
    if library is None:
        library = {}
    if not isinstance(library, dict):
        raise schema_error("'library' must be an object", "library")
    return compose, library


def _compose_segments(compose, library, ctx):
    segments = []
    cache = {}
    for i, item in enumerate(compose):
        path = f"compose[{i}]"
        if not isinstance(item, dict):
            raise schema_error("compose item must be an object", path)
        has_ref, has_steps = "ref" in item, "steps" in item
        if has_ref == has_steps:
            raise schema_error("compose item must have exactly one of 'ref' or 'steps'", path)
        if has_ref:
            segments.append(_resolve_ref(item, path, library, ctx, cache))
        else:
            base = f"{path}.steps"
            raw = item["steps"]
            segments.append((_normalize_segment(raw, base, ctx), raw, base, {}))
    return segments


def process(request, execute=False):
    if not isinstance(request, dict):
        raise schema_error("request must be a JSON object", "")
    compose, source = _parse_source(request)
    dataset = _validate_dataset(request)
    defs = request.get("defs")
    if defs is None:
        defs = {}
    if not isinstance(defs, dict):
        raise schema_error("'defs' must be an object", "defs")
    ctx = Context(defs)
    if execute:
        if compose is None:
            segments = [(_normalize_segment(source, "pipeline.steps", ctx), source, "pipeline.steps", {})]
        else:
            segments = _compose_segments(compose, source, ctx)
        rows = [dict(row) for row in dataset]
        for norm_steps, raw_steps, base, params in segments:
            rows = _run_steps(norm_steps, raw_steps, base, rows, ctx, params)
        return {
            "status": "ok",
            "data": rows,
            "metrics": {"rows_in": len(dataset), "rows_out": len(rows)},
        }
    columns = _initial_columns(dataset)
    normalized = []
    if compose is None:
        # Normalize and column-check step by step so errors surface in order.
        for i, step in enumerate(source):
            path = f"pipeline.steps[{i}]"
            norm = normalize_step(step, path, ctx)
            normalized.append(norm)
            columns = _track_columns(norm, step, path, columns, ctx)
    else:
        for norm_steps, raw_steps, base, _params in _compose_segments(compose, source, ctx):
            for k, (norm, step) in enumerate(zip(norm_steps, raw_steps)):
                normalized.append(norm)
                columns = _track_columns(norm, step, f"{base}[{k}]", columns, ctx)
    return {"status": "ok", "normalized": {"steps": normalized}}


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------


def _eval_rows(node, rows, path, params):
    try:
        return [evaluate(node, row, params) for row in rows]
    except ExprRuntimeError as exc:
        raise ETLError("EXECUTION_FAILED", str(exc), path)
    except (OverflowError, ArithmeticError, TypeError) as exc:
        raise ETLError("EXECUTION_FAILED", f"evaluation failed: {exc}", path)


def _rename_row(row, src, dst):
    if src == dst:
        return row
    value = row[src]
    out = {}
    for key, val in row.items():
        if key == src:
            out[dst] = value
        elif key != dst:
            out[key] = val
    return out


def _exec_step(norm, raw_step, path, rows, ctx, params):
    op = norm["op"]
    if op == "select":
        cols = norm["columns"]
        out = []
        for row in rows:
            new = {}
            for j, col in enumerate(cols):
                if col not in row:
                    raise ETLError("MISSING_COLUMN", f"column '{col}' not found in row", f"{path}.columns[{j}]")
                new[col] = row[col]
            out.append(new)
        return out
    if op == "filter":
        node = parse_expr(norm["where"], f"{path}.where")
        values = _eval_rows(node, rows, f"{path}.where", params)
        return [row for row, v in zip(rows, values) if _truthy(v)]
    if op == "map":
        node = parse_expr(norm["expr"], f"{path}.expr")
        values = _eval_rows(node, rows, f"{path}.expr", params)
        out = []
        for row, v in zip(rows, values):
            new = dict(row)
            new[norm["as"]] = v
            out.append(new)
        return out
    if op == "rename":
        use_mapping = "mapping" in raw_step
        out = []
        for row in rows:
            for src, dst in norm["mapping"].items():
                if src not in row:
                    err_path = f"{path}.mapping.{src}" if use_mapping else f"{path}.from"
                    raise ETLError("MISSING_COLUMN", f"column '{src}' not found in row", err_path)
                row = _rename_row(row, src, dst)
            out.append(row)
        return out
    if op == "limit":
        return rows[: norm["n"]]
    if op == "branch":
        return _exec_branch(norm, raw_step, path, rows, ctx, params)
    if op == "call":
        name = norm["name"]
        return _run_steps(ctx.normalized[name], ctx.raw_steps(name), ctx.base_path(name), rows, ctx, norm["params"])
    raise ETLError("EXECUTION_FAILED", f"cannot execute op '{op}'", f"{path}.op")


def _run_steps(normalized, raw_steps, base_path, rows, ctx, params):
    for i, (norm, raw) in enumerate(zip(normalized, raw_steps)):
        rows = _exec_step(norm, raw, f"{base_path}[{i}]", rows, ctx, params)
    return rows


def _exec_branch(norm, raw_step, path, rows, ctx, params):
    branches = norm["branches"]
    conditions = []
    for j, br in enumerate(branches):
        if br["when"] == OTHERWISE:
            conditions.append(None)
        else:
            conditions.append(parse_expr(br["when"], f"{path}.branches[{j}].when"))
    buckets = [[] for _ in branches]
    for row in rows:
        for j, node in enumerate(conditions):
            if node is None:
                matched = True
            else:
                matched = _truthy(_eval_rows(node, [row], f"{path}.branches[{j}].when", params)[0])
            if matched:
                buckets[j].append(row)
                break
    out = []
    for j, br in enumerate(branches):
        raw_subs = raw_step["branches"][j]["steps"]
        out.extend(_run_steps(br["steps"], raw_subs, f"{path}.branches[{j}].steps", buckets[j], ctx, params))
    return out


def execute_pipeline(normalized, raw_steps, dataset, ctx=None):
    ctx = Context({}) if ctx is None else ctx
    rows = [dict(row) for row in dataset]
    return _run_steps(normalized, raw_steps, "pipeline.steps", rows, ctx, {})


_TRUE_WORDS = {"true", "1", "yes", "on"}
_FALSE_WORDS = {"false", "0", "no", "off"}


def parse_args(argv):
    """Return the value of the --execute flag (default False)."""
    execute = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--execute":
            if i + 1 < len(argv) and argv[i + 1].lower() in _TRUE_WORDS | _FALSE_WORDS:
                execute = argv[i + 1].lower() in _TRUE_WORDS
                i += 1
            else:
                execute = True
        elif arg.startswith("--execute="):
            value = arg.split("=", 1)[1].lower()
            if value not in _TRUE_WORDS | _FALSE_WORDS:
                raise schema_error(f"invalid value for --execute: {value!r}", "")
            execute = value in _TRUE_WORDS
        i += 1
    return execute


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    raw = sys.stdin.read()
    try:
        execute = parse_args(argv)
        try:
            request = json.loads(raw)
        except ValueError as exc:
            raise schema_error(f"invalid JSON input: {exc}", "")
        result = process(request, execute)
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
