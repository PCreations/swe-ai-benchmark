#!/usr/bin/env python3
"""ETL pipeline specification parser / validator / normalizer.

Reads a JSON request from STDIN, writes a JSON response to STDOUT.
Exit code 0 on success, 1 on error.
"""
import json
import sys

SUPPORTED_OPS = ("select", "filter", "map", "rename", "limit")


class ETLError(Exception):
    def __init__(self, code, message, path):
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path


def schema_err(msg, path):
    return ETLError("SCHEMA_VALIDATION_FAILED", msg, path)


# --------------------------------------------------------------------------
# Expression tokenizer / parser (syntax validation only)
# --------------------------------------------------------------------------

KEYWORDS = {"and", "or", "not"}
LITERALS = {"true", "false", "null", "True", "False", "None"}
TWO_CHAR_OPS = (">=", "<=", "==", "!=")
ONE_CHAR_OPS = "+-*/<>()"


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
                raise ValueError("malformed number at position %d" % i)
            tokens.append(("num", src[i:j]))
            i = j
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (src[j].isalnum() or src[j] == "_"):
                j += 1
            word = src[i:j]
            if word in KEYWORDS:
                tokens.append(("kw", word))
            elif word in LITERALS:
                tokens.append(("lit", word))
            else:
                tokens.append(("ident", word))
            i = j
            continue
        if c in ("'", '"'):
            q = c
            j = i + 1
            buf = []
            while j < n and src[j] != q:
                if src[j] == "\\" and j + 1 < n:
                    buf.append(src[j + 1])
                    j += 2
                    continue
                buf.append(src[j])
                j += 1
            if j >= n:
                raise ValueError("unterminated string literal")
            tokens.append(("str", "".join(buf)))
            i = j + 1
            continue
        two = src[i:i + 2]
        if two in TWO_CHAR_OPS:
            tokens.append(("op", two))
            i += 2
            continue
        if c in ONE_CHAR_OPS:
            tokens.append(("op", c))
            i += 1
            continue
        raise ValueError("unexpected character %r at position %d" % (c, i))
    return tokens


class ExprParser:
    """Grammar:
        expr   := or
        or     := and ('or' and)*
        and    := not ('and' not)*
        not    := 'not' not | cmp
        cmp    := add (cmpop add)*
        add    := mul (('+'|'-') mul)*
        mul    := unary (('*'|'/') unary)*
        unary  := ('+'|'-') unary | primary
        primary:= num | str | lit | ident | '(' expr ')'
    """

    CMP_OPS = (">", ">=", "<", "<=", "==", "!=")

    def __init__(self, tokens):
        self.toks = tokens
        self.pos = 0
        self.idents = []

    def peek(self):
        return self.toks[self.pos] if self.pos < len(self.toks) else None

    def advance(self):
        t = self.toks[self.pos]
        self.pos += 1
        return t

    def accept(self, kind, value=None):
        t = self.peek()
        if t is not None and t[0] == kind and (value is None or t[1] == value):
            self.pos += 1
            return t
        return None

    def parse(self):
        if not self.toks:
            raise ValueError("empty expression")
        self.parse_or()
        if self.pos != len(self.toks):
            raise ValueError("unexpected token %r" % (self.peek()[1],))
        return self.idents

    def parse_or(self):
        self.parse_and()
        while self.accept("kw", "or"):
            self.parse_and()

    def parse_and(self):
        self.parse_not()
        while self.accept("kw", "and"):
            self.parse_not()

    def parse_not(self):
        if self.accept("kw", "not"):
            self.parse_not()
        else:
            self.parse_cmp()

    def parse_cmp(self):
        self.parse_add()
        while True:
            t = self.peek()
            if t is not None and t[0] == "op" and t[1] in self.CMP_OPS:
                self.advance()
                self.parse_add()
            else:
                break

    def parse_add(self):
        self.parse_mul()
        while True:
            t = self.peek()
            if t is not None and t[0] == "op" and t[1] in ("+", "-"):
                self.advance()
                self.parse_mul()
            else:
                break

    def parse_mul(self):
        self.parse_unary()
        while True:
            t = self.peek()
            if t is not None and t[0] == "op" and t[1] in ("*", "/"):
                self.advance()
                self.parse_unary()
            else:
                break

    def parse_unary(self):
        t = self.peek()
        if t is not None and t[0] == "op" and t[1] in ("+", "-"):
            self.advance()
            self.parse_unary()
        else:
            self.parse_primary()

    def parse_primary(self):
        t = self.peek()
        if t is None:
            raise ValueError("unexpected end of expression")
        kind, val = t
        if kind in ("num", "str", "lit"):
            self.advance()
            return
        if kind == "ident":
            self.advance()
            self.idents.append(val)
            return
        if kind == "op" and val == "(":
            self.advance()
            self.parse_or()
            if not self.accept("op", ")"):
                raise ValueError("missing closing parenthesis")
            return
        raise ValueError("unexpected token %r" % (val,))


def validate_expr(src, path):
    try:
        return ExprParser(tokenize(src)).parse()
    except ValueError as e:
        raise ETLError("BAD_EXPR", "invalid expression %r: %s" % (src, e), path)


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

    result = {"op": op}
    for k in sorted(out):
        result[k] = out[k]
    return result


def process(request):
    if not isinstance(request, dict):
        raise schema_err("request must be a JSON object", "")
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
    if "dataset" not in request:
        raise schema_err("missing required field 'dataset'", "dataset")
    dataset = request["dataset"]
    if not isinstance(dataset, list):
        raise schema_err("field 'dataset' must be an array", "dataset")
    for i, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_err("dataset rows must be objects", "dataset[%d]" % i)

    normalized = []
    for i, step in enumerate(steps):
        normalized.append(normalize_step(step, "pipeline.steps[%d]" % i))

    # Column availability check (only possible when rows are provided).
    if dataset:
        cols = []
        for row in dataset:
            for k in row:
                if k not in cols:
                    cols.append(k)
        available = set(cols)
        for i, step in enumerate(normalized):
            path = "pipeline.steps[%d]" % i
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
    return {"status": "ok", "normalized": {"steps": normalized}}


def main():
    raw = sys.stdin.read()
    try:
        try:
            request = json.loads(raw)
        except ValueError as e:
            raise schema_err("invalid JSON input: %s" % e, "")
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
