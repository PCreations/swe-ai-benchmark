"""ETL pipeline normalizer and executor (CLI: reads JSON from STDIN; --execute runs it)."""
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


# ---------------------------------------------------------------- expressions

_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<number>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?)
  | (?P<string>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
  | (?P<member>params\s*\.\s*[A-Za-z_][A-Za-z0-9_]*)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<oprun>[!*/+\-=<>&|^%~?:.@\#$]+)
  | (?P<lparen>\()
  | (?P<rparen>\))
    """,
    re.VERBOSE,
)

_OPS = ("&&", "||", ">=", "<=", "==", "!=", ">", "<", "+", "-", "*", "/", "!")
_UNARY = ("-", "!")
_KEYWORDS = {"and": "&&", "or": "||", "not": "!"}
_LITERALS = {"true": True, "false": False, "null": None}
_COMPARISONS = (">", ">=", "<", "<=", "==", "!=")


class ExprError(ValueError):
    """Expression parse error; ``standalone`` messages are reported verbatim."""

    def __init__(self, message, standalone=False):
        super().__init__(message)
        self.standalone = standalone


def _split_oprun(run):
    """Split a run of operator characters into known operators.

    Only the first piece may be a binary operator; any following pieces must be
    unary operators (e.g. ``*-`` or ``&&!``). Anything else is unsupported.
    """
    pieces = []
    i = 0
    while i < len(run):
        for op in _OPS:
            if run.startswith(op, i):
                if pieces and op not in _UNARY:
                    raise ExprError(f"unsupported operator '{run}'", standalone=True)
                pieces.append(op)
                i += len(op)
                break
        else:
            raise ExprError(f"unsupported operator '{run}'", standalone=True)
    return pieces


def _decode_string(raw):
    quote = raw[0]
    body = raw[1:-1]
    if quote == '"':
        try:
            return json.loads(raw)
        except ValueError:
            pass
    out = []
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            out.append({"n": "\n", "t": "\t", "r": "\r"}.get(nxt, nxt))
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _tokenize(text):
    tokens = []
    pos = 0
    while pos < len(text):
        m = _TOKEN_RE.match(text, pos)
        if not m:
            ch = text[pos]
            if ch in "\"'":
                raise ExprError("unterminated string literal")
            raise ExprError(f"unexpected character {ch!r} at position {pos}")
        kind = m.lastgroup
        value = m.group()
        pos = m.end()
        if kind == "ws":
            continue
        if kind == "oprun":
            for op in _split_oprun(value):
                tokens.append(("op", op))
            continue
        if kind == "member":
            tokens.append(("member", re.sub(r"\s", "", value).split(".", 1)[1]))
            continue
        if kind == "ident":
            if value in _KEYWORDS:
                tokens.append(("op", _KEYWORDS[value]))
                continue
            if value in _LITERALS:
                tokens.append(("literal", _LITERALS[value]))
                continue
        if kind == "number":
            if re.fullmatch(r"\d+", value):
                tokens.append(("literal", int(value)))
            else:
                tokens.append(("literal", float(value)))
            continue
        if kind == "string":
            tokens.append(("literal", _decode_string(value)))
            continue
        tokens.append((kind, value))
    tokens.append(("eof", ""))
    return tokens


class _Parser:
    """Recursive-descent parser producing a tuple-based AST:
    ("lit", v) | ("var", name) | ("not", e) | ("neg", e) | ("bin", op, l, r)
    """

    def __init__(self, tokens):
        self.tokens = tokens
        self.i = 0

    def peek(self):
        return self.tokens[self.i]

    def take(self):
        tok = self.tokens[self.i]
        self.i += 1
        return tok

    def at_op(self, *ops):
        kind, value = self.peek()
        return kind == "op" and value in ops

    def parse(self):
        node = self.or_expr()
        kind, value = self.peek()
        if kind != "eof":
            raise ExprError(f"unexpected token {value!r}")
        return node

    def or_expr(self):
        node = self.and_expr()
        while self.at_op("||"):
            self.take()
            node = ("bin", "||", node, self.and_expr())
        return node

    def and_expr(self):
        node = self.not_expr()
        while self.at_op("&&"):
            self.take()
            node = ("bin", "&&", node, self.not_expr())
        return node

    def not_expr(self):
        if self.at_op("!"):
            self.take()
            return ("not", self.not_expr())
        return self.comparison()

    def comparison(self):
        node = self.additive()
        if self.at_op(*_COMPARISONS):
            op = self.take()[1]
            node = ("bin", op, node, self.additive())
            if self.at_op(*_COMPARISONS):
                raise ExprError("chained comparisons are not supported")
        return node

    def additive(self):
        node = self.term()
        while self.at_op("+", "-"):
            op = self.take()[1]
            node = ("bin", op, node, self.term())
        return node

    def term(self):
        node = self.unary()
        while self.at_op("*", "/"):
            op = self.take()[1]
            node = ("bin", op, node, self.unary())
        return node

    def unary(self):
        if self.at_op("-"):
            self.take()
            if self.peek()[0] == "op" and not self.at_op("!"):
                raise ExprError(f"unexpected operator {self.peek()[1]!r}")
            return ("neg", self.unary())
        if self.at_op("!"):
            self.take()
            return ("not", self.unary())
        return self.primary()

    def primary(self):
        kind, value = self.take()
        if kind == "literal":
            return ("lit", value)
        if kind == "member":
            return ("param", value)
        if kind == "ident":
            if value == "params":
                return ("params",)
            return ("var", value)
        if kind == "lparen":
            node = self.or_expr()
            if self.take()[0] != "rparen":
                raise ExprError("missing closing parenthesis")
            return node
        if kind == "eof":
            raise ExprError("unexpected end of expression")
        raise ExprError(f"unexpected token {value!r}")


def compile_expression(text, path):
    try:
        return _Parser(_tokenize(text)).parse()
    except ExprError as exc:
        if exc.standalone:
            raise ETLError("BAD_EXPR", str(exc), path)
        raise ETLError("BAD_EXPR", f"invalid expression {text!r}: {exc}", path)


def validate_expression(text, path):
    compile_expression(text, path)


class EvalError(Exception):
    pass


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _kind(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if _is_num(v):
        return "number"
    if isinstance(v, str):
        return "string"
    return "other"


def truthy(v):
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    if _is_num(v):
        return v != 0
    if isinstance(v, (str, list, dict)):
        return len(v) > 0
    return bool(v)


def _tidy(n):
    if isinstance(n, float):
        if n != n or n in (float("inf"), float("-inf")):
            return None
        if n.is_integer() and abs(n) < 2 ** 53:
            return int(n)
    return n


def _arith(op, a, b):
    if a is None or b is None:
        return None
    if op == "+" and isinstance(a, str) and isinstance(b, str):
        return a + b
    if not (_is_num(a) and _is_num(b)):
        raise EvalError(f"cannot apply '{op}' to {_kind(a)} and {_kind(b)}")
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
    ka, kb = _kind(a), _kind(b)
    if ka != kb:
        return False
    if op == "==":
        return a == b
    if op == "!=":
        return a != b
    if ka not in ("number", "string", "bool"):
        return False
    try:
        if op == "<":
            return a < b
        if op == "<=":
            return a <= b
        if op == ">":
            return a > b
        return a >= b
    except TypeError:
        return False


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
        return dict(params)
    if tag == "not":
        return not truthy(evaluate(node[1], row, params))
    if tag == "neg":
        v = evaluate(node[1], row, params)
        if v is None:
            return None
        if not _is_num(v):
            raise EvalError(f"cannot negate {_kind(v)}")
        return -v
    _, op, left, right = node
    if op == "&&":
        return truthy(evaluate(left, row, params)) and truthy(evaluate(right, row, params))
    if op == "||":
        return truthy(evaluate(left, row, params)) or truthy(evaluate(right, row, params))
    a = evaluate(left, row, params)
    b = evaluate(right, row, params)
    if op in _COMPARISONS:
        return _compare(op, a, b)
    return _arith(op, a, b)

# ---------------------------------------------------------------- steps

def _require(step, key, path):
    if key not in step:
        raise schema_error(f"missing required field '{key}'", f"{path}.{key}")
    return step[key]


def _trimmed_string(step, key, path):
    value = _require(step, key, path)
    if not isinstance(value, str):
        raise schema_error(f"field '{key}' must be a string", f"{path}.{key}")
    value = value.strip()
    if not value:
        raise schema_error(f"field '{key}' must not be empty", f"{path}.{key}")
    return value


def _norm_select(step, path):
    cols = _require(step, "columns", path)
    if not isinstance(cols, list):
        raise schema_error("field 'columns' must be an array of strings", f"{path}.columns")
    if not cols:
        raise schema_error("field 'columns' must not be empty", f"{path}.columns")
    for j, col in enumerate(cols):
        if not isinstance(col, str):
            raise schema_error("column names must be strings", f"{path}.columns[{j}]")
        if not col.strip():
            raise schema_error("column names must not be empty", f"{path}.columns[{j}]")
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
        if not isinstance(mapping, dict):
            raise schema_error("field 'mapping' must be an object", f"{path}.mapping")
        for k, v in mapping.items():
            if not k.strip():
                raise schema_error("mapping keys must not be empty", f"{path}.mapping")
            if not isinstance(v, str):
                raise schema_error("mapping values must be strings", f"{path}.mapping.{k}")
            if not v.strip():
                raise schema_error("mapping values must not be empty", f"{path}.mapping.{k}")
        return {"mapping": dict(mapping)}
    if "from" not in step and "to" not in step:
        raise schema_error("rename requires 'mapping' or 'from'/'to'", path)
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


def _norm_branch(step, path, ctx=None):
    branches = _require(step, "branches", path)
    bpath = f"{path}.branches"
    if not isinstance(branches, list):
        raise schema_error("field 'branches' must be an array", bpath)
    if not branches:
        raise ETLError("MALFORMED_STEP", "field 'branches' must not be empty", bpath)
    out_branches = []
    seen_otherwise = False
    for j, b in enumerate(branches):
        p = f"{bpath}[{j}]"
        if not isinstance(b, dict):
            raise schema_error("branch must be an object", p)
        if seen_otherwise:
            raise ETLError("MALFORMED_STEP",
                           "'otherwise' branch must be last and appear at most once",
                           bpath)
        nb = {}
        if "id" in b and b["id"] is not None:
            if not isinstance(b["id"], str):
                raise schema_error("field 'id' must be a string", f"{p}.id")
            nb["id"] = b["id"]
        when = _trimmed_string(b, "when", p)
        if when == OTHERWISE:
            seen_otherwise = True
        else:
            validate_expression(when, f"{p}.when")
        nb["when"] = when
        steps = _require(b, "steps", p)
        if not isinstance(steps, list):
            raise schema_error("field 'steps' must be an array", f"{p}.steps")
        nb["steps"] = [normalize_step(s, f"{p}.steps[{k}]", ctx)
                       for k, s in enumerate(steps)]
        out_branches.append(nb)
    merge = step.get("merge")
    if merge is None:
        merge = {}
    if not isinstance(merge, dict):
        raise schema_error("field 'merge' must be an object", f"{path}.merge")
    strategy = merge.get("strategy", "concat")
    if strategy is None:
        strategy = "concat"
    if not isinstance(strategy, str):
        raise schema_error("field 'strategy' must be a string", f"{path}.merge.strategy")
    strategy = strategy.strip().lower()
    if strategy != "concat":
        raise schema_error(f"unsupported merge strategy '{strategy}'",
                           f"{path}.merge.strategy")
    return {"branches": out_branches, "merge": {"strategy": "concat"}}


_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _is_scalar(v):
    return v is None or isinstance(v, (bool, int, float, str))


def _norm_call(step, path, ctx=None):
    name = _require(step, "name", path)
    if not isinstance(name, str):
        raise schema_error("field 'name' must be a string", f"{path}.name")
    if not _NAME_RE.fullmatch(name):
        raise schema_error(f"invalid definition name {name!r}", f"{path}.name")
    params = step.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise schema_error("field 'params' must be an object", f"{path}.params")
    for k, v in params.items():
        if isinstance(v, list):
            for j, item in enumerate(v):
                if not _is_scalar(item):
                    raise schema_error("param array items must be scalars",
                                       f"{path}.params.{k}[{j}]")
        elif not _is_scalar(v):
            raise schema_error("param values must be scalars or arrays",
                               f"{path}.params.{k}")
    if ctx is not None:
        ctx.resolve(name, f"{path}.name")
    return {"name": name, "params": dict(params)}


class Context:
    """Holds top-level definitions; normalizes them lazily on first call."""

    def __init__(self, defs):
        self.raw = defs
        self.norm = {}
        self.stack = []

    def resolve(self, name, path):
        if name not in self.raw:
            raise ETLError("UNKNOWN_DEF", f"unknown definition '{name}'", path)
        if name in self.stack:
            raise ETLError("RECURSION_FORBIDDEN",
                           f"recursive call to definition '{name}'", path)
        if name in self.norm:
            return
        d = self.raw[name]
        dpath = f"defs[{name}]"
        if not isinstance(d, dict):
            raise schema_error("definition must be an object", dpath)
        steps = _require(d, "steps", dpath)
        if not isinstance(steps, list):
            raise schema_error("field 'steps' must be an array", f"{dpath}.steps")
        self.stack.append(name)
        try:
            norm = [normalize_step(s, f"{dpath}.steps[{k}]", self)
                    for k, s in enumerate(steps)]
        finally:
            self.stack.pop()
        self.norm[name] = norm

    def steps(self, name):
        return self.norm[name], self.raw[name]["steps"]


OPS = {
    "branch": _norm_branch,
    "call": _norm_call,
    "select": _norm_select,
    "filter": _norm_filter,
    "map": _norm_map,
    "rename": _norm_rename,
    "limit": _norm_limit,
}


def normalize_step(step, path, ctx=None):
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
    handler = OPS.get(op)
    if handler is None:
        raise ETLError("UNKNOWN_OP", f"unsupported op '{op}'", f"{path}.op")
    if op in ("branch", "call"):
        fields = handler(step, path, ctx)
    else:
        fields = handler(step, path)
    out = {"op": op}
    for key in sorted(fields):
        out[key] = fields[key]
    return out


def _track_columns(norm, raw, columns, path, ctx):
    """Check column references against the known column set (if known)."""
    op = norm["op"]
    if op == "branch":
        result = set() if columns is not None else None
        for j, (nb, rb) in enumerate(zip(norm["branches"], raw["branches"])):
            cols = None if columns is None else set(columns)
            bpath = f"{path}.branches[{j}]"
            for k, (ns, rs) in enumerate(zip(nb["steps"], rb["steps"])):
                cols = _track_columns(ns, rs, cols, f"{bpath}.steps[{k}]", ctx)
            if result is not None:
                if cols is None:
                    result = None
                else:
                    result |= cols
        return result
    if op == "call":
        name = norm["name"]
        dnorm, draw = ctx.steps(name)
        for k, (ns, rs) in enumerate(zip(dnorm, draw)):
            columns = _track_columns(ns, rs, columns, f"defs[{name}].steps[{k}]", ctx)
        return columns
    if op == "select":
        if columns is not None:
            for j, col in enumerate(norm["columns"]):
                if col not in columns:
                    raise ETLError("MISSING_COLUMN", f"unknown column '{col}'",
                                   f"{path}.columns[{j}]")
        return set(norm["columns"])
    if op == "map":
        if columns is not None:
            columns = set(columns)
            columns.add(norm["as"])
        return columns
    if op == "rename":
        mapping = norm["mapping"]
        if columns is None:
            return None
        for src in mapping:
            if src not in columns:
                field = f"mapping.{src}" if "mapping" in raw else "from"
                raise ETLError("MISSING_COLUMN", f"unknown column '{src}'",
                               f"{path}.{field}")
        new_cols = set(c for c in columns if c not in mapping)
        new_cols.update(mapping.values())
        return new_cols
    return columns


# ---------------------------------------------------------------- execution

def _missing(col, path):
    return ETLError("MISSING_COLUMN", f"column '{col}' not found in row", path)


def _exec_select(norm, raw, rows, path, env):
    cols = norm["columns"]
    out = []
    for row in rows:
        for j, col in enumerate(cols):
            if col not in row:
                raise _missing(col, f"{path}.columns[{j}]")
        out.append({col: row[col] for col in cols})
    return out


def _run_expr(ast, row, path, params=None):
    try:
        return evaluate(ast, row, params)
    except EvalError as exc:
        raise ETLError("EXECUTION_FAILED", str(exc), path)
    except RecursionError:
        raise ETLError("EXECUTION_FAILED", "expression too deeply nested", path)


def _exec_filter(norm, raw, rows, path, env):
    ast = compile_expression(norm["where"], f"{path}.where")
    return [row for row in rows if truthy(_run_expr(ast, row, f"{path}.where", env[1]))]


def _exec_map(norm, raw, rows, path, env):
    ast = compile_expression(norm["expr"], f"{path}.expr")
    target = norm["as"]
    out = []
    for row in rows:
        value = _run_expr(ast, row, f"{path}.expr", env[1])
        new = dict(row)
        new[target] = value
        out.append(new)
    return out


def _exec_rename(norm, raw, rows, path, env):
    mapping = norm["mapping"]
    targets = set(mapping.values())
    use_mapping = "mapping" in raw
    out = []
    for row in rows:
        for src in mapping:
            if src not in row:
                field = f"mapping.{src}" if use_mapping else "from"
                raise _missing(src, f"{path}.{field}")
        new = {}
        for key, value in row.items():
            if key in mapping:
                new[mapping[key]] = None  # placeholder keeps position
            elif key not in targets:
                new[key] = value
        for src, dst in mapping.items():
            new[dst] = row[src]
        out.append(new)
    return out


def _exec_limit(norm, raw, rows, path, env):
    return rows[: norm["n"]]


def _exec_steps(norms, raws, rows, base, env):
    for k, (norm, raw) in enumerate(zip(norms, raws)):
        rows = EXECUTORS[norm["op"]](norm, raw, rows, f"{base}[{k}]", env)
    return rows


def _exec_call(norm, raw, rows, path, env):
    ctx = env[0]
    name = norm["name"]
    dnorm, draw = ctx.steps(name)
    return _exec_steps(dnorm, draw, rows, f"defs[{name}].steps",
                       (ctx, norm["params"]))


def _exec_branch(norm, raw, rows, path, env):
    branches = norm["branches"]
    conds = []
    for j, b in enumerate(branches):
        wpath = f"{path}.branches[{j}].when"
        if b["when"] == OTHERWISE:
            conds.append((None, wpath))
        else:
            conds.append((compile_expression(b["when"], wpath), wpath))
    buckets = [[] for _ in branches]
    for row in rows:
        for j, (ast, wpath) in enumerate(conds):
            if ast is None or truthy(_run_expr(ast, row, wpath, env[1])):
                buckets[j].append(row)
                break
    out = []
    for j, (b, rb) in enumerate(zip(branches, raw["branches"])):
        out.extend(_exec_steps(b["steps"], rb["steps"], buckets[j],
                               f"{path}.branches[{j}].steps", env))
    return out


EXECUTORS = {
    "branch": _exec_branch,
    "call": _exec_call,
    "select": _exec_select,
    "filter": _exec_filter,
    "map": _exec_map,
    "rename": _exec_rename,
    "limit": _exec_limit,
}


# ---------------------------------------------------------------- request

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


def _parse_context(request):
    defs = request.get("defs")
    if defs is None:
        defs = {}
    if not isinstance(defs, dict):
        raise schema_error("'defs' must be an object", "defs")
    return Context(defs)


class Library:
    """Namespaced library definitions; normalized lazily on first reference."""

    def __init__(self, raw, ctx):
        if raw is None:
            raw = {}
        if not isinstance(raw, dict):
            raise schema_error("'library' must be an object", "library")
        self.raw = raw
        self.ctx = ctx
        self.norm = {}

    def resolve(self, ns, name, path):
        if ns not in self.raw:
            raise ETLError("UNKNOWN_NAMESPACE", f"unknown namespace '{ns}'", path)
        nsobj = self.raw[ns]
        nspath = f"library[{ns}]"
        if not isinstance(nsobj, dict):
            raise schema_error("namespace must be an object", nspath)
        defs = nsobj.get("defs")
        if defs is None:
            defs = {}
        if not isinstance(defs, dict):
            raise schema_error("field 'defs' must be an object", f"{nspath}.defs")
        if name not in defs:
            raise ETLError("UNKNOWN_LIB_REF",
                           f"unknown library definition '{ns}:{name}'", path)
        base = f"{nspath}.defs[{name}].steps"
        key = (ns, name)
        if key not in self.norm:
            d = defs[name]
            dpath = f"{nspath}.defs[{name}]"
            if not isinstance(d, dict):
                raise schema_error("definition must be an object", dpath)
            steps = _require(d, "steps", dpath)
            if not isinstance(steps, list):
                raise schema_error("field 'steps' must be an array", base)
            norm = [normalize_step(st, f"{base}[{k}]", self.ctx)
                    for k, st in enumerate(steps)]
            self.norm[key] = (norm, steps)
        norm, steps = self.norm[key]
        return norm, steps, base


def _parse_ref(value, path):
    if not isinstance(value, str):
        raise schema_error("field 'ref' must be a string", path)
    parts = value.split(":")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise schema_error(f"invalid library reference {value!r}", path)
    return parts[0], parts[1]


def _parse_compose(request, ctx):
    compose = request["compose"]
    if not isinstance(compose, list):
        raise schema_error("'compose' must be an array", "compose")
    library = Library(request.get("library"), ctx)
    segments = []
    for i, item in enumerate(compose):
        ipath = f"compose[{i}]"
        if not isinstance(item, dict):
            raise schema_error("compose item must be an object", ipath)
        has_ref, has_steps = "ref" in item, "steps" in item
        if has_ref == has_steps:
            raise schema_error("compose item must have exactly one of 'ref' or 'steps'",
                               ipath)
        if has_ref:
            ns, name = _parse_ref(item["ref"], f"{ipath}.ref")
            params = item.get("params", {})
            if not isinstance(params, dict):
                raise schema_error("field 'params' must be an object",
                                   f"{ipath}.params")
            norm, raw, base = library.resolve(ns, name, f"{ipath}.ref")
            segments.append((norm, raw, base, dict(params)))
        else:
            steps = item["steps"]
            base = f"{ipath}.steps"
            if not isinstance(steps, list):
                raise schema_error("field 'steps' must be an array", base)
            norm = [normalize_step(st, f"{base}[{k}]", ctx)
                    for k, st in enumerate(steps)]
            segments.append((norm, steps, base, {}))
    return segments


def _parse_request(request):
    """Return (dataset, segments, ctx); segments are (norm, raw, base_path, params)."""
    if not isinstance(request, dict):
        raise schema_error("request must be a JSON object", "")
    if "compose" in request:
        pipeline = request.get("pipeline")
        if pipeline is not None and (not isinstance(pipeline, dict)
                                     or "steps" in pipeline):
            raise schema_error("'compose' and 'pipeline.steps' are mutually exclusive",
                               "compose")
        dataset = _parse_dataset(request)
        ctx = _parse_context(request)
        return dataset, _parse_compose(request, ctx), ctx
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
    dataset = _parse_dataset(request)
    ctx = _parse_context(request)
    normalized = []
    for i, s in enumerate(steps):
        normalized.append(normalize_step(s, f"pipeline.steps[{i}]", ctx))
    return dataset, [(normalized, steps, "pipeline.steps", {})], ctx


def process(request, execute=False):
    dataset, segments, ctx = _parse_request(request)
    if execute:
        rows = [dict(r) for r in dataset]
        for norm, raw, base, params in segments:
            rows = _exec_steps(norm, raw, rows, base, (ctx, params))
        return {
            "status": "ok",
            "data": rows,
            "metrics": {"rows_in": len(dataset), "rows_out": len(rows)},
        }
    columns = None
    if dataset:
        columns = set()
        for row in dataset:
            columns.update(row.keys())
    normalized = []
    for norm, raw, base, _params in segments:
        for k, (n, r) in enumerate(zip(norm, raw)):
            columns = _track_columns(n, r, columns, f"{base}[{k}]", ctx)
        normalized.extend(norm)
    return {"status": "ok", "normalized": {"steps": normalized}}


_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def parse_args(argv):
    execute = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--execute":
            execute = True
            if i + 1 < len(argv) and argv[i + 1].lower() in _TRUE | _FALSE:
                execute = argv[i + 1].lower() in _TRUE
                i += 1
        elif arg.startswith("--execute="):
            val = arg.split("=", 1)[1].lower()
            if val not in _TRUE | _FALSE:
                raise schema_error(f"invalid value for --execute: {val!r}", "")
            execute = val in _TRUE
        i += 1
    return execute


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        execute = parse_args(argv)
        raw = sys.stdin.read()
        try:
            request = json.loads(raw)
        except ValueError as exc:
            raise schema_error(f"invalid JSON input: {exc}", "")
        result = process(request, execute=execute)
    except ETLError as err:
        out = {
            "status": "error",
            "error_code": err.code,
            "message": f"ETL_ERROR: {err.message}",
            "path": err.path,
        }
        sys.stdout.write(json.dumps(out) + "\n")
        return 1
    except RecursionError:
        out = {
            "status": "error",
            "error_code": "BAD_EXPR",
            "message": "ETL_ERROR: expression too deeply nested",
            "path": "",
        }
        sys.stdout.write(json.dumps(out) + "\n")
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
