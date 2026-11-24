#!/usr/bin/env python3
"""ETL pipeline specification parser / validator / normalizer / executor.

Reads a JSON request from STDIN, writes a JSON response to STDOUT.
Exit code 0 on success, 1 on error.

Usage:
    python etl_pipeline.py [--execute [true|false]]
"""
import json
import math
import re
import sys

SUPPORTED_OPS = ("select", "filter", "map", "rename", "limit", "branch", "call")
NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class ETLError(Exception):
    def __init__(self, code, message, path):
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path


def schema_err(msg, path):
    return ETLError("SCHEMA_VALIDATION_FAILED", msg, path)


class ExprError(ValueError):
    pass


class EvalError(Exception):
    pass


# --------------------------------------------------------------------------
# Expression tokenizer
# --------------------------------------------------------------------------

# Keyword forms kept for backwards compatibility with checkpoint 1.
KEYWORDS = {"and": "&&", "or": "||", "not": "!"}
LITERALS = {
    "true": True, "false": False, "null": None,
    "True": True, "False": False, "None": None,
}
TWO_CHAR_OPS = (">=", "<=", "==", "!=", "&&", "||")
ONE_CHAR_OPS = "+-*/<>()!"
# Characters that may form (unsupported) operators.
OP_CHARS = "*/^%&|=~<>!+-"
BAD_OP_CHARS = "^%&|=~"


def _read_op_run(src, i, chars):
    j = i
    while j < len(src) and src[j] in chars:
        j += 1
    return src[i:j]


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
            seen_exp = False
            while j < n:
                ch = src[j]
                if ch.isdigit():
                    j += 1
                elif ch == "." and not seen_dot and not seen_exp:
                    seen_dot = True
                    j += 1
                elif ch in "eE" and not seen_exp and j + 1 < n and (
                    src[j + 1].isdigit()
                    or (src[j + 1] in "+-" and j + 2 < n and src[j + 2].isdigit())
                ):
                    seen_exp = True
                    j += 2
                else:
                    break
            if j < n and (src[j].isalpha() or src[j] == "_" or src[j] == "."):
                raise ExprError("malformed number at position %d" % i)
            text = src[i:j]
            if seen_dot or seen_exp:
                val = float(text)
            else:
                val = int(text)
            tokens.append(("lit", val))
            i = j
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (src[j].isalnum() or src[j] == "_"):
                j += 1
            word = src[i:j]
            if word in KEYWORDS:
                tokens.append(("op", KEYWORDS[word]))
            elif word in LITERALS:
                tokens.append(("lit", LITERALS[word]))
            else:
                tokens.append(("ident", word))
            i = j
            # member access: ident '.' ident
            while i < n and src[i] == "." and word not in KEYWORDS and word not in LITERALS:
                k = i + 1
                if k < n and (src[k].isalpha() or src[k] == "_"):
                    m = k
                    while m < n and (src[m].isalnum() or src[m] == "_"):
                        m += 1
                    tokens.append(("member", src[k:m]))
                    i = m
                else:
                    raise ExprError("expected member name after '.' at position %d" % i)
            continue
        if c in ("'", '"'):
            q = c
            j = i + 1
            buf = []
            escapes = {"n": "\n", "t": "\t", "r": "\r"}
            while j < n and src[j] != q:
                if src[j] == "\\" and j + 1 < n:
                    buf.append(escapes.get(src[j + 1], src[j + 1]))
                    j += 2
                    continue
                buf.append(src[j])
                j += 1
            if j >= n:
                raise ExprError("unterminated string literal")
            tokens.append(("lit", "".join(buf)))
            i = j + 1
            continue
        two = src[i:i + 2]
        if two in TWO_CHAR_OPS:
            # Reject things like '===', '&&&', '|||' as a whole.
            nxt = src[i + 2:i + 3]
            if nxt and nxt in BAD_OP_CHARS and two in ("==", "&&", "||"):
                raise ExprError(
                    "unsupported operator '%s'" % _read_op_run(src, i, BAD_OP_CHARS)
                )
            tokens.append(("op", two))
            i += 2
            continue
        if c in "*/" and i + 1 < n and src[i + 1] in "*/" + BAD_OP_CHARS:
            raise ExprError(
                "unsupported operator '%s'" % _read_op_run(src, i, "*/" + BAD_OP_CHARS)
            )
        if c in ONE_CHAR_OPS:
            tokens.append(("op", c))
            i += 1
            continue
        if c in BAD_OP_CHARS:
            raise ExprError(
                "unsupported operator '%s'" % _read_op_run(src, i, BAD_OP_CHARS)
            )
        raise ExprError("unexpected character %r at position %d" % (c, i))
    return tokens


