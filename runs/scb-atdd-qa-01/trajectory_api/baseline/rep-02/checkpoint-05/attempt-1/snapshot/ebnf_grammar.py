"""ISO/IEC 14977-style EBNF grammar parsing and tool-call extraction.

A grammar is parsed into an AST, validated (required rules TOOL_CALL,
TOOL_NAME and TOOL_ARGS, all references resolvable) and compiled into a
backtracking regular expression rooted at TOOL_CALL in which every
TOOL_NAME / TOOL_ARGS reference becomes a capturing group.  Scanning a step's
content finds successive, non-overlapping, leftmost TOOL_CALL matches.
"""
import re

REQUIRED = ("TOOL_CALL", "TOOL_NAME", "TOOL_ARGS")
MAX_RECURSION = 8
MAX_REGEX_LEN = 2_000_000


class GrammarError(Exception):
    pass


# ---------------------------------------------------------------- tokenizer

_SYMBOLS = "=;.,|/![]{}()-*"
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"',
            "`": "`", "0": "\0"}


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
        if src.startswith("(/", i):
            toks.append(("SYM", "["))
            i += 2
            continue
        if src.startswith("/)", i):
            toks.append(("SYM", "]"))
            i += 2
            continue
        if src.startswith("(:", i):
            toks.append(("SYM", "{"))
            i += 2
            continue
        if src.startswith(":)", i):
            toks.append(("SYM", "}"))
            i += 2
            continue
        if src.startswith("::=", i):
            toks.append(("SYM", "="))
            i += 3
            continue
        if c in "'\"":
            j = i + 1
            while j < n and src[j] != c:
                if src[j] == "\\" and j + 1 < n:
                    j += 2
                    continue
                j += 1
            if j >= n:
                raise GrammarError("unterminated terminal string")
            toks.append(("STR", _unescape(src[i + 1:j])))
            i = j + 1
            continue
        if c == "?":
            j = src.find("?", i + 1)
            if j < 0:
                raise GrammarError("unterminated special sequence")
            toks.append(("SPECIAL", src[i + 1:j]))
            i = j + 1
            continue
        if c.isdigit():
            j = i
            while j < n and src[j].isdigit():
                j += 1
            toks.append(("INT", int(src[i:j])))
            i = j
            continue
        if c.isalpha() or c == "_":
            j = i
            while j < n and (src[j].isalnum() or src[j] == "_"):
                j += 1
            toks.append(("IDENT", src[i:j]))
            i = j
            continue
        if c in _SYMBOLS:
            toks.append(("SYM", c))
            i += 1
            continue
        raise GrammarError("unexpected character %r at offset %d" % (c, i))
    return toks


# ---------------------------------------------------------------- parser

