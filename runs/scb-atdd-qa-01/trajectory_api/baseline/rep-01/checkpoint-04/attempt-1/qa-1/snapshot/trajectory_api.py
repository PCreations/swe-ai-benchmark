#!/usr/bin/env python3
"""Agent trajectories REST API (in-memory, stdlib only)."""
import argparse
import base64
import binascii
import copy
import hashlib
import json
import re
import sys
import threading
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs, unquote

MAX_PAYLOAD = 5 * 1024 * 1024
MAX_GRAMMAR = 200000
ROLES = ("user", "system", "assistant", "environment")
STR_FIELDS = ("task", "environment", "model", "framework")
STATUSES = ("in_progress", "finalized")
IF_MATCH_RE = re.compile(r'^\s*(?:W/)?"(\d+)"\s*$')
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
DATE_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(\.\d{1,9})?Z$"
)


class ApiError(Exception):
    def __init__(self, status, code, message, field_path=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.field_path = field_path


def parse_utc(value):
    """Parse an ISO-8601 UTC 'Z' timestamp; returns aware datetime or None."""
    if not isinstance(value, str):
        return None
    m = DATE_RE.match(value)
    if not m:
        return None
    y, mo, d, h, mi, s, frac = m.groups()
    micro = 0
    if frac:
        micro = int((frac[1:] + "000000")[:6])
    try:
        return datetime(int(y), int(mo), int(d), int(h), int(mi), int(s), micro,
                        tzinfo=timezone.utc)
    except ValueError:
        return None


def fmt_utc(dt):
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def is_num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def bad(msg, path):
    return ApiError(400, "INVALID_INPUT", msg, path)


# ---------------------------------------------------------------- validation

def validate_trajectory(doc):
    if not isinstance(doc, dict):
        raise bad("request body must be a JSON object", None)

    # date
    if "date" not in doc:
        raise bad("date is required", "date")
    date = doc["date"]
    if not isinstance(date, str):
        raise bad("date must be a string", "date")
    dt = parse_utc(date)
    if dt is None:
        raise bad("date must be an ISO-8601 UTC timestamp ending with Z", "date")
    if dt > datetime.now(timezone.utc):
        raise bad("date must not be in the future", "date")

    # string fields
    for f in STR_FIELDS:
        if f not in doc:
            raise bad("%s is required" % f, f)
        v = doc[f]
        if not isinstance(v, str):
            raise bad("%s must be a string" % f, f)
        if len(v) == 0:
            raise bad("%s must be a non-empty string" % f, f)
        if len(v) > 200:
            raise bad("%s must be at most 200 characters" % f, f)

    # metrics
    if "metrics" not in doc:
        raise bad("metrics is required", "metrics")
    validate_metrics(doc["metrics"], bad)

    # trajectory
    if "trajectory" not in doc:
        raise bad("trajectory is required", "trajectory")
    traj = doc["trajectory"]
    if not isinstance(traj, list):
        raise bad("trajectory must be an array", "trajectory")
    if len(traj) < 1:
        raise bad("trajectory must contain at least one step", "trajectory")

    validate_steps(traj, "trajectory", None, None, bad)

    status = doc.get("status", "finalized")
    if not isinstance(status, str) or status not in STATUSES:
        raise bad("status must be one of in_progress, finalized", "status")
    if status == "finalized":
        check_final_shape(traj, bad, "trajectory")
    return dt


def check_final_shape(steps, err, path):
    """A finalized trajectory must contain an assistant step before its final
    step, and its final step must not be an assistant step."""
    if not steps:
        raise err("a finalized trajectory must contain at least one step", path)
    last = len(steps) - 1
    if steps[last].get("role") == "assistant":
        raise err("a finalized trajectory must not end with an assistant step",
                  "%s[%d].role" % (path, last))
    if not any(s.get("role") == "assistant" for s in steps[:last]):
        raise err("a finalized trajectory must contain an assistant step "
                  "before its final step", path)


def vfail(msg, path):
    return ApiError(422, "VALIDATION_FAILED", msg, path)


def validate_metrics(metrics, err):
    if not isinstance(metrics, dict):
        raise err("metrics must be an object", "metrics")
    if len(metrics) > 50:
        raise err("metrics must have at most 50 entries", "metrics")
    for k, v in metrics.items():
        path = "metrics.%s" % k
        if len(k) == 0:
            raise err("metrics keys must be non-empty strings", "metrics")
        if len(k) > 64:
            raise err("metrics keys must be at most 64 characters", path)
        if not (isinstance(v, (str, bool)) or is_num(v)):
            raise err("metrics values must be string, number, or boolean", path)


def validate_steps(steps, prefix, prev_out, prev_cost, bad):
    """Validate steps; running totals continue from prev_out/prev_cost.

    Returns the last assistant (output_tokens, cost)."""
    for i, step in enumerate(steps):
        base = "%s[%d]" % (prefix, i)
        if not isinstance(step, dict):
            raise bad("step must be an object", base)
        if "role" not in step:
            raise bad("role is required", base + ".role")
        role = step["role"]
        if not isinstance(role, str) or role not in ROLES:
            raise bad("role must be one of user, system, assistant, environment",
                      base + ".role")
        if "content" not in step:
            raise bad("content is required", base + ".content")
        content = step["content"]
        if not isinstance(content, str):
            raise bad("content must be a string", base + ".content")
        if len(content) == 0:
            raise bad("content must be a non-empty string", base + ".content")
        if len(content) > 50000:
            raise bad("content must be at most 50000 characters", base + ".content")

        if role == "assistant":
            for f in ("input_tokens", "output_tokens"):
                if f not in step or step[f] is None:
                    raise bad("assistant.%s is required and must not be null" % f,
                              "%s.%s" % (base, f))
                v = step[f]
                if not is_int(v):
                    raise bad("assistant.%s must be an integer" % f,
                              "%s.%s" % (base, f))
                if v < 0:
                    raise bad("assistant.%s must be >= 0" % f, "%s.%s" % (base, f))
            if "cost" not in step or step["cost"] is None:
                raise bad("assistant.cost is required and must not be null",
                          base + ".cost")
            cost = step["cost"]
            if not is_num(cost):
                raise bad("assistant.cost must be a number", base + ".cost")
            if cost < 0:
                raise bad("assistant.cost must be >= 0", base + ".cost")
            out = step["output_tokens"]
            if prev_out is not None and out < prev_out:
                raise bad("assistant.output_tokens must be cumulative and "
                          "non-decreasing across assistant steps",
                          base + ".output_tokens")
            if prev_cost is not None and cost < prev_cost:
                raise bad("assistant.cost must be cumulative and "
                          "non-decreasing across assistant steps",
                          base + ".cost")
            prev_out, prev_cost = out, cost
        else:
            for f in ("input_tokens", "output_tokens", "cost"):
                if f not in step:
                    # absent is equivalent to null for non-assistant steps
                    step[f] = None
                    continue
                if step[f] is not None:
                    raise bad("%s must be null for non-assistant steps" % f,
                              "%s.%s" % (base, f))
    return prev_out, prev_cost


# ---------------------------------------------------------------- EBNF grammars

class GrammarError(Exception):
    pass


class _NotRegular(Exception):
    pass


CAPTURE_RULES = ("TOOL_NAME", "TOOL_ARGS")
REQUIRED_RULES = ("TOOL_CALL", "TOOL_NAME", "TOOL_ARGS")
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"',
            "`": "`", "0": "\0"}


