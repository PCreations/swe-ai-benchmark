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

KEYWORDS = {"and", "or", "not", "true", "false", "null", "True", "False", "None"}
TWO_CHAR_OPS = {">=", "<=", "==", "!=", "&&", "||"}
ONE_CHAR_OPS = {"*", "/", ">", "<", "!"}
# Characters that form (possibly multi-char) operator runs.
OP_RUN_CHARS = set("*/%^&|=<>!~?:@#$")
OP_ALIASES = {"&&": "and", "||": "or", "!": "not"}


class BadOperator(ValueError):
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
                        raise ValueError("invalid parameter access at position %d" % i)
                    tokens.append(("param", key))
                    i = m
                    continue
                raise ValueError("'params' is reserved; use params.<key>")
            if word in ("and", "or", "not"):
                tokens.append(("op", word))
            elif word in KEYWORDS:
                tokens.append(("lit", word))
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
        if c in OP_RUN_CHARS:
            j = i
            while j < n and src[j] in OP_RUN_CHARS:
                j += 1
            run = src[i:j]
            parts = []
            k = 0
            ok = True
            while k < len(run):
                if run[k:k + 2] in TWO_CHAR_OPS:
                    parts.append(run[k:k + 2])
                    k += 2
                elif run[k] in ONE_CHAR_OPS:
                    parts.append(run[k])
                    k += 1
                else:
                    ok = False
                    break
            # Only prefix '!' may follow another operator within a run.
            if not ok or any(p != "!" for p in parts[1:]):
                raise BadOperator("unsupported operator '%s'" % run)
            for p in parts:
                tokens.append(("op", OP_ALIASES.get(p, p)))
            i = j
            continue
        if c in "+-()":
            tokens.append(("op", c))
            i += 1
            continue
        raise ValueError("unexpected character %r at position %d" % (c, i))
    return tokens


class Parser:
    def __init__(self, tokens):
        self.toks = tokens
        self.pos = 0

    def peek(self):
        return self.toks[self.pos] if self.pos < len(self.toks) else None

    def accept(self, *ops):
        t = self.peek()
        if t is not None and t[0] == "op" and t[1] in ops:
            self.pos += 1
            return t
        return None

    def parse(self):
        if not self.toks:
            raise ValueError("empty expression")
        node = self.or_expr()
        if self.pos != len(self.toks):
            raise ValueError("unexpected token %r" % self.peek()[1])
        return node

    def _binary(self, sub, ops):
        node = sub()
        while True:
            t = self.accept(*ops)
            if not t:
                return node
            node = ("bin", t[1], node, sub())

    def or_expr(self):
        return self._binary(self.and_expr, ("or",))

    def and_expr(self):
        return self._binary(self.equality, ("and",))

    def equality(self):
        return self._binary(self.comparison, ("==", "!="))

    def comparison(self):
        return self._binary(self.additive, (">", ">=", "<", "<="))

    def additive(self):
        return self._binary(self.term, ("+", "-"))

    def term(self):
        return self._binary(self.unary, ("*", "/"))

    def unary(self):
        t = self.accept("-", "+", "not")
        if t:
            return ("un", t[1], self.unary())
        return self.primary()

    def primary(self):
        t = self.peek()
        if t is None:
            raise ValueError("unexpected end of expression")
        if t[0] == "param":
            self.pos += 1
            return ("param", t[1])
        if t[0] in ("num", "ident", "str", "lit"):
            self.pos += 1
            kind, text = t
            if kind == "ident":
                return ("ident", text)
            if kind == "num":
                if any(ch in text for ch in ".eE"):
                    return ("const", float(text))
                return ("const", int(text))
            if kind == "str":
                return ("const", decode_string(text))
            return ("const", LITERALS[text])
        if t == ("op", "("):
            self.pos += 1
            node = self.or_expr()
            if not self.accept(")"):
                raise ValueError("missing closing parenthesis")
            return node
        raise ValueError("unexpected token %r" % t[1])


LITERALS = {"true": True, "false": False, "null": None,
            "True": True, "False": False, "None": None}