class _Parser:
    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    def peek(self, k=0):
        j = self.i + k
        return self.toks[j] if j < len(self.toks) else (None, None)

    def take(self):
        t = self.peek()
        self.i += 1
        return t

    def expect_sym(self, s):
        t = self.take()
        if t != ("SYM", s):
            raise GrammarError("expected %r, found %r" % (s, t[1]))

    def grammar(self):
        rules = {}
        order = []
        while self.peek()[0] is not None:
            kind, name = self.take()
            if kind != "IDENT":
                raise GrammarError("expected rule name, found %r" % (name,))
            self.expect_sym("=")
            body = self.alt()
            t = self.take()
            if t not in (("SYM", ";"), ("SYM", ".")):
                raise GrammarError("rule %s must end with ';'" % name)
            if name in rules:
                rules[name] = ("alt", [rules[name], body])
            else:
                rules[name] = body
                order.append(name)
        if not rules:
            raise GrammarError("grammar defines no rules")
        return rules

    def alt(self):
        items = [self.seq()]
        while self.peek() in (("SYM", "|"), ("SYM", "/"), ("SYM", "!")):
            self.take()
            items.append(self.seq())
        return items[0] if len(items) == 1 else ("alt", items)

    def _starts_primary(self):
        kind, val = self.peek()
        if kind in ("STR", "SPECIAL", "INT"):
            return True
        if kind == "IDENT":
            # an identifier followed by '=' starts a new rule (missing ';')
            return self.peek(1) != ("SYM", "=")
        return kind == "SYM" and val in "[{("

    def seq(self):
        items = [self.term()]
        while True:
            if self.peek() == ("SYM", ","):
                self.take()
                items.append(self.term())
            elif self._starts_primary():
                items.append(self.term())
            else:
                break
        items = [x for x in items if x != ("empty",)]
        if not items:
            return ("empty",)
        return items[0] if len(items) == 1 else ("seq", items)

    def term(self):
        f = self.factor()
        if self.peek() == ("SYM", "-"):
            self.take()
            g = self.factor()
            return ("exc", f, g)
        return f

    def factor(self):
        if self.peek()[0] == "INT" and self.peek(1) == ("SYM", "*"):
            k = self.take()[1]
            self.take()
            return ("times", k, self.primary())
        return self.primary()

    def primary(self):
        kind, val = self.peek()
        if kind == "STR":
            self.take()
            return ("lit", val) if val else ("empty",)
        if kind == "SPECIAL":
            self.take()
            return ("cls", special_to_regex(val))
        if kind == "IDENT":
            self.take()
            return ("ref", val)
        if kind == "SYM" and val in "[{(":
            self.take()
            inner = self.alt()
            close = {"[": "]", "{": "}", "(": ")"}[val]
            self.expect_sym(close)
            if val == "[":
                return ("opt", inner)
            if val == "{":
                return ("rep", inner)
            return inner
        if kind == "INT":
            raise GrammarError("unexpected integer %r" % val)
        # empty primary (e.g. "a = ;" or "[ | b ]")
        if kind is None or (kind == "SYM" and val in ";.|/!]})," ):
            return ("empty",)
        raise GrammarError("unexpected token %r" % (val,))


# ---------------------------------------------------------------- special sequences

_NAMED_CHARS = [
    (r"double[\s_-]*quotes?|dquotes?", '"'),
    (r"single[\s_-]*quotes?|apostrophes?|squotes?", "'"),
    (r"back[\s_-]*ticks?|backquotes?|graves?", "`"),
    (r"quotes?|quotation[\s_-]*marks?", '"'),
    (r"new[\s_-]*lines?|line[\s_-]*feeds?|linebreaks?|line[\s_-]*breaks?|eol|lf", "\n"),
    (r"carriage[\s_-]*returns?|cr", "\r"),
    (r"tabs?", "\t"),
    (r"spaces?|blanks?", " "),
    (r"back[\s_-]*slash(?:es)?", "\\"),
    (r"slash(?:es)?", "/"),
    (r"commas?", ","),
    (r"semicolons?", ";"),
    (r"colons?", ":"),
    (r"pipes?", "|"),
    (r"(?:left|open(?:ing)?)[\s_-]*(?:paren(?:thesis|theses)?)", "("),
    (r"(?:right|clos(?:e|ing))[\s_-]*(?:paren(?:thesis|theses)?)", ")"),
    (r"paren(?:thesis|theses|s)?", "()"),
    (r"(?:left|open(?:ing)?)[\s_-]*(?:curly[\s_-]*)?braces?", "{"),
    (r"(?:right|clos(?:e|ing))[\s_-]*(?:curly[\s_-]*)?braces?", "}"),
    (r"(?:curly[\s_-]*)?braces?", "{}"),
    (r"(?:left|open(?:ing)?)[\s_-]*(?:square[\s_-]*)?brackets?", "["),
    (r"(?:right|clos(?:e|ing))[\s_-]*(?:square[\s_-]*)?brackets?", "]"),
    (r"(?:square[\s_-]*)?brackets?", "[]"),
    (r"angle[\s_-]*brackets?", "<>"),
    (r"less[\s_-]*than|lt", "<"),
    (r"greater[\s_-]*than|gt", ">"),
    (r"equals?(?:[\s_-]*signs?)?", "="),
    (r"hash|pound", "#"),
]
_NAMED_CLASSES = [
    (r"white[\s_-]*spaces?", r"\s"),
    (r"letters?|alpha(?:betic)?", "A-Za-z"),
    (r"digits?|numbers?|numerals?", "0-9"),
    (r"alnum|alphanumerics?", "A-Za-z0-9"),
]