class Node(object):
    __slots__ = ("kind", "value", "children", "has_cap")

    def __init__(self, kind, value=None, children=None):
        self.kind = kind
        self.value = value
        self.children = children or []
        self.has_cap = False


def _unescape(s):
    out = []
    i = 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s) and s[i + 1] in _ESCAPES:
            out.append(_ESCAPES[s[i + 1]])
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


class CharSet(object):
    """A single-character class: a base category minus excluded chars."""
    __slots__ = ("base", "excl")
    _BASE_RE = {"any": r"[\s\S]", "letter": "[A-Za-z]", "digit": "[0-9]",
                "alnum": "[A-Za-z0-9]", "hex": "[0-9A-Fa-f]",
                "ws": "[ \t\r\n\f\v]", "newline": "\n", "tab": "\t",
                "none": "(?!)"}

    def __init__(self, base, excl=frozenset()):
        self.base = base
        self.excl = frozenset(excl)

    def test(self, c):
        if c in self.excl:
            return False
        b = self.base
        if b == "any":
            return True
        if b == "letter":
            return _is_ascii_letter(c)
        if b == "digit":
            return _is_digit(c)
        if b == "alnum":
            return _is_ascii_letter(c) or _is_digit(c)
        if b == "hex":
            return _is_digit(c) or c in "abcdefABCDEF"
        if b == "ws":
            return _is_ws(c)
        if b == "newline":
            return c == "\n"
        if b == "tab":
            return c == "\t"
        return False

    def regex(self):
        if not self.excl:
            return self._BASE_RE[self.base]
        ex = "".join(re.escape(c) if c not in "]\\^-" else "\\" + c
                     for c in sorted(self.excl))
        if self.base == "any":
            return "[^%s]" % ex
        return "(?:(?![%s])%s)" % (ex, self._BASE_RE[self.base])


def _is_ascii_letter(c):
    return ("a" <= c <= "z") or ("A" <= c <= "Z")


def _is_digit(c):
    return "0" <= c <= "9"


def _is_ws(c):
    return c in " \t\r\n\f\v"


_BUILTINS = {
    "letter": "letter", "letters": "letter", "alpha": "letter",
    "alphabetic": "letter", "alphabetic_character": "letter",
    "digit": "digit", "digits": "digit", "decimal_digit": "digit",
    "alnum": "alnum", "alphanumeric": "alnum", "letter_or_digit": "alnum",
    "hex_digit": "hex", "any": "any", "char": "any", "character": "any",
    "any_char": "any", "any_character": "any", "anychar": "any",
    "all_characters": "any", "whitespace": "ws", "white_space": "ws",
    "ws": "ws", "space": "ws", "newline": "newline", "eol": "newline",
    "tab": "tab",
}

_TOKEN_RE = re.compile(r"""
    (?P<ws>\s+)
  | (?P<comment>\(\*.*?\*\))
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<int>\d+)
  | (?P<sq>'(?:\\.|[^'\\])*')
  | (?P<dq>"(?:\\.|[^"\\])*")
  | (?P<special>\?[^?]*\?)
  | (?P<punct>[=;.,|\[\]{}()\-*])
""", re.S | re.X)

_EXCL_KEYWORDS = [
    ("double quotes", '"'), ("double quote", '"'), ("double-quote", '"'),
    ("single quotes", "'"), ("single quote", "'"), ("single-quote", "'"),
    ("apostrophes", "'"), ("apostrophe", "'"),
    ("backticks", "`"), ("backtick", "`"), ("back ticks", "`"), ("back tick", "`"),
    ("backquotes", "`"), ("backquote", "`"), ("grave", "`"),
    ("quotes", '"'), ("quote", '"'),
    ("newlines", "\n\r"), ("newline", "\n\r"), ("new line", "\n\r"),
    ("line breaks", "\n\r"), ("line break", "\n\r"), ("linebreak", "\n\r"),
    ("eol", "\n\r"), ("whitespace", " \t\r\n\f\v"), ("white space", " \t\r\n\f\v"),
    ("spaces", " "), ("space", " "), ("tabs", "\t"), ("tab", "\t"),
    ("backslashes", "\\"), ("backslash", "\\"),
    ("commas", ","), ("comma", ","), ("semicolons", ";"), ("semicolon", ";"),
    ("colons", ":"), ("colon", ":"), ("pipes", "|"), ("pipe", "|"),
    ("closing parenthesis", ")"), ("close paren", ")"), ("right paren", ")"),
    ("opening parenthesis", "("), ("open paren", "("), ("left paren", "("),
    ("closing brace", "}"), ("right brace", "}"), ("opening brace", "{"),
    ("left brace", "{"), ("closing bracket", "]"), ("right bracket", "]"),
    ("opening bracket", "["), ("left bracket", "["),
    ("less than", "<"), ("greater than", ">"), ("angle brackets", "<>"),
]
_QUOTED_RE = re.compile(r"'((?:\\.|[^'\\])*)'|\"((?:\\.|[^\"\\])*)\"|`([^`]*)`")
_EXCEPT_RE = re.compile(r"\b(?:except(?:\s+for)?|but\s+not|other\s+than|excluding|"
                        r"apart\s+from|besides|but)\b", re.I)


def _special_predicate(body):
    """Interpret the free-text of a ``? ... ?`` special sequence."""
    m = _EXCEPT_RE.search(body)
    base = body[:m.start()] if m else body
    lb = base.lower()
    if "letter" in lb or "alpha" in lb:
        if "digit" in lb or "number" in lb or "alnum" in lb or "alphanum" in lb:
            basef = "alnum"
        else:
            basef = "letter"
    elif "digit" in lb or "number" in lb:
        basef = "digit"
    elif "whitespace" in lb or "white space" in lb:
        basef = "ws"
    elif "newline" in lb or "new line" in lb:
        basef = "newline"
    else:
        basef = "any"
    if not m:
        return CharSet(basef)
    rest = body[m.end():]
    excl = set()
    for q in _QUOTED_RE.finditer(rest):
        s = q.group(1) if q.group(1) is not None else (
            q.group(2) if q.group(2) is not None else q.group(3))
        excl.update(_unescape(s))
    rest = _QUOTED_RE.sub(" ", rest)
    low = rest.lower()
    for kw, chars in _EXCL_KEYWORDS:
        if kw in low:
            excl.update(chars)
            low = low.replace(kw, " ")
    for tok in low.split():
        tok = tok.strip()
        if len(tok) == 1 and not tok.isalnum():
            excl.add(tok)
    return CharSet(basef, excl)


