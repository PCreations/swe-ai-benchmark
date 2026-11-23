#!/usr/bin/env python3
"""ETL pipeline specification parser / normalizer.

Reads a JSON request from STDIN, validates and normalizes the pipeline
steps, and writes a JSON response to STDOUT.
"""
import json
import sys

SUPPORTED_OPS = ("select", "filter", "map", "rename", "limit", "branch", "call")

import re as _re
NAME_RE = _re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class DefsContext:
    def __init__(self, raw=None):
        self.raw = raw or {}
        self.normalized = {}
        self.stack = []


CTX = DefsContext()


class ETLError(Exception):
    def __init__(self, code, message, path):
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path


def schema_error(message, path):
    return ETLError("SCHEMA_VALIDATION_FAILED", message, path)


# ---------------------------------------------------------------------------
# Expression tokenizer / parser (syntax validation only)
# ---------------------------------------------------------------------------

KEYWORDS = {"and", "or", "not", "true", "false", "null", "True", "False", "None"}
TWO_CHAR_OPS = (">=", "<=", "==", "!=", "&&", "||")
ONE_CHAR_OPS = ("+", "-", "*", "/", ">", "<", "(", ")", "!")
BAD_THREE_CHAR_OPS = ("===", "!==", "**=", "<=>", ">>>", "<<=", ">>=")
BAD_TWO_CHAR_OPS = ("**", "^^", "//", "%%", "<>", "=>", ">>", "<<", "+=", "-=",
                    "*=", "/=", "++", "--", "::", "=<", "=!", "|>", "->", "%=",
                    "&=", "|=", "^=", "~=", "??", "?.")
BAD_OP_CHARS = "^&|=%~?:@#$`"


class ExprSyntaxError(Exception):
    def __init__(self, message, bare=False):
        super().__init__(message)
        self.bare = bare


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
            # exponent
            if j < n and src[j] in "eE":
                k = j + 1
                if k < n and src[k] in "+-":
                    k += 1
                if k < n and src[k].isdigit():
                    while k < n and src[k].isdigit():
                        k += 1
                    j = k
            if j < n and (src[j].isalpha() or src[j] == "_" or src[j] == "."):
                raise ExprSyntaxError("malformed number at position %d" % i)
            tokens.append(("num", src[i:j]))
            i = j
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (src[j].isalnum() or src[j] == "_"):
                j += 1
            word = src[i:j]
            if word in ("and", "or", "not"):
                tokens.append(("op", word))
            elif word in KEYWORDS:
                tokens.append(("lit", word))
            else:
                tokens.append(("ident", word))
            i = j
            continue
        if c in ("'", '"'):
            quote = c
            j = i + 1
            while j < n and src[j] != quote:
                if src[j] == "\\":
                    j += 1
                j += 1
            if j >= n:
                raise ExprSyntaxError("unterminated string literal")
            tokens.append(("str", unescape(src[i + 1:j])))
            i = j + 1
            continue
        three = src[i:i + 3]
        if three in BAD_THREE_CHAR_OPS:
            raise ExprSyntaxError("unsupported operator '%s'" % three, True)
        two = src[i:i + 2]
        if two in BAD_TWO_CHAR_OPS:
            raise ExprSyntaxError("unsupported operator '%s'" % two, True)
        if two in TWO_CHAR_OPS:
            tokens.append(("op", two))
            i += 2
            continue
        if c in ONE_CHAR_OPS:
            tokens.append(("op", c))
            i += 1
            continue
        if c == ".":
            tokens.append(("op", "."))
            i += 1
            continue
        if c in BAD_OP_CHARS:
            j = i + 1
            while j < n and src[j] in BAD_OP_CHARS:
                j += 1
            raise ExprSyntaxError("unsupported operator '%s'" % src[i:j], True)
        raise ExprSyntaxError("unexpected character %r at position %d" % (c, i))
    return tokens