# --------------------------------------------------------------------------
# Expression parser -> AST
#   ("lit", value) | ("ident", name) | ("un", op, node) | ("bin", op, l, r)
# --------------------------------------------------------------------------

class ExprParser:
    """Grammar (lowest to highest precedence):
        or     := and ('||' and)*
        and    := eq ('&&' eq)*
        eq     := rel (('=='|'!=') rel)*
        rel    := add (('<'|'<='|'>'|'>=') add)*
        add    := mul (('+'|'-') mul)*
        mul    := unary (('*'|'/') unary)*
        unary  := ('!'|'-'|'+') unary | primary
        primary:= literal | ident | '(' or ')'
    """

    LEVELS = (
        ("||",),
        ("&&",),
        ("==", "!="),
        ("<", "<=", ">", ">="),
        ("+", "-"),
        ("*", "/"),
    )

    def __init__(self, tokens):
        self.toks = tokens
        self.pos = 0
        self.idents = []

    def peek(self):
        return self.toks[self.pos] if self.pos < len(self.toks) else None

    def accept_op(self, ops):
        t = self.peek()
        if t is not None and t[0] == "op" and t[1] in ops:
            self.pos += 1
            return t[1]
        return None

    def parse(self):
        if not self.toks:
            raise ExprError("empty expression")
        node = self.parse_level(0)
        if self.pos != len(self.toks):
            raise ExprError("unexpected token %r" % (self.peek()[1],))
        return node

    def parse_level(self, lvl):
        if lvl >= len(self.LEVELS):
            return self.parse_unary()
        node = self.parse_level(lvl + 1)
        while True:
            op = self.accept_op(self.LEVELS[lvl])
            if op is None:
                return node
            right = self.parse_level(lvl + 1)
            node = ("bin", op, node, right)

    def parse_unary(self):
        op = self.accept_op(("!", "-", "+"))
        if op is not None:
            return ("un", op, self.parse_unary())
        return self.parse_primary()

    def parse_primary(self):
        t = self.peek()
        if t is None:
            raise ExprError("unexpected end of expression")
        kind, val = t
        if kind == "lit":
            self.pos += 1
            return ("lit", val)
        if kind == "ident":
            self.pos += 1
            members = []
            while self.peek() is not None and self.peek()[0] == "member":
                members.append(self.peek()[1])
                self.pos += 1
            if val == "params":
                if len(members) > 1:
                    raise ExprError("nested member access is not supported")
                if members:
                    return ("param", members[0])
                return ("params",)
            if members:
                raise ExprError("member access is only supported on 'params'")
            self.idents.append(val)
            return ("ident", val)
        if kind == "op" and val == "(":
            self.pos += 1
            node = self.parse_level(0)
            if not self.accept_op((")",)):
                raise ExprError("missing closing parenthesis")
            return node
        raise ExprError("unexpected token %r" % (val,))


def parse_expr(src, path):
    try:
        return ExprParser(tokenize(src)).parse()
    except ExprError as e:
        raise ETLError("BAD_EXPR", str(e), path)


def validate_expr(src, path):
    parse_expr(src, path)


# --------------------------------------------------------------------------
# Expression evaluation
# --------------------------------------------------------------------------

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