def _class_body_for(text):
    """Translate an exclusion list ("'\"'", "backticks", "'<' or newline")
    into the body of a regex character class."""
    parts = []
    rest = text.strip()
    while rest:
        rest = rest.lstrip(" \t\r\n,;")
        if not rest:
            break
        m = re.match(r"(?:and|or|nor|the|a|an|any|character|characters|chars?)\b", rest, re.I)
        if m:
            rest = rest[m.end():]
            continue
        if rest[0] in "'\"`" and len(rest) >= 2 and rest[0] in rest[1:]:
            q = rest[0]
            j = rest.index(q, 1)
            if j == 1 and q in "'\"" and len(rest) > 2 and rest[2] == q:
                parts.append(re.escape(q))
                rest = rest[3:]
                continue
            lit = _unescape(rest[1:j])
            if not lit:  # e.g. '' -> treat as quote char
                lit = q
            parts.extend(re.escape(ch) for ch in lit)
            rest = rest[j + 1:]
            continue
        matched = False
        for pat, cls in _NAMED_CLASSES:
            m = re.match(r"(?:%s)\b" % pat, rest, re.I)
            if m:
                parts.append(cls)
                rest = rest[m.end():]
                matched = True
                break
        if matched:
            continue
        for pat, chars in _NAMED_CHARS:
            m = re.match(r"(?:%s)\b" % pat, rest, re.I)
            if m:
                parts.extend(re.escape(ch) for ch in chars)
                rest = rest[m.end():]
                matched = True
                break
        if matched:
            continue
        # a bare single symbol character
        if not rest[0].isalnum():
            parts.append(re.escape(rest[0]))
            rest = rest[1:]
            continue
        raise GrammarError("unrecognized character description in special sequence")
    return "".join(parts)


def special_to_regex(text):
    t = text.strip()
    low = t.lower()
    if len(t) >= 2 and t[0] == "[" and t[-1] == "]":
        try:
            re.compile(t)
            return t
        except re.error:
            pass
    m = re.match(r"^(?:any|every|all)?\s*(?:unicode\s+|single\s+|printable\s+)?"
                 r"(?:char(?:acter)?s?|symbols?|code\s*points?)\b(.*)$", low, re.S)
    if m:
        rest = t[len(t) - len(m.group(1)):]
        em = re.match(r"^\s*(?:,\s*)?(?:except(?:\s+for)?|but(?:\s+not)?|other\s+than|"
                      r"excluding|not|apart\s+from|besides)\b(.*)$", rest, re.S | re.I)
        if em:
            body = _class_body_for(em.group(1))
            if body:
                return "[^%s]" % body
        return r"[\s\S]"
    try:
        body = _class_body_for(t)
    except GrammarError:
        body = ""
    if body:
        return "[%s]" % body
    return r"[\s\S]"


# ---------------------------------------------------------------- builtins

BUILTINS = {
    "letter": "[A-Za-z]",
    "digit": "[0-9]",
    "decimal_digit": "[0-9]",
    "hex_digit": "[0-9A-Fa-f]",
    "alnum": "[A-Za-z0-9]",
    "alpha": "[A-Za-z]",
    "whitespace": r"\s",
    "white_space": r"\s",
    "space": " ",
    "newline": r"\n",
    "tab": r"\t",
    "any_char": r"[\s\S]",
    "any_character": r"[\s\S]",
    "character": r"[\s\S]",
    "char": r"[\s\S]",
    "any": r"[\s\S]",
}


def _refs(node, out):
    k = node[0]
    if k == "ref":
        out.add(node[1])
    elif k in ("opt", "rep"):
        _refs(node[1], out)
    elif k == "times":
        _refs(node[2], out)
    elif k in ("seq", "alt"):
        for x in node[1]:
            _refs(x, out)
    elif k == "exc":
        _refs(node[1], out)
        _refs(node[2], out)


# ---------------------------------------------------------------- compiler