class Parser:
    """Grammar:
    expr    := or
    or      := and (('or'|'||') and)*
    and     := not (('and'|'&&') not)*
    not     := 'not' not | eq
    eq      := rel (('=='|'!=') rel)*
    rel     := add (('<'|'<='|'>'|'>=') add)*
    add     := mul (('+'|'-') mul)*
    mul     := unary (('*'|'/') unary)*
    unary   := ('-'|'+'|'!') unary | primary
    primary := NUM | STR | LIT | IDENT | '(' expr ')'

    AST nodes are tuples:
      ("lit", value) | ("ident", name) | ("unary", op, x)
      | ("bin", op, l, r) | ("and", l, r) | ("or", l, r)
    """

    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0
        self.identifiers = []
        self.ast = None

    def peek(self):
        if self.pos < len(self.tokens):
            return self.tokens[self.pos]
        return None

    def accept_op(self, *ops):
        tok = self.peek()
        if tok is not None and tok[0] == "op" and tok[1] in ops:
            self.pos += 1
            return tok
        return None

    def parse(self):
        if not self.tokens:
            raise ExprSyntaxError("empty expression")
        self.ast = self.parse_or()
        if self.pos != len(self.tokens):
            raise ExprSyntaxError("unexpected token %r" % (self.tokens[self.pos][1],))
        return self.identifiers

    def parse_or(self):
        node = self.parse_and()
        while self.accept_op("or", "||"):
            node = ("or", node, self.parse_and())
        return node

    def parse_and(self):
        node = self.parse_not()
        while self.accept_op("and", "&&"):
            node = ("and", node, self.parse_not())
        return node

    def parse_not(self):
        if self.accept_op("not"):
            return ("unary", "!", self.parse_not())
        return self.parse_eq()

    def parse_eq(self):
        node = self.parse_rel()
        while True:
            tok = self.accept_op("==", "!=")
            if not tok:
                return node
            node = ("bin", tok[1], node, self.parse_rel())

    def parse_rel(self):
        node = self.parse_add()
        while True:
            tok = self.accept_op("<", "<=", ">", ">=")
            if not tok:
                return node
            node = ("bin", tok[1], node, self.parse_add())

    def parse_add(self):
        node = self.parse_mul()
        while True:
            tok = self.accept_op("+", "-")
            if not tok:
                return node
            node = ("bin", tok[1], node, self.parse_mul())

    def parse_mul(self):
        node = self.parse_unary()
        while True:
            tok = self.accept_op("*", "/")
            if not tok:
                return node
            node = ("bin", tok[1], node, self.parse_unary())

    def parse_unary(self):
        tok = self.accept_op("-", "+", "!")
        if tok:
            return ("unary", tok[1], self.parse_unary())
        return self.parse_primary()

    def parse_primary(self):
        tok = self.peek()
        if tok is None:
            raise ExprSyntaxError("unexpected end of expression")
        kind, val = tok
        if kind == "num":
            self.pos += 1
            if any(ch in val for ch in ".eE"):
                return ("lit", float(val))
            return ("lit", int(val))
        if kind == "str":
            self.pos += 1
            return ("lit", val)
        if kind == "lit":
            self.pos += 1
            return ("lit", LITERALS[val])
        if kind == "ident":
            self.pos += 1
            if val == "params":
                if not self.accept_op("."):
                    raise ExprSyntaxError("'params' requires member access (params.key)")
                nxt = self.peek()
                if nxt is None or nxt[0] not in ("ident", "lit") and not (
                        nxt[0] == "op" and nxt[1] in ("and", "or", "not")):
                    raise ExprSyntaxError("expected parameter name after 'params.'")
                self.pos += 1
                return ("param", nxt[1])
            nxt = self.peek()
            if nxt is not None and nxt == ("op", "."):
                raise ExprSyntaxError("member access is only supported on 'params'")
            self.identifiers.append(val)
            return ("ident", val)
        if kind == "op" and val == "(":
            self.pos += 1
            node = self.parse_or()
            if not self.accept_op(")"):
                raise ExprSyntaxError("missing closing parenthesis")
            return node
        raise ExprSyntaxError("unexpected token %r" % (val,))


LITERALS = {"true": True, "false": False, "null": None,
            "True": True, "False": False, "None": None}

_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f",
            "\\": "\\", "/": "/", '"': '"', "'": "'"}


def unescape(s):
    if "\\" not in s:
        return s
    out = []
    i = 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            nxt = s[i + 1]
            if nxt == "u" and i + 5 < len(s) + 0 and len(s[i + 2:i + 6]) == 4:
                try:
                    out.append(chr(int(s[i + 2:i + 6], 16)))
                    i += 6
                    continue
                except ValueError:
                    pass
            out.append(_ESCAPES.get(nxt, nxt))
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _expr_error(exc, path):
    if exc.bare:
        return ETLError("BAD_EXPR", "ETL_ERROR: %s" % exc, path)
    return ETLError("BAD_EXPR", "ETL_ERROR: invalid expression: %s" % exc, path)


