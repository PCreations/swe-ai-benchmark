#!/usr/bin/env python3
"""ETL pipeline tool.

Reads a request from STDIN, validates and normalizes the pipeline and, with
``--execute``, runs it over the in-memory dataset.
"""
import json
import math
import re
import sys

SUPPORTED_OPS = ("select", "filter", "map", "rename", "limit", "branch", "call")
PARAMS = "params"
_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
OTHERWISE = "otherwise"
MERGE_STRATEGIES = ("concat",)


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
  | (?P<member>params\s*\.\s*[A-Za-z_][A-Za-z0-9_]*)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op>[*/+\-=!<>&|^%~?:@$#]+)
  | (?P<lparen>\()
  | (?P<rparen>\))
    """,
    re.VERBOSE,
)

_BINARY_OPS = {"*", "/", "+", "-", "==", "!=", "<", "<=", ">", ">=", "&&", "||"}
_UNARY_OPS = {"-", "+", "!"}
_KNOWN_OPS = _BINARY_OPS | _UNARY_OPS
_WORD_OPS = {"and": "&&", "or": "||", "not": "not"}
_LITERALS = {"true": True, "false": False, "null": None}
_COMPARISON = {">", ">=", "<", "<=", "==", "!="}


class _ExprSyntaxError(Exception):
    pass


class _UnsupportedOperator(Exception):
    def __init__(self, op):
        super().__init__(op)
        self.op = op


def _split_op_run(run):
    """Split a run of operator characters into known operators.

    A run is accepted if it is a single known operator, or a known operator
    followed only by unary operators (e.g. ``>=-`` or ``!!``)."""
    if run in _KNOWN_OPS:
        return [run]
    for size in (2, 1):
        head, rest = run[:size], run[size:]
        if head in _KNOWN_OPS and rest and all(c in _UNARY_OPS for c in rest):
            return [head] + list(rest)
    raise _UnsupportedOperator(run)


def _unescape(body):
    out = []
    i = 0
    escapes = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'", "/": "/"}
    while i < len(body):
        c = body[i]
        if c == "\\" and i + 1 < len(body):
            out.append(escapes.get(body[i + 1], body[i + 1]))
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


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
        if kind == "op":
            for op in _split_op_run(value):
                tokens.append(("op", op))
            continue
        if kind == "member":
            tokens.append(("member", value.split(".", 1)[1].strip()))
            continue
        if kind == "ident":
            if value in _WORD_OPS:
                tokens.append(("op", _WORD_OPS[value]))
                continue
            if value in _LITERALS:
                tokens.append(("lit", _LITERALS[value]))
                continue
        if kind == "num":
            num = float(value) if any(c in value for c in ".eE") else int(value)
            tokens.append(("lit", num))
            continue
        if kind == "str":
            tokens.append(("lit", _unescape(value[1:-1])))
            continue
        tokens.append((kind, value))
    return tokens


# AST nodes are tuples:
#   ("lit", value) | ("var", name) | ("unary", op, node)
#   | ("bin", op, left, right)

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
        node = self.or_expr()
        if self.i != len(self.tokens):
            raise _ExprSyntaxError(f"unexpected token {self.peek()[1]!r}")
        return node

    def _binary_level(self, ops, sub):
        node = sub()
        while True:
            op = self.accept("op", ops)
            if op is None:
                return node
            node = ("bin", op, node, sub())

    def or_expr(self):
        return self._binary_level({"||"}, self.and_expr)

    def and_expr(self):
        return self._binary_level({"&&"}, self.not_expr)

    def not_expr(self):
        # The `not` keyword (checkpoint 1 syntax) has low precedence, unlike
        # the `!` operator which binds tightest.
        if self.accept("op", {"not"}):
            return ("unary", "!", self.not_expr())
        return self.equality()

    def equality(self):
        return self._binary_level({"==", "!="}, self.relational)

    def relational(self):
        return self._binary_level({"<", "<=", ">", ">="}, self.additive)

    def additive(self):
        return self._binary_level({"+", "-"}, self.multiplicative)

    def multiplicative(self):
        return self._binary_level({"*", "/"}, self.unary)

    def unary(self):
        op = self.accept("op", _UNARY_OPS)
        if op is not None:
            return ("unary", op, self.unary())
        return self.primary()

    def primary(self):
        k, v = self.peek()
        if k == "lit":
            self.i += 1
            return ("lit", v)
        if k == "member":
            self.i += 1
            return ("param", v)
        if k == "ident":
            self.i += 1
            if v == PARAMS:
                # `params` is reserved; a bare reference yields nothing.
                return ("lit", None)
            return ("var", v)
        if k == "lparen":
            self.i += 1
            node = self.or_expr()
            if not self.accept("rparen"):
                raise _ExprSyntaxError("missing closing parenthesis")
            return node
        if k is None:
            raise _ExprSyntaxError("unexpected end of expression")
        raise _ExprSyntaxError(f"unexpected token {v!r}")


def compile_expression(text, path):
    try:
        return _Parser(_tokenize(text)).parse()
    except _UnsupportedOperator as exc:
        raise ETLError("BAD_EXPR", f"unsupported operator '{exc.op}'", path)
    except _ExprSyntaxError as exc:
        raise ETLError("BAD_EXPR", f"invalid expression {text!r}: {exc}", path)


validate_expression = compile_expression


class _EvalError(Exception):
    pass


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _type_class(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if _is_number(v):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    return "object"


def truthy(v):
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    if _is_number(v):
        return v != 0
    if isinstance(v, (str, list, dict)):
        return len(v) > 0
    return True


def _tidy_number(v):
    if isinstance(v, float):
        if not math.isfinite(v):
            return None
        if v.is_integer() and abs(v) < 2 ** 53:
            return int(v)
    return v


def _arith(op, a, b):
    if a is None or b is None:
        return None
    if not (_is_number(a) and _is_number(b)):
        raise _EvalError(
            f"operator '{op}' requires numbers, got {_type_class(a)} and {_type_class(b)}")
    if op == "+":
        r = a + b
    elif op == "-":
        r = a - b
    elif op == "*":
        r = a * b
    else:
        if b == 0:
            return None
        r = a / b
    return _tidy_number(r)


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
    if kind == "var":
        return row.get(node[1])
    if kind == "param":
        return (params or {}).get(node[1])
    if kind == "unary":
        op, sub = node[1], node[2]
        v = evaluate(sub, row, params)
        if op == "!":
            return not truthy(v)
        if v is None:
            return None
        if not _is_number(v):
            raise _EvalError(f"unary '{op}' requires a number, got {_type_class(v)}")
        return -v if op == "-" else v
    op = node[1]
    if op == "&&":
        return truthy(evaluate(node[2], row, params)) and truthy(evaluate(node[3], row, params))
    if op == "||":
        return truthy(evaluate(node[2], row, params)) or truthy(evaluate(node[3], row, params))
    a = evaluate(node[2], row, params)
    b = evaluate(node[3], row, params)
    if op in _COMPARISON:
        return _compare(op, a, b)
    return _arith(op, a, b)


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
    compile_expression(where, f"{path}.where")
    return {"where": where}


def _norm_map(step, path):
    as_ = _trimmed_string(step, "as", path)
    expr = _trimmed_string(step, "expr", path)
    compile_expression(expr, f"{path}.expr")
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


def _norm_branch_entry(entry, path):
    if not isinstance(entry, dict):
        raise schema_error("branch must be an object", path)
    out = {}
    if "id" in entry:
        if not isinstance(entry["id"], str):
            raise schema_error("field 'id' must be a string", f"{path}.id")
        out["id"] = entry["id"]
    when = _trimmed_string(entry, "when", path)
    if when != OTHERWISE:
        compile_expression(when, f"{path}.when")
    out["when"] = when
    steps = _require(entry, "steps", path)
    spath = f"{path}.steps"
    if not isinstance(steps, list):
        raise schema_error("field 'steps' must be an array", spath)
    out["steps"] = [normalize_step(s, f"{spath}[{k}]") for k, s in enumerate(steps)]
    return out


def _norm_branch(step, path):
    branches = _require(step, "branches", path)
    bpath = f"{path}.branches"
    if not isinstance(branches, list):
        raise schema_error("field 'branches' must be an array", bpath)
    if not branches:
        raise ETLError("MALFORMED_STEP", "field 'branches' must not be empty", bpath)
    normalized = [_norm_branch_entry(b, f"{bpath}[{j}]") for j, b in enumerate(branches)]
    otherwise = [j for j, b in enumerate(normalized) if b["when"] == OTHERWISE]
    if len(otherwise) > 1:
        raise ETLError("MALFORMED_STEP", "at most one 'otherwise' branch is allowed", bpath)
    if otherwise and otherwise[0] != len(normalized) - 1:
        raise ETLError("MALFORMED_STEP", "the 'otherwise' branch must be last", bpath)

    mpath = f"{path}.merge"
    merge = step.get("merge", {"strategy": "concat"})
    if not isinstance(merge, dict):
        raise schema_error("field 'merge' must be an object", mpath)
    strategy = merge.get("strategy", "concat")
    if not isinstance(strategy, str):
        raise schema_error("field 'strategy' must be a string", f"{mpath}.strategy")
    strategy = strategy.strip().lower()
    if strategy not in MERGE_STRATEGIES:
        raise schema_error(f"unsupported merge strategy '{strategy}'", f"{mpath}.strategy")
    return {"branches": normalized, "merge": {"strategy": strategy}}


def _is_scalar(v):
    return v is None or isinstance(v, (bool, int, float, str))


def _norm_call(step, path):
    name = _require(step, "name", path)
    npath = f"{path}.name"
    if not isinstance(name, str):
        raise schema_error("field 'name' must be a string", npath)
    if not _NAME_RE.match(name):
        raise schema_error(f"invalid definition name {name!r}", npath)
    params = _validate_params(step.get("params", {}), f"{path}.params")
    _CTX.defs.resolve(name, npath)
    return {"name": name, "params": params}


def _contains_object(value):
    if isinstance(value, dict):
        return True
    if isinstance(value, list):
        return any(_contains_object(x) for x in value)
    return False


class _Defs:
    """Lazily normalizes top-level definitions and detects recursion."""

    def __init__(self, raw):
        self.raw = raw
        self.done = {}
        self.stack = []

    def resolve(self, name, name_path):
        if name not in self.raw:
            raise ETLError("UNKNOWN_DEF", f"definition '{name}' not found", name_path)
        if name in self.stack:
            raise ETLError("RECURSION_FORBIDDEN",
                           f"recursive call to '{name}' is not allowed", name_path)
        if name in self.done:
            return self.done[name]
        dpath = f"defs[{name}]"
        d = self.raw[name]
        if not isinstance(d, dict):
            raise schema_error("definition must be an object", dpath)
        steps = _require(d, "steps", dpath)
        if not isinstance(steps, list):
            raise schema_error("field 'steps' must be an array", f"{dpath}.steps")
        self.stack.append(name)
        try:
            normalized = [normalize_step(st, f"{dpath}.steps[{k}]")
                          for k, st in enumerate(steps)]
        finally:
            self.stack.pop()
        self.done[name] = normalized
        return normalized


class _Context:
    defs = _Defs({})


_CTX = _Context()


_NORMALIZERS = {
    "call": _norm_call,
    "branch": _norm_branch,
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
    if op == "call":
        name = step["name"]
        return track_steps(_CTX.defs.done[name], set(columns), f"defs[{name}].steps")
    if op == "branch":
        out = set()
        for j, b in enumerate(step["branches"]):
            cols = track_steps(b["steps"], set(columns), f"{path}.branches[{j}].steps")
            if cols is None:
                return None
            out |= cols
        return out
    return columns


def track_steps(steps, columns, prefix):
    for k, step in enumerate(steps):
        columns = _track_columns(step, columns, f"{prefix}[{k}]")
    return columns


# ---------------------------------------------------------------- execution

def _exec_select(step, rows, path, params):
    cols = step["columns"]
    out = []
    for row in rows:
        new = {}
        for j, c in enumerate(cols):
            if c not in row:
                raise ETLError("MISSING_COLUMN", f"column '{c}' not found in row",
                               f"{path}.columns[{j}]")
            new[c] = row[c]
        out.append(new)
    return out


def _eval_or_fail(node, row, path, params=None):
    try:
        return evaluate(node, row, params)
    except _EvalError as exc:
        raise ETLError("EXECUTION_FAILED", str(exc), path)
    except (OverflowError, RecursionError) as exc:
        raise ETLError("EXECUTION_FAILED", f"evaluation failed: {exc}", path)


def _exec_filter(step, rows, path, params):
    epath = f"{path}.where"
    node = compile_expression(step["where"], epath)
    return [row for row in rows if truthy(_eval_or_fail(node, row, epath, params))]


def _exec_map(step, rows, path, params):
    epath = f"{path}.expr"
    node = compile_expression(step["expr"], epath)
    target = step["as"]
    out = []
    for row in rows:
        value = _eval_or_fail(node, row, epath, params)
        new = dict(row)
        new[target] = value
        out.append(new)
    return out


def _exec_rename(step, rows, path, params):
    mapping = step["mapping"]
    out = []
    for row in rows:
        cur = row
        for src, dst in mapping.items():
            if src not in cur:
                raise ETLError("MISSING_COLUMN",
                               f"rename source column '{src}' not found in row",
                               f"{path}.mapping.{src}")
            if src == dst:
                continue
            new = {}
            for k, v in cur.items():
                if k == src:
                    new[dst] = v
                elif k != dst:
                    new[k] = v
            cur = new
        out.append(cur)
    return out


def _exec_limit(step, rows, path, params):
    return rows[: step["n"]]


def _exec_branch(step, rows, path, params):
    branches = step["branches"]
    conds = []
    for j, b in enumerate(branches):
        wpath = f"{path}.branches[{j}].when"
        node = None if b["when"] == OTHERWISE else compile_expression(b["when"], wpath)
        conds.append((node, wpath))
    buckets = [[] for _ in branches]
    for row in rows:
        for j, (node, wpath) in enumerate(conds):
            if node is None or truthy(_eval_or_fail(node, row, wpath, params)):
                buckets[j].append(row)
                break
    out = []
    for j, b in enumerate(branches):
        out.extend(run_steps(b["steps"], buckets[j], f"{path}.branches[{j}].steps", params))
    return out


def _exec_call(step, rows, path, params):
    name = step["name"]
    return run_steps(_CTX.defs.done[name], rows, f"defs[{name}].steps", step["params"])


_EXECUTORS = {
    "call": _exec_call,
    "branch": _exec_branch,
    "select": _exec_select,
    "filter": _exec_filter,
    "map": _exec_map,
    "rename": _exec_rename,
    "limit": _exec_limit,
}


def run_steps(steps, rows, prefix, params=None):
    params = {} if params is None else params
    for i, step in enumerate(steps):
        rows = _EXECUTORS[step["op"]](step, rows, f"{prefix}[{i}]", params)
    return rows


# ---------------------------------------------------------------- request

def _validate_params(params, ppath):
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise schema_error("field 'params' must be an object", ppath)
    for key, value in params.items():
        if isinstance(value, list):
            if _contains_object(value):
                raise schema_error("param arrays must not contain objects", f"{ppath}.{key}")
        elif not _is_scalar(value):
            raise schema_error("param values must be scalars or arrays", f"{ppath}.{key}")
    return dict(params)


def _parse_dataset(request):
    if "dataset" not in request:
        raise schema_error("missing required field 'dataset'", "dataset")
    dataset = request["dataset"]
    if not isinstance(dataset, list):
        raise schema_error("'dataset' must be an array", "dataset")
    for i, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_error("dataset rows must be objects", f"dataset[{i}]")
    return dataset


def _parse_defs(request):
    defs = request.get("defs", {})
    if defs is None:
        defs = {}
    if not isinstance(defs, dict):
        raise schema_error("'defs' must be an object", "defs")
    return defs


def _parse_library(request):
    library = request.get("library", {})
    if library is None:
        library = {}
    if not isinstance(library, dict):
        raise schema_error("'library' must be an object", "library")
    return library


def _normalize_steps(steps, prefix):
    if not isinstance(steps, list):
        raise schema_error("field 'steps' must be an array", prefix)
    return [normalize_step(s, f"{prefix}[{i}]") for i, s in enumerate(steps)]


def _resolve_ref(library, ref, rpath):
    if not isinstance(ref, str):
        raise schema_error("field 'ref' must be a string", rpath)
    parts = ref.split(":")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise schema_error(f"invalid library reference {ref!r}; expected 'ns:name'", rpath)
    ns, name = parts
    if ns not in library:
        raise ETLError("UNKNOWN_NAMESPACE", f"namespace '{ns}' not found in library", rpath)
    nspath = f"library[{ns}]"
    entry = library[ns]
    if not isinstance(entry, dict):
        raise schema_error("namespace must be an object", nspath)
    defs = entry.get("defs", {})
    if defs is None:
        defs = {}
    if not isinstance(defs, dict):
        raise schema_error("field 'defs' must be an object", f"{nspath}.defs")
    if name not in defs:
        raise ETLError("UNKNOWN_LIB_REF",
                       f"definition '{name}' not found in namespace '{ns}'", rpath)
    dpath = f"{nspath}.defs[{name}]"
    d = defs[name]
    if not isinstance(d, dict):
        raise schema_error("definition must be an object", dpath)
    steps = _require(d, "steps", dpath)
    prefix = f"{dpath}.steps"
    return _normalize_steps(steps, prefix), prefix


def _compose_segments(request):
    """Return a list of (normalized_steps, params, path_prefix)."""
    compose = request["compose"]
    if not isinstance(compose, list):
        raise schema_error("'compose' must be an array", "compose")
    library = _parse_library(request)
    segments = []
    for i, item in enumerate(compose):
        ipath = f"compose[{i}]"
        if not isinstance(item, dict):
            raise schema_error("compose entry must be an object", ipath)
        has_ref, has_steps = "ref" in item, "steps" in item
        if has_ref == has_steps:
            raise schema_error("compose entry requires exactly one of 'ref' or 'steps'", ipath)
        if has_ref:
            params = _validate_params(item.get("params", {}), f"{ipath}.params")
            steps, prefix = _resolve_ref(library, item["ref"], f"{ipath}.ref")
            segments.append((steps, params, prefix))
        else:
            prefix = f"{ipath}.steps"
            segments.append((_normalize_steps(item["steps"], prefix), {}, prefix))
    return segments


def _check_pipeline(request):
    if "pipeline" not in request:
        raise schema_error("missing required field 'pipeline'", "pipeline")
    pipeline = request["pipeline"]
    if not isinstance(pipeline, dict):
        raise schema_error("'pipeline' must be an object", "pipeline")
    if "steps" not in pipeline:
        raise schema_error("missing required field 'steps'", "pipeline.steps")
    if not isinstance(pipeline["steps"], list):
        raise schema_error("'steps' must be an array", "pipeline.steps")
    return pipeline["steps"]


def process(request, execute_pipeline=False):
    if not isinstance(request, dict):
        raise schema_error("request must be a JSON object", "")
    use_compose = "compose" in request
    if use_compose:
        pipeline = request.get("pipeline")
        if isinstance(pipeline, dict) and "steps" in pipeline:
            raise schema_error("'compose' and 'pipeline.steps' are mutually exclusive",
                               "compose")
    else:
        pipeline_steps = _check_pipeline(request)
    dataset = _parse_dataset(request)
    _CTX.defs = _Defs(_parse_defs(request))
    if use_compose:
        segments = _compose_segments(request)
    else:
        segments = [(_normalize_steps(pipeline_steps, "pipeline.steps"), {},
                     "pipeline.steps")]
    if execute_pipeline:
        rows = [dict(r) for r in dataset]
        for steps, params, prefix in segments:
            rows = run_steps(steps, rows, prefix, params)
        return {
            "status": "ok",
            "data": rows,
            "metrics": {"rows_in": len(dataset), "rows_out": len(rows)},
        }
    # Columns known from the dataset (union of row keys). With an empty
    # dataset there is nothing to check columns against.
    columns = None
    if dataset:
        columns = set()
        for row in dataset:
            columns.update(row.keys())
    normalized = []
    for steps, _params, prefix in segments:
        columns = track_steps(steps, columns, prefix)
        normalized.extend(steps)
    return {"status": "ok", "normalized": {"steps": normalized}}


_TRUE = {"true", "1", "yes", "on"}
_FALSE = {"false", "0", "no", "off"}


def parse_args(argv):
    execute_flag = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--execute":
            execute_flag = True
            if i + 1 < len(argv) and argv[i + 1].lower() in _TRUE | _FALSE:
                execute_flag = argv[i + 1].lower() in _TRUE
                i += 1
        elif arg.startswith("--execute="):
            execute_flag = arg.split("=", 1)[1].strip().lower() in _TRUE
        i += 1
    return execute_flag


def main(argv=None):
    execute_flag = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        raw = sys.stdin.read()
        try:
            request = json.loads(raw)
        except ValueError as exc:
            raise schema_error(f"invalid JSON input: {exc}", "")
        result = process(request, execute_flag)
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