def decode_string(text):
    if text[0] == '"':
        try:
            return json.loads(text)
        except ValueError:
            pass
    body = text[1:-1]
    out = []
    i = 0
    simple = {"n": "\n", "t": "\t", "r": "\r"}
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body):
            out.append(simple.get(body[i + 1], body[i + 1]))
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def compile_expr(expr, path):
    try:
        return Parser(tokenize(expr)).parse()
    except BadOperator as e:
        raise ETLError("BAD_EXPR", str(e), path)
    except ValueError as e:
        raise ETLError("BAD_EXPR", "invalid expression %r: %s" % (expr, e), path)


def validate_expr(expr, path):
    compile_expr(expr, path)


# ---------------------------------------------------------------------------
# Expression evaluation
# ---------------------------------------------------------------------------

class EvalError(Exception):
    pass


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def truthy(v):
    if v is None:
        return False
    return bool(v)


def same_kind(a, b):
    if is_num(a) and is_num(b):
        return True
    for t in (bool, str, list, dict):
        if isinstance(a, t) and isinstance(b, t):
            return True
    return False


def tidy_num(v):
    if isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            return None
        if v.is_integer() and abs(v) < 2 ** 53:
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
    if kind == "const":
        return node[1]
    if kind == "param":
        return (params or {}).get(node[1])
    if kind == "ident":
        return row.get(node[1])
    if kind == "un":
        op = node[1]
        v = evaluate(node[2], row, params)
        if op == "not":
            return not truthy(v)
        if v is None:
            return None
        if not is_num(v):
            raise EvalError("unary '%s' requires a number, got %s" % (op, type_name(v)))
        return tidy_num(-v if op == "-" else v)
    op = node[1]
    if op == "and":
        return truthy(evaluate(node[2], row, params)) and truthy(evaluate(node[3], row, params))
    if op == "or":
        return truthy(evaluate(node[2], row, params)) or truthy(evaluate(node[3], row, params))
    a = evaluate(node[2], row, params)
    b = evaluate(node[3], row, params)
    if op in ("==", "!=", "<", "<=", ">", ">="):
        if a is None or b is None or not same_kind(a, b):
            return False
        if op == "==":
            return a == b
        if op == "!=":
            return a != b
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
        return None
    return tidy_num(r)


# ---------------------------------------------------------------------------
# Step validation / normalization
# ---------------------------------------------------------------------------

def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def get_trimmed_str(step, field, path):
    if field not in step:
        raise schema_err("missing required field '%s'" % field, path)
    v = step[field]
    if not isinstance(v, str):
        raise schema_err("field '%s' must be a string" % field, path)
    v = v.strip()
    if not v:
        raise schema_err("field '%s' must not be empty" % field, path)
    return v


def check_name(v, desc, path):
    if not isinstance(v, str):
        raise schema_err("%s must be a string" % desc, path)
    if not v.strip():
        raise schema_err("%s must not be empty" % desc, path)


def norm_select(step, base, cols):
    path = base + ".columns"
    if "columns" not in step:
        raise schema_err("select requires 'columns'", path)
    columns = step["columns"]
    if not isinstance(columns, list):
        raise schema_err("'columns' must be an array of strings", path)
    if not columns:
        raise schema_err("'columns' must not be empty", path)
    for j, c in enumerate(columns):
        check_name(c, "column name", path)
    if cols is not None:
        for j, c in enumerate(columns):
            if c not in cols:
                raise ETLError("MISSING_COLUMN", "column '%s' not found" % c,
                               "%s[%d]" % (path, j))
        cols = set(columns)
    return {"columns": list(columns)}, cols


def norm_filter(step, base, cols):
    path = base + ".where"
    where = get_trimmed_str(step, "where", path)
    validate_expr(where, path)
    return {"where": where}, cols


def norm_map(step, base, cols):
    as_ = get_trimmed_str(step, "as", base + ".as")
    expr = get_trimmed_str(step, "expr", base + ".expr")
    validate_expr(expr, base + ".expr")
    if cols is not None:
        cols = set(cols)
        cols.add(as_)
    return {"as": as_, "expr": expr}, cols