class _Compiler:
    def __init__(self, rules, limit):
        self.rules = rules
        self.limit = limit
        self.depth = {}
        self.ngroups = 0
        self.name_groups = []
        self.args_groups = []
        self.size = 0

    def ref(self, name):
        if name not in self.rules:
            return "(?:%s)" % BUILTINS[name]
        d = self.depth.get(name, 0)
        if d >= self.limit:
            return "(?!)"
        self.depth[name] = d + 1
        try:
            capture = name in ("TOOL_NAME", "TOOL_ARGS")
            if capture:
                self.ngroups += 1
                (self.name_groups if name == "TOOL_NAME" else self.args_groups).append(self.ngroups)
            inner = self.comp(self.rules[name])
            return "(%s)" % inner if capture else "(?:%s)" % inner
        finally:
            self.depth[name] = d

    def comp(self, node):
        k = node[0]
        if k == "lit":
            r = re.escape(node[1])
        elif k == "cls":
            r = node[1]
        elif k == "empty":
            r = ""
        elif k == "ref":
            r = self.ref(node[1])
        elif k == "opt":
            r = "(?:%s)?" % self.comp(node[1])
        elif k == "rep":
            r = "(?:%s)*" % self.comp(node[1])
        elif k == "times":
            r = "(?:%s){%d}" % (self.comp(node[2]), node[1])
        elif k == "seq":
            r = "".join("(?:%s)" % self.comp(x) for x in node[1])
        elif k == "alt":
            r = "|".join("(?:%s)" % self.comp(x) for x in node[1])
        elif k == "exc":
            a = self.comp(node[1])
            b = self.comp(node[2])
            # exception operands may not capture; strip group numbering by
            # compiling b in a non-capturing way is not needed since TOOL_*
            # rarely appear in exceptions; lookahead approximation
            r = "(?!(?:%s))(?:%s)" % (b, a)
        else:  # pragma: no cover
            raise GrammarError("internal: unknown node")
        self.size += len(r)
        if self.size > MAX_REGEX_LEN * 4:
            raise OverflowError
        return r


class CompiledGrammar:
    def __init__(self, regex, name_groups, args_groups):
        self.regex = regex
        self.name_groups = name_groups
        self.args_groups = args_groups

    def _pick(self, m, groups):
        best = None
        for g in groups:
            if m.start(g) >= 0:
                if best is None or m.start(g) >= m.start(best):
                    best = g
        return best

    def extract(self, content):
        """Return a list of (start, end, name, args_raw) with UTF-8 byte offsets."""
        found = []
        pos = 0
        n = len(content)
        rx = self.regex
        while pos <= n:
            m = rx.search(content, pos)
            if m is None:
                break
            s, e = m.span()
            if e == s:
                pos = s + 1
                continue
            ng = self._pick(m, self.name_groups)
            ag = self._pick(m, self.args_groups)
            name = m.group(ng) if ng is not None else ""
            args = m.group(ag) if ag is not None else ""
            found.append((s, e, name, args))
            pos = e
        if not found:
            return []
        # convert character offsets to UTF-8 byte offsets
        out = []
        cache_char = 0
        cache_byte = 0
        for s, e, name, args in found:
            bs = cache_byte + len(content[cache_char:s].encode("utf-8"))
            be = bs + len(content[s:e].encode("utf-8"))
            cache_char, cache_byte = e, be
            out.append((bs, be, name, args))
        out.sort(key=lambda t: (t[0], t[1], t[2], t[3]))
        return out


def compile_grammar(src):
    """Parse, validate and compile an EBNF grammar; raises GrammarError."""
    try:
        rules = _Parser(tokenize(src)).grammar()
    except RecursionError:
        raise GrammarError("grammar is too deeply nested")
    missing = [r for r in REQUIRED if r not in rules]
    if missing:
        raise GrammarError("grammar must define nonterminal(s): %s" % ", ".join(missing))
    used = set()
    for body in rules.values():
        _refs(body, used)
    undefined = sorted(r for r in used if r not in rules and r not in BUILTINS)
    if undefined:
        raise GrammarError("undefined nonterminal(s): %s" % ", ".join(undefined))
    limit = MAX_RECURSION
    while True:
        c = _Compiler(rules, limit)
        try:
            pattern = c.ref("TOOL_CALL")
            if len(pattern) > MAX_REGEX_LEN:
                raise OverflowError
            rx = re.compile(pattern)
            break
        except (OverflowError, RecursionError, AssertionError):
            if limit <= 1:
                raise GrammarError("grammar is too large to compile")
            limit = max(1, limit // 2)
        except re.error as e:
            raise GrammarError("grammar could not be compiled: %s" % e)
    return CompiledGrammar(rx, c.name_groups, c.args_groups)
