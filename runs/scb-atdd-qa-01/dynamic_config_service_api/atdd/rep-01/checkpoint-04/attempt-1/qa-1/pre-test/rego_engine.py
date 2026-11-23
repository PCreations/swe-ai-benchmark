"""A small, deterministic, sandboxed Rego interpreter.

Supports the commonly used subset of Rego (v0 and v1 syntax): packages,
imports, complete / partial-set / partial-object rules, default rules,
functions, ``not``, ``some``, ``some ... in``, ``every``, ``:=`` / ``=`` /
comparisons, arithmetic, set operators, comprehensions, iteration through
references with unbound variables, and a whitelist of pure builtins.
There is no file or network access: any unknown builtin (``http.send``,
``opa.runtime``, ...) is rejected when the bundle is compiled.
"""
import json
import math
import re
import time


class RegoError(Exception):
    """Parse/compile error (bundle invalid)."""


class EvalError(Exception):
    """Runtime error during evaluation."""


class EvalTimeout(Exception):
    pass


# --------------------------------------------------------------------------
# Values
# --------------------------------------------------------------------------

class RSet:
    __slots__ = ("items",)

    def __init__(self, values=()):
        self.items = {}
        for v in values:
            self.add(v)

    def add(self, v):
        self.items.setdefault(ckey(v), v)

    def __contains__(self, v):
        return ckey(v) in self.items

    def values(self):
        return [self.items[k] for k in sorted(self.items)]

    def __len__(self):
        return len(self.items)


def _norm(v):
    if isinstance(v, bool) or v is None or isinstance(v, str):
        return v
    if isinstance(v, float):
        if math.isfinite(v) and v.is_integer():
            return int(v)
        return v
    if isinstance(v, int):
        return v
    if isinstance(v, list):
        return [_norm(x) for x in v]
    if isinstance(v, dict):
        return {k: _norm(x) for k, x in v.items()}
    if isinstance(v, RSet):
        return {"\x00set": sorted(v.items)}
    return v