class Grammar(object):
    def __init__(self, text):
        self.rules = {}
        self._toks = self._tokenize(text)
        self._i = 0
        self._parse()
        for r in REQUIRED_RULES:
            if r not in self.rules:
                raise GrammarError("missing required nonterminal %s" % r)
        self._resolve()
        self.start = Node("ref", "TOOL_CALL")
        self.start.has_cap = True
        self.regex = None
        self.groups = []
        try:
            pat = self._to_regex(self.rules["TOOL_CALL"], ())
            if len(pat) <= 2000000:
                self.regex = re.compile(pat)
        except (_NotRegular, re.error, RecursionError, OverflowError):
            self.regex = None
            self.groups = []

    def _to_regex(self, node, stack):
        k = node.kind
        if k == "lit":
            return re.escape(node.value)
        if k == "cls":
            return node.value.regex()
        if k == "empty":
            return ""
        if k == "seq":
            return "".join("(?:%s)" % self._to_regex(c, stack) for c in node.children)
        if k == "alt":
            return "(?:%s)" % "|".join(self._to_regex(c, stack) for c in node.children)
        if k == "opt":
            return "(?:%s)?" % self._to_regex(node.children[0], stack)
        if k == "rep":
            return "(?:%s)*" % self._to_regex(node.children[0], stack)
        if k == "ref":
            name = node.value
            if name in stack:
                raise _NotRegular()
            if name in CAPTURE_RULES:
                self.groups.append(name)
                return "(%s)" % self._to_regex(self.rules[name], stack + (name,))
            return "(?:%s)" % self._to_regex(self.rules[name], stack + (name,))
        raise _NotRegular()

    # -- tokenizer / parser
    def _tokenize(self, text):
        toks = []
        pos = 0
        n = len(text)
        while pos < n:
            m = _TOKEN_RE.match(text, pos)
            if not m:
                raise GrammarError("unexpected character at offset %d" % pos)
            kind = m.lastgroup
            val = m.group(kind)
            pos = m.end()
            if kind in ("ws", "comment"):
                continue
            toks.append((kind, val))
        toks.append(("eof", None))
        return toks

    def _peek(self):
        return self._toks[self._i]

    def _next(self):
        t = self._toks[self._i]
        self._i += 1
        return t

    def _expect(self, val):
        t = self._next()
        if t != ("punct", val):
            raise GrammarError("expected %r" % val)

    def _parse(self):
        if self._peek()[0] == "eof":
            raise GrammarError("empty grammar")
        while self._peek()[0] != "eof":
            kind, name = self._next()
            if kind != "ident":
                raise GrammarError("expected rule name")
            self._expect("=")
            body = self._alt()
            t = self._next()
            if t not in (("punct", ";"), ("punct", ".")):
                raise GrammarError("expected ';' after rule %s" % name)
            if name in self.rules:
                raise GrammarError("duplicate rule %s" % name)
            self.rules[name] = body

    def _alt(self):
        items = [self._seq()]
        while self._peek() == ("punct", "|"):
            self._next()
            items.append(self._seq())
        return items[0] if len(items) == 1 else Node("alt", children=items)

    def _seq(self):
        items = [self._exc()]
        while self._peek() == ("punct", ","):
            self._next()
            items.append(self._exc())
        return items[0] if len(items) == 1 else Node("seq", children=items)

    def _exc(self):
        a = self._term()
        if self._peek() == ("punct", "-"):
            self._next()
            b = self._term()
            return Node("exc", children=[a, b])
        return a

    def _term(self):
        if self._peek()[0] == "int":
            count = int(self._next()[1])
            self._expect("*")
            p = self._primary()
            if count == 0:
                return Node("empty")
            return Node("seq", children=[p] * count) if count > 1 else p
        return self._primary()

    def _primary(self):
        kind, val = self._peek()
        if kind in ("sq", "dq"):
            self._next()
            s = _unescape(val[1:-1])
            return Node("lit", s) if s else Node("empty")
        if kind == "special":
            self._next()
            return Node("cls", _special_predicate(val[1:-1]))
        if kind == "ident":
            self._next()
            return Node("ref", val)
        if kind == "punct" and val in ("[", "{", "("):
            self._next()
            inner = self._alt()
            close = {"[": "]", "{": "}", "(": ")"}[val]
            self._expect(close)
            if val == "[":
                return Node("opt", children=[inner])
            if val == "{":
                return Node("rep", children=[inner])
            return inner
        if kind == "eof" or (kind == "punct" and val in (",", "|", ";", ".", "]", "}", ")", "-")):
            return Node("empty")
        raise GrammarError("unexpected token %r" % (val,))

    # -- resolution
    def _resolve(self):
        # replace refs to undefined rules with builtins (or never-matching)
        def walk(node, seen):
            if id(node) in seen:
                return
            seen.add(id(node))
            if node.kind == "ref" and node.value not in self.rules:
                key = node.value.lower()
                node.kind = "cls"
                node.value = CharSet(_BUILTINS.get(key, "none"))
            for c in node.children:
                walk(c, seen)
        seen = set()
        for body in self.rules.values():
            walk(body, seen)
        # rules that can (transitively) reach a capture rule
        reach = set(CAPTURE_RULES)

        def refs(node, acc, seen):
            if id(node) in seen:
                return
            seen.add(id(node))
            if node.kind == "ref":
                acc.add(node.value)
            for c in node.children:
                refs(c, acc, seen)
        rule_refs = {}
        for name, body in self.rules.items():
            acc = set()
            refs(body, acc, set())
            rule_refs[name] = acc
        changed = True
        while changed:
            changed = False
            for name, rs in rule_refs.items():
                if name not in reach and rs & reach:
                    reach.add(name)
                    changed = True

        def mark(node, seen):
            if id(node) in seen:
                return node.has_cap
            seen.add(id(node))
            hc = node.kind == "ref" and node.value in reach
            for c in node.children:
                if mark(c, seen):
                    hc = True
            node.has_cap = hc
            return hc
        seen = set()
        for body in self.rules.values():
            mark(body, seen)

    # -- extraction
    def extract(self, text):
        if self.regex is None:
            return _Matcher(self, text).scan()
        out = []
        for m in self.regex.finditer(text):
            if m.end() <= m.start():
                continue
            name = args = None
            for gi, gname in enumerate(self.groups, 1):
                if m.start(gi) < 0:
                    continue
                if gname == "TOOL_NAME" and name is None:
                    name = (m.start(gi), m.end(gi))
                elif gname == "TOOL_ARGS" and args is None:
                    args = (m.start(gi), m.end(gi))
            if name is not None and args is not None:
                out.append((m.start(), m.end(), name[0], name[1], args[0], args[1]))
        return out


