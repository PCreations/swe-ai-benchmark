#!/usr/bin/env python3
"""ETL pipeline: validates/normalizes a pipeline read from STDIN, optionally executes it."""
import json
import re
import sys


class ETLError(Exception):
    def __init__(self, code, message, path):
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path


def schema_err(msg, path):
    return ETLError("SCHEMA_VALIDATION_FAILED", msg, path)


# ---------------------------------------------------------------------------
# Expression parsing
# ---------------------------------------------------------------------------

TWO_CHAR_OPS = {">=", "<=", "==", "!=", "&&", "||"}
ONE_CHAR_OPS = {"+", "-", "*", "/", ">", "<", "(", ")", "!"}
OP_CHARS = set("+-*/<>=!&|^%~?:@$#")
BAD_TWO_CHAR = {"**", "//", "^^", "<>", "=>", "=<", "<<", ">>", "%%", "::", "??"}
OP_ALIASES = {"and": "&&", "or": "||", "not": "!"}


class UnsupportedOp(ValueError):
    pass


def tokenize(src):
    tokens = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c.isspace():
            i += 1
            continue
        if c.isdigit() or (c == "." and i + 1 < n and src[i + 1].isdigit()):
            j = i
            seen_dot = False
            while j < n and (src[j].isdigit() or (src[j] == "." and not seen_dot)):
                if src[j] == ".":
                    seen_dot = True
                j += 1
            if j < n and src[j] in "eE":
                k = j + 1
                if k < n and src[k] in "+-":
                    k += 1
                if k < n and src[k].isdigit():
                    while k < n and src[k].isdigit():
                        k += 1
                    j = k
            if j < n and (src[j].isalnum() or src[j] in "_."):
                raise ValueError("malformed number at position %d" % i)
            tokens.append(("num", src[i:j]))
            i = j
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (src[j].isalnum() or src[j] == "_"):
                j += 1
            word = src[i:j]
            low = word.lower()
            if word == "params":
                k = j
                while k < n and src[k].isspace():
                    k += 1
                if k < n and src[k] == ".":
                    k += 1
                    while k < n and src[k].isspace():
                        k += 1
                    m = k
                    while m < n and (src[m].isalnum() or src[m] == "_"):
                        m += 1
                    key = src[k:m]
                    if not key or key[0].isdigit():
                        raise ValueError("invalid member access on 'params'")
                    tokens.append(("param", key))
                    i = m
                    continue
                raise ValueError("'params' is reserved and requires member access")
            if low in OP_ALIASES:
                tokens.append(("op", OP_ALIASES[low]))
            elif low in ("true", "false", "null", "none"):
                tokens.append(("lit", low))
            else:
                tokens.append(("ident", word))
            i = j
            continue
        if c in ("'", '"'):
            j = i + 1
            buf = []
            while j < n and src[j] != c:
                if src[j] == "\\" and j + 1 < n:
                    esc = src[j + 1]
                    buf.append({"n": "\n", "t": "\t", "r": "\r"}.get(esc, esc))
                    j += 2
                    continue
                buf.append(src[j])
                j += 1
            if j >= n:
                raise ValueError("unterminated string literal")
            tokens.append(("str", "".join(buf)))
            i = j + 1
            continue
        if c in "()":
            tokens.append(("op", c))
            i += 1
            continue
        if c in OP_CHARS:
            two = src[i:i + 2]
            three = src[i:i + 3]
            if three in ("===", "!=="):
                raise UnsupportedOp("unsupported operator '%s'" % three)
            if two in TWO_CHAR_OPS:
                tokens.append(("op", two))
                i += 2
                continue
            if two in BAD_TWO_CHAR:
                raise UnsupportedOp("unsupported operator '%s'" % two)
            if c in ONE_CHAR_OPS:
                tokens.append(("op", c))
                i += 1
                continue
            j = i
            while j < n and src[j] == c:
                j += 1
            raise UnsupportedOp("unsupported operator '%s'" % src[i:j])
        raise ValueError("unexpected character %r at position %d" % (c, i))
    return tokens


