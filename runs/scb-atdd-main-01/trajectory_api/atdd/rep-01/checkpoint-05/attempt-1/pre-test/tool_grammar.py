"""ISO/IEC 14977-style EBNF parsing and tool-call extraction.

A grammar is compiled into a small node graph.  Matching is done with a
memoised "set of end positions" recogniser that explores every derivation, so
results are independent of rule ordering and fully deterministic.  Each result
carries the spans captured by the TOOL_NAME / TOOL_ARGS nonterminals.
"""
import re

REQUIRED_RULES = ("TOOL_CALL", "TOOL_NAME", "TOOL_ARGS")


class GrammarError(Exception):
    pass


# ---------------------------------------------------------------- lexer

_IDENT_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]*")
_INT_RE = re.compile(r"[0-9]+")
_SYMBOLS = {
    "(/": "[", "/)": "]", "(:": "{", ":)": "}",
}
_SINGLE = set("=;.,|[]{}()-*")


def _unescape(s):
    """Interpret common backslash escapes (\\n, \\t, \\r, \\\\, quotes)."""
    if "\\" not in s:
        return s
    table = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"', "0": "\0"}
    return re.sub(r"\\(.)", lambda m: table.get(m.group(1), m.group(0)), s, flags=re.S)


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
        two = text[i:i + 2]
        if two in _SYMBOLS:
            toks.append(("sym", _SYMBOLS[two], i))
            i += 2
            continue
        if c in "'\"":
            j = text.find(c, i + 1)
            if j < 0:
                raise GrammarError("unterminated terminal string at offset %d" % i)
            toks.append(("term", _unescape(text[i + 1:j]), i))
            i = j + 1
            continue
        if c == "?":
            j = text.find("?", i + 1)
            if j < 0:
                raise GrammarError("unterminated special sequence at offset %d" % i)
            toks.append(("special", text[i + 1:j], i))
            i = j + 1
            continue
        m = _IDENT_RE.match(text, i)
        if m:
            toks.append(("ident", m.group(0), i))
            i = m.end()
            continue
        m = _INT_RE.match(text, i)
        if m:
            toks.append(("int", int(m.group(0)), i))
            i = m.end()
            continue
        if c in _SINGLE:
            toks.append(("sym", c, i))
            i += 1
            continue
        raise GrammarError("unexpected character %r at offset %d" % (c, i))
    toks.append(("eof", None, n))
    return toks


# ---------------------------------------------------------------- nodes

class Node:
    __slots__ = ("kind", "a", "b", "uid")

    def __init__(self, kind, a=None, b=None):
        self.kind = kind
        self.a = a
        self.b = b
        self.uid = None


EMPTY_SEQ = ("seq",)