def same_type(a, b):
    if is_num(a) and is_num(b):
        return True
    if isinstance(a, bool) and isinstance(b, bool):
        return True
    if isinstance(a, str) and isinstance(b, str):
        return True
    if isinstance(a, list) and isinstance(b, list):
        return True
    if isinstance(a, dict) and isinstance(b, dict):
        return True
    return False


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


def norm_num(v):
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return None
        if v.is_integer() and abs(v) < 2 ** 53:
            return int(v)
    return v


def evaluate(node, row, params=None):
    if params is None:
        params = {}
    kind = node[0]
    if kind == "lit":
        return node[1]
    if kind == "param":
        return params.get(node[1])
    if kind == "params":
        return params
    if kind == "ident":
        return row.get(node[1])
    if kind == "un":
        op = node[1]
        v = evaluate(node[2], row, params)
        if op == "!":
            return not truthy(v)
        if v is None:
            return None
        if not is_num(v):
            raise EvalError(
                "unary '%s' requires a number, got %s" % (op, type_name(v))
            )
        return norm_num(-v if op == "-" else v)
    # binary
    op = node[1]
    if op == "&&":
        left = evaluate(node[2], row, params)
        if not truthy(left):
            return False
        return truthy(evaluate(node[3], row, params))
    if op == "||":
        left = evaluate(node[2], row, params)
        if truthy(left):
            return True
        return truthy(evaluate(node[3], row, params))
    a = evaluate(node[2], row, params)
    b = evaluate(node[3], row, params)
    if op in ("==", "!="):
        if a is None or b is None or not same_type(a, b):
            return False
        return (a == b) if op == "==" else (a != b)
    if op in ("<", "<=", ">", ">="):
        if a is None or b is None or not same_type(a, b):
            return False
        if isinstance(a, (list, dict)):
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
        raise EvalError(
            "operator '%s' not supported for %s and %s"
            % (op, type_name(a), type_name(b))
        )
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
            if isinstance(a, int) and isinstance(b, int) and a % b == 0:
                r = a // b
            else:
                r = a / b
    except OverflowError:
        return None
    return norm_num(r)


# --------------------------------------------------------------------------
# Step validation / normalization
# --------------------------------------------------------------------------

def require_trimmed_string(step, field, path):
    fpath = "%s.%s" % (path, field)
    if field not in step:
        raise schema_err("missing required field '%s'" % field, fpath)
    val = step[field]
    if not isinstance(val, str):
        raise schema_err("field '%s' must be a string" % field, fpath)
    val = val.strip()
    if not val:
        raise schema_err("field '%s' must not be empty" % field, fpath)
    return val