class _Matcher(object):
    def __init__(self, grammar, text):
        self.g = grammar
        self.rules = grammar.rules
        self.text = text
        self.n = len(text)
        self.memo = {}
        self.seq_memo = {}

    def ends(self, node, pos):
        key = (id(node), pos)
        r = self.memo.get(key)
        if r is not None:
            return r
        k = node.kind
        text = self.text
        if k == "lit":
            s = node.value
            r = frozenset((pos + len(s),)) if text.startswith(s, pos) else frozenset()
        elif k == "cls":
            r = frozenset((pos + 1,)) \
                if pos < self.n and node.value.test(text[pos]) else frozenset()
        elif k == "empty":
            r = frozenset((pos,))
        elif k == "ref":
            self.memo[key] = frozenset()  # left-recursion guard
            r = self.ends(self.rules[node.value], pos)
        elif k == "seq":
            r = self.seq_ends(node, 0, pos)
        elif k == "alt":
            acc = set()
            for c in node.children:
                acc |= self.ends(c, pos)
            r = frozenset(acc)
        elif k == "opt":
            r = frozenset({pos} | self.ends(node.children[0], pos))
        elif k == "rep":
            self.memo[key] = frozenset((pos,))
            child = node.children[0]
            reached = {pos}
            stack = [pos]
            while stack:
                p = stack.pop()
                for e in self.ends(child, p):
                    if e not in reached:
                        reached.add(e)
                        stack.append(e)
            r = frozenset(reached)
        elif k == "exc":
            a = self.ends(node.children[0], pos)
            b = self.ends(node.children[1], pos)
            r = a - b
        else:  # pragma: no cover
            r = frozenset()
        self.memo[key] = r
        return r

    def seq_ends(self, node, i, pos):
        key = (id(node), i, pos)
        r = self.seq_memo.get(key)
        if r is not None:
            return r
        if i == len(node.children):
            r = frozenset((pos,))
        else:
            acc = set()
            for m in self.ends(node.children[i], pos):
                acc |= self.seq_ends(node, i + 1, m)
            r = frozenset(acc)
        self.seq_memo[key] = r
        return r

    def derive(self, node, s, e, active):
        """Return list of (name, start, end) captures for a derivation of node
        spanning [s, e), or None if no derivation exists."""
        if not node.has_cap:
            return []
        k = node.kind
        if k == "ref":
            if node.value in CAPTURE_RULES:
                return [(node.value, s, e)]
            key = (id(node), s, e)
            if key in active:
                return None
            active.add(key)
            try:
                return self.derive(self.rules[node.value], s, e, active)
            finally:
                active.discard(key)
        if k == "seq":
            return self.derive_seq(node, 0, s, e, active)
        if k == "alt":
            for c in node.children:
                if e in self.ends(c, s):
                    d = self.derive(c, s, e, active)
                    if d is not None:
                        return d
            return None
        if k == "opt":
            c = node.children[0]
            if e in self.ends(c, s):
                d = self.derive(c, s, e, active)
                if d is not None:
                    return d
            return [] if s == e else None
        if k == "rep":
            child = node.children[0]
            caps = []
            cur = s
            while cur != e:
                progressed = False
                for m in sorted(self.ends(child, cur), reverse=True):
                    if cur < m <= e and e in self.ends(node, m):
                        d = self.derive(child, cur, m, active)
                        if d is not None:
                            caps.extend(d)
                            cur = m
                            progressed = True
                            break
                if not progressed:
                    return None
            return caps
        if k == "exc":
            return self.derive(node.children[0], s, e, active)
        return []

    def derive_seq(self, node, i, s, e, active):
        if i == len(node.children):
            return [] if s == e else None
        child = node.children[i]
        for m in sorted(self.ends(child, s), reverse=True):
            if m <= e and e in self.seq_ends(node, i + 1, m):
                a = self.derive(child, s, m, active)
                if a is None:
                    continue
                b = self.derive_seq(node, i + 1, m, e, active)
                if b is None:
                    continue
                return a + b
        return None

    def scan(self):
        """Return list of (start, end, name_start, name_end, args_start,
        args_end) in character offsets, non-overlapping, leftmost-longest."""
        out = []
        pos = 0
        start = self.g.start
        body = self.rules["TOOL_CALL"]
        while pos < self.n:
            ends = [x for x in self.ends(start, pos) if x > pos]
            found = False
            for e in sorted(ends, reverse=True):
                d = self.derive(body, pos, e, set())
                if d is None:
                    continue
                name = next((c for c in d if c[0] == "TOOL_NAME"), None)
                args = next((c for c in d if c[0] == "TOOL_ARGS"), None)
                if name is not None and args is not None:
                    out.append((pos, e, name[1], name[2], args[1], args[2]))
                pos = e
                found = True
                break
            if not found:
                pos += 1
        return out


def _byte_offsets(text):
    """Map char offset -> UTF-8 byte offset (list of len(text)+1)."""
    offs = [0] * (len(text) + 1)
    b = 0
    for i, ch in enumerate(text):
        offs[i] = b
        o = ord(ch)
        b += 1 if o < 0x80 else 2 if o < 0x800 else 3 if o < 0x10000 else 4
    offs[len(text)] = b
    return offs


def parse_tool_calls(grammar, steps):
    """Deterministically extract tool calls from assistant steps."""
    calls = []
    for idx, step in enumerate(steps):
        if step.get("role") != "assistant":
            continue
        content = step.get("content")
        if not isinstance(content, str) or not content:
            continue
        try:
            matches = grammar.extract(content)
        except Exception:  # a step that fails to parse yields zero calls
            matches = []
        if not matches:
            continue
        offs = _byte_offsets(content)
        items = []
        for (s, e, ns, ne, as_, ae) in matches:
            items.append({
                "step_index": idx,
                "name": content[ns:ne],
                "args_raw": content[as_:ae],
                "span": {"start": offs[s], "end": offs[e]},
            })
        items.sort(key=lambda c: (c["span"]["start"], c["span"]["end"],
                                  c["name"], c["args_raw"]))
        calls.extend(items)
    return calls


# ---------------------------------------------------------------- storage