class _Parser:
    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    def peek(self):
        return self.toks[self.i]

    def take(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def is_sym(self, *vals):
        t = self.peek()
        return t[0] == "sym" and t[1] in vals

    def expect_sym(self, val):
        t = self.take()
        if t[0] != "sym" or t[1] != val:
            raise GrammarError("expected %r at offset %d" % (val, t[2]))
        return t

    def grammar(self):
        rules = {}
        order = []
        while self.peek()[0] != "eof":
            t = self.take()
            if t[0] != "ident":
                raise GrammarError("expected rule name at offset %d" % t[2])
            name = t[1]
            self.expect_sym("=")
            body = self.alt()
            t2 = self.take()
            if t2[0] != "sym" or t2[1] not in (";", "."):
                raise GrammarError("expected ';' to terminate rule %s at offset %d"
                                   % (name, t2[2]))
            if name in rules:
                raise GrammarError("rule %s defined more than once" % name)
            rules[name] = body
            order.append(name)
        if not rules:
            raise GrammarError("grammar defines no rules")
        return rules

    def alt(self):
        items = [self.seq()]
        while self.is_sym("|"):
            self.take()
            items.append(self.seq())
        return items[0] if len(items) == 1 else Node("alt", items)

    def seq(self):
        items = [self.exc()]
        while self.is_sym(","):
            self.take()
            items.append(self.exc())
        items = [x for x in items if not (x.kind == "seq" and not x.a)]
        if len(items) == 1:
            return items[0]
        return Node("seq", items)

    def exc(self):
        a = self.term()
        if self.is_sym("-"):
            self.take()
            b = self.term()
            return Node("exc", a, b)
        return a

    def term(self):
        t = self.peek()
        if t[0] == "int":
            self.take()
            self.expect_sym("*")
            return Node("cnt", t[1], self.primary())
        return self.primary()

    def primary(self):
        t = self.peek()
        if t[0] == "term":
            self.take()
            return Node("lit", t[1])
        if t[0] == "ident":
            self.take()
            return Node("ref", t[1])
        if t[0] == "special":
            self.take()
            return Node("chr", special_class(t[1]))
        if t[0] == "sym":
            v = t[1]
            if v in ("[", "{", "("):
                self.take()
                inner = self.alt()
                close = {"[": "]", "{": "}", "(": ")"}[v]
                self.expect_sym(close)
                if v == "[":
                    return Node("opt", inner)
                if v == "{":
                    return Node("rep", inner)
                return inner
            if v in (";", ".", "|", ",", ")", "]", "}", "-"):
                return Node("seq", [])  # empty sequence
        if t[0] == "eof":
            raise GrammarError("unexpected end of grammar")
        raise GrammarError("unexpected token at offset %d" % t[2])


# ---------------------------------------------------------------- char classes

def _any(c):
    return True


def special_class(text):
    """Interpret a special sequence as a single-character class."""
    low = text.strip().lower()
    m = re.search(r"\b(except|but|excluding|other than|not)\b", low)
    base = low[:m.start()] if m else low
    excl_src = text.strip()[m.end():] if m else ""
    excl_low = excl_src.lower()

    if "any" in base or "all" in base or "char" in base:
        inc = _any
    elif "letter" in base:
        inc = str.isalpha
    elif "digit" in base:
        inc = str.isdigit
    elif "whitespace" in base or "space" in base:
        inc = str.isspace
    elif "newline" in base:
        inc = lambda c: c in "\r\n"  # noqa: E731
    else:
        inc = _any

    if not m:
        return inc

    chars = set()
    space_excl = False
    for q1, q2 in re.findall(r"'([^']*)'|\"([^\"]*)\"", excl_src):
        chars.update(_unescape(q1 or q2))
    words = re.sub(r"'[^']*'|\"[^\"]*\"", " ", excl_low)
    if "backtick" in words or "back tick" in words or "grave" in words:
        chars.add("`")
    if "double quote" in words or "double-quote" in words:
        chars.add('"')
    if "single quote" in words or "apostrophe" in words:
        chars.add("'")
    if re.search(r"(?<!double )(?<!single )(?<!double-)\bquotes?\b", words):
        chars.add('"')
    if "newline" in words or "line break" in words:
        chars.update("\r\n")
    if "tab" in words:
        chars.add("\t")
    if "whitespace" in words:
        space_excl = True
    elif re.search(r"\bspaces?\b", words):
        chars.add(" ")
    frozen = frozenset(chars)

    def pred(c):
        if c in frozen or (space_excl and c.isspace()):
            return False
        return inc(c)
    return pred


_BUILTINS = {
    "letter": str.isalpha,
    "digit": str.isdigit,
    "decimal_digit": str.isdigit,
    "alnum": str.isalnum,
    "whitespace": str.isspace,
    "space": lambda c: c == " ",
    "newline": lambda c: c in "\r\n",
    "character": _any,
    "char": _any,
    "any": _any,
    "any_char": _any,
    "any_character": _any,
}


# ---------------------------------------------------------------- compiled grammar

class Grammar:
    def __init__(self, text):
        rules = _Parser(tokenize(text)).grammar()
        for r in REQUIRED_RULES:
            if r not in rules:
                raise GrammarError("grammar must define %s" % r)
        self.rules = rules
        self._nodes = []
        for body in rules.values():
            self._link(body)
        reach = self._reachable("TOOL_CALL")
        for r in ("TOOL_NAME", "TOOL_ARGS"):
            if r not in reach:
                raise GrammarError("%s must be referenced within TOOL_CALL" % r)
        self.root = rules["TOOL_CALL"]

    def _link(self, node):
        stack = [node]
        while stack:
            n = stack.pop()
            if n.uid is not None:
                continue
            n.uid = len(self._nodes)
            self._nodes.append(n)
            k = n.kind
            if k in ("seq", "alt"):
                # collapse alternation of single characters into a class
                if k == "alt" and all(x.kind == "lit" and len(x.a) == 1 for x in n.a):
                    chars = frozenset(x.a for x in n.a)
                    n.kind, n.a = "chr", chars.__contains__
                    continue
                stack.extend(n.a)
            elif k in ("opt", "rep"):
                stack.append(n.a)
            elif k == "cnt":
                stack.append(n.b)
            elif k == "exc":
                stack.append(n.a)
                stack.append(n.b)
            elif k == "ref":
                if n.a in self.rules:
                    n.b = self.rules[n.a]
                elif n.a in _BUILTINS:
                    n.b = Node("chr", _BUILTINS[n.a])
                    stack.append(n.b)
                else:
                    n.b = None  # undefined: never matches

    def _reachable(self, start):
        seen_rules = {start}
        seen = set()
        stack = [self.rules[start]]
        while stack:
            n = stack.pop()
            if n.uid in seen:
                continue
            seen.add(n.uid)
            k = n.kind
            if k in ("seq", "alt"):
                stack.extend(n.a)
            elif k in ("opt", "rep"):
                stack.append(n.a)
            elif k == "cnt":
                stack.append(n.b)
            elif k == "exc":
                stack.append(n.a)
            elif k == "ref" and n.a in self.rules:
                seen_rules.add(n.a)
                stack.append(self.rules[n.a])
        return seen_rules

    # ------------------------------------------------------------ matching

    def extract(self, content):
        """Return list of (start, end, name_span, args_span) in character offsets."""
        m = _Matcher(content)
        out = []
        i, n = 0, len(content)
        root = self.root
        while i < n:
            best = None
            for e, ns, as_ in m.ends(root, i):
                if e <= i:
                    continue
                name = content[ns[0]:ns[1]] if ns else ""
                args = content[as_[0]:as_[1]] if as_ else ""
                key = (e, name, args)
                if best is None or key < best:
                    best = key
            if best is None:
                i += 1
                continue
            out.append((i, best[0], best[1], best[2]))
            i = best[0]
        return out


class _Matcher:
    def __init__(self, s):
        self.s = s
        self.n = len(s)
        self.memo = {}

    def ends(self, node, pos):
        key = (node.uid, pos)
        memo = self.memo
        r = memo.get(key)
        if r is not None:
            return r
        memo[key] = ()  # left-recursion guard
        r = self._compute(node, pos)
        memo[key] = r
        return r

    def _compute(self, node, pos):
        k = node.kind
        s = self.s
        if k == "chr":
            if pos < self.n and node.a(s[pos]):
                return ((pos + 1, None, None),)
            return ()
        if k == "lit":
            if s.startswith(node.a, pos):
                return ((pos + len(node.a), None, None),)
            return ()
        if k == "seq":
            return self._seq(node.a, pos)
        if k == "alt":
            res = set()
            for x in node.a:
                res.update(self.ends(x, pos))
            return tuple(sorted(res, key=_sort_key))
        if k == "opt":
            res = set(self.ends(node.a, pos))
            res.add((pos, None, None))
            return tuple(sorted(res, key=_sort_key))
        if k == "rep":
            res = {(pos, None, None)}
            frontier = [(pos, None, None)]
            while frontier:
                nxt = []
                for p, n1, a1 in frontier:
                    for e, n2, a2 in self.ends(node.a, p):
                        if e <= p:
                            continue
                        item = (e, n1 or n2, a1 or a2)
                        if item not in res:
                            res.add(item)
                            nxt.append(item)
                frontier = nxt
            return tuple(sorted(res, key=_sort_key))
        if k == "cnt":
            return self._seq([node.b] * node.a, pos)
        if k == "exc":
            bad = {e for e, _, _ in self.ends(node.b, pos)}
            return tuple(x for x in self.ends(node.a, pos) if x[0] not in bad)
        if k == "ref":
            if node.b is None:
                return ()
            inner = self.ends(node.b, pos)
            if node.a == "TOOL_NAME":
                return tuple(sorted({(e, (pos, e), None) for e, _, _ in inner}, key=_sort_key))
            if node.a == "TOOL_ARGS":
                return tuple(sorted({(e, None, (pos, e)) for e, _, _ in inner}, key=_sort_key))
            return inner
        raise AssertionError(k)

    def _seq(self, items, pos):
        cur = {(pos, None, None)}
        for x in items:
            nxt = set()
            for p, n1, a1 in cur:
                for e, n2, a2 in self.ends(x, p):
                    nxt.add((e, n1 or n2, a1 or a2))
            if not nxt:
                return ()
            cur = nxt
        return tuple(sorted(cur, key=_sort_key))


def _sort_key(item):
    e, n, a = item
    return (e, n or (-1, -1), a or (-1, -1))


def compile_grammar(text):
    try:
        return Grammar(text)
    except RecursionError:
        raise GrammarError("grammar is nested too deeply")


def extract_tool_calls(grammar, content):
    """Tool calls in content as dicts with UTF-8 byte spans; [] on failure."""
    try:
        found = grammar.extract(content)
    except (RecursionError, MemoryError):
        return []
    if not found:
        return []
    calls = []
    for start, end, name, args in found:
        bs = len(content[:start].encode("utf-8"))
        be = bs + len(content[start:end].encode("utf-8"))
        calls.append({"name": name, "args_raw": args, "span": {"start": bs, "end": be}})
    calls.sort(key=lambda c: (c["span"]["start"], c["span"]["end"], c["name"], c["args_raw"]))
    return calls
