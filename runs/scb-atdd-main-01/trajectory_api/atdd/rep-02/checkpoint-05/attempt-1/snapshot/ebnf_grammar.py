"""ISO/IEC 14977-style EBNF parser and tool-call extractor.

A grammar is parsed into an AST, validated (required rules TOOL_CALL, TOOL_NAME,
TOOL_ARGS; all referenced rules defined or builtin) and compiled into a single
regular expression for TOOL_CALL in which every reference to TOOL_NAME /
TOOL_ARGS becomes a capture group. Extraction scans the content left to right
for non-overlapping TOOL_CALL matches (leftmost match first, the grammar's
alternatives tried in order, repetitions greedy with backtracking). Recursive
rules are expanded up to a fixed depth, which keeps compilation deterministic.
"""
import re

REQUIRED = ("TOOL_CALL", "TOOL_NAME", "TOOL_ARGS")
MAX_RECURSION = 4
MAX_PATTERN_LEN = 2_000_000

ANY = r"[\s\S]"
BUILTINS = {
    "letter": "[A-Za-z]",
    "digit": "[0-9]",
    "decimal_digit": "[0-9]",
    "decimal digit": "[0-9]",
    "lower": "[a-z]",
    "upper": "[A-Z]",
    "lowercase": "[a-z]",
    "uppercase": "[A-Z]",
    "alnum": "[A-Za-z0-9]",
    "character": ANY,
    "char": ANY,
    "any_char": ANY,
    "anychar": ANY,
    "whitespace": r"\s",
    "space": " ",
    "newline": r"\n",
}

ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"', "0": "\0"}


class GrammarError(Exception):
    pass


# ------------------------------------------------------------------ lexer

def tokenize(src):
    toks = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c.isspace():
            i += 1
            continue
        if src.startswith("(*", i):
            j = src.find("*)", i + 2)
            if j < 0:
                raise GrammarError("unterminated comment")
            i = j + 2
            continue
        if c in "'\"":
            j = i + 1
            buf = []
            while True:
                if j >= n:
                    raise GrammarError("unterminated terminal string")
                ch = src[j]
                if ch == c:
                    break
                if ch == "\\" and j + 1 < n and src[j + 1] in ESCAPES:
                    buf.append(ESCAPES[src[j + 1]])
                    j += 2
                    continue
                buf.append(ch)
                j += 1
            if not buf:
                raise GrammarError("empty terminal string")
            toks.append(("TERM", "".join(buf)))
            i = j + 1
            continue
        if c == "?":
            j = src.find("?", i + 1)
            if j < 0:
                raise GrammarError("unterminated special sequence")
            toks.append(("SPECIAL", src[i + 1:j]))
            i = j + 1
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (src[j].isalnum() or src[j] in "_-"):
                j += 1
            toks.append(("ID", src[i:j]))
            i = j
            continue
        if c.isdigit():
            j = i
            while j < n and src[j].isdigit():
                j += 1
            toks.append(("INT", int(src[i:j])))
            i = j
            continue
        if src.startswith("(/", i):
            toks.append(("[", "["))
            i += 2
            continue
        if src.startswith("/)", i):
            toks.append(("]", "]"))
            i += 2
            continue
        if src.startswith("(:", i):
            toks.append(("{", "{"))
            i += 2
            continue
        if src.startswith(":)", i):
            toks.append(("}", "}"))
            i += 2
            continue
        if c in "=;.,|/!-*()[]{}":
            kind = {";": ";", ".": ";", "/": "|", "!": "|"}.get(c, c)
            toks.append((kind, c))
            i += 1
            continue
        raise GrammarError("unexpected character %r" % c)
    toks.append(("EOF", None))
    return toks


# ------------------------------------------------------------------ parser
# AST nodes: ("alt", [..]), ("seq", [..]), ("opt", x), ("rep", x), ("count", n, x),
# ("exc", a, b), ("term", s), ("ref", name), ("special", text), ("empty",)