def norm_rename(step, base, cols):
    has_pair = "from" in step or "to" in step
    has_mapping = "mapping" in step
    if has_pair and has_mapping:
        raise schema_err("rename accepts either 'from'/'to' or 'mapping', not both",
                         base)
    if has_mapping:
        path = base + ".mapping"
        mapping = step["mapping"]
        if not isinstance(mapping, dict):
            raise schema_err("'mapping' must be an object", path)
        if not mapping:
            raise schema_err("'mapping' must not be empty", path)
        for k, v in mapping.items():
            check_name(k, "mapping key", path)
            check_name(v, "mapping value for '%s'" % k, path)
        mapping = dict(mapping)
        key_paths = {k: path + "." + k for k in mapping}
    elif has_pair:
        src = get_trimmed_str(step, "from", base + ".from")
        dst = get_trimmed_str(step, "to", base + ".to")
        mapping = {src: dst}
        key_paths = {src: base + ".from"}
    else:
        raise schema_err("rename requires 'from'/'to' or 'mapping'", base + ".mapping")
    if cols is not None:
        for k in mapping:
            if k not in cols:
                raise ETLError("MISSING_COLUMN", "column '%s' not found" % k,
                               key_paths[k])
        cols = (set(cols) - set(mapping)) | set(mapping.values())
    return {"mapping": mapping}, cols


def norm_limit(step, base, cols):
    path = base + ".n"
    if "n" not in step:
        raise schema_err("limit requires 'n'", path)
    n = step["n"]
    if isinstance(n, float) and not isinstance(n, bool) and n.is_integer():
        n = int(n)
    if not is_int(n):
        raise schema_err("'n' must be an integer", path)
    if n < 0:
        raise schema_err("'n' must be >= 0", path)
    return {"n": n}, cols


def norm_branch(step, base, cols):
    path = base + ".branches"
    if "branches" not in step:
        raise schema_err("branch requires 'branches'", path)
    branches = step["branches"]
    if not isinstance(branches, list):
        raise schema_err("'branches' must be an array", path)
    if not branches:
        raise ETLError("MALFORMED_STEP", "'branches' must not be empty", path)

    # Shape checks first.
    whens = []
    for j, br in enumerate(branches):
        bpath = "%s[%d]" % (path, j)
        if not isinstance(br, dict):
            raise schema_err("branch must be an object", bpath)
        if "id" in br and br["id"] is not None and not isinstance(br["id"], str):
            raise schema_err("branch 'id' must be a string", bpath + ".id")
        when = get_trimmed_str(br, "when", bpath + ".when")
        if "steps" not in br:
            raise schema_err("branch is missing 'steps'", bpath + ".steps")
        if not isinstance(br["steps"], list):
            raise schema_err("branch 'steps' must be an array", bpath + ".steps")
        whens.append("otherwise" if when.lower() == "otherwise" else when)

    # Otherwise placement.
    other_idx = [j for j, w in enumerate(whens) if w == "otherwise"]
    if len(other_idx) > 1:
        raise ETLError("MALFORMED_STEP", "at most one 'otherwise' branch allowed", path)
    if other_idx and other_idx[0] != len(whens) - 1:
        raise ETLError("MALFORMED_STEP", "'otherwise' branch must be last", path)

    # Merge.
    mpath = base + ".merge"
    strategy = "concat"
    if "merge" in step and step["merge"] is not None:
        merge = step["merge"]
        if not isinstance(merge, dict):
            raise schema_err("'merge' must be an object", mpath)
        if "strategy" in merge and merge["strategy"] is not None:
            st = merge["strategy"]
            if not isinstance(st, str):
                raise schema_err("'merge.strategy' must be a string", mpath + ".strategy")
            st = st.strip().lower()
            if st != "concat":
                raise schema_err("unsupported merge strategy '%s'" % merge["strategy"],
                                 mpath + ".strategy")
            strategy = st

    out_branches = []
    out_cols = None if cols is None else set()
    for j, br in enumerate(branches):
        bpath = "%s[%d]" % (path, j)
        when = whens[j]
        if when != "otherwise":
            validate_expr(when, bpath + ".when")
        sub, bcols = normalize_steps(br["steps"], bpath + ".steps",
                                     None if cols is None else set(cols))
        if out_cols is not None and bcols is not None:
            out_cols |= bcols
        nb = {}
        if br.get("id") is not None:
            nb["id"] = br["id"]
        nb["when"] = when
        nb["steps"] = sub
        out_branches.append(nb)
    return {"branches": out_branches, "merge": {"strategy": strategy}}, out_cols


NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Normalization context: available definitions and the active call stack.
CTX = {"defs": {}, "stack": []}


def check_param_value(v, path):
    if isinstance(v, dict):
        raise schema_err("parameter values must not be objects", path)
    if isinstance(v, list):
        for j, item in enumerate(v):
            check_param_value(item, "%s[%d]" % (path, j))


def norm_call(step, base, cols):
    npath = base + ".name"
    if "name" not in step:
        raise schema_err("call requires 'name'", npath)
    name = step["name"]
    if not isinstance(name, str):
        raise schema_err("'name' must be a string", npath)
    name = name.strip()
    if not NAME_RE.match(name):
        raise schema_err("invalid definition name '%s'" % step["name"], npath)
    ppath = base + ".params"
    params = step.get("params")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        raise schema_err("'params' must be an object", ppath)
    for k, v in params.items():
        check_param_value(v, ppath + "." + k)
    defs = CTX["defs"]
    if name not in defs:
        raise ETLError("UNKNOWN_DEF", "definition '%s' not found" % name, npath)
    if name in CTX["stack"]:
        raise ETLError("RECURSION_FORBIDDEN",
                       "recursive call to '%s' detected" % name, npath)
    CTX["stack"].append(name)
    try:
        _, cols = normalize_steps(defs[name]["steps"], "defs[%s].steps" % name, cols)
    finally:
        CTX["stack"].pop()
    return {"name": name, "params": dict(params)}, cols


OPS = {
    "call": norm_call,
    "select": norm_select,
    "filter": norm_filter,
    "map": norm_map,
    "rename": norm_rename,
    "limit": norm_limit,
    "branch": norm_branch,
}


def normalize_step(step, base, cols):
    if not isinstance(step, dict):
        raise schema_err("step must be an object", base)
    if "op" not in step:
        raise schema_err("step is missing 'op'", base + ".op")
    op = step["op"]
    if not isinstance(op, str):
        raise schema_err("'op' must be a string", base + ".op")
    op = op.strip().lower()
    if not op:
        raise schema_err("'op' must not be empty", base + ".op")
    if op not in OPS:
        raise ETLError("UNKNOWN_OP", "unsupported op '%s'" % op, base + ".op")
    fields, cols = OPS[op](step, base, cols)
    out = {"op": op}
    for k in sorted(fields):
        out[k] = fields[k]
    return out, cols


def normalize_steps(steps, base, cols):
    normalized = []
    for i, step in enumerate(steps):
        out, cols = normalize_step(step, "%s[%d]" % (base, i), cols)
        normalized.append(out)
    return normalized, cols


def process(req, execute=False):
    if not isinstance(req, dict):
        raise schema_err("request must be a JSON object", "")
    if "compose" in req and req["compose"] is not None:
        return process_compose(req, execute)
    if "pipeline" not in req:
        raise schema_err("missing 'pipeline'", "pipeline")
    pipeline = req["pipeline"]
    if not isinstance(pipeline, dict):
        raise schema_err("'pipeline' must be an object", "pipeline")
    if "steps" not in pipeline:
        raise schema_err("missing 'steps'", "pipeline.steps")
    steps = pipeline["steps"]
    if not isinstance(steps, list):
        raise schema_err("'steps' must be an array", "pipeline.steps")
    if "dataset" not in req:
        raise schema_err("missing 'dataset'", "dataset")
    dataset = req["dataset"]
    if not isinstance(dataset, list):
        raise schema_err("'dataset' must be an array", "dataset")
    for i, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_err("dataset rows must be objects", "dataset[%d]" % i)

    defs = parse_defs(req)
    CTX["defs"] = defs
    CTX["stack"] = []

    if execute:
        return run_pipeline(steps, dataset)

    # Column tracking only possible when the dataset provides rows.
    cols = None
    if dataset:
        cols = set()
        for row in dataset:
            cols.update(row.keys())

    normalized, _ = normalize_steps(steps, "pipeline.steps", cols)
    validate_all_defs(defs)
    return {"status": "ok", "normalized": {"steps": normalized}}


