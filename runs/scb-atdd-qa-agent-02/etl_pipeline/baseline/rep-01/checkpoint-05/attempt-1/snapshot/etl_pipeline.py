#!/usr/bin/env python3
"""ETL pipeline normalizer and executor.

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


def schema_err(msg, path):
    return ETLError("SCHEMA_VALIDATION_FAILED", msg, path)


# ---------------------------------------------------------------------------
# Expression language: tokenizer, parser (to AST) and evaluator
# ---------------------------------------------------------------------------

KEYWORDS = {"and", "or", "not"}
LITERAL_WORDS = {
    "true": True, "True": True,
    "false": False, "False": False,
    "null": None, "none": None, "None": None,
}
TWO_CHAR_OPS = {">=", "<=", "==", "!=", "&&", "||"}
ONE_CHAR_OPS = {"+", "-", "*", "/", ">", "<", "!"}
# Operator sequences that look like operators but are not supported.
BAD_THREE = {"===", "!==", "**=", "<<=", ">>=", "&&=", "||="}
BAD_TWO = {"**", "^^", "//", "<<", ">>", "<>", "=>", "=<", "+=", "-=", "*=",
           "/=", "%=", "^=", "&=", "|=", "->", ":="}
STRAY_OP_CHARS = set("^%~&|=?:@#$;,[]{}`\\")


class ExprSyntaxError(ValueError):
    pass


def _unescape_single(body):
    out = []
    i = 0
    simple = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f",
              "\\": "\\", "'": "'", '"': '"', "/": "/"}
    while i < len(body):
        c = body[i]
        if c == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            out.append(simple.get(nxt, "\\" + nxt))
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def tokenize(src):
    tokens = []
    i = 0
    n = len(src)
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
            is_float = seen_dot
            if j < n and src[j] in "eE":
                k = j + 1
                if k < n and src[k] in "+-":
                    k += 1
                if k < n and src[k].isdigit():
                    while k < n and src[k].isdigit():
                        k += 1
                    j = k
                    is_float = True
            if j < n and (src[j].isalpha() or src[j] == "_" or src[j] == "."):
                raise ExprSyntaxError("malformed number at position %d" % i)
            text = src[i:j]
            tokens.append(("num", float(text) if is_float else int(text)))
            i = j
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (src[j].isalnum() or src[j] == "_"):
                j += 1
            word = src[i:j]
            if word == "params":
                if j < n and src[j] == ".":
                    k = j + 1
                    if k < n and (src[k].isalpha() or src[k] == "_"):
                        m = k
                        while m < n and (src[m].isalnum() or src[m] == "_"):
                            m += 1
                        tokens.append(("param", src[k:m]))
                        i = m
                        continue
                    raise ExprSyntaxError("expected parameter name after 'params.'")
                raise ExprSyntaxError("'params' is reserved; use params.<key>")
            if word in KEYWORDS:
                tokens.append(("kw", word))
            elif word in LITERAL_WORDS:
                tokens.append(("lit", LITERAL_WORDS[word]))
            else:
                tokens.append(("ident", word))
            i = j
            continue
        if c in ("'", '"'):
            j = i + 1
            while j < n and src[j] != c:
                if src[j] == "\\":
                    j += 1
                j += 1
            if j >= n:
                raise ExprSyntaxError("unterminated string literal")
            raw = src[i:j + 1]
            if c == '"':
                try:
                    val = json.loads(raw)
                except ValueError:
                    val = _unescape_single(raw[1:-1])
            else:
                val = _unescape_single(raw[1:-1])
            tokens.append(("str", val))
            i = j + 1
            continue
        three = src[i:i + 3]
        if three in BAD_THREE:
            raise ExprSyntaxError("unsupported operator '%s'" % three)
        two = src[i:i + 2]
        if two in BAD_TWO:
            raise ExprSyntaxError("unsupported operator '%s'" % two)
        if two in TWO_CHAR_OPS:
            tokens.append(("op", two))
            i += 2
            continue
        if c in ONE_CHAR_OPS:
            tokens.append(("op", c))
            i += 1
            continue
        if c in "()":
            tokens.append((c, c))
            i += 1
            continue
        if c in STRAY_OP_CHARS:
            j = i
            while j < n and src[j] in STRAY_OP_CHARS:
                j += 1
            raise ExprSyntaxError("unsupported operator '%s'" % src[i:j])
        raise ExprSyntaxError("unexpected character %r at position %d" % (c, i))
    return tokens


class Parser:
    """Recursive-descent grammar producing a tuple-based AST:

    expr    := or
    or      := and (('||'|'or') and)*
    and     := not (('&&'|'and') not)*
    not     := 'not' not | cmp
    cmp     := add (CMPOP add)*
    add     := mul (('+'|'-') mul)*
    mul     := unary (('*'|'/') unary)*
    unary   := ('-'|'+'|'!') unary | primary
    primary := NUM | STR | IDENT | LIT | '(' expr ')'
    """

    CMP = {">", ">=", "<", "<=", "==", "!="}

    def __init__(self, tokens):
        self.t = tokens
        self.i = 0

    def peek(self):
        return self.t[self.i] if self.i < len(self.t) else (None, None)

    def take(self):
        tok = self.peek()
        self.i += 1
        return tok

    def parse(self):
        if not self.t:
            raise ExprSyntaxError("empty expression")
        node = self.parse_or()
        if self.i != len(self.t):
            raise ExprSyntaxError("unexpected token %r" % (self.peek()[1],))
        return node

    def _is(self, *alts):
        return self.peek() in alts

    def parse_or(self):
        left = self.parse_and()
        while self._is(("kw", "or"), ("op", "||")):
            self.take()
            left = ("or", left, self.parse_and())
        return left

    def parse_and(self):
        left = self.parse_not()
        while self._is(("kw", "and"), ("op", "&&")):
            self.take()
            left = ("and", left, self.parse_not())
        return left

    def parse_not(self):
        if self.peek() == ("kw", "not"):
            self.take()
            return ("not", self.parse_not())
        return self.parse_cmp()

    def parse_cmp(self):
        left = self.parse_add()
        while self.peek()[0] == "op" and self.peek()[1] in self.CMP:
            op = self.take()[1]
            left = ("cmp", op, left, self.parse_add())
        return left

    def parse_add(self):
        left = self.parse_mul()
        while self.peek()[0] == "op" and self.peek()[1] in ("+", "-"):
            op = self.take()[1]
            left = ("arith", op, left, self.parse_mul())
        return left

    def parse_mul(self):
        left = self.parse_unary()
        while self.peek()[0] == "op" and self.peek()[1] in ("*", "/"):
            op = self.take()[1]
            left = ("arith", op, left, self.parse_unary())
        return left

    def parse_unary(self):
        if self.peek()[0] == "op" and self.peek()[1] in ("+", "-", "!"):
            op = self.take()[1]
            operand = self.parse_unary()
            if op == "!":
                return ("not", operand)
            return ("neg" if op == "-" else "pos", operand)
        return self.parse_primary()

    def parse_primary(self):
        kind, val = self.take()
        if kind in ("num", "str", "lit"):
            return ("const", val)
        if kind == "ident":
            return ("ident", val)
        if kind == "param":
            return ("param", val)
        if kind == "(":
            node = self.parse_or()
            if self.take()[0] != ")":
                raise ExprSyntaxError("missing closing parenthesis")
            return node
        if kind is None:
            raise ExprSyntaxError("unexpected end of expression")
        raise ExprSyntaxError("unexpected token %r" % (val,))


def compile_expr(src, path):
    try:
        return Parser(tokenize(src)).parse()
    except ExprSyntaxError as e:
        msg = str(e)
        if msg.startswith("unsupported operator"):
            raise ETLError("BAD_EXPR", msg, path)
        raise ETLError("BAD_EXPR", "invalid expression %r: %s" % (src, msg), path)


def validate_expr(src, path):
    compile_expr(src, path)


class EvalError(Exception):
    pass


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def truthy(v):
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    if is_num(v):
        return v != 0
    if isinstance(v, (str, list, dict)):
        return len(v) > 0
    return bool(v)


def _norm_num(v):
    if isinstance(v, float) and v.is_integer() and abs(v) < 2 ** 53:
        return int(v)
    return v


def _type_name(v):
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


def _same_kind(a, b):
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


def _compare(op, a, b):
    if a is None or b is None:
        return False
    if not _same_kind(a, b):
        return False
    if op == "==":
        return a == b
    if op == "!=":
        return a != b
    if isinstance(a, (list, dict)):
        return False
    try:
        if op == "<":
            return a < b
        if op == "<=":
            return a <= b
        if op == ">":
            return a > b
        if op == ">=":
            return a >= b
    except TypeError:
        return False
    return False


def _arith(op, a, b):
    if a is None or b is None:
        return None
    if op == "+" and isinstance(a, str) and isinstance(b, str):
        return a + b
    if not (is_num(a) and is_num(b)):
        raise EvalError("cannot apply '%s' to %s and %s"
                        % (op, _type_name(a), _type_name(b)))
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
    return _norm_num(r)


def evaluate(node, row, params=None):
    kind = node[0]
    if kind == "const":
        return node[1]
    if kind == "ident":
        return row.get(node[1])
    if kind == "param":
        return (params or {}).get(node[1])
    if kind == "not":
        return not truthy(evaluate(node[1], row, params))
    if kind == "and":
        return truthy(evaluate(node[1], row, params)) and truthy(evaluate(node[2], row, params))
    if kind == "or":
        return truthy(evaluate(node[1], row, params)) or truthy(evaluate(node[2], row, params))
    if kind == "cmp":
        return _compare(node[1], evaluate(node[2], row, params), evaluate(node[3], row, params))
    if kind == "arith":
        return _arith(node[1], evaluate(node[2], row, params), evaluate(node[3], row, params))
    if kind in ("neg", "pos"):
        v = evaluate(node[1], row, params)
        if v is None:
            return None
        if not is_num(v):
            raise EvalError("cannot apply unary '%s' to %s"
                            % ("-" if kind == "neg" else "+", _type_name(v)))
        return -v if kind == "neg" else v
    raise EvalError("unknown expression node %r" % (kind,))


# ---------------------------------------------------------------------------
# Step validation / normalization
# ---------------------------------------------------------------------------

def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def require_trimmed_string(step, field, base):
    path = "%s.%s" % (base, field)
    if field not in step:
        raise schema_err("missing required field '%s'" % field, path)
    v = step[field]
    if not isinstance(v, str):
        raise schema_err("field '%s' must be a string" % field, path)
    v = v.strip()
    if not v:
        raise schema_err("field '%s' must not be empty" % field, path)
    return v


def norm_select(step, base):
    path = base + ".columns"
    if "columns" not in step:
        raise schema_err("missing required field 'columns'", path)
    cols = step["columns"]
    if not isinstance(cols, list):
        raise schema_err("field 'columns' must be an array of strings", path)
    if not cols:
        raise schema_err("field 'columns' must not be empty", path)
    for j, c in enumerate(cols):
        if not isinstance(c, str):
            raise schema_err("columns[%d] must be a string" % j, path)
        if not c.strip():
            raise schema_err("columns[%d] must not be empty" % j, path)
    return {"columns": list(cols)}


def norm_filter(step, base):
    where = require_trimmed_string(step, "where", base)
    validate_expr(where, base + ".where")
    return {"where": where}


def norm_map(step, base):
    as_ = require_trimmed_string(step, "as", base)
    expr = require_trimmed_string(step, "expr", base)
    validate_expr(expr, base + ".expr")
    return {"as": as_, "expr": expr}


def norm_rename(step, base):
    has_mapping = "mapping" in step
    has_from_to = "from" in step or "to" in step
    if has_mapping and has_from_to:
        raise schema_err("rename accepts either 'mapping' or 'from'/'to', not both",
                         base + ".mapping")
    if has_mapping:
        path = base + ".mapping"
        mapping = step["mapping"]
        if not isinstance(mapping, dict):
            raise schema_err("field 'mapping' must be an object", path)
        if not mapping:
            raise schema_err("field 'mapping' must not be empty", path)
        for k, v in mapping.items():
            if not k.strip():
                raise schema_err("mapping keys must not be empty", path)
            if not isinstance(v, str):
                raise schema_err("mapping value for %r must be a string" % k, path)
            if not v.strip():
                raise schema_err("mapping value for %r must not be empty" % k, path)
        return {"mapping": dict(mapping)}
    if not has_from_to:
        raise schema_err("rename requires 'mapping' or 'from' and 'to'", base + ".mapping")
    src = require_trimmed_string(step, "from", base)
    dst = require_trimmed_string(step, "to", base)
    return {"mapping": {src: dst}}


def norm_limit(step, base):
    path = base + ".n"
    if "n" not in step:
        raise schema_err("missing required field 'n'", path)
    n = step["n"]
    if not is_int(n):
        raise schema_err("field 'n' must be an integer", path)
    if n < 0:
        raise schema_err("field 'n' must be >= 0", path)
    return {"n": n}


OPS = {
    "select": norm_select,
    "filter": norm_filter,
    "map": norm_map,
    "rename": norm_rename,
    "limit": norm_limit,
}


def norm_branch(step, base):
    bpath = base + ".branches"
    if "branches" not in step:
        raise schema_err("missing required field 'branches'", bpath)
    branches = step["branches"]
    if not isinstance(branches, list):
        raise schema_err("field 'branches' must be an array", bpath)
    if not branches:
        raise ETLError("MALFORMED_STEP", "field 'branches' must not be empty",
                       bpath)
    prepared = []
    for j, br in enumerate(branches):
        p = "%s[%d]" % (bpath, j)
        if not isinstance(br, dict):
            raise schema_err("branch must be an object", p)
        bid = None
        if "id" in br and br["id"] is not None:
            if not isinstance(br["id"], str):
                raise schema_err("field 'id' must be a string", p + ".id")
            bid = br["id"]
        when = require_trimmed_string(br, "when", p)
        is_other = when.lower() == "otherwise"
        if "steps" not in br:
            sub = []
        else:
            sub = br["steps"]
            if not isinstance(sub, list):
                raise schema_err("field 'steps' must be an array", p + ".steps")
        prepared.append((p, bid, when, is_other, sub))
    other_idx = [j for j, x in enumerate(prepared) if x[3]]
    if len(other_idx) > 1:
        raise ETLError("MALFORMED_STEP",
                       "at most one 'otherwise' branch is allowed", bpath)
    if other_idx and other_idx[0] != len(prepared) - 1:
        raise ETLError("MALFORMED_STEP",
                       "'otherwise' branch must be last", bpath)
    out = []
    for p, bid, when, is_other, sub in prepared:
        if is_other:
            when = "otherwise"
        else:
            validate_expr(when, p + ".when")
        nb = {}
        if bid is not None:
            nb["id"] = bid
        nb["when"] = when
        nb["steps"] = [normalize_step(s, k, p) for k, s in enumerate(sub)]
        out.append(nb)
    merge = step.get("merge")
    mpath = base + ".merge"
    if merge is None:
        strategy = "concat"
    else:
        if not isinstance(merge, dict):
            raise schema_err("field 'merge' must be an object", mpath)
        strategy = merge.get("strategy", "concat")
        if strategy is None:
            strategy = "concat"
        if not isinstance(strategy, str):
            raise schema_err("field 'strategy' must be a string",
                             mpath + ".strategy")
        strategy = strategy.strip().lower()
        if strategy != "concat":
            raise schema_err("unsupported merge strategy '%s'" % strategy,
                             mpath + ".strategy")
    return {"branches": out, "merge": {"strategy": strategy}}


OPS["branch"] = norm_branch

NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class DefContext:
    def __init__(self, defs=None):
        self.defs = defs or {}
        self.normalized = {}
        self.stack = []

    def resolve(self, name, path):
        if name not in self.defs:
            raise ETLError("UNKNOWN_DEF", "unknown definition '%s'" % name, path)
        if name in self.stack:
            raise ETLError("RECURSION_FORBIDDEN",
                           "recursive call to '%s' (%s)"
                           % (name, " -> ".join(self.stack + [name])), path)
        if name in self.normalized:
            return
        self.stack.append(name)
        try:
            parent = "defs[%s]" % name
            steps = self.defs[name]["steps"]
            self.normalized[name] = [normalize_step(s, k, parent)
                                     for k, s in enumerate(steps)]
        finally:
            self.stack.pop()


_CTX = DefContext()


def _check_param_value(v, path):
    if isinstance(v, dict):
        raise schema_err("parameter values must not be objects", path)
    if isinstance(v, list):
        for j, x in enumerate(v):
            _check_param_value(x, "%s[%d]" % (path, j))


def norm_call(step, base):
    npath = base + ".name"
    if "name" not in step:
        raise schema_err("missing required field 'name'", npath)
    name = step["name"]
    if not isinstance(name, str):
        raise schema_err("field 'name' must be a string", npath)
    name = name.strip()
    if not NAME_RE.match(name):
        raise schema_err("field 'name' must match ^[A-Za-z_][A-Za-z0-9_]*$",
                         npath)
    ppath = base + ".params"
    params = step.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise schema_err("field 'params' must be an object", ppath)
    for k, v in params.items():
        _check_param_value(v, "%s.%s" % (ppath, k))
    _CTX.resolve(name, npath)
    return {"name": name, "params": dict(params)}


OPS["call"] = norm_call


def parse_defs(req):
    defs = req.get("defs")
    if defs is None:
        return {}
    if not isinstance(defs, dict):
        raise schema_err("'defs' must be an object", "defs")
    for name, d in defs.items():
        p = "defs[%s]" % name
        if not NAME_RE.match(name):
            raise schema_err("definition name %r is invalid" % name, p)
        if not isinstance(d, dict):
            raise schema_err("definition must be an object", p)
        if "steps" not in d:
            raise schema_err("missing required field 'steps'", p + ".steps")
        if not isinstance(d["steps"], list):
            raise schema_err("'steps' must be an array", p + ".steps")
    return defs


def normalize_step(step, i, parent="pipeline"):
    base = "%s.steps[%d]" % (parent, i)
    if not isinstance(step, dict):
        raise schema_err("step must be an object", base)
    if "op" not in step:
        raise schema_err("missing required field 'op'", base + ".op")
    op = step["op"]
    if not isinstance(op, str):
        raise schema_err("field 'op' must be a string", base + ".op")
    op = op.strip().lower()
    if not op:
        raise schema_err("field 'op' must not be empty", base + ".op")
    if op not in OPS:
        raise ETLError("UNKNOWN_OP", "unsupported op '%s'" % op, base + ".op")
    fields = OPS[op](step, base)
    out = {"op": op}
    for k in sorted(fields):
        out[k] = fields[k]
    return out


def track_columns(step, columns, base):
    if columns is None:
        return None
    op = step["op"]
    if op == "call":
        name = step["name"]
        for k, sub in enumerate(_CTX.normalized[name]):
            columns = track_columns(sub, columns,
                                    "defs[%s].steps[%d]" % (name, k))
            if columns is None:
                return None
        return columns
    if op == "branch":
        result = {}
        for j, br in enumerate(step["branches"]):
            cols = dict(columns)
            p = "%s.branches[%d]" % (base, j)
            for k, sub in enumerate(br["steps"]):
                cols = track_columns(sub, cols, "%s.steps[%d]" % (p, k))
                if cols is None:
                    return None
            for c in cols:
                result.setdefault(c, None)
        return result
    if op == "rename":
        mapping = step["mapping"]
        for src in mapping:
            if src not in columns:
                raise ETLError("MISSING_COLUMN",
                               "rename source column '%s' not found" % src,
                               base + ".mapping." + src)
        out = {}
        for c in columns:
            out.setdefault(mapping.get(c, c), None)
        return out
    if op == "select":
        return {c: None for c in step["columns"]}
    if op == "map":
        out = dict(columns)
        out.setdefault(step["as"], None)
        return out
    return columns


def parse_library(req):
    lib = req.get("library")
    if lib is None:
        return {}
    if not isinstance(lib, dict):
        raise schema_err("'library' must be an object", "library")
    for ns, entry in lib.items():
        p = "library.%s" % ns
        if not isinstance(entry, dict):
            raise schema_err("namespace must be an object", p)
        defs = entry.get("defs")
        if defs is None:
            defs = {}
        if not isinstance(defs, dict):
            raise schema_err("'defs' must be an object", p + ".defs")
        for name, d in defs.items():
            dp = "%s.defs.%s" % (p, name)
            if not isinstance(d, dict):
                raise schema_err("library definition must be an object", dp)
            if "steps" not in d:
                raise schema_err("missing required field 'steps'", dp + ".steps")
            if not isinstance(d["steps"], list):
                raise schema_err("'steps' must be an array", dp + ".steps")
    return lib


class LibContext:
    def __init__(self, lib):
        self.lib = lib
        self.normalized = {}

    def resolve(self, ns, name, path):
        if ns not in self.lib:
            raise ETLError("UNKNOWN_NAMESPACE",
                           "unknown library namespace '%s'" % ns, path)
        defs = self.lib[ns].get("defs") or {}
        if name not in defs:
            raise ETLError("UNKNOWN_LIB_REF",
                           "unknown library definition '%s:%s'" % (ns, name),
                           path)
        key = (ns, name)
        if key not in self.normalized:
            parent = "library.%s.defs.%s" % (ns, name)
            self.normalized[key] = (
                [normalize_step(s, k, parent)
                 for k, s in enumerate(defs[name]["steps"])], parent)
        return self.normalized[key]

    def validate_all(self):
        for ns, entry in self.lib.items():
            for name in (entry.get("defs") or {}):
                self.resolve(ns, name, "library.%s.defs.%s" % (ns, name))


def build_compose(req):
    """Return a list of segments: (normalized_steps, parent_path, params)."""
    compose = req["compose"]
    if not isinstance(compose, list):
        raise schema_err("'compose' must be an array", "compose")
    lib = LibContext(parse_library(req))
    segments = []
    for i, item in enumerate(compose):
        p = "compose[%d]" % i
        if not isinstance(item, dict):
            raise schema_err("compose entry must be an object", p)
        has_ref = "ref" in item
        has_steps = "steps" in item
        if has_ref and has_steps:
            raise schema_err("compose entry must have either 'ref' or 'steps', "
                             "not both", p)
        if not has_ref and not has_steps:
            raise schema_err("compose entry requires 'ref' or 'steps'", p + ".ref")
        if has_steps:
            steps = item["steps"]
            if not isinstance(steps, list):
                raise schema_err("'steps' must be an array", p + ".steps")
            norm = [normalize_step(s, k, p) for k, s in enumerate(steps)]
            segments.append((norm, p, {}))
            continue
        ref = item["ref"]
        rpath = p + ".ref"
        if not isinstance(ref, str):
            raise schema_err("field 'ref' must be a string", rpath)
        parts = ref.split(":")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            raise schema_err("field 'ref' must have the form 'ns:name'", rpath)
        ppath = p + ".params"
        params = item.get("params", {})
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise schema_err("field 'params' must be an object", ppath)
        norm, parent = lib.resolve(parts[0], parts[1], rpath)
        segments.append((norm, parent, dict(params)))
    lib.validate_all()
    return segments


def _validate_dataset(req):
    if "dataset" not in req:
        raise schema_err("missing required field 'dataset'", "dataset")
    dataset = req["dataset"]
    if not isinstance(dataset, list):
        raise schema_err("'dataset' must be an array", "dataset")
    for j, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_err("dataset[%d] must be an object" % j, "dataset[%d]" % j)
    return dataset


def process_compose(req, execute):
    pipeline = req.get("pipeline")
    if pipeline is not None:
        if not isinstance(pipeline, dict) or "steps" in pipeline:
            raise schema_err("'compose' and 'pipeline.steps' are mutually "
                             "exclusive", "compose")
    dataset = _validate_dataset(req)
    global _CTX
    _CTX = DefContext(parse_defs(req))
    segments = build_compose(req)
    _validate_unused_defs()
    if execute:
        rows = dataset
        for steps, parent, params in segments:
            rows = execute_pipeline(steps, rows, parent, params)
        return {"status": "ok", "data": rows,
                "metrics": {"rows_in": len(dataset), "rows_out": len(rows)}}
    columns = None
    if dataset:
        columns = {}
        for row in dataset:
            for k in row:
                columns.setdefault(k, None)
    normalized = []
    for steps, parent, _params in segments:
        for k, ns in enumerate(steps):
            columns = track_columns(ns, columns, "%s.steps[%d]" % (parent, k))
            normalized.append(ns)
    return {"status": "ok", "normalized": {"steps": normalized}}


def process(req, execute=False):
    if not isinstance(req, dict):
        raise schema_err("request must be a JSON object", "")
    if "compose" in req:
        return process_compose(req, execute)
    if "pipeline" not in req:
        raise schema_err("missing required field 'pipeline'", "pipeline")
    pipeline = req["pipeline"]
    if not isinstance(pipeline, dict):
        raise schema_err("'pipeline' must be an object", "pipeline")
    if "steps" not in pipeline:
        raise schema_err("missing required field 'steps'", "pipeline.steps")
    steps = pipeline["steps"]
    if not isinstance(steps, list):
        raise schema_err("'steps' must be an array", "pipeline.steps")
    if "dataset" not in req:
        raise schema_err("missing required field 'dataset'", "dataset")
    dataset = req["dataset"]
    if not isinstance(dataset, list):
        raise schema_err("'dataset' must be an array", "dataset")
    for j, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_err("dataset[%d] must be an object" % j, "dataset[%d]" % j)
    global _CTX
    _CTX = DefContext(parse_defs(req))
    if execute:
        normalized = [normalize_step(s, i) for i, s in enumerate(steps)]
        _validate_unused_defs()
        data = execute_pipeline(normalized, dataset)
        return {"status": "ok", "data": data,
                "metrics": {"rows_in": len(dataset), "rows_out": len(data)}}
    # Columns known from the dataset rows (union of keys, in first-seen order).
    # Only checked when the dataset has rows; tracked through the pipeline.
    columns = None
    if dataset:
        columns = {}
        for row in dataset:
            for k in row:
                columns.setdefault(k, None)
    normalized = []
    for i, s in enumerate(steps):
        ns = normalize_step(s, i)
        columns = track_columns(ns, columns, "pipeline.steps[%d]" % i)
        normalized.append(ns)
    _validate_unused_defs()
    return {"status": "ok", "normalized": {"steps": normalized}}


def _validate_unused_defs():
    for name in _CTX.defs:
        _CTX.resolve(name, "defs[%s]" % name)


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

def _rename_key(row, src, dst):
    if src == dst:
        return row
    val = row[src]
    out = {}
    for k, v in row.items():
        if k == src:
            out[dst] = val
        elif k == dst:
            continue
        else:
            out[k] = v
    return out


def execute_branch(step, rows, base, params=None):
    branches = step["branches"]
    compiled = []
    for j, br in enumerate(branches):
        p = "%s.branches[%d]" % (base, j)
        if br["when"] == "otherwise":
            compiled.append(None)
        else:
            compiled.append(compile_expr(br["when"], p + ".when"))
    buckets = [[] for _ in branches]
    for row in rows:
        for j, ast in enumerate(compiled):
            if ast is None:
                buckets[j].append(row)
                break
            try:
                hit = truthy(evaluate(ast, row, params))
            except EvalError as e:
                raise ETLError("EXECUTION_FAILED", str(e),
                               "%s.branches[%d].when" % (base, j))
            if hit:
                buckets[j].append(row)
                break
    out = []
    for j, br in enumerate(branches):
        out.extend(execute_pipeline(br["steps"], buckets[j],
                                    "%s.branches[%d]" % (base, j), params))
    return out


def execute_pipeline(steps, dataset, parent="pipeline", params=None):
    rows = [dict(r) for r in dataset]
    for i, step in enumerate(steps):
        base = "%s.steps[%d]" % (parent, i)
        op = step["op"]
        if op == "branch":
            rows = execute_branch(step, rows, base, params)
        elif op == "call":
            name = step["name"]
            rows = execute_pipeline(_CTX.normalized[name], rows,
                                    "defs[%s]" % name, step["params"])
        elif op == "select":
            cols = step["columns"]
            out = []
            for row in rows:
                new = {}
                for j, c in enumerate(cols):
                    if c not in row:
                        raise ETLError("MISSING_COLUMN",
                                       "column '%s' not found in row" % c,
                                       "%s.columns[%d]" % (base, j))
                    new[c] = row[c]
                out.append(new)
            rows = out
        elif op == "rename":
            out = []
            for row in rows:
                for src, dst in step["mapping"].items():
                    if src not in row:
                        raise ETLError("MISSING_COLUMN",
                                       "column '%s' not found in row" % src,
                                       "%s.mapping.%s" % (base, src))
                    row = _rename_key(row, src, dst)
                out.append(row)
            rows = out
        elif op == "map":
            ast = compile_expr(step["expr"], base + ".expr")
            target = step["as"]
            for row in rows:
                try:
                    row[target] = evaluate(ast, row, params)
                except EvalError as e:
                    raise ETLError("EXECUTION_FAILED", str(e), base + ".expr")
        elif op == "filter":
            ast = compile_expr(step["where"], base + ".where")
            out = []
            for row in rows:
                try:
                    keep = truthy(evaluate(ast, row, params))
                except EvalError as e:
                    raise ETLError("EXECUTION_FAILED", str(e), base + ".where")
                if keep:
                    out.append(row)
            rows = out
        elif op == "limit":
            rows = rows[:step["n"]]
        else:  # pragma: no cover - normalization rejects unknown ops
            raise ETLError("EXECUTION_FAILED", "unsupported op '%s'" % op, base)
    return rows


def parse_bool_flag(val):
    v = val.strip().lower()
    if v in ("1", "true", "yes", "on", "t", "y"):
        return True
    if v in ("0", "false", "no", "off", "f", "n", ""):
        return False
    raise ValueError("invalid boolean value %r" % val)


def parse_args(argv):
    execute = False
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--execute":
            if i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                try:
                    execute = parse_bool_flag(argv[i + 1])
                    i += 2
                    continue
                except ValueError:
                    pass
            execute = True
        elif a.startswith("--execute="):
            execute = parse_bool_flag(a.split("=", 1)[1])
        elif a == "--no-execute":
            execute = False
        i += 1
    return execute


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    try:
        try:
            execute = parse_args(argv)
        except ValueError as e:
            raise schema_err(str(e), "")
        raw = sys.stdin.read()
        try:
            req = json.loads(raw)
        except ValueError as e:
            raise schema_err("invalid JSON input: %s" % e, "")
        result = process(req, execute)
    except ETLError as e:
        sys.stdout.write(json.dumps({
            "status": "error",
            "error_code": e.code,
            "message": "ETL_ERROR: " + e.message,
            "path": e.path,
        }) + "\n")
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
