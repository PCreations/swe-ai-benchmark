"""ISO/IEC 14977-style EBNF parser and tool-call extractor.

A grammar is parsed into an AST, validated (required nonterminals TOOL_CALL,
TOOL_NAME, TOOL_ARGS; all references resolvable), then compiled into a single
backtracking regular expression for the TOOL_CALL rule in which every
occurrence of TOOL_NAME / TOOL_ARGS becomes a uniquely named capture group.
Extraction scans step content left to right, collecting non-overlapping,
non-empty TOOL_CALL matches.
"""
import re

REQUIRED = ("TOOL_CALL", "TOOL_NAME", "TOOL_ARGS")
ANY = r"[\s\S]"

BUILTINS = {
    "letter": "[A-Za-z]",
    "digit": "[0-9]",
    "decimal_digit": "[0-9]",
    "letter_or_digit": "[A-Za-z0-9]",
    "alnum": "[A-Za-z0-9]",
    "hex_digit": "[0-9A-Fa-f]",
    "whitespace": r"\s",
    "space": " ",
    "newline": r"\n",
    "tab": r"\t",
    "character": ANY,
    "char": ANY,
    "any_char": ANY,
    "any_character": ANY,
    "any": ANY,
}


class GrammarError(Exception):
    pass


# ---------------------------------------------------------------- lexer

ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"', "0": "\0",
           "`": "`"}

IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_\-]*")
INT_RE = re.compile(r"[0-9]+")


def unescape(s):
    out = []
    i = 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            n = s[i + 1]
            if n in ESCAPES:
                out.append(ESCAPES[n])
                i += 2
                continue
            if n == "u" and re.match(r"[0-9A-Fa-f]{4}$", s[i + 2:i + 6] or "x"):
                out.append(chr(int(s[i + 2:i + 6], 16)))
                i += 6
                continue
            if n == "x" and re.match(r"[0-9A-Fa-f]{2}$", s[i + 2:i + 4] or "x"):
                out.append(chr(int(s[i + 2:i + 4], 16)))
                i += 4
                continue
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
            continue
        if text.startswith("(*", i):
            j = text.find("*)", i + 2)
            if j < 0:
                raise GrammarError("unterminated comment")
            i = j + 2
            continue
        if c in ("'", '"'):
            j = i + 1
            buf = []
            while j < n and text[j] != c:
                if text[j] == "\\" and j + 1 < n:
                    buf.append(text[j:j + 2])
                    j += 2
                    continue
                buf.append(text[j])
                j += 1
            if j >= n:
                raise GrammarError("unterminated terminal string")
            val = unescape("".join(buf))
            if val == "":
                raise GrammarError("empty terminal string")
            toks.append(("term", val))
            i = j + 1
            continue
        if c == "?":
            j = text.find("?", i + 1)
            if j < 0:
                raise GrammarError("unterminated special sequence")
            toks.append(("special", text[i + 1:j]))
            i = j + 1
            continue
        for two, sym in (("(/", "["), ("/)", "]"), ("(:", "{"), (":)", "}"), ("::=", "="),
                         (":=", "=")):
            if text.startswith(two, i):
                toks.append(("sym", sym))
                i += len(two)
                break
        else:
            if c in "=;.,|!/[]{}()-*":
                sym = c
                if c in "!/":
                    sym = "|"
                if c == ".":
                    sym = ";"
                toks.append(("sym", sym))
                i += 1
                continue
            m = INT_RE.match(text, i)
            if m and not IDENT_RE.match(text, i):
                toks.append(("int", int(m.group())))
                i = m.end()
                continue
            m = IDENT_RE.match(text, i)
            if m:
                toks.append(("id", m.group()))
                i = m.end()
                continue
            raise GrammarError("unexpected character %r at offset %d" % (c, i))
    toks.append(("eof", None))
    return toks


# ---------------------------------------------------------------- parser
# AST nodes: ("alt", [..]), ("seq", [..]), ("opt", x), ("rep", x), ("times", n, x),
#            ("except", a, b), ("term", s), ("special", s), ("ref", name), ("empty",)

