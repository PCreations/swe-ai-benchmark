#!/usr/bin/env python3
"""ETL pipeline parser, normalizer and linear executor.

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
# Expression language: tokenizer, parser (to AST) and evaluator
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<number>(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?)
  | (?P<param>params\s*\.\s*[A-Za-z_][A-Za-z0-9_]*)
  | (?P<string>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<symbols>[+\-*/<>=!&|^%~?:.,;@\#$`\\\[\]{}]+)
  | (?P<lparen>\()
  | (?P<rparen>\))
    """,
    re.VERBOSE,
)

_KNOWN_OPS = ["&&", "||", "==", "!=", "<=", ">=", "<", ">", "+", "-", "*", "/", "!"]
_PREFIX_OPS = {"-", "+", "!"}
_KEYWORD_OPS = {"and": "&&", "or": "||", "not": "!"}
_LITERALS = {"true": True, "false": False, "null": None}
_COMPARISONS = {">", ">=", "<", "<=", "==", "!="}


class _BadExpr(Exception):
    pass


def _split_symbols(run):
    """Split a run of operator characters into known operators.

    Only the first operator of the run may be binary; any following ones must
    be prefix (unary) operators. Otherwise the whole run is unsupported.
    """
    ops = []
    pos = 0
    while pos < len(run):
        for op in _KNOWN_OPS:
            if run.startswith(op, pos):
                break
        else:
            raise _BadExpr(f"unsupported operator '{run}'")
        if ops and op not in _PREFIX_OPS:
            raise _BadExpr(f"unsupported operator '{run}'")
        ops.append(op)
        pos += len(op)
    return ops


def _unquote(text):
    if text[0] == '"':
        try:
            return json.loads(text)
        except ValueError:
            pass
    body = text[1:-1]
    return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t", "r": "\r"}.get(m.group(1), m.group(1)), body)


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
        if kind == "symbols":
            for op in _split_symbols(value):
                tokens.append(("op", op))
            continue
        if kind == "param":
            tokens.append(("param", value.split(".", 1)[1].strip()))
            continue
        if kind == "ident":
            if value == "params":
                raise _BadExpr("'params' is reserved; use params.<key>")
            if value in _KEYWORD_OPS:
                tokens.append(("op", _KEYWORD_OPS[value]))
                continue
            if value in _LITERALS:
                tokens.append(("lit", _LITERALS[value]))
                continue
        if kind == "number":
            num = float(value) if any(c in value for c in ".eE") else int(value)
            tokens.append(("lit", num))
            continue
        if kind == "string":
            tokens.append(("lit", _unquote(value)))
            continue
        tokens.append((kind, value))
    return tokens


# AST nodes are tuples: ("lit", v) | ("var", name) | ("unary", op, x) |
# ("bin", op, l, r)

class _Parser:
    def __init__(self, tokens):
        self.tokens = tokens
        self.i = 0

    def peek(self):
        return self.tokens[self.i] if self.i < len(self.tokens) else (None, None)

    def accept_op(self, values):
        k, v = self.peek()
        if k == "op" and v in values:
            self.i += 1
            return v
        return None

    def parse(self):
        if not self.tokens:
            raise _BadExpr("empty expression")
        node = self.parse_or()
        if self.i != len(self.tokens):
            raise _BadExpr(f"unexpected token {self._desc(self.peek())}")
        return node

    @staticmethod
    def _desc(tok):
        kind, value = tok
        if kind == "lit":
            return json.dumps(value)
        return repr(value)

    def _binary_level(self, ops, sub):
        node = sub()
        while True:
            op = self.accept_op(ops)
            if op is None:
                return node
            node = ("bin", op, node, sub())

    def parse_or(self):
        return self._binary_level({"||"}, self.parse_and)

    def parse_and(self):
        return self._binary_level({"&&"}, self.parse_equality)

    def parse_equality(self):
        return self._binary_level({"==", "!="}, self.parse_relational)

    def parse_relational(self):
        return self._binary_level({"<", "<=", ">", ">="}, self.parse_additive)

    def parse_additive(self):
        return self._binary_level({"+", "-"}, self.parse_term)

    def parse_term(self):
        return self._binary_level({"*", "/"}, self.parse_unary)

    def parse_unary(self):
        op = self.accept_op({"!", "-", "+"})
        if op is not None:
            return ("unary", op, self.parse_unary())
        return self.parse_primary()

    def parse_primary(self):
        kind, value = self.peek()
        if kind == "lit":
            self.i += 1
            return ("lit", value)
        if kind == "ident":
            self.i += 1
            return ("var", value)
        if kind == "param":
            self.i += 1
            return ("param", value)
        if kind == "lparen":
            self.i += 1
            node = self.parse_or()
            if self.peek()[0] != "rparen":
                raise _BadExpr("unbalanced parentheses")
            self.i += 1
            return node
        if kind is None:
            raise _BadExpr("unexpected end of expression")
        raise _BadExpr(f"unexpected token {self._desc((kind, value))}")