def normalize_step(step, path):
    if not isinstance(step, dict):
        raise schema_err("step must be an object", path)
    if "op" not in step:
        raise schema_err("missing required field 'op'", path + ".op")
    raw_op = step["op"]
    if not isinstance(raw_op, str):
        raise schema_err("field 'op' must be a string", path + ".op")
    op = raw_op.strip().lower()
    if not op:
        raise schema_err("field 'op' must not be empty", path + ".op")
    if op not in SUPPORTED_OPS:
        raise ETLError("UNKNOWN_OP", "unsupported op '%s'" % op, path + ".op")

    out = {}
    if op == "select":
        cpath = path + ".columns"
        if "columns" not in step:
            raise schema_err("missing required field 'columns'", cpath)
        cols = step["columns"]
        if not isinstance(cols, list):
            raise schema_err("field 'columns' must be an array of strings", cpath)
        if not cols:
            raise schema_err("field 'columns' must not be empty", cpath)
        for j, c in enumerate(cols):
            if not isinstance(c, str):
                raise schema_err("column name must be a string", "%s[%d]" % (cpath, j))
            if c.strip() == "":
                raise schema_err("column name must not be empty", "%s[%d]" % (cpath, j))
        out["columns"] = list(cols)
    elif op == "filter":
        where = require_trimmed_string(step, "where", path)
        validate_expr(where, path + ".where")
        out["where"] = where
    elif op == "map":
        as_ = require_trimmed_string(step, "as", path)
        expr = require_trimmed_string(step, "expr", path)
        validate_expr(expr, path + ".expr")
        out["as"] = as_
        out["expr"] = expr
    elif op == "rename":
        has_mapping = "mapping" in step
        has_from = "from" in step
        has_to = "to" in step
        if has_mapping and (has_from or has_to):
            raise schema_err(
                "rename must use either 'mapping' or 'from'/'to', not both",
                path + ".mapping",
            )
        if has_mapping:
            mpath = path + ".mapping"
            mapping = step["mapping"]
            if not isinstance(mapping, dict):
                raise schema_err("field 'mapping' must be an object", mpath)
            if not mapping:
                raise schema_err("field 'mapping' must not be empty", mpath)
            for k, v in mapping.items():
                if k.strip() == "":
                    raise schema_err("mapping key must not be empty", mpath)
                if not isinstance(v, str):
                    raise schema_err("mapping value must be a string", "%s.%s" % (mpath, k))
                if v.strip() == "":
                    raise schema_err("mapping value must not be empty", "%s.%s" % (mpath, k))
            out["mapping"] = dict(mapping)
        elif has_from or has_to:
            frm = require_trimmed_string(step, "from", path)
            to = require_trimmed_string(step, "to", path)
            out["mapping"] = {frm: to}
        else:
            raise schema_err(
                "rename requires 'mapping' or 'from' and 'to'", path + ".mapping"
            )
    elif op == "limit":
        npath = path + ".n"
        if "n" not in step:
            raise schema_err("missing required field 'n'", npath)
        n = step["n"]
        if isinstance(n, bool) or not isinstance(n, int):
            raise schema_err("field 'n' must be an integer", npath)
        if n < 0:
            raise schema_err("field 'n' must be >= 0", npath)
        out["n"] = n
    elif op == "branch":
        out.update(normalize_branch(step, path))
    elif op == "call":
        out.update(normalize_call(step, path))

    result = {"op": op}
    for k in sorted(out):
        result[k] = out[k]
    return result


# Names of definitions available during normalization (None = no check).
_DEF_NAMES = None


def is_scalar(v):
    return v is None or isinstance(v, (bool, int, float, str))


def normalize_call(step, path):
    npath = path + ".name"
    if "name" not in step:
        raise schema_err("missing required field 'name'", npath)
    name = step["name"]
    if not isinstance(name, str):
        raise schema_err("field 'name' must be a string", npath)
    if not NAME_RE.match(name):
        raise schema_err("field 'name' must match ^[A-Za-z_][A-Za-z0-9_]*$", npath)
    ppath = path + ".params"
    params = step.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise schema_err("field 'params' must be an object", ppath)
    for k, v in params.items():
        kpath = "%s.%s" % (ppath, k)
        if isinstance(v, list):
            for j, item in enumerate(v):
                if not is_scalar(item):
                    raise schema_err(
                        "param array items must be scalars", "%s[%d]" % (kpath, j)
                    )
        elif not is_scalar(v):
            raise schema_err("param values must be scalars or arrays", kpath)
    if _DEF_NAMES is not None and name not in _DEF_NAMES:
        raise ETLError("UNKNOWN_DEF", "unknown definition '%s'" % name, npath)
    return {"name": name, "params": dict(params)}


def def_path(name):
    return "defs[%s].steps" % name


def parse_defs(request):
    defs = request.get("defs")
    if defs is None:
        return {}
    if not isinstance(defs, dict):
        raise schema_err("field 'defs' must be an object", "defs")
    for name, d in defs.items():
        dpath = "defs[%s]" % name
        if not NAME_RE.match(name):
            raise schema_err("definition name must match ^[A-Za-z_][A-Za-z0-9_]*$", dpath)
        if not isinstance(d, dict):
            raise schema_err("definition must be an object", dpath)
        if "steps" not in d:
            raise schema_err("missing required field 'steps'", dpath + ".steps")
        if not isinstance(d["steps"], list):
            raise schema_err("field 'steps' must be an array", dpath + ".steps")
    return defs


