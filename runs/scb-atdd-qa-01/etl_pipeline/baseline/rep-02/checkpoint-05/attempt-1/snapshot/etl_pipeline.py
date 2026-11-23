#!/usr/bin/env python3
"""ETL pipeline specification parser / normalizer.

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
# Expression validation
# ---------------------------------------------------------------------------

_TWO_CHAR_OPS = (">=", "<=", "==", "!=", "&&", "||")
_ONE_CHAR_OPS = ("+", "-", "*", "/", ">", "<", "(", ")", "!")
# Characters that may combine into (possibly unsupported) operator runs.
_OP_RUN_CHARS = "*/=<>!&|^%~"
_KEYWORDS = ("and", "or", "not")
_LITERALS = ("true", "false", "null")


class ExprError(Exception):
    pass


class UnsupportedOperator(ExprError):
    pass


def _split_op_run(run, pos):
    """Split a run of operator characters into known operators.

    A run is valid if it is a single known operator optionally followed by
    any number of unary '!' operators (e.g. '&&!', '==!', '!!').
    """
    body = run.rstrip("!")
    bangs = len(run) - len(body)
    if body and body not in _TWO_CHAR_OPS and body not in _ONE_CHAR_OPS:
        # e.g. 'a !== b' -> body '!==' ; or '**', '^^', '='
        raise UnsupportedOperator("unsupported operator '%s'" % run)
    if body == "" and bangs == 0:
        raise UnsupportedOperator("unsupported operator '%s'" % run)
    ops = [body] if body else []
    ops.extend(["!"] * bangs)
    return ops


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
            if j < n and (expr[j] in "eE"):
                k = j + 1
                if k < n and expr[k] in "+-":
                    k += 1
                if k < n and expr[k].isdigit():
                    while k < n and expr[k].isdigit():
                        k += 1
                    j = k
            if j < n and (expr[j].isalpha() or expr[j] == "_" or expr[j] == "."):
                raise ExprError("malformed number at position %d" % i)
            tokens.append(("num", expr[i:j]))
            i = j
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (expr[j].isalnum() or expr[j] == "_"):
                j += 1
            word = expr[i:j]
            low = word.lower()
            if word == "params":
                k = j
                while k < n and expr[k].isspace():
                    k += 1
                if k < n and expr[k] == ".":
                    k += 1
                    while k < n and expr[k].isspace():
                        k += 1
                    m = k
                    if m < n and (expr[m].isalpha() or expr[m] == "_"):
                        while m < n and (expr[m].isalnum() or expr[m] == "_"):
                            m += 1
                        tokens.append(("param", expr[k:m]))
                        i = m
                        continue
                    raise ExprError("expected parameter name after 'params.'")
                raise ExprError("'params' is reserved; use params.<key>")
            if low in _KEYWORDS:
                tokens.append((low, word))
            elif low in _LITERALS:
                tokens.append(("lit", low))
            else:
                tokens.append(("ident", word))
            i = j
            continue
        if c in ("'", '"'):
            j = i + 1
            while j < n and expr[j] != c:
                if expr[j] == "\\":
                    j += 1
                j += 1
            if j >= n:
                raise ExprError("unterminated string literal at position %d" % i)
            tokens.append(("str", expr[i:j + 1]))
            i = j + 1
            continue
        if c in _OP_RUN_CHARS:
            j = i
            while j < n and expr[j] in _OP_RUN_CHARS:
                j += 1
            for op in _split_op_run(expr[i:j], i):
                tokens.append(("op", op))
            i = j
            continue
        if c in _ONE_CHAR_OPS:
            tokens.append(("op", c))
            i += 1
            continue
        raise ExprError("unexpected character %r at position %d" % (c, i))
    return tokens


def _decode_string(tok):
    quote = tok[0]
    body = tok[1:-1]
    if quote == '"':
        try:
            return json.loads(tok)
        except ValueError:
            pass
    out = []
    i = 0
    escapes = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"',
               "/": "/", "b": "\b", "f": "\f"}
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            out.append(escapes.get(nxt, nxt))
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _parse_number(text):
    if any(ch in text for ch in ".eE"):
        return float(text)
    return int(text)


class Parser:
    """Recursive-descent parser producing a small AST.

    or_expr   := and_expr (('||'|'or') and_expr)*
    and_expr  := not_expr (('&&'|'and') not_expr)*
    not_expr  := 'not' not_expr | cmp_expr
    cmp_expr  := add_expr (CMP add_expr)*
    add_expr  := mul_expr (('+'|'-') mul_expr)*
    mul_expr  := unary (('*'|'/') unary)*
    unary     := ('-'|'+'|'!') unary | primary
    primary   := NUMBER | STRING | IDENT | LITERAL | '(' or_expr ')'

    AST nodes are tuples:
      ('lit', value) | ('ident', name) | ('un', op, x) | ('bin', op, l, r)
      | ('and', l, r) | ('or', l, r)
    """

    CMP = (">", ">=", "<", "<=", "==", "!=")

    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0

    def peek(self):
        if self.pos < len(self.tokens):
            return self.tokens[self.pos]
        return None

    def is_op(self, *vals):
        t = self.peek()
        return t is not None and t[0] == "op" and t[1] in vals

    def is_kw(self, kw):
        t = self.peek()
        return t is not None and t[0] == kw

    def parse(self):
        if not self.tokens:
            raise ExprError("empty expression")
        node = self.or_expr()
        if self.pos != len(self.tokens):
            raise ExprError("unexpected token %r" % self.tokens[self.pos][1])
        return node

    def or_expr(self):
        node = self.and_expr()
        while self.is_kw("or") or self.is_op("||"):
            self.pos += 1
            node = ("or", node, self.and_expr())
        return node

    def and_expr(self):
        node = self.not_expr()
        while self.is_kw("and") or self.is_op("&&"):
            self.pos += 1
            node = ("and", node, self.not_expr())
        return node

    def not_expr(self):
        if self.is_kw("not"):
            self.pos += 1
            return ("un", "!", self.not_expr())
        return self.cmp_expr()

    def cmp_expr(self):
        node = self.add_expr()
        while self.is_op(*self.CMP):
            op = self.tokens[self.pos][1]
            self.pos += 1
            node = ("bin", op, node, self.add_expr())
        return node

    def add_expr(self):
        node = self.mul_expr()
        while self.is_op("+", "-"):
            op = self.tokens[self.pos][1]
            self.pos += 1
            node = ("bin", op, node, self.mul_expr())
        return node

    def mul_expr(self):
        node = self.unary()
        while self.is_op("*", "/"):
            op = self.tokens[self.pos][1]
            self.pos += 1
            node = ("bin", op, node, self.unary())
        return node

    def unary(self):
        if self.is_op("-", "+", "!"):
            op = self.tokens[self.pos][1]
            self.pos += 1
            return ("un", op, self.unary())
        return self.primary()

    def primary(self):
        t = self.peek()
        if t is None:
            raise ExprError("unexpected end of expression")
        kind, val = t
        if kind == "num":
            self.pos += 1
            return ("lit", _parse_number(val))
        if kind == "str":
            self.pos += 1
            return ("lit", _decode_string(val))
        if kind == "lit":
            self.pos += 1
            return ("lit", {"true": True, "false": False, "null": None}[val])
        if kind == "ident":
            self.pos += 1
            return ("ident", val)
        if kind == "param":
            self.pos += 1
            return ("param", val)
        if kind == "op" and val == "(":
            self.pos += 1
            node = self.or_expr()
            if not self.is_op(")"):
                raise ExprError("missing closing parenthesis")
            self.pos += 1
            return node
        raise ExprError("unexpected token %r" % val)


def parse_expr(expr, path):
    try:
        return Parser(tokenize(expr)).parse()
    except UnsupportedOperator as e:
        raise ETLError("BAD_EXPR", str(e), path)
    except ExprError as e:
        raise ETLError("BAD_EXPR", "invalid expression: %s" % e, path)


def validate_expr(expr, path):
    parse_expr(expr, path)


# ---------------------------------------------------------------------------
# Expression evaluation
# ---------------------------------------------------------------------------

class EvalError(Exception):
    pass


def _is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _type_tag(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "bool"
    if _is_num(v):
        return "num"
    if isinstance(v, str):
        return "str"
    if isinstance(v, list):
        return "array"
    return "object"


def truthy(v):
    if v is None or v is False:
        return False
    if _is_num(v):
        return v != 0
    if isinstance(v, str):
        return v != ""
    return True


def _norm_num(v):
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
                        % (op, _type_tag(a), _type_tag(b)))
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
    return _norm_num(r)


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
    if ta not in ("num", "str"):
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
    if kind == "and":
        if not truthy(evaluate(node[1], row, params)):
            return False
        return truthy(evaluate(node[2], row, params))
    if kind == "or":
        if truthy(evaluate(node[1], row, params)):
            return True
        return truthy(evaluate(node[2], row, params))
    if kind == "un":
        op, v = node[1], evaluate(node[2], row, params)
        if op == "!":
            return not truthy(v)
        if v is None:
            return None
        if not _is_num(v):
            raise EvalError("cannot apply unary '%s' to %s" % (op, _type_tag(v)))
        return v if op == "+" else _norm_num(-v)
    # binary
    op, a, b = (node[1], evaluate(node[2], row, params),
                evaluate(node[3], row, params))
    if op in ("+", "-", "*", "/"):
        return _arith(op, a, b)
    return _compare(op, a, b)


# ---------------------------------------------------------------------------
# Step validation
# ---------------------------------------------------------------------------

def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def require_trimmed_string(step, key, base):
    path = "%s.%s" % (base, key)
    if key not in step:
        raise schema_err("missing required field '%s'" % key, path)
    v = step[key]
    if not isinstance(v, str):
        raise schema_err("field '%s' must be a string" % key, path)
    v = v.strip()
    if not v:
        raise schema_err("field '%s' must not be empty" % key, path)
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
        cpath = "%s[%d]" % (path, j)
        if not isinstance(c, str):
            raise schema_err("column names must be strings", cpath)
        if not c.strip():
            raise schema_err("column names must not be empty", cpath)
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
        raise schema_err(
            "rename accepts either 'mapping' or 'from'/'to', not both",
            base + ".mapping")
    if has_mapping:
        path = base + ".mapping"
        mapping = step["mapping"]
        if not isinstance(mapping, dict):
            raise schema_err("field 'mapping' must be an object", path)
        if not mapping:
            raise schema_err("field 'mapping' must not be empty", path)
        for k, v in mapping.items():
            kpath = "%s.%s" % (path, k)
            if not k.strip():
                raise schema_err("mapping keys must not be empty", kpath)
            if not isinstance(v, str):
                raise schema_err("mapping values must be strings", kpath)
            if not v.strip():
                raise schema_err("mapping values must not be empty", kpath)
        return {"mapping": dict(mapping)}
    if not has_from_to:
        raise schema_err(
            "rename requires 'mapping' or 'from' and 'to'", base + ".mapping")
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


HANDLERS = {
    "select": norm_select,
    "filter": norm_filter,
    "map": norm_map,
    "rename": norm_rename,
    "limit": norm_limit,
}


def _is_otherwise(when):
    return isinstance(when, str) and when.strip().lower() == "otherwise"


def norm_branch(step, base):
    bpath = base + ".branches"
    if "branches" not in step:
        raise schema_err("missing required field 'branches'", bpath)
    branches = step["branches"]
    if not isinstance(branches, list):
        raise schema_err("field 'branches' must be an array", bpath)
    if not branches:
        raise ETLError("MALFORMED_STEP",
                       "field 'branches' must not be empty", bpath)
    # Shape checks for each branch.
    for j, br in enumerate(branches):
        jpath = "%s[%d]" % (bpath, j)
        if not isinstance(br, dict):
            raise schema_err("branch must be an object", jpath)
        if "id" in br and br["id"] is not None and not isinstance(br["id"], str):
            raise schema_err("field 'id' must be a string", jpath + ".id")
        if "when" not in br:
            raise schema_err("missing required field 'when'", jpath + ".when")
        if not isinstance(br["when"], str):
            raise schema_err("field 'when' must be a string", jpath + ".when")
        if not br["when"].strip():
            raise schema_err("field 'when' must not be empty", jpath + ".when")
        if "steps" not in br:
            raise schema_err("missing required field 'steps'", jpath + ".steps")
        if not isinstance(br["steps"], list):
            raise schema_err("field 'steps' must be an array", jpath + ".steps")
    # 'otherwise' placement.
    other_idx = [j for j, br in enumerate(branches) if _is_otherwise(br["when"])]
    if len(other_idx) > 1:
        raise ETLError("MALFORMED_STEP",
                       "at most one 'otherwise' branch is allowed", bpath)
    if other_idx and other_idx[0] != len(branches) - 1:
        raise ETLError("MALFORMED_STEP",
                       "'otherwise' branch must be last", bpath)
    # Merge.
    mpath = base + ".merge"
    if "merge" in step and step["merge"] is not None:
        merge = step["merge"]
        if not isinstance(merge, dict):
            raise schema_err("field 'merge' must be an object", mpath)
        if "strategy" in merge and merge["strategy"] is not None:
            st = merge["strategy"]
            spath = mpath + ".strategy"
            if not isinstance(st, str):
                raise schema_err("field 'strategy' must be a string", spath)
            if st.strip().lower() != "concat":
                raise schema_err("unsupported merge strategy '%s'" % st, spath)
    # Deep normalization.
    out_branches = []
    for j, br in enumerate(branches):
        jpath = "%s[%d]" % (bpath, j)
        nb = {}
        if br.get("id") is not None:
            nb["id"] = br["id"]
        when = br["when"].strip()
        if _is_otherwise(when):
            when = "otherwise"
        else:
            validate_expr(when, jpath + ".when")
        nb["when"] = when
        nb["steps"] = [normalize_step(s, "%s.steps[%d]" % (jpath, k))
                       for k, s in enumerate(br["steps"])]
        out_branches.append(nb)
    return {"branches": out_branches, "merge": {"strategy": "concat"}}


HANDLERS["branch"] = norm_branch


# ---------------------------------------------------------------------------
# Sub-pipeline definitions
# ---------------------------------------------------------------------------

_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class DefContext:
    def __init__(self, raw_defs):
        self.raw = raw_defs  # name -> list of raw steps
        self.normalized = {}  # name -> list of normalized steps
        self.stack = []

    def resolve(self, name, name_path):
        if name not in self.raw:
            raise ETLError("UNKNOWN_DEF", "unknown definition '%s'" % name,
                           name_path)
        if name in self.stack:
            raise ETLError("RECURSION_FORBIDDEN",
                           "recursive call to definition '%s'" % name,
                           name_path)
        if name not in self.normalized:
            self.stack.append(name)
            try:
                steps = [normalize_step(s, "defs[%s].steps[%d]" % (name, k))
                         for k, s in enumerate(self.raw[name])]
            finally:
                self.stack.pop()
            self.normalized[name] = steps
        return self.normalized[name]

    def validate_all(self):
        for name in self.raw:
            if name not in self.normalized:
                self.resolve(name, "defs[%s]" % name)


_CTX = DefContext({})


def _is_scalar(v):
    return v is None or isinstance(v, (bool, int, float, str))


def norm_call(step, base):
    npath = base + ".name"
    if "name" not in step:
        raise schema_err("missing required field 'name'", npath)
    name = step["name"]
    if not isinstance(name, str):
        raise schema_err("field 'name' must be a string", npath)
    if not _NAME_RE.match(name):
        raise schema_err("invalid definition name '%s'" % name, npath)
    ppath = base + ".params"
    params = step.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise schema_err("field 'params' must be an object", ppath)
    for k, v in params.items():
        kpath = "%s.%s" % (ppath, k)
        if isinstance(v, list):
            if _contains_object(v):
                raise schema_err("parameter values must not contain objects",
                                 kpath)
        elif not _is_scalar(v):
            raise schema_err("parameter values must be scalars or arrays",
                             kpath)
    _CTX.resolve(name, npath)
    return {"name": name, "params": dict(params)}


def _contains_object(v):
    if isinstance(v, dict):
        return True
    if isinstance(v, list):
        return any(_contains_object(x) for x in v)
    return False


HANDLERS["call"] = norm_call


def normalize_step(step, i):
    base = i if isinstance(i, str) else "pipeline.steps[%d]" % i
    if not isinstance(step, dict):
        raise schema_err("step must be an object", base)
    op_path = base + ".op"
    if "op" not in step:
        raise schema_err("missing required field 'op'", op_path)
    op = step["op"]
    if not isinstance(op, str):
        raise schema_err("field 'op' must be a string", op_path)
    op = op.strip().lower()
    if not op:
        raise schema_err("field 'op' must not be empty", op_path)
    handler = HANDLERS.get(op)
    if handler is None:
        raise ETLError("UNKNOWN_OP", "unsupported op '%s'" % op, op_path)
    fields = handler(step, base)
    out = {"op": op}
    for k in sorted(fields):
        out[k] = fields[k]
    return out


def check_columns(steps, dataset):
    """Track the set of known columns through the pipeline and report
    references to columns that cannot exist.

    The initial schema is the union of keys of the dataset rows; when the
    dataset is empty the schema is unknown until a ``select`` defines it.
    """
    known = None
    if dataset:
        known = []
        for row in dataset:
            for k in row:
                if k not in known:
                    known.append(k)
    _check_columns(steps, known, "pipeline")


def _check_columns(steps, known, prefix, paths=None):
    for i, step in enumerate(steps):
        base = paths[i] if paths is not None else "%s.steps[%d]" % (prefix, i)
        op = step["op"]
        if op == "select":
            if known is not None:
                for j, c in enumerate(step["columns"]):
                    if c not in known:
                        raise ETLError(
                            "MISSING_COLUMN", "unknown column '%s'" % c,
                            base + ".columns[%d]" % j)
            known = list(step["columns"])
        elif op == "map":
            if known is not None and step["as"] not in known:
                known.append(step["as"])
        elif op == "rename":
            mapping = step["mapping"]
            if known is not None:
                for src in mapping:
                    if src not in known:
                        raise ETLError(
                            "MISSING_COLUMN", "unknown column '%s'" % src,
                            base + ".mapping." + src)
                known = [mapping.get(c, c) for c in known]
        elif op == "branch":
            union = None if known is None else []
            for j, br in enumerate(step["branches"]):
                sub = _check_columns(
                    br["steps"], None if known is None else list(known),
                    "%s.branches[%d]" % (base, j))
                if union is not None:
                    if sub is None:
                        union = None
                    else:
                        for c in sub:
                            if c not in union:
                                union.append(c)
            known = union
        elif op == "call":
            name = step["name"]
            known = _check_columns(
                _CTX.normalized.get(name, []),
                None if known is None else list(known),
                "defs[%s]" % name)
    return known


def _check_request(request):
    if not isinstance(request, dict):
        raise schema_err("request must be a JSON object", "")
    has_compose = "compose" in request and request["compose"] is not None
    pipeline = request.get("pipeline")
    has_pipeline_steps = isinstance(pipeline, dict) and "steps" in pipeline
    if has_compose and has_pipeline_steps:
        raise schema_err("'compose' and 'pipeline.steps' are mutually "
                         "exclusive", "compose")
    if has_compose:
        steps = None
        if pipeline is not None and not isinstance(pipeline, dict):
            raise schema_err("field 'pipeline' must be an object", "pipeline")
    else:
        if "pipeline" not in request:
            raise schema_err("missing required field 'pipeline'", "pipeline")
        if not isinstance(pipeline, dict):
            raise schema_err("field 'pipeline' must be an object", "pipeline")
        if "steps" not in pipeline:
            raise schema_err("missing required field 'steps'",
                             "pipeline.steps")
        steps = pipeline["steps"]
        if not isinstance(steps, list):
            raise schema_err("field 'steps' must be an array",
                             "pipeline.steps")
    if "dataset" not in request:
        raise schema_err("missing required field 'dataset'", "dataset")
    dataset = request["dataset"]
    if not isinstance(dataset, list):
        raise schema_err("field 'dataset' must be an array", "dataset")
    for j, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_err("dataset rows must be objects", "dataset[%d]" % j)
    raw_defs = {}
    defs = request.get("defs")
    if defs is not None:
        if not isinstance(defs, dict):
            raise schema_err("field 'defs' must be an object", "defs")
        for name, d in defs.items():
            dpath = "defs[%s]" % name
            if not isinstance(d, dict):
                raise schema_err("definition must be an object", dpath)
            if "steps" not in d:
                raise schema_err("missing required field 'steps'",
                                 dpath + ".steps")
            if not isinstance(d["steps"], list):
                raise schema_err("field 'steps' must be an array",
                                 dpath + ".steps")
            raw_defs[name] = d["steps"]
    global _CTX, _LIB
    _CTX = DefContext(raw_defs)
    _LIB = _check_library(request.get("library"))
    if has_compose:
        _check_compose(request["compose"])
    return steps, dataset


# ---------------------------------------------------------------------------
# Composable library
# ---------------------------------------------------------------------------

class Library:
    def __init__(self, raw):
        self.raw = raw  # ns -> name -> list of raw steps
        self.normalized = {}  # (ns, name) -> list of normalized steps

    @staticmethod
    def def_path(ns, name):
        return "library.%s.defs.%s" % (ns, name)

    def resolve(self, ref, ref_path):
        ns, name = ref.split(":", 1)
        if ns not in self.raw:
            raise ETLError("UNKNOWN_NAMESPACE",
                           "unknown namespace '%s'" % ns, ref_path)
        if name not in self.raw[ns]:
            raise ETLError("UNKNOWN_LIB_REF",
                           "unknown library definition '%s'" % ref, ref_path)
        return ns, name, self.get(ns, name)

    def get(self, ns, name):
        key = (ns, name)
        if key not in self.normalized:
            dpath = self.def_path(ns, name)
            self.normalized[key] = [
                normalize_step(s, "%s.steps[%d]" % (dpath, k))
                for k, s in enumerate(self.raw[ns][name])]
        return self.normalized[key]

    def validate_all(self):
        for ns, defs in self.raw.items():
            for name in defs:
                self.get(ns, name)


_LIB = Library({})


def _check_library(lib):
    raw = {}
    if lib is None:
        return Library(raw)
    if not isinstance(lib, dict):
        raise schema_err("field 'library' must be an object", "library")
    for ns, body in lib.items():
        npath = "library.%s" % ns
        if not isinstance(body, dict):
            raise schema_err("namespace must be an object", npath)
        defs = body.get("defs")
        if defs is None:
            defs = {}
        if not isinstance(defs, dict):
            raise schema_err("field 'defs' must be an object", npath + ".defs")
        raw[ns] = {}
        for name, d in defs.items():
            dpath = Library.def_path(ns, name)
            if not isinstance(d, dict):
                raise schema_err("definition must be an object", dpath)
            if "steps" not in d:
                raise schema_err("missing required field 'steps'",
                                 dpath + ".steps")
            if not isinstance(d["steps"], list):
                raise schema_err("field 'steps' must be an array",
                                 dpath + ".steps")
            raw[ns][name] = d["steps"]
    return Library(raw)


def _check_compose(compose):
    if not isinstance(compose, list):
        raise schema_err("field 'compose' must be an array", "compose")
    for i, item in enumerate(compose):
        ipath = "compose[%d]" % i
        if not isinstance(item, dict):
            raise schema_err("compose entry must be an object", ipath)
        has_ref = "ref" in item
        has_steps = "steps" in item
        if has_ref and has_steps:
            raise schema_err("compose entry must have either 'ref' or "
                             "'steps', not both", ipath)
        if not has_ref and not has_steps:
            raise schema_err("compose entry requires 'ref' or 'steps'",
                             ipath + ".ref")
        if has_ref:
            ref = item["ref"]
            rpath = ipath + ".ref"
            if not isinstance(ref, str):
                raise schema_err("field 'ref' must be a string", rpath)
            parts = ref.split(":")
            if len(parts) != 2 or not parts[0] or not parts[1]:
                raise schema_err("invalid reference '%s'; expected 'ns:name'"
                                 % ref, rpath)
            if "params" in item and not isinstance(item["params"], dict):
                raise schema_err("field 'params' must be an object",
                                 ipath + ".params")
        else:
            if not isinstance(item["steps"], list):
                raise schema_err("field 'steps' must be an array",
                                 ipath + ".steps")


def iter_compose(compose):
    """Yield (normalized_step, params, path) for each flattened step."""
    for i, item in enumerate(compose):
        ipath = "compose[%d]" % i
        if "ref" in item:
            params = item.get("params") or {}
            ns, name, steps = _LIB.resolve(item["ref"], ipath + ".ref")
            dpath = Library.def_path(ns, name)
            for k, st in enumerate(steps):
                yield st, params, "%s.steps[%d]" % (dpath, k)
        else:
            params = item.get("params") or {}
            if not isinstance(params, dict):
                params = {}
            for k, s in enumerate(item["steps"]):
                path = "%s.steps[%d]" % (ipath, k)
                yield normalize_step(s, path), params, path


def _initial_known(dataset):
    if not dataset:
        return None
    known = []
    for row in dataset:
        for k in row:
            if k not in known:
                known.append(k)
    return known


def process(request):
    steps, dataset = _check_request(request)
    if steps is None:
        entries = []
        for entry in iter_compose(request["compose"]):
            entries.append(entry)
            _check_columns([e[0] for e in entries], _initial_known(dataset),
                           "compose", [e[2] for e in entries])
        _LIB.validate_all()
        _CTX.validate_all()
        return {"status": "ok",
                "normalized": {"steps": [e[0] for e in entries]}}
    normalized = []
    for i, s in enumerate(steps):
        normalized.append(normalize_step(s, i))
        check_columns(normalized, dataset)
    _CTX.validate_all()
    return {"status": "ok", "normalized": {"steps": normalized}}


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

def _eval_rows(rows, ast, path, params=None):
    for row in rows:
        try:
            yield row, evaluate(ast, row, params)
        except EvalError as e:
            raise ETLError("EXECUTION_FAILED", str(e), path)
        except (RecursionError, OverflowError, ValueError, TypeError) as e:
            raise ETLError("EXECUTION_FAILED",
                           "expression evaluation failed: %s" % e, path)


def _rename_row(row, src, dst):
    out = {}
    for k, v in row.items():
        if k == src:
            out[dst] = v
        elif k == dst:
            continue
        else:
            out[k] = v
    return out


def execute_step(step, rows, base, params=None):
    op = step["op"]
    if op == "select":
        cols = step["columns"]
        out = []
        for row in rows:
            new = {}
            for j, c in enumerate(cols):
                if c not in row:
                    raise ETLError(
                        "MISSING_COLUMN", "column '%s' not found in row" % c,
                        "%s.columns[%d]" % (base, j))
                new[c] = row[c]
            out.append(new)
        return out
    if op == "filter":
        path = base + ".where"
        ast = parse_expr(step["where"], path)
        return [row for row, v in _eval_rows(rows, ast, path, params)
                if truthy(v)]
    if op == "map":
        path = base + ".expr"
        ast = parse_expr(step["expr"], path)
        out = []
        for row, v in _eval_rows(rows, ast, path, params):
            new = dict(row)
            new[step["as"]] = v
            out.append(new)
        return out
    if op == "rename":
        out = []
        for row in rows:
            for src, dst in step["mapping"].items():
                if src not in row:
                    raise ETLError(
                        "MISSING_COLUMN", "column '%s' not found in row" % src,
                        "%s.mapping.%s" % (base, src))
                if src != dst:
                    row = _rename_row(row, src, dst)
            out.append(row)
        return out
    if op == "limit":
        return rows[:step["n"]]
    if op == "branch":
        branches = step["branches"]
        asts = []
        for j, br in enumerate(branches):
            if br["when"] == "otherwise":
                asts.append(None)
            else:
                asts.append(parse_expr(br["when"],
                                       "%s.branches[%d].when" % (base, j)))
        groups = [[] for _ in branches]
        for row in rows:
            for j, ast in enumerate(asts):
                if ast is None:
                    groups[j].append(row)
                    break
                wpath = "%s.branches[%d].when" % (base, j)
                _, v = next(_eval_rows([row], ast, wpath, params))
                if truthy(v):
                    groups[j].append(row)
                    break
        out = []
        for j, br in enumerate(branches):
            sub = groups[j]
            for k, s in enumerate(br["steps"]):
                sub = execute_step(
                    s, sub, "%s.branches[%d].steps[%d]" % (base, j, k),
                    params)
            out.extend(sub)
        return out
    if op == "call":
        name = step["name"]
        sub_params = step.get("params") or {}
        for k, s in enumerate(_CTX.normalized[name]):
            rows = execute_step(s, rows, "defs[%s].steps[%d]" % (name, k),
                                sub_params)
        return rows
    raise ETLError("EXECUTION_FAILED", "cannot execute op '%s'" % op, base)


def execute(request):
    steps, dataset = _check_request(request)
    rows = [dict(r) for r in dataset]
    if steps is None:
        for step, params, base in iter_compose(request["compose"]):
            rows = execute_step(step, rows, base, params)
        _LIB.validate_all()
    else:
        for i, s in enumerate(steps):
            base = "pipeline.steps[%d]" % i
            step = normalize_step(s, i)
            rows = execute_step(step, rows, base)
    _CTX.validate_all()
    return {
        "status": "ok",
        "data": rows,
        "metrics": {"rows_in": len(dataset), "rows_out": len(rows)},
    }


_TRUE = ("1", "true", "yes", "on")
_FALSE = ("0", "false", "no", "off")


def parse_args(argv):
    execute_flag = False
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--execute":
            if i + 1 < len(argv) and argv[i + 1].lower() in _TRUE + _FALSE:
                execute_flag = argv[i + 1].lower() in _TRUE
                i += 2
                continue
            execute_flag = True
        elif a.startswith("--execute="):
            execute_flag = a.split("=", 1)[1].lower() in _TRUE
        elif a == "--no-execute":
            execute_flag = False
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
        result = execute(request) if execute_flag else process(request)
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