def compile_expr(text, path):
    try:
        return _Parser(_tokenize(text)).parse()
    except _BadExpr as exc:
        msg = str(exc)
        if not msg.startswith("unsupported operator"):
            msg = f"invalid expression: {msg}"
        raise ETLError("BAD_EXPR", f"ETL_ERROR: {msg}", path)


def validate_expr(text, path):
    compile_expr(text, path)


class _EvalError(Exception):
    pass


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _truthy(v):
    if v is None or v is False:
        return False
    if v is True:
        return True
    return bool(v)


def _type_class(v):
    if isinstance(v, bool):
        return "bool"
    if _is_num(v):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    if isinstance(v, dict):
        return "object"
    return "null"


def _type_name(v):
    return _type_class(v)


def _normalize_number(v):
    if isinstance(v, float) and (v != v or v in (float("inf"), float("-inf"))):
        return None
    return v


def _arith(op, a, b):
    if a is None or b is None:
        return None
    if op == "+" and isinstance(a, str) and isinstance(b, str):
        return a + b
    if not (_is_num(a) and _is_num(b)):
        raise _EvalError(
            f"operator '{op}' not supported for {_type_name(a)} and {_type_name(b)}"
        )
    if op == "+":
        return _normalize_number(a + b)
    if op == "-":
        return _normalize_number(a - b)
    if op == "*":
        return _normalize_number(a * b)
    if b == 0:
        return None
    if isinstance(a, int) and isinstance(b, int) and a % b == 0:
        return a // b
    return _normalize_number(a / b)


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
        op, val = node[1], evaluate(node[2], row, params)
        if op == "!":
            return not _truthy(val)
        if val is None:
            return None
        if not _is_num(val):
            raise _EvalError(f"unary '{op}' not supported for {_type_name(val)}")
        return -val if op == "-" else val
    op = node[1]
    if op == "&&":
        return _truthy(evaluate(node[2], row, params)) and _truthy(evaluate(node[3], row, params))
    if op == "||":
        return _truthy(evaluate(node[2], row, params)) or _truthy(evaluate(node[3], row, params))
    a = evaluate(node[2], row, params)
    b = evaluate(node[3], row, params)
    if op in _COMPARISONS:
        return _compare(op, a, b)
    return _arith(op, a, b)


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


def _norm_branch(step, path):
    branches = _require(step, "branches", path)
    bpath = f"{path}.branches"
    if not isinstance(branches, list):
        raise schema_error("ETL_ERROR: 'branches' must be an array", bpath)
    if not branches:
        raise schema_error("ETL_ERROR: 'branches' must not be empty", bpath)
    shaped = []
    for j, b in enumerate(branches):
        p = f"{bpath}[{j}]"
        if not isinstance(b, dict):
            raise schema_error("ETL_ERROR: branch must be an object", p)
        out = {}
        if "id" in b:
            if not isinstance(b["id"], str):
                raise schema_error("ETL_ERROR: branch 'id' must be a string", f"{p}.id")
            out["id"] = b["id"]
        out["when"] = _trimmed_string(b, "when", p)
        sub = _require(b, "steps", p)
        if not isinstance(sub, list):
            raise schema_error("ETL_ERROR: branch 'steps' must be an array", f"{p}.steps")
        shaped.append((out, sub, p))
    otherwise = [j for j, (o, _, _) in enumerate(shaped) if o["when"] == "otherwise"]
    if len(otherwise) > 1:
        raise ETLError("MALFORMED_STEP", "ETL_ERROR: at most one 'otherwise' branch allowed", bpath)
    if otherwise and otherwise[0] != len(shaped) - 1:
        raise ETLError("MALFORMED_STEP", "ETL_ERROR: 'otherwise' branch must be last", bpath)
    for out, sub, p in shaped:
        if out["when"] != "otherwise":
            validate_expr(out["when"], f"{p}.when")
        out["steps"] = [normalize_step(s, f"{p}.steps[{k}]") for k, s in enumerate(sub)]
    merge = step.get("merge")
    if merge is None:
        merge = {}
    if not isinstance(merge, dict):
        raise schema_error("ETL_ERROR: 'merge' must be an object", f"{path}.merge")
    strategy = merge.get("strategy", "concat")
    if not isinstance(strategy, str):
        raise schema_error("ETL_ERROR: 'merge.strategy' must be a string", f"{path}.merge.strategy")
    if strategy.strip().lower() != "concat":
        raise ETLError(
            "MALFORMED_STEP",
            f"ETL_ERROR: unsupported merge strategy '{strategy}'",
            f"{path}.merge.strategy",
        )
    return {"branches": [o for o, _, _ in shaped], "merge": {"strategy": "concat"}}


