#!/usr/bin/env python3
"""ETL pipeline specification parser / validator / normalizer / executor.

Reads a JSON request from STDIN, writes a JSON response to STDOUT.
Exit code 0 on success, 1 on error.

Usage: python etl_pipeline.py [--execute[=true|false]]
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
# Expression parsing
# ---------------------------------------------------------------------------

class ExprSyntaxError(Exception):
    pass


class UnsupportedOperator(ExprSyntaxError):
    pass


KEYWORDS = {"and": "&&", "or": "||", "not": "!"}
LITERALS = {"true": True, "false": False, "null": None}
TWO_CHAR_OPS = (">=", "<=", "==", "!=", "&&", "||")
ONE_CHAR_OPS = ("!", "*", "/", ">", "<")
# Characters that may form operator runs (+ - ( ) are always single tokens).
SYMBOL_CHARS = set("=<>!&|^%~*/@#$?:;`\\")


def split_symbol_run(run):
    """Split a run of symbol characters into known operators, or None."""
    if "**" in run or "//" in run:
        return None
    out = []
    i = 0
    while i < len(run):
        if run[i:i + 2] in TWO_CHAR_OPS:
            out.append(run[i:i + 2])
            i += 2
        elif run[i] in ONE_CHAR_OPS:
            out.append(run[i])
            i += 1
        else:
            return None
    return out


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
            if j < n and src[j] in "eE":
                k = j + 1
                if k < n and src[k] in "+-":
                    k += 1
                if k < n and src[k].isdigit():
                    while k < n and src[k].isdigit():
                        k += 1
                    j = k
            if j < n and (src[j].isalnum() or src[j] in "_."):
                raise ExprSyntaxError("malformed number at position %d" % i)
            text = src[i:j]
            if any(ch in text for ch in ".eE"):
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
            if j + 1 < n and src[j] == "." and (src[j + 1].isalpha() or src[j + 1] == "_"):
                k = j + 1
                while k < n and (src[k].isalnum() or src[k] == "_"):
                    k += 1
                tokens.append(("member", word, src[j + 1:k]))
                i = k
                continue
            if word in KEYWORDS:
                tokens.append(("op", KEYWORDS[word]))
            elif word in LITERALS:
                tokens.append(("lit", LITERALS[word]))
            else:
                tokens.append(("ident", word))
            i = j
            continue
        if c in "'\"":
            q = c
            j = i + 1
            buf = []
            while j < n and src[j] != q:
                if src[j] == "\\" and j + 1 < n:
                    esc = src[j + 1]
                    buf.append({"n": "\n", "t": "\t", "r": "\r"}.get(esc, esc))
                    j += 2
                    continue
                buf.append(src[j])
                j += 1
            if j >= n:
                raise ExprSyntaxError("unterminated string literal")
            tokens.append(("lit", "".join(buf)))
            i = j + 1
            continue
        if c in "+-()":
            tokens.append(("op", c))
            i += 1
            continue
        if c in SYMBOL_CHARS:
            j = i
            while j < n and src[j] in SYMBOL_CHARS:
                j += 1
            run = src[i:j]
            parts = split_symbol_run(run)
            if parts is None:
                raise UnsupportedOperator("unsupported operator '%s'" % run)
            for p in parts:
                tokens.append(("op", p))
            i = j
            continue
        raise ExprSyntaxError("unexpected character %r at position %d" % (c, i))
    return tokens


class Parser:
    """Recursive-descent parser producing a tuple-based AST.

    or      := and ('||' and)*
    and     := not ('&&' not)*
    not     := '!' not | cmp
    cmp     := add (cmpop add)*
    add     := mul (('+'|'-') mul)*
    mul     := unary (('*'|'/') unary)*
    unary   := ('-'|'+'|'!') unary | atom
    atom    := literal | ident | '(' or ')'

    AST nodes: ("lit", v) ("var", name) ("un", op, a) ("bin", op, a, b)
    """

    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0

    def peek(self):
        if self.pos < len(self.tokens):
            return self.tokens[self.pos]
        return None

    def accept(self, *ops):
        t = self.peek()
        if t is not None and t[0] == "op" and t[1] in ops:
            self.pos += 1
            return t[1]
        return None

    def parse(self):
        if not self.tokens:
            raise ExprSyntaxError("empty expression")
        node = self.parse_or()
        if self.pos != len(self.tokens):
            raise ExprSyntaxError("unexpected token %r" % (self.tokens[self.pos][1],))
        return node

    def _binary(self, sub, ops):
        node = sub()
        while True:
            op = self.accept(*ops)
            if not op:
                return node
            node = ("bin", op, node, sub())

    def parse_or(self):
        return self._binary(self.parse_and, ("||",))

    def parse_and(self):
        return self._binary(self.parse_not, ("&&",))

    def parse_not(self):
        if self.accept("!"):
            return ("un", "!", self.parse_not())
        return self.parse_cmp()

    def parse_cmp(self):
        return self._binary(self.parse_add, (">", ">=", "<", "<=", "==", "!="))

    def parse_add(self):
        return self._binary(self.parse_mul, ("+", "-"))

    def parse_mul(self):
        return self._binary(self.parse_unary, ("*", "/"))

    def parse_unary(self):
        op = self.accept("-", "+", "!")
        if op:
            return ("un", op, self.parse_unary())
        return self.parse_atom()

    def parse_atom(self):
        t = self.peek()
        if t is None:
            raise ExprSyntaxError("unexpected end of expression")
        kind, val = t[0], t[1]
        if kind == "member":
            self.pos += 1
            if val != "params":
                raise ExprSyntaxError("member access is only supported on 'params'")
            return ("param", t[2])
        if kind == "ident" and val == "params":
            raise ExprSyntaxError("'params' must be used as 'params.<key>'")
        if kind == "lit":
            self.pos += 1
            return ("lit", val)
        if kind == "ident":
            self.pos += 1
            return ("var", val)
        if kind == "op" and val == "(":
            self.pos += 1
            node = self.parse_or()
            if not self.accept(")"):
                raise ExprSyntaxError("missing closing parenthesis")
            return node
        raise ExprSyntaxError("unexpected token %r" % (val,))


def compile_expr(src, path):
    try:
        return Parser(tokenize(src)).parse()
    except UnsupportedOperator as e:
        raise ETLError("BAD_EXPR", "ETL_ERROR: %s" % e, path)
    except ExprSyntaxError as e:
        raise ETLError("BAD_EXPR", "ETL_ERROR: invalid expression %r: %s" % (src, e), path)
    except RecursionError:
        raise ETLError("BAD_EXPR", "ETL_ERROR: expression too deeply nested", path)


# ---------------------------------------------------------------------------
# Expression evaluation
# ---------------------------------------------------------------------------

class EvalError(Exception):
    pass


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def type_tag(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if is_num(v):
        return "num"
    if isinstance(v, str):
        return "str"
    if isinstance(v, list):
        return "array"
    return "object"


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


def evaluate(node, row, params=None):
    kind = node[0]
    if kind == "lit":
        return node[1]
    if kind == "var":
        return row.get(node[1])
    if kind == "param":
        return (params or {}).get(node[1])
    if kind == "un":
        op = node[1]
        v = evaluate(node[2], row, params)
        if op == "!":
            return not truthy(v)
        if v is None:
            return None
        if not is_num(v):
            raise EvalError("unary '%s' requires a number, got %s" % (op, type_tag(v)))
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
        if a is None or b is None:
            return False
        if type_tag(a) != type_tag(b):
            return False
        return (a == b) if op == "==" else (a != b)
    if op in ("<", "<=", ">", ">="):
        if a is None or b is None:
            return False
        ta, tb = type_tag(a), type_tag(b)
        if ta != tb or ta not in ("num", "str", "bool"):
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
                        % (op, type_tag(a), type_tag(b)))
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
        raise EvalError("numeric overflow")
    if isinstance(r, float) and (r != r or r in (float("inf"), float("-inf"))):
        raise EvalError("numeric overflow")
    return tidy_num(r)


# ---------------------------------------------------------------------------
# Step validation / normalization
# ---------------------------------------------------------------------------

SUPPORTED_OPS = ("select", "filter", "map", "rename", "limit")


def require_trimmed_string(step, field, base):
    path = "%s.%s" % (base, field)
    if field not in step:
        raise schema_error("ETL_ERROR: missing required field '%s'" % field, path)
    val = step[field]
    if not isinstance(val, str):
        raise schema_error("ETL_ERROR: field '%s' must be a string" % field, path)
    val = val.strip()
    if not val:
        raise schema_error("ETL_ERROR: field '%s' must not be empty" % field, path)
    return val


def ordered(op, fields):
    out = {"op": op}
    for k in sorted(fields):
        out[k] = fields[k]
    return out


def norm_select(step, base):
    path = base + ".columns"
    if "columns" not in step:
        raise schema_error("ETL_ERROR: missing required field 'columns'", path)
    cols = step["columns"]
    if not isinstance(cols, list):
        raise schema_error("ETL_ERROR: field 'columns' must be an array of strings", path)
    if not cols:
        raise schema_error("ETL_ERROR: field 'columns' must not be empty", path)
    for c in cols:
        if not isinstance(c, str):
            raise schema_error("ETL_ERROR: column names must be strings", path)
        if not c.strip():
            raise schema_error("ETL_ERROR: column names must not be empty", path)
    return ordered("select", {"columns": list(cols)}), None


def norm_filter(step, base):
    where = require_trimmed_string(step, "where", base)
    ast = compile_expr(where, base + ".where")
    return ordered("filter", {"where": where}), ast


def norm_map(step, base):
    as_ = require_trimmed_string(step, "as", base)
    expr = require_trimmed_string(step, "expr", base)
    ast = compile_expr(expr, base + ".expr")
    return ordered("map", {"as": as_, "expr": expr}), ast


def norm_rename(step, base):
    has_mapping = "mapping" in step
    has_from = "from" in step
    has_to = "to" in step
    if has_mapping and (has_from or has_to):
        raise schema_error(
            "ETL_ERROR: rename accepts either 'mapping' or 'from'/'to', not both",
            base + ".mapping")
    if has_mapping:
        path = base + ".mapping"
        mapping = step["mapping"]
        if not isinstance(mapping, dict):
            raise schema_error("ETL_ERROR: field 'mapping' must be an object", path)
        if not mapping:
            raise schema_error("ETL_ERROR: field 'mapping' must not be empty", path)
        for k, v in mapping.items():
            kpath = "%s.%s" % (path, k)
            if not k.strip():
                raise schema_error("ETL_ERROR: mapping keys must not be empty", kpath)
            if not isinstance(v, str):
                raise schema_error("ETL_ERROR: mapping values must be strings", kpath)
            if not v.strip():
                raise schema_error("ETL_ERROR: mapping values must not be empty", kpath)
        return ordered("rename", {"mapping": dict(mapping)}), "mapping"
    if not has_from and not has_to:
        raise schema_error(
            "ETL_ERROR: rename requires 'mapping' or 'from' and 'to'", base + ".mapping")
    frm = require_trimmed_string(step, "from", base)
    to = require_trimmed_string(step, "to", base)
    return ordered("rename", {"mapping": {frm: to}}), "from"


def norm_limit(step, base):
    path = base + ".n"
    if "n" not in step:
        raise schema_error("ETL_ERROR: missing required field 'n'", path)
    n = step["n"]
    if isinstance(n, bool) or not isinstance(n, int):
        raise schema_error("ETL_ERROR: field 'n' must be an integer", path)
    if n < 0:
        raise schema_error("ETL_ERROR: field 'n' must be >= 0", path)
    return ordered("limit", {"n": n}), None


NORMALIZERS = {
    "select": norm_select,
    "filter": norm_filter,
    "map": norm_map,
    "rename": norm_rename,
    "limit": norm_limit,
    "branch": None,  # handled specially in normalize_step
    "call": None,    # handled specially in normalize_step
}

DEF_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def new_context(defs):
    return {"defs": defs, "compiled": {}, "calls": None}


def is_param_value(v, top=True):
    if v is None or isinstance(v, (bool, int, float, str)):
        return True
    if isinstance(v, list):
        return all(is_param_value(x, False) for x in v)
    return False


def norm_call(step, base, available, execute, ctx):
    npath = base + ".name"
    if "name" not in step:
        raise schema_error("ETL_ERROR: missing required field 'name'", npath)
    name = step["name"]
    if not isinstance(name, str):
        raise schema_error("ETL_ERROR: field 'name' must be a string", npath)
    name = name.strip()
    if not DEF_NAME_RE.match(name):
        raise schema_error("ETL_ERROR: invalid definition name '%s'" % name, npath)
    ppath = base + ".params"
    params = step.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise schema_error("ETL_ERROR: field 'params' must be an object", ppath)
    for k, v in params.items():
        if not is_param_value(v):
            raise schema_error(
                "ETL_ERROR: param '%s' must be a scalar or array of scalars" % k,
                "%s.%s" % (ppath, k))
    defs = ctx["defs"]
    if name not in defs:
        raise ETLError("UNKNOWN_DEF", "ETL_ERROR: unknown definition '%s'" % name, npath)
    if ctx["calls"] is not None:
        ctx["calls"].append((name, npath))
    norm = {"op": "call", "name": name, "params": dict(params)}
    if available is not None and not execute and ctx.get("resolved"):
        # Track columns through the sub-pipeline (cycles already rejected).
        _n, _c, available = normalize_steps(
            defs[name]["steps"], "defs[%s].steps" % name, list(available),
            execute, ctx)
    elif not ctx.get("resolved"):
        available = None
    return norm, (ctx["compiled"], name), available


def normalize_step(step, base, available, execute, ctx):
    if not isinstance(step, dict):
        raise schema_error("ETL_ERROR: step must be an object", base)
    if "op" not in step:
        raise schema_error("ETL_ERROR: missing required field 'op'", base + ".op")
    op = step["op"]
    if not isinstance(op, str):
        raise schema_error("ETL_ERROR: field 'op' must be a string", base + ".op")
    op = op.strip().lower()
    if not op:
        raise schema_error("ETL_ERROR: field 'op' must not be empty", base + ".op")
    if op not in NORMALIZERS:
        raise ETLError("UNKNOWN_OP", "ETL_ERROR: unsupported op '%s'" % op, base + ".op")
    if op == "branch":
        return norm_branch(step, base, available, execute, ctx)
    if op == "call":
        return norm_call(step, base, available, execute, ctx)
    norm, extra = NORMALIZERS[op](step, base)
    if not execute:
        available = check_columns(norm, base, available)
    return norm, extra, available


def normalize_steps(steps, prefix, available, execute, ctx):
    normalized = []
    compiled = []
    for i, step in enumerate(steps):
        base = "%s[%d]" % (prefix, i)
        norm, extra, available = normalize_step(step, base, available, execute, ctx)
        normalized.append(norm)
        compiled.append((norm, extra, base))
    return normalized, compiled, available


def norm_branch(step, base, available, execute, ctx):
    bpath = base + ".branches"
    if "branches" not in step:
        raise schema_error("ETL_ERROR: missing required field 'branches'", bpath)
    branches = step["branches"]
    if not isinstance(branches, list):
        raise schema_error("ETL_ERROR: field 'branches' must be an array", bpath)
    if not branches:
        raise schema_error("ETL_ERROR: field 'branches' must not be empty", bpath)

    # Structural pass: shape of each branch and its 'when'.
    whens = []
    for j, br in enumerate(branches):
        jpath = "%s[%d]" % (bpath, j)
        if not isinstance(br, dict):
            raise schema_error("ETL_ERROR: branch must be an object", jpath)
        if br.get("id") is not None and not isinstance(br["id"], str):
            raise schema_error("ETL_ERROR: field 'id' must be a string", jpath + ".id")
        when = require_trimmed_string(br, "when", jpath)
        if when.lower() == "otherwise":
            when = "otherwise"
        whens.append(when)
        if "steps" not in br:
            raise schema_error("ETL_ERROR: missing required field 'steps'",
                               jpath + ".steps")
        if not isinstance(br["steps"], list):
            raise schema_error("ETL_ERROR: field 'steps' must be an array",
                               jpath + ".steps")

    n_other = whens.count("otherwise")
    if n_other > 1:
        raise ETLError("MALFORMED_STEP",
                       "ETL_ERROR: at most one 'otherwise' branch is allowed", bpath)
    if n_other == 1 and whens[-1] != "otherwise":
        raise ETLError("MALFORMED_STEP",
                       "ETL_ERROR: 'otherwise' branch must be last", bpath)

    # Merge validation.
    mpath = base + ".merge"
    merge = step.get("merge")
    if merge is None:
        merge = {}
    if not isinstance(merge, dict):
        raise schema_error("ETL_ERROR: field 'merge' must be an object", mpath)
    strategy = merge.get("strategy")
    if strategy is None:
        strategy = "concat"
    if not isinstance(strategy, str):
        raise schema_error("ETL_ERROR: field 'strategy' must be a string",
                           mpath + ".strategy")
    strategy = strategy.strip().lower() or "concat"
    if strategy != "concat":
        raise ETLError("MALFORMED_STEP",
                       "ETL_ERROR: unsupported merge strategy '%s'" % strategy,
                       mpath + ".strategy")

    norm_branches = []
    compiled_branches = []
    out_cols = None if available is None else []
    for j, br in enumerate(branches):
        jpath = "%s[%d]" % (bpath, j)
        when = whens[j]
        ast = None if when == "otherwise" else compile_expr(when, jpath + ".when")
        sub_norm, sub_comp, sub_avail = normalize_steps(
            br["steps"], jpath + ".steps",
            None if available is None else list(available), execute, ctx)
        nb = {}
        if br.get("id") is not None:
            nb["id"] = br["id"]
        nb["when"] = when
        nb["steps"] = sub_norm
        norm_branches.append(nb)
        compiled_branches.append((ast, sub_comp, jpath))
        if out_cols is not None:
            if sub_avail is None:
                out_cols = None
            else:
                for c in sub_avail:
                    if c not in out_cols:
                        out_cols.append(c)
    norm = {"op": "branch", "branches": norm_branches,
            "merge": {"strategy": strategy}}
    return norm, compiled_branches, out_cols


def check_columns(norm, base, available):
    """Track available columns (only when known) and report MISSING_COLUMN."""
    if available is None:
        return None
    op = norm["op"]
    if op == "select":
        for c in norm["columns"]:
            if c not in available:
                raise ETLError("MISSING_COLUMN",
                               "ETL_ERROR: column '%s' not found" % c,
                               "%s.columns" % base)
        return list(dict.fromkeys(norm["columns"]))
    if op == "rename":
        for k in norm["mapping"]:
            if k not in available:
                raise ETLError("MISSING_COLUMN",
                               "ETL_ERROR: column '%s' not found" % k,
                               "%s.mapping" % base)
        mapping = norm["mapping"]
        return list(dict.fromkeys(mapping.get(c, c) for c in available))
    if op == "map":
        cols = list(available)
        if norm["as"] not in cols:
            cols.append(norm["as"])
        return cols
    return available


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

def missing_column(col, path):
    return ETLError("MISSING_COLUMN",
                    "ETL_ERROR: column '%s' not found in row" % col, path)


def exec_select(rows, norm, extra, base, params=None):
    cols = norm["columns"]
    out = []
    for row in rows:
        new = {}
        for j, c in enumerate(cols):
            if c not in row:
                raise missing_column(c, "%s.columns[%d]" % (base, j))
            new[c] = row[c]
        out.append(new)
    return out


def exec_filter(rows, norm, ast, base, params=None):
    out = []
    for row in rows:
        try:
            v = evaluate(ast, row, params)
        except EvalError as e:
            raise ETLError("EXECUTION_FAILED", "ETL_ERROR: %s" % e, base + ".where")
        if truthy(v):
            out.append(row)
    return out


def exec_map(rows, norm, ast, base, params=None):
    target = norm["as"]
    out = []
    for row in rows:
        try:
            v = evaluate(ast, row, params)
        except EvalError as e:
            raise ETLError("EXECUTION_FAILED", "ETL_ERROR: %s" % e, base + ".expr")
        new = dict(row)
        new[target] = v
        out.append(new)
    return out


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


def exec_rename(rows, norm, form, base, params=None):
    out = []
    for row in rows:
        for src, dst in norm["mapping"].items():
            if src not in row:
                if form == "from":
                    path = base + ".from"
                else:
                    path = "%s.mapping.%s" % (base, src)
                raise missing_column(src, path)
            row = rename_key(row, src, dst)
        out.append(row)
    return out


def exec_limit(rows, norm, extra, base, params=None):
    return rows[:norm["n"]]


def exec_branch(rows, norm, branches, base, params=None):
    buckets = [[] for _ in branches]
    for row in rows:
        for j, (ast, _sub, jpath) in enumerate(branches):
            if ast is None:
                buckets[j].append(row)
                break
            try:
                v = evaluate(ast, row, params)
            except EvalError as e:
                raise ETLError("EXECUTION_FAILED", "ETL_ERROR: %s" % e, jpath + ".when")
            if truthy(v):
                buckets[j].append(row)
                break
    out = []
    for j, (_ast, sub, _jpath) in enumerate(branches):
        out.extend(run_steps(buckets[j], sub, params))
    return out


def exec_call(rows, norm, extra, base, params=None):
    compiled_defs, name = extra
    return run_steps(rows, compiled_defs[name], norm["params"])


def exec_fragment(rows, norm, extra, base, params=None):
    sub, frag_params = extra
    return run_steps(rows, sub, frag_params)


def run_steps(rows, compiled, params=None):
    for norm, extra, base in compiled:
        try:
            rows = EXECUTORS[norm["op"]](rows, norm, extra, base, params)
        except RecursionError:
            raise ETLError("EXECUTION_FAILED",
                           "ETL_ERROR: expression too deeply nested", base)
    return rows


EXECUTORS = {
    "fragment": exec_fragment,
    "call": exec_call,
    "branch": exec_branch,
    "select": exec_select,
    "filter": exec_filter,
    "map": exec_map,
    "rename": exec_rename,
    "limit": exec_limit,
}


# ---------------------------------------------------------------------------
# Request processing
# ---------------------------------------------------------------------------

def check_recursion(graph):
    state = {}  # name -> 1 (visiting) / 2 (done)

    def visit(name):
        state[name] = 1
        for callee, path in graph.get(name, ()):
            st = state.get(callee)
            if st == 1:
                raise ETLError("RECURSION_FORBIDDEN",
                               "ETL_ERROR: recursive call to '%s'" % callee, path)
            if st is None:
                visit(callee)
        state[name] = 2

    try:
        for name in graph:
            if name not in state:
                visit(name)
    except RecursionError:
        raise ETLError("RECURSION_FORBIDDEN",
                       "ETL_ERROR: call chain too deep", "defs")


def validate_library(req):
    library = req.get("library")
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
                raise schema_error("ETL_ERROR: 'steps' must be an array",
                                   dpath + ".steps")
    return library


def resolve_ref(item, ipath, library):
    rpath = ipath + ".ref"
    ref = item["ref"]
    if not isinstance(ref, str):
        raise schema_error("ETL_ERROR: field 'ref' must be a string", rpath)
    ref = ref.strip()
    parts = ref.split(":")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise schema_error("ETL_ERROR: invalid reference '%s' (expected 'ns:name')"
                           % ref, rpath)
    ns, name = parts
    if ns not in library:
        raise ETLError("UNKNOWN_NAMESPACE",
                       "ETL_ERROR: unknown namespace '%s'" % ns, rpath)
    defs = library[ns].get("defs") or {}
    if name not in defs:
        raise ETLError("UNKNOWN_LIB_REF",
                       "ETL_ERROR: unknown definition '%s' in namespace '%s'"
                       % (name, ns), rpath)
    ppath = ipath + ".params"
    if "params" in item:
        params = item["params"]
        if not isinstance(params, dict):
            raise schema_error("ETL_ERROR: field 'params' must be an object", ppath)
    else:
        params = {}
    for k, v in params.items():
        if not is_param_value(v):
            raise schema_error(
                "ETL_ERROR: param '%s' must be a scalar or array of scalars" % k,
                "%s.%s" % (ppath, k))
    return defs[name]["steps"], "library.%s.defs.%s.steps" % (ns, name), dict(params)


def normalize_compose(req, library, available, execute, ctx):
    compose = req["compose"]
    if not isinstance(compose, list):
        raise schema_error("ETL_ERROR: 'compose' must be an array", "compose")
    # Validate every library definition up front.
    for ns, entry in library.items():
        for name, d in (entry.get("defs") or {}).items():
            normalize_steps(d["steps"], "library.%s.defs.%s.steps" % (ns, name),
                            None, True, ctx)
    normalized = []
    compiled = []
    for i, item in enumerate(compose):
        ipath = "compose[%d]" % i
        if not isinstance(item, dict):
            raise schema_error("ETL_ERROR: compose entry must be an object", ipath)
        has_ref = "ref" in item
        has_steps = "steps" in item
        if has_ref and has_steps:
            raise schema_error(
                "ETL_ERROR: compose entry accepts either 'ref' or 'steps', not both",
                ipath)
        if has_ref:
            steps, prefix, params = resolve_ref(item, ipath, library)
        elif has_steps:
            steps = item["steps"]
            if not isinstance(steps, list):
                raise schema_error("ETL_ERROR: 'steps' must be an array",
                                   ipath + ".steps")
            prefix, params = ipath + ".steps", {}
        else:
            raise schema_error("ETL_ERROR: compose entry requires 'ref' or 'steps'",
                               ipath + ".ref")
        sub_norm, sub_comp, available = normalize_steps(
            steps, prefix, available, execute, ctx)
        normalized.extend(sub_norm)
        compiled.append(({"op": "fragment"}, (sub_comp, params), ipath))
    return normalized, compiled, available


def process(req, execute=False):
    if not isinstance(req, dict):
        raise schema_error("ETL_ERROR: request must be a JSON object", "")
    use_compose = "compose" in req
    pipeline = req.get("pipeline")
    if use_compose:
        if isinstance(pipeline, dict) and "steps" in pipeline:
            raise schema_error(
                "ETL_ERROR: 'compose' and 'pipeline.steps' are mutually exclusive",
                "compose")
        steps = None
    else:
        if "pipeline" not in req:
            raise schema_error("ETL_ERROR: missing required field 'pipeline'",
                               "pipeline")
        if not isinstance(pipeline, dict):
            raise schema_error("ETL_ERROR: 'pipeline' must be an object", "pipeline")
        if "steps" not in pipeline:
            raise schema_error("ETL_ERROR: missing required field 'steps'",
                               "pipeline.steps")
        steps = pipeline["steps"]
        if not isinstance(steps, list):
            raise schema_error("ETL_ERROR: 'steps' must be an array", "pipeline.steps")
    library = validate_library(req)
    if "dataset" not in req:
        raise schema_error("ETL_ERROR: missing required field 'dataset'", "dataset")
    dataset = req["dataset"]
    if not isinstance(dataset, list):
        raise schema_error("ETL_ERROR: 'dataset' must be an array", "dataset")
    for i, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_error("ETL_ERROR: dataset rows must be objects", "dataset[%d]" % i)

    defs = req.get("defs")
    if defs is None:
        defs = {}
    if not isinstance(defs, dict):
        raise schema_error("ETL_ERROR: 'defs' must be an object", "defs")
    for name, d in defs.items():
        dpath = "defs[%s]" % name
        if not isinstance(d, dict):
            raise schema_error("ETL_ERROR: definition must be an object", dpath)
        if "steps" not in d:
            raise schema_error("ETL_ERROR: missing required field 'steps'",
                               dpath + ".steps")
        if not isinstance(d["steps"], list):
            raise schema_error("ETL_ERROR: 'steps' must be an array", dpath + ".steps")

    ctx = new_context(defs)
    graph = {}
    try:
        for name, d in defs.items():
            ctx["calls"] = []
            _n, comp, _a = normalize_steps(
                d["steps"], "defs[%s].steps" % name, None, True, ctx)
            ctx["compiled"][name] = comp
            graph[name] = ctx["calls"]
    except RecursionError:
        raise ETLError("MALFORMED_STEP", "ETL_ERROR: definition too deeply nested",
                       "defs")
    ctx["calls"] = None
    check_recursion(graph)
    ctx["resolved"] = True

    available = None
    if dataset and not execute:
        available = list(dict.fromkeys(k for row in dataset for k in row))

    try:
        if use_compose:
            normalized, compiled, available = normalize_compose(
                req, library, available, execute, ctx)
        else:
            normalized, compiled, available = normalize_steps(
                steps, "pipeline.steps", available, execute, ctx)
    except RecursionError:
        raise ETLError("MALFORMED_STEP", "ETL_ERROR: pipeline too deeply nested",
                       "compose" if use_compose else "pipeline.steps")

    if not execute:
        return {"status": "ok", "normalized": {"steps": normalized}}

    rows = run_steps(list(dataset), compiled)
    return {
        "status": "ok",
        "data": rows,
        "metrics": {"rows_in": len(dataset), "rows_out": len(rows)},
    }


def parse_bool(text):
    t = text.strip().lower()
    if t in ("1", "true", "yes", "on", "y", "t"):
        return True
    if t in ("0", "false", "no", "off", "n", "f", ""):
        return False
    return None


def parse_args(argv):
    execute = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--execute":
            if i + 1 < len(argv) and parse_bool(argv[i + 1]) is not None \
                    and not argv[i + 1].startswith("-"):
                execute = parse_bool(argv[i + 1])
                i += 2
                continue
            execute = True
        elif arg.startswith("--execute="):
            val = parse_bool(arg.split("=", 1)[1])
            execute = True if val is None else val
        i += 1
    return execute


def main():
    execute = parse_args(sys.argv[1:])
    raw = sys.stdin.read()
    try:
        try:
            req = json.loads(raw)
        except (ValueError, RecursionError) as e:
            raise schema_error("ETL_ERROR: invalid JSON input: %s" % e, "")
        result = process(req, execute)
    except ETLError as e:
        out = {
            "status": "error",
            "error_code": e.code,
            "message": e.message,
            "path": e.path,
        }
        sys.stdout.write(json.dumps(out) + "\n")
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