class Store:
    def __init__(self):
        self.lock = threading.Lock()
        self.items = {}
        # name -> {"versions": [ver dict...], "active": int|None}
        self.envs = {}

    def active_grammar(self, env):
        """Must be called with lock held. Returns (version, Grammar) or (None, None)."""
        e = self.envs.get(env)
        if not e or e["active"] is None:
            return None, None
        v = e["versions"][e["active"] - 1]
        return v["version"], v["compiled"]

    def grammar_for(self, env, version):
        e = self.envs.get(env)
        if not e or version is None or version < 1 or version > len(e["versions"]):
            return None
        return e["versions"][version - 1]["compiled"]

    def add(self, doc, dt, lineage=None):
        final_out = 0
        final_cost = 0
        has_assistant = False
        for s in doc["trajectory"]:
            if s["role"] == "assistant":
                final_out = s["output_tokens"]
                final_cost = s["cost"]
                has_assistant = True
        status = doc.get("status", "finalized")
        doc["status"] = status
        now = fmt_utc(datetime.now(timezone.utc))
        rec = {
            "id": str(uuid.uuid4()),
            "doc": doc,
            "dt": dt,
            "status": status,
            "rev": 1,
            "steps": len(doc["trajectory"]),
            "final_output_tokens": final_out,
            "final_cost": final_cost,
            "has_assistant": has_assistant,
            "created_at": now,
            "updated_at": now,
            "finalized_at": now if status == "finalized" else None,
            "lineage": lineage or {"parent_id": None, "parent_rev": None,
                                   "forked_from_step": None, "branch": None},
            "search_text": [doc["task"].lower()] +
                           [s["content"].lower() for s in doc["trajectory"]],
            "environment_version": None,
            "tool_calls": [],
        }
        with self.lock:
            ver, gram = self.active_grammar(doc["environment"])
            if gram is not None:
                rec["environment_version"] = ver
                rec["tool_calls"] = parse_tool_calls(gram, doc["trajectory"])
            self.items[rec["id"]] = rec
        return rec

    def get(self, tid):
        with self.lock:
            return self.items.get(tid)

    def all(self):
        with self.lock:
            return list(self.items.values())


STORE = Store()


def summary(rec):
    d = rec["doc"]
    return {
        "id": rec["id"],
        "date": d["date"],
        "task": d["task"],
        "environment": d["environment"],
        "model": d["model"],
        "framework": d["framework"],
        "metrics": d["metrics"],
        "steps": rec["steps"],
        "final_output_tokens": rec["final_output_tokens"],
        "final_cost": rec["final_cost"],
        "status": rec["status"],
        "rev": rec["rev"],
        "lineage": dict(rec["lineage"]),
        "environment_version": rec["environment_version"],
        "tool_call_count": len(rec["tool_calls"]),
    }


def check_rev(header, rec):
    m = IF_MATCH_RE.match(header) if header is not None else None
    if m is None or int(m.group(1)) != rec["rev"]:
        raise ApiError(409, "REV_CONFLICT",
                       "rev mismatch; fetch latest trajectory and retry", None)


def check_mutable(rec):
    if rec["status"] != "in_progress":
        raise ApiError(409, "ALREADY_FINALIZED",
                       "trajectory is finalized and cannot be mutated", None)


def append_steps(rec, if_match, body):
    """Must be called with STORE.lock held."""
    check_mutable(rec)
    check_rev(if_match, rec)
    if not isinstance(body, dict):
        raise vfail("request body must be a JSON object", None)
    if "steps" not in body:
        raise vfail("steps is required", "steps")
    steps = body["steps"]
    if not isinstance(steps, list):
        raise vfail("steps must be an array", "steps")
    if len(steps) < 1 or len(steps) > 100:
        raise vfail("steps must contain between 1 and 100 items", "steps")
    prev_out = rec["final_output_tokens"] if rec["has_assistant"] else None
    prev_cost = rec["final_cost"] if rec["has_assistant"] else None
    last_out, last_cost = validate_steps(steps, "steps", prev_out, prev_cost, vfail)
    rec["doc"]["trajectory"].extend(steps)
    if last_out is not None:
        rec["final_output_tokens"] = last_out
        rec["final_cost"] = last_cost
        rec["has_assistant"] = True
    rec["steps"] = len(rec["doc"]["trajectory"])
    rec["search_text"].extend(s["content"].lower() for s in steps)
    env = rec["doc"]["environment"]
    gram = None
    if rec["environment_version"] is not None:
        gram = STORE.grammar_for(env, rec["environment_version"])
    else:
        ver, gram = STORE.active_grammar(env)
        if gram is not None:
            rec["environment_version"] = ver
    if gram is not None:
        rec["tool_calls"] = parse_tool_calls(gram, rec["doc"]["trajectory"])
    rec["rev"] += 1
    rec["updated_at"] = fmt_utc(datetime.now(timezone.utc))
    return {
        "id": rec["id"],
        "status": rec["status"],
        "rev": rec["rev"],
        "appended": len(steps),
        "steps": rec["steps"],
        "final_output_tokens": rec["final_output_tokens"],
        "final_cost": rec["final_cost"],
        "updated_at": rec["updated_at"],
    }


def finalize(rec, if_match, body):
    """Must be called with STORE.lock held. body is None when absent."""
    check_mutable(rec)
    check_rev(if_match, rec)
    metrics = None
    if body is not None:
        if not isinstance(body, dict):
            raise vfail("request body must be a JSON object", None)
        if "metrics" in body:
            metrics = body["metrics"]
            validate_metrics(metrics, vfail)
    check_final_shape(rec["doc"]["trajectory"], vfail, "trajectory")
    if metrics is not None:
        rec["doc"]["metrics"] = metrics
    rec["status"] = "finalized"
    rec["doc"]["status"] = "finalized"
    rec["rev"] += 1
    now = fmt_utc(datetime.now(timezone.utc))
    rec["updated_at"] = now
    rec["finalized_at"] = now
    return {
        "id": rec["id"],
        "status": rec["status"],
        "rev": rec["rev"],
        "steps": rec["steps"],
        "final_output_tokens": rec["final_output_tokens"],
        "final_cost": rec["final_cost"],
        "metrics": rec["doc"]["metrics"],
        "finalized_at": now,
    }