class Parser:
    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    def peek(self):
        return self.toks[self.i]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def expect(self, sym):
        t = self.next()
        if t != ("sym", sym):
            raise GrammarError("expected %r, got %r" % (sym, t[1]))

    def grammar(self):
        rules = {}
        order = []
        while self.peek()[0] != "eof":
            t = self.next()
            if t[0] != "id":
                raise GrammarError("expected rule name, got %r" % (t[1],))
            self.expect("=")
            body = self.alternatives()
            self.expect(";")
            name = t[1]
            if name in rules:
                rules[name] = ("alt", [rules[name], body])
            else:
                rules[name] = body
                order.append(name)
        if not rules:
            raise GrammarError("grammar defines no rules")
        return rules

    def alternatives(self):
        alts = [self.sequence()]
        while self.peek() == ("sym", "|"):
            self.next()
            alts.append(self.sequence())
        return alts[0] if len(alts) == 1 else ("alt", alts)

    def starts_factor(self, t):
        return t[0] in ("term", "special", "id", "int") or t in (
            ("sym", "["), ("sym", "{"), ("sym", "("))

    def sequence(self):
        items = []
        while True:
            t = self.peek()
            if t == ("sym", ","):
                self.next()
                if not items:
                    raise GrammarError("unexpected ','")
                if not self.starts_factor(self.peek()):
                    raise GrammarError("expected element after ','")
                items.append(self.term())
                continue
            if self.starts_factor(t):
                items.append(self.term())
                continue
            break
        if not items:
            return ("empty",)
        return items[0] if len(items) == 1 else ("seq", items)

    def term(self):
        a = self.factor()
        if self.peek() == ("sym", "-"):
            self.next()
            if not self.starts_factor(self.peek()):
                raise GrammarError("expected exception after '-'")
            b = self.factor()
            return ("except", a, b)
        return a

    def factor(self):
        t = self.peek()
        if t[0] == "int":
            self.next()
            self.expect("*")
            return ("times", t[1], self.primary())
        return self.primary()

    def primary(self):
        t = self.next()
        if t[0] == "term":
            return ("term", t[1])
        if t[0] == "special":
            return ("special", t[1])
        if t[0] == "id":
            return ("ref", t[1])
        if t == ("sym", "["):
            x = self.alternatives()
            self.expect("]")
            return ("opt", x)
        if t == ("sym", "{"):
            x = self.alternatives()
            self.expect("}")
            if self.peek() == ("sym", "-"):
                # ISO "{ x }-" means one or more
                save = self.i
                self.next()
                if not self.starts_factor(self.peek()):
                    return ("seq", [x, ("rep", x)])
                self.i = save
            return ("rep", x)
        if t == ("sym", "("):
            x = self.alternatives()
            self.expect(")")
            return x
        raise GrammarError("unexpected token %r" % (t[1],))


# ---------------------------------------------------------------- special sequences

WORD_CHARS = [
    (r"double[\s_-]*quotes?", '"'),
    (r"single[\s_-]*quotes?|apostrophes?", "'"),
    (r"back[\s_-]*ticks?|backquotes?|grave(?:\s+accents?)?", "`"),
    (r"quotes?|quotation\s+marks?", '"'),
    (r"new[\s_-]*lines?|line\s*breaks?|linefeeds?|lf|eol", "\n"),
    (r"carriage\s+returns?|cr", "\r"),
    (r"tabs?", "\t"),
    (r"spaces?|blanks?", " "),
    (r"commas?", ","),
    (r"semicolons?", ";"),
    (r"colons?", ":"),
    (r"pipes?|vertical\s+bars?", "|"),
    (r"backslash(?:es)?", "\\"),
    (r"slash(?:es)?", "/"),
    (r"(?:left\s+|opening\s+)?angle\s+brackets?|less[\s-]+than", "<"),
    (r"greater[\s-]+than", ">"),
    (r"(?:closing|right)\s+(?:curly\s+)?braces?", "}"),
    (r"(?:opening|left)\s+(?:curly\s+)?braces?", "{"),
    (r"(?:closing|right)\s+(?:paren(?:thesis|theses)?)", ")"),
    (r"(?:opening|left)\s+(?:paren(?:thesis|theses)?)", "("),
    (r"(?:closing|right)\s+(?:square\s+)?brackets?", "]"),
    (r"(?:opening|left)\s+(?:square\s+)?brackets?", "["),
]


