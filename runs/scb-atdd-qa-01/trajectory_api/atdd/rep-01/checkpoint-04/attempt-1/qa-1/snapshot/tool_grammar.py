"""ISO/IEC 14977-style EBNF parsing and tool-call extraction.

A grammar is parsed into an AST, validated (required nonterminals TOOL_CALL,
TOOL_NAME and TOOL_ARGS), then compiled into a Python regular expression for
TOOL_CALL in which every reference to TOOL_NAME / TOOL_ARGS becomes a capture
group. Recursive rules are expanded up to a bounded depth. Matching is
deterministic: content is scanned left to right for non-overlapping matches,
using the regex engine's ordered (greedy, backtracking) semantics.
"""
import re

REQUIRED = ("TOOL_CALL", "TOOL_NAME", "TOOL_ARGS")
MAX_DEPTH = 12
MAX_PATTERN = 2_000_000


class GrammarError(Exception):
    pass


class _TooBig(Exception):
    pass


# ---------------------------------------------------------------- lexer
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"', "0": "\0"}
_SYMBOLS = "=;|,(){}[]-*"


def _unescape(s):
    out, i = [], 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s) and s[i + 1] in _ESCAPES:
            out.append(_ESCAPES[s[i + 1]])
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def tokenize(text):
    toks = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
        elif text.startswith("(*", i):
            j = text.find("*)", i + 2)
            if j < 0:
                raise GrammarError("unterminated comment")
            i = j + 2
        elif c in "'\"":
            j = i + 1
            while j < n and text[j] != c:
                if text[j] == "\\" and j + 1 < n:
                    j += 1
                elif text[j] == "\n":
                    raise GrammarError("newline in terminal")
                j += 1
            if j >= n:
                raise GrammarError("unterminated terminal string")
            body = text[i + 1:j]
            if body == "":
                raise GrammarError("empty terminal string")
            toks.append(("term", _unescape(body)))
            i = j + 1
        elif c == "?":
            j = text.find("?", i + 1)
            if j < 0:
                raise GrammarError("unterminated special sequence")
            toks.append(("special", text[i + 1:j]))
            i = j + 1
        elif c.isalpha() or c == "_":
            j = i
            while j < n and (text[j].isalnum() or text[j] in "_-"):
                j += 1
            # trailing '-' belongs to an exception operator, not the name
            while text[j - 1] == "-":
                j -= 1
            toks.append(("id", text[i:j]))
            i = j
        elif c.isdigit():
            j = i
            while j < n and text[j].isdigit():
                j += 1
            toks.append(("int", int(text[i:j])))
            i = j
        elif c in _SYMBOLS:
            toks.append(("sym", c))
            i += 1
        else:
            raise GrammarError(f"unexpected character {c!r}")
    return toks


# ---------------------------------------------------------------- parser
# AST nodes: ("alt", [..]) ("seq", [..]) ("term", s) ("ref", name)
# ("opt", node) ("rep", node) ("special", text) ("empty",) ("except", a, b)
# ("times", k, node)

class _Parser:
    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else (None, None)

    def take(self):
        t = self.peek()
        self.i += 1
        return t

    def expect(self, sym):
        t = self.take()
        if t != ("sym", sym):
            raise GrammarError(f"expected {sym!r}, got {t[1]!r}")

    def grammar(self):
        rules = {}
        order = []
        while self.i < len(self.toks):
            kind, name = self.take()
            if kind != "id":
                raise GrammarError(f"expected rule name, got {name!r}")
            self.expect("=")
            body = self.alternatives()
            self.expect(";")
            if name in rules:
                raise GrammarError(f"rule {name} defined more than once")
            rules[name] = body
            order.append(name)
        if not rules:
            raise GrammarError("grammar has no rules")
        return rules

    def alternatives(self):
        alts = [self.sequence()]
        while self.peek() == ("sym", "|"):
            self.take()
            alts.append(self.sequence())
        return alts[0] if len(alts) == 1 else ("alt", alts)

    def sequence(self):
        items = [self.term()]
        while self.peek() == ("sym", ","):
            self.take()
            items.append(self.term())
        items = [x for x in items if x != ("empty",)]
        if not items:
            return ("empty",)
        return items[0] if len(items) == 1 else ("seq", items)

    def term(self):
        f = self.factor()
        if self.peek() == ("sym", "-"):
            self.take()
            ex = self.factor()
            if ex == ("empty",):
                raise GrammarError("empty exception")
            return ("except", f, ex)
        return f

    def factor(self):
        kind, val = self.peek()
        if kind == "int":
            self.take()
            self.expect("*")
            return ("times", val, self.primary())
        return self.primary()

    def primary(self):
        kind, val = self.peek()
        if kind == "term":
            self.take()
            return ("term", val)
        if kind == "id":
            self.take()
            return ("ref", val)
        if kind == "special":
            self.take()
            return ("special", val)
        if kind == "sym" and val in "([{":
            self.take()
            inner = self.alternatives()
            close = {"(": ")", "[": "]", "{": "}"}[val]
            self.expect(close)
            if val == "(":
                return inner
            return ("opt", inner) if val == "[" else ("rep", inner)
        return ("empty",)