def check_dataset(req):
    if "dataset" not in req:
        raise schema_err("missing 'dataset'", "dataset")
    dataset = req["dataset"]
    if not isinstance(dataset, list):
        raise schema_err("'dataset' must be an array", "dataset")
    for i, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_err("dataset rows must be objects", "dataset[%d]" % i)
    return dataset


def parse_library(req):
    lib = req.get("library")
    if lib is None:
        return {}
    if not isinstance(lib, dict):
        raise schema_err("'library' must be an object", "library")
    for ns, entry in lib.items():
        npath = "library.%s" % ns
        if not isinstance(entry, dict):
            raise schema_err("namespace must be an object", npath)
        defs = entry.get("defs")
        if defs is None:
            defs = {}
        if not isinstance(defs, dict):
            raise schema_err("'defs' must be an object", npath + ".defs")
        for name, d in defs.items():
            dpath = "%s.defs.%s" % (npath, name)
            if not isinstance(d, dict):
                raise schema_err("library definition must be an object", dpath)
            if "steps" not in d:
                raise schema_err("library definition is missing 'steps'",
                                 dpath + ".steps")
            if not isinstance(d["steps"], list):
                raise schema_err("library definition 'steps' must be an array",
                                 dpath + ".steps")
    return lib


def resolve_compose(req, lib):
    """Return a list of (raw_steps, base_path, params) segments."""
    if "pipeline" in req and req["pipeline"] is not None:
        raise schema_err("'compose' and 'pipeline' are mutually exclusive",
                         "compose")
    compose = req["compose"]
    if not isinstance(compose, list):
        raise schema_err("'compose' must be an array", "compose")
    segments = []
    for i, item in enumerate(compose):
        ipath = "compose[%d]" % i
        if not isinstance(item, dict):
            raise schema_err("compose entry must be an object", ipath)
        has_ref = "ref" in item
        has_steps = "steps" in item
        if has_ref and has_steps:
            raise schema_err("compose entry must have either 'ref' or 'steps', "
                             "not both", ipath)
        if has_steps:
            steps = item["steps"]
            if not isinstance(steps, list):
                raise schema_err("'steps' must be an array", ipath + ".steps")
            segments.append((steps, ipath + ".steps", {}))
            continue
        if not has_ref:
            raise schema_err("compose entry requires 'ref' or 'steps'",
                             ipath + ".ref")
        rpath = ipath + ".ref"
        ref = item["ref"]
        if not isinstance(ref, str):
            raise schema_err("'ref' must be a string", rpath)
        parts = ref.strip().split(":")
        if len(parts) != 2 or not parts[0].strip() or not parts[1].strip():
            raise schema_err("invalid reference '%s' (expected 'ns:name')" % ref,
                             rpath)
        ns, name = parts[0].strip(), parts[1].strip()
        ppath = ipath + ".params"
        params = item.get("params")
        if params is None:
            params = {}
        if not isinstance(params, dict):
            raise schema_err("'params' must be an object", ppath)
        if ns not in lib:
            raise ETLError("UNKNOWN_NAMESPACE",
                           "namespace '%s' not found in library" % ns, rpath)
        defs = lib[ns].get("defs") or {}
        if name not in defs:
            raise ETLError("UNKNOWN_LIB_REF",
                           "definition '%s' not found in namespace '%s'" % (name, ns),
                           rpath)
        segments.append((defs[name]["steps"],
                         "library.%s.defs.%s.steps" % (ns, name), dict(params)))
    return segments