def iter_calls(steps, base):
    """Yield (name, path_of_name) for each call step, in order, recursing into branches."""
    for i, st in enumerate(steps):
        path = "%s[%d]" % (base, i)
        if st["op"] == "call":
            yield st["name"], path + ".name"
        elif st["op"] == "branch":
            for j, br in enumerate(st["branches"]):
                for c in iter_calls(br["steps"], "%s.branches[%d].steps" % (path, j)):
                    yield c


def check_recursion(main_steps, ndefs):
    done = set()

    def visit(name, stack):
        if name in done:
            return
        stack.append(name)
        for callee, cpath in iter_calls(ndefs[name], def_path(name)):
            if callee in stack:
                raise ETLError(
                    "RECURSION_FORBIDDEN",
                    "recursive call to '%s'" % callee,
                    cpath,
                )
            visit(callee, stack)
        stack.pop()
        done.add(name)

    for callee, _ in iter_calls(main_steps, "pipeline.steps"):
        visit(callee, [])
    for name in ndefs:
        visit(name, [])


def malformed(msg, path):
    return ETLError("MALFORMED_STEP", msg, path)


def normalize_steps(steps, path):
    if not isinstance(steps, list):
        raise schema_err("field 'steps' must be an array", path)
    return [normalize_step(st, "%s[%d]" % (path, i)) for i, st in enumerate(steps)]


def normalize_branch(step, path):
    bpath = path + ".branches"
    if "branches" not in step:
        raise schema_err("missing required field 'branches'", bpath)
    branches = step["branches"]
    if not isinstance(branches, list):
        raise schema_err("field 'branches' must be an array", bpath)
    if not branches:
        raise malformed("field 'branches' must not be empty", bpath)
    seen_otherwise = False
    out_branches = []
    for j, br in enumerate(branches):
        jpath = "%s[%d]" % (bpath, j)
        if not isinstance(br, dict):
            raise schema_err("branch must be an object", jpath)
        nb = {}
        if "id" in br and br["id"] is not None:
            if not isinstance(br["id"], str):
                raise schema_err("field 'id' must be a string", jpath + ".id")
            nb["id"] = br["id"]
        when = require_trimmed_string(br, "when", jpath)
        if seen_otherwise:
            raise malformed(
                "'otherwise' branch must be last and appear at most once", bpath
            )
        if when.lower() == "otherwise":
            seen_otherwise = True
            when = "otherwise"
        else:
            validate_expr(when, jpath + ".when")
        nb["when"] = when
        if "steps" not in br:
            raise schema_err("missing required field 'steps'", jpath + ".steps")
        nb["steps"] = normalize_steps(br["steps"], jpath + ".steps")
        out_branches.append(nb)
    mpath = path + ".merge"
    merge = step.get("merge")
    if merge is None:
        merge = {}
    if not isinstance(merge, dict):
        raise schema_err("field 'merge' must be an object", mpath)
    strategy = merge.get("strategy")
    if strategy is None:
        strategy = "concat"
    if not isinstance(strategy, str):
        raise schema_err("field 'strategy' must be a string", mpath + ".strategy")
    strategy = strategy.strip().lower()
    if strategy != "concat":
        raise schema_err(
            "unsupported merge strategy '%s'" % strategy, mpath + ".strategy"
        )
    return {"branches": out_branches, "merge": {"strategy": "concat"}}


def lib_path(ns, name):
    return "library.%s.defs.%s.steps" % (ns, name)


def parse_library(request):
    lib = request.get("library")
    if lib is None:
        return {}
    if not isinstance(lib, dict):
        raise schema_err("field 'library' must be an object", "library")
    for ns, entry in lib.items():
        npath = "library.%s" % ns
        if not isinstance(entry, dict):
            raise schema_err("namespace must be an object", npath)
        defs = entry.get("defs")
        if defs is None:
            defs = {}
        if not isinstance(defs, dict):
            raise schema_err("field 'defs' must be an object", npath + ".defs")
        for name, d in defs.items():
            dpath = "%s.defs.%s" % (npath, name)
            if not isinstance(d, dict):
                raise schema_err("definition must be an object", dpath)
            if "steps" not in d:
                raise schema_err("missing required field 'steps'", dpath + ".steps")
            if not isinstance(d["steps"], list):
                raise schema_err("field 'steps' must be an array", dpath + ".steps")
    return lib