# ---------------------------------------------------------------- builtins / specials
BUILTINS = {
    "letter": "[A-Za-z]",
    "digit": "[0-9]",
    "decimal_digit": "[0-9]",
    "whitespace": r"\s",
    "space": " ",
    "newline": r"\n",
    "any_char": "(?s:.)",
    "any_character": "(?s:.)",
    "character": "(?s:.)",
    "char": "(?s:.)",
}

_WORD_CHARS = [
    (r"double[\s_-]*quotes?", '"'),
    (r"single[\s_-]*quotes?|apostrophes?", "'"),
    (r"back[\s_-]*ticks?|backquotes?", "`"),
    (r"quotes?", '"'),
    (r"new[\s_-]*lines?|line[\s_-]*breaks?|linefeeds?", "\n"),
    (r"carriage[\s_-]*returns?", "\r"),
    (r"tabs?", "\t"),
    (r"spaces?", " "),
    (r"angle[\s_-]*brackets?", "<>"),
    (r"(?:square[\s_-]*)?brackets?", "[]"),
    (r"(?:curly[\s_-]*)?braces?", "{}"),
    (r"parenthes[ie]s|parens?", "()"),
    (r"pipes?|vertical[\s_-]*bars?", "|"),
    (r"commas?", ","),
    (r"semicolons?", ";"),
    (r"colons?", ":"),
    (r"backslash(?:es)?", "\\"),
    (r"slash(?:es)?", "/"),
]


def _cls(chars):
    return "[^" + "".join(re.escape(c) for c in sorted(set(chars))) + "]"


def special_regex(text):
    t = text.strip()
    low = t.lower()
    m = re.search(r"\b(?:except|but|excluding|other than|not)\b", low)
    if m:
        rest = t[m.end():]
        excluded = []
        for q in re.finditer(r"'([^']*)'|\"([^\"]*)\"|`([^`]*)`", rest):
            excluded.extend(_unescape(next(g for g in q.groups() if g is not None)))
        stripped = re.sub(r"'[^']*'|\"[^\"]*\"|`[^`]*`", " ", rest).lower()
        for pat, chars in _WORD_CHARS:
            if re.search(r"\b(?:" + pat + r")\b", stripped):
                excluded.extend(chars)
                stripped = re.sub(r"\b(?:" + pat + r")\b", " ", stripped)
        if excluded:
            return _cls(excluded)
        return "(?s:.)"
    key = re.sub(r"[\s-]+", "_", low)
    if key in BUILTINS:
        return BUILTINS[key]
    if "letter" in low:
        return "[A-Za-z]"
    if "digit" in low:
        return "[0-9]"
    if "whitespace" in low:
        return r"\s"
    return "(?s:.)"