_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _check_param_value(value, path):
    if isinstance(value, dict):
        raise schema_error("ETL_ERROR: param values must not be objects", path)
    if isinstance(value, list):
        for j, item in enumerate(value):
            _check_param_value(item, f"{path}[{j}]")


def _norm_call(step, path):
    name = _require(step, "name", path)
    if not isinstance(name, str):
        raise schema_error("ETL_ERROR: field 'name' must be a string", f"{path}.name")
    if not _NAME_RE.match(name):
        raise schema_error(f"ETL_ERROR: invalid definition name '{name}'", f"{path}.name")
    params = step.get("params", {})
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise schema_error("ETL_ERROR: 'params' must be an object", f"{path}.params")
    for k, v in params.items():
        _check_param_value(v, f"{path}.params.{k}")
    return {"name": name, "params": dict(params)}


_OPS = {
    "branch": _norm_branch,
    "call": _norm_call,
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


def _check_dataset(request):
    if "dataset" not in request:
        raise schema_error("ETL_ERROR: missing 'dataset'", "dataset")
    dataset = request["dataset"]
    if not isinstance(dataset, list):
        raise schema_error("ETL_ERROR: 'dataset' must be an array", "dataset")
    for i, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_error("ETL_ERROR: dataset rows must be objects", f"dataset[{i}]")
    return dataset


def _check_defs(request):
    defs = request.get("defs", {})
    if defs is None:
        defs = {}
    if not isinstance(defs, dict):
        raise schema_error("ETL_ERROR: 'defs' must be an object", "defs")
    return defs


def _normalize_steps(steps, prefix):
    return [normalize_step(s, f"{prefix}[{i}]") for i, s in enumerate(steps)]


def _check_compose_shape(compose):
    """Structural validation of the compose array (before dataset checks)."""
    if not isinstance(compose, list):
        raise schema_error("ETL_ERROR: 'compose' must be an array", "compose")
    for i, item in enumerate(compose):
        path = f"compose[{i}]"
        if not isinstance(item, dict):
            raise schema_error("ETL_ERROR: compose item must be an object", path)
        has_ref, has_steps = "ref" in item, "steps" in item
        if has_ref and has_steps:
            raise schema_error(
                "ETL_ERROR: compose item must have either 'ref' or 'steps', not both", path
            )
        if not has_ref and not has_steps:
            raise schema_error("ETL_ERROR: compose item must have 'ref' or 'steps'", path)
        if has_steps:
            if not isinstance(item["steps"], list):
                raise schema_error("ETL_ERROR: 'steps' must be an array", f"{path}.steps")
            continue
        ref = item["ref"]
        if not isinstance(ref, str):
            raise schema_error("ETL_ERROR: 'ref' must be a string", f"{path}.ref")
        parts = ref.split(":")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            raise schema_error(
                f"ETL_ERROR: invalid reference '{ref}' (expected 'ns:name')", f"{path}.ref"
            )
        if "params" in item and not isinstance(item["params"], dict):
            raise schema_error("ETL_ERROR: 'params' must be an object", f"{path}.params")


def _resolve_compose(compose, library):
    """Return a list of segments (raw_steps, normalized_steps, prefix, params)."""
    segments = []
    for i, item in enumerate(compose):
        path = f"compose[{i}]"
        if "steps" in item:
            prefix = f"{path}.steps"
            segments.append((item["steps"], _normalize_steps(item["steps"], prefix), prefix, {}))
            continue
        ns, name = item["ref"].split(":")
        if ns not in library:
            raise ETLError(
                "UNKNOWN_NAMESPACE", f"ETL_ERROR: unknown namespace '{ns}'", f"{path}.ref"
            )
        ns_obj = library[ns]
        ns_path = f"library.{ns}"
        if not isinstance(ns_obj, dict):
            raise schema_error("ETL_ERROR: library namespace must be an object", ns_path)
        defs = ns_obj.get("defs", {})
        if defs is None:
            defs = {}
        if not isinstance(defs, dict):
            raise schema_error("ETL_ERROR: namespace 'defs' must be an object", f"{ns_path}.defs")
        if name not in defs:
            raise ETLError(
                "UNKNOWN_LIB_REF",
                f"ETL_ERROR: unknown definition '{name}' in namespace '{ns}'",
                f"{path}.ref",
            )
        d = defs[name]
        d_path = f"{ns_path}.defs.{name}"
        if not isinstance(d, dict):
            raise schema_error("ETL_ERROR: library definition must be an object", d_path)
        if "steps" not in d:
            raise schema_error(
                "ETL_ERROR: library definition is missing 'steps'", f"{d_path}.steps"
            )
        steps = d["steps"]
        if not isinstance(steps, list):
            raise schema_error(
                "ETL_ERROR: library definition 'steps' must be an array", f"{d_path}.steps"
            )
        prefix = f"{d_path}.steps"
        params = item.get("params")
        if params is None:
            params = {}
        segments.append((steps, _normalize_steps(steps, prefix), prefix, dict(params)))
    return segments


def _parse_request(request):
    if not isinstance(request, dict):
        raise schema_error("ETL_ERROR: request must be a JSON object", "")
    if "compose" in request:
        if "pipeline" in request:
            raise schema_error(
                "ETL_ERROR: 'compose' and 'pipeline.steps' are mutually exclusive", "compose"
            )
        compose = request["compose"]
        _check_compose_shape(compose)
        library = request.get("library", {})
        if library is None:
            library = {}
        if not isinstance(library, dict):
            raise schema_error("ETL_ERROR: 'library' must be an object", "library")
        dataset = _check_dataset(request)
        defs = _check_defs(request)
        segments = _resolve_compose(compose, library)
    else:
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
        dataset = _check_dataset(request)
        defs = _check_defs(request)
        segments = [(steps, _normalize_steps(steps, "pipeline.steps"), "pipeline.steps", {})]

    resolved = {}
    for _, normalized, prefix, _ in segments:
        _resolve_calls(normalized, defs, prefix, resolved)
    return segments, dataset, resolved


def _normalize_def(defs, name):
    base = f"defs[{name}]"
    d = defs[name]
    if not isinstance(d, dict):
        raise schema_error("ETL_ERROR: definition must be an object", base)
    if "steps" not in d:
        raise schema_error("ETL_ERROR: definition is missing 'steps'", f"{base}.steps")
    steps = d["steps"]
    if not isinstance(steps, list):
        raise schema_error("ETL_ERROR: definition 'steps' must be an array", f"{base}.steps")
    normalized = [normalize_step(s, f"{base}.steps[{i}]") for i, s in enumerate(steps)]
    return steps, normalized


def _resolve_calls(steps, defs, prefix="pipeline.steps", resolved=None):
    """Check every reachable call: definition exists and no recursion.

    Returns a mapping name -> (raw_steps, normalized_steps) for every
    definition reachable from the main pipeline.
    """
    if resolved is None:
        resolved = {}
    stack = []

    def walk(steps, prefix):
        for i, step in enumerate(steps):
            path = f"{prefix}[{i}]"
            if step["op"] == "branch":
                for j, b in enumerate(step["branches"]):
                    walk(b["steps"], f"{path}.branches[{j}].steps")
            elif step["op"] == "call":
                name = step["name"]
                if name not in defs:
                    raise ETLError(
                        "UNKNOWN_DEF", f"ETL_ERROR: unknown definition '{name}'", f"{path}.name"
                    )
                if name in stack:
                    raise ETLError(
                        "RECURSION_FORBIDDEN",
                        f"ETL_ERROR: recursive call to '{name}'",
                        f"{path}.name",
                    )
                if name in resolved:
                    continue
                resolved[name] = _normalize_def(defs, name)
                stack.append(name)
                walk(resolved[name][1], f"defs[{name}].steps")
                stack.pop()

    walk(steps, prefix)
    return resolved


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

def _missing_column(name, path):
    return ETLError("MISSING_COLUMN", f"ETL_ERROR: column '{name}' not found in row", path)


def _run_expr(node, row, path, ctx):
    try:
        return evaluate(node, row, ctx["params"])
    except _EvalError as exc:
        raise ETLError("EXECUTION_FAILED", f"ETL_ERROR: {exc}", path)
    except RecursionError:
        raise ETLError("EXECUTION_FAILED", "ETL_ERROR: expression too deeply nested", path)


def _exec_select(rows, step, raw, path, ctx):
    cols = step["columns"]
    out = []
    for row in rows:
        new = {}
        for j, c in enumerate(cols):
            if c not in row:
                raise _missing_column(c, f"{path}.columns[{j}]")
            new[c] = row[c]
        out.append(new)
    return out


def _exec_filter(rows, step, raw, path, ctx):
    node = compile_expr(step["where"], f"{path}.where")
    return [r for r in rows if _truthy(_run_expr(node, r, f"{path}.where", ctx))]


def _exec_map(rows, step, raw, path, ctx):
    node = compile_expr(step["expr"], f"{path}.expr")
    target = step["as"]
    out = []
    for row in rows:
        new = dict(row)
        new[target] = _run_expr(node, row, f"{path}.expr", ctx)
        out.append(new)
    return out


def _exec_rename(rows, step, raw, path, ctx):
    mapping = step["mapping"]
    from_to = isinstance(raw, dict) and "mapping" not in raw
    out = []
    for row in rows:
        cur = row
        for src, dst in mapping.items():
            if src not in cur:
                err_path = f"{path}.from" if from_to else f"{path}.mapping.{src}"
                raise _missing_column(src, err_path)
            if src == dst:
                continue
            value = cur[src]
            new = {}
            for k, v in cur.items():
                if k == src:
                    new[dst] = value
                elif k != dst:
                    new[k] = v
            cur = new
        out.append(cur)
    return out


def _exec_limit(rows, step, raw, path, ctx):
    return rows[: step["n"]]


def _exec_branch(rows, step, raw, path, ctx):
    raw_branches = raw.get("branches", []) if isinstance(raw, dict) else []
    compiled = []
    for j, b in enumerate(step["branches"]):
        p = f"{path}.branches[{j}]"
        node = None if b["when"] == "otherwise" else compile_expr(b["when"], f"{p}.when")
        compiled.append((node, p))
    buckets = [[] for _ in compiled]
    for row in rows:
        for j, (node, p) in enumerate(compiled):
            if node is None or _truthy(_run_expr(node, row, f"{p}.when", ctx)):
                buckets[j].append(row)
                break
    out = []
    for j, b in enumerate(step["branches"]):
        raw_b = raw_branches[j] if j < len(raw_branches) else {}
        raw_sub = raw_b.get("steps", []) if isinstance(raw_b, dict) else []
        out.extend(_run_steps(raw_sub, b["steps"], buckets[j], f"{compiled[j][1]}.steps", ctx))
    return out


def _exec_call(rows, step, raw, path, ctx):
    name = step["name"]
    raw_steps, steps = ctx["defs"][name]
    sub_ctx = {"defs": ctx["defs"], "params": step["params"]}
    return _run_steps(raw_steps, steps, rows, f"defs[{name}].steps", sub_ctx)


_EXECUTORS = {
    "branch": _exec_branch,
    "call": _exec_call,
    "select": _exec_select,
    "filter": _exec_filter,
    "map": _exec_map,
    "rename": _exec_rename,
    "limit": _exec_limit,
}


def _run_steps(raw_steps, steps, rows, prefix, ctx):
    rows = list(rows)
    for i, step in enumerate(steps):
        raw = raw_steps[i] if i < len(raw_steps) else None
        rows = _EXECUTORS[step["op"]](rows, step, raw, f"{prefix}[{i}]", ctx)
    return rows


def execute_pipeline(segments, dataset, defs=None):
    """Run each segment (raw_steps, steps, prefix, params) in order."""
    rows = list(dataset)
    for raw_steps, steps, prefix, params in segments:
        ctx = {"defs": defs or {}, "params": params}
        rows = _run_steps(raw_steps, steps, rows, prefix, ctx)
    return rows


def process(request, execute=False):
    segments, dataset, defs = _parse_request(request)
    if not execute:
        normalized = [step for seg in segments for step in seg[1]]
        return {"status": "ok", "normalized": {"steps": normalized}}
    data = execute_pipeline(segments, dataset, defs)
    return {
        "status": "ok",
        "data": data,
        "metrics": {"rows_in": len(dataset), "rows_out": len(data)},
    }


_TRUE = {"true", "1", "yes", "on"}
_FALSE = {"false", "0", "no", "off"}


def _parse_args(argv):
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
            val = arg.split("=", 1)[1].lower()
            if val not in _TRUE | _FALSE:
                raise schema_error(f"ETL_ERROR: invalid value for --execute: '{val}'", "")
            execute = val in _TRUE
        elif arg == "--no-execute":
            execute = False
        i += 1
    return execute


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    try:
        execute = _parse_args(argv)
        raw = sys.stdin.read()
        try:
            request = json.loads(raw)
        except ValueError as exc:
            raise schema_error(f"ETL_ERROR: invalid JSON input: {exc}", "")
        result = process(request, execute=execute)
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
    sys.setrecursionlimit(10000)
    sys.exit(main())