def fork(parent, if_match, body):
    """Must be called with STORE.lock held. Returns (doc, dt, lineage)."""
    check_rev(if_match, parent)
    if not isinstance(body, dict):
        raise vfail("request body must be a JSON object", None)
    if "up_to_step" not in body:
        raise vfail("up_to_step is required", "up_to_step")
    up = body["up_to_step"]
    if not is_int(up):
        raise vfail("up_to_step must be an integer", "up_to_step")
    if up < 0 or up >= parent["steps"]:
        raise ApiError(422, "INVALID_FORK_POINT",
                       "up_to_step must be within [0, parent.steps-1]", "up_to_step")

    status = body.get("status", "in_progress")
    if status is None:
        status = "in_progress"
    if not isinstance(status, str) or status not in STATUSES:
        raise vfail("status must be one of in_progress, finalized", "status")

    if "date" in body and body["date"] is not None:
        date = body["date"]
        dt = parse_utc(date)
        if dt is None:
            raise vfail("date must be an ISO-8601 UTC timestamp ending with Z", "date")
        if dt > datetime.now(timezone.utc):
            raise vfail("date must not be in the future", "date")
    else:
        dt = datetime.now(timezone.utc).replace(microsecond=0)
        date = fmt_utc(dt)

    pdoc = parent["doc"]
    doc = {"date": date}
    for f in STR_FIELDS:
        if f in body and body[f] is not None:
            v = body[f]
            if not isinstance(v, str):
                raise vfail("%s must be a string" % f, f)
            if len(v) == 0:
                raise vfail("%s must be a non-empty string" % f, f)
            if len(v) > 200:
                raise vfail("%s must be at most 200 characters" % f, f)
            doc[f] = v
        else:
            doc[f] = pdoc[f]

    metrics = body.get("metrics")
    if metrics is None:
        metrics = {}
    validate_metrics(metrics, vfail)
    doc["metrics"] = metrics

    branch = body.get("branch")
    if branch is not None:
        if not isinstance(branch, str):
            raise vfail("branch must be a string", "branch")
        branch = branch.strip()
        if len(branch) > 64:
            raise vfail("branch must be at most 64 characters", "branch")
        if branch == "":
            branch = None

    append = body.get("append")
    if append is None:
        append = []
    if not isinstance(append, list):
        raise vfail("append must be an array", "append")
    if len(append) > 100:
        raise vfail("append must contain at most 100 items", "append")
    if status == "finalized" and append:
        raise vfail("status finalized is only allowed when append is empty; "
                    "use the finalize endpoint instead", "status")

    prefix = copy.deepcopy(pdoc["trajectory"][:up + 1])
    prev_out = prev_cost = None
    for s in prefix:
        if s["role"] == "assistant":
            prev_out, prev_cost = s["output_tokens"], s["cost"]
    validate_steps(append, "append", prev_out, prev_cost, vfail)
    traj = prefix + copy.deepcopy(append)
    doc["trajectory"] = traj
    doc["status"] = status
    lineage = {"parent_id": parent["id"], "parent_rev": parent["rev"],
               "forked_from_step": up, "branch": branch}
    return doc, dt, lineage


# ---------------------------------------------------------------- queries

def qerr(msg, path):
    return ApiError(400, "INVALID_QUERY", msg, path)


def get_param(params, name):
    vals = params.get(name)
    if not vals:
        return None
    return vals[0]


def parse_filters(params):
    f = {}
    for k in STR_FIELDS:
        v = get_param(params, k)
        if v is not None:
            f[k] = v
    for k in ("start", "end"):
        v = get_param(params, k)
        if v is not None:
            dt = parse_utc(v)
            if dt is None:
                raise qerr("%s must be an ISO-8601 UTC timestamp ending with Z" % k, k)
            f[k] = dt
    q = get_param(params, "q")
    if q is not None and q != "":
        f["q"] = q.lower()
    st = get_param(params, "status")
    if st is not None and st != "":
        if st not in STATUSES:
            raise qerr("status must be one of in_progress, finalized", "status")
        f["status"] = st
    pid = get_param(params, "parent_id")
    if pid is not None and pid != "":
        if not re.match(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", pid.lower()):
            raise qerr("parent_id must be a valid UUID", "parent_id")
        f["parent_id"] = pid.lower()
    hp = get_param(params, "has_parent")
    if hp is not None and hp != "":
        if hp.lower() not in ("true", "false"):
            raise qerr("has_parent must be true or false", "has_parent")
        f["has_parent"] = hp.lower() == "true"
    ht = get_param(params, "has_tools")
    if ht is not None and ht != "":
        if ht.lower() not in ("true", "false"):
            raise qerr("has_tools must be true or false", "has_tools")
        f["has_tools"] = ht.lower() == "true"
    tn = get_param(params, "tool_name")
    if tn is not None and tn != "":
        f["tool_name"] = tn
    ev = get_param(params, "env_version")
    if ev is not None and ev != "":
        if not re.fullmatch(r"[0-9]+", ev.strip()):
            raise qerr("env_version must be a positive integer", "env_version")
        f["env_version"] = int(ev.strip())
    return f


def apply_filters(records, f):
    out = []
    for r in records:
        d = r["doc"]
        ok = True
        for k in STR_FIELDS:
            if k in f and d[k] != f[k]:
                ok = False
                break
        if not ok:
            continue
        if "start" in f and r["dt"] < f["start"]:
            continue
        if "end" in f and r["dt"] >= f["end"]:
            continue
        if "status" in f and r["status"] != f["status"]:
            continue
        if "parent_id" in f and r["lineage"]["parent_id"] != f["parent_id"]:
            continue
        if "has_parent" in f and \
                (r["lineage"]["parent_id"] is not None) != f["has_parent"]:
            continue
        if "q" in f and not any(f["q"] in t for t in r["search_text"]):
            continue
        if "has_tools" in f and (len(r["tool_calls"]) > 0) != f["has_tools"]:
            continue
        if "tool_name" in f and not any(c["name"] == f["tool_name"]
                                        for c in r["tool_calls"]):
            continue
        if "env_version" in f and r["environment_version"] != f["env_version"]:
            continue
        out.append(r)
    return out


def encode_cursor(offset):
    raw = json.dumps({"offset": offset}, separators=(",", ":")).encode()
    return base64.b64encode(raw).decode()


def decode_cursor(c):
    try:
        s = c.strip()
        pad = "=" * (-len(s) % 4)
        try:
            raw = base64.b64decode(s + pad, validate=True)
        except (binascii.Error, ValueError):
            raw = base64.urlsafe_b64decode(s + pad)
        obj = json.loads(raw.decode("utf-8"))
        off = obj["offset"]
        if not is_int(off) or off < 0:
            raise ValueError
        return off
    except Exception:
        raise qerr("cursor is invalid", "cursor")


def search(params):
    f = parse_filters(params)
    limit = 50
    lv = get_param(params, "limit")
    if lv is not None:
        if not re.fullmatch(r"\d+", lv.strip() if lv else ""):
            raise qerr("limit must be an integer between 1 and 100", "limit")
        limit = int(lv)
        if limit < 1 or limit > 100:
            raise qerr("limit must be an integer between 1 and 100", "limit")
    offset = 0
    cv = get_param(params, "cursor")
    if cv is not None and cv != "":
        offset = decode_cursor(cv)
    recs = apply_filters(STORE.all(), f)
    recs.sort(key=lambda r: r["id"])
    recs.sort(key=lambda r: r["dt"], reverse=True)
    page = recs[offset:offset + limit]
    nxt = encode_cursor(offset + limit) if offset + limit < len(recs) else None
    return {"items": [summary(r) for r in page], "next_cursor": nxt}


def round3(x):
    return float(Decimal(repr(float(x))).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP))


def bucket_start(dt, window):
    d = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    if window == "day":
        return d
    if window == "week":
        return d - timedelta(days=d.weekday())
    if window == "month":
        return d.replace(day=1)
    return None


