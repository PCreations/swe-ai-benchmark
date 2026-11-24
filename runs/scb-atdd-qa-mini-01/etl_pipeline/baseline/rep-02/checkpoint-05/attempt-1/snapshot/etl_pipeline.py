#!/usr/bin/env python3
"""ETL pipeline spec parser: validates and normalizes a pipeline from STDIN."""
import json
import re
import sys


class ETLError(Exception):
    def __init__(self, code, message, path):
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path


SCHEMA = "SCHEMA_VALIDATION_FAILED"
UNKNOWN_OP = "UNKNOWN_OP"
MISSING_COLUMN = "MISSING_COLUMN"
BAD_EXPR = "BAD_EXPR"
EXECUTION_FAILED = "EXECUTION_FAILED"
MALFORMED = "MALFORMED_STEP"
UNKNOWN_DEF = "UNKNOWN_DEF"
RECURSION = "RECURSION_FORBIDDEN"
UNKNOWN_NS = "UNKNOWN_NAMESPACE"
UNKNOWN_LIB = "UNKNOWN_LIB_REF"
NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def fail(code, msg, path):
    raise ETLError(code, "ETL_ERROR: " + msg, path)


# ---------------------------------------------------------------- expressions

KEYWORDS = {"and", "or", "not"}
LITERAL_WORDS = {"true", "false", "null", "none"}
THREE_CHAR_BAD = {"===", "!==", "**=", "<=>", ">>>", "&&&", "|||"}
TWO_CHAR_OPS = {">=", "<=", "==", "!=", "&&", "||"}
TWO_CHAR_BAD = {"**", "^^", "//", "=>", "<>", ">>", "<<", "++", "%%", "=<", "=!",
                "+=", "-=", "*=", "/=", "->", "::", "??", "~~"}
ONE_CHAR_OPS = {"+", "-", "*", "/", ">", "<", "(", ")", "!"}
BAD_OP_CHARS = set("^%&|=~?:@#$`;,[]{}\\")
KW_MAP = {"and": "&&", "or": "||", "not": "!"}


class ExprError(ValueError):
    """Expression error whose message is reported verbatim."""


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
            if j < n and (src[j].isalpha() or src[j] == "_" or src[j] == "."):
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
                if k >= n or src[k] != ".":
                    raise ValueError("'params' is reserved and requires member access")
                k += 1
                while k < n and src[k].isspace():
                    k += 1
                m = k
                if m < n and (src[m].isalpha() or src[m] == "_"):
                    while m < n and (src[m].isalnum() or src[m] == "_"):
                        m += 1
                else:
                    raise ValueError("expected parameter name after 'params.'")
                tokens.append(("param", src[k:m]))
                i = m
                continue
            if low in KEYWORDS:
                tokens.append(("op", KW_MAP[low]))
            elif low in LITERAL_WORDS:
                tokens.append(("lit", low))
            else:
                tokens.append(("ident", word))
            i = j
            continue
        if c in "'\"":
            j = i + 1
            while j < n and src[j] != c:
                if src[j] == "\\":
                    j += 1
                j += 1
            if j >= n:
                raise ValueError("unterminated string literal")
            tokens.append(("str", src[i:j + 1]))
            i = j + 1
            continue
        if src[i:i + 3] in THREE_CHAR_BAD:
            raise ExprError("unsupported operator '%s'" % src[i:i + 3])
        if src[i:i + 2] in TWO_CHAR_BAD:
            raise ExprError("unsupported operator '%s'" % src[i:i + 2])
        if src[i:i + 2] in TWO_CHAR_OPS:
            tokens.append(("op", src[i:i + 2]))
            i += 2
            continue
        if c in ONE_CHAR_OPS:
            tokens.append(("op", c))
            i += 1
            continue
        if c in BAD_OP_CHARS:
            j = i
            while j < n and src[j] in BAD_OP_CHARS:
                j += 1
            raise ExprError("unsupported operator '%s'" % src[i:j])
        raise ValueError("unexpected character %r at position %d" % (c, i))
    return tokens