class Parser:
    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    def peek(self):
        return self.toks[self.i][0]

    def take(self, kind=None):
        t = self.toks[self.i]
        if kind is not None and t[0] != kind:
            raise GrammarError("expected %s, found %s" % (kind, t[1] if t[1] is not None else "end"))
        self.i += 1
        return t

    def grammar(self):
        rules = {}
        while self.peek() != "EOF":
            name = self.take("ID")[1]
            self.take("=")
            body = self.alt()
            self.take(";")
            if name in rules:
                raise GrammarError("rule %s defined more than once" % name)
            rules[name] = body
        if not rules:
            raise GrammarError("grammar defines no rules")
        return rules

    def alt(self):
        items = [self.seq()]
        while self.peek() == "|":
            self.take()
            items.append(self.seq())
        return items[0] if len(items) == 1 else ("alt", items)

    def seq(self):
        items = []
        if self.peek() in (";", "|", ")", "]", "}", "EOF"):
            return ("empty",)
        items.append(self.term())
        while True:
            k = self.peek()
            if k == ",":
                self.take()
                items.append(self.term())
            elif k in ("ID", "TERM", "SPECIAL", "INT", "(", "[", "{"):
                items.append(self.term())
            else:
                break
        return items[0] if len(items) == 1 else ("seq", items)

    def term(self):
        a = self.factor()
        if self.peek() == "-":
            self.take()
            b = self.factor()
            return ("exc", a, b)
        return a

    def factor(self):
        if self.peek() == "INT":
            n = self.take()[1]
            self.take("*")
            return ("count", n, self.primary())
        return self.primary()

    def primary(self):
        kind, val = self.take()
        if kind == "ID":
            return ("ref", val)
        if kind == "TERM":
            return ("term", val)
        if kind == "SPECIAL":
            return ("special", val)
        if kind == "(":
            x = self.alt()
            self.take(")")
            return x
        if kind == "[":
            x = self.alt()
            self.take("]")
            return ("opt", x)
        if kind == "{":
            x = self.alt()
            self.take("}")
            return ("rep", x)
        raise GrammarError("unexpected token %s" % (val if val is not None else "end"))


# ------------------------------------------------------------------ special sequences

_NAMED_CHARS = [
    ("double quote", '"'), ("double-quote", '"'), ("single quote", "'"),
    ("single-quote", "'"), ("apostrophe", "'"), ("backtick", "`"), ("back-tick", "`"),
    ("grave", "`"), ("newline", "\n"), ("new line", "\n"), ("line feed", "\n"),
    ("tab", "\t"), ("space", " "), ("quote", '"'),
]


def special_regex(text):
    t = text.strip()
    low = t.lower()
    m = re.search(r"\b(except|but|excluding|other than)\b", low)
    head = low[:m.start()] if m else low
    if m:
        rest_orig = t[m.end():]
        rest_low = low[m.end():]
        excluded = set()
        for q in re.findall(r"'([^']*)'|\"([^\"]*)\"", rest_orig):
            for part in q:
                excluded.update(part)
        stripped = re.sub(r"'[^']*'|\"[^\"]*\"", " ", rest_low)
        for word, ch in _NAMED_CHARS:
            if word in stripped:
                excluded.add(ch)
                stripped = stripped.replace(word, " ")
        if "whitespace" in stripped:
            excluded.update(" \t\r\n\f\v")
        if not excluded:
            # free text like "? any char except X ?" with a bare character
            for tok in stripped.split():
                if len(tok) == 1:
                    excluded.add(tok)
        if not excluded:
            return ANY
        return "[^" + "".join(re.escape(c) for c in sorted(excluded)) + "]"
    for key in ("letter", "digit", "whitespace", "newline"):
        if key in head and "any" not in head.replace(key, ""):
            return BUILTINS[key]
    return ANY


# ------------------------------------------------------------------ compiler