def report(params):
    group_by = get_param(params, "group_by")
    if group_by is None or group_by == "":
        group_by = "none"
    if group_by not in ("task", "model", "environment", "none"):
        raise qerr("group_by must be one of task, model, environment, none", "group_by")
    window = get_param(params, "window")
    if window is None or window == "":
        window = "none"
    if window not in ("day", "week", "month", "none"):
        raise qerr("window must be one of day, week, month, none", "window")
    f = parse_filters(params)
    recs = apply_filters(STORE.all(), f)

    groups = {}
    for r in recs:
        b = bucket_start(r["dt"], window) if window != "none" else None
        g = r["doc"][group_by] if group_by != "none" else None
        groups.setdefault((b, g), []).append(r)

    if group_by == "none" and window == "none" and not groups:
        groups[(None, None)] = []

    rows = []
    for (b, g), rs in groups.items():
        n = len(rs)
        sum_cost = 0
        for r in rs:
            sum_cost += r["final_cost"]
        rows.append({
            "bucket": fmt_utc(b) if b is not None else None,
            "group": {group_by: g} if group_by != "none" else None,
            "count_runs": n,
            "sum_cost": sum_cost,
            "avg_steps": round3(sum(r["steps"] for r in rs) / n) if n else 0.0,
            "avg_output_tokens": round3(sum(r["final_output_tokens"] for r in rs) / n)
            if n else 0.0,
            "_b": b,
            "_g": g,
        })

    def key(row):
        b = row["_b"]
        return (b is None, b or datetime.min.replace(tzinfo=timezone.utc),
                row["_g"] or "", row["count_runs"], row["sum_cost"])

    rows.sort(key=key)
    for row in rows:
        del row["_b"]
        del row["_g"]
    return {"rows": rows}


def totals(rec):
    out = []
    cum_out = 0
    cum_cost = 0.0
    for i, s in enumerate(rec["doc"]["trajectory"]):
        if s["role"] == "assistant":
            cum_out = s["output_tokens"]
            cum_cost = s["cost"]
        out.append({
            "step_index": i,
            "role": s["role"],
            "cumulative_output_tokens": cum_out,
            "cumulative_cost": cum_cost,
        })
    return {"id": rec["id"], "running_totals": out}


# ---------------------------------------------------------------- environments

def create_env_version(name, body):
    if not isinstance(body, dict):
        raise bad("request body must be a JSON object", None)
    if "grammar" not in body or body["grammar"] is None:
        raise bad("grammar is required", "grammar")
    grammar = body["grammar"]
    if not isinstance(grammar, str):
        raise bad("grammar must be a string", "grammar")
    if grammar.strip() == "":
        raise bad("grammar must be a non-empty string", "grammar")
    gbytes = grammar.encode("utf-8")
    if len(gbytes) > MAX_GRAMMAR:
        raise bad("grammar must be at most 200000 bytes", "grammar")
    activate = body.get("activate", False)
    if activate is None:
        activate = False
    if not isinstance(activate, bool):
        raise bad("activate must be a boolean", "activate")
    notes = body.get("notes")
    if notes is not None:
        if not isinstance(notes, str):
            raise bad("notes must be a string", "notes")
        if len(notes) > 500:
            raise bad("notes must be at most 500 characters", "notes")
    try:
        compiled = Grammar(grammar)
    except GrammarError as e:
        raise ApiError(422, "INVALID_GRAMMAR", "invalid grammar: %s" % e, "grammar")
    except RecursionError:
        raise ApiError(422, "INVALID_GRAMMAR", "invalid grammar: nesting too deep",
                       "grammar")

    with STORE.lock:
        env = STORE.envs.get(name)
        new_env = env is None
        if new_env:
            env = {"versions": [], "active": None}
        version = len(env["versions"]) + 1
        ver = {
            "version": version,
            "grammar": grammar,
            "compiled": compiled,
            "created_at": fmt_utc(datetime.now(timezone.utc)),
            "notes": notes,
            "grammar_sha256": hashlib.sha256(gbytes).hexdigest(),
            "grammar_len": len(gbytes),
        }
        if activate:
            # compute everything first; commit only if all succeed
            try:
                updates = []
                for rec in STORE.items.values():
                    if rec["doc"]["environment"] == name:
                        updates.append((rec, parse_tool_calls(
                            compiled, rec["doc"]["trajectory"])))
            except Exception:
                raise ApiError(500, "INTERNAL", "reparse failed", None)
            for rec, calls in updates:
                rec["environment_version"] = version
                rec["tool_calls"] = calls
            env["active"] = version
        env["versions"].append(ver)
        if new_env:
            STORE.envs[name] = env
        return {
            "environment": name,
            "version": version,
            "active": env["active"] == version,
            "created_at": ver["created_at"],
            "grammar_sha256": ver["grammar_sha256"],
            "grammar_len": ver["grammar_len"],
        }


def list_versions(name):
    with STORE.lock:
        env = STORE.envs.get(name)
        if not env or not env["versions"]:
            raise ApiError(404, "NOT_FOUND", "environment has no versions", None)
        return {
            "environment": name,
            "active_version": env["active"],
            "items": [{"version": v["version"],
                       "active": v["version"] == env["active"],
                       "created_at": v["created_at"],
                       "notes": v["notes"]}
                      for v in reversed(env["versions"])],
        }


# ---------------------------------------------------------------- HTTP