def parse_compose(request, lib):
    """Return list of segments: (raw_steps, base_path, params, lib_key)."""
    compose = request["compose"]
    if not isinstance(compose, list):
        raise schema_err("field 'compose' must be an array", "compose")
    segments = []
    for i, item in enumerate(compose):
        ipath = "compose[%d]" % i
        if not isinstance(item, dict):
            raise schema_err("compose item must be an object", ipath)
        has_ref = "ref" in item
        has_steps = "steps" in item
        if has_ref and has_steps:
            raise schema_err("compose item must have either 'ref' or 'steps', not both", ipath)
        if has_ref:
            ref = item["ref"]
            rpath = ipath + ".ref"
            if not isinstance(ref, str):
                raise schema_err("field 'ref' must be a string", rpath)
            parts = ref.split(":")
            if len(parts) != 2 or not parts[0] or not parts[1]:
                raise schema_err("field 'ref' must have the form 'ns:name'", rpath)
            ns, name = parts
            params = item.get("params", {})
            if params is None:
                params = {}
            if not isinstance(params, dict):
                raise schema_err("field 'params' must be an object", ipath + ".params")
            if ns not in lib:
                raise ETLError("UNKNOWN_NAMESPACE", "unknown namespace '%s'" % ns, rpath)
            defs = lib[ns].get("defs") or {}
            if name not in defs:
                raise ETLError(
                    "UNKNOWN_LIB_REF", "unknown definition '%s' in namespace '%s'" % (name, ns), rpath
                )
            segments.append((defs[name]["steps"], lib_path(ns, name), dict(params), (ns, name)))
        elif has_steps:
            steps = item["steps"]
            if not isinstance(steps, list):
                raise schema_err("field 'steps' must be an array", ipath + ".steps")
            segments.append((steps, ipath + ".steps", {}, None))
        else:
            raise schema_err("compose item requires 'ref' or 'steps'", ipath)
    return segments


def parse_request(request):
    if not isinstance(request, dict):
        raise schema_err("request must be a JSON object", "")
    if "compose" in request:
        return parse_composed_request(request)
    if "pipeline" not in request:
        raise schema_err("missing required field 'pipeline'", "pipeline")
    pipeline = request["pipeline"]
    if not isinstance(pipeline, dict):
        raise schema_err("field 'pipeline' must be an object", "pipeline")
    if "steps" not in pipeline:
        raise schema_err("missing required field 'steps'", "pipeline.steps")
    steps = pipeline["steps"]
    if not isinstance(steps, list):
        raise schema_err("field 'steps' must be an array", "pipeline.steps")
    dataset = parse_dataset(request)

    global _DEF_NAMES
    defs = parse_defs(request)
    _DEF_NAMES = set(defs)
    try:
        ndefs = {}
        for name, d in defs.items():
            ndefs[name] = normalize_steps(d["steps"], def_path(name))
        normalized = normalize_steps(steps, "pipeline.steps")
    finally:
        _DEF_NAMES = None
    check_recursion(normalized, ndefs)
    return normalized, dataset, ndefs, [(normalized, "pipeline.steps", {})]


def parse_dataset(request):
    if "dataset" not in request:
        raise schema_err("missing required field 'dataset'", "dataset")
    dataset = request["dataset"]
    if not isinstance(dataset, list):
        raise schema_err("field 'dataset' must be an array", "dataset")
    for i, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_err("dataset rows must be objects", "dataset[%d]" % i)
    return dataset


