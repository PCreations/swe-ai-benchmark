#!/usr/bin/env python3
"""ETL pipeline specification parser / normalizer.

Reads a JSON request from STDIN, validates and normalizes the pipeline
steps, and writes a JSON response to STDOUT.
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


def schema_error(msg, path):
    return ETLError("SCHEMA_VALIDATION_FAILED", msg, path)


# --------------------------------------------------------------------------
# Expression validation
# --------------------------------------------------------------------------

KEYWORDS = {"and", "or", "not", "true", "false", "null", "none"}
COMPARE_OPS = {">", ">=", "<", "<=", "==", "!="}
SINGLE_CHAR_OPS = set("+-*/()")


class UnsupportedOp(ValueError):
    def __init__(self, op):
        super().__init__("unsupported operator '%s'" % op)
        self.op = op


OP_CHARS = set("+-*/<>=!&|^%~?:@#$\\`")
BAD_OP_CHARS = set("=&|^%~?:@#$\\`")


def _match_unsupported(expr, i):
    """Return the unsupported operator text starting at i, or None."""
    n = len(expr)
    two = expr[i:i + 2]
    if two in ("**", "//"):
        j = i
        while j < n and expr[j] == expr[i]:
            j += 1
        return expr[i:j]
    three = expr[i:i + 3]
    if three in ("===", "!==", "&&&", "|||", "<=>"):
        return three
    if two in ("&&", "||", "==", "!=", "<=", ">="):
        return None
    if two in ("<>", "=>", "=<"):
        return two
    if expr[i] in BAD_OP_CHARS:
        j = i
        while j < n and expr[j] in OP_CHARS and (j == i or expr[j] in BAD_OP_CHARS):
            j += 1
        return expr[i:j]
    return None


def tokenize(expr):
    tokens = []
    i = 0
    n = len(expr)
    while i < n:
        c = expr[i]
        if c.isspace():
            i += 1
            continue
        if c.isdigit() or (c == "." and i + 1 < n and expr[i + 1].isdigit()):
            j = i
            seen_dot = False
            while j < n and (expr[j].isdigit() or (expr[j] == "." and not seen_dot)):
                if expr[j] == ".":
                    seen_dot = True
                j += 1
            if j < n and expr[j] in "eE":
                k = j + 1
                if k < n and expr[k] in "+-":
                    k += 1
                if k < n and expr[k].isdigit():
                    while k < n and expr[k].isdigit():
                        k += 1
                    j = k
            if j < n and (expr[j].isalpha() or expr[j] == "_" or expr[j] == "."):
                raise ValueError("malformed number at position %d" % i)
            tokens.append(("num", expr[i:j]))
            i = j
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (expr[j].isalnum() or expr[j] == "_"):
                j += 1
            word = expr[i:j]
            if word == "params":
                if j < n and expr[j] == "." and j + 1 < n and \
                        (expr[j + 1].isalpha() or expr[j + 1] == "_"):
                    k = j + 1
                    while k < n and (expr[k].isalnum() or expr[k] == "_"):
                        k += 1
                    tokens.append(("param", expr[j + 1:k]))
                    i = k
                    continue
                raise ValueError("'params' is reserved; use params.<key>")
            if word.lower() in KEYWORDS and word.lower() in ("and", "or", "not"):
                tokens.append(("kw", word.lower()))
            elif word.lower() in ("true", "false", "null", "none"):
                tokens.append(("lit", word))
            else:
                tokens.append(("ident", word))
            i = j
            continue
        if c in "'\"":
            quote = c
            j = i + 1
            closed = False
            while j < n:
                if expr[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                if expr[j] == quote:
                    closed = True
                    break
                j += 1
            if not closed:
                raise ValueError("unterminated string literal at position %d" % i)
            tokens.append(("str", expr[i:j + 1]))
            i = j + 1
            continue
        bad = _match_unsupported(expr, i)
        if bad:
            raise UnsupportedOp(bad)
        two = expr[i:i + 2]
        if two in ("&&", "||"):
            tokens.append(("kw", "and" if two == "&&" else "or"))
            i += 2
            continue
        if two in (">=", "<=", "==", "!="):
            tokens.append(("cmp", two))
            i += 2
            continue
        if c in "<>":
            tokens.append(("cmp", c))
            i += 1
            continue
        if c == "!":
            tokens.append(("kw", "not"))
            i += 1
            continue
        if c in SINGLE_CHAR_OPS:
            tokens.append(("op", c))
            i += 1
            continue
        raise ValueError("unexpected character '%s' at position %d" % (c, i))
    return tokens


class ExprParser:
    """Recursive-descent parser used purely for syntax validation.

    Grammar:
        or_expr   := and_expr ('or' and_expr)*
        and_expr  := not_expr ('and' not_expr)*
        not_expr  := 'not' not_expr | cmp_expr
        cmp_expr  := add_expr (CMP add_expr)*
        add_expr  := mul_expr (('+'|'-') mul_expr)*
        mul_expr  := unary (('*'|'/') unary)*
        unary     := '-' unary | '+' unary | primary
        primary   := NUM | STR | LIT | IDENT | '(' or_expr ')'
    """

    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0

    def peek(self):
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def advance(self):
        tok = self.peek()
        self.pos += 1
        return tok

    def parse(self):
        if not self.tokens:
            raise ValueError("empty expression")
        self.or_expr()
        if self.peek() is not None:
            raise ValueError("unexpected token '%s'" % self.peek()[1])

    def or_expr(self):
        self.and_expr()
        while self.peek() == ("kw", "or"):
            self.advance()
            self.and_expr()

    def and_expr(self):
        self.not_expr()
        while self.peek() == ("kw", "and"):
            self.advance()
            self.not_expr()

    def not_expr(self):
        if self.peek() == ("kw", "not"):
            self.advance()
            self.not_expr()
        else:
            self.cmp_expr()

    def cmp_expr(self):
        self.add_expr()
        while self.peek() is not None and self.peek()[0] == "cmp":
            self.advance()
            self.add_expr()

    def add_expr(self):
        self.mul_expr()
        while self.peek() in (("op", "+"), ("op", "-")):
            self.advance()
            self.mul_expr()

    def mul_expr(self):
        self.unary()
        while self.peek() in (("op", "*"), ("op", "/")):
            self.advance()
            self.unary()

    def unary(self):
        if self.peek() in (("op", "-"), ("op", "+")):
            self.advance()
            self.unary()
        else:
            self.primary()

    def primary(self):
        tok = self.peek()
        if tok is None:
            raise ValueError("unexpected end of expression")
        kind, val = tok
        if kind in ("num", "str", "lit", "ident", "param"):
            self.advance()
            return
        if tok == ("op", "("):
            self.advance()
            self.or_expr()
            if self.peek() != ("op", ")"):
                raise ValueError("missing closing parenthesis")
            self.advance()
            return
        raise ValueError("unexpected token '%s'" % val)


def validate_expr(expr, path):
    compile_expr(expr, path)


# --------------------------------------------------------------------------
# Step normalization
# --------------------------------------------------------------------------

def require_trimmed_string(step, key, path):
    fpath = "%s.%s" % (path, key)
    if key not in step:
        raise schema_error("missing required field '%s'" % key, fpath)
    val = step[key]
    if not isinstance(val, str):
        raise schema_error("field '%s' must be a string" % key, fpath)
    val = val.strip()
    if not val:
        raise schema_error("field '%s' must not be empty" % key, fpath)
    return val


def norm_select(step, path):
    fpath = path + ".columns"
    if "columns" not in step:
        raise schema_error("missing required field 'columns'", fpath)
    cols = step["columns"]
    if not isinstance(cols, list):
        raise schema_error("field 'columns' must be an array of strings", fpath)
    for c in cols:
        if not isinstance(c, str):
            raise schema_error("field 'columns' must be an array of strings", fpath)
        if not c.strip():
            raise schema_error("column names must not be empty", fpath)
    return {"columns": list(cols)}


def norm_filter(step, path):
    where = require_trimmed_string(step, "where", path)
    validate_expr(where, path + ".where")
    return {"where": where}


def norm_map(step, path):
    as_ = require_trimmed_string(step, "as", path)
    expr = require_trimmed_string(step, "expr", path)
    validate_expr(expr, path + ".expr")
    return {"as": as_, "expr": expr}


def norm_rename(step, path):
    has_mapping = "mapping" in step
    has_from_to = "from" in step or "to" in step
    if has_mapping and has_from_to:
        raise schema_error("rename accepts either 'from'/'to' or 'mapping', not both",
                           path + ".mapping")
    if has_mapping:
        mpath = path + ".mapping"
        mapping = step["mapping"]
        if not isinstance(mapping, dict):
            raise schema_error("field 'mapping' must be an object", mpath)
        if not mapping:
            raise schema_error("field 'mapping' must not be empty", mpath)
        for k, v in mapping.items():
            if not isinstance(v, str):
                raise schema_error("mapping values must be strings", "%s.%s" % (mpath, k))
            if not k.strip():
                raise schema_error("mapping keys must not be empty", mpath)
            if not v.strip():
                raise schema_error("mapping values must not be empty", "%s.%s" % (mpath, k))
        return {"mapping": dict(mapping)}
    if not has_from_to:
        raise schema_error("rename requires 'from' and 'to' or 'mapping'", path + ".mapping")
    src = require_trimmed_string(step, "from", path)
    dst = require_trimmed_string(step, "to", path)
    return {"mapping": {src: dst}}


def norm_limit(step, path):
    fpath = path + ".n"
    if "n" not in step:
        raise schema_error("missing required field 'n'", fpath)
    n = step["n"]
    if isinstance(n, bool) or not isinstance(n, int):
        raise schema_error("field 'n' must be an integer", fpath)
    if n < 0:
        raise schema_error("field 'n' must be >= 0", fpath)
    return {"n": n}


OPS = {
    "select": norm_select,
    "filter": norm_filter,
    "map": norm_map,
    "rename": norm_rename,
    "limit": norm_limit,
}


def malformed(msg, path):
    return ETLError("MALFORMED_STEP", msg, path)


def normalize_steps(steps, base):
    if not isinstance(steps, list):
        raise schema_error("field 'steps' must be an array", base)
    return [normalize_step(s, "%s[%d]" % (base, i)) for i, s in enumerate(steps)]


def norm_branch(step, path):
    bpath = path + ".branches"
    if "branches" not in step:
        raise schema_error("missing required field 'branches'", bpath)
    branches = step["branches"]
    if not isinstance(branches, list):
        raise schema_error("field 'branches' must be an array", bpath)
    if not branches:
        raise malformed("field 'branches' must not be empty", bpath)
    prepared = []
    for j, br in enumerate(branches):
        jpath = "%s[%d]" % (bpath, j)
        if not isinstance(br, dict):
            raise schema_error("branch must be an object", jpath)
        if "id" in br and br["id"] is not None and not isinstance(br["id"], str):
            raise schema_error("field 'id' must be a string", jpath + ".id")
        when = require_trimmed_string(br, "when", jpath)
        is_otherwise = when.lower() == "otherwise"
        if "steps" not in br:
            raise schema_error("missing required field 'steps'", jpath + ".steps")
        if not isinstance(br["steps"], list):
            raise schema_error("field 'steps' must be an array", jpath + ".steps")
        prepared.append((br, when, is_otherwise, jpath))
    otherwise_idx = [j for j, p in enumerate(prepared) if p[2]]
    if len(otherwise_idx) > 1:
        raise malformed("at most one 'otherwise' branch is allowed", bpath)
    if otherwise_idx and otherwise_idx[0] != len(prepared) - 1:
        raise malformed("'otherwise' branch must be last", bpath)
    out_branches = []
    for br, when, is_otherwise, jpath in prepared:
        if is_otherwise:
            when = "otherwise"
        else:
            validate_expr(when, jpath + ".when")
        nb = {}
        if isinstance(br.get("id"), str):
            nb["id"] = br["id"]
        nb["when"] = when
        nb["steps"] = normalize_steps(br["steps"], jpath + ".steps")
        out_branches.append(nb)
    mpath = path + ".merge"
    merge = step.get("merge")
    if merge is not None:
        if not isinstance(merge, dict):
            raise schema_error("field 'merge' must be an object", mpath)
        if "strategy" in merge and merge["strategy"] is not None:
            st = merge["strategy"]
            if not isinstance(st, str):
                raise schema_error("field 'strategy' must be a string", mpath + ".strategy")
            if st.strip().lower() != "concat":
                raise schema_error("unsupported merge strategy '%s'" % st, mpath + ".strategy")
    return {"branches": out_branches, "merge": {"strategy": "concat"}}


OPS["branch"] = norm_branch

NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _is_scalar(v):
    return v is None or isinstance(v, (bool, int, float, str))


def norm_call(step, path):
    npath = path + ".name"
    if "name" not in step:
        raise schema_error("missing required field 'name'", npath)
    name = step["name"]
    if not isinstance(name, str):
        raise schema_error("field 'name' must be a string", npath)
    if not NAME_RE.match(name):
        raise schema_error("field 'name' must match ^[A-Za-z_][A-Za-z0-9_]*$", npath)
    ppath = path + ".params"
    params = step.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise schema_error("field 'params' must be an object", ppath)
    out = {}
    for k, v in params.items():
        kpath = "%s.%s" % (ppath, k)
        if isinstance(v, list):
            for item in v:
                if not _is_scalar(item):
                    raise schema_error("param array values must be scalars", kpath)
        elif not _is_scalar(v):
            raise schema_error("param values must be scalars or arrays", kpath)
        out[k] = v
    return {"name": name, "params": out}


OPS["call"] = norm_call


def normalize_defs(defs):
    if not isinstance(defs, dict):
        raise schema_error("field 'defs' must be an object", "defs")
    out = {}
    for name, d in defs.items():
        dpath = "defs[%s]" % name
        if not NAME_RE.match(name):
            raise schema_error("invalid definition name '%s'" % name, dpath)
        if not isinstance(d, dict):
            raise schema_error("definition must be an object", dpath)
        if "steps" not in d:
            raise schema_error("missing required field 'steps'", dpath + ".steps")
        out[name] = normalize_steps(d["steps"], dpath + ".steps")
    return out


def _iter_calls(steps, base):
    """Yield (call_step, path) for every call step, including inside branches."""
    for i, step in enumerate(steps):
        path = "%s[%d]" % (base, i)
        if step["op"] == "call":
            yield step, path
        elif step["op"] == "branch":
            for j, br in enumerate(step["branches"]):
                for item in _iter_calls(br["steps"], "%s.branches[%d].steps" % (path, j)):
                    yield item


def resolve_calls(steps, defs):
    """Check that all calls reference known defs and that there is no recursion."""
    done = set()

    def visit(steps, base, stack):
        for step, path in _iter_calls(steps, base):
            name = step["name"]
            if name not in defs:
                raise ETLError("UNKNOWN_DEF", "unknown definition '%s'" % name,
                               path + ".name")
            if name in stack:
                raise ETLError("RECURSION_FORBIDDEN",
                               "recursive call to '%s'" % name, path + ".name")
            if name in done:
                continue
            stack.append(name)
            visit(defs[name], "defs[%s].steps" % name, stack)
            stack.pop()
            done.add(name)

    visit(steps, "pipeline.steps", [])
    for name in defs:
        if name not in done:
            visit(defs[name], "defs[%s].steps" % name, [name])
            done.add(name)


def normalize_step(step, path):
    if not isinstance(step, dict):
        raise schema_error("step must be an object", path)
    if "op" not in step:
        raise schema_error("missing required field 'op'", path + ".op")
    op = step["op"]
    if not isinstance(op, str):
        raise schema_error("field 'op' must be a string", path + ".op")
    op = op.strip().lower()
    if not op:
        raise schema_error("field 'op' must not be empty", path + ".op")
    if op not in OPS:
        raise ETLError("UNKNOWN_OP", "unsupported op '%s'" % op, path + ".op")
    fields = OPS[op](step, path)
    out = {"op": op}
    for k in sorted(fields):
        out[k] = fields[k]
    return out


def check_columns(steps, dataset, defs=None):
    """Track available columns through the pipeline (only when data exists)."""
    if not dataset:
        return
    cols = set()
    for row in dataset:
        cols.update(row.keys())
    _check_cols(steps, cols, "pipeline.steps", defs or {})


def _check_cols(steps, cols, base, defs=None):
    for i, step in enumerate(steps):
        path = "%s[%d]" % (base, i)
        op = step["op"]
        if op == "select":
            for j, c in enumerate(step["columns"]):
                if c not in cols:
                    raise ETLError("MISSING_COLUMN", "column '%s' not found" % c,
                                   "%s.columns[%d]" % (path, j))
            cols = set(step["columns"])
        elif op == "map":
            cols = cols | {step["as"]}
        elif op == "rename":
            mapping = step["mapping"]
            for src in mapping:
                if src not in cols:
                    raise ETLError("MISSING_COLUMN", "column '%s' not found" % src,
                                   path + ".mapping." + src)
            new_cols = set(c for c in cols if c not in mapping)
            new_cols.update(mapping.values())
            cols = new_cols
        elif op == "branch":
            union = set()
            for j, br in enumerate(step["branches"]):
                union |= _check_cols(br["steps"], set(cols),
                                     "%s.branches[%d].steps" % (path, j), defs)
            cols = union
        elif op == "call" and defs and step["name"] in defs:
            cols = _check_cols(defs[step["name"]], set(cols),
                               "defs[%s].steps" % step["name"], defs)
    return cols


# --------------------------------------------------------------------------
# Expression compilation / evaluation
# --------------------------------------------------------------------------

class EvalError(Exception):
    pass


def _parse_literal(kind, val):
    if kind == "num":
        if any(ch in val for ch in ".eE"):
            return float(val)
        return int(val)
    if kind == "str":
        if val[0] == '"':
            try:
                return json.loads(val)
            except ValueError:
                return val[1:-1]
        body = val[1:-1]
        out = []
        k = 0
        while k < len(body):
            if body[k] == "\\" and k + 1 < len(body):
                nxt = body[k + 1]
                out.append({"n": "\n", "t": "\t", "r": "\r"}.get(nxt, nxt))
                k += 2
            else:
                out.append(body[k])
                k += 1
        return "".join(out)
    low = val.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    return None


class ExprCompiler(ExprParser):
    """Builds an AST of nested tuples using the same grammar as ExprParser."""

    def compile(self):
        if not self.tokens:
            raise ValueError("empty expression")
        node = self.or_expr()
        if self.peek() is not None:
            raise ValueError("unexpected token '%s'" % self.peek()[1])
        return node

    def or_expr(self):
        node = self.and_expr()
        while self.peek() == ("kw", "or"):
            self.advance()
            node = ("or", node, self.and_expr())
        return node

    def and_expr(self):
        node = self.not_expr()
        while self.peek() == ("kw", "and"):
            self.advance()
            node = ("and", node, self.not_expr())
        return node

    def not_expr(self):
        if self.peek() == ("kw", "not"):
            self.advance()
            return ("not", self.not_expr())
        return self.cmp_expr()

    def cmp_expr(self):
        node = self.add_expr()
        while self.peek() is not None and self.peek()[0] == "cmp":
            op = self.advance()[1]
            node = ("cmp", op, node, self.add_expr())
        return node

    def add_expr(self):
        node = self.mul_expr()
        while self.peek() in (("op", "+"), ("op", "-")):
            op = self.advance()[1]
            node = ("arith", op, node, self.mul_expr())
        return node

    def mul_expr(self):
        node = self.unary()
        while self.peek() in (("op", "*"), ("op", "/")):
            op = self.advance()[1]
            node = ("arith", op, node, self.unary())
        return node

    def unary(self):
        if self.peek() in (("op", "-"), ("op", "+")):
            op = self.advance()[1]
            return ("neg" if op == "-" else "pos", self.unary())
        if self.peek() == ("kw", "not"):
            self.advance()
            return ("not", self.unary())
        return self.primary()

    def primary(self):
        tok = self.peek()
        if tok is None:
            raise ValueError("unexpected end of expression")
        kind, val = tok
        if kind == "ident":
            self.advance()
            return ("ident", val)
        if kind == "param":
            self.advance()
            return ("param", val)
        if kind in ("num", "str", "lit"):
            self.advance()
            return ("lit", _parse_literal(kind, val))
        if tok == ("op", "("):
            self.advance()
            node = self.or_expr()
            if self.peek() != ("op", ")"):
                raise ValueError("missing closing parenthesis")
            self.advance()
            return node
        raise ValueError("unexpected token '%s'" % val)


def compile_expr(expr, path):
    try:
        return ExprCompiler(tokenize(expr)).compile()
    except UnsupportedOp as e:
        raise ETLError("BAD_EXPR", str(e), path)
    except ValueError as e:
        raise ETLError("BAD_EXPR", "invalid expression: %s" % e, path)


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _truthy(v):
    if v is None:
        return False
    return bool(v)


def _type_tag(v):
    if _is_num(v):
        return "number"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    if isinstance(v, dict):
        return "object"
    return "null"


def _type_name(v):
    return _type_tag(v)


def _clean_num(v):
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return None
        if v.is_integer() and abs(v) < 2 ** 53:
            return int(v)
    return v


def _arith(op, a, b):
    if a is None or b is None:
        return None
    if op == "+" and isinstance(a, str) and isinstance(b, str):
        return a + b
    if not (_is_num(a) and _is_num(b)):
        raise EvalError("cannot apply '%s' to %s and %s"
                        % (op, _type_name(a), _type_name(b)))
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
                return a // b
            r = a / b
    except OverflowError:
        return None
    return _clean_num(r)


def _compare(op, a, b):
    if a is None or b is None:
        return False
    ta, tb = _type_tag(a), _type_tag(b)
    if ta != tb:
        return False
    if op == "==":
        return a == b
    if op == "!=":
        return a != b
    if ta not in ("number", "string", "bool"):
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
    if kind == "param":
        return (params or {}).get(node[1])
    if kind == "ident":
        return row.get(node[1])
    if kind == "and":
        return _truthy(evaluate(node[1], row, params)) and _truthy(evaluate(node[2], row, params))
    if kind == "or":
        return _truthy(evaluate(node[1], row, params)) or _truthy(evaluate(node[2], row, params))
    if kind == "not":
        return not _truthy(evaluate(node[1], row, params))
    if kind == "cmp":
        return _compare(node[1], evaluate(node[2], row, params), evaluate(node[3], row, params))
    if kind == "arith":
        return _arith(node[1], evaluate(node[2], row, params), evaluate(node[3], row, params))
    if kind in ("neg", "pos"):
        v = evaluate(node[1], row, params)
        if v is None:
            return None
        if not _is_num(v):
            raise EvalError("cannot apply unary '%s' to %s"
                            % ("-" if kind == "neg" else "+", _type_name(v)))
        return -v if kind == "neg" else v
    raise EvalError("unknown expression node")


# --------------------------------------------------------------------------
# Execution
# --------------------------------------------------------------------------

def _rename_key(row, src, dst):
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


def execute(steps, dataset, base="pipeline.steps", defs=None, params=None):
    defs = defs or {}
    params = params or {}
    rows = [dict(r) for r in dataset]
    for i, step in enumerate(steps):
        path = "%s[%d]" % (base, i)
        op = step["op"]
        if op == "select":
            cols = step["columns"]
            new_rows = []
            for row in rows:
                out = {}
                for j, c in enumerate(cols):
                    if c not in row:
                        raise ETLError("MISSING_COLUMN",
                                       "column '%s' not found in row" % c,
                                       "%s.columns[%d]" % (path, j))
                    out[c] = row[c]
                new_rows.append(out)
            rows = new_rows
        elif op == "filter":
            epath = path + ".where"
            node = compile_expr(step["where"], epath)
            new_rows = []
            for row in rows:
                try:
                    keep = _truthy(evaluate(node, row, params))
                except EvalError as e:
                    raise ETLError("EXECUTION_FAILED", str(e), epath)
                if keep:
                    new_rows.append(row)
            rows = new_rows
        elif op == "map":
            epath = path + ".expr"
            node = compile_expr(step["expr"], epath)
            target = step["as"]
            for row in rows:
                try:
                    row[target] = evaluate(node, row, params)
                except EvalError as e:
                    raise ETLError("EXECUTION_FAILED", str(e), epath)
        elif op == "rename":
            mapping = step["mapping"]
            new_rows = []
            for row in rows:
                for src, dst in mapping.items():
                    if src not in row:
                        raise ETLError("MISSING_COLUMN",
                                       "column '%s' not found in row" % src,
                                       "%s.mapping.%s" % (path, src))
                    if src != dst:
                        row = _rename_key(row, src, dst)
                new_rows.append(row)
            rows = new_rows
        elif op == "limit":
            rows = rows[:step["n"]]
        elif op == "branch":
            branches = step["branches"]
            compiled = []
            for j, br in enumerate(branches):
                if br["when"] == "otherwise":
                    compiled.append(None)
                else:
                    compiled.append(compile_expr(
                        br["when"], "%s.branches[%d].when" % (path, j)))
            buckets = [[] for _ in branches]
            for row in rows:
                for j, node in enumerate(compiled):
                    if node is None:
                        hit = True
                    else:
                        try:
                            hit = _truthy(evaluate(node, row, params))
                        except EvalError as e:
                            raise ETLError("EXECUTION_FAILED", str(e),
                                           "%s.branches[%d].when" % (path, j))
                    if hit:
                        buckets[j].append(row)
                        break
            new_rows = []
            for j, br in enumerate(branches):
                if buckets[j]:
                    new_rows.extend(execute(br["steps"], buckets[j],
                                            "%s.branches[%d].steps" % (path, j),
                                            defs, params))
            rows = new_rows
        elif op == "call":
            name = step["name"]
            if name not in defs:
                raise ETLError("UNKNOWN_DEF", "unknown definition '%s'" % name,
                               path + ".name")
            rows = execute(defs[name], rows, "defs[%s].steps" % name,
                           defs, step["params"])
        else:
            raise ETLError("EXECUTION_FAILED", "unsupported op '%s'" % op, path)
    return rows


def process(raw, do_execute=False):
    try:
        req = json.loads(raw)
    except ValueError as e:
        raise schema_error("invalid JSON input: %s" % e, "")
    if not isinstance(req, dict):
        raise schema_error("request must be a JSON object", "")
    has_compose = req.get("compose") is not None
    if has_compose:
        pipeline = req.get("pipeline")
        if isinstance(pipeline, dict) and "steps" in pipeline:
            raise schema_error("'compose' and 'pipeline.steps' are mutually exclusive",
                               "compose")
        if pipeline is not None and not isinstance(pipeline, dict):
            raise schema_error("field 'pipeline' must be an object", "pipeline")
        steps = None
    else:
        if "pipeline" not in req:
            raise schema_error("missing required field 'pipeline'", "pipeline")
        pipeline = req["pipeline"]
        if not isinstance(pipeline, dict):
            raise schema_error("field 'pipeline' must be an object", "pipeline")
        if "steps" not in pipeline:
            raise schema_error("missing required field 'steps'", "pipeline.steps")
        steps = pipeline["steps"]
        if not isinstance(steps, list):
            raise schema_error("field 'steps' must be an array", "pipeline.steps")
    if "dataset" not in req:
        raise schema_error("missing required field 'dataset'", "dataset")
    dataset = req["dataset"]
    if not isinstance(dataset, list):
        raise schema_error("field 'dataset' must be an array", "dataset")
    for i, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_error("dataset rows must be objects", "dataset[%d]" % i)

    defs = normalize_defs(req["defs"]) if req.get("defs") is not None else {}
    library = normalize_library(req.get("library"))
    if has_compose:
        segments = resolve_compose(req["compose"], library)
        for seg_steps, _params, seg_base in segments:
            check_segment_calls(seg_steps, seg_base, defs)
        resolve_calls([], defs)
        normalized = [st for seg in segments for st in seg[0]]
        if do_execute:
            try:
                data = [dict(r) for r in dataset]
                for seg_steps, seg_params, seg_base in segments:
                    data = execute(seg_steps, data, seg_base, defs, seg_params)
            except ETLError:
                raise
            except Exception as e:  # defensive: never crash
                raise ETLError("EXECUTION_FAILED", "execution failed: %s" % e, "compose")
            return {"status": "ok", "data": data,
                    "metrics": {"rows_in": len(dataset), "rows_out": len(data)}}
        check_columns(normalized, dataset, defs)
        return {"status": "ok", "normalized": {"steps": normalized}}
    normalized = normalize_steps(steps, "pipeline.steps")
    resolve_calls(normalized, defs)
    if do_execute:
        try:
            data = execute(normalized, dataset, defs=defs)
        except ETLError:
            raise
        except Exception as e:  # defensive: never crash
            raise ETLError("EXECUTION_FAILED", "execution failed: %s" % e, "pipeline.steps")
        return {"status": "ok", "data": data,
                "metrics": {"rows_in": len(dataset), "rows_out": len(data)}}
    check_columns(normalized, dataset, defs)
    return {"status": "ok", "normalized": {"steps": normalized}}


def normalize_library(lib):
    """Validate and normalize the top-level library: {ns: {defs: {Name: {steps}}}}."""
    if lib is None:
        return {}
    if not isinstance(lib, dict):
        raise schema_error("field 'library' must be an object", "library")
    out = {}
    for ns, body in lib.items():
        npath = "library.%s" % ns
        if not ns or ":" in ns:
            raise schema_error("invalid namespace name '%s'" % ns, npath)
        if not isinstance(body, dict):
            raise schema_error("namespace must be an object", npath)
        dpath = npath + ".defs"
        if "defs" not in body:
            raise schema_error("missing required field 'defs'", dpath)
        defs = body["defs"]
        if not isinstance(defs, dict):
            raise schema_error("field 'defs' must be an object", dpath)
        nsdefs = {}
        for name, d in defs.items():
            ipath = "%s.%s" % (dpath, name)
            if not name or ":" in name:
                raise schema_error("invalid definition name '%s'" % name, ipath)
            if not isinstance(d, dict):
                raise schema_error("definition must be an object", ipath)
            if "steps" not in d:
                raise schema_error("missing required field 'steps'", ipath + ".steps")
            nsdefs[name] = normalize_steps(d["steps"], ipath + ".steps")
        out[ns] = nsdefs
    return out


def resolve_compose(compose, library):
    """Return list of (normalized_steps, params, base_path) segments."""
    if not isinstance(compose, list):
        raise schema_error("field 'compose' must be an array", "compose")
    segments = []
    for i, item in enumerate(compose):
        ipath = "compose[%d]" % i
        if not isinstance(item, dict):
            raise schema_error("compose entry must be an object", ipath)
        has_ref = "ref" in item
        has_steps = "steps" in item
        if has_ref and has_steps:
            raise schema_error("compose entry must have either 'ref' or 'steps', not both",
                               ipath)
        if not has_ref and not has_steps:
            raise schema_error("compose entry requires 'ref' or 'steps'", ipath + ".ref")
        if has_steps:
            base = ipath + ".steps"
            segments.append((normalize_steps(item["steps"], base), {}, base))
            continue
        rpath = ipath + ".ref"
        ref = item["ref"]
        if not isinstance(ref, str):
            raise schema_error("field 'ref' must be a string", rpath)
        parts = ref.split(":")
        if len(parts) != 2 or not parts[0] or not parts[1]:
            raise schema_error("field 'ref' must have the form 'ns:name'", rpath)
        ns, name = parts
        params = item["params"] if "params" in item else {}
        if not isinstance(params, dict):
            raise schema_error("field 'params' must be an object", ipath + ".params")
        if ns not in library:
            raise ETLError("UNKNOWN_NAMESPACE", "unknown namespace '%s'" % ns, rpath)
        if name not in library[ns]:
            raise ETLError("UNKNOWN_LIB_REF",
                           "unknown definition '%s' in namespace '%s'" % (name, ns), rpath)
        segments.append((library[ns][name], dict(params),
                         "library.%s.defs.%s.steps" % (ns, name)))
    return segments


def check_segment_calls(steps, base, defs):
    for step, path in _iter_calls(steps, base):
        if step["name"] not in defs:
            raise ETLError("UNKNOWN_DEF", "unknown definition '%s'" % step["name"],
                           path + ".name")


def parse_bool(val):
    v = val.strip().lower()
    if v in ("1", "true", "yes", "y", "on"):
        return True
    if v in ("0", "false", "no", "n", "off", ""):
        return False
    raise ValueError(val)


def parse_args(argv):
    do_execute = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--execute":
            if i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                try:
                    do_execute = parse_bool(argv[i + 1])
                    i += 2
                    continue
                except ValueError:
                    pass
            do_execute = True
        elif arg.startswith("--execute="):
            try:
                do_execute = parse_bool(arg.split("=", 1)[1])
            except ValueError:
                do_execute = True
        elif arg == "--no-execute":
            do_execute = False
        i += 1
    return do_execute


def main():
    do_execute = parse_args(sys.argv[1:])
    raw = sys.stdin.read()
    try:
        result = process(raw, do_execute)
    except ETLError as e:
        out = {
            "status": "error",
            "error_code": e.code,
            "message": "ETL_ERROR: " + e.message,
            "path": e.path,
        }
        sys.stdout.write(json.dumps(out) + "\n")
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