def validate_expr(src, path):
    """Return the list of identifiers referenced by the expression."""
    try:
        return Parser(tokenize(src)).parse()
    except ExprSyntaxError as exc:
        raise _expr_error(exc, path)


def compile_expr(src, path):
    """Parse an expression and return its AST."""
    try:
        parser = Parser(tokenize(src))
        parser.parse()
        return parser.ast
    except ExprSyntaxError as exc:
        raise _expr_error(exc, path)


# ---------------------------------------------------------------------------
# Expression evaluation
# ---------------------------------------------------------------------------

class EvalError(Exception):
    pass


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def type_tag(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if is_number(v):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    return "object"


def truthy(v):
    if v is None:
        return False
    return bool(v)


def tidy_number(v):
    if isinstance(v, float) and v.is_integer() and abs(v) < 2 ** 53:
        return int(v)
    return v


def evaluate(node, row, params=None):
    kind = node[0]
    if kind == "lit":
        return node[1]
    if kind == "param":
        if params is None:
            return None
        return params.get(node[1])
    if kind == "ident":
        return row.get(node[1])
    if kind == "and":
        if not truthy(evaluate(node[1], row, params)):
            return False
        return truthy(evaluate(node[2], row, params))
    if kind == "or":
        if truthy(evaluate(node[1], row, params)):
            return True
        return truthy(evaluate(node[2], row, params))
    if kind == "unary":
        op = node[1]
        val = evaluate(node[2], row, params)
        if op == "!":
            return not truthy(val)
        if val is None:
            return None
        if not is_number(val):
            raise EvalError("unary '%s' requires a number, got %s" % (op, type_tag(val)))
        return -val if op == "-" else val
    # binary
    op = node[1]
    left = evaluate(node[2], row, params)
    right = evaluate(node[3], row, params)
    if op in ("==", "!="):
        if left is None or right is None:
            return False
        if type_tag(left) != type_tag(right):
            return False
        return (left == right) if op == "==" else (left != right)
    if op in ("<", "<=", ">", ">="):
        if left is None or right is None:
            return False
        lt, rt = type_tag(left), type_tag(right)
        if lt != rt or lt not in ("number", "string", "bool"):
            return False
        if op == "<":
            return left < right
        if op == "<=":
            return left <= right
        if op == ">":
            return left > right
        return left >= right
    # arithmetic
    if left is None or right is None:
        return None
    if op == "+" and isinstance(left, str) and isinstance(right, str):
        return left + right
    if not (is_number(left) and is_number(right)):
        raise EvalError("operator '%s' not supported between %s and %s"
                        % (op, type_tag(left), type_tag(right)))
    try:
        if op == "+":
            res = left + right
        elif op == "-":
            res = left - right
        elif op == "*":
            res = left * right
        else:
            if right == 0:
                return None
            res = left / right
    except OverflowError:
        raise EvalError("numeric overflow in operator '%s'" % op)
    if isinstance(res, float) and (res != res or res in (float("inf"), float("-inf"))):
        raise EvalError("numeric overflow in operator '%s'" % op)
    return tidy_number(res)


# ---------------------------------------------------------------------------
# Step validation / normalization
# ---------------------------------------------------------------------------

def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def require_nonempty_str(step, field, base, trim=True):
    path = "%s.%s" % (base, field)
    if field not in step:
        raise schema_error("ETL_ERROR: missing required field '%s'" % field, path)
    val = step[field]
    if not isinstance(val, str):
        raise schema_error("ETL_ERROR: field '%s' must be a string" % field, path)
    stripped = val.strip()
    if not stripped:
        raise schema_error("ETL_ERROR: field '%s' must not be empty" % field, path)
    return stripped if trim else val


def normalize_select(step, base):
    path = base + ".columns"
    if "columns" not in step:
        raise schema_error("ETL_ERROR: missing required field 'columns'", path)
    cols = step["columns"]
    if not isinstance(cols, list):
        raise schema_error("ETL_ERROR: 'columns' must be an array of strings", path)
    if not cols:
        raise schema_error("ETL_ERROR: 'columns' must not be empty", path)
    for j, c in enumerate(cols):
        cpath = "%s[%d]" % (path, j)
        if not isinstance(c, str):
            raise schema_error("ETL_ERROR: column name must be a string", cpath)
        if not c.strip():
            raise schema_error("ETL_ERROR: column name must not be empty", cpath)
    return {"columns": list(cols)}


def normalize_filter(step, base):
    where = require_nonempty_str(step, "where", base)
    validate_expr(where, base + ".where")
    return {"where": where}


def normalize_map(step, base):
    as_ = require_nonempty_str(step, "as", base)
    expr = require_nonempty_str(step, "expr", base)
    validate_expr(expr, base + ".expr")
    return {"as": as_, "expr": expr}


def normalize_rename(step, base, allow_dup_targets=False):
    has_mapping = "mapping" in step
    has_from_to = "from" in step or "to" in step
    if has_mapping and has_from_to:
        raise schema_error(
            "ETL_ERROR: rename requires either 'from'/'to' or 'mapping', not both",
            base + ".mapping",
        )
    if has_mapping:
        path = base + ".mapping"
        mapping = step["mapping"]
        if not isinstance(mapping, dict):
            raise schema_error("ETL_ERROR: 'mapping' must be an object", path)
        if not mapping:
            raise schema_error("ETL_ERROR: 'mapping' must not be empty", path)
        for k, v in mapping.items():
            kpath = "%s.%s" % (path, k)
            if not k.strip():
                raise schema_error("ETL_ERROR: mapping key must not be empty", kpath)
            if not isinstance(v, str):
                raise schema_error("ETL_ERROR: mapping value must be a string", kpath)
            if not v.strip():
                raise schema_error("ETL_ERROR: mapping value must not be empty", kpath)
        targets = list(mapping.values())
        if not allow_dup_targets and len(set(targets)) != len(targets):
            raise schema_error("ETL_ERROR: mapping has duplicate target names", path)
        return {"mapping": dict(mapping)}
    if not has_from_to:
        raise schema_error(
            "ETL_ERROR: rename requires 'from' and 'to' or 'mapping'", base + ".mapping"
        )
    src = require_nonempty_str(step, "from", base)
    dst = require_nonempty_str(step, "to", base)
    return {"mapping": {src: dst}}


def normalize_limit(step, base):
    path = base + ".n"
    if "n" not in step:
        raise schema_error("ETL_ERROR: missing required field 'n'", path)
    n = step["n"]
    if isinstance(n, float) and n.is_integer():
        n = int(n)
    if not is_int(n):
        raise schema_error("ETL_ERROR: 'n' must be an integer", path)
    if n < 0:
        raise schema_error("ETL_ERROR: 'n' must be >= 0", path)
    return {"n": n}


NORMALIZERS = {
    "select": normalize_select,
    "filter": normalize_filter,
    "map": normalize_map,
    "rename": normalize_rename,
    "limit": normalize_limit,
}


def normalize_branch(step, base, execute=False):
    bpath = base + ".branches"
    if "branches" not in step:
        raise schema_error("ETL_ERROR: missing required field 'branches'", bpath)
    branches = step["branches"]
    if not isinstance(branches, list):
        raise schema_error("ETL_ERROR: 'branches' must be an array", bpath)
    if not branches:
        raise ETLError("MALFORMED_STEP", "ETL_ERROR: 'branches' must not be empty", bpath)
    out_branches = []
    seen_otherwise = False
    for j, br in enumerate(branches):
        jpath = "%s[%d]" % (bpath, j)
        if not isinstance(br, dict):
            raise schema_error("ETL_ERROR: branch must be an object", jpath)
        nb = {}
        if "id" in br and br["id"] is not None:
            if not isinstance(br["id"], str):
                raise schema_error("ETL_ERROR: branch 'id' must be a string", jpath + ".id")
            nb["id"] = br["id"]
        when = require_nonempty_str(br, "when", jpath)
        is_otherwise = when.lower() == "otherwise"
        if is_otherwise:
            when = "otherwise"
        if is_otherwise:
            if seen_otherwise:
                raise ETLError(
                    "MALFORMED_STEP",
                    "ETL_ERROR: at most one 'otherwise' branch is allowed", bpath,
                )
            seen_otherwise = True
        else:
            if seen_otherwise:
                raise ETLError(
                    "MALFORMED_STEP",
                    "ETL_ERROR: 'otherwise' branch must be last", bpath,
                )
            validate_expr(when, jpath + ".when")
        nb["when"] = when
        spath = jpath + ".steps"
        if "steps" not in br:
            raise schema_error("ETL_ERROR: missing required field 'steps'", spath)
        sub = br["steps"]
        if not isinstance(sub, list):
            raise schema_error("ETL_ERROR: 'steps' must be an array", spath)
        nb["steps"] = normalize_steps(sub, spath, execute)
        out_branches.append(nb)
    merge = step.get("merge")
    mpath = base + ".merge"
    if merge is None:
        merge = {}
    if not isinstance(merge, dict):
        raise schema_error("ETL_ERROR: 'merge' must be an object", mpath)
    strategy = merge.get("strategy", "concat")
    if strategy is None:
        strategy = "concat"
    if not isinstance(strategy, str):
        raise schema_error("ETL_ERROR: 'merge.strategy' must be a string", mpath + ".strategy")
    strategy = strategy.strip().lower()
    if strategy != "concat":
        raise schema_error(
            "ETL_ERROR: unsupported merge strategy '%s'" % strategy, mpath + ".strategy"
        )
    return {"branches": out_branches, "merge": {"strategy": strategy}}


NORMALIZERS["branch"] = normalize_branch


def _validate_param_value(v, path):
    if v is None or isinstance(v, (bool, int, float, str)):
        return
    if isinstance(v, list):
        for j, item in enumerate(v):
            _validate_param_value(item, "%s[%d]" % (path, j))
        return
    raise schema_error("ETL_ERROR: param values must be scalars or arrays", path)


def normalize_def(name, execute=False):
    if name in CTX.normalized:
        return CTX.normalized[name]
    dpath = "defs[%s]" % name
    d = CTX.raw[name]
    if not isinstance(d, dict):
        raise schema_error("ETL_ERROR: definition must be an object", dpath)
    if "steps" not in d:
        raise schema_error("ETL_ERROR: missing required field 'steps'", dpath + ".steps")
    if not isinstance(d["steps"], list):
        raise schema_error("ETL_ERROR: 'steps' must be an array", dpath + ".steps")
    CTX.stack.append(name)
    try:
        steps = normalize_steps(d["steps"], dpath + ".steps", execute)
    finally:
        CTX.stack.pop()
    CTX.normalized[name] = steps
    return steps


def normalize_call(step, base, execute=False):
    npath = base + ".name"
    if "name" not in step:
        raise schema_error("ETL_ERROR: missing required field 'name'", npath)
    name = step["name"]
    if not isinstance(name, str):
        raise schema_error("ETL_ERROR: field 'name' must be a string", npath)
    name = name.strip()
    if not NAME_RE.match(name):
        raise schema_error("ETL_ERROR: invalid definition name '%s'" % name, npath)
    ppath = base + ".params"
    params = step.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise schema_error("ETL_ERROR: 'params' must be an object", ppath)
    for k, v in params.items():
        _validate_param_value(v, "%s.%s" % (ppath, k))
    if name not in CTX.raw:
        raise ETLError("UNKNOWN_DEF", "ETL_ERROR: unknown definition '%s'" % name, npath)
    if name in CTX.stack:
        raise ETLError(
            "RECURSION_FORBIDDEN",
            "ETL_ERROR: recursive call to definition '%s'" % name, npath,
        )
    normalize_def(name, execute)
    return {"name": name, "params": dict(params)}


NORMALIZERS["call"] = normalize_call


def normalize_steps(steps, base_path, execute=False):
    return [
        normalize_step(step, "%s[%d]" % (base_path, i), execute)
        for i, step in enumerate(steps)
    ]


def normalize_step(step, base, execute=False):
    if not isinstance(step, dict):
        raise schema_error("ETL_ERROR: step must be an object", base)
    op_path = base + ".op"
    if "op" not in step:
        raise schema_error("ETL_ERROR: missing required field 'op'", op_path)
    op = step["op"]
    if not isinstance(op, str):
        raise schema_error("ETL_ERROR: 'op' must be a string", op_path)
    op = op.strip().lower()
    if not op:
        raise schema_error("ETL_ERROR: 'op' must not be empty", op_path)
    if op not in NORMALIZERS:
        raise ETLError("UNKNOWN_OP", "ETL_ERROR: unsupported op '%s'" % op, op_path)
    if op == "rename":
        fields = normalize_rename(step, base, allow_dup_targets=execute)
    elif op == "branch":
        fields = normalize_branch(step, base, execute)
    elif op == "call":
        fields = normalize_call(step, base, execute)
    else:
        fields = NORMALIZERS[op](step, base)
    out = {"op": op}
    for key in sorted(fields):
        out[key] = fields[key]
    return out


# ---------------------------------------------------------------------------
# Column tracking (only meaningful when the dataset has rows)
# ---------------------------------------------------------------------------

def check_columns(steps, dataset):
    if not dataset:
        return
    columns = []
    seen = set()
    for row in dataset:
        for k in row:
            if k not in seen:
                seen.add(k)
                columns.append(k)
    _check_steps(steps, set(columns), "pipeline.steps")


def _check_steps(steps, available, base_path):
    def missing(name, path):
        return ETLError(
            "MISSING_COLUMN", "ETL_ERROR: unknown column '%s'" % name, path
        )

    for i, step in enumerate(steps):
        base = "%s[%d]" % (base_path, i)
        op = step["op"]
        if op == "call":
            name = step["name"]
            available = _check_steps(
                CTX.normalized[name], set(available), "defs[%s].steps" % name
            )
        elif op == "branch":
            union = set()
            for j, br in enumerate(step["branches"]):
                jpath = "%s.branches[%d]" % (base, j)
                if br["when"] != "otherwise":
                    for ident in Parser(tokenize(br["when"])).parse():
                        if ident not in available:
                            raise missing(ident, jpath + ".when")
                union |= _check_steps(br["steps"], set(available), jpath + ".steps")
            available = union
        elif op == "select":
            for j, c in enumerate(step["columns"]):
                if c not in available:
                    raise missing(c, "%s.columns[%d]" % (base, j))
            available = set(step["columns"])
        elif op == "filter":
            for ident in Parser(tokenize(step["where"])).parse():
                if ident not in available:
                    raise missing(ident, base + ".where")
        elif op == "map":
            for ident in Parser(tokenize(step["expr"])).parse():
                if ident not in available:
                    raise missing(ident, base + ".expr")
            available.add(step["as"])
        elif op == "rename":
            mapping = step["mapping"]
            for src in mapping:
                if src not in available:
                    raise missing(src, "%s.mapping.%s" % (base, src))
            new_avail = set(c for c in available if c not in mapping)
            new_avail.update(mapping.values())
            available = new_avail
    return available


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

def _missing_column(name, path):
    return ETLError(
        "MISSING_COLUMN", "ETL_ERROR: column '%s' not found in row" % name, path
    )


def _rename_key(row, src, dst):
    if src == dst:
        return row
    out = {}
    for k, v in row.items():
        if k == src:
            out[dst] = v
        elif k == dst:
            continue
        else:
            out[k] = v
    return out


def execute_pipeline(steps, dataset):
    return execute_steps(steps, [dict(r) for r in dataset], "pipeline.steps")


def execute_branch(step, rows, base, params=None):
    branches = step["branches"]
    compiled = []
    for j, br in enumerate(branches):
        path = "%s.branches[%d].when" % (base, j)
        if br["when"] == "otherwise":
            compiled.append(None)
        else:
            compiled.append(compile_expr(br["when"], path))
    buckets = [[] for _ in branches]
    for row in rows:
        for j, ast in enumerate(compiled):
            if ast is None:
                buckets[j].append(row)
                break
            try:
                hit = evaluate(ast, row, params)
            except EvalError as exc:
                raise ETLError(
                    "EXECUTION_FAILED", "ETL_ERROR: %s" % exc,
                    "%s.branches[%d].when" % (base, j),
                )
            if truthy(hit):
                buckets[j].append(row)
                break
    out = []
    for j, br in enumerate(branches):
        out.extend(execute_steps(
            br["steps"], buckets[j], "%s.branches[%d].steps" % (base, j), params
        ))
    return out


def execute_steps(steps, rows, base_path, params=None):
    for i, step in enumerate(steps):
        base = "%s[%d]" % (base_path, i)
        op = step["op"]
        if op == "call":
            name = step["name"]
            rows = execute_steps(
                CTX.normalized[name], rows, "defs[%s].steps" % name, step["params"]
            )
        elif op == "branch":
            rows = execute_branch(step, rows, base, params)
        elif op == "select":
            cols = step["columns"]
            new_rows = []
            for row in rows:
                out = {}
                for j, c in enumerate(cols):
                    if c not in row:
                        raise _missing_column(c, "%s.columns[%d]" % (base, j))
                    out[c] = row[c]
                new_rows.append(out)
            rows = new_rows
        elif op == "filter":
            path = base + ".where"
            ast = compile_expr(step["where"], path)
            new_rows = []
            for row in rows:
                try:
                    keep = evaluate(ast, row, params)
                except EvalError as exc:
                    raise ETLError("EXECUTION_FAILED", "ETL_ERROR: %s" % exc, path)
                if truthy(keep):
                    new_rows.append(row)
            rows = new_rows
        elif op == "map":
            path = base + ".expr"
            ast = compile_expr(step["expr"], path)
            target = step["as"]
            for row in rows:
                try:
                    row[target] = evaluate(ast, row, params)
                except EvalError as exc:
                    raise ETLError("EXECUTION_FAILED", "ETL_ERROR: %s" % exc, path)
        elif op == "rename":
            mapping = step["mapping"]
            new_rows = []
            for row in rows:
                for src, dst in mapping.items():
                    if src not in row:
                        raise _missing_column(src, "%s.mapping.%s" % (base, src))
                    row = _rename_key(row, src, dst)
                new_rows.append(row)
            rows = new_rows
        elif op == "limit":
            rows = rows[: step["n"]]
        else:  # pragma: no cover - normalization rejects unknown ops
            raise ETLError("EXECUTION_FAILED", "ETL_ERROR: unsupported op '%s'" % op, base)
    return rows


# ---------------------------------------------------------------------------
# Request handling
# ---------------------------------------------------------------------------

def _initial_columns(dataset):
    cols = set()
    for row in dataset:
        cols.update(row.keys())
    return cols


def validate_library(library):
    if library is None:
        return {}
    if not isinstance(library, dict):
        raise schema_error("ETL_ERROR: 'library' must be an object", "library")
    for ns, entry in library.items():
        npath = "library.%s" % ns
        if not isinstance(entry, dict):
            raise schema_error("ETL_ERROR: namespace must be an object", npath)
        defs = entry.get("defs")
        if defs is None:
            defs = {}
        if not isinstance(defs, dict):
            raise schema_error("ETL_ERROR: 'defs' must be an object", npath + ".defs")
        for name, d in defs.items():
            dpath = "%s.defs.%s" % (npath, name)
            if not isinstance(d, dict):
                raise schema_error("ETL_ERROR: definition must be an object", dpath)
            if "steps" not in d:
                raise schema_error("ETL_ERROR: missing required field 'steps'",
                                   dpath + ".steps")
            if not isinstance(d["steps"], list):
                raise schema_error("ETL_ERROR: 'steps' must be an array", dpath + ".steps")
    return library


def normalize_compose(compose, library, execute=False):
    """Return a list of (normalized_steps, base_path, params) segments."""
    if not isinstance(compose, list):
        raise schema_error("ETL_ERROR: 'compose' must be an array", "compose")
    segments = []
    lib_cache = {}
    for i, item in enumerate(compose):
        ipath = "compose[%d]" % i
        if not isinstance(item, dict):
            raise schema_error("ETL_ERROR: compose item must be an object", ipath)
        has_ref = "ref" in item
        has_steps = "steps" in item
        if has_ref and has_steps:
            raise schema_error(
                "ETL_ERROR: compose item requires either 'ref' or 'steps', not both", ipath
            )
        if has_steps:
            sub = item["steps"]
            spath = ipath + ".steps"
            if not isinstance(sub, list):
                raise schema_error("ETL_ERROR: 'steps' must be an array", spath)
            segments.append((normalize_steps(sub, spath, execute), spath, None))
            continue
        rpath = ipath + ".ref"
        if not has_ref:
            raise schema_error("ETL_ERROR: compose item requires 'ref' or 'steps'", rpath)
        ref = item["ref"]
        if not isinstance(ref, str):
            raise schema_error("ETL_ERROR: 'ref' must be a string", rpath)
        parts = ref.split(":")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            raise schema_error("ETL_ERROR: invalid library reference '%s'" % ref, rpath)
        ns, name = parts
        params = item.get("params", {})
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise schema_error("ETL_ERROR: 'params' must be an object", ipath + ".params")
        if ns not in library:
            raise ETLError("UNKNOWN_NAMESPACE",
                           "ETL_ERROR: unknown namespace '%s'" % ns, rpath)
        defs = library[ns].get("defs") or {}
        if name not in defs:
            raise ETLError("UNKNOWN_LIB_REF",
                           "ETL_ERROR: unknown library definition '%s'" % ref, rpath)
        spath = "library.%s.defs.%s.steps" % (ns, name)
        if ref not in lib_cache:
            lib_cache[ref] = normalize_steps(defs[name]["steps"], spath, execute)
        segments.append((lib_cache[ref], spath, dict(params)))
    return segments


def process(raw, execute=False):
    try:
        req = json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise schema_error("ETL_ERROR: invalid JSON input: %s" % exc, "")
    if not isinstance(req, dict):
        raise schema_error("ETL_ERROR: request must be a JSON object", "")
    has_compose = "compose" in req
    if has_compose and "pipeline" in req:
        raise schema_error(
            "ETL_ERROR: 'compose' and 'pipeline.steps' are mutually exclusive", "compose"
        )
    steps = None
    if not has_compose:
        if "pipeline" not in req:
            raise schema_error("ETL_ERROR: missing required field 'pipeline'", "pipeline")
        pipeline = req["pipeline"]
        if not isinstance(pipeline, dict):
            raise schema_error("ETL_ERROR: 'pipeline' must be an object", "pipeline")
        if "steps" not in pipeline:
            raise schema_error("ETL_ERROR: missing required field 'steps'", "pipeline.steps")
        steps = pipeline["steps"]
        if not isinstance(steps, list):
            raise schema_error("ETL_ERROR: 'steps' must be an array", "pipeline.steps")
    if "dataset" not in req:
        raise schema_error("ETL_ERROR: missing required field 'dataset'", "dataset")
    dataset = req["dataset"]
    if not isinstance(dataset, list):
        raise schema_error("ETL_ERROR: 'dataset' must be an array", "dataset")
    for i, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_error(
                "ETL_ERROR: dataset rows must be objects", "dataset[%d]" % i
            )

    global CTX
    defs = req.get("defs")
    if defs is None:
        defs = {}
    if not isinstance(defs, dict):
        raise schema_error("ETL_ERROR: 'defs' must be an object", "defs")
    for name in defs:
        if not NAME_RE.match(name):
            raise schema_error(
                "ETL_ERROR: invalid definition name '%s'" % name, "defs[%s]" % name
            )
    CTX = DefsContext(defs)

    if has_compose:
        library = validate_library(req.get("library"))
        segments = normalize_compose(req["compose"], library, execute)
        for name in defs:
            normalize_def(name, execute)
        normalized = [st for seg in segments for st in seg[0]]
        if not execute:
            if dataset:
                available = _initial_columns(dataset)
                for seg_steps, seg_path, _ in segments:
                    available = _check_steps(seg_steps, available, seg_path)
            return {"status": "ok", "normalized": {"steps": normalized}}
        rows = [dict(r) for r in dataset]
        for seg_steps, seg_path, params in segments:
            rows = execute_steps(seg_steps, rows, seg_path, params)
        return {
            "status": "ok",
            "data": rows,
            "metrics": {"rows_in": len(dataset), "rows_out": len(rows)},
        }

    normalized = normalize_steps(steps, "pipeline.steps", execute)
    for name in defs:
        normalize_def(name, execute)
    if not execute:
        check_columns(normalized, dataset)
        return {"status": "ok", "normalized": {"steps": normalized}}

    data = execute_pipeline(normalized, dataset)
    return {
        "status": "ok",
        "data": data,
        "metrics": {"rows_in": len(dataset), "rows_out": len(data)},
    }


TRUE_WORDS = ("1", "true", "yes", "on", "y", "t")
FALSE_WORDS = ("0", "false", "no", "off", "n", "f")


def parse_args(argv):
    execute = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--execute":
            if i + 1 < len(argv) and argv[i + 1].lower() in TRUE_WORDS + FALSE_WORDS:
                execute = argv[i + 1].lower() in TRUE_WORDS
                i += 2
                continue
            execute = True
        elif arg.startswith("--execute="):
            execute = arg.split("=", 1)[1].strip().lower() in TRUE_WORDS
        elif arg == "--no-execute":
            execute = False
        i += 1
    return execute


def main():
    execute = parse_args(sys.argv[1:])
    raw = sys.stdin.read()
    try:
        result = process(raw, execute)
    except ETLError as err:
        out = {
            "status": "error",
            "error_code": err.code,
            "message": err.message,
            "path": err.path,
        }
        sys.stdout.write(json.dumps(out) + "\n")
        return 1
    except RecursionError:
        out = {
            "status": "error",
            "error_code": "EXECUTION_FAILED",
            "message": "ETL_ERROR: expression too deeply nested",
            "path": "pipeline.steps",
        }
        sys.stdout.write(json.dumps(out) + "\n")
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