def parse_composed_request(request):
    pipeline = request.get("pipeline")
    if pipeline is not None and not (isinstance(pipeline, dict) and "steps" not in pipeline):
        raise schema_err("'compose' and 'pipeline.steps' are mutually exclusive", "compose")
    lib = parse_library(request)
    raw_segments = parse_compose(request, lib)
    dataset = parse_dataset(request)

    global _DEF_NAMES
    defs = parse_defs(request)
    _DEF_NAMES = set(defs)
    try:
        ndefs = {}
        for name, d in defs.items():
            ndefs[name] = normalize_steps(d["steps"], def_path(name))
        # Validate all library definitions eagerly.
        nlib = {}
        for ns, entry in lib.items():
            for name, d in (entry.get("defs") or {}).items():
                nlib[(ns, name)] = normalize_steps(d["steps"], lib_path(ns, name))
        segments = []
        for raw, base, params, key in raw_segments:
            if key is not None:
                nsteps = nlib[key]
            else:
                nsteps = normalize_steps(raw, base)
            segments.append((nsteps, base, params))
    finally:
        _DEF_NAMES = None
    normalized = [st for seg in segments for st in seg[0]]
    check_recursion(normalized, ndefs)
    return normalized, dataset, ndefs, segments


def static_column_check(segments, dataset, ndefs=None):
    # Column availability check (only possible when rows are provided).
    if not dataset:
        return
    cols = []
    for row in dataset:
        for k in row:
            if k not in cols:
                cols.append(k)
    available = set(cols)
    for steps, base, _params in segments:
        available = check_columns(steps, available, base, ndefs or {})


def check_columns(normalized, available, base, ndefs=None):
    if ndefs is None:
        ndefs = {}
    for i, step in enumerate(normalized):
        path = "%s[%d]" % (base, i)
        op = step["op"]
        if op == "select":
            for j, c in enumerate(step["columns"]):
                if c not in available:
                    raise ETLError(
                        "MISSING_COLUMN",
                        "column '%s' not found" % c,
                        "%s.columns[%d]" % (path, j),
                    )
            available = set(step["columns"])
        elif op == "rename":
            mapping = step["mapping"]
            for src in mapping:
                if src not in available:
                    raise ETLError(
                        "MISSING_COLUMN",
                        "column '%s' not found" % src,
                        "%s.mapping.%s" % (path, src),
                    )
            new = set(c for c in available if c not in mapping)
            new.update(mapping.values())
            available = new
        elif op == "map":
            available = available | {step["as"]}
        elif op == "branch":
            union = set()
            for j, br in enumerate(step["branches"]):
                union |= check_columns(
                    br["steps"], set(available),
                    "%s.branches[%d].steps" % (path, j), ndefs,
                )
            available = union
        elif op == "call":
            available = check_columns(
                ndefs[step["name"]], set(available), def_path(step["name"]), ndefs
            )
    return available


def process(request):
    normalized, dataset, ndefs, segments = parse_request(request)
    static_column_check(segments, dataset, ndefs)
    result = {"steps": normalized}
    if isinstance(request.get("defs"), dict):
        result["defs"] = {name: {"steps": st} for name, st in ndefs.items()}
    return {"status": "ok", "normalized": result}


# --------------------------------------------------------------------------
# Execution
# --------------------------------------------------------------------------

def rename_key(row, src, dst):
    """Rename key src -> dst keeping src's position; dst overwritten."""
    if src == dst:
        return row
    value = row[src]
    out = {}
    for k, v in row.items():
        if k == dst:
            continue
        if k == src:
            out[dst] = value
        else:
            out[k] = v
    return out


def run_branch(step, rows, path, ndefs, params):
    branches = step["branches"]
    compiled = []
    for j, br in enumerate(branches):
        wpath = "%s.branches[%d].when" % (path, j)
        if br["when"] == "otherwise":
            compiled.append((None, wpath))
        else:
            compiled.append((parse_expr(br["when"], wpath), wpath))
    buckets = [[] for _ in branches]
    for row in rows:
        for j, (ast, wpath) in enumerate(compiled):
            if ast is None:
                buckets[j].append(row)
                break
            try:
                hit = truthy(evaluate(ast, row, params))
            except EvalError as e:
                raise ETLError("EXECUTION_FAILED", str(e), wpath)
            if hit:
                buckets[j].append(row)
                break
    out = []
    for j, br in enumerate(branches):
        out.extend(run_steps(
            br["steps"], buckets[j], "%s.branches[%d].steps" % (path, j),
            ndefs, params,
        ))
    return out