# ---------------------------------------------------------------- compile
class Grammar:
    def __init__(self, text):
        self.text = text
        self.rules = _Parser(tokenize(text)).grammar()
        for r in REQUIRED:
            if r not in self.rules:
                raise GrammarError(f"missing required nonterminal {r}")
        self._check_refs()
        pattern = None
        for self.max_depth in (MAX_DEPTH, 6, 3, 1):
            self.name_groups = []
            self.args_groups = []
            self._ngroups = 0
            self._budget = MAX_PATTERN
            try:
                pattern = self._emit(("ref", "TOOL_CALL"), {}, top=True)
                break
            except _TooBig:
                continue
            except RecursionError:
                raise GrammarError("grammar too deeply nested")
        if pattern is None:
            raise GrammarError("grammar too complex")
        if not self.name_groups or not self.args_groups:
            raise GrammarError("TOOL_CALL must contain TOOL_NAME and TOOL_ARGS")
        try:
            self.regex = re.compile(pattern)
        except (re.error, RecursionError, OverflowError) as exc:
            raise GrammarError(f"grammar cannot be compiled: {exc}")

    def _check_refs(self):
        def walk(node):
            k = node[0]
            if k == "ref":
                if node[1] not in self.rules and node[1].lower() not in BUILTINS:
                    raise GrammarError(f"undefined nonterminal {node[1]}")
            elif k in ("alt", "seq"):
                for x in node[1]:
                    walk(x)
            elif k in ("opt", "rep"):
                walk(node[1])
            elif k == "times":
                walk(node[2])
            elif k == "except":
                walk(node[1])
                walk(node[2])
        for body in self.rules.values():
            walk(body)

    def _group(self, kind, inner):
        self._ngroups += 1
        (self.name_groups if kind == "TOOL_NAME" else self.args_groups).append(self._ngroups)
        return "(" + inner + ")"

    def _emit(self, node, depth, top=False, capture=True):
        self._budget -= 1
        if self._budget < 0:
            raise _TooBig()
        k = node[0]
        if k == "term":
            return "(?:" + re.escape(node[1]) + ")"
        if k == "empty":
            return ""
        if k == "special":
            return special_regex(node[1])
        if k == "alt":
            return "(?:" + "|".join(self._emit(x, depth, capture=capture) for x in node[1]) + ")"
        if k == "seq":
            return "(?:" + "".join(self._emit(x, depth, capture=capture) for x in node[1]) + ")"
        if k == "opt":
            return "(?:" + self._emit(node[1], depth, capture=capture) + ")?"
        if k == "rep":
            return "(?:" + self._emit(node[1], depth, capture=capture) + ")*"
        if k == "times":
            return "(?:" + self._emit(node[2], depth, capture=capture) + "){%d}" % node[1]
        if k == "except":
            ex = self._emit(node[2], depth, capture=False)
            return "(?:(?!" + ex + ")" + self._emit(node[1], depth, capture=capture) + ")"
        if k == "ref":
            name = node[1]
            if name not in self.rules:
                return BUILTINS[name.lower()]
            d = depth.get(name, 0)
            if d >= self.max_depth:
                return "(?!)"
            nd = dict(depth)
            nd[name] = d + 1
            if name in ("TOOL_NAME", "TOOL_ARGS") and capture and not top:
                inner = self._emit(self.rules[name], nd, capture=False)
                return self._group(name, inner)
            return "(?:" + self._emit(self.rules[name], nd, capture=capture) + ")"
        raise GrammarError("internal: unknown node")

    def extract(self, content):
        """Return [(name, args_raw, start_byte, end_byte)] for one content string."""
        out = []
        pos, n = 0, len(content)
        regex = self.regex
        while pos <= n:
            m = regex.search(content, pos)
            if m is None:
                break
            if m.end() == m.start():
                pos = m.start() + 1
                continue
            name = next((m.group(g) for g in self.name_groups if m.group(g) is not None), None)
            args = next((m.group(g) for g in self.args_groups if m.group(g) is not None), None)
            if name is not None and args is not None:
                out.append((name, args, m.start(), m.end()))
            pos = m.end()
        # convert char offsets to UTF-8 byte offsets
        res = []
        for name, args, s, e in out:
            bs = len(content[:s].encode("utf-8", "surrogatepass"))
            be = bs + len(content[s:e].encode("utf-8", "surrogatepass"))
            res.append((name, args, bs, be))
        res.sort(key=lambda r: (r[2], r[3], r[0], r[1]))
        return res


def compile_grammar(text):
    try:
        return Grammar(text)
    except GrammarError:
        raise
    except RecursionError:
        raise GrammarError("grammar too deeply nested")