def validate_library(lib):
    for ns, entry in lib.items():
        for name, d in (entry.get("defs") or {}).items():
            normalize_steps(d["steps"], "library.%s.defs.%s.steps" % (ns, name), None)


def process_compose(req, execute):
    dataset = check_dataset(req)
    lib = parse_library(req)
    defs = parse_defs(req)
    CTX["defs"] = defs
    CTX["stack"] = []
    segments = resolve_compose(req, lib)

    if execute:
        plans = []
        for steps, base, params in segments:
            normalized, _ = normalize_steps(steps, base, None)
            plans.append((build_plan(steps, normalized, base), params))
        validate_library(lib)
        validate_all_defs(defs)
        rows = [dict(r) for r in dataset]
        for plan, params in plans:
            rows = run_plan(plan, rows, params)
        return {
            "status": "ok",
            "data": rows,
            "metrics": {"rows_in": len(dataset), "rows_out": len(rows)},
        }

    cols = None
    if dataset:
        cols = set()
        for row in dataset:
            cols.update(row.keys())
    out = []
    for steps, base, _params in segments:
        normalized, cols = normalize_steps(steps, base, cols)
        out.extend(normalized)
    validate_library(lib)
    validate_all_defs(defs)
    return {"status": "ok", "normalized": {"steps": out}}


def parse_defs(req):
    if "defs" not in req or req["defs"] is None:
        return {}
    defs = req["defs"]
    if not isinstance(defs, dict):
        raise schema_err("'defs' must be an object", "defs")
    for name, d in defs.items():
        dpath = "defs[%s]" % name
        if not NAME_RE.match(name):
            raise schema_err("invalid definition name '%s'" % name, dpath)
        if not isinstance(d, dict):
            raise schema_err("definition must be an object", dpath)
        if "steps" not in d:
            raise schema_err("definition is missing 'steps'", dpath + ".steps")
        if not isinstance(d["steps"], list):
            raise schema_err("definition 'steps' must be an array", dpath + ".steps")
    return defs


def validate_all_defs(defs):
    """Validate every definition (including unused ones) without column info."""
    for name, d in defs.items():
        CTX["stack"] = [name]
        try:
            normalize_steps(d["steps"], "defs[%s].steps" % name, None)
        finally:
            CTX["stack"] = []


def build_plan(raw_steps, norm_steps, base):
    """Attach compiled ASTs / paths to normalized steps, recursively."""
    plan = []
    for i, (raw, out) in enumerate(zip(raw_steps, norm_steps)):
        sbase = "%s[%d]" % (base, i)
        st = dict(out)
        if st["op"] == "filter":
            st["_ast"] = compile_expr(st["where"], sbase + ".where")
        elif st["op"] == "map":
            st["_ast"] = compile_expr(st["expr"], sbase + ".expr")
        elif st["op"] == "rename":
            if "mapping" in raw:
                st["_paths"] = {k: sbase + ".mapping." + k for k in st["mapping"]}
            else:
                st["_paths"] = {k: sbase + ".from" for k in st["mapping"]}
        elif st["op"] == "branch":
            brs = []
            for j, (rbr, nbr) in enumerate(zip(raw["branches"], st["branches"])):
                bpath = "%s.branches[%d]" % (sbase, j)
                ast = None
                if nbr["when"] != "otherwise":
                    ast = compile_expr(nbr["when"], bpath + ".when")
                brs.append({
                    "_ast": ast,
                    "_path": bpath,
                    "_plan": build_plan(rbr["steps"], nbr["steps"], bpath + ".steps"),
                })
            st["_branches"] = brs
        elif st["op"] == "call":
            name = st["name"]
            d = CTX["defs"][name]["steps"]
            dbase = "defs[%s].steps" % name
            dnorm, _ = normalize_steps(d, dbase, None)
            st["_plan"] = build_plan(d, dnorm, dbase)
        plan.append((sbase, st))
    return plan