def run_steps(normalized, dataset, base="pipeline.steps", ndefs=None, params=None):
    if ndefs is None:
        ndefs = {}
    if params is None:
        params = {}
    rows = [dict(r) for r in dataset]
    for i, step in enumerate(normalized):
        path = "%s[%d]" % (base, i)
        op = step["op"]
        if op == "select":
            cols = step["columns"]
            new_rows = []
            for row in rows:
                out = {}
                for j, c in enumerate(cols):
                    if c not in row:
                        raise ETLError(
                            "MISSING_COLUMN",
                            "column '%s' not found in row" % c,
                            "%s.columns[%d]" % (path, j),
                        )
                    out[c] = row[c]
                new_rows.append(out)
            rows = new_rows
        elif op == "rename":
            mapping = step["mapping"]
            new_rows = []
            for row in rows:
                for src, dst in mapping.items():
                    if src not in row:
                        raise ETLError(
                            "MISSING_COLUMN",
                            "column '%s' not found in row" % src,
                            "%s.mapping.%s" % (path, src),
                        )
                    row = rename_key(row, src, dst)
                new_rows.append(row)
            rows = new_rows
        elif op == "map":
            epath = path + ".expr"
            ast = parse_expr(step["expr"], epath)
            target = step["as"]
            for row in rows:
                try:
                    row[target] = evaluate(ast, row, params)
                except EvalError as e:
                    raise ETLError("EXECUTION_FAILED", str(e), epath)
        elif op == "filter":
            wpath = path + ".where"
            ast = parse_expr(step["where"], wpath)
            new_rows = []
            for row in rows:
                try:
                    keep = truthy(evaluate(ast, row, params))
                except EvalError as e:
                    raise ETLError("EXECUTION_FAILED", str(e), wpath)
                if keep:
                    new_rows.append(row)
            rows = new_rows
        elif op == "limit":
            rows = rows[: step["n"]]
        elif op == "branch":
            rows = run_branch(step, rows, path, ndefs, params)
        elif op == "call":
            name = step["name"]
            rows = run_steps(
                ndefs[name], rows, def_path(name), ndefs, step["params"]
            )
    return rows


def execute(request):
    normalized, dataset, ndefs, segments = parse_request(request)
    try:
        data = dataset
        for steps, base, params in segments:
            data = run_steps(steps, data, base, ndefs, params)
    except ETLError:
        raise
    except RecursionError:
        raise ETLError("EXECUTION_FAILED", "expression too deeply nested", "pipeline.steps")
    return {
        "status": "ok",
        "data": data,
        "metrics": {"rows_in": len(dataset), "rows_out": len(data)},
    }


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def parse_bool(text):
    t = text.strip().lower()
    if t in ("true", "1", "yes", "on"):
        return True
    if t in ("false", "0", "no", "off"):
        return False
    return None


def parse_args(argv):
    execute_flag = False
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--execute":
            if i + 1 < len(argv) and parse_bool(argv[i + 1]) is not None:
                execute_flag = parse_bool(argv[i + 1])
                i += 2
                continue
            execute_flag = True
        elif a.startswith("--execute="):
            v = parse_bool(a.split("=", 1)[1])
            execute_flag = bool(v)
        i += 1
    return execute_flag


def main():
    execute_flag = parse_args(sys.argv[1:])
    raw = sys.stdin.read()
    try:
        try:
            request = json.loads(raw)
        except ValueError as e:
            raise schema_err("invalid JSON input: %s" % e, "")
        if execute_flag:
            response = execute(request)
        else:
            response = process(request)
    except ETLError as e:
        out = {
            "status": "error",
            "error_code": e.code,
            "message": "ETL_ERROR: " + e.message,
            "path": e.path,
        }
        sys.stdout.write(json.dumps(out) + "\n")
        return 1
    sys.stdout.write(json.dumps(response) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