class Parser:
    """Grammar (lowest to highest precedence):
    or      := and ('||' and)*
    and     := eq ('&&' eq)*
    eq      := rel (('=='|'!=') rel)*
    rel     := add (('<'|'<='|'>'|'>=') add)*
    add     := mul (('+'|'-') mul)*
    mul     := unary (('*'|'/') unary)*
    unary   := ('-'|'+'|'!') unary | primary
    primary := num | str | lit | ident | '(' or ')'
    """

    def __init__(self, tokens):
        self.toks = tokens
        self.pos = 0

    def peek(self):
        return self.toks[self.pos] if self.pos < len(self.toks) else None

    def is_op(self, *ops):
        t = self.peek()
        return t is not None and t[0] == "op" and t[1] in ops

    def advance(self):
        t = self.peek()
        self.pos += 1
        return t

    def parse(self):
        if not self.toks:
            raise ValueError("empty expression")
        node = self.parse_or()
        if self.peek() is not None:
            raise ValueError("unexpected token %r" % self.peek()[1])
        return node

    def _binary(self, ops, sub):
        left = sub()
        while self.is_op(*ops):
            op = self.advance()[1]
            left = ("bin", op, left, sub())
        return left

    def parse_or(self):
        return self._binary(("||",), self.parse_and)

    def parse_and(self):
        return self._binary(("&&",), self.parse_eq)

    def parse_eq(self):
        return self._binary(("==", "!="), self.parse_rel)

    def parse_rel(self):
        return self._binary(("<", "<=", ">", ">="), self.parse_add)

    def parse_add(self):
        return self._binary(("+", "-"), self.parse_mul)

    def parse_mul(self):
        return self._binary(("*", "/"), self.parse_unary)

    def parse_unary(self):
        if self.is_op("-", "+", "!"):
            op = self.advance()[1]
            return ("un", op, self.parse_unary())
        return self.parse_primary()

    def parse_primary(self):
        t = self.peek()
        if t is None:
            raise ValueError("unexpected end of expression")
        kind, val = t
        if kind == "num":
            self.advance()
            if any(ch in val for ch in ".eE"):
                return ("lit", float(val))
            return ("lit", int(val))
        if kind == "str":
            self.advance()
            return ("lit", val)
        if kind == "lit":
            self.advance()
            return ("lit", {"true": True, "false": False}.get(val))
        if kind == "ident":
            self.advance()
            return ("ident", val)
        if kind == "param":
            self.advance()
            return ("param", val)
        if kind == "op" and val == "(":
            self.advance()
            node = self.parse_or()
            if not self.is_op(")"):
                raise ValueError("missing closing parenthesis")
            self.advance()
            return node
        raise ValueError("unexpected token %r" % val)


def parse_expr(src, path):
    try:
        return Parser(tokenize(src)).parse()
    except UnsupportedOp as e:
        raise ETLError("BAD_EXPR", "ETL_ERROR: %s" % e, path)
    except RecursionError:
        raise ETLError("BAD_EXPR", "ETL_ERROR: invalid expression: too deeply nested", path)
    except ValueError as e:
        raise ETLError("BAD_EXPR", "ETL_ERROR: invalid expression: %s" % e, path)


# ---------------------------------------------------------------------------
# Expression evaluation
# ---------------------------------------------------------------------------

class EvalError(Exception):
    pass


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def truthy(v):
    if v is None or v is False:
        return False
    if v is True:
        return True
    if is_num(v):
        return v != 0
    if isinstance(v, (str, list, dict)):
        return len(v) > 0
    return bool(v)


def tidy_num(v):
    if isinstance(v, float) and v.is_integer() and abs(v) < 2 ** 53:
        return int(v)
    return v