def char_class(chars, negate):
    body = "".join(re.escape(c) if c not in "\n\t\r" else {"\n": r"\n", "\t": r"\t", "\r": r"\r"}[c]
                   for c in sorted(set(chars)))
    if not body:
        return ANY if negate else "(?!)"
    return ("[^%s]" if negate else "[%s]") % body


def excluded_chars(rest):
    chars = []
    extra_classes = []

    def take_quoted(m):
        chars.extend(unescape(m.group(2)))
        return " "
    rest = re.sub(r"(['\"`])((?:\\.|(?!\1).)+)\1", take_quoted, rest)
    low = rest.lower()
    for pat, ch in WORD_CHARS:
        def sub(m, ch=ch):
            chars.append(ch)
            return " "
        low = re.sub(r"\b(?:%s)\b" % pat, sub, low)
    if re.search(r"\bwhite\s*space\b", low):
        extra_classes.append(r"\s")
        low = re.sub(r"\bwhite\s*space\b", " ", low)
    for tok in low.split():
        tok = tok.strip()
        if len(tok) == 1 and not tok.isalnum():
            chars.append(tok)
    return chars, extra_classes


def special_to_regex(text):
    raw = text.strip()
    low = raw.lower()
    m = re.match(r"^(?:any|every|all)?\s*(?:single\s+)?(?:unicode\s+)?"
                 r"(?:char(?:acter)?s?|thing|symbols?|text)?\s*(?:except|but|other\s+than|"
                 r"excluding|not)\b(.*)$", low, re.S)
    if m:
        idx = len(raw) - len(m.group(1))
        chars, classes = excluded_chars(raw[idx:])
        if classes:
            inner = "".join(re.escape(c) if c not in "\n\t\r" else
                            {"\n": r"\n", "\t": r"\t", "\r": r"\r"}[c] for c in sorted(set(chars)))
            return "[^%s%s]" % (inner, "".join(classes))
        return char_class(chars, True)
    if re.search(r"\bwhite\s*space\b", low):
        return r"\s"
    if "alphanumeric" in low or "alnum" in low:
        return "[A-Za-z0-9]"
    if re.search(r"\bhex", low):
        return "[0-9A-Fa-f]"
    if "letter" in low and "digit" in low:
        return "[A-Za-z0-9]"
    if "letter" in low:
        return "[A-Za-z]"
    if "digit" in low:
        return "[0-9]"
    if re.search(r"\bnew\s*line\b", low):
        return r"\n"
    if "printable" in low:
        return "[ -~]"
    return ANY


# ---------------------------------------------------------------- compiler

class Compiler:
    def __init__(self, rules, max_rec):
        self.rules = rules
        self.max_rec = max_rec
        self.counter = 0
        self.stack = {}
        self.name_groups = []
        self.args_groups = []
        self.size = 0

    def ref(self, name):
        if name in ("TOOL_NAME", "TOOL_ARGS"):
            inner = self.rule(name)
            g = "g%d" % self.counter
            self.counter += 1
            (self.name_groups if name == "TOOL_NAME" else self.args_groups).append(g)
            return "(?P<%s>%s)" % (g, inner)
        return self.rule(name)

    def rule(self, name):
        if name not in self.rules:
            return "(?:%s)" % BUILTINS[name]
        depth = self.stack.get(name, 0)
        if depth > self.max_rec:
            return "(?!)"
        self.stack[name] = depth + 1
        try:
            return "(?:%s)" % self.node(self.rules[name])
        finally:
            self.stack[name] = depth

    def node(self, n):
        self.size += 1
        if self.size > 200000:
            raise GrammarError("grammar too complex")
        k = n[0]
        if k == "term":
            return re.escape(n[1])
        if k == "special":
            return special_to_regex(n[1])
        if k == "ref":
            return self.ref(n[1])
        if k == "empty":
            return ""
        if k == "seq":
            return "".join("(?:%s)" % self.node(x) for x in n[1])
        if k == "alt":
            return "|".join(self.node(x) for x in n[1])
        if k == "opt":
            return "(?:%s)?" % self.node(n[1])
        if k == "rep":
            return "(?:%s)*" % self.node(n[1])
        if k == "times":
            return "(?:%s){%d}" % (self.node(n[2]), n[1])
        if k == "except":
            return "(?:(?!(?:%s))(?:%s))" % (self.node(n[2]), self.node(n[1]))
        raise GrammarError("bad node")