def decode_string(tok):
    if tok[0] == '"':
        try:
            return json.loads(tok)
        except ValueError:
            pass
    body = tok[1:-1]
    esc = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f"}
    out = []
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body):
            out.append(esc.get(body[i + 1], body[i + 1]))
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def parse_number(text):
    if any(ch in text for ch in ".eE"):
        return float(text)
    return int(text)


class Parser:
    """Recursive-descent parser producing a tuple-based AST."""

    def __init__(self, tokens):
        self.toks = tokens
        self.pos = 0

    def peek(self):
        return self.toks[self.pos] if self.pos < len(self.toks) else (None, None)

    def take(self):
        t = self.peek()
        self.pos += 1
        return t

    def parse(self):
        if not self.toks:
            raise ValueError("empty expression")
        node = self.or_expr()
        if self.pos != len(self.toks):
            raise ValueError("unexpected token %r" % (self.peek()[1],))
        return node

    def binary_level(self, ops, nxt):
        node = nxt()
        while self.peek()[0] == "op" and self.peek()[1] in ops:
            op = self.take()[1]
            node = ("bin", op, node, nxt())
        return node

    def or_expr(self):
        return self.binary_level(("||",), self.and_expr)

    def and_expr(self):
        return self.binary_level(("&&",), self.equality)

    def equality(self):
        return self.binary_level(("==", "!="), self.comparison)

    def comparison(self):
        return self.binary_level((">", ">=", "<", "<="), self.additive)

    def additive(self):
        return self.binary_level(("+", "-"), self.term)

    def term(self):
        return self.binary_level(("*", "/"), self.unary)

    def unary(self):
        if self.peek() == ("op", "!"):
            self.take()
            return ("not", self.unary())
        if self.peek() == ("op", "-"):
            self.take()
            # disallow '--' style consecutive operators
            if self.peek() in (("op", "-"), ("op", "+")):
                raise ValueError("consecutive operators")
            return ("neg", self.unary())
        return self.primary()

    def primary(self):
        kind, val = self.take()
        if kind == "num":
            return ("lit", parse_number(val))
        if kind == "str":
            return ("lit", decode_string(val))
        if kind == "lit":
            return ("lit", {"true": True, "false": False}.get(val))
        if kind == "ident":
            return ("ident", val)
        if kind == "param":
            return ("param", val)
        if (kind, val) == ("op", "("):
            node = self.or_expr()
            if self.take() != ("op", ")"):
                raise ValueError("missing closing parenthesis")
            return node
        if kind is None:
            raise ValueError("unexpected end of expression")
        raise ValueError("unexpected token %r" % (val,))


def parse_expr(src):
    return Parser(tokenize(src)).parse()


def validate_expr(src):
    parse_expr(src)


# ---------------------------------------------------------------- evaluation