def run_plan(plan, rows, params=None):
    for base, st in plan:
        try:
            rows = apply_step(st, base, rows, params)
        except ETLError:
            raise
        except EvalError as e:
            raise ETLError("EXECUTION_FAILED", str(e),
                           base + (".where" if st["op"] == "filter" else ".expr"))
        except Exception as e:  # safety net
            raise ETLError("EXECUTION_FAILED", "step failed: %s" % e, base)
    return rows


def run_pipeline(steps, dataset):
    # Validate/normalize every step up front (no column tracking; columns are
    # checked per row during execution).
    normalized, _ = normalize_steps(steps, "pipeline.steps", None)
    validate_all_defs(CTX["defs"])
    plan = build_plan(steps, normalized, "pipeline.steps")
    rows = run_plan(plan, [dict(r) for r in dataset])
    return {
        "status": "ok",
        "data": rows,
        "metrics": {"rows_in": len(dataset), "rows_out": len(rows)},
    }


def apply_branch(st, base, rows, params=None):
    branches = st["_branches"]
    buckets = [[] for _ in branches]
    for row in rows:
        for j, br in enumerate(branches):
            if br["_ast"] is None:
                buckets[j].append(row)
                break
            try:
                hit = truthy(evaluate(br["_ast"], row, params))
            except EvalError as e:
                raise ETLError("EXECUTION_FAILED", str(e), br["_path"] + ".when")
            if hit:
                buckets[j].append(row)
                break
    out = []
    for br, bucket in zip(branches, buckets):
        out.extend(run_plan(br["_plan"], bucket, params))
    return out


def apply_step(st, base, rows, params=None):
    op = st["op"]
    if op == "call":
        return run_plan(st["_plan"], rows, st["params"])
    if op == "branch":
        return apply_branch(st, base, rows, params)
    if op == "select":
        cols = st["columns"]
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
        return out
    if op == "filter":
        ast = st["_ast"]
        return [row for row in rows if truthy(evaluate(ast, row, params))]
    if op == "map":
        ast = st["_ast"]
        name = st["as"]
        out = []
        for row in rows:
            new = dict(row)
            new[name] = evaluate(ast, row, params)
            out.append(new)
        return out
    if op == "rename":
        mapping = st["mapping"]
        paths = st["_paths"]
        out = []
        for row in rows:
            final = {}
            for src_col, dst in mapping.items():
                if src_col not in row:
                    raise ETLError("MISSING_COLUMN",
                                   "column '%s' not found in row" % src_col,
                                   paths[src_col])
                final[dst] = row[src_col]
            new = {}
            for k, v in row.items():
                if k in mapping:
                    dst = mapping[k]
                    if dst not in new:
                        new[dst] = final[dst]
                elif k in final:
                    if k not in new:
                        new[k] = final[k]
                elif k not in new:
                    new[k] = v
            out.append(new)
        return out
    if op == "limit":
        return rows[:st["n"]]
    raise ETLError("EXECUTION_FAILED", "unsupported op '%s'" % op, base + ".op")


TRUE_WORDS = ("true", "1", "yes", "on")
FALSE_WORDS = ("false", "0", "no", "off")


def parse_execute_flag(argv):
    execute = False
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--execute":
            nxt = argv[i + 1].lower() if i + 1 < len(argv) else None
            if nxt in TRUE_WORDS or nxt in FALSE_WORDS:
                execute = nxt in TRUE_WORDS
                i += 1
            else:
                execute = True
        elif a.startswith("--execute="):
            execute = a.split("=", 1)[1].strip().lower() in TRUE_WORDS + ("",)
        i += 1
    return execute


def emit(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False))
    sys.stdout.write("\n")
    sys.stdout.flush()


def main():
    raw = sys.stdin.read()
    try:
        try:
            req = json.loads(raw)
        except ValueError as e:
            raise schema_err("invalid JSON input: %s" % e, "")
        result = process(req, execute=parse_execute_flag(sys.argv[1:]))
    except ETLError as e:
        emit({
            "status": "error",
            "error_code": e.code,
            "message": "ETL_ERROR: " + e.message,
            "path": e.path,
        })
        return 1
    emit(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