def refs_of(n, out):
    k = n[0]
    if k == "ref":
        out.add(n[1])
    elif k in ("seq", "alt"):
        for x in n[1]:
            refs_of(x, out)
    elif k in ("opt", "rep"):
        refs_of(n[1], out)
    elif k == "times":
        refs_of(n[2], out)
    elif k == "except":
        refs_of(n[1], out)
        refs_of(n[2], out)
    return out


class CompiledGrammar:
    def __init__(self, regex, name_groups, args_groups):
        self.regex = regex
        self.name_groups = name_groups
        self.args_groups = args_groups

    def extract(self, content):
        """Return list of (start_byte, end_byte, name, args_raw)."""
        res = []
        pos = 0
        n = len(content)
        rx = self.regex
        while pos <= n:
            try:
                m = rx.search(content, pos)
            except RecursionError:
                break
            if m is None:
                break
            s, e = m.span()
            if e == s:
                pos = s + 1
                continue
            name = None
            for g in self.name_groups:
                if m.group(g) is not None:
                    name = m.group(g)
                    break
            args = None
            for g in self.args_groups:
                if m.group(g) is not None:
                    args = m.group(g)
                    break
            if name is not None:
                res.append((s, e, name, args if args is not None else ""))
            pos = e
        if not res:
            return []
        # convert char offsets to UTF-8 byte offsets
        if content.isascii():
            out = [(s, e, nm, a) for s, e, nm, a in res]
        else:
            out = []
            for s, e, nm, a in res:
                bs = len(content[:s].encode("utf-8"))
                be = bs + len(content[s:e].encode("utf-8"))
                out.append((bs, be, nm, a))
        out.sort(key=lambda t: (t[0], t[1], t[2], t[3]))
        return out


def compile_grammar(text):
    """Parse and compile EBNF text. Raises GrammarError on failure."""
    try:
        rules = Parser(tokenize(text)).grammar()
    except RecursionError:
        raise GrammarError("grammar nesting too deep")
    for r in REQUIRED:
        if r not in rules:
            raise GrammarError("grammar must define nonterminal %s" % r)
    for name, body in rules.items():
        for ref in refs_of(body, set()):
            if ref not in rules and ref not in BUILTINS:
                raise GrammarError("undefined nonterminal %s in rule %s" % (ref, name))
    # reachability of TOOL_NAME / TOOL_ARGS from TOOL_CALL
    seen, todo = set(), ["TOOL_CALL"]
    while todo:
        r = todo.pop()
        if r in seen or r not in rules:
            continue
        seen.add(r)
        todo.extend(refs_of(rules[r], set()))
    seen.discard("TOOL_CALL")
    for r in ("TOOL_NAME", "TOOL_ARGS"):
        if r not in seen:
            raise GrammarError("TOOL_CALL must reference %s" % r)
    last_err = None
    for max_rec in (3, 2, 1, 0):
        try:
            c = Compiler(rules, max_rec)
            pattern = c.rule("TOOL_CALL")
            rx = re.compile(pattern)
            return CompiledGrammar(rx, c.name_groups, c.args_groups)
        except (GrammarError, re.error, RecursionError, OverflowError, AssertionError) as e:
            last_err = e
    raise GrammarError("grammar cannot be compiled: %s" % last_err)
