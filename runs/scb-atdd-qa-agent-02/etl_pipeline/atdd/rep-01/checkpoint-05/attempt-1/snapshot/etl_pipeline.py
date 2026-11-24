#!/usr/bin/env python3
"""ETL pipeline specification parser / normalizer.

Reads a JSON request from STDIN, validates and normalizes the pipeline,
and writes a JSON response to STDOUT. Exit code 0 on success, 1 on error.
"""
import argparse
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
# Expression language (tokenizer + recursive-descent parser + evaluator)
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<number>(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?)
  | (?P<string>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
  | (?P<member>params\s*\.\s*[A-Za-z_][A-Za-z0-9_]*)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op>[+\-*/<>=!&|^%~?:@$\#.,;]+)
  | (?P<lparen>\()
  | (?P<rparen>\))
    """,
    re.VERBOSE,
)

_BINARY_OPS = {"==", "!=", "<", "<=", ">", ">=", "&&", "||", "+", "-", "*", "/"}
_PREFIX_OPS = {"-", "!"}
_ALL_OPS = _BINARY_OPS | _PREFIX_OPS
_KEYWORDS = {"and", "or", "not"}
_LITERAL_WORDS = {"true": True, "false": False, "null": None}


class _ExprSyntaxError(Exception):
    pass


def _split_operator_run(run):
    """Split a run of operator characters into known operators.

    A run is valid if it is a single known operator, or a known operator
    followed only by prefix operators ('-' / '!'), e.g. "*-" or ">=!".
    Anything else is reported as an unsupported operator.
    """
    if run in _ALL_OPS:
        return [run]
    for size in (2, 1):
        head, rest = run[:size], run[size:]
        if head in _ALL_OPS and rest and all(c in _PREFIX_OPS for c in rest):
            return [head] + list(rest)
    raise _ExprSyntaxError(f"unsupported operator '{run}'")


_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'", "/": "/"}


def _unescape(body):
    out = []
    i = 0
    while i < len(body):
        c = body[i]
        if c == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            out.append(_ESCAPES.get(nxt, nxt))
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
            for op in _split_operator_run(value):
                tokens.append(("op", op))
            continue
        if kind == "member":
            tokens.append(("member", value.split(".", 1)[1].strip()))
            continue
        if kind == "ident":
            low = value.lower()
            if low in _KEYWORDS:
                kind, value = "kw", low
        tokens.append((kind, value))
    return tokens


_COMPARISONS = (">", ">=", "<", "<=", "==", "!=")


class _Parser:
    """Builds a small AST of tuples:
    ("lit", v) | ("var", name) | ("not", e) | ("neg", e) | ("and", a, b)
    | ("or", a, b) | ("bin", op, a, b)
    """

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
            raise _ExprSyntaxError("empty expression")
        node = self.or_expr()
        if self.i < len(self.tokens):
            raise _ExprSyntaxError(f"unexpected token {self.peek()[1]!r}")
        return node

    def _is(self, *alts):
        return self.peek() in alts

    def or_expr(self):
        node = self.and_expr()
        while self._is(("kw", "or"), ("op", "||")):
            self.take()
            node = ("or", node, self.and_expr())
        return node

    def and_expr(self):
        node = self.not_expr()
        while self._is(("kw", "and"), ("op", "&&")):
            self.take()
            node = ("and", node, self.not_expr())
        return node

    def not_expr(self):
        if self.peek() == ("kw", "not"):
            self.take()
            return ("not", self.not_expr())
        return self.comparison()

    def comparison(self):
        node = self.additive()
        kind, value = self.peek()
        if kind == "op" and value in _COMPARISONS:
            self.take()
            node = ("bin", value, node, self.additive())
            kind, value = self.peek()
            if kind == "op" and value in _COMPARISONS:
                raise _ExprSyntaxError("chained comparisons are not supported")
        return node

    def additive(self):
        node = self.multiplicative()
        while self.peek()[0] == "op" and self.peek()[1] in ("+", "-"):
            op = self.take()[1]
            node = ("bin", op, node, self.multiplicative())
        return node

    def multiplicative(self):
        node = self.unary()
        while self.peek()[0] == "op" and self.peek()[1] in ("*", "/"):
            op = self.take()[1]
            node = ("bin", op, node, self.unary())
        return node

    def unary(self):
        kind, value = self.peek()
        if kind == "op" and value in ("-", "!"):
            self.take()
            nk, nv = self.peek()
            if nk == "op" and nv not in ("-", "!"):
                raise _ExprSyntaxError(f"unexpected operator {nv!r}")
            operand = self.unary()
            return ("neg", operand) if value == "-" else ("not", operand)
        return self.primary()

    def primary(self):
        kind, value = self.take()
        if kind == "number":
            if re.fullmatch(r"\d+", value):
                return ("lit", int(value))
            return ("lit", float(value))
        if kind == "string":
            return ("lit", _unescape(value[1:-1]))
        if kind == "ident":
            if value in _LITERAL_WORDS:
                return ("lit", _LITERAL_WORDS[value])
            if value == "params":
                raise _ExprSyntaxError("'params' is reserved; use 'params.<key>'")
            return ("var", value)
        if kind == "member":
            return ("param", value)
        if kind == "lparen":
            node = self.or_expr()
            k, _ = self.take()
            if k != "rparen":
                raise _ExprSyntaxError("missing closing parenthesis")
            return node
        if kind is None:
            raise _ExprSyntaxError("unexpected end of expression")
        raise _ExprSyntaxError(f"unexpected token {value!r}")


def compile_expression(text, path):
    try:
        return _Parser(_tokenize(text)).parse()
    except _ExprSyntaxError as exc:
        msg = str(exc)
        if msg.startswith("unsupported operator"):
            raise ETLError("BAD_EXPR", msg, path)
        raise ETLError("BAD_EXPR", f"invalid expression {text!r}: {msg}", path)


def validate_expression(text, path):
    compile_expression(text, path)


class _EvalError(Exception):
    pass


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _type_class(v):
    if isinstance(v, bool):
        return "bool"
    if _is_number(v):
        return "number"
    if isinstance(v, str):
        return "string"
    return None  # arrays/objects: not comparable


def _truthy(v):
    if v is None or v is False:
        return False
    return bool(v)


def _tidy_number(v):
    if isinstance(v, float) and v.is_integer() and abs(v) < 2 ** 53:
        return int(v)
    return v


def _arith(op, a, b):
    if a is None or b is None:
        return None
    if not (_is_number(a) and _is_number(b)):
        raise _EvalError(f"operator '{op}' requires numeric operands")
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
    if isinstance(r, float) and (r != r or r in (float("inf"), float("-inf"))):
        return None
    return _tidy_number(r)


def _compare(op, a, b):
    if a is None or b is None:
        return False
    ta, tb = _type_class(a), _type_class(b)
    if ta is None or ta != tb:
        return False
    if op == "==":
        return a == b
    if op == "!=":
        return a != b
    if ta == "bool":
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
    if kind == "not":
        return not _truthy(evaluate(node[1], row, params))
    if kind == "neg":
        v = evaluate(node[1], row, params)
        if v is None:
            return None
        if not _is_number(v):
            raise _EvalError("unary '-' requires a numeric operand")
        return -v
    if kind == "and":
        return _truthy(evaluate(node[1], row, params)) and _truthy(evaluate(node[2], row, params))
    if kind == "or":
        return _truthy(evaluate(node[1], row, params)) or _truthy(evaluate(node[2], row, params))
    op, a, b = node[1], evaluate(node[2], row, params), evaluate(node[3], row, params)
    if op in _COMPARISONS:
        return _compare(op, a, b)
    return _arith(op, a, b)


# ---------------------------------------------------------------------------
# Step normalization
# ---------------------------------------------------------------------------

def _require_trimmed_string(step, field, base):
    path = f"{base}.{field}"
    if field not in step:
        raise schema_error(f"missing required field '{field}'", path)
    value = step[field]
    if not isinstance(value, str):
        raise schema_error(f"field '{field}' must be a string", path)
    value = value.strip()
    if not value:
        raise schema_error(f"field '{field}' must not be empty", path)
    return value


def _check_exact_string(value, path, what):
    if not isinstance(value, str):
        raise schema_error(f"{what} must be a string", path)
    if not value.strip():
        raise schema_error(f"{what} must not be empty", path)


def _norm_select(step, base):
    path = f"{base}.columns"
    if "columns" not in step:
        raise schema_error("missing required field 'columns'", path)
    columns = step["columns"]
    if not isinstance(columns, list):
        raise schema_error("field 'columns' must be an array of strings", path)
    for j, col in enumerate(columns):
        _check_exact_string(col, f"{path}[{j}]", "column name")
    return {"columns": list(columns)}


def _norm_filter(step, base):
    where = _require_trimmed_string(step, "where", base)
    validate_expression(where, f"{base}.where")
    return {"where": where}


def _norm_map(step, base):
    as_ = _require_trimmed_string(step, "as", base)
    expr = _require_trimmed_string(step, "expr", base)
    validate_expression(expr, f"{base}.expr")
    return {"as": as_, "expr": expr}


def _norm_rename(step, base):
    if "mapping" in step:
        path = f"{base}.mapping"
        mapping = step["mapping"]
        if not isinstance(mapping, dict):
            raise schema_error("field 'mapping' must be an object", path)
        for key, val in mapping.items():
            _check_exact_string(key, path, "mapping key")
            _check_exact_string(val, f"{path}.{key}", "mapping value")
        return {"mapping": dict(mapping)}
    if "from" in step or "to" in step:
        src = _require_trimmed_string(step, "from", base)
        dst = _require_trimmed_string(step, "to", base)
        return {"mapping": {src: dst}}
    raise schema_error("rename requires 'mapping' or 'from' and 'to'", f"{base}.mapping")


def _norm_limit(step, base):
    path = f"{base}.n"
    if "n" not in step:
        raise schema_error("missing required field 'n'", path)
    n = step["n"]
    if isinstance(n, bool) or not isinstance(n, int):
        raise schema_error("field 'n' must be an integer", path)
    if n < 0:
        raise schema_error("field 'n' must be >= 0", path)
    return {"n": n}


_OPS = {
    "select": _norm_select,
    "filter": _norm_filter,
    "map": _norm_map,
    "rename": _norm_rename,
    "limit": _norm_limit,
}


def _norm_steps(steps, prefix):
    """Normalize a list of steps whose paths are ``{prefix}[i]``."""
    return [normalize_step(step, f"{prefix}[{i}]") for i, step in enumerate(steps)]


def _norm_branch(step, base):
    path = f"{base}.branches"
    if "branches" not in step:
        raise schema_error("missing required field 'branches'", path)
    branches = step["branches"]
    if not isinstance(branches, list):
        raise schema_error("field 'branches' must be an array", path)
    if not branches:
        raise ETLError("MALFORMED_STEP", "field 'branches' must not be empty", path)

    # Shape validation of each branch header first.
    whens = []
    for j, br in enumerate(branches):
        bpath = f"{path}[{j}]"
        if not isinstance(br, dict):
            raise schema_error("branch must be an object", bpath)
        if "id" in br and br["id"] is not None and not isinstance(br["id"], str):
            raise schema_error("field 'id' must be a string", f"{bpath}.id")
        whens.append(_require_trimmed_string(br, "when", bpath))
        if "steps" in br and not isinstance(br["steps"], list):
            raise schema_error("field 'steps' must be an array", f"{bpath}.steps")

    # Placement of the 'otherwise' branch.
    otherwise = [j for j, w in enumerate(whens) if w == "otherwise"]
    if len(otherwise) > 1:
        raise ETLError("MALFORMED_STEP", "at most one 'otherwise' branch is allowed", path)
    if otherwise and otherwise[0] != len(whens) - 1:
        raise ETLError("MALFORMED_STEP", "'otherwise' branch must be last", path)

    out_branches = []
    for j, (br, when) in enumerate(zip(branches, whens)):
        bpath = f"{path}[{j}]"
        if when != "otherwise":
            validate_expression(when, f"{bpath}.when")
        nb = {}
        if br.get("id") is not None:
            nb["id"] = br["id"]
        nb["when"] = when
        nb["steps"] = _norm_steps(br.get("steps", []), f"{bpath}.steps")
        out_branches.append(nb)

    merge = step.get("merge")
    mpath = f"{base}.merge"
    if merge is None:
        merge = {}
    if not isinstance(merge, dict):
        raise schema_error("field 'merge' must be an object", mpath)
    strategy = merge.get("strategy", "concat")
    if strategy is None:
        strategy = "concat"
    if not isinstance(strategy, str):
        raise schema_error("field 'strategy' must be a string", f"{mpath}.strategy")
    strategy = strategy.strip().lower()
    if strategy != "concat":
        raise schema_error(f"unsupported merge strategy '{strategy}'", f"{mpath}.strategy")
    return {"branches": out_branches, "merge": {"strategy": "concat"}}


_OPS["branch"] = _norm_branch

_DEF_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _check_param_value(value, path):
    if isinstance(value, dict):
        raise schema_error("parameter values must not be objects", path)
    if isinstance(value, list):
        for j, item in enumerate(value):
            _check_param_value(item, f"{path}[{j}]")


def _norm_call(step, base):
    npath = f"{base}.name"
    if "name" not in step:
        raise schema_error("missing required field 'name'", npath)
    name = step["name"]
    if not isinstance(name, str):
        raise schema_error("field 'name' must be a string", npath)
    if not _DEF_NAME_RE.fullmatch(name):
        raise schema_error(f"invalid definition name {name!r}", npath)
    ppath = f"{base}.params"
    params = step.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise schema_error("field 'params' must be an object", ppath)
    for key, value in params.items():
        _check_param_value(value, f"{ppath}.{key}")
    return {"name": name, "params": dict(params)}


_OPS["call"] = _norm_call


def normalize_step(step, base):
    if not isinstance(step, dict):
        raise schema_error("step must be an object", base)
    if "op" not in step:
        raise schema_error("missing required field 'op'", f"{base}.op")
    op = step["op"]
    if not isinstance(op, str):
        raise schema_error("field 'op' must be a string", f"{base}.op")
    op = op.strip().lower()
    if not op:
        raise schema_error("field 'op' must not be empty", f"{base}.op")
    handler = _OPS.get(op)
    if handler is None:
        raise ETLError("UNKNOWN_OP", f"unsupported op '{op}'", f"{base}.op")
    fields = handler(step, base)
    out = {"op": op}
    for key in sorted(fields):
        out[key] = fields[key]
    return out


def _parse_defs(request):
    defs = request.get("defs")
    if defs is None:
        return {}
    if not isinstance(defs, dict):
        raise schema_error("field 'defs' must be an object", "defs")
    for name, body in defs.items():
        dpath = f"defs[{name}]"
        if not isinstance(body, dict):
            raise schema_error("definition must be an object", dpath)
        if "steps" not in body:
            raise schema_error("missing required field 'steps'", f"{dpath}.steps")
        if not isinstance(body["steps"], list):
            raise schema_error("field 'steps' must be an array", f"{dpath}.steps")
    return defs


class _Resolver:
    """Normalizes reachable definitions and checks call targets/recursion."""

    def __init__(self, raw_defs):
        self.raw = raw_defs
        self.normalized = {}
        self.stack = []

    def norm_steps(self, steps, prefix):
        out = []
        for i, step in enumerate(steps):
            norm = normalize_step(step, f"{prefix}[{i}]")
            self.resolve(norm, f"{prefix}[{i}]")
            out.append(norm)
        return out

    def resolve(self, norm, base):
        if norm["op"] == "branch":
            for j, br in enumerate(norm["branches"]):
                for k, sub in enumerate(br["steps"]):
                    self.resolve(sub, f"{base}.branches[{j}].steps[{k}]")
        elif norm["op"] == "call":
            name = norm["name"]
            if name not in self.raw:
                raise ETLError("UNKNOWN_DEF", f"unknown definition '{name}'", f"{base}.name")
            if name in self.stack:
                raise ETLError("RECURSION_FORBIDDEN",
                               f"recursive call to definition '{name}'", f"{base}.name")
            if name in self.normalized:
                return
            self.stack.append(name)
            try:
                self.normalized[name] = self.norm_steps(
                    self.raw[name]["steps"], f"defs[{name}].steps")
            finally:
                self.stack.pop()


def _apply_columns(norm, columns, base, defs=None):
    """Check column references of a normalized step against the available
    columns and return the set of columns available after the step."""
    op = norm["op"]
    if op == "branch":
        result = set()
        for j, br in enumerate(norm["branches"]):
            cols = set(columns)
            for k, sub in enumerate(br["steps"]):
                cols = _apply_columns(sub, cols, f"{base}.branches[{j}].steps[{k}]", defs)
            result |= cols
        return result
    if op == "call":
        name = norm["name"]
        cols = set(columns)
        for k, sub in enumerate((defs or {}).get(name, [])):
            cols = _apply_columns(sub, cols, f"defs[{name}].steps[{k}]", defs)
        return cols
    if op == "rename":
        mapping = norm["mapping"]
        for src in mapping:
            if src not in columns:
                raise ETLError(
                    "MISSING_COLUMN",
                    f"rename source column '{src}' not found in dataset",
                    f"{base}.mapping.{src}",
                )
        result = {c for c in columns if c not in mapping}
        result.update(mapping.values())
        return result
    if op == "select":
        return {c for c in norm["columns"] if c in columns}
    if op == "map":
        return columns | {norm["as"]}
    return columns


def _parse_library(request):
    lib = request.get("library")
    if lib is None:
        return {}
    if not isinstance(lib, dict):
        raise schema_error("field 'library' must be an object", "library")
    for ns, body in lib.items():
        npath = f"library.{ns}"
        if not isinstance(body, dict):
            raise schema_error("namespace must be an object", npath)
        defs = body.get("defs", {})
        if not isinstance(defs, dict):
            raise schema_error("field 'defs' must be an object", f"{npath}.defs")
        for name, d in defs.items():
            dpath = f"{npath}.defs.{name}"
            if not isinstance(d, dict):
                raise schema_error("definition must be an object", dpath)
            if "steps" not in d:
                raise schema_error("missing required field 'steps'", f"{dpath}.steps")
            if not isinstance(d["steps"], list):
                raise schema_error("field 'steps' must be an array", f"{dpath}.steps")
    return lib


_REF_RE = re.compile(r"([^:]+):([^:]+)")


def _check_params(params, ppath):
    if params is None:
        return {}
    if not isinstance(params, dict):
        raise schema_error("field 'params' must be an object", ppath)
    for key, value in params.items():
        _check_param_value(value, f"{ppath}.{key}")
    return dict(params)


def _parse_compose(request, resolver):
    """Return a list of segments (normalized_steps, params) in order."""
    compose = request["compose"]
    if not isinstance(compose, list):
        raise schema_error("field 'compose' must be an array", "compose")
    library = _parse_library(request)
    cache = {}
    segments = []
    for i, entry in enumerate(compose):
        base = f"compose[{i}]"
        if not isinstance(entry, dict):
            raise schema_error("compose entry must be an object", base)
        has_ref, has_steps = "ref" in entry, "steps" in entry
        if has_ref and has_steps:
            raise schema_error("compose entry must have either 'ref' or 'steps', not both", base)
        if has_ref:
            r = entry["ref"]
            rpath = f"{base}.ref"
            if not isinstance(r, str):
                raise schema_error("field 'ref' must be a string", rpath)
            m = _REF_RE.fullmatch(r)
            if not m:
                raise schema_error(f"invalid library reference {r!r}; expected 'ns:name'", rpath)
            ns, name = m.group(1), m.group(2)
            params = _check_params(entry.get("params"), f"{base}.params")
            if ns not in library:
                raise ETLError("UNKNOWN_NAMESPACE", f"unknown namespace '{ns}'", rpath)
            defs = library[ns].get("defs", {})
            if name not in defs:
                raise ETLError("UNKNOWN_LIB_REF",
                               f"unknown definition '{name}' in namespace '{ns}'", rpath)
            key = (ns, name)
            prefix = f"library.{ns}.defs.{name}.steps"
            if key not in cache:
                cache[key] = resolver.norm_steps(defs[name]["steps"], prefix)
            segments.append((cache[key], params, prefix))
        elif has_steps:
            steps = entry["steps"]
            spath = f"{base}.steps"
            if not isinstance(steps, list):
                raise schema_error("field 'steps' must be an array", spath)
            segments.append((resolver.norm_steps(steps, spath), None, spath))
        else:
            raise schema_error("compose entry requires 'ref' or 'steps'", base)
    return segments


def _check_dataset(request):
    if "dataset" not in request:
        raise schema_error("missing required field 'dataset'", "dataset")
    dataset = request["dataset"]
    if not isinstance(dataset, list):
        raise schema_error("field 'dataset' must be an array", "dataset")
    for i, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_error("dataset rows must be objects", f"dataset[{i}]")
    return dataset


def _initial_columns(dataset):
    if not dataset:
        return None
    columns = set()
    for row in dataset:
        columns.update(row.keys())
    return columns


def process(request, execute=False):
    if not isinstance(request, dict):
        raise schema_error("request must be a JSON object", "")
    if "compose" in request:
        if "pipeline" in request:
            raise schema_error("'compose' and 'pipeline' are mutually exclusive", "compose")
        resolver = _Resolver(_parse_defs(request))
        segments = _parse_compose(request, resolver)
        dataset = _check_dataset(request)
        if execute:
            rows = [dict(r) for r in dataset]
            for steps, params, prefix in segments:
                ctx = {"defs": resolver.normalized, "params": params}
                rows = _execute_steps(steps, rows, prefix, ctx)
            return {
                "status": "ok",
                "data": rows,
                "metrics": {"rows_in": len(dataset), "rows_out": len(rows)},
            }
        columns = _initial_columns(dataset)
        flat = []
        for steps, _, prefix in segments:
            for k, norm in enumerate(steps):
                flat.append(norm)
                if columns is not None:
                    columns = _apply_columns(norm, columns, f"{prefix}[{k}]",
                                             resolver.normalized)
        return {"status": "ok", "normalized": {"steps": flat}}

    if "pipeline" not in request:
        raise schema_error("missing required field 'pipeline'", "pipeline")
    pipeline = request["pipeline"]
    if not isinstance(pipeline, dict):
        raise schema_error("field 'pipeline' must be an object", "pipeline")
    if "steps" not in pipeline:
        raise schema_error("missing required field 'steps'", "pipeline.steps")
    steps = pipeline["steps"]
    if not isinstance(steps, list):
        raise schema_error("field 'steps' must be an array", "pipeline.steps")

    dataset = _check_dataset(request)
    resolver = _Resolver(_parse_defs(request))

    if execute:
        normalized = resolver.norm_steps(steps, "pipeline.steps")
        data = execute_pipeline(normalized, dataset, resolver.normalized)
        return {
            "status": "ok",
            "data": data,
            "metrics": {"rows_in": len(dataset), "rows_out": len(data)},
        }

    # Track the set of columns available at each step (only when the dataset
    # is non-empty; with an empty dataset there is nothing to check against).
    columns = _initial_columns(dataset)
    normalized = []
    for i, step in enumerate(steps):
        norm = normalize_step(step, f"pipeline.steps[{i}]")
        resolver.resolve(norm, f"pipeline.steps[{i}]")
        normalized.append(norm)
        if columns is not None:
            columns = _apply_columns(norm, columns, f"pipeline.steps[{i}]",
                                     resolver.normalized)
    return {"status": "ok", "normalized": {"steps": normalized}}


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

def _rename_key(row, src, dst):
    """Rename ``src`` to ``dst`` keeping the key position of ``src``."""
    value = row[src]
    out = {}
    for key, val in row.items():
        if key == src:
            out[dst] = value
        elif key != dst:
            out[key] = val
    return out


def _eval_row(node, row, path, params=None):
    try:
        return evaluate(node, row, params)
    except _EvalError as exc:
        raise ETLError("EXECUTION_FAILED", str(exc), path)
    except (OverflowError, RecursionError, TypeError, ValueError) as exc:
        raise ETLError("EXECUTION_FAILED", f"evaluation failed: {exc}", path)


def execute_pipeline(steps, dataset, defs=None):
    ctx = {"defs": defs or {}, "params": None}
    return _execute_steps(steps, [dict(r) for r in dataset], "pipeline.steps", ctx)


def _execute_branch(step, rows, base, ctx):
    branches = step["branches"]
    buckets = [[] for _ in branches]
    conds = []
    for j, br in enumerate(branches):
        if br["when"] == "otherwise":
            conds.append(None)
        else:
            path = f"{base}.branches[{j}].when"
            conds.append((compile_expression(br["when"], path), path))
    for row in rows:
        for j, cond in enumerate(conds):
            if cond is None or _truthy(_eval_row(cond[0], row, cond[1], ctx["params"])):
                buckets[j].append(row)
                break
    out = []
    for j, br in enumerate(branches):
        out.extend(_execute_steps(br["steps"], buckets[j],
                                  f"{base}.branches[{j}].steps", ctx))
    return out


def _execute_steps(steps, rows, prefix, ctx):
    params = ctx["params"]
    for i, step in enumerate(steps):
        base = f"{prefix}[{i}]"
        op = step["op"]
        if op == "branch":
            rows = _execute_branch(step, rows, base, ctx)
        elif op == "call":
            name = step["name"]
            sub = {"defs": ctx["defs"], "params": step["params"]}
            rows = _execute_steps(ctx["defs"][name], rows, f"defs[{name}].steps", sub)
        elif op == "select":
            cols = step["columns"]
            out = []
            for row in rows:
                for j, col in enumerate(cols):
                    if col not in row:
                        raise ETLError("MISSING_COLUMN",
                                       f"column '{col}' not found in row",
                                       f"{base}.columns[{j}]")
                out.append({col: row[col] for col in cols})
            rows = out
        elif op == "filter":
            path = f"{base}.where"
            node = compile_expression(step["where"], path)
            rows = [row for row in rows if _truthy(_eval_row(node, row, path, params))]
        elif op == "map":
            path = f"{base}.expr"
            node = compile_expression(step["expr"], path)
            target = step["as"]
            for row in rows:
                row[target] = _eval_row(node, row, path, params)
        elif op == "rename":
            out = []
            for row in rows:
                for src, dst in step["mapping"].items():
                    if src not in row:
                        raise ETLError("MISSING_COLUMN",
                                       f"column '{src}' not found in row",
                                       f"{base}.mapping.{src}")
                    row = _rename_key(row, src, dst)
                out.append(row)
            rows = out
        elif op == "limit":
            rows = rows[: step["n"]]
        else:  # pragma: no cover - normalize_step rejects unknown ops
            raise ETLError("EXECUTION_FAILED", f"unsupported op '{op}'", f"{base}.op")
    return rows


def _parse_bool_flag(value):
    low = str(value).strip().lower()
    if low in ("1", "true", "yes", "on"):
        return True
    if low in ("0", "false", "no", "off"):
        return False
    raise argparse.ArgumentTypeError(f"invalid boolean value: {value!r}")


def parse_args(argv):
    parser = argparse.ArgumentParser(description="ETL pipeline normalizer/executor")
    parser.add_argument("--execute", nargs="?", const=True, default=False,
                        type=_parse_bool_flag,
                        help="execute the pipeline (default: false)")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(sys.argv[1:] if argv is None else argv)
    raw = sys.stdin.read()
    try:
        try:
            request = json.loads(raw)
        except ValueError as exc:
            raise schema_error(f"invalid JSON input: {exc}", "")
        result = process(request, execute=args.execute)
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