def _reject_constant(name):
    raise ValueError("invalid constant %s" % name)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "AgentTrajectoriesAPI/1.0"

    def log_message(self, fmt, *args):
        pass

    def send_json(self, status, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_error_json(self, err):
        self.send_json(err.status, {"error": {
            "code": err.code, "message": err.message, "field_path": err.field_path}})

    def _drain(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        remaining = n
        while remaining > 0:
            chunk = self.rfile.read(min(65536, remaining))
            if not chunk:
                break
            remaining -= len(chunk)

    def _dispatch(self, method):
        try:
            parts = urlsplit(self.path)
            path = parts.path.rstrip("/") or "/"
            params = parse_qs(parts.query, keep_blank_values=True)
            segs = [s for s in path.split("/") if s]
            if segs == ["trajectories"]:
                if method == "POST":
                    return self.send_json(201, self.create())
                if method == "GET":
                    return self.send_json(200, search(params))
                raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
            if len(segs) == 3 and segs[0] == "trajectories" and \
                    segs[2] in ("steps", "finalize"):
                if method != "POST":
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
                return self.send_json(200, self.mutate(segs[1], segs[2]))
            if len(segs) == 3 and segs[0] == "trajectories" and segs[2] == "fork":
                if method != "POST":
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
                return self.send_json(201, self.do_fork(segs[1]))
            if len(segs) in (2, 3) and segs[0] == "trajectories" and \
                    (len(segs) == 2 or segs[2] == "totals"):
                if method != "GET":
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
                with STORE.lock:
                    rec = STORE.items.get(segs[1])
                    if rec is None:
                        raise ApiError(404, "NOT_FOUND", "trajectory not found", None)
                    if len(segs) == 3:
                        out = totals(rec)
                    else:
                        out = {
                            "id": rec["id"],
                            "status": rec["status"],
                            "rev": rec["rev"],
                            "record": dict(rec["doc"],
                                           trajectory=list(rec["doc"]["trajectory"])),
                            "derived": {
                                "steps": rec["steps"],
                                "final_output_tokens": rec["final_output_tokens"],
                                "final_cost": rec["final_cost"],
                                "tool_calls": copy.deepcopy(rec["tool_calls"]),
                                "tool_call_count": len(rec["tool_calls"]),
                            },
                            "environment_version": rec["environment_version"],
                            "created_at": rec["created_at"],
                            "updated_at": rec["updated_at"],
                            "finalized_at": rec["finalized_at"],
                            "lineage": dict(rec["lineage"]),
                        }
                return self.send_json(200, out)
            if len(segs) == 3 and segs[0] == "environments" and segs[2] == "versions":
                name = unquote(segs[1])
                if method == "POST":
                    return self.send_json(201, self.upload_grammar(name))
                if method == "GET":
                    return self.send_json(200, list_versions(name))
                raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
            if segs == ["reports"]:
                if method != "GET":
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "method not allowed")
                return self.send_json(200, report(params))
            raise ApiError(404, "NOT_FOUND", "route not found")
        except ApiError as e:
            if method == "POST":
                self.close_connection = True
            self.send_error_json(e)
        except Exception as e:  # pragma: no cover
            self.send_error_json(ApiError(500, "INTERNAL_ERROR", str(e)))

    def upload_grammar(self, name):
        ctype = self.headers.get("Content-Type", "")
        media = ctype.split(";")[0].strip().lower()
        if media != "application/json":
            self._drain()
            raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE",
                           "Content-Type must be application/json")
        cl = self.headers.get("Content-Length")
        try:
            n = int(cl) if cl is not None else 0
        except ValueError:
            raise ApiError(400, "INVALID_INPUT", "invalid Content-Length")
        if n > MAX_PAYLOAD:
            raise ApiError(413, "PAYLOAD_TOO_LARGE", "payload exceeds 5 MB limit")
        raw = self.rfile.read(n) if n > 0 else b""
        try:
            body = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
        except Exception:
            raise ApiError(400, "INVALID_INPUT", "request body must be valid JSON")
        return create_env_version(name, body)

    def create(self):
        ctype = self.headers.get("Content-Type", "")
        media = ctype.split(";")[0].strip().lower()
        if media != "application/json":
            self._drain()
            raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE",
                           "Content-Type must be application/json")
        cl = self.headers.get("Content-Length")
        if cl is None:
            raise ApiError(400, "INVALID_INPUT", "Content-Length is required")
        try:
            n = int(cl)
        except ValueError:
            raise ApiError(400, "INVALID_INPUT", "invalid Content-Length")
        if n > MAX_PAYLOAD:
            raise ApiError(413, "PAYLOAD_TOO_LARGE", "payload exceeds 5 MB limit")
        raw = self.rfile.read(n) if n > 0 else b""
        try:
            doc = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
        except Exception:
            raise ApiError(400, "INVALID_INPUT", "request body must be valid JSON")
        dt = validate_trajectory(doc)
        rec = STORE.add(doc, dt)
        out = summary(rec)
        out["created_at"] = rec["created_at"]
        return out

    def mutate(self, tid, action):
        if STORE.get(tid) is None:
            self._drain()
            raise ApiError(404, "NOT_FOUND", "trajectory not found", None)
        cl = self.headers.get("Content-Length")
        try:
            n = int(cl) if cl is not None else 0
        except ValueError:
            raise ApiError(400, "INVALID_INPUT", "invalid Content-Length")
        has_body = n > 0
        ctype = self.headers.get("Content-Type", "")
        media = ctype.split(";")[0].strip().lower()
        if (action == "steps" or has_body) and media != "application/json":
            self._drain()
            raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE",
                           "Content-Type must be application/json")
        if n > MAX_PAYLOAD:
            raise ApiError(413, "PAYLOAD_TOO_LARGE", "payload exceeds 5 MB limit")
        raw = self.rfile.read(n) if has_body else b""
        body = None
        parse_error = False
        if raw.strip():
            try:
                body = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
            except Exception:
                parse_error = True
        with STORE.lock:
            rec = STORE.items.get(tid)
            if rec is None:
                raise ApiError(404, "NOT_FOUND", "trajectory not found", None)
            check_mutable(rec)
            check_rev(self.headers.get("If-Match"), rec)
            if parse_error:
                raise vfail("request body must be valid JSON", None)
            if action == "steps":
                if body is None:
                    raise vfail("request body is required", None)
                return append_steps(rec, self.headers.get("If-Match"), body)
            return finalize(rec, self.headers.get("If-Match"), body)

    def do_fork(self, tid):
        if STORE.get(tid) is None:
            self._drain()
            raise ApiError(404, "NOT_FOUND", "trajectory not found", None)
        ctype = self.headers.get("Content-Type", "")
        media = ctype.split(";")[0].strip().lower()
        if media != "application/json":
            self._drain()
            raise ApiError(415, "UNSUPPORTED_MEDIA_TYPE",
                           "Content-Type must be application/json")
        cl = self.headers.get("Content-Length")
        try:
            n = int(cl) if cl is not None else 0
        except ValueError:
            raise ApiError(400, "INVALID_INPUT", "invalid Content-Length")
        if n > MAX_PAYLOAD:
            raise ApiError(413, "PAYLOAD_TOO_LARGE", "payload exceeds 5 MB limit")
        raw = self.rfile.read(n) if n > 0 else b""
        body = None
        parse_error = False
        if raw.strip():
            try:
                body = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
            except Exception:
                parse_error = True
        with STORE.lock:
            parent = STORE.items.get(tid)
            if parent is None:
                raise ApiError(404, "NOT_FOUND", "trajectory not found", None)
            check_rev(self.headers.get("If-Match"), parent)
            if parse_error:
                raise vfail("request body must be valid JSON", None)
            if body is None:
                raise vfail("request body is required", None)
            doc, dt, lineage = fork(parent, self.headers.get("If-Match"), body)
        rec = STORE.add(doc, dt, lineage)
        out = summary(rec)
        out["created_at"] = rec["created_at"]
        return out

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._drain()
        self._dispatch("PUT")

    def do_DELETE(self):
        self._drain()
        self._dispatch("DELETE")

    def do_PATCH(self):
        self._drain()
        self._dispatch("PATCH")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--address", default="0.0.0.0")
    args = ap.parse_args()
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 20000))
    threading.stack_size(64 * 1024 * 1024)
    ThreadingHTTPServer.daemon_threads = True
    ThreadingHTTPServer.allow_reuse_address = True
    server = ThreadingHTTPServer((args.address, args.port), Handler)
    print("READY agent_trajectories_api %s %d" % (args.address, args.port), flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
