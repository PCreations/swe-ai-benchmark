#!/usr/bin/env python3
"""ETL pipeline specification parser / normalizer and executor.

Without flags the normalized pipeline is returned; with `--execute` the
pipeline is run over `dataset` and `data` + `metrics` are returned.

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


def schema_error(message, path):
    return ETLError("SCHEMA_VALIDATION_FAILED", message, path)


# ---------------------------------------------------------------------------
# Expression language: tokenizer, parser (to AST) and evaluator
# ---------------------------------------------------------------------------

KEYWORDS = {"and": "&&", "or": "||", "not": "!"}
LITERAL_WORDS = {"true": True, "false": False, "null": None, "none": None}
OP_CHARS = set("+-*/<>=!&|^%~")
TWO_CHAR_OPS = {">=", "<=", "==", "!=", "&&", "||"}
ONE_CHAR_OPS = {"+", "-", "*", "/", ">", "<", "!"}
PREFIX_OPS = {"-", "!"}
COMPARISON_OPS = {">", ">=", "<", "<=", "==", "!="}


class ExprSyntaxError(Exception):
    pass


def split_operator_run(run):
    """Split a run of operator characters into known operators.

    Only the first operator of a run may be binary; any following ones must
    be prefix operators (e.g. `a*-b`, `a==!b`). Otherwise the whole run is
    reported as an unsupported operator.
    """
    ops = []
    i = 0
    while i < len(run):
        if run[i:i + 2] in TWO_CHAR_OPS:
            ops.append(run[i:i + 2])
            i += 2
        elif run[i] in ONE_CHAR_OPS:
            ops.append(run[i])
            i += 1
        else:
            raise ExprSyntaxError("unsupported operator '%s'" % run)
    for op in ops[1:]:
        if op not in PREFIX_OPS:
            raise ExprSyntaxError("unsupported operator '%s'" % run)
    return ops


def tokenize(text):
    tokens = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
            continue
        if c.isdigit() or (c == "." and i + 1 < n and text[i + 1].isdigit()):
            j = i
            seen_dot = False
            while j < n and (text[j].isdigit() or (text[j] == "." and not seen_dot)):
                if text[j] == ".":
                    seen_dot = True
                j += 1
            if j < n and (text[j].isalpha() or text[j] == "_"):
                raise ExprSyntaxError("invalid number literal at position %d" % i)
            raw = text[i:j]
            tokens.append(("lit", float(raw) if seen_dot else int(raw)))
            i = j
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (text[j].isalnum() or text[j] == "_"):
                j += 1
            word = text[i:j]
            low = word.lower()
            if word == "params":
                if j < n and text[j] == ".":
                    k = j + 1
                    if k < n and (text[k].isalpha() or text[k] == "_"):
                        m = k
                        while m < n and (text[m].isalnum() or text[m] == "_"):
                            m += 1
                        tokens.append(("param", text[k:m]))
                        i = m
                        continue
                    raise ExprSyntaxError("expected parameter name after 'params.'")
                raise ExprSyntaxError("'params' is reserved; use params.<key>")
            if low in KEYWORDS:
                tokens.append(("op", KEYWORDS[low]))
            elif low in LITERAL_WORDS:
                tokens.append(("lit", LITERAL_WORDS[low]))
            else:
                tokens.append(("ident", word))
            i = j
            continue
        if c in ("'", '"'):
            j = i + 1
            chars = []
            while j < n and text[j] != c:
                if text[j] == "\\" and j + 1 < n:
                    j += 1
                    esc = text[j]
                    chars.append({"n": "\n", "t": "\t", "r": "\r"}.get(esc, esc))
                else:
                    chars.append(text[j])
                j += 1
            if j >= n:
                raise ExprSyntaxError("unterminated string literal")
            tokens.append(("lit", "".join(chars)))
            i = j + 1
            continue
        if c in "()":
            tokens.append(("op", c))
            i += 1
            continue
        if c in OP_CHARS:
            j = i
            while j < n and text[j] in OP_CHARS:
                j += 1
            for op in split_operator_run(text[i:j]):
                tokens.append(("op", op))
            i = j
            continue
        raise ExprSyntaxError("unexpected character %r at position %d" % (c, i))
    return tokens


class Parser:
    """Recursive-descent parser producing a tuple-based AST.

    Nodes: ("lit", value), ("ident", name), ("unary", op, x),
    ("binary", op, left, right).
    """

    def __init__(self, tokens):
        self.tokens = tokens
        self.pos = 0

    def peek(self):
        if self.pos < len(self.tokens):
            return self.tokens[self.pos]
        return None

    def accept_op(self, *ops):
        tok = self.peek()
        if tok is not None and tok[0] == "op" and tok[1] in ops:
            self.pos += 1
            return tok[1]
        return None

    def parse(self):
        if not self.tokens:
            raise ExprSyntaxError("empty expression")
        node = self.parse_or()
        if self.peek() is not None:
            raise ExprSyntaxError("unexpected token %r" % (self.peek()[1],))
        return node

    def parse_or(self):
        node = self.parse_and()
        while self.accept_op("||"):
            node = ("binary", "||", node, self.parse_and())
        return node

    def parse_and(self):
        node = self.parse_not()
        while self.accept_op("&&"):
            node = ("binary", "&&", node, self.parse_not())
        return node

    def parse_not(self):
        if self.accept_op("!"):
            return ("unary", "!", self.parse_not())
        return self.parse_comparison()

    def parse_comparison(self):
        node = self.parse_additive()
        while True:
            op = self.accept_op(*COMPARISON_OPS)
            if op is None:
                return node
            node = ("binary", op, node, self.parse_additive())

    def parse_additive(self):
        node = self.parse_multiplicative()
        while True:
            op = self.accept_op("+", "-")
            if op is None:
                return node
            node = ("binary", op, node, self.parse_multiplicative())

    def parse_multiplicative(self):
        node = self.parse_unary()
        while True:
            op = self.accept_op("*", "/")
            if op is None:
                return node
            node = ("binary", op, node, self.parse_unary())

    def parse_unary(self):
        op = self.accept_op("-", "!")
        if op is not None:
            return ("unary", op, self.parse_unary())
        return self.parse_primary()

    def parse_primary(self):
        tok = self.peek()
        if tok is None:
            raise ExprSyntaxError("unexpected end of expression")
        if tok[0] in ("lit", "ident", "param"):
            self.pos += 1
            return tok
        if tok == ("op", "("):
            self.pos += 1
            node = self.parse_or()
            if not self.accept_op(")"):
                raise ExprSyntaxError("missing closing parenthesis")
            return node
        raise ExprSyntaxError("unexpected token %r" % (tok[1],))


def parse_expression(text):
    return Parser(tokenize(text)).parse()


def validate_expression(text):
    parse_expression(text)


class ExprEvalError(Exception):
    pass


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def truthy(v):
    return v is not None and v is not False and v != 0 and v != ""


def same_type(a, b):
    if is_number(a) and is_number(b):
        return True
    return type(a) is type(b)


def evaluate(node, row, params=None):
    kind = node[0]
    if kind == "lit":
        return node[1]
    if kind == "param":
        return (params or {}).get(node[1])
    if kind == "ident":
        return row.get(node[1])
    if kind == "unary":
        op, operand = node[1], evaluate(node[2], row, params)
        if op == "!":
            return not truthy(operand)
        if operand is None:
            return None
        if not is_number(operand):
            raise ExprEvalError("cannot negate non-numeric value")
        return -operand
    op = node[1]
    if op == "&&":
        return truthy(evaluate(node[2], row, params)) and truthy(evaluate(node[3], row, params))
    if op == "||":
        return truthy(evaluate(node[2], row, params)) or truthy(evaluate(node[3], row, params))
    left = evaluate(node[2], row, params)
    right = evaluate(node[3], row, params)
    if op in COMPARISON_OPS:
        if left is None or right is None or not same_type(left, right):
            return False
        if op == "==":
            return left == right
        if op == "!=":
            return left != right
        if not (is_number(left) or isinstance(left, str)):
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
    if not (is_number(left) and is_number(right)):
        raise ExprEvalError("operator '%s' requires numeric operands" % op)
    if op == "+":
        return left + right
    if op == "-":
        return left - right
    if op == "*":
        return left * right
    if right == 0:
        return None
    return left / right


# ---------------------------------------------------------------------------
# Step normalization
# ---------------------------------------------------------------------------

def require_nonblank_string(step, field, base):
    path = "%s.%s" % (base, field)
    if field not in step:
        raise schema_error("missing required field '%s'" % field, path)
    value = step[field]
    if not isinstance(value, str):
        raise schema_error("field '%s' must be a string" % field, path)
    trimmed = value.strip()
    if not trimmed:
        raise schema_error("field '%s' must not be empty" % field, path)
    return trimmed


def require_expression(step, field, base):
    expr = require_nonblank_string(step, field, base)
    try:
        validate_expression(expr)
    except ExprSyntaxError as exc:
        raise ETLError("BAD_EXPR", str(exc),
                       "%s.%s" % (base, field))
    return expr


def norm_select(step, base):
    path = base + ".columns"
    if "columns" not in step:
        raise schema_error("missing required field 'columns'", path)
    cols = step["columns"]
    if not isinstance(cols, list):
        raise schema_error("field 'columns' must be an array of strings", path)
    for j, col in enumerate(cols):
        if not isinstance(col, str):
            raise schema_error("column names must be strings", "%s[%d]" % (path, j))
        if not col.strip():
            raise schema_error("column names must not be empty", "%s[%d]" % (path, j))
    return {"columns": list(cols)}


def norm_filter(step, base):
    return {"where": require_expression(step, "where", base)}


def norm_map(step, base):
    as_ = require_nonblank_string(step, "as", base)
    expr = require_expression(step, "expr", base)
    return {"as": as_, "expr": expr}


def norm_rename(step, base):
    if "mapping" in step:
        path = base + ".mapping"
        mapping = step["mapping"]
        if not isinstance(mapping, dict):
            raise schema_error("field 'mapping' must be an object", path)
        for k, v in mapping.items():
            if not k.strip():
                raise schema_error("mapping keys must not be empty", path)
            if not isinstance(v, str):
                raise schema_error("mapping values must be strings", "%s.%s" % (path, k))
            if not v.strip():
                raise schema_error("mapping values must not be empty", "%s.%s" % (path, k))
        return {"mapping": dict(mapping)}
    if "from" in step or "to" in step:
        src = require_nonblank_string(step, "from", base)
        dst = require_nonblank_string(step, "to", base)
        return {"mapping": {src: dst}}
    raise schema_error("rename requires 'mapping' or 'from'/'to'", base + ".mapping")


def norm_limit(step, base):
    path = base + ".n"
    if "n" not in step:
        raise schema_error("missing required field 'n'", path)
    n = step["n"]
    if isinstance(n, bool) or not isinstance(n, int):
        raise schema_error("field 'n' must be an integer", path)
    if n < 0:
        raise schema_error("field 'n' must be >= 0", path)
    return {"n": n}


OPS = {
    "select": norm_select,
    "filter": norm_filter,
    "map": norm_map,
    "rename": norm_rename,
    "limit": norm_limit,
}


def norm_branch(step, base, ctx):
    path = base + ".branches"
    if "branches" not in step:
        raise schema_error("missing required field 'branches'", path)
    branches = step["branches"]
    if not isinstance(branches, list):
        raise schema_error("field 'branches' must be an array", path)
    if not branches:
        raise ETLError("MALFORMED_STEP", "field 'branches' must not be empty", path)
    shaped = []
    for j, br in enumerate(branches):
        bpath = "%s[%d]" % (path, j)
        if not isinstance(br, dict):
            raise schema_error("branch must be an object", bpath)
        out = {}
        if "id" in br and br["id"] is not None:
            if not isinstance(br["id"], str):
                raise schema_error("field 'id' must be a string", bpath + ".id")
            out["id"] = br["id"]
        when = require_nonblank_string(br, "when", bpath)
        if when.lower() == "otherwise":
            when = "otherwise"
        out["when"] = when
        if "steps" not in br:
            raise schema_error("missing required field 'steps'", bpath + ".steps")
        if not isinstance(br["steps"], list):
            raise schema_error("field 'steps' must be an array", bpath + ".steps")
        shaped.append(out)
    otherwise = [j for j, b in enumerate(shaped) if b["when"] == "otherwise"]
    if len(otherwise) > 1:
        raise ETLError("MALFORMED_STEP", "at most one 'otherwise' branch allowed", path)
    if otherwise and otherwise[0] != len(shaped) - 1:
        raise ETLError("MALFORMED_STEP", "'otherwise' branch must be last", path)
    for j, (br, out) in enumerate(zip(branches, shaped)):
        bpath = "%s[%d]" % (path, j)
        if out["when"] != "otherwise":
            try:
                validate_expression(out["when"])
            except ExprSyntaxError as exc:
                raise ETLError("BAD_EXPR", str(exc), bpath + ".when")
        out["steps"] = [normalize_step(sub, "%s.steps[%d]" % (bpath, k), ctx)
                        for k, sub in enumerate(br["steps"])]
    merge = step.get("merge")
    if merge is None:
        strategy = "concat"
    else:
        if not isinstance(merge, dict):
            raise schema_error("field 'merge' must be an object", base + ".merge")
        strategy = merge.get("strategy", "concat")
        if not isinstance(strategy, str):
            raise schema_error("field 'strategy' must be a string", base + ".merge.strategy")
        strategy = strategy.strip().lower()
        if strategy != "concat":
            raise schema_error("unsupported merge strategy '%s'" % strategy,
                               base + ".merge.strategy")
    return {"branches": shaped, "merge": {"strategy": strategy}}


OPS["branch"] = norm_branch

NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class Context:
    """Holds the top-level `defs` and the normalized definitions."""

    def __init__(self, defs):
        self.defs = defs          # name -> raw steps list
        self.normalized = {}      # name -> normalized steps list
        self.stack = []           # names of defs currently being normalized


def parse_defs(request):
    defs = request.get("defs")
    if defs is None:
        return {}
    if not isinstance(defs, dict):
        raise schema_error("'defs' must be an object", "defs")
    out = {}
    for name, body in defs.items():
        path = "defs[%s]" % name
        if not isinstance(body, dict):
            raise schema_error("definition must be an object", path)
        if "steps" not in body:
            raise schema_error("missing required field 'steps'", path + ".steps")
        if not isinstance(body["steps"], list):
            raise schema_error("field 'steps' must be an array", path + ".steps")
        out[name] = body["steps"]
    return out


def is_scalar(v):
    return v is None or isinstance(v, (str, bool, int, float))


def parse_params(step, base):
    params = step.get("params")
    if params is None:
        params = {}
    ppath = base + ".params"
    if not isinstance(params, dict):
        raise schema_error("field 'params' must be an object", ppath)
    for key, value in params.items():
        vpath = "%s.%s" % (ppath, key)
        if isinstance(value, list):
            for j, item in enumerate(value):
                if not is_scalar(item):
                    raise schema_error("array parameter values must contain scalars",
                                       "%s[%d]" % (vpath, j))
        elif not is_scalar(value):
            raise schema_error("parameter values must be scalars or arrays", vpath)
    return params


def norm_call(step, base, ctx):
    path = base + ".name"
    if "name" not in step:
        raise schema_error("missing required field 'name'", path)
    name = step["name"]
    if not isinstance(name, str):
        raise schema_error("field 'name' must be a string", path)
    if not NAME_RE.match(name):
        raise schema_error("invalid definition name '%s'" % name, path)
    params = parse_params(step, base)
    if ctx is None or name not in ctx.defs:
        raise ETLError("UNKNOWN_DEF", "unknown definition '%s'" % name, path)
    if name in ctx.stack:
        raise ETLError("RECURSION_FORBIDDEN",
                       "recursive call to definition '%s'" % name, path)
    if name not in ctx.normalized:
        ctx.stack.append(name)
        prefix = "defs[%s]" % name
        ctx.normalized[name] = [
            normalize_step(sub, "%s.steps[%d]" % (prefix, k), ctx)
            for k, sub in enumerate(ctx.defs[name])]
        ctx.stack.pop()
    return {"name": name, "params": dict(params)}


OPS["call"] = norm_call
CTX_OPS = {"branch", "call"}


def normalize_step(step, base, ctx=None):
    if not isinstance(step, dict):
        raise schema_error("step must be an object", base)
    if "op" not in step:
        raise schema_error("missing required field 'op'", base + ".op")
    op = step["op"]
    if not isinstance(op, str):
        raise schema_error("field 'op' must be a string", base + ".op")
    op = op.strip().lower()
    if not op:
        raise schema_error("field 'op' must not be empty", base + ".op")
    handler = OPS.get(op)
    if handler is None:
        raise ETLError("UNKNOWN_OP", "unsupported op '%s'" % op, base + ".op")
    fields = handler(step, base, ctx) if op in CTX_OPS else handler(step, base)
    out = {"op": op}
    for key in sorted(fields):
        out[key] = fields[key]
    return out


def track_columns(norm, step, base, known, ctx=None):
    """Update the known column set after a normalized step.

    Raises MISSING_COLUMN when a rename references a column that is known
    not to exist. `known` is None when the column set is not determined.
    """
    op = norm["op"]
    if op == "branch":
        result = set()
        for j, br in enumerate(norm["branches"]):
            bpath = "%s.branches[%d]" % (base, j)
            sub_known = None if known is None else set(known)
            for k, sub in enumerate(br["steps"]):
                sub_known = track_columns(sub, step["branches"][j]["steps"][k],
                                          "%s.steps[%d]" % (bpath, k), sub_known, ctx)
            if sub_known is None:
                result = None
            elif result is not None:
                result |= sub_known
        return result
    if op == "call":
        name = norm["name"]
        raw_steps = ctx.defs[name]
        for k, sub in enumerate(ctx.normalized[name]):
            known = track_columns(sub, raw_steps[k],
                                  "defs[%s].steps[%d]" % (name, k), known, ctx)
        return known
    if op == "select":
        return set(norm["columns"])
    if known is None:
        return None
    if op == "map":
        return known | {norm["as"]}
    if op == "rename":
        mapping = norm["mapping"]
        uses_from = "mapping" not in step
        for src in mapping:
            if src not in known:
                if uses_from:
                    path = base + ".from"
                else:
                    path = "%s.mapping.%s" % (base, src)
                raise ETLError("MISSING_COLUMN",
                               "rename source column '%s' does not exist" % src,
                               path)
        result = known - set(mapping)
        result.update(mapping.values())
        return result
    return known


def parse_dataset(request):
    if "dataset" not in request:
        raise schema_error("missing required field 'dataset'", "dataset")
    dataset = request["dataset"]
    if not isinstance(dataset, list):
        raise schema_error("'dataset' must be an array", "dataset")
    for j, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_error("dataset rows must be objects", "dataset[%d]" % j)
    return dataset


def initial_known(dataset):
    """Track the set of available columns when it is known: from the dataset
    rows (if any), or once a `select` step has fixed the column set."""
    if not dataset:
        return None
    known = set()
    for row in dataset:
        known.update(row.keys())
    return known


def parse_library(request):
    library = request.get("library")
    if library is None:
        return {}
    if not isinstance(library, dict):
        raise schema_error("'library' must be an object", "library")
    out = {}
    for ns, body in library.items():
        npath = "library[%s]" % ns
        if not isinstance(body, dict):
            raise schema_error("namespace must be an object", npath)
        defs = body.get("defs", {})
        if not isinstance(defs, dict):
            raise schema_error("field 'defs' must be an object", npath + ".defs")
        entries = {}
        for name, d in defs.items():
            dpath = "%s.defs[%s]" % (npath, name)
            if not isinstance(d, dict):
                raise schema_error("definition must be an object", dpath)
            if "steps" not in d:
                raise schema_error("missing required field 'steps'", dpath + ".steps")
            if not isinstance(d["steps"], list):
                raise schema_error("field 'steps' must be an array", dpath + ".steps")
            entries[name] = d["steps"]
        out[ns] = entries
    return out


def resolve_compose(request, library):
    """Return a list of segments (prefix, raw_steps, params)."""
    compose = request["compose"]
    if not isinstance(compose, list):
        raise schema_error("'compose' must be an array", "compose")
    segments = []
    for i, item in enumerate(compose):
        base = "compose[%d]" % i
        if not isinstance(item, dict):
            raise schema_error("compose entry must be an object", base)
        if "ref" in item:
            if "steps" in item:
                raise schema_error("compose entry cannot have both 'ref' and 'steps'",
                                   base)
            rpath = base + ".ref"
            ref = item["ref"]
            if not isinstance(ref, str):
                raise schema_error("field 'ref' must be a string", rpath)
            parts = ref.split(":")
            if len(parts) != 2 or not parts[0] or not parts[1]:
                raise schema_error("invalid reference '%s' (expected 'ns:name')" % ref,
                                   rpath)
            ns, name = parts
            params = parse_params(item, base)
            if ns not in library:
                raise ETLError("UNKNOWN_NAMESPACE", "unknown namespace '%s'" % ns, rpath)
            if name not in library[ns]:
                raise ETLError("UNKNOWN_LIB_REF",
                               "unknown definition '%s' in namespace '%s'" % (name, ns),
                               rpath)
            segments.append(("library[%s].defs[%s]" % (ns, name),
                             library[ns][name], dict(params)))
        elif "steps" in item:
            steps = item["steps"]
            if not isinstance(steps, list):
                raise schema_error("field 'steps' must be an array", base + ".steps")
            segments.append((base, steps, {}))
        else:
            raise schema_error("compose entry requires 'ref' or 'steps'", base)
    return segments


def process_compose(request, execute):
    if "pipeline" in request:
        raise schema_error("'compose' and 'pipeline' are mutually exclusive", "compose")
    library = parse_library(request)
    segments = resolve_compose(request, library)
    dataset = parse_dataset(request)
    known = initial_known(dataset)
    ctx = Context(parse_defs(request))
    normalized_segments = []
    flat = []
    for prefix, raw_steps, params in segments:
        norm_steps = []
        for k, step in enumerate(raw_steps):
            base = "%s.steps[%d]" % (prefix, k)
            norm = normalize_step(step, base, ctx)
            known = track_columns(norm, step, base, known, ctx)
            norm_steps.append(norm)
        normalized_segments.append(norm_steps)
        flat.extend(norm_steps)
    if not execute:
        return {"status": "ok", "normalized": {"steps": flat}}
    rows = [dict(row) for row in dataset]
    for (prefix, raw_steps, params), norm_steps in zip(segments, normalized_segments):
        rows = run_steps(norm_steps, raw_steps, prefix, rows, Env(ctx, params))
    return {
        "status": "ok",
        "data": rows,
        "metrics": {"rows_in": len(dataset), "rows_out": len(rows)},
    }


def process(request, execute=False):
    if not isinstance(request, dict):
        raise schema_error("request must be a JSON object", "")
    if "compose" in request:
        return process_compose(request, execute)
    if "pipeline" not in request:
        raise schema_error("missing required field 'pipeline'", "pipeline")
    pipeline = request["pipeline"]
    if not isinstance(pipeline, dict):
        raise schema_error("'pipeline' must be an object", "pipeline")
    if "steps" not in pipeline:
        raise schema_error("missing required field 'steps'", "pipeline.steps")
    steps = pipeline["steps"]
    if not isinstance(steps, list):
        raise schema_error("'steps' must be an array", "pipeline.steps")

    dataset = parse_dataset(request)
    known = initial_known(dataset)

    ctx = Context(parse_defs(request))
    normalized = []
    for i, step in enumerate(steps):
        base = "pipeline.steps[%d]" % i
        norm = normalize_step(step, base, ctx)
        known = track_columns(norm, step, base, known, ctx)
        normalized.append(norm)
    if not execute:
        return {"status": "ok", "normalized": {"steps": normalized}}
    data = run_pipeline(normalized, steps, dataset, ctx)
    return {
        "status": "ok",
        "data": data,
        "metrics": {"rows_in": len(dataset), "rows_out": len(data)},
    }


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

def exec_select(norm, raw, base, rows, env):
    cols = norm["columns"]
    out = []
    for row in rows:
        new = {}
        for j, col in enumerate(cols):
            if col not in row:
                raise ETLError("MISSING_COLUMN",
                               "column '%s' not found in row" % col,
                               "%s.columns[%d]" % (base, j))
            new[col] = row[col]
        out.append(new)
    return out


def eval_expr(ast, row, path, params=None):
    try:
        return evaluate(ast, row, params)
    except ExprEvalError as exc:
        raise ETLError("EXECUTION_FAILED", str(exc), path)


def exec_filter(norm, raw, base, rows, env):
    ast = parse_expression(norm["where"])
    path = base + ".where"
    return [row for row in rows if truthy(eval_expr(ast, row, path, env.params))]


def exec_map(norm, raw, base, rows, env):
    ast = parse_expression(norm["expr"])
    path = base + ".expr"
    target = norm["as"]
    out = []
    for row in rows:
        new = dict(row)
        new[target] = eval_expr(ast, row, path, env.params)
        out.append(new)
    return out


def rename_key(row, src, dst):
    value = row[src]
    new = {}
    for key, val in row.items():
        if key == src:
            new[dst] = value
        elif key != dst:
            new[key] = val
    return new


def exec_rename(norm, raw, base, rows, env):
    uses_from = "mapping" not in raw
    out = []
    for row in rows:
        for src, dst in norm["mapping"].items():
            if src not in row:
                path = base + ".from" if uses_from else "%s.mapping.%s" % (base, src)
                raise ETLError("MISSING_COLUMN",
                               "column '%s' not found in row" % src, path)
            row = rename_key(row, src, dst)
        out.append(row)
    return out


def exec_limit(norm, raw, base, rows, env):
    return rows[:norm["n"]]


def exec_branch(norm, raw, base, rows, env):
    branches = norm["branches"]
    asts = [None if br["when"] == "otherwise" else parse_expression(br["when"])
            for br in branches]
    buckets = [[] for _ in branches]
    for row in rows:
        for j, ast in enumerate(asts):
            if ast is None or truthy(eval_expr(
                    ast, row, "%s.branches[%d].when" % (base, j), env.params)):
                buckets[j].append(row)
                break
    out = []
    for j, br in enumerate(branches):
        out.extend(run_steps(br["steps"], raw["branches"][j]["steps"],
                             "%s.branches[%d]" % (base, j), buckets[j], env))
    return out


class Env:
    def __init__(self, ctx, params):
        self.ctx = ctx
        self.params = params


def exec_call(norm, raw, base, rows, env):
    name = norm["name"]
    ctx = env.ctx
    return run_steps(ctx.normalized[name], ctx.defs[name], "defs[%s]" % name,
                     rows, Env(ctx, norm["params"]))


EXECUTORS = {
    "call": exec_call,
    "branch": exec_branch,
    "select": exec_select,
    "filter": exec_filter,
    "map": exec_map,
    "rename": exec_rename,
    "limit": exec_limit,
}


def run_steps(normalized, raw_steps, prefix, rows, env):
    for i, norm in enumerate(normalized):
        base = "%s.steps[%d]" % (prefix, i)
        rows = EXECUTORS[norm["op"]](norm, raw_steps[i], base, rows, env)
    return rows


def run_pipeline(normalized, raw_steps, dataset, ctx):
    rows = [dict(row) for row in dataset]
    return run_steps(normalized, raw_steps, "pipeline", rows, Env(ctx, {}))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

TRUE_WORDS = {"true", "1", "yes", "on"}
FALSE_WORDS = {"false", "0", "no", "off"}


def parse_args(argv):
    execute = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--execute":
            execute = True
            if i + 1 < len(argv) and argv[i + 1].lower() in TRUE_WORDS | FALSE_WORDS:
                execute = argv[i + 1].lower() in TRUE_WORDS
                i += 1
        elif arg.startswith("--execute="):
            value = arg.split("=", 1)[1].lower()
            if value not in TRUE_WORDS | FALSE_WORDS:
                raise schema_error("invalid value for --execute: %r" % value, "")
            execute = value in TRUE_WORDS
        i += 1
    return execute


def main():
    try:
        execute = parse_args(sys.argv[1:])
        raw = sys.stdin.read()
        try:
            request = json.loads(raw)
        except ValueError as exc:
            raise schema_error("invalid JSON input: %s" % exc, "")
        result = process(request, execute)
    except ETLError as err:
        out = {
            "status": "error",
            "error_code": err.code,
            "message": "ETL_ERROR: " + err.message,
            "path": err.path,
        }
        sys.stdout.write(json.dumps(out) + "\n")
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