class EvalError(Exception):
    pass


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def type_class(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if is_num(v):
        return "num"
    if isinstance(v, str):
        return "str"
    if isinstance(v, list):
        return "list"
    if isinstance(v, dict):
        return "obj"
    return "other"


def type_name(v):
    return {"null": "null", "bool": "boolean", "num": "number", "str": "string",
            "list": "array", "obj": "object"}.get(type_class(v), "value")


def truthy(v):
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    return bool(v)


def tidy_num(v):
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return None
        if v.is_integer() and abs(v) < 2 ** 53:
            return int(v)
    return v


def arith(op, a, b):
    if a is None or b is None:
        return None
    if op == "+" and isinstance(a, str) and isinstance(b, str):
        return a + b
    if not (is_num(a) and is_num(b)):
        raise EvalError("cannot apply '%s' to %s and %s" % (op, type_name(a), type_name(b)))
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
        return None
    return tidy_num(r)


def compare(op, a, b):
    if a is None or b is None:
        return False
    ta, tb = type_class(a), type_class(b)
    if ta != tb:
        return False
    if op == "==":
        return a == b
    if op == "!=":
        return a != b
    if ta not in ("num", "str", "bool"):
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
    if kind == "ident":
        return row.get(node[1])
    if kind == "param":
        return (params or {}).get(node[1])
    if kind == "not":
        return not truthy(evaluate(node[1], row, params))
    if kind == "neg":
        v = evaluate(node[1], row, params)
        if v is None:
            return None
        if not is_num(v):
            raise EvalError("cannot negate %s" % type_name(v))
        return -v
    _, op, left, right = node
    if op == "&&":
        return truthy(evaluate(left, row, params)) and truthy(evaluate(right, row, params))
    if op == "||":
        return truthy(evaluate(left, row, params)) or truthy(evaluate(right, row, params))
    a = evaluate(left, row, params)
    b = evaluate(right, row, params)
    if op in ("+", "-", "*", "/"):
        return arith(op, a, b)
    return compare(op, a, b)


# ---------------------------------------------------------------- validation

def require_nonempty_str(step, key, path, trim=True):
    if key not in step:
        fail(SCHEMA, "missing required field '%s'" % key, path + "." + key)
    v = step[key]
    if not isinstance(v, str):
        fail(SCHEMA, "field '%s' must be a string" % key, path + "." + key)
    t = v.strip()
    if t == "":
        fail(SCHEMA, "field '%s' must not be empty" % key, path + "." + key)
    return t if trim else v


def check_expr(step, key, path):
    expr = require_nonempty_str(step, key, path)
    try:
        validate_expr(expr)
    except ExprError as e:
        fail(BAD_EXPR, str(e), path + "." + key)
    except ValueError as e:
        fail(BAD_EXPR, "invalid expression in '%s': %s" % (key, e), path + "." + key)
    return expr


def norm_select(step, path, cols):
    if "columns" not in step:
        fail(SCHEMA, "missing required field 'columns'", path + ".columns")
    c = step["columns"]
    if not isinstance(c, list):
        fail(SCHEMA, "'columns' must be an array of strings", path + ".columns")
    if not c:
        fail(SCHEMA, "'columns' must not be empty", path + ".columns")
    for j, name in enumerate(c):
        p = "%s.columns[%d]" % (path, j)
        if not isinstance(name, str):
            fail(SCHEMA, "column names must be strings", p)
        if name.strip() == "":
            fail(SCHEMA, "column names must not be empty", p)
    if cols is not None:
        for j, name in enumerate(c):
            if name not in cols:
                fail(MISSING_COLUMN, "unknown column '%s'" % name, "%s.columns[%d]" % (path, j))
        cols = [x for x in c]
    return {"op": "select", "columns": list(c)}, cols


def norm_filter(step, path, cols):
    return {"op": "filter", "where": check_expr(step, "where", path)}, cols


def norm_map(step, path, cols):
    as_ = require_nonempty_str(step, "as", path)
    expr = check_expr(step, "expr", path)
    if cols is not None and as_ not in cols:
        cols = cols + [as_]
    return {"op": "map", "as": as_, "expr": expr}, cols


def norm_rename(step, path, cols):
    has_ft = "from" in step or "to" in step
    has_map = "mapping" in step
    if has_ft and has_map:
        fail(SCHEMA, "rename accepts either 'from'/'to' or 'mapping', not both", path)
    if has_map:
        m = step["mapping"]
        if not isinstance(m, dict):
            fail(SCHEMA, "'mapping' must be an object", path + ".mapping")
        if not m:
            fail(SCHEMA, "'mapping' must not be empty", path + ".mapping")
        for k, v in m.items():
            if k.strip() == "":
                fail(SCHEMA, "mapping keys must not be empty", path + ".mapping")
            if not isinstance(v, str):
                fail(SCHEMA, "mapping values must be strings", path + ".mapping." + k)
            if v.strip() == "":
                fail(SCHEMA, "mapping values must not be empty", path + ".mapping." + k)
        mapping = dict(m)
        src_path = path + ".mapping"
    elif has_ft:
        f = require_nonempty_str(step, "from", path)
        t = require_nonempty_str(step, "to", path)
        mapping = {f: t}
        src_path = path + ".from"
    else:
        fail(SCHEMA, "rename requires 'from'/'to' or 'mapping'", path)
    if cols is not None:
        for k in mapping:
            if k not in cols:
                fail(MISSING_COLUMN, "unknown column '%s'" % k,
                     src_path + "." + k if has_map else src_path)
        new = []
        for c in cols:
            nc = mapping.get(c, c)
            if nc not in new:
                new.append(nc)
        cols = new
    return {"op": "rename", "mapping": mapping}, cols


def norm_limit(step, path, cols):
    if "n" not in step:
        fail(SCHEMA, "missing required field 'n'", path + ".n")
    n = step["n"]
    if isinstance(n, bool) or not isinstance(n, int):
        fail(SCHEMA, "'n' must be an integer", path + ".n")
    if n < 0:
        fail(SCHEMA, "'n' must be >= 0", path + ".n")
    return {"op": "limit", "n": n}, cols


def norm_branch(step, path, cols):
    bpath = path + ".branches"
    if "branches" not in step:
        fail(SCHEMA, "missing required field 'branches'", bpath)
    branches = step["branches"]
    if not isinstance(branches, list):
        fail(SCHEMA, "'branches' must be an array", bpath)
    if not branches:
        fail(MALFORMED, "'branches' must not be empty", bpath)
    whens = []
    for j, br in enumerate(branches):
        p = "%s[%d]" % (bpath, j)
        if not isinstance(br, dict):
            fail(SCHEMA, "branch must be an object", p)
        if "id" in br and br["id"] is not None and not isinstance(br["id"], str):
            fail(SCHEMA, "branch 'id' must be a string", p + ".id")
        if "when" not in br:
            fail(SCHEMA, "missing required field 'when'", p + ".when")
        w = br["when"]
        if not isinstance(w, str):
            fail(SCHEMA, "field 'when' must be a string", p + ".when")
        if w.strip() == "":
            fail(SCHEMA, "field 'when' must not be empty", p + ".when")
        if "steps" not in br:
            fail(SCHEMA, "missing required field 'steps'", p + ".steps")
        if not isinstance(br["steps"], list):
            fail(SCHEMA, "'steps' must be an array", p + ".steps")
        whens.append(w.strip().lower() == "otherwise")
    if sum(whens) > 1:
        fail(MALFORMED, "at most one 'otherwise' branch is allowed", bpath)
    if any(whens) and not whens[-1]:
        fail(MALFORMED, "'otherwise' branch must be last", bpath)
    if "merge" in step and step["merge"] is not None:
        merge = step["merge"]
        if not isinstance(merge, dict):
            fail(SCHEMA, "'merge' must be an object", path + ".merge")
        strat = merge.get("strategy")
        if strat is None:
            strat = "concat"
        if not isinstance(strat, str):
            fail(SCHEMA, "'merge.strategy' must be a string", path + ".merge.strategy")
        if strat.strip().lower() != "concat":
            fail(SCHEMA, "unsupported merge strategy '%s'" % strat, path + ".merge.strategy")
    out_branches = []
    out_cols = None if cols is None else []
    for j, br in enumerate(branches):
        p = "%s[%d]" % (bpath, j)
        nb = {}
        if br.get("id") is not None:
            nb["id"] = br["id"]
        nb["when"] = "otherwise" if whens[j] else check_expr(br, "when", p)
        sub, bcols = normalize_steps(br["steps"], p + ".steps",
                                     None if cols is None else list(cols))
        nb["steps"] = sub
        out_branches.append(nb)
        if out_cols is not None:
            for c in bcols:
                if c not in out_cols:
                    out_cols.append(c)
    return {"op": "branch", "branches": out_branches,
            "merge": {"strategy": "concat"}}, out_cols


class DefContext:
    def __init__(self, defs):
        self.defs = defs  # name -> raw steps list
        self.stack = []


CTX = DefContext({})


def check_params(step, path):
    params = step.get("params", {})
    if params is None:
        params = {}
    if not isinstance(params, dict):
        fail(SCHEMA, "'params' must be an object", path + ".params")

    def ok(v):
        if isinstance(v, dict):
            return False
        if isinstance(v, list):
            return all(ok(x) for x in v)
        return v is None or isinstance(v, (bool, int, float, str))

    for k, v in params.items():
        if not ok(v):
            fail(SCHEMA, "parameter values must be JSON scalars or arrays",
                 path + ".params." + k)
    return dict(params)


def norm_call(step, path, cols):
    if "name" not in step:
        fail(SCHEMA, "missing required field 'name'", path + ".name")
    name = step["name"]
    if not isinstance(name, str) or not NAME_RE.match(name):
        fail(SCHEMA, "'name' must be a valid identifier", path + ".name")
    params = check_params(step, path)
    if name not in CTX.defs:
        fail(UNKNOWN_DEF, "unknown definition '%s'" % name, path + ".name")
    if name in CTX.stack:
        fail(RECURSION, "recursive call to '%s'" % name, path + ".name")
    CTX.stack.append(name)
    try:
        _, cols = normalize_steps(CTX.defs[name], "defs[%s].steps" % name, cols)
    finally:
        CTX.stack.pop()
    return {"op": "call", "name": name, "params": params}, cols


def normalize_steps(steps, base, cols):
    out = []
    for i, step in enumerate(steps):
        path = "%s[%d]" % (base, i)
        if not isinstance(step, dict):
            fail(SCHEMA, "step must be an object", path)
        if "op" not in step:
            fail(SCHEMA, "missing required field 'op'", path + ".op")
        op = step["op"]
        if not isinstance(op, str):
            fail(SCHEMA, "'op' must be a string", path + ".op")
        op = op.strip().lower()
        if op == "":
            fail(SCHEMA, "'op' must not be empty", path + ".op")
        if op not in HANDLERS:
            fail(UNKNOWN_OP, "unsupported op '%s'" % op, path + ".op")
        norm, cols = HANDLERS[op](step, path, cols)
        out.append(order_step(norm))
    return out, cols


HANDLERS = {
    "call": norm_call,
    "branch": norm_branch,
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


def parse_library(req):
    lib = req.get("library")
    if lib is None:
        return {}
    if not isinstance(lib, dict):
        fail(SCHEMA, "'library' must be an object", "library")
    out = {}
    for ns, nsv in lib.items():
        p = "library.%s" % ns
        if not isinstance(nsv, dict):
            fail(SCHEMA, "namespace must be an object", p)
        defs = nsv.get("defs", {})
        if defs is None:
            defs = {}
        if not isinstance(defs, dict):
            fail(SCHEMA, "'defs' must be an object", p + ".defs")
        out[ns] = {}
        for name, d in defs.items():
            dp = "%s.defs.%s" % (p, name)
            if not isinstance(d, dict):
                fail(SCHEMA, "definition must be an object", dp)
            if "steps" not in d:
                fail(SCHEMA, "missing required field 'steps'", dp + ".steps")
            if not isinstance(d["steps"], list):
                fail(SCHEMA, "'steps' must be an array", dp + ".steps")
            out[ns][name] = d["steps"]
    return out


def build_segments(req):
    """Return ([(raw_steps, base_path, params)], library)."""
    has_compose = "compose" in req
    if has_compose and "pipeline" in req:
        fail(SCHEMA, "'compose' and 'pipeline.steps' are mutually exclusive", "compose")
    if not has_compose:
        if "pipeline" not in req:
            fail(SCHEMA, "missing required field 'pipeline'", "pipeline")
        pipeline = req["pipeline"]
        if not isinstance(pipeline, dict):
            fail(SCHEMA, "'pipeline' must be an object", "pipeline")
        if "steps" not in pipeline:
            fail(SCHEMA, "missing required field 'steps'", "pipeline.steps")
        steps = pipeline["steps"]
        if not isinstance(steps, list):
            fail(SCHEMA, "'steps' must be an array", "pipeline.steps")
        return [(steps, "pipeline.steps", None)], parse_library(req)
    library = parse_library(req)
    compose = req["compose"]
    if not isinstance(compose, list):
        fail(SCHEMA, "'compose' must be an array", "compose")
    segs = []
    for i, item in enumerate(compose):
        p = "compose[%d]" % i
        if not isinstance(item, dict):
            fail(SCHEMA, "compose item must be an object", p)
        has_ref = "ref" in item
        has_steps = "steps" in item
        if has_ref and has_steps:
            fail(SCHEMA, "compose item must have either 'ref' or 'steps', not both", p)
        if has_steps:
            if not isinstance(item["steps"], list):
                fail(SCHEMA, "'steps' must be an array", p + ".steps")
            segs.append((item["steps"], p + ".steps", None))
            continue
        if not has_ref:
            fail(SCHEMA, "compose item requires 'ref' or 'steps'", p)
        ref = item["ref"]
        if not isinstance(ref, str):
            fail(SCHEMA, "'ref' must be a string", p + ".ref")
        parts = ref.split(":")
        if len(parts) != 2 or parts[0] == "" or parts[1] == "":
            fail(SCHEMA, "'ref' must have the form 'ns:name'", p + ".ref")
        params = item.get("params", {})
        if not isinstance(params, dict):
            fail(SCHEMA, "'params' must be an object", p + ".params")
        ns, name = parts
        if ns not in library:
            fail(UNKNOWN_NS, "unknown namespace '%s'" % ns, p + ".ref")
        if name not in library[ns]:
            fail(UNKNOWN_LIB, "unknown definition '%s' in namespace '%s'" % (name, ns),
                 p + ".ref")
        segs.append((library[ns][name], "library.%s.defs.%s.steps" % (ns, name),
                     dict(params)))
    return segs, library


def process(req, execute=False):
    if not isinstance(req, dict):
        fail(SCHEMA, "request must be a JSON object", "")
    segments, library = build_segments(req)
    if "dataset" not in req:
        fail(SCHEMA, "missing required field 'dataset'", "dataset")
    dataset = req["dataset"]
    if not isinstance(dataset, list):
        fail(SCHEMA, "'dataset' must be an array", "dataset")
    cols = None
    for i, row in enumerate(dataset):
        if execute:
            if not isinstance(row, dict):
                fail(SCHEMA, "dataset rows must be objects", "dataset[%d]" % i)
            continue
        if not isinstance(row, dict):
            fail(SCHEMA, "dataset rows must be objects", "dataset[%d]" % i)
        if cols is None:
            cols = []
        for k in row:
            if k not in cols:
                cols.append(k)

    raw_defs = req.get("defs")
    if raw_defs is None:
        raw_defs = {}
    if not isinstance(raw_defs, dict):
        fail(SCHEMA, "'defs' must be an object", "defs")
    def_steps = {}
    for name, d in raw_defs.items():
        p = "defs[%s]" % name
        if not NAME_RE.match(name):
            fail(SCHEMA, "invalid definition name '%s'" % name, p)
        if not isinstance(d, dict):
            fail(SCHEMA, "definition must be an object", p)
        if "steps" not in d:
            fail(SCHEMA, "missing required field 'steps'", p + ".steps")
        if not isinstance(d["steps"], list):
            fail(SCHEMA, "'steps' must be an array", p + ".steps")
        def_steps[name] = d["steps"]
    global CTX, RUN_DEFS
    CTX = DefContext(def_steps)

    out = []
    norm_segs = []
    for raw_steps, base, params in segments:
        seg_out, cols = normalize_steps(raw_steps, base, cols)
        out.extend(seg_out)
        norm_segs.append((seg_out, raw_steps, base, params))
    for ns, ldefs in library.items():
        for name, dsteps in ldefs.items():
            normalize_steps(dsteps, "library.%s.defs.%s.steps" % (ns, name), None)
    norm_defs = {}
    for name, dsteps in def_steps.items():
        CTX.stack = [name]
        norm_defs[name], _ = normalize_steps(dsteps, "defs[%s].steps" % name, None)
    CTX.stack = []
    if not execute:
        return {"status": "ok", "normalized": {"steps": out}}
    RUN_DEFS = {n: (norm_defs[n], def_steps[n]) for n in def_steps}
    rows = [dict(r) for r in dataset]
    for seg_out, raw_steps, base, params in norm_segs:
        rows = run_steps(seg_out, raw_steps, rows, base, params)
    return {"status": "ok", "data": rows,
            "metrics": {"rows_in": len(dataset), "rows_out": len(rows)}}


# ---------------------------------------------------------------- execution

def missing(name, path):
    fail(MISSING_COLUMN, "column '%s' not found in row" % name, path)


RUN_DEFS = {}


def run_expr(ast, row, path, params=None):
    try:
        return evaluate(ast, row, params)
    except EvalError as e:
        fail(EXECUTION_FAILED, str(e), path)
    except RecursionError:
        fail(EXECUTION_FAILED, "expression too deeply nested", path)


def rename_key(row, src, dst):
    if src == dst:
        return row
    val = row[src]
    new = {}
    for k, v in row.items():
        if k == src:
            new[dst] = val
        elif k == dst:
            continue
        else:
            new[k] = v
    return new


def run_pipeline(norm_steps, raw_steps, dataset):
    return run_steps(norm_steps, raw_steps, [dict(r) for r in dataset], "pipeline.steps")


def run_branch(step, raw, rows, path, params=None):
    branches = step["branches"]
    raw_branches = raw["branches"]
    conds = [None if br["when"] == "otherwise" else parse_expr(br["when"])
             for br in branches]
    buckets = [[] for _ in branches]
    for row in rows:
        for j, ast in enumerate(conds):
            if ast is None or truthy(run_expr(
                    ast, row, "%s.branches[%d].when" % (path, j), params)):
                buckets[j].append(row)
                break
    result = []
    for j, br in enumerate(branches):
        result.extend(run_steps(br["steps"], raw_branches[j]["steps"], buckets[j],
                                "%s.branches[%d].steps" % (path, j), params))
    return result


def run_steps(norm_steps, raw_steps, rows, base, params=None):
    for i, step in enumerate(norm_steps):
        path = "%s[%d]" % (base, i)
        op = step["op"]
        if op == "branch":
            rows = run_branch(step, raw_steps[i], rows, path, params)
        elif op == "call":
            dnorm, draw = RUN_DEFS[step["name"]]
            rows = run_steps(dnorm, draw, rows, "defs[%s].steps" % step["name"],
                             step["params"])
        elif op == "select":
            cols = step["columns"]
            new_rows = []
            for row in rows:
                out = {}
                for j, c in enumerate(cols):
                    if c not in row:
                        missing(c, "%s.columns[%d]" % (path, j))
                    out[c] = row[c]
                new_rows.append(out)
            rows = new_rows
        elif op == "filter":
            ast = parse_expr(step["where"])
            rows = [r for r in rows if truthy(run_expr(ast, r, path + ".where", params))]
        elif op == "map":
            ast = parse_expr(step["expr"])
            target = step["as"]
            for r in rows:
                r[target] = run_expr(ast, r, path + ".expr", params)
        elif op == "rename":
            mapping = step["mapping"]
            via_mapping = "mapping" in raw_steps[i]
            new_rows = []
            for row in rows:
                for src, dst in mapping.items():
                    if src not in row:
                        missing(src, path + ".mapping." + src if via_mapping
                                else path + ".from")
                    row = rename_key(row, src, dst)
                new_rows.append(row)
            rows = new_rows
        elif op == "limit":
            rows = rows[:step["n"]]
    return rows


def parse_args(argv):
    execute = False
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--execute":
            if i + 1 < len(argv) and argv[i + 1].lower() in ("true", "false", "1", "0", "yes", "no"):
                execute = argv[i + 1].lower() in ("true", "1", "yes")
                i += 1
            else:
                execute = True
        elif a.startswith("--execute="):
            execute = a.split("=", 1)[1].strip().lower() in ("true", "1", "yes", "")
        i += 1
    return execute


def main():
    execute = parse_args(sys.argv[1:])
    try:
        raw = sys.stdin.read()
        try:
            req = json.loads(raw)
        except ValueError as e:
            fail(SCHEMA, "invalid JSON input: %s" % e, "")
        result = process(req, execute)
    except ETLError as e:
        sys.stdout.write(json.dumps({
            "status": "error",
            "error_code": e.code,
            "message": e.message,
            "path": e.path,
        }) + "\n")
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
