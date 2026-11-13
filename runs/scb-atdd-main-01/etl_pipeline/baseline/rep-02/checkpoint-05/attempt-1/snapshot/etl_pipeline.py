#!/usr/bin/env python3
"""ETL pipeline specification parser / validator / normalizer.

Reads a JSON request from STDIN, writes a JSON response to STDOUT.
Exit code 0 on success, 1 on error.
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


# ---------------------------------------------------------------------------
# Expression tokenizer / parser
# ---------------------------------------------------------------------------

KEYWORDS = {"and", "or", "not", "true", "false", "null", "none", "True", "False", "None"}
TWO_CHAR_OPS = {">=", "<=", "==", "!=", "&&", "||"}
ONE_CHAR_OPS = {"+", "-", "*", "/", ">", "<", "!"}
KNOWN_OPS = TWO_CHAR_OPS | ONE_CHAR_OPS
OP_CHARS = set("*/+-=!<>&|^%~")
UNARY_OPS = {"+", "-", "!"}
SYMBOL_KW = {"&&": "and", "||": "or"}


class UnsupportedOp(ValueError):
    pass


def split_op_run(run):
    """Split a run of operator characters into known operators.

    The first operator may be any known operator; the remaining characters
    must be unary prefix operators (e.g. ``*-`` or ``&&!``).
    """
    if run in KNOWN_OPS:
        return [run]
    for first_len in (2, 1):
        first = run[:first_len]
        rest = run[first_len:]
        if (len(first) == first_len and first in KNOWN_OPS and rest
                and all(ch in UNARY_OPS for ch in rest)):
            return [first] + list(rest)
    raise UnsupportedOp("unsupported operator '%s'" % run)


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
            if word in ("and", "or", "not"):
                tokens.append(("kw", word))
            elif word in KEYWORDS:
                tokens.append(("lit", word))
            else:
                tokens.append(("ident", word))
            i = j
            continue
        if c in ("'", '"'):
            q = c
            j = i + 1
            while j < n and src[j] != q:
                if src[j] == "\\":
                    j += 1
                j += 1
            if j >= n:
                raise ValueError("unterminated string literal")
            tokens.append(("str", src[i:j + 1]))
            i = j + 1
            continue
        if c in "().":
            tokens.append(("op", c))
            i += 1
            continue
        if c in OP_CHARS:
            j = i
            while j < n and src[j] in OP_CHARS:
                j += 1
            for op in split_op_run(src[i:j]):
                if op in SYMBOL_KW:
                    tokens.append(("kw", SYMBOL_KW[op]))
                else:
                    tokens.append(("op", op))
            i = j
            continue
        raise ValueError("unexpected character %r at position %d" % (c, i))
    return tokens


def parse_number(text):
    if any(ch in text for ch in ".eE"):
        return float(text)
    return int(text)


def parse_string(text):
    body = text[1:-1]
    if text[0] == '"':
        try:
            return json.loads(text)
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
            continue
        out.append(ch)
        i += 1
    return "".join(out)


LIT_VALUES = {"true": True, "True": True, "false": False, "False": False,
              "null": None, "none": None, "None": None}


class Parser:
    """Recursive-descent parser producing a tuple-based AST.

    or_expr   := and_expr (('or'|'||') and_expr)*
    and_expr  := not_expr (('and'|'&&') not_expr)*
    not_expr  := ('not'|'!') not_expr | cmp_expr
    cmp_expr  := add_expr (CMP add_expr)*
    add_expr  := mul_expr (('+'|'-') mul_expr)*
    mul_expr  := unary (('*'|'/') unary)*
    unary     := ('+'|'-'|'!') unary | primary
    primary   := NUM | STR | LIT | IDENT | '(' or_expr ')'

    AST nodes: ('lit', v), ('id', name), ('un', op, x), ('bin', op, l, r),
    ('and', l, r), ('or', l, r), ('not', x).
    """

    CMP = {">", ">=", "<", "<=", "==", "!="}

    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0
        self.idents = []

    def peek(self):
        if self.pos < len(self.tokens):
            return self.tokens[self.pos]
        return None

    def take(self):
        tok = self.peek()
        self.pos += 1
        return tok

    def is_tok(self, kind, value=None):
        tok = self.peek()
        if tok is None or tok[0] != kind:
            return False
        return value is None or tok[1] == value

    def parse(self):
        if not self.tokens:
            raise ValueError("empty expression")
        node = self.or_expr()
        if self.peek() is not None:
            raise ValueError("unexpected token %r" % self.peek()[1])
        return node

    def or_expr(self):
        node = self.and_expr()
        while self.is_tok("kw", "or"):
            self.take()
            node = ("or", node, self.and_expr())
        return node

    def and_expr(self):
        node = self.not_expr()
        while self.is_tok("kw", "and"):
            self.take()
            node = ("and", node, self.not_expr())
        return node

    def not_expr(self):
        if self.is_tok("kw", "not"):
            self.take()
            return ("not", self.not_expr())
        return self.cmp_expr()

    def cmp_expr(self):
        node = self.add_expr()
        while self.peek() is not None and self.peek()[0] == "op" and self.peek()[1] in self.CMP:
            op = self.take()[1]
            node = ("bin", op, node, self.add_expr())
        return node

    def add_expr(self):
        node = self.mul_expr()
        while self.is_tok("op", "+") or self.is_tok("op", "-"):
            op = self.take()[1]
            node = ("bin", op, node, self.mul_expr())
        return node

    def mul_expr(self):
        node = self.unary()
        while self.is_tok("op", "*") or self.is_tok("op", "/"):
            op = self.take()[1]
            node = ("bin", op, node, self.unary())
        return node

    def unary(self):
        if self.is_tok("op", "+") or self.is_tok("op", "-"):
            op = self.take()[1]
            return ("un", op, self.unary())
        if self.is_tok("op", "!"):
            self.take()
            return ("not", self.unary())
        return self.primary()

    def primary(self):
        tok = self.take()
        if tok is None:
            raise ValueError("unexpected end of expression")
        kind, val = tok
        if kind == "num":
            return ("lit", parse_number(val))
        if kind == "str":
            return ("lit", parse_string(val))
        if kind == "lit":
            return ("lit", LIT_VALUES[val])
        if kind == "ident":
            if val == "params":
                if not self.is_tok("op", "."):
                    raise ValueError("'params' is reserved; use params.<key>")
                self.take()
                key_tok = self.take()
                if key_tok is None or key_tok[0] not in ("ident", "kw", "lit"):
                    raise ValueError("expected parameter name after 'params.'")
                return ("param", key_tok[1])
            self.idents.append(val)
            return ("id", val)
        if kind == "op" and val == "(":
            node = self.or_expr()
            if not self.is_tok("op", ")"):
                raise ValueError("missing closing parenthesis")
            self.take()
            return node
        raise ValueError("unexpected token %r" % val)


def parse_expr(src, path):
    try:
        parser = Parser(tokenize(src))
        node = parser.parse()
    except UnsupportedOp as e:
        raise ETLError("BAD_EXPR", str(e), path)
    except ValueError as e:
        raise ETLError("BAD_EXPR", "invalid expression %r: %s" % (src, e), path)
    return node, parser.idents


def validate_expr(src, path):
    return parse_expr(src, path)[1]


# ---------------------------------------------------------------------------
# Expression evaluation
# ---------------------------------------------------------------------------

class EvalError(Exception):
    pass


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def same_type(a, b):
    if is_number(a) and is_number(b):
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


def truthy(v):
    if v is None:
        return False
    return bool(v)


def type_name(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if is_number(v):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    return "object"


def tidy_number(v):
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return None
        if v.is_integer() and abs(v) < 2 ** 53:
            return int(v)
    return v


def eval_expr(node, row, params=None):
    kind = node[0]
    if kind == "lit":
        return node[1]
    if kind == "param":
        return (params or {}).get(node[1])
    if kind == "id":
        return row.get(node[1])
    if kind == "not":
        return not truthy(eval_expr(node[1], row, params))
    if kind == "and":
        if not truthy(eval_expr(node[1], row, params)):
            return False
        return truthy(eval_expr(node[2], row, params))
    if kind == "or":
        if truthy(eval_expr(node[1], row, params)):
            return True
        return truthy(eval_expr(node[2], row, params))
    if kind == "un":
        v = eval_expr(node[2], row, params)
        if v is None:
            return None
        if not is_number(v):
            raise EvalError("unary '%s' not supported for %s" % (node[1], type_name(v)))
        return v if node[1] == "+" else tidy_number(-v)
    # binary
    op = node[1]
    a = eval_expr(node[2], row, params)
    b = eval_expr(node[3], row, params)
    if op in ("==", "!=", "<", "<=", ">", ">="):
        if a is None or b is None or not same_type(a, b):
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
            return a >= b
        except TypeError:
            return False
    # arithmetic
    if a is None or b is None:
        return None
    if op == "+" and isinstance(a, str) and isinstance(b, str):
        return a + b
    if not (is_number(a) and is_number(b)):
        raise EvalError("operator '%s' not supported for %s and %s"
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
        return None
    return tidy_number(r)



# ---------------------------------------------------------------------------
# Step validation / normalization
# ---------------------------------------------------------------------------

def require_string(step, field, path, trim=True):
    fpath = "%s.%s" % (path, field)
    if field not in step:
        raise schema_error("missing required field '%s'" % field, fpath)
    val = step[field]
    if not isinstance(val, str):
        raise schema_error("field '%s' must be a string" % field, fpath)
    if trim:
        val = val.strip()
    if val.strip() == "":
        raise schema_error("field '%s' must not be empty" % field, fpath)
    return val


def norm_select(step, path):
    fpath = path + ".columns"
    if "columns" not in step:
        raise schema_error("missing required field 'columns'", fpath)
    cols = step["columns"]
    if not isinstance(cols, list):
        raise schema_error("field 'columns' must be an array of strings", fpath)
    if len(cols) == 0:
        raise schema_error("field 'columns' must not be empty", fpath)
    for i, c in enumerate(cols):
        if not isinstance(c, str):
            raise schema_error("columns[%d] must be a string" % i, "%s[%d]" % (fpath, i))
        if c.strip() == "":
            raise schema_error("columns[%d] must not be empty" % i, "%s[%d]" % (fpath, i))
    return {"columns": list(cols)}


def norm_filter(step, path):
    where = require_string(step, "where", path)
    validate_expr(where, path + ".where")
    return {"where": where}


def norm_map(step, path):
    as_ = require_string(step, "as", path)
    expr = require_string(step, "expr", path)
    validate_expr(expr, path + ".expr")
    return {"as": as_, "expr": expr}


def norm_rename(step, path):
    has_mapping = "mapping" in step
    has_from_to = "from" in step or "to" in step
    if has_mapping and has_from_to:
        raise schema_error("rename accepts either 'from'/'to' or 'mapping', not both", path)
    if has_mapping:
        fpath = path + ".mapping"
        mapping = step["mapping"]
        if not isinstance(mapping, dict):
            raise schema_error("field 'mapping' must be an object", fpath)
        if len(mapping) == 0:
            raise schema_error("field 'mapping' must not be empty", fpath)
        for k, v in mapping.items():
            if k.strip() == "":
                raise schema_error("mapping keys must not be empty", fpath)
            if not isinstance(v, str):
                raise schema_error("mapping value for %r must be a string" % k, "%s.%s" % (fpath, k))
            if v.strip() == "":
                raise schema_error("mapping value for %r must not be empty" % k, "%s.%s" % (fpath, k))
        return {"mapping": dict(mapping)}
    if not has_from_to:
        raise schema_error("rename requires 'from' and 'to', or 'mapping'", path + ".mapping")
    frm = require_string(step, "from", path)
    to = require_string(step, "to", path)
    return {"mapping": {frm: to}}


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


def norm_branch(step, path):
    bpath = path + ".branches"
    if "branches" not in step:
        raise schema_error("missing required field 'branches'", bpath)
    branches = step["branches"]
    if not isinstance(branches, list):
        raise schema_error("field 'branches' must be an array", bpath)
    if len(branches) == 0:
        raise schema_error("field 'branches' must not be empty", bpath)
    out_branches = []
    otherwise_seen = False
    for j, br in enumerate(branches):
        jpath = "%s[%d]" % (bpath, j)
        if not isinstance(br, dict):
            raise schema_error("branch must be an object", jpath)
        nb = {}
        if "id" in br and br["id"] is not None:
            if not isinstance(br["id"], str):
                raise schema_error("field 'id' must be a string", jpath + ".id")
            nb["id"] = br["id"]
        when = require_string(br, "when", jpath)
        is_otherwise = when.lower() == "otherwise"
        if otherwise_seen:
            raise ETLError("MALFORMED_STEP",
                           "'otherwise' branch must be last and appear at most once", bpath)
        if is_otherwise:
            otherwise_seen = True
            when = "otherwise"
        else:
            validate_expr(when, jpath + ".when")
        nb["when"] = when
        spath = jpath + ".steps"
        if "steps" not in br:
            raise schema_error("missing required field 'steps'", spath)
        sub = br["steps"]
        if not isinstance(sub, list):
            raise schema_error("field 'steps' must be an array", spath)
        nb["steps"] = [normalize_step(s, "%s[%d]" % (spath, k)) for k, s in enumerate(sub)]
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
                raise ETLError("MALFORMED_STEP", "unsupported merge strategy '%s'" % st,
                               mpath + ".strategy")
    return {"branches": out_branches, "merge": {"strategy": "concat"}}


NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Names of the top-level definitions available to `call` steps.
DEF_NAMES = set()


def is_scalar(v):
    return v is None or isinstance(v, (bool, int, float, str))


def norm_call(step, path):
    npath = path + ".name"
    if "name" not in step:
        raise schema_error("missing required field 'name'", npath)
    name = step["name"]
    if not isinstance(name, str):
        raise schema_error("field 'name' must be a string", npath)
    name = name.strip()
    if not NAME_RE.match(name):
        raise schema_error("field 'name' must match ^[A-Za-z_][A-Za-z0-9_]*$", npath)
    ppath = path + ".params"
    params = step.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise schema_error("field 'params' must be an object", ppath)
    for k, v in params.items():
        kpath = "%s.%s" % (ppath, k)
        if is_scalar(v):
            continue
        if isinstance(v, list) and all(is_scalar(x) or isinstance(x, list) for x in v) \
                and not _contains_object(v):
            continue
        raise schema_error("param %r must be a scalar or an array" % k, kpath)
    if name not in DEF_NAMES:
        raise ETLError("UNKNOWN_DEF", "unknown definition '%s'" % name, npath)
    return {"name": name, "params": dict(params)}


def _contains_object(v):
    if isinstance(v, dict):
        return True
    if isinstance(v, list):
        return any(_contains_object(x) for x in v)
    return False


OPS = {
    "call": norm_call,
    "branch": norm_branch,
    "select": norm_select,
    "filter": norm_filter,
    "map": norm_map,
    "rename": norm_rename,
    "limit": norm_limit,
}


def normalize_step(step, path):
    if not isinstance(step, dict):
        raise schema_error("step must be an object", path)
    if "op" not in step:
        raise schema_error("missing required field 'op'", path + ".op")
    op = step["op"]
    if not isinstance(op, str):
        raise schema_error("field 'op' must be a string", path + ".op")
    op = op.strip().lower()
    if op == "":
        raise schema_error("field 'op' must not be empty", path + ".op")
    if op not in OPS:
        raise ETLError("UNKNOWN_OP", "unsupported op '%s'" % op, path + ".op")
    fields = OPS[op](step, path)
    out = {"op": op}
    for k in sorted(fields):
        out[k] = fields[k]
    return out


# ---------------------------------------------------------------------------
# Column tracking (only when the dataset provides rows to infer columns from)
# ---------------------------------------------------------------------------

DEFS = {}


def check_columns(steps, dataset):
    if not dataset:
        return
    columns = set()
    for row in dataset:
        columns.update(row.keys())
    check_steps(steps, columns, "pipeline")


def check_steps(steps, columns, prefix):
    columns = set(columns)
    for i, step in enumerate(steps):
        path = "%s.steps[%d]" % (prefix, i)
        op = step["op"]
        if op == "select":
            for j, c in enumerate(step["columns"]):
                if c not in columns:
                    raise ETLError("MISSING_COLUMN", "unknown column '%s'" % c,
                                   "%s.columns[%d]" % (path, j))
            columns = set(step["columns"])
        elif op == "filter":
            for ident in validate_expr(step["where"], path + ".where"):
                if ident not in columns:
                    raise ETLError("MISSING_COLUMN", "unknown column '%s'" % ident, path + ".where")
        elif op == "map":
            for ident in validate_expr(step["expr"], path + ".expr"):
                if ident not in columns:
                    raise ETLError("MISSING_COLUMN", "unknown column '%s'" % ident, path + ".expr")
            columns.add(step["as"])
        elif op == "rename":
            mapping = step["mapping"]
            for src in mapping:
                if src not in columns:
                    raise ETLError("MISSING_COLUMN", "unknown column '%s'" % src,
                                   "%s.mapping.%s" % (path, src))
            columns = set(mapping.get(c, c) for c in columns)
        elif op == "branch":
            out_cols = set()
            for j, br in enumerate(step["branches"]):
                bprefix = "%s.branches[%d]" % (path, j)
                if br["when"] != "otherwise":
                    for ident in validate_expr(br["when"], bprefix + ".when"):
                        if ident not in columns:
                            raise ETLError("MISSING_COLUMN", "unknown column '%s'" % ident,
                                           bprefix + ".when")
                out_cols |= check_steps(br["steps"], columns, bprefix)
            columns = out_cols
        elif op == "call":
            name = step["name"]
            columns = check_steps(DEFS[name], columns, "defs[%s]" % name)
    return columns


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

def missing_column(col, path):
    return ETLError("MISSING_COLUMN", "column '%s' not found in row" % col, path)


def run_expr(node, row, path, params=None):
    try:
        return eval_expr(node, row, params)
    except EvalError as e:
        raise ETLError("EXECUTION_FAILED", str(e), path)
    except RecursionError:
        raise ETLError("EXECUTION_FAILED", "expression too deeply nested", path)


def rename_row(row, mapping, path, src_path_for):
    for src, dst in mapping.items():
        if src not in row:
            raise missing_column(src, src_path_for(src))
        if src == dst:
            continue
        value = row[src]
        new_row = {}
        for k, v in row.items():
            if k == src:
                new_row[dst] = value
            elif k != dst:
                new_row[k] = v
        row = new_row
    return row


def execute(raw_steps, steps, dataset):
    return run_steps(steps, [dict(r) for r in dataset], "pipeline")


def run_branch(step, rows, path, params=None):
    branches = step["branches"]
    compiled = []
    for j, br in enumerate(branches):
        wpath = "%s.branches[%d].when" % (path, j)
        if br["when"] == "otherwise":
            compiled.append((None, wpath))
        else:
            compiled.append((parse_expr(br["when"], wpath)[0], wpath))
    buckets = [[] for _ in branches]
    for row in rows:
        for j, (node, wpath) in enumerate(compiled):
            if node is None or truthy(run_expr(node, row, wpath, params)):
                buckets[j].append(row)
                break
    out = []
    for j, br in enumerate(branches):
        out.extend(run_steps(br["steps"], buckets[j], "%s.branches[%d]" % (path, j), params))
    return out


def run_steps(steps, rows, prefix, params=None):
    for i, step in enumerate(steps):
        path = "%s.steps[%d]" % (prefix, i)
        op = step["op"]
        if op == "select":
            cols = step["columns"]
            out = []
            for row in rows:
                new_row = {}
                for j, c in enumerate(cols):
                    if c not in row:
                        raise missing_column(c, "%s.columns[%d]" % (path, j))
                    new_row[c] = row[c]
                out.append(new_row)
            rows = out
        elif op == "filter":
            fpath = path + ".where"
            node = parse_expr(step["where"], fpath)[0]
            rows = [row for row in rows if truthy(run_expr(node, row, fpath, params))]
        elif op == "map":
            fpath = path + ".expr"
            node = parse_expr(step["expr"], fpath)[0]
            target = step["as"]
            for row in rows:
                row[target] = run_expr(node, row, fpath, params)
        elif op == "rename":
            src_path_for = lambda src, p=path: "%s.mapping.%s" % (p, src)
            rows = [rename_row(row, step["mapping"], path, src_path_for) for row in rows]
        elif op == "limit":
            rows = rows[:step["n"]]
        elif op == "branch":
            rows = run_branch(step, rows, path, params)
        elif op == "call":
            name = step["name"]
            rows = run_steps(DEFS[name], rows, "defs[%s]" % name, step["params"])
        else:  # pragma: no cover - normalize_step rejects unknown ops
            raise ETLError("EXECUTION_FAILED", "unsupported op '%s'" % op, path + ".op")
    return rows


# ---------------------------------------------------------------------------
# Request handling
# ---------------------------------------------------------------------------

def process(raw, execute_mode=False):
    try:
        req = json.loads(raw)
    except (ValueError, TypeError) as e:
        raise schema_error("invalid JSON input: %s" % e, "")
    if not isinstance(req, dict):
        raise schema_error("request must be a JSON object", "")
    use_compose = "compose" in req
    if use_compose:
        pipeline = req.get("pipeline")
        if isinstance(pipeline, dict) and "steps" in pipeline:
            raise schema_error("'compose' and 'pipeline.steps' are mutually exclusive",
                               "compose")
        if not isinstance(req["compose"], list):
            raise schema_error("'compose' must be an array", "compose")
        steps = []
    else:
        if "pipeline" not in req:
            raise schema_error("missing required field 'pipeline'", "pipeline")
        pipeline = req["pipeline"]
        if not isinstance(pipeline, dict):
            raise schema_error("'pipeline' must be an object", "pipeline")
        if "steps" not in pipeline:
            raise schema_error("missing required field 'steps'", "pipeline.steps")
        steps = pipeline["steps"]
        if not isinstance(steps, list):
            raise schema_error("'steps' must be an array", "pipeline.steps")
    if "dataset" not in req:
        raise schema_error("missing required field 'dataset'", "dataset")
    dataset = req["dataset"]
    if not isinstance(dataset, list):
        raise schema_error("'dataset' must be an array", "dataset")
    for i, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_error("dataset[%d] must be an object" % i, "dataset[%d]" % i)

    raw_defs = req.get("defs")
    if raw_defs is None:
        raw_defs = {}
    if not isinstance(raw_defs, dict):
        raise schema_error("'defs' must be an object", "defs")
    DEF_NAMES.clear()
    DEFS.clear()
    for name in raw_defs:
        if not NAME_RE.match(name):
            raise schema_error("invalid definition name %r" % name, "defs[%s]" % name)
        DEF_NAMES.add(name)
    for name, d in raw_defs.items():
        dpath = "defs[%s]" % name
        if not isinstance(d, dict):
            raise schema_error("definition must be an object", dpath)
        if "steps" not in d:
            raise schema_error("missing required field 'steps'", dpath + ".steps")
        if not isinstance(d["steps"], list):
            raise schema_error("'steps' must be an array", dpath + ".steps")
        DEFS[name] = [normalize_step(s, "%s.steps[%d]" % (dpath, k))
                      for k, s in enumerate(d["steps"])]

    library = load_library(req)
    if use_compose:
        segments = build_segments(req["compose"], library)
        normalized = [s for seg in segments for s in seg[0]]
        check_recursion(normalized)
        if execute_mode:
            rows = [dict(r) for r in dataset]
            for seg_steps, params, prefix in segments:
                rows = run_steps(seg_steps, rows, prefix, params)
            return {"status": "ok", "data": rows,
                    "metrics": {"rows_in": len(dataset), "rows_out": len(rows)}}
        if dataset:
            columns = set()
            for row in dataset:
                columns.update(row.keys())
            for seg_steps, _params, prefix in segments:
                columns = check_steps(seg_steps, columns, prefix)
        out = {"steps": normalized}
        if "defs" in req:
            out = {"defs": {name: {"steps": DEFS[name]} for name in DEFS}, "steps": normalized}
        return {"status": "ok", "normalized": out}

    normalized = [normalize_step(s, "pipeline.steps[%d]" % i) for i, s in enumerate(steps)]
    check_recursion(normalized)
    if execute_mode:
        data = execute(steps, normalized, dataset)
        return {"status": "ok", "data": data,
                "metrics": {"rows_in": len(dataset), "rows_out": len(data)}}
    check_columns(normalized, dataset)
    out = {"steps": normalized}
    if "defs" in req:
        out = {"defs": {name: {"steps": DEFS[name]} for name in DEFS}, "steps": normalized}
    return {"status": "ok", "normalized": out}


def load_library(req):
    """Validate and normalize the top-level `library` into {ns: {name: steps}}."""
    if "library" not in req or req["library"] is None:
        return {}
    lib = req["library"]
    if not isinstance(lib, dict):
        raise schema_error("'library' must be an object", "library")
    out = {}
    for ns, entry in lib.items():
        npath = "library.%s" % ns
        if ns.strip() == "" or ":" in ns:
            raise schema_error("invalid namespace name %r" % ns, npath)
        if not isinstance(entry, dict):
            raise schema_error("namespace must be an object", npath)
        defs = entry.get("defs")
        if defs is None:
            defs = {}
        if not isinstance(defs, dict):
            raise schema_error("'defs' must be an object", npath + ".defs")
        ns_defs = {}
        for name, d in defs.items():
            dpath = "%s.defs.%s" % (npath, name)
            if name.strip() == "" or ":" in name:
                raise schema_error("invalid definition name %r" % name, dpath)
            if not isinstance(d, dict):
                raise schema_error("definition must be an object", dpath)
            if "steps" not in d:
                raise schema_error("missing required field 'steps'", dpath + ".steps")
            if not isinstance(d["steps"], list):
                raise schema_error("'steps' must be an array", dpath + ".steps")
            ns_defs[name] = [normalize_step(s, "%s.steps[%d]" % (dpath, k))
                             for k, s in enumerate(d["steps"])]
        out[ns] = ns_defs
    return out


def build_segments(compose, library):
    """Resolve compose entries into a list of (steps, params, path_prefix)."""
    segments = []
    for i, entry in enumerate(compose):
        cpath = "compose[%d]" % i
        if not isinstance(entry, dict):
            raise schema_error("compose entry must be an object", cpath)
        has_ref = "ref" in entry
        has_steps = "steps" in entry
        if has_ref and has_steps:
            raise schema_error("compose entry must have either 'ref' or 'steps', not both", cpath)
        if has_ref:
            rpath = cpath + ".ref"
            ref = entry["ref"]
            if not isinstance(ref, str):
                raise schema_error("field 'ref' must be a string", rpath)
            parts = ref.split(":")
            if len(parts) != 2 or parts[0] == "" or parts[1] == "":
                raise schema_error("field 'ref' must have the form 'ns:name'", rpath)
            ns, name = parts
            ppath = cpath + ".params"
            params = entry.get("params")
            if "params" in entry and not isinstance(params, dict):
                raise schema_error("field 'params' must be an object", ppath)
            if params is None:
                params = {}
            if ns not in library:
                raise ETLError("UNKNOWN_NAMESPACE", "unknown namespace '%s'" % ns, rpath)
            if name not in library[ns]:
                raise ETLError("UNKNOWN_LIB_REF",
                               "unknown definition '%s' in namespace '%s'" % (name, ns), rpath)
            segments.append((library[ns][name], dict(params), cpath))
        elif has_steps:
            spath = cpath + ".steps"
            sub = entry["steps"]
            if not isinstance(sub, list):
                raise schema_error("field 'steps' must be an array", spath)
            norm = [normalize_step(s, "%s[%d]" % (spath, k)) for k, s in enumerate(sub)]
            segments.append((norm, {}, cpath))
        else:
            raise schema_error("compose entry requires 'ref' or 'steps'", cpath + ".ref")
    return segments


def iter_calls(steps, prefix):
    for i, step in enumerate(steps):
        path = "%s.steps[%d]" % (prefix, i)
        if step["op"] == "call":
            yield step["name"], path + ".name"
        elif step["op"] == "branch":
            for j, br in enumerate(step["branches"]):
                for item in iter_calls(br["steps"], "%s.branches[%d]" % (path, j)):
                    yield item


def check_recursion(main_steps):
    done = set()

    def visit(name, stack):
        stack.append(name)
        for callee, cpath in iter_calls(DEFS[name], "defs[%s]" % name):
            if callee in stack:
                raise ETLError("RECURSION_FORBIDDEN",
                               "recursive call to '%s' (%s)" % (callee, " -> ".join(stack + [callee])),
                               cpath)
            if callee not in done:
                visit(callee, stack)
        stack.pop()
        done.add(name)

    for callee, _ in iter_calls(main_steps, "pipeline"):
        if callee not in done:
            visit(callee, [])
    for name in DEFS:
        if name not in done:
            visit(name, [])


TRUE_WORDS = {"true", "1", "yes", "on"}
FALSE_WORDS = {"false", "0", "no", "off"}


def parse_args(argv):
    execute_mode = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--execute":
            execute_mode = True
            if i + 1 < len(argv) and argv[i + 1].lower() in TRUE_WORDS | FALSE_WORDS:
                execute_mode = argv[i + 1].lower() in TRUE_WORDS
                i += 1
        elif arg.startswith("--execute="):
            val = arg.split("=", 1)[1].lower()
            execute_mode = val in TRUE_WORDS
        elif arg in ("--no-execute",):
            execute_mode = False
        i += 1
    return execute_mode


def main():
    execute_mode = parse_args(sys.argv[1:])
    raw = sys.stdin.read()
    try:
        result = process(raw, execute_mode)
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