def type_name(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if is_num(v):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    return "object"


def evaluate(node, row, params=None):
    kind = node[0]
    if kind == "lit":
        return node[1]
    if kind == "param":
        return (params or {}).get(node[1])
    if kind == "ident":
        return row.get(node[1])
    if kind == "un":
        op, v = node[1], evaluate(node[2], row, params)
        if op == "!":
            return not truthy(v)
        if v is None:
            return None
        if not is_num(v):
            raise EvalError("unary '%s' requires a number, got %s" % (op, type_name(v)))
        return -v if op == "-" else v
    op = node[1]
    if op == "&&":
        if not truthy(evaluate(node[2], row, params)):
            return False
        return truthy(evaluate(node[3], row, params))
    if op == "||":
        if truthy(evaluate(node[2], row, params)):
            return True
        return truthy(evaluate(node[3], row, params))
    a = evaluate(node[2], row, params)
    b = evaluate(node[3], row, params)
    if op in ("==", "!="):
        if a is None or b is None or type_name(a) != type_name(b):
            return False
        return (a == b) if op == "==" else (a != b)
    if op in ("<", "<=", ">", ">="):
        if a is None or b is None:
            return False
        if not ((is_num(a) and is_num(b)) or (isinstance(a, str) and isinstance(b, str))):
            return False
        if op == "<":
            return a < b
        if op == "<=":
            return a <= b
        if op == ">":
            return a > b
        return a >= b
    # arithmetic
    if a is None or b is None:
        return None
    if op == "+" and isinstance(a, str) and isinstance(b, str):
        return a + b
    if not (is_num(a) and is_num(b)):
        raise EvalError("operator '%s' not supported between %s and %s"
                        % (op, type_name(a), type_name(b)))
    try:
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
    except OverflowError:
        raise EvalError("numeric overflow in '%s'" % op)
    if isinstance(r, float) and (r != r or r in (float("inf"), float("-inf"))):
        raise EvalError("numeric overflow in '%s'" % op)
    return tidy_num(r)


# ---------------------------------------------------------------------------
# Step validation / normalization
# ---------------------------------------------------------------------------

def require_nonempty_trimmed(step, field, path):
    fpath = "%s.%s" % (path, field)
    if field not in step:
        raise schema_err("ETL_ERROR: missing required field '%s'" % field, fpath)
    val = step[field]
    if not isinstance(val, str):
        raise schema_err("ETL_ERROR: field '%s' must be a string" % field, fpath)
    val = val.strip()
    if not val:
        raise schema_err("ETL_ERROR: field '%s' must not be empty" % field, fpath)
    return val


def norm_select(step, path, cols):
    fpath = path + ".columns"
    if "columns" not in step:
        raise schema_err("ETL_ERROR: missing required field 'columns'", fpath)
    columns = step["columns"]
    if not isinstance(columns, list):
        raise schema_err("ETL_ERROR: 'columns' must be an array of strings", fpath)
    if not columns:
        raise schema_err("ETL_ERROR: 'columns' must not be empty", fpath)
    for i, c in enumerate(columns):
        cpath = fpath
        if not isinstance(c, str):
            raise schema_err("ETL_ERROR: column names must be strings", cpath)
        if not c.strip():
            raise schema_err("ETL_ERROR: column name must not be empty", cpath)
    if cols is not None:
        for i, c in enumerate(columns):
            if c not in cols:
                raise ETLError("MISSING_COLUMN",
                               "ETL_ERROR: column '%s' not found" % c,
                               "%s[%d]" % (fpath, i))
        cols = list(dict.fromkeys(columns))
    return {"op": "select", "columns": list(columns)}, cols


def norm_filter(step, path, cols):
    where = require_nonempty_trimmed(step, "where", path)
    parse_expr(where, path + ".where")
    return {"op": "filter", "where": where}, cols


def norm_map(step, path, cols):
    as_ = require_nonempty_trimmed(step, "as", path)
    expr = require_nonempty_trimmed(step, "expr", path)
    parse_expr(expr, path + ".expr")
    if cols is not None and as_ not in cols:
        cols = cols + [as_]
    return {"op": "map", "as": as_, "expr": expr}, cols


def rename_mapping(step, path):
    """Returns (mapping, key_paths) for a rename step."""
    has_mapping = "mapping" in step
    has_from_to = "from" in step or "to" in step
    if has_mapping and has_from_to:
        raise schema_err("ETL_ERROR: rename accepts either 'mapping' or 'from'/'to', not both",
                         path + ".mapping")
    if has_mapping:
        mpath = path + ".mapping"
        mapping = step["mapping"]
        if not isinstance(mapping, dict):
            raise schema_err("ETL_ERROR: 'mapping' must be an object", mpath)
        if not mapping:
            raise schema_err("ETL_ERROR: 'mapping' must not be empty", mpath)
        for k, v in mapping.items():
            kpath = "%s.%s" % (mpath, k)
            if not k.strip():
                raise schema_err("ETL_ERROR: mapping keys must not be empty", kpath)
            if not isinstance(v, str):
                raise schema_err("ETL_ERROR: mapping values must be strings", kpath)
            if not v.strip():
                raise schema_err("ETL_ERROR: mapping values must not be empty", kpath)
        mapping = dict(mapping)
        key_paths = {k: "%s.%s" % (mpath, k) for k in mapping}
    elif has_from_to:
        src = require_nonempty_trimmed(step, "from", path)
        dst = require_nonempty_trimmed(step, "to", path)
        mapping = {src: dst}
        key_paths = {src: path + ".from"}
    else:
        raise schema_err("ETL_ERROR: rename requires 'mapping' or 'from'/'to'", path + ".mapping")
    return mapping, key_paths


def norm_rename(step, path, cols):
    mapping, key_paths = rename_mapping(step, path)
    if cols is not None:
        for k in mapping:
            if k not in cols:
                raise ETLError("MISSING_COLUMN",
                               "ETL_ERROR: column '%s' not found" % k, key_paths[k])
        cols = list(dict.fromkeys(mapping.get(c, c) for c in cols))
    return {"op": "rename", "mapping": mapping}, cols


def norm_limit(step, path, cols):
    fpath = path + ".n"
    if "n" not in step:
        raise schema_err("ETL_ERROR: missing required field 'n'", fpath)
    n = step["n"]
    if isinstance(n, bool) or not isinstance(n, int):
        raise schema_err("ETL_ERROR: 'n' must be an integer", fpath)
    if n < 0:
        raise schema_err("ETL_ERROR: 'n' must be >= 0", fpath)
    return {"op": "limit", "n": n}, cols


OPS = {
    "select": norm_select,
    "filter": norm_filter,
    "map": norm_map,
    "rename": norm_rename,
    "limit": norm_limit,
}


def order_step(step):
    out = {"op": step["op"]}
    for k in sorted(k for k in step if k != "op"):
        out[k] = step[k]
    return out


def validate_request(req):
    if not isinstance(req, dict):
        raise schema_err("ETL_ERROR: request must be a JSON object", "")
    if "compose" in req:
        pipeline = req.get("pipeline")
        if "pipeline" in req and (not isinstance(pipeline, dict) or "steps" in pipeline):
            raise schema_err("ETL_ERROR: 'compose' and 'pipeline.steps' are mutually exclusive",
                             "compose")
        return None, validate_dataset(req)
    if "pipeline" not in req:
        raise schema_err("ETL_ERROR: missing required field 'pipeline'", "pipeline")
    pipeline = req["pipeline"]
    if not isinstance(pipeline, dict):
        raise schema_err("ETL_ERROR: 'pipeline' must be an object", "pipeline")
    if "steps" not in pipeline:
        raise schema_err("ETL_ERROR: missing required field 'steps'", "pipeline.steps")
    steps = pipeline["steps"]
    if not isinstance(steps, list):
        raise schema_err("ETL_ERROR: 'steps' must be an array", "pipeline.steps")
    return steps, validate_dataset(req)


def validate_dataset(req):
    if "dataset" not in req:
        raise schema_err("ETL_ERROR: missing required field 'dataset'", "dataset")
    dataset = req["dataset"]
    if not isinstance(dataset, list):
        raise schema_err("ETL_ERROR: 'dataset' must be an array", "dataset")
    for i, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_err("ETL_ERROR: dataset rows must be objects", "dataset[%d]" % i)
    return dataset


def norm_branch(step, path, cols):
    bpath = path + ".branches"
    if "branches" not in step:
        raise schema_err("ETL_ERROR: missing required field 'branches'", bpath)
    branches = step["branches"]
    if not isinstance(branches, list):
        raise schema_err("ETL_ERROR: 'branches' must be an array", bpath)
    if not branches:
        raise ETLError("MALFORMED_STEP",
                       "ETL_ERROR: 'branches' must not be empty", bpath)
    # Structural pass
    shaped = []
    for j, br in enumerate(branches):
        jpath = "%s[%d]" % (bpath, j)
        if not isinstance(br, dict):
            raise schema_err("ETL_ERROR: branch must be an object", jpath)
        if "id" in br and br["id"] is not None and not isinstance(br["id"], str):
            raise schema_err("ETL_ERROR: branch 'id' must be a string", jpath + ".id")
        when = require_nonempty_trimmed(br, "when", jpath)
        is_otherwise = when.lower() == "otherwise"
        if "steps" not in br:
            raise schema_err("ETL_ERROR: missing required field 'steps'", jpath + ".steps")
        if not isinstance(br["steps"], list):
            raise schema_err("ETL_ERROR: 'steps' must be an array", jpath + ".steps")
        shaped.append((br, when, is_otherwise))
    otherwise_idx = [j for j, (_, _, o) in enumerate(shaped) if o]
    if len(otherwise_idx) > 1:
        raise ETLError("MALFORMED_STEP",
                       "ETL_ERROR: at most one 'otherwise' branch is allowed", bpath)
    if otherwise_idx and otherwise_idx[0] != len(shaped) - 1:
        raise ETLError("MALFORMED_STEP",
                       "ETL_ERROR: 'otherwise' branch must be last", bpath)
    # Merge
    if "merge" in step and step["merge"] is not None:
        merge = step["merge"]
        mpath = path + ".merge"
        if not isinstance(merge, dict):
            raise schema_err("ETL_ERROR: 'merge' must be an object", mpath)
        if "strategy" in merge and merge["strategy"] is not None:
            st = merge["strategy"]
            if not isinstance(st, str):
                raise schema_err("ETL_ERROR: 'merge.strategy' must be a string",
                                 mpath + ".strategy")
            st = st.strip().lower()
            if st != "concat":
                raise schema_err("ETL_ERROR: unsupported merge strategy '%s'" % st,
                                 mpath + ".strategy")
    # Expressions and sub-steps
    out_branches = []
    out_cols = None if cols is None else []
    for j, (br, when, is_otherwise) in enumerate(shaped):
        jpath = "%s[%d]" % (bpath, j)
        if is_otherwise:
            when = "otherwise"
        else:
            parse_expr(when, jpath + ".when")
        sub, sub_cols = normalize_steps(br["steps"], cols, jpath + ".steps")
        nb = {}
        if isinstance(br.get("id"), str):
            nb["id"] = br["id"]
        nb["when"] = when
        nb["steps"] = sub
        out_branches.append(nb)
        if out_cols is not None:
            for c in sub_cols:
                if c not in out_cols:
                    out_cols.append(c)
    return {"op": "branch", "branches": out_branches,
            "merge": {"strategy": "concat"}}, out_cols


OPS["branch"] = norm_branch

# ---------------------------------------------------------------------------
# Sub-pipelines (defs / call)
# ---------------------------------------------------------------------------

NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Validation context: raw defs, collected calls (per def body), def path builder.
CTX = {"defs": {}, "calls": None, "norm_defs": {}}


def def_path(name):
    return "defs[%s]" % name


def _check_param_value(v, path):
    if isinstance(v, dict):
        raise schema_err("ETL_ERROR: params values must not be objects", path)
    if isinstance(v, list):
        for x in v:
            _check_param_value(x, path)


def norm_call(step, path, cols):
    npath = path + ".name"
    if "name" not in step:
        raise schema_err("ETL_ERROR: missing required field 'name'", npath)
    name = step["name"]
    if not isinstance(name, str):
        raise schema_err("ETL_ERROR: field 'name' must be a string", npath)
    name = name.strip()
    if not NAME_RE.match(name):
        raise schema_err("ETL_ERROR: invalid definition name '%s'" % name, npath)
    params = step.get("params")
    ppath = path + ".params"
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise schema_err("ETL_ERROR: 'params' must be an object", ppath)
    for k, v in params.items():
        _check_param_value(v, "%s.%s" % (ppath, k))
    defs = CTX["defs"]
    if name not in defs:
        raise ETLError("UNKNOWN_DEF", "ETL_ERROR: unknown definition '%s'" % name, npath)
    if CTX["calls"] is not None:
        CTX["calls"].append((name, npath))
    elif cols is not None:
        # Propagate known columns through the (acyclic) definition body.
        _, cols = normalize_steps(defs[name]["steps"], cols, def_path(name) + ".steps")
    return {"op": "call", "name": name, "params": dict(params)}, cols


OPS["call"] = norm_call


def validate_defs(req):
    """Validates top-level defs, detects recursion, returns normalized defs."""
    defs = req.get("defs")
    if defs is None:
        defs = {}
    if not isinstance(defs, dict):
        raise schema_err("ETL_ERROR: 'defs' must be an object", "defs")
    for name, d in defs.items():
        dpath = def_path(name)
        if not NAME_RE.match(name):
            raise schema_err("ETL_ERROR: invalid definition name '%s'" % name, dpath)
        if not isinstance(d, dict):
            raise schema_err("ETL_ERROR: definition must be an object", dpath)
        if "steps" not in d:
            raise schema_err("ETL_ERROR: missing required field 'steps'", dpath + ".steps")
        if not isinstance(d["steps"], list):
            raise schema_err("ETL_ERROR: 'steps' must be an array", dpath + ".steps")
    CTX["defs"] = defs
    norm_defs = {}
    graph = {}
    try:
        for name, d in defs.items():
            CTX["calls"] = []
            norm_defs[name], _ = normalize_steps(d["steps"], None, def_path(name) + ".steps")
            graph[name] = CTX["calls"]
    finally:
        CTX["calls"] = None
    # Cycle detection (DFS in definition order).
    state = {}

    def visit(name):
        state[name] = 1
        for callee, cpath in graph[name]:
            st = state.get(callee)
            if st == 1:
                raise ETLError("RECURSION_FORBIDDEN",
                               "ETL_ERROR: recursive call to '%s'" % callee, cpath)
            if st is None:
                visit(callee)
        state[name] = 2

    for name in defs:
        if name not in state:
            visit(name)
    CTX["norm_defs"] = norm_defs
    return norm_defs


def normalize_steps(steps, cols, base="pipeline.steps"):
    normalized = []
    for i, step in enumerate(steps):
        path = "%s[%d]" % (base, i)
        if not isinstance(step, dict):
            raise schema_err("ETL_ERROR: step must be an object", path)
        if "op" not in step:
            raise schema_err("ETL_ERROR: step is missing 'op'", path + ".op")
        op = step["op"]
        if not isinstance(op, str):
            raise schema_err("ETL_ERROR: 'op' must be a string", path + ".op")
        op = op.strip().lower()
        if not op:
            raise schema_err("ETL_ERROR: 'op' must not be empty", path + ".op")
        if op not in OPS:
            raise ETLError("UNKNOWN_OP", "ETL_ERROR: unsupported op '%s'" % op, path + ".op")
        norm, cols = OPS[op](step, path, cols)
        normalized.append(order_step(norm))
    return normalized, cols


def build_segments(req, steps):
    """Returns a list of (raw_steps, base_path, params) segments."""
    if steps is not None:
        return [(steps, "pipeline.steps", {})]
    validate_library(req)
    return resolve_compose(req)


def process(req):
    steps, dataset = validate_request(req)
    validate_defs(req)
    segments = build_segments(req, steps)
    # Column tracking only when the dataset gives us a known schema.
    cols = None
    if dataset:
        cols = list(dict.fromkeys(k for row in dataset for k in row))
    normalized = []
    for seg_steps, base, _ in segments:
        norm, cols = normalize_steps(seg_steps, cols, base)
        normalized.extend(norm)
    return {"status": "ok", "normalized": {"steps": normalized}}


# ---------------------------------------------------------------------------
# Library / compose
# ---------------------------------------------------------------------------

def lib_path(ns, name):
    return "library.%s.defs.%s" % (ns, name)


def validate_library(req):
    lib = req.get("library")
    if lib is None:
        lib = {}
    if not isinstance(lib, dict):
        raise schema_err("ETL_ERROR: 'library' must be an object", "library")
    for ns, entry in lib.items():
        npath = "library.%s" % ns
        if not ns or ":" in ns:
            raise schema_err("ETL_ERROR: invalid namespace name '%s'" % ns, npath)
        if not isinstance(entry, dict):
            raise schema_err("ETL_ERROR: namespace must be an object", npath)
        if "defs" not in entry:
            raise schema_err("ETL_ERROR: missing required field 'defs'", npath + ".defs")
        defs = entry["defs"]
        if not isinstance(defs, dict):
            raise schema_err("ETL_ERROR: 'defs' must be an object", npath + ".defs")
        for name, d in defs.items():
            dpath = lib_path(ns, name)
            if not name or ":" in name:
                raise schema_err("ETL_ERROR: invalid definition name '%s'" % name, dpath)
            if not isinstance(d, dict):
                raise schema_err("ETL_ERROR: definition must be an object", dpath)
            if "steps" not in d:
                raise schema_err("ETL_ERROR: missing required field 'steps'", dpath + ".steps")
            if not isinstance(d["steps"], list):
                raise schema_err("ETL_ERROR: 'steps' must be an array", dpath + ".steps")
            normalize_steps(d["steps"], None, dpath + ".steps")
    return lib


def resolve_compose(req):
    lib = req.get("library") or {}
    compose = req["compose"]
    if not isinstance(compose, list):
        raise schema_err("ETL_ERROR: 'compose' must be an array", "compose")
    segments = []
    for i, item in enumerate(compose):
        ipath = "compose[%d]" % i
        if not isinstance(item, dict):
            raise schema_err("ETL_ERROR: compose entry must be an object", ipath)
        has_ref, has_steps = "ref" in item, "steps" in item
        if has_ref and has_steps:
            raise schema_err("ETL_ERROR: compose entry must have either 'ref' or 'steps', not both",
                             ipath)
        if has_steps:
            if not isinstance(item["steps"], list):
                raise schema_err("ETL_ERROR: 'steps' must be an array", ipath + ".steps")
            segments.append((item["steps"], ipath + ".steps", {}))
            continue
        if not has_ref:
            raise schema_err("ETL_ERROR: compose entry requires 'ref' or 'steps'", ipath + ".ref")
        rpath = ipath + ".ref"
        ref = item["ref"]
        if not isinstance(ref, str):
            raise schema_err("ETL_ERROR: 'ref' must be a string", rpath)
        ref = ref.strip()
        parts = ref.split(":")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            raise schema_err("ETL_ERROR: invalid reference '%s' (expected 'ns:name')" % ref, rpath)
        params = item.get("params", {})
        if not isinstance(params, dict):
            raise schema_err("ETL_ERROR: 'params' must be an object", ipath + ".params")
        ns, name = parts
        if ns not in lib:
            raise ETLError("UNKNOWN_NAMESPACE", "ETL_ERROR: unknown namespace '%s'" % ns, rpath)
        if name not in lib[ns]["defs"]:
            raise ETLError("UNKNOWN_LIB_REF",
                           "ETL_ERROR: unknown definition '%s' in namespace '%s'" % (name, ns),
                           rpath)
        segments.append((lib[ns]["defs"][name]["steps"], lib_path(ns, name) + ".steps",
                         dict(params)))
    return segments


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

def missing_col(col, path):
    return ETLError("MISSING_COLUMN", "ETL_ERROR: column '%s' not found in row" % col, path)


def exec_select(step, path, rows, raw, params):
    columns = step["columns"]
    out = []
    for row in rows:
        new = {}
        for i, c in enumerate(columns):
            if c not in row:
                raise missing_col(c, "%s.columns[%d]" % (path, i))
            new[c] = row[c]
        out.append(new)
    return out


def run_expr(ast, row, fpath, params):
    try:
        return evaluate(ast, row, params)
    except EvalError as e:
        raise ETLError("EXECUTION_FAILED", "ETL_ERROR: %s" % e, fpath)
    except RecursionError:
        raise ETLError("EXECUTION_FAILED", "ETL_ERROR: expression too deeply nested", fpath)


def exec_filter(step, path, rows, raw, params):
    fpath = path + ".where"
    ast = parse_expr(step["where"], fpath)
    return [row for row in rows if truthy(run_expr(ast, row, fpath, params))]


def exec_map(step, path, rows, raw, params):
    fpath = path + ".expr"
    ast = parse_expr(step["expr"], fpath)
    as_ = step["as"]
    out = []
    for row in rows:
        value = run_expr(ast, row, fpath, params)
        new = dict(row)
        new[as_] = value
        out.append(new)
    return out


def exec_rename(step, path, rows, raw, params):
    mapping, key_paths = rename_mapping(raw, path)
    out = []
    for row in rows:
        cur = row
        for src, dst in mapping.items():
            if src not in cur:
                raise missing_col(src, key_paths[src])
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


def exec_limit(step, path, rows, raw, params):
    return rows[:step["n"]]


def exec_branch(step, path, rows, raw, params):
    branches = step["branches"]
    conds = []
    for j, br in enumerate(branches):
        wpath = "%s.branches[%d].when" % (path, j)
        ast = None if br["when"] == "otherwise" else parse_expr(br["when"], wpath)
        conds.append((ast, wpath))
    buckets = [[] for _ in branches]
    for row in rows:
        for j, (ast, wpath) in enumerate(conds):
            if ast is None or truthy(run_expr(ast, row, wpath, params)):
                buckets[j].append(row)
                break
    out = []
    for j, br in enumerate(branches):
        raw_steps = raw["branches"][j]["steps"]
        out.extend(run_steps(br["steps"], raw_steps, buckets[j],
                             "%s.branches[%d].steps" % (path, j), params))
    return out


def run_steps(norm_steps, raw_steps, rows, base, params):
    for i, (norm, raw) in enumerate(zip(norm_steps, raw_steps)):
        rows = EXECUTORS[norm["op"]](norm, "%s[%d]" % (base, i), rows, raw, params)
    return rows


def exec_call(step, path, rows, raw, params):
    name = step["name"]
    return run_steps(CTX["norm_defs"][name], CTX["defs"][name]["steps"], rows,
                     def_path(name) + ".steps", step["params"])


EXECUTORS = {
    "select": exec_select,
    "filter": exec_filter,
    "map": exec_map,
    "rename": exec_rename,
    "limit": exec_limit,
    "branch": exec_branch,
    "call": exec_call,
}


def execute(req):
    steps, dataset = validate_request(req)
    validate_defs(req)
    segments = build_segments(req, steps)
    # Validate statically (schema, expressions); column existence is checked per row.
    prepared = [(normalize_steps(seg, None, base)[0], seg, base, params)
                for seg, base, params in segments]
    rows = [dict(r) for r in dataset]
    for normalized, seg, base, params in prepared:
        rows = run_steps(normalized, seg, rows, base, params)
    return {
        "status": "ok",
        "data": rows,
        "metrics": {"rows_in": len(dataset), "rows_out": len(rows)},
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

TRUE_VALUES = {"true", "1", "yes", "on"}
FALSE_VALUES = {"false", "0", "no", "off"}


def parse_args(argv):
    execute_flag = False
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--execute":
            if i + 1 < len(argv) and argv[i + 1].lower() in TRUE_VALUES | FALSE_VALUES:
                execute_flag = argv[i + 1].lower() in TRUE_VALUES
                i += 2
                continue
            execute_flag = True
        elif a.startswith("--execute="):
            execute_flag = a.split("=", 1)[1].strip().lower() in TRUE_VALUES
        elif a == "--no-execute":
            execute_flag = False
        i += 1
    return execute_flag


def main(argv=None):
    execute_flag = parse_args(sys.argv[1:] if argv is None else argv)
    raw = sys.stdin.read()
    try:
        try:
            req = json.loads(raw)
        except ValueError as e:
            raise schema_err("ETL_ERROR: invalid JSON input: %s" % e, "")
        result = execute(req) if execute_flag else process(req)
    except ETLError as e:
        out = {"status": "error", "error_code": e.code, "message": e.message, "path": e.path}
        sys.stdout.write(json.dumps(out) + "\n")
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
