#!/usr/bin/env python3
"""ETL pipeline CLI: reads a pipeline request from STDIN, validates and
normalizes it (and, with --execute, runs it over the dataset), and writes a
JSON response to STDOUT."""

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
  | (?P<dot>\.(?=\s*[A-Za-z_]))
  | (?P<op>[*/+\-=!<>&|^%~?:@#$.,;\[\]{}`]+)
  | (?P<lparen>\()
  | (?P<rparen>\))
    """,
    re.VERBOSE,
)

_KNOWN_OPS = {"*", "/", "+", "-", "==", "!=", "<", "<=", ">", ">=", "&&", "||", "!"}
_UNARY_OPS = {"-", "!"}
_KEYWORDS = {"and": "&&", "or": "||", "not": "!"}
_LITERALS = {"true": True, "false": False, "null": None}
_CMP_OPS = {">", ">=", "<", "<=", "==", "!="}


class ExprError(ValueError):
    pass


def _split_ops(run):
    """Split a run of operator characters into known operators.

    A run is valid if it is a known operator, or a known operator followed by
    a sequence of unary operators (e.g. ``*-`` or ``&&!``)."""
    if run in _KNOWN_OPS:
        return [run]
    for cut in range(len(run) - 1, 0, -1):
        head, tail = run[:cut], run[cut:]
        if head in _KNOWN_OPS and all(c in _UNARY_OPS for c in tail):
            return [head] + list(tail)
    raise ExprError(f"unsupported operator '{run}'")


def _unescape(body):
    out = []
    i = 0
    while i < len(body):
        c = body[i]
        if c == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            out.append({"n": "\n", "t": "\t", "r": "\r"}.get(nxt, nxt))
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def tokenize(text):
    tokens = []
    pos = 0
    while pos < len(text):
        m = _TOKEN_RE.match(text, pos)
        if not m:
            raise ExprError(f"unexpected character '{text[pos]}' at position {pos}")
        pos = m.end()
        kind = m.lastgroup
        value = m.group(kind)
        if kind == "ws":
            continue
        if kind == "op":
            for op in _split_ops(value):
                tokens.append(("op", op))
            continue
        if kind == "ident" and value in _KEYWORDS:
            tokens.append(("op", _KEYWORDS[value]))
            continue
        tokens.append((kind, value))
    return tokens


class _Parser:
    """Recursive-descent parser producing a tuple-based AST."""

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
            raise ExprError("empty expression")
        node = self.or_expr()
        if self.i != len(self.tokens):
            raise ExprError(f"unexpected token '{self.peek()[1]}'")
        return node

    def _binary(self, ops, sub):
        node = sub()
        while self.peek()[0] == "op" and self.peek()[1] in ops:
            op = self.take()[1]
            node = ("bin", op, node, sub())
        return node

    def or_expr(self):
        return self._binary({"||"}, self.and_expr)

    def and_expr(self):
        return self._binary({"&&"}, self.not_expr)

    def not_expr(self):
        if self.peek() == ("op", "!"):
            self.take()
            return ("not", self.not_expr())
        return self.comparison()

    def comparison(self):
        node = self.additive()
        kind, value = self.peek()
        if kind == "op" and value in _CMP_OPS:
            self.take()
            node = ("bin", value, node, self.additive())
        return node

    def additive(self):
        return self._binary({"+", "-"}, self.multiplicative)

    def multiplicative(self):
        return self._binary({"*", "/"}, self.unary)

    def unary(self):
        if self.peek() == ("op", "-"):
            self.take()
            return ("neg", self.unary())
        if self.peek() == ("op", "!"):
            self.take()
            return ("not", self.unary())
        return self.primary()

    def primary(self):
        kind, value = self.take()
        if kind == "num":
            if any(c in value for c in ".eE"):
                return ("lit", float(value))
            return ("lit", int(value))
        if kind == "str":
            return ("lit", _unescape(value[1:-1]))
        if kind == "ident":
            if value in _LITERALS:
                return ("lit", _LITERALS[value])
            if value == PARAMS_NAME:
                if self.peek()[0] != "dot":
                    raise ExprError("'params' requires member access (params.key)")
                self.take()
                mkind, member = self.take()
                if mkind != "ident":
                    raise ExprError("expected parameter name after 'params.'")
                return ("param", member)
            return ("var", value)
        if kind == "lparen":
            node = self.or_expr()
            if self.take()[0] != "rparen":
                raise ExprError("missing closing parenthesis")
            return node
        if kind is None:
            raise ExprError("unexpected end of expression")
        raise ExprError(f"unexpected token '{value}'")


PARAMS_NAME = "params"


def parse_expr(text, path):
    try:
        return _Parser(tokenize(text)).parse()
    except ExprError as exc:
        msg = str(exc)
        if not msg.startswith("unsupported operator"):
            msg = f"invalid expression: {msg}"
        raise ETLError("BAD_EXPR", f"ETL_ERROR: {msg}", path)


def validate_expr(text, path):
    parse_expr(text, path)


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _type_class(v):
    if _is_num(v):
        return "number"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    if isinstance(v, dict):
        return "object"
    return "null"


def _truthy(v):
    if v is None or v is False:
        return False
    return bool(v)


def _tidy(n):
    if isinstance(n, float) and (n != n or n in (float("inf"), float("-inf"))):
        return None
    if isinstance(n, float) and n.is_integer() and abs(n) < 2 ** 53:
        return int(n)
    return n


class _EvalError(Exception):
    pass


def _arith(op, a, b):
    if a is None or b is None:
        return None
    if not (_is_num(a) and _is_num(b)):
        raise _EvalError(
            f"operator '{op}' not supported for {_type_class(a)} and {_type_class(b)}"
        )
    if op == "+":
        return _tidy(a + b)
    if op == "-":
        return _tidy(a - b)
    if op == "*":
        return _tidy(a * b)
    if b == 0:
        return None
    return _tidy(a / b)


def _compare(op, a, b):
    if a is None or b is None:
        return False
    ta, tb = _type_class(a), _type_class(b)
    if ta != tb:
        return False
    if op == "==":
        return a == b
    if op == "!=":
        return a != b
    if ta not in ("number", "string"):
        return False
    if op == "<":
        return a < b
    if op == "<=":
        return a <= b
    if op == ">":
        return a > b
    return a >= b


def evaluate(node, row, params=None):
    kind = node[0]
    if kind == "lit":
        return node[1]
    if kind == "param":
        return (params or {}).get(node[1])
    if kind == "var":
        return row.get(node[1])
    if kind == "not":
        return not _truthy(evaluate(node[1], row, params))
    if kind == "neg":
        v = evaluate(node[1], row, params)
        if v is None:
            return None
        if not _is_num(v):
            raise _EvalError(f"unary '-' not supported for {_type_class(v)}")
        return -v
    op, left, right = node[1], node[2], node[3]
    if op == "&&":
        return _truthy(evaluate(left, row, params)) and _truthy(evaluate(right, row, params))
    if op == "||":
        return _truthy(evaluate(left, row, params)) or _truthy(evaluate(right, row, params))
    a = evaluate(left, row, params)
    b = evaluate(right, row, params)
    if op in _CMP_OPS:
        return _compare(op, a, b)
    return _arith(op, a, b)


def _eval_at(node, row, path, params=None):
    try:
        return evaluate(node, row, params)
    except _EvalError as exc:
        raise ETLError("EXECUTION_FAILED", f"ETL_ERROR: {exc}", path)
    except (OverflowError, RecursionError) as exc:
        raise ETLError("EXECUTION_FAILED", f"ETL_ERROR: evaluation failed: {exc}", path)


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


def _norm_branch(step, base):
    branches = _require(step, "branches", base)
    bpath = f"{base}.branches"
    if not isinstance(branches, list):
        raise schema_error("ETL_ERROR: 'branches' must be an array", bpath)
    if not branches:
        raise ETLError("MALFORMED_STEP", "ETL_ERROR: 'branches' must not be empty", bpath)
    prepared = []
    for j, br in enumerate(branches):
        bbase = f"{bpath}[{j}]"
        if not isinstance(br, dict):
            raise schema_error("ETL_ERROR: branch must be an object", bbase)
        entry = {}
        if "id" in br and br["id"] is not None:
            if not isinstance(br["id"], str):
                raise schema_error("ETL_ERROR: branch 'id' must be a string", f"{bbase}.id")
            entry["id"] = br["id"]
        when = _trimmed_string(br, "when", bbase)
        if when.lower() == "otherwise":
            when = "otherwise"
        entry["when"] = when
        steps = _require(br, "steps", bbase)
        if not isinstance(steps, list):
            raise schema_error("ETL_ERROR: branch 'steps' must be an array", f"{bbase}.steps")
        prepared.append((entry, steps, bbase))
    otherwise = [j for j, (e, _, _) in enumerate(prepared) if e["when"] == "otherwise"]
    if len(otherwise) > 1:
        raise ETLError(
            "MALFORMED_STEP", "ETL_ERROR: at most one 'otherwise' branch is allowed", bpath
        )
    if otherwise and otherwise[0] != len(prepared) - 1:
        raise ETLError(
            "MALFORMED_STEP", "ETL_ERROR: 'otherwise' branch must be last", bpath
        )
    out = []
    for entry, steps, bbase in prepared:
        if entry["when"] != "otherwise":
            validate_expr(entry["when"], f"{bbase}.when")
        entry["steps"] = [
            normalize_step(sub, f"{bbase}.steps[{k}]") for k, sub in enumerate(steps)
        ]
        out.append(entry)
    merge = step.get("merge")
    mpath = f"{base}.merge"
    if merge is None:
        merge = {}
    if not isinstance(merge, dict):
        raise schema_error("ETL_ERROR: 'merge' must be an object", mpath)
    strategy = merge.get("strategy", "concat")
    if strategy is None:
        strategy = "concat"
    if not isinstance(strategy, str):
        raise schema_error("ETL_ERROR: 'merge.strategy' must be a string", f"{mpath}.strategy")
    strategy = strategy.strip().lower()
    if strategy != "concat":
        raise schema_error(
            f"ETL_ERROR: unsupported merge strategy '{strategy}'", f"{mpath}.strategy"
        )
    return {"branches": out, "merge": {"strategy": "concat"}}


_OPS["branch"] = _norm_branch


# --------------------------------------------------------------- sub-pipelines

_DEF_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class DefRegistry:
    """Holds raw top-level `defs` and lazily normalizes them on first call,
    detecting unknown names and recursive call chains."""

    def __init__(self, raw):
        self.raw = raw
        self.normalized = {}
        self.active = []

    def resolve(self, name, call_path):
        if name in self.active:
            chain = " -> ".join(self.active + [name])
            raise ETLError(
                "RECURSION_FORBIDDEN",
                f"ETL_ERROR: recursive call to '{name}' ({chain})",
                call_path,
            )
        if name in self.normalized:
            return self.normalized[name]
        if name not in self.raw:
            raise ETLError(
                "UNKNOWN_DEF", f"ETL_ERROR: unknown definition '{name}'", call_path
            )
        base = f"defs[{name}]"
        body = self.raw[name]
        if not isinstance(body, dict):
            raise schema_error("ETL_ERROR: definition must be an object", base)
        steps = _require(body, "steps", base)
        if not isinstance(steps, list):
            raise schema_error("ETL_ERROR: 'steps' must be an array", f"{base}.steps")
        self.active.append(name)
        try:
            out = [normalize_step(st, f"{base}.steps[{k}]") for k, st in enumerate(steps)]
        finally:
            self.active.pop()
        self.normalized[name] = out
        return out


_DEFS = DefRegistry({})


def _valid_param_value(v):
    if isinstance(v, dict):
        return False
    if isinstance(v, list):
        return all(_valid_param_value(x) for x in v)
    return True


def _norm_call(step, base):
    name = _require(step, "name", base)
    npath = f"{base}.name"
    if not isinstance(name, str):
        raise schema_error("ETL_ERROR: 'name' must be a string", npath)
    if not _DEF_NAME_RE.match(name):
        raise schema_error(f"ETL_ERROR: invalid definition name '{name}'", npath)
    params = step.get("params")
    ppath = f"{base}.params"
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise schema_error("ETL_ERROR: 'params' must be an object", ppath)
    for key, value in params.items():
        if not _valid_param_value(value):
            raise schema_error(
                "ETL_ERROR: param values must be scalars or arrays (no nested objects)",
                f"{ppath}.{key}",
            )
    _DEFS.resolve(name, npath)
    return {"name": name, "params": dict(params)}


_OPS["call"] = _norm_call


def normalize_step(step, base):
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
    if op == "call":
        name = step["name"]
        for k, sub in enumerate(_DEFS.normalized[name]):
            columns = apply_schema(sub, columns, f"defs[{name}].steps[{k}]")
        return columns
    if op == "branch":
        outputs = []
        for j, br in enumerate(step["branches"]):
            cols = None if columns is None else list(columns)
            for k, sub in enumerate(br["steps"]):
                cols = apply_schema(sub, cols, f"{base}.branches[{j}].steps[{k}]")
            outputs.append(cols)
        if columns is None or any(c is None for c in outputs):
            return None
        merged = []
        for cols in outputs:
            for c in cols:
                if c not in merged:
                    merged.append(c)
        return merged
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


def normalize_request(request):
    if not isinstance(request, dict):
        raise schema_error("ETL_ERROR: request must be a JSON object", "")
    use_compose = "compose" in request
    if use_compose:
        pipeline = request.get("pipeline")
        if isinstance(pipeline, dict) and "steps" in pipeline:
            raise schema_error(
                "ETL_ERROR: 'compose' and 'pipeline.steps' are mutually exclusive",
                "compose",
            )
        if not isinstance(request["compose"], list):
            raise schema_error("ETL_ERROR: 'compose' must be an array", "compose")
    else:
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
    raw_defs = request.get("defs")
    if raw_defs is None:
        raw_defs = {}
    if not isinstance(raw_defs, dict):
        raise schema_error("ETL_ERROR: 'defs' must be an object", "defs")
    global _DEFS
    _DEFS = DefRegistry(raw_defs)
    if use_compose:
        fragments = _compose_fragments(request)
    else:
        fragments = [(steps, "pipeline.steps", {})]
    normalized = []
    segments = []
    for raw_steps, prefix, params in fragments:
        seg = []
        for i, step in enumerate(raw_steps):
            norm = normalize_step(step, f"{prefix}[{i}]")
            columns = apply_schema(norm, columns, f"{prefix}[{i}]")
            seg.append(norm)
        normalized.extend(seg)
        segments.append((seg, prefix, params))
    return normalized, dataset, segments


def _compose_fragments(request):
    """Resolve `compose` items into (raw_steps, path_prefix, params) fragments."""
    library = request.get("library")
    if library is None:
        library = {}
    if not isinstance(library, dict):
        raise schema_error("ETL_ERROR: 'library' must be an object", "library")
    fragments = []
    for i, item in enumerate(request["compose"]):
        base = f"compose[{i}]"
        if not isinstance(item, dict):
            raise schema_error("ETL_ERROR: compose item must be an object", base)
        has_ref, has_steps = "ref" in item, "steps" in item
        if has_ref == has_steps:
            raise schema_error(
                "ETL_ERROR: compose item requires exactly one of 'ref' or 'steps'", base
            )
        if has_steps:
            steps = item["steps"]
            if not isinstance(steps, list):
                raise schema_error("ETL_ERROR: 'steps' must be an array", f"{base}.steps")
            fragments.append((steps, f"{base}.steps", {}))
            continue
        ref = item["ref"]
        rpath = f"{base}.ref"
        if not isinstance(ref, str) or ref.count(":") != 1:
            raise schema_error("ETL_ERROR: 'ref' must be a string of the form 'ns:name'", rpath)
        ns, name = ref.split(":")
        if not ns or not name:
            raise schema_error("ETL_ERROR: 'ref' must be a string of the form 'ns:name'", rpath)
        params = item.get("params")
        ppath = f"{base}.params"
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise schema_error("ETL_ERROR: 'params' must be an object", ppath)
        entry = library.get(ns)
        if entry is None:
            raise ETLError("UNKNOWN_NAMESPACE", f"ETL_ERROR: unknown namespace '{ns}'", rpath)
        nsbase = f"library.{ns}"
        if not isinstance(entry, dict):
            raise schema_error("ETL_ERROR: namespace must be an object", nsbase)
        defs = entry.get("defs")
        if defs is None:
            defs = {}
        if not isinstance(defs, dict):
            raise schema_error("ETL_ERROR: 'defs' must be an object", f"{nsbase}.defs")
        if name not in defs:
            raise ETLError(
                "UNKNOWN_LIB_REF", f"ETL_ERROR: unknown library reference '{ref}'", rpath
            )
        dbase = f"{nsbase}.defs.{name}"
        body = defs[name]
        if not isinstance(body, dict):
            raise schema_error("ETL_ERROR: definition must be an object", dbase)
        steps = _require(body, "steps", dbase)
        if not isinstance(steps, list):
            raise schema_error("ETL_ERROR: 'steps' must be an array", f"{dbase}.steps")
        fragments.append((steps, f"{dbase}.steps", dict(params)))
    return fragments


def process(request, execute=False):
    normalized, dataset, segments = normalize_request(request)
    if not execute:
        return {"status": "ok", "normalized": {"steps": normalized}}
    data = execute_pipeline(segments, dataset)
    return {
        "status": "ok",
        "data": data,
        "metrics": {"rows_in": len(dataset), "rows_out": len(data)},
    }


# --------------------------------------------------------------- execution


def _missing_column(name, path):
    return ETLError(
        "MISSING_COLUMN", f"ETL_ERROR: column '{name}' not found in row", path
    )


def _exec_select(step, rows, base, params):
    columns = step["columns"]
    out = []
    for row in rows:
        for j, col in enumerate(columns):
            if col not in row:
                raise _missing_column(col, f"{base}.columns[{j}]")
        out.append({col: row[col] for col in columns})
    return out


def _exec_filter(step, rows, base, params):
    path = f"{base}.where"
    node = parse_expr(step["where"], path)
    return [row for row in rows if _truthy(_eval_at(node, row, path, params))]


def _exec_map(step, rows, base, params):
    path = f"{base}.expr"
    node = parse_expr(step["expr"], path)
    target = step["as"]
    out = []
    for row in rows:
        value = _eval_at(node, row, path, params)
        new = dict(row)
        new[target] = value
        out.append(new)
    return out


def _exec_rename(step, rows, base, params):
    mapping = step["mapping"]
    out = []
    for row in rows:
        for src, dst in mapping.items():
            if src not in row:
                raise _missing_column(src, f"{base}.mapping.{src}")
            if src == dst:
                continue
            new = {}
            for key, value in row.items():
                if key == src:
                    new[dst] = value
                elif key != dst:
                    new[key] = value
            row = new
        out.append(row)
    return out


def _exec_limit(step, rows, base, params):
    return rows[: step["n"]]


_EXECUTORS = {
    "select": _exec_select,
    "filter": _exec_filter,
    "map": _exec_map,
    "rename": _exec_rename,
    "limit": _exec_limit,
}


def _exec_branch(step, rows, base, params):
    branches = step["branches"]
    conds = []
    for j, br in enumerate(branches):
        path = f"{base}.branches[{j}].when"
        node = None if br["when"] == "otherwise" else parse_expr(br["when"], path)
        conds.append((node, path))
    buckets = [[] for _ in branches]
    for row in rows:
        for j, (node, path) in enumerate(conds):
            if node is None or _truthy(_eval_at(node, row, path, params)):
                buckets[j].append(row)
                break
    out = []
    for j, br in enumerate(branches):
        out.extend(
            run_steps(br["steps"], buckets[j], f"{base}.branches[{j}].steps", params)
        )
    return out


_EXECUTORS["branch"] = _exec_branch


def _exec_call(step, rows, base, params):
    name = step["name"]
    return run_steps(_DEFS.normalized[name], rows, f"defs[{name}].steps", step["params"])


_EXECUTORS["call"] = _exec_call


def run_steps(steps, rows, prefix, params=None):
    for i, step in enumerate(steps):
        rows = _EXECUTORS[step["op"]](step, rows, f"{prefix}[{i}]", params or {})
    return rows


def execute_pipeline(segments, dataset):
    rows = [dict(row) for row in dataset]
    for steps, prefix, params in segments:
        rows = run_steps(steps, rows, prefix, params)
    return rows


# --------------------------------------------------------------- CLI

_TRUE = {"true", "1", "yes", "on"}
_FALSE = {"false", "0", "no", "off"}


def parse_args(argv):
    execute = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--execute":
            if i + 1 < len(argv) and argv[i + 1].lower() in _TRUE | _FALSE:
                execute = argv[i + 1].lower() in _TRUE
                i += 1
            else:
                execute = True
        elif arg.startswith("--execute="):
            execute = arg.split("=", 1)[1].strip().lower() in _TRUE
        i += 1
    return execute


def main(argv=None):
    execute = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        raw = sys.stdin.read()
        try:
            request = json.loads(raw)
        except (json.JSONDecodeError, ValueError) as exc:
            raise schema_error(f"ETL_ERROR: invalid JSON input: {exc}", "")
        response = process(request, execute)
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