class Compiled:
    def __init__(self, pattern):
        self.pattern = pattern
        self.regex = re.compile(pattern)

    def extract(self, content):
        """Return list of (name, args_raw, byte_start, byte_end) in content order."""
        out = []
        for m in self.regex.finditer(content):
            if m.end() == m.start():
                continue
            name = args = None
            for g, v in m.groupdict().items():
                if v is None:
                    continue
                if g.startswith("N") and name is None:
                    name = v
                elif g.startswith("A") and args is None:
                    args = v
            if name is None or args is None:
                continue
            bs = len(content[:m.start()].encode("utf-8"))
            be = bs + len(m.group(0).encode("utf-8"))
            out.append((name, args, bs, be))
        out.sort(key=lambda t: (t[2], t[3], t[0], t[1]))
        return out


def _refs(node, acc):
    k = node[0]
    if k == "ref":
        acc.add(node[1])
    elif k in ("alt", "seq"):
        for x in node[1]:
            _refs(x, acc)
    elif k in ("opt", "rep"):
        _refs(node[1], acc)
    elif k == "count":
        _refs(node[2], acc)
    elif k == "exc":
        _refs(node[1], acc)
        _refs(node[2], acc)
    return acc


def compile_grammar(src):
    try:
        rules = Parser(tokenize(src)).grammar()
    except GrammarError:
        raise
    except Exception as e:  # defensive
        raise GrammarError("unparseable grammar: %s" % e)
    for r in REQUIRED:
        if r not in rules:
            raise GrammarError("grammar must define %s" % r)
    for name, body in rules.items():
        for ref in _refs(body, set()):
            if ref not in rules and ref not in BUILTINS:
                raise GrammarError("rule %s references undefined rule %s" % (name, ref))
    # TOOL_NAME and TOOL_ARGS must be reachable from TOOL_CALL
    seen, stack = set(), ["TOOL_CALL"]
    while stack:
        r = stack.pop()
        if r in seen or r not in rules:
            continue
        seen.add(r)
        stack.extend(_refs(rules[r], set()))
    for r in ("TOOL_NAME", "TOOL_ARGS"):
        if r not in seen:
            raise GrammarError("%s must be used within TOOL_CALL" % r)

    counter = [0]
    size = [0]

    def emit(s):
        size[0] += len(s)
        if size[0] > MAX_PATTERN_LEN:
            raise GrammarError("grammar expands to an excessively large matcher")
        return s

    def gen(node, stack, in_capture):
        k = node[0]
        if k == "term":
            return emit(re.escape(node[1]))
        if k == "empty":
            return ""
        if k == "special":
            return emit(special_regex(node[1]))
        if k == "alt":
            return "(?:" + "|".join(gen(x, stack, in_capture) for x in node[1]) + ")"
        if k == "seq":
            return "".join(gen(x, stack, in_capture) for x in node[1])
        if k == "opt":
            return "(?:" + gen(node[1], stack, in_capture) + ")?"
        if k == "rep":
            return "(?:" + gen(node[1], stack, in_capture) + ")*"
        if k == "count":
            return "(?:" + gen(node[2], stack, in_capture) + "){%d}" % node[1]
        if k == "exc":
            return "(?:(?!" + gen(node[2], stack, True) + ")" + gen(node[1], stack, in_capture) + ")"
        if k == "ref":
            name = node[1]
            if name not in rules:
                return emit(BUILTINS[name])
            if stack.count(name) >= MAX_RECURSION:
                return "(?!)"
            body = gen(rules[name], stack + [name], in_capture or name in ("TOOL_NAME", "TOOL_ARGS"))
            if name in ("TOOL_NAME", "TOOL_ARGS") and not in_capture:
                counter[0] += 1
                return emit("(?P<%s%d>%s)" % ("N" if name == "TOOL_NAME" else "A", counter[0], body))
            return "(?:" + body + ")"
        raise GrammarError("unsupported construct")

    pattern = gen(rules["TOOL_CALL"], ["TOOL_CALL"], False)
    try:
        return Compiled(pattern)
    except (re.error, RecursionError, OverflowError, MemoryError) as e:
        raise GrammarError("grammar cannot be compiled: %s" % e)