def ckey(v):
    return json.dumps(_norm(v), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def to_json(v):
    if isinstance(v, RSet):
        return [to_json(x) for x in v.values()]
    if isinstance(v, list):
        return [to_json(x) for x in v]
    if isinstance(v, dict):
        return {str(k) if not isinstance(k, str) else k: to_json(x) for k, x in v.items()}
    if isinstance(v, float) and v.is_integer():
        return int(v)
    return v


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def r_eq(a, b):
    return ckey(a) == ckey(b)


TYPE_ORDER = {"null": 0, "boolean": 1, "number": 2, "string": 3, "array": 4,
              "object": 5, "set": 6}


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
    if isinstance(v, dict):
        return "object"
    if isinstance(v, RSet):
        return "set"
    return "unknown"


def r_cmp(a, b):
    ta, tb = type_name(a), type_name(b)
    if ta != tb:
        return -1 if TYPE_ORDER[ta] < TYPE_ORDER[tb] else 1
    if ta in ("number", "string", "boolean"):
        return (a > b) - (a < b)
    if ta == "null":
        return 0
    ka, kb = ckey(a), ckey(b)
    return (ka > kb) - (ka < kb)


def sort_key_fn():
    import functools
    return functools.cmp_to_key(r_cmp)


# --------------------------------------------------------------------------
# Lexer
# --------------------------------------------------------------------------

OPS = [":=", "==", "!=", "<=", ">=", "<", ">", "=", "+", "-", "*", "/", "%", "|", "&",
       "{", "}", "[", "]", "(", ")", ",", ";", ".", ":"]
_NUM = re.compile(r"\d+(\.\d+)?([eE][+-]?\d+)?")
_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def tokenize(src):
    toks = []
    i, n, line = 0, len(src), 1
    while i < n:
        c = src[i]
        if c == "\n":
            toks.append(("nl", None, line))
            line += 1
            i += 1
        elif c in " \t\r":
            i += 1
        elif c == "#":
            while i < n and src[i] != "\n":
                i += 1
        elif c == '"':
            j = i + 1
            while j < n and src[j] != '"':
                if src[j] == "\\":
                    j += 1
                if j < n and src[j] == "\n":
                    raise RegoError("line %d: unterminated string" % line)
                j += 1
            if j >= n:
                raise RegoError("line %d: unterminated string" % line)
            try:
                s = json.loads(src[i:j + 1])
            except ValueError:
                raise RegoError("line %d: invalid string literal" % line)
            toks.append(("str", s, line))
            i = j + 1
        elif c == "`":
            j = src.find("`", i + 1)
            if j < 0:
                raise RegoError("line %d: unterminated raw string" % line)
            s = src[i + 1:j]
            line += s.count("\n")
            toks.append(("str", s, line))
            i = j + 1
        elif c.isdigit():
            m = _NUM.match(src, i)
            text = m.group(0)
            val = float(text) if (m.group(1) or m.group(2)) else int(text)
            toks.append(("num", val, line))
            i = m.end()
        elif c.isalpha() or c == "_":
            m = _IDENT.match(src, i)
            toks.append(("ident", m.group(0), line))
            i = m.end()
        else:
            for op in OPS:
                if src.startswith(op, i):
                    toks.append(("op", op, line))
                    i += len(op)
                    break
            else:
                raise RegoError("line %d: unexpected character %r" % (line, c))
    toks.append(("eof", None, line))
    return toks


# --------------------------------------------------------------------------
# Parser
# --------------------------------------------------------------------------

KEYWORDS = {"package", "import", "default", "not", "some", "every", "in", "if",
            "contains", "else", "with", "as"}
COMPARE_OPS = ("==", "!=", "<", ">", "<=", ">=")


class Rule:
    def __init__(self, name, kind, key=None, value=None, body=None, args=None,
                 default=False):
        self.name = name
        self.kind = kind          # complete | set | object | func
        self.key = key
        self.value = value
        self.body = body or []
        self.args = args
        self.default = default


class Module:
    def __init__(self):
        self.package = None
        self.imports = {}   # alias -> term
        self.rules = []


class Parser:
    def __init__(self, src):
        self.toks = tokenize(src)
        self.i = 0
        self.no_pipe = False

    # -- token helpers --
    def peek(self, k=0):
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def at(self, typ, val=None):
        t = self.peek()
        return t[0] == typ and (val is None or t[1] == val)

    def at_op(self, val):
        return self.at("op", val)

    def at_kw(self, val):
        return self.at("ident", val)

    def expect_op(self, val):
        t = self.next()
        if t[0] != "op" or t[1] != val:
            raise RegoError("line %d: expected %r, got %r" % (t[2], val, t[1]))
        return t

    def expect_ident(self):
        t = self.next()
        if t[0] != "ident":
            raise RegoError("line %d: expected identifier, got %r" % (t[2], t[1]))
        return t[1]

    def skip_nl(self):
        while self.at("nl"):
            self.i += 1

    def skip_sep(self):
        while self.at("nl") or self.at_op(";"):
            self.i += 1

    def err(self, msg):
        t = self.peek()
        return RegoError("line %d: %s (near %r)" % (t[2], msg, t[1]))

    # -- module --
    def parse_module(self):
        mod = Module()
        self.skip_sep()
        if not self.at_kw("package"):
            raise self.err("module must start with a package declaration")
        self.next()
        path = [self.expect_ident()]
        while self.at_op("."):
            self.next()
            path.append(self.expect_ident())
        mod.package = tuple(path)
        self.end_stmt()
        while True:
            self.skip_sep()
            if self.at("eof"):
                break
            if self.at_kw("import"):
                self.next()
                term = self.parse_postfix()
                alias = None
                if self.at_kw("as"):
                    self.next()
                    alias = self.expect_ident()
                path = ref_path(term)
                if path is None:
                    raise self.err("invalid import")
                if path[0] in ("future", "rego"):
                    self.end_stmt()
                    continue
                if path[0] not in ("data", "input"):
                    raise self.err("imports must refer to data or input")
                mod.imports[alias or path[-1]] = term
                self.end_stmt()
                continue
            mod.rules.extend(self.parse_rule())
        return mod

    def end_stmt(self):
        if not (self.at("nl") or self.at_op(";") or self.at("eof")):
            raise self.err("expected end of statement")

    def parse_rule(self):
        if self.at_kw("default"):
            self.next()
            name = self.expect_ident()
            if not (self.at_op(":=") or self.at_op("=")):
                raise self.err("expected := in default rule")
            self.next()
            val = self.parse_expr()
            self.end_stmt()
            return [Rule(name, "complete", value=val, default=True)]
        t = self.peek()
        if t[0] != "ident" or t[1] in KEYWORDS:
            raise self.err("expected rule")
        name = self.next()[1]
        kind, key, value, args = "complete", None, None, None
        if self.at_op("("):
            self.next()
            args = []
            self.skip_nl()
            while not self.at_op(")"):
                args.append(self.parse_expr())
                self.skip_nl()
                if self.at_op(","):
                    self.next()
                    self.skip_nl()
            self.next()
            kind = "func"
        elif self.at_op("["):
            self.next()
            self.skip_nl()
            key = self.parse_expr()
            self.skip_nl()
            self.expect_op("]")
            kind = "set"
        elif self.at_kw("contains"):
            self.next()
            key = self.parse_expr()
            kind = "set"
        if self.at_op(":=") or self.at_op("="):
            self.next()
            value = self.parse_expr()
            if kind == "set":
                kind = "object"
        if value is None and kind != "set":
            value = ("scalar", True)
        rules = []
        body = self.parse_rule_body(required=False)
        rules.append(Rule(name, kind, key=key, value=value, body=body, args=args))
        # else chains are not supported; additional bodies (rule { } { }) are
        while self.at_op("{"):
            rules.append(Rule(name, kind, key=key, value=value,
                              body=self.parse_block(), args=args))
        if not (self.at("nl") or self.at_op(";") or self.at("eof")):
            raise self.err("unexpected token after rule")
        return rules

    def parse_rule_body(self, required):
        if self.at_kw("if"):
            self.next()
            if self.at_op("{"):
                return self.parse_block()
            return [self.parse_literal()]
        if self.at_op("{"):
            return self.parse_block()
        if required:
            raise self.err("expected rule body")
        return []

    def parse_block(self):
        self.expect_op("{")
        body = self.parse_body_until("}")
        self.expect_op("}")
        return body

    def parse_body_until(self, closer):
        lits = []
        while True:
            self.skip_sep()
            if self.at_op(closer):
                break
            if self.at("eof"):
                raise self.err("unexpected end of input in body")
            lits.append(self.parse_literal())
            if not (self.at("nl") or self.at_op(";") or self.at_op(closer)):
                raise self.err("expected end of expression")
        return lits

    def parse_literal(self):
        if self.at_kw("not"):
            self.next()
            return ("not", self.parse_expr())
        if self.at_kw("some"):
            self.next()
            first = self.parse_or()
            names = [first]
            while self.at_op(","):
                self.next()
                names.append(self.parse_or())
            if self.at_kw("in"):
                self.next()
                coll = self.parse_or()
                if len(names) == 1:
                    return ("some_in", None, names[0], coll)
                if len(names) == 2:
                    return ("some_in", names[0], names[1], coll)
                raise self.err("invalid some declaration")
            for nm in names:
                if nm[0] != "var":
                    raise self.err("some expects variable names")
            return ("some_decl", [nm[1] for nm in names])
        if self.at_kw("every"):
            self.next()
            first = self.parse_or()
            k, v = None, first
            if self.at_op(","):
                self.next()
                k, v = first, self.parse_or()
            if not self.at_kw("in"):
                raise self.err("expected in")
            self.next()
            coll = self.parse_or()
            body = self.parse_block()
            return ("every", k, v, coll, body)
        lhs = self.parse_expr()
        if self.at_op(":="):
            self.next()
            return ("assign", lhs, self.parse_expr())
        if self.at_op("="):
            self.next()
            return ("unify", lhs, self.parse_expr())
        if self.at_kw("with"):
            raise self.err("'with' is not supported")
        return ("expr", lhs)

    # -- expressions --
    def parse_expr(self):
        saved, self.no_pipe = self.no_pipe, False
        try:
            left = self.parse_cmp()
        finally:
            self.no_pipe = saved
        while self.at_kw("in"):
            self.next()
            left = ("binop", "in", left, self.parse_cmp())
        return left

    def parse_head(self):
        left = self.parse_cmp_np()
        while self.at_kw("in"):
            self.next()
            left = ("binop", "in", left, self.parse_cmp_np())
        return left

    def parse_cmp_np(self):
        saved, self.no_pipe = self.no_pipe, True
        try:
            return self.parse_cmp()
        finally:
            self.no_pipe = saved

    def parse_cmp(self):
        left = self.parse_or()
        if self.at("op") and self.peek()[1] in COMPARE_OPS:
            op = self.next()[1]
            left = ("binop", op, left, self.parse_or())
        return left

    def parse_or(self):
        left = self.parse_and()
        while self.at_op("|") and not self.no_pipe:
            self.next()
            left = ("binop", "|", left, self.parse_and())
        return left

    def parse_and(self):
        left = self.parse_add()
        while self.at_op("&"):
            self.next()
            left = ("binop", "&", left, self.parse_add())
        return left

    def parse_add(self):
        left = self.parse_mul()
        while self.at_op("+") or self.at_op("-"):
            op = self.next()[1]
            left = ("binop", op, left, self.parse_mul())
        return left

    def parse_mul(self):
        left = self.parse_unary()
        while self.at_op("*") or self.at_op("/") or self.at_op("%"):
            op = self.next()[1]
            left = ("binop", op, left, self.parse_unary())
        return left

    def parse_unary(self):
        if self.at_op("-"):
            self.next()
            t = self.parse_unary()
            if t[0] == "scalar" and is_num(t[1]):
                return ("scalar", -t[1])
            return ("binop", "-", ("scalar", 0), t)
        return self.parse_postfix()

    def parse_postfix(self):
        t = self.peek()
        if t[0] == "ident" and t[1] not in ("not", "some", "every", "in", "if", "contains",
                                             "else", "with", "as", "package", "import",
                                             "default"):
            self.next()
            word = t[1]
            if word in ("true", "false", "null"):
                base = ("scalar", {"true": True, "false": False, "null": None}[word])
            else:
                # dotted function call?
                path = [word]
                j = 0
                while (self.peek(j)[0] == "op" and self.peek(j)[1] == "."
                       and self.peek(j + 1)[0] == "ident"):
                    path.append(self.peek(j + 1)[1])
                    j += 2
                if self.peek(j)[0] == "op" and self.peek(j)[1] == "(":
                    self.i += j + 1
                    args = []
                    self.skip_nl()
                    while not self.at_op(")"):
                        args.append(self.parse_expr())
                        self.skip_nl()
                        if self.at_op(","):
                            self.next()
                            self.skip_nl()
                        elif not self.at_op(")"):
                            raise self.err("expected , or )")
                    self.next()
                    base = ("call", ".".join(path), args)
                else:
                    base = ("var", word)
        else:
            base = self.parse_primary()
        segs = []
        while True:
            if self.at_op(".") and self.peek(1)[0] == "ident":
                self.next()
                segs.append(("scalar", self.next()[1]))
            elif self.at_op("["):
                self.next()
                self.skip_nl()
                segs.append(self.parse_expr())
                self.skip_nl()
                self.expect_op("]")
            else:
                break
        if segs:
            return ("ref", base, segs)
        return base

    def parse_primary(self):
        t = self.next()
        if t[0] in ("num", "str"):
            return ("scalar", t[1])
        if t[0] == "op" and t[1] == "(":
            self.skip_nl()
            e = self.parse_expr()
            self.skip_nl()
            self.expect_op(")")
            return e
        if t[0] == "op" and t[1] == "[":
            self.skip_nl()
            if self.at_op("]"):
                self.next()
                return ("array", [])
            first = self.parse_head()
            self.skip_nl()
            if self.at_op("|"):
                self.next()
                body = self.parse_body_until("]")
                self.expect_op("]")
                return ("arraycomp", first, body)
            items = [first]
            while self.at_op(","):
                self.next()
                self.skip_nl()
                if self.at_op("]"):
                    break
                items.append(self.parse_expr())
                self.skip_nl()
            self.expect_op("]")
            return ("array", items)
        if t[0] == "op" and t[1] == "{":
            self.skip_nl()
            if self.at_op("}"):
                self.next()
                return ("object", [])
            first = self.parse_head()
            self.skip_nl()
            if self.at_op(":"):
                self.next()
                self.skip_nl()
                val = self.parse_head()
                self.skip_nl()
                if self.at_op("|"):
                    self.next()
                    body = self.parse_body_until("}")
                    self.expect_op("}")
                    return ("objcomp", first, val, body)
                pairs = [(first, val)]
                while self.at_op(","):
                    self.next()
                    self.skip_nl()
                    if self.at_op("}"):
                        break
                    k = self.parse_expr()
                    self.skip_nl()
                    self.expect_op(":")
                    self.skip_nl()
                    pairs.append((k, self.parse_expr()))
                    self.skip_nl()
                self.expect_op("}")
                return ("object", pairs)
            if self.at_op("|"):
                self.next()
                body = self.parse_body_until("}")
                self.expect_op("}")
                return ("setcomp", first, body)
            items = [first]
            while self.at_op(","):
                self.next()
                self.skip_nl()
                if self.at_op("}"):
                    break
                items.append(self.parse_expr())
                self.skip_nl()
            self.expect_op("}")
            return ("set", items)
        raise RegoError("line %d: unexpected token %r" % (t[2], t[1]))


def ref_path(term):
    """Return a list of static names for var / ref-of-strings terms."""
    if term[0] == "var":
        return [term[1]]
    if term[0] == "ref" and term[1][0] == "var":
        out = [term[1][1]]
        for s in term[2]:
            if s[0] != "scalar" or not isinstance(s[1], str):
                return None
            out.append(s[1])
        return out
    return None


# --------------------------------------------------------------------------
# Builtins
# --------------------------------------------------------------------------

FORBIDDEN = {"http.send", "net.lookup_ip_addr", "opa.runtime", "net.cidr_expand",
             "io.jwt.decode_verify", "rego.parse_module", "trace", "print"}


def _req(cond):
    if not cond:
        raise _Undefined()


class _Undefined(Exception):
    pass


def _fmt_value(v, verb):
    if verb in ("v", "s"):
        if isinstance(v, str):
            return v
        return json.dumps(to_json(v), sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False)
    if verb == "d":
        _req(is_num(v))
        return str(int(v))
    if verb == "f":
        _req(is_num(v))
        return "%f" % v
    if verb == "q":
        return json.dumps(v if isinstance(v, str) else to_json(v), ensure_ascii=False)
    return str(v)


def b_sprintf(fmt, args):
    _req(isinstance(fmt, str) and isinstance(args, list))
    out, idx = [], 0
    i = 0
    while i < len(fmt):
        c = fmt[i]
        if c == "%" and i + 1 < len(fmt):
            j = i + 1
            while j < len(fmt) and fmt[j] in "0123456789.+-# ":
                j += 1
            if j >= len(fmt):
                out.append(fmt[i:])
                break
            verb = fmt[j]
            if verb == "%":
                out.append("%")
            else:
                if idx < len(args):
                    out.append(_fmt_value(args[idx], verb))
                else:
                    out.append("%!" + verb + "(MISSING)")
                idx += 1
            i = j + 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _coll_values(c):
    if isinstance(c, list):
        return list(c)
    if isinstance(c, RSet):
        return c.values()
    if isinstance(c, dict):
        return [c[k] for k in sorted(c)]
    raise _Undefined()


def _num_out(v):
    if isinstance(v, float) and math.isfinite(v) and v.is_integer():
        return int(v)
    return v


def b_count(c):
    _req(isinstance(c, (list, dict, RSet, str)))
    return len(c)


def b_sum(c):
    vals = _coll_values(c)
    _req(all(is_num(x) for x in vals))
    return _num_out(sum(vals))


def b_max(c):
    vals = _coll_values(c)
    _req(vals)
    return max(vals, key=sort_key_fn())


def b_min(c):
    vals = _coll_values(c)
    _req(vals)
    return min(vals, key=sort_key_fn())


def b_sort(c):
    return sorted(_coll_values(c), key=sort_key_fn())


def b_concat(sep, c):
    vals = _coll_values(c)
    _req(isinstance(sep, str) and all(isinstance(x, str) for x in vals))
    return sep.join(vals)


def _s(*vals):
    _req(all(isinstance(v, str) for v in vals))


def b_object_get(obj, key, default):
    if isinstance(obj, dict):
        if isinstance(key, list):
            cur = obj
            for k in key:
                if isinstance(cur, dict) and k in cur:
                    cur = cur[k]
                elif isinstance(cur, list) and is_num(k) and 0 <= int(k) < len(cur):
                    cur = cur[int(k)]
                else:
                    return default
            return cur
        return obj.get(key, default) if isinstance(key, str) else default
    raise _Undefined()


def b_to_number(v):
    if is_num(v):
        return v
    if isinstance(v, bool):
        return 1 if v else 0
    if v is None:
        return 0
    if isinstance(v, str):
        try:
            return _num_out(float(v)) if any(c in v for c in ".eE") else int(v)
        except ValueError:
            raise _Undefined()
    raise _Undefined()


def b_union(sets):
    _req(isinstance(sets, RSet))
    out = RSet()
    for s in sets.values():
        _req(isinstance(s, RSet))
        for v in s.values():
            out.add(v)
    return out


BUILTINS = {
    "count": b_count,
    "sum": b_sum,
    "max": b_max,
    "min": b_min,
    "sort": b_sort,
    "concat": b_concat,
    "sprintf": b_sprintf,
    "startswith": lambda a, b: (_s(a, b), a.startswith(b))[1],
    "endswith": lambda a, b: (_s(a, b), a.endswith(b))[1],
    "contains": lambda a, b: (_s(a, b), b in a)[1],
    "lower": lambda a: (_s(a), a.lower())[1],
    "upper": lambda a: (_s(a), a.upper())[1],
    "trim_space": lambda a: (_s(a), a.strip())[1],
    "trim": lambda a, c: (_s(a, c), a.strip(c))[1],
    "trim_prefix": lambda a, p: (_s(a, p), a[len(p):] if a.startswith(p) else a)[1],
    "trim_suffix": lambda a, p: (_s(a, p), a[:-len(p)] if p and a.endswith(p) else a)[1],
    "split": lambda a, d: (_s(a, d), a.split(d))[1],
    "replace": lambda a, o, n: (_s(a, o, n), a.replace(o, n))[1],
    "indexof": lambda a, b: (_s(a, b), a.find(b))[1],
    "substring": lambda a, s, l: (_s(a), a[int(s):] if l < 0 else a[int(s):int(s) + int(l)])[1],
    "format_int": lambda n, b: (_req(is_num(n)),
                                {2: bin, 8: oct, 10: str, 16: hex}[int(b)](int(n)).replace(
                                    "0b", "").replace("0o", "").replace("0x", ""))[1],
    "to_number": b_to_number,
    "abs": lambda n: (_req(is_num(n)), abs(n))[1],
    "round": lambda n: (_req(is_num(n)), int(math.floor(n + 0.5)))[1],
    "floor": lambda n: (_req(is_num(n)), int(math.floor(n)))[1],
    "ceil": lambda n: (_req(is_num(n)), int(math.ceil(n)))[1],
    "is_string": lambda v: isinstance(v, str),
    "is_number": is_num,
    "is_boolean": lambda v: isinstance(v, bool),
    "is_array": lambda v: isinstance(v, list),
    "is_object": lambda v: isinstance(v, dict),
    "is_set": lambda v: isinstance(v, RSet),
    "is_null": lambda v: v is None,
    "type_name": type_name,
    "object.get": b_object_get,
    "object.keys": lambda o: (_req(isinstance(o, dict)), RSet(o.keys()))[1],
    "array.concat": lambda a, b: (_req(isinstance(a, list) and isinstance(b, list)), a + b)[1],
    "array.slice": lambda a, s, e: (_req(isinstance(a, list)), a[int(s):int(e)])[1],
    "union": b_union,
    "numbers.range": lambda a, b: (_req(is_num(a) and is_num(b) and abs(b - a) <= 10_000_000),
                                   list(range(int(a), int(b) + 1)) if b >= a
                                   else list(range(int(a), int(b) - 1, -1)))[1],
    "json.marshal": lambda v: json.dumps(to_json(v), sort_keys=True, separators=(",", ":")),
    "regex.match": lambda p, s: (_s(p, s), re.search(p, s) is not None)[1],
    "re_match": lambda p, s: (_s(p, s), re.search(p, s) is not None)[1],
}


# --------------------------------------------------------------------------
# Compilation
# --------------------------------------------------------------------------

def _walk_calls(node, out):
    if isinstance(node, tuple):
        if node and node[0] == "call":
            out.add(node[1])
        for x in node:
            _walk_calls(x, out)
    elif isinstance(node, list):
        for x in node:
            _walk_calls(x, out)


class Bundle:
    def __init__(self, modules, data):
        self.packages = {}   # pkg tuple -> {name: [Rule]}
        self.imports = {}    # pkg tuple -> {alias: term}
        self.data = data if isinstance(data, dict) else {}
        for fname in sorted(modules):
            try:
                mod = Parser(modules[fname]).parse_module()
            except RegoError as e:
                raise RegoError("%s: %s" % (fname, e))
            except RecursionError:
                raise RegoError("%s: module too deeply nested" % fname)
            rules = self.packages.setdefault(mod.package, {})
            for r in mod.rules:
                rules.setdefault(r.name, []).append(r)
            self.imports.setdefault(mod.package, {}).update(mod.imports)
        for pkg, rules in self.packages.items():
            for name, defs in rules.items():
                kinds = {("func" if d.kind == "func" else
                          "complete" if d.kind == "complete" else d.kind) for d in defs}
                if len(kinds) > 1:
                    raise RegoError("conflicting rule types for %s" % name)
                calls = set()
                for d in defs:
                    _walk_calls((d.key, d.value, d.body, d.args), calls)
                for c in sorted(calls):
                    if c in FORBIDDEN:
                        raise RegoError("builtin %s is not allowed (no I/O)" % c)
                    if c in BUILTINS:
                        continue
                    if self._find_func(pkg, c) is None:
                        raise RegoError("unknown function %s" % c)

    def _find_func(self, pkg, name):
        parts = name.split(".")
        if len(parts) == 1:
            defs = self.packages.get(pkg, {}).get(name)
            if defs and defs[0].kind == "func":
                return (pkg, name)
            return None
        if parts[0] == "data":
            target = tuple(parts[1:-1])
        else:
            alias = self.imports.get(pkg, {}).get(parts[0])
            if alias is None:
                return None
            ap = ref_path(alias)
            if ap is None or ap[0] != "data":
                return None
            target = tuple(ap[1:]) + tuple(parts[1:-1])
        defs = self.packages.get(target, {}).get(parts[-1])
        if defs and defs[0].kind == "func":
            return (target, parts[-1])
        return None

    def has_rule(self, pkg, name):
        return name in self.packages.get(pkg, {})


# --------------------------------------------------------------------------
# Evaluation
# --------------------------------------------------------------------------

UNDEF = object()


class Evaluator:
    def __init__(self, bundle, input_doc, deadline):
        self.b = bundle
        self.input = input_doc
        self.deadline = deadline
        self.cache = {}
        self.in_progress = set()
        self.steps = 0

    def tick(self):
        self.steps += 1
        if (self.steps & 63) == 0 and time.monotonic() > self.deadline:
            raise EvalTimeout()

    # -- rules --
    def rule_value(self, pkg, name):
        key = (pkg, name)
        if key in self.cache:
            return self.cache[key]
        if key in self.in_progress:
            raise EvalError("recursion in rule %s" % name)
        self.in_progress.add(key)
        try:
            val = self._compute_rule(pkg, name)
        finally:
            self.in_progress.discard(key)
        self.cache[key] = val
        return val

    def _compute_rule(self, pkg, name):
        defs = self.b.packages[pkg][name]
        kind = defs[0].kind
        if kind == "func":
            return UNDEF
        if kind == "set":
            out = RSet()
            for d in defs:
                for env in self.body(pkg, d.body, 0, {}):
                    for v, _e in self.term(pkg, d.key, env):
                        out.add(v)
            return out
        if kind == "object":
            out = {}
            for d in defs:
                for env in self.body(pkg, d.body, 0, {}):
                    for k, e2 in self.term(pkg, d.key, env):
                        for v, _e in self.term(pkg, d.value, e2):
                            if k in out and not r_eq(out[k], v):
                                raise EvalError("conflicting values for %s[%s]" % (name, k))
                            out[k] = v
            return out
        result = UNDEF
        default = UNDEF
        for d in defs:
            if d.default:
                for v, _e in self.term(pkg, d.value, {}):
                    default = v
                    break
                continue
            for env in self.body(pkg, d.body, 0, {}):
                for v, _e in self.term(pkg, d.value, env):
                    if result is not UNDEF and not r_eq(result, v):
                        raise EvalError("complete rule %s produced conflicting values" % name)
                    result = v
        return default if result is UNDEF else result

    def call_func(self, pkg, fname, args):
        tpkg, name = self.b._find_func(pkg, fname)
        results = []
        for d in self.b.packages[tpkg][name]:
            if len(d.args) != len(args):
                continue
            env = {}
            envs = [env]
            for pt, av in zip(d.args, args):
                envs = [e2 for e in envs for e2 in self.unify(tpkg, pt, av, e)]
            for e in envs:
                for env2 in self.body(tpkg, d.body, 0, e):
                    for v, _e in self.term(tpkg, d.value, env2):
                        results.append(v)
                        break
                    break
        if not results:
            return UNDEF
        first = results[0]
        for r in results[1:]:
            if not r_eq(first, r):
                raise EvalError("function %s produced conflicting outputs" % fname)
        return first

    # -- bodies --
    def body(self, pkg, lits, i, env):
        if i == len(lits):
            yield env
            return
        self.tick()
        for e2 in self.literal(pkg, lits[i], env):
            yield from self.body(pkg, lits, i + 1, e2)

    def literal(self, pkg, lit, env):
        kind = lit[0]
        if kind == "expr":
            for v, e2 in self.term(pkg, lit[1], env):
                if v is not False:
                    yield e2
        elif kind == "not":
            for v, _e in self.term(pkg, lit[1], env):
                if v is not False:
                    return
            yield env
        elif kind == "assign":
            for v, e2 in self.term(pkg, lit[2], env):
                yield from self.unify(pkg, lit[1], v, e2)
        elif kind == "unify":
            lhs, rhs = lit[1], lit[2]
            if self.is_unbound_pattern(pkg, lhs, env):
                for v, e2 in self.term(pkg, rhs, env):
                    yield from self.unify(pkg, lhs, v, e2)
            else:
                for v, e2 in self.term(pkg, lhs, env):
                    yield from self.unify(pkg, rhs, v, e2)
        elif kind == "some_decl":
            e2 = dict(env)
            for n in lit[1]:
                e2.pop(n, None)
                e2[("\x00local", n)] = True
            yield e2
        elif kind == "some_in":
            _k, kpat, vpat, coll = lit
            kpat, vpat = lit[1], lit[2]
            for c, e1 in self.term(pkg, coll, env):
                for k, v in self.items(c):
                    envs = [e1]
                    if kpat is not None:
                        envs = [x for e in envs for x in self.unify(pkg, kpat, k, e)]
                    for e in envs:
                        yield from self.unify(pkg, vpat, v, e)
        elif kind == "every":
            _k, kvar, vvar, coll, body = lit
            for c, e1 in self.term(pkg, coll, env):
                ok = True
                for k, v in self.items(c):
                    envs = [dict(e1)]
                    if kvar is not None:
                        envs = [x for e in envs for x in self.unify(pkg, kvar, k, e)]
                    envs = [x for e in envs for x in self.unify(pkg, vvar, v, e)]
                    if not any(True for e in envs for _ in self.body(pkg, body, 0, e)):
                        ok = False
                        break
                if ok:
                    yield e1
        else:
            raise EvalError("unknown literal")

    @staticmethod
    def items(c):
        if isinstance(c, list):
            return list(enumerate(c))
        if isinstance(c, dict):
            return [(k, c[k]) for k in sorted(c, key=sort_key_fn())]
        if isinstance(c, RSet):
            return [(v, v) for v in c.values()]
        return []

    def is_unbound_var(self, pkg, name, env):
        if name == "_":
            return True
        if name in env:
            return False
        if ("\x00local", name) in env:
            return True
        if name in ("input", "data"):
            return False
        if self.b.has_rule(pkg, name) or name in self.b.imports.get(pkg, {}):
            return False
        return True

    def is_unbound_pattern(self, pkg, t, env):
        if t[0] == "var":
            return self.is_unbound_var(pkg, t[1], env)
        if t[0] == "array":
            return any(self.is_unbound_pattern(pkg, x, env) for x in t[1])
        if t[0] == "object":
            return any(self.is_unbound_pattern(pkg, v, env) for _k, v in t[1])
        return False

    def unify(self, pkg, pat, value, env):
        """Unify term pattern ``pat`` with a concrete value."""
        if pat[0] == "var":
            name = pat[1]
            if name == "_":
                yield env
                return
            if self.is_unbound_var(pkg, name, env):
                e2 = dict(env)
                e2.pop(("\x00local", name), None)
                e2[name] = value
                yield e2
                return
        if pat[0] == "array" and isinstance(value, list):
            if len(pat[1]) != len(value):
                return
            envs = [env]
            for p, v in zip(pat[1], value):
                envs = [x for e in envs for x in self.unify(pkg, p, v, e)]
            yield from envs
            return
        if pat[0] == "object" and isinstance(value, dict) and self.is_unbound_pattern(
                pkg, pat, env):
            if len(pat[1]) != len(value):
                return
            envs = [env]
            for kt, vt in pat[1]:
                nxt = []
                for e in envs:
                    for k, e2 in self.term(pkg, kt, e):
                        if k in value:
                            nxt.extend(self.unify(pkg, vt, value[k], e2))
                envs = nxt
            yield from envs
            return
        for v, e2 in self.term(pkg, pat, env):
            if r_eq(v, value):
                yield e2

    # -- terms --
    def terms(self, pkg, ts, env):
        if not ts:
            yield [], env
            return
        for v, e1 in self.term(pkg, ts[0], env):
            for rest, e2 in self.terms(pkg, ts[1:], e1):
                yield [v] + rest, e2

    def term(self, pkg, t, env):
        kind = t[0]
        if kind == "scalar":
            yield t[1], env
        elif kind == "var":
            yield from self.ref(pkg, t, [], env)
        elif kind == "ref":
            yield from self.ref(pkg, t[1], t[2], env)
        elif kind == "array":
            for vals, e2 in self.terms(pkg, t[1], env):
                yield vals, e2
        elif kind == "set":
            for vals, e2 in self.terms(pkg, t[1], env):
                yield RSet(vals), e2
        elif kind == "object":
            flat = [x for kv in t[1] for x in kv]
            for vals, e2 in self.terms(pkg, flat, env):
                obj = {}
                ok = True
                for i in range(0, len(vals), 2):
                    k = vals[i]
                    if not isinstance(k, (str, int, float, bool)) and k is not None:
                        k = ckey(k)
                    if isinstance(k, (int, float)) and not isinstance(k, bool):
                        k = ckey(k)
                    obj[k if isinstance(k, str) else ckey(k)] = vals[i + 1]
                if ok:
                    yield obj, e2
        elif kind == "call":
            for args, e2 in self.terms(pkg, t[2], env):
                fn = BUILTINS.get(t[1])
                if fn is not None:
                    try:
                        res = fn(*args)
                    except _Undefined:
                        continue
                    except (TypeError, ValueError, KeyError, IndexError, ZeroDivisionError,
                            AttributeError, re.error):
                        continue
                else:
                    res = self.call_func(pkg, t[1], args)
                    if res is UNDEF:
                        continue
                yield res, e2
        elif kind == "binop":
            yield from self.binop(pkg, t, env)
        elif kind == "arraycomp":
            out = []
            for e in self.body(pkg, t[2], 0, env):
                for v, _e in self.term(pkg, t[1], e):
                    out.append(v)
            yield out, env
        elif kind == "setcomp":
            out = RSet()
            for e in self.body(pkg, t[2], 0, env):
                for v, _e in self.term(pkg, t[1], e):
                    out.add(v)
            yield out, env
        elif kind == "objcomp":
            out = {}
            for e in self.body(pkg, t[3], 0, env):
                for k, e2 in self.term(pkg, t[1], e):
                    for v, _e in self.term(pkg, t[2], e2):
                        if not isinstance(k, str):
                            k = ckey(k)
                        if k in out and not r_eq(out[k], v):
                            raise EvalError("object comprehension conflict")
                        out[k] = v
            yield out, env
        else:
            raise EvalError("cannot evaluate %s" % kind)

    def binop(self, pkg, t, env):
        op = t[1]
        for a, e1 in self.term(pkg, t[2], env):
            for b, e2 in self.term(pkg, t[3], e1):
                res = self.apply_op(op, a, b)
                if res is not UNDEF:
                    yield res, e2

    @staticmethod
    def apply_op(op, a, b):
        if op == "==":
            return r_eq(a, b)
        if op == "!=":
            return not r_eq(a, b)
        if op in ("<", ">", "<=", ">="):
            c = r_cmp(a, b)
            return {"<": c < 0, ">": c > 0, "<=": c <= 0, ">=": c >= 0}[op]
        if op == "in":
            if isinstance(b, list):
                return any(r_eq(a, x) for x in b)
            if isinstance(b, dict):
                return any(r_eq(a, x) for x in b.values())
            if isinstance(b, RSet):
                return a in b
            return False
        if op in ("|", "&"):
            if not (isinstance(a, RSet) and isinstance(b, RSet)):
                return UNDEF
            if op == "|":
                return RSet(a.values() + b.values())
            return RSet([x for x in a.values() if x in b])
        if op == "-" and isinstance(a, RSet) and isinstance(b, RSet):
            return RSet([x for x in a.values() if x not in b])
        if not (is_num(a) and is_num(b)):
            if op == "+" and isinstance(a, str) and isinstance(b, str):
                return UNDEF
            return UNDEF
        try:
            if op == "+":
                return _num_out(a + b)
            if op == "-":
                return _num_out(a - b)
            if op == "*":
                return _num_out(a * b)
            if op == "/":
                if b == 0:
                    return UNDEF
                r = a / b
                return _num_out(r)
            if op == "%":
                if b == 0:
                    return UNDEF
                return _num_out(math.fmod(a, b))
        except OverflowError:
            return UNDEF
        return UNDEF

    # -- references --
    def ref(self, pkg, head, segs, env):
        if head[0] == "var":
            name = head[1]
            if name in env:
                yield from self.nav(pkg, env[name], segs, 0, env)
                return
            if ("\x00local", name) in env or name == "_":
                return
            if name == "input":
                if self.input is UNDEF:
                    return
                yield from self.nav(pkg, self.input, segs, 0, env)
                return
            if name == "data":
                yield from self.data_ref((), segs, 0, env, pkg)
                return
            if self.b.has_rule(pkg, name):
                v = self.rule_value(pkg, name)
                if v is UNDEF:
                    return
                yield from self.nav(pkg, v, segs, 0, env)
                return
            alias = self.b.imports.get(pkg, {}).get(name)
            if alias is not None:
                if alias[0] == "ref":
                    yield from self.ref(pkg, alias[1], list(alias[2]) + list(segs), env)
                else:
                    yield from self.ref(pkg, alias, segs, env)
                return
            return  # unbound variable used as value: undefined
        for base, e1 in self.term(pkg, head, env):
            yield from self.nav(pkg, base, segs, 0, e1)

    def _children(self, path):
        names = set()
        for p in self.b.packages:
            if len(p) > len(path) and p[:len(path)] == path:
                names.add(p[len(path)])
        if path in self.b.packages:
            names.update(n for n, d in self.b.packages[path].items() if d[0].kind != "func")
        cur = self.b.data
        for p in path:
            cur = cur.get(p) if isinstance(cur, dict) else None
        if isinstance(cur, dict):
            names.update(cur.keys())
        return sorted(names)

    def _is_virtual(self, path):
        return any(p[:len(path)] == path for p in self.b.packages)

    def _virtual_value(self, path):
        out = {}
        for n in self._children(path):
            v = self._data_get(path, n)
            if v is not UNDEF:
                out[n] = v
        return out

    def _data_get(self, path, name):
        if path in self.b.packages and name in self.b.packages[path] \
                and self.b.packages[path][name][0].kind != "func":
            return self.rule_value(path, name)
        sub = path + (name,)
        if self._is_virtual(sub):
            return self._virtual_value(sub)
        cur = self.b.data
        for p in sub:
            if isinstance(cur, dict) and p in cur:
                cur = cur[p]
            else:
                return UNDEF
        return cur

    def data_ref(self, path, segs, i, env, pkg):
        if not self._is_virtual(path):
            cur = self.b.data
            for p in path:
                if isinstance(cur, dict) and p in cur:
                    cur = cur[p]
                else:
                    return
            yield from self.nav(pkg, cur, segs, i, env)
            return
        if i == len(segs):
            yield self._virtual_value(path), env
            return
        seg = segs[i]
        if seg[0] == "var" and self.is_unbound_var(pkg, seg[1], env):
            for n in self._children(path):
                e2 = env if seg[1] == "_" else dict(env, **{seg[1]: n})
                yield from self._data_step(path, n, segs, i, e2, pkg)
            return
        for k, e2 in self.term(pkg, seg, env):
            if isinstance(k, str):
                yield from self._data_step(path, k, segs, i, e2, pkg)

    def _data_step(self, path, name, segs, i, env, pkg):
        if path in self.b.packages and name in self.b.packages[path]:
            v = self.rule_value(path, name)
            if v is not UNDEF:
                yield from self.nav(pkg, v, segs, i + 1, env)
            return
        yield from self.data_ref(path + (name,), segs, i + 1, env, pkg)

    def nav(self, pkg, value, segs, i, env):
        if i == len(segs):
            yield value, env
            return
        self.tick()
        seg = segs[i]
        if seg[0] == "var" and self.is_unbound_var(pkg, seg[1], env):
            for k, v in self.items(value):
                if seg[1] == "_":
                    e2 = env
                else:
                    e2 = dict(env)
                    e2.pop(("\x00local", seg[1]), None)
                    e2[seg[1]] = k
                yield from self.nav(pkg, v, segs, i + 1, e2)
            return
        for k, e2 in self.term(pkg, seg, env):
            if isinstance(value, dict):
                if isinstance(k, str) and k in value:
                    yield from self.nav(pkg, value[k], segs, i + 1, e2)
            elif isinstance(value, list):
                if is_num(k) and float(k).is_integer() and 0 <= int(k) < len(value):
                    yield from self.nav(pkg, value[int(k)], segs, i + 1, e2)
            elif isinstance(value, RSet):
                if k in value:
                    yield from self.nav(pkg, k, segs, i + 1, e2)


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------

ENTRY_PKG = ("guardrails",)


def compile_bundle(modules, data):
    if not modules:
        raise RegoError("bundle must contain at least one module")
    bundle = Bundle(modules, data)
    rules = bundle.packages.get(ENTRY_PKG)
    if rules is None:
        raise RegoError("bundle must define package guardrails")
    if "deny" not in rules and "warn" not in rules:
        raise RegoError("bundle must define data.guardrails.deny and data.guardrails.warn")
    for name in ("deny", "warn"):
        if name in rules and rules[name][0].kind in ("func", "object"):
            raise RegoError("data.guardrails.%s must evaluate to an array" % name)
    return bundle


def evaluate(bundle, input_doc, deadline):
    """Return (deny_list, warn_list) as JSON values.  May raise EvalTimeout
    or EvalError."""
    ev = Evaluator(bundle, input_doc, deadline)
    out = []
    for name in ("deny", "warn"):
        if not bundle.has_rule(ENTRY_PKG, name):
            out.append([])
            continue
        try:
            v = ev.rule_value(ENTRY_PKG, name)
        except RecursionError:
            raise EvalError("evaluation too deep")
        if v is UNDEF:
            out.append([])
        elif isinstance(v, (RSet, list)):
            out.append(to_json(v))
        else:
            raise EvalError("data.guardrails.%s is not an array" % name)
    return out[0], out[1]
