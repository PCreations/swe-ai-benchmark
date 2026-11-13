"""Structure-aware pattern matching with metavariables.

The matcher works on a language-aware token stream (comments are dropped,
string/number literals are atomic tokens, preprocessor lines are separators)
and binds each metavariable to a balanced token span that forms a single
expression-like element, using operator precedence to decide how far an
element may extend in a given pattern position.
"""

import re

# ---------------------------------------------------------------------------
# Language tables
# ---------------------------------------------------------------------------

OPERATORS = sorted(
    [
        ">>>=", "...", "**=", "//=", "<<=", ">>=", "===", "!==", ">>>", "->*", "<=>",
        "&&=", "||=", "??=", "**", "//", "==", "!=", "<=", ">=", "&&", "||", "??",
        "?.", "++", "--", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "<<", ">>",
        "->", "::", "=>", ":=", "@=", ".*",
    ],
    key=len,
    reverse=True,
)

OPEN = {"(": ")", "[": "]", "{": "}"}
CLOSE = {")", "]", "}"}
MEMBER_OPS = {".", "->", "?.", "::", ".*", "->*"}

_ASSIGN = {"=", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "<<=", ">>=",
           ">>>=", "**=", "//=", "@=", "&&=", "||=", "??=", ":="}

# Binary operator precedence (higher binds tighter) and right-associative levels.
BINARY = {
    "python": {
        **{op: 0 for op in _ASSIGN},
        "if": 2, "else": 2, "or": 3, "and": 4,
        "in": 6, "not": 6, "is": 6, "<": 6, ">": 6, "==": 6, ">=": 6, "<=": 6, "!=": 6,
        "|": 7, "^": 8, "&": 9, "<<": 10, ">>": 10, "+": 11, "-": 11,
        "*": 12, "@": 12, "/": 12, "//": 12, "%": 12, "**": 14,
    },
    "javascript": {
        "=>": 1, **{op: 2 for op in _ASSIGN}, "?": 3, ":": 3, "??": 4, "||": 4,
        "&&": 5, "|": 6, "^": 7, "&": 8, "==": 9, "!=": 9, "===": 9, "!==": 9,
        "<": 10, ">": 10, "<=": 10, ">=": 10, "in": 10, "instanceof": 10,
        "<<": 11, ">>": 11, ">>>": 11, "+": 12, "-": 12, "*": 13, "/": 13, "%": 13,
        "**": 14,
    },
    "cpp": {
        **{op: 2 for op in _ASSIGN}, "?": 2, ":": 2, "||": 4, "&&": 5, "|": 6, "^": 7,
        "&": 8, "==": 9, "!=": 9, "<": 10, ">": 10, "<=": 10, ">=": 10, "<=>": 11,
        "<<": 12, ">>": 12, "+": 13, "-": 13, "*": 14, "/": 14, "%": 14,
        ".*": 15, "->*": 15,
    },
}
RIGHT_ASSOC = {"python": {0, 2, 14}, "javascript": {1, 2, 3, 14}, "cpp": {2}}

# Prefix operators -> precedence contributed to the element (None = tight unary).
PREFIX = {
    "python": {"-": None, "+": None, "~": None, "*": None, "**": None,
               "await": None, "not": 5, "lambda": 1, "yield": 0},
    "javascript": {"-": None, "+": None, "!": None, "~": None, "++": None, "--": None,
                   "typeof": None, "void": None, "delete": None, "await": None,
                   "new": None, "...": None, "yield": 2},
    "cpp": {"-": None, "+": None, "!": None, "~": None, "*": None, "&": None, "&&": None,
            "++": None, "--": None, "sizeof": None, "new": None, "delete": None,
            "::": None, "co_await": None, "throw": 2},
}
POSTFIX = {"python": set(), "javascript": {"++", "--"}, "cpp": {"++", "--"}}

STATEMENT_KW = {
    "python": {"return", "def", "class", "import", "from", "pass", "break", "continue",
               "del", "global", "nonlocal", "assert", "raise", "while", "try", "except",
               "finally", "with", "elif"},
    "javascript": {"if", "else", "for", "while", "do", "return", "var", "let", "const",
                   "switch", "case", "default", "break", "continue", "throw", "try",
                   "catch", "finally", "import", "export", "debugger"},
    "cpp": {"if", "else", "for", "while", "do", "return", "switch", "case", "default",
            "break", "continue", "goto", "try", "catch", "typedef", "using", "namespace",
            "template", "struct", "class", "enum", "union", "public", "private",
            "protected", "static", "extern", "virtual", "inline"},
}
# Python keywords that are statements only at the start of a statement.
PY_STMT_START_KW = {"if", "else", "for", "async"}

_PY_STR_PREFIX = re.compile(r"(?i)(r|u|b|f|br|rb|fr|rf)\Z")
_CPP_STR_PREFIX = re.compile(r"(u8|u|U|L)?R?\Z")
_JS_REGEX_PREV_KW = {"return", "typeof", "instanceof", "in", "of", "new", "delete",
                     "void", "throw", "case", "do", "else", "yield", "await"}


class Tok:
    __slots__ = ("kind", "text", "start", "end", "stmt_start", "mv", "mate")

    def __init__(self, kind, text, start, end):
        self.kind = kind  # id num str op open close nl sep mv
        self.text = text
        self.start = start
        self.end = end
        self.stmt_start = False
        self.mv = None
        self.mate = None


def _is_ident_start(ch):
    return ch.isalpha() or ch == "_" or ch == "$" or ord(ch) > 127 and ch.isidentifier()


def _is_ident_char(ch):
    return ch.isalnum() or ch == "_" or ch == "$" or ord(ch) > 127 and ("a" + ch).isidentifier()


def _scan_quoted(text, i, quote):
    """i points just after the opening quote; returns index after closing quote."""
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == quote:
            return i + 1
        if ch == "\n":
            return i
        i += 1
    return n


def _scan_template(text, i):
    """i points after the opening backtick."""
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "`":
            return i + 1
        if ch == "$" and i + 1 < n and text[i + 1] == "{":
            i += 2
            depth = 1
            while i < n and depth:
                c = text[i]
                if c in "'\"":
                    i = _scan_quoted(text, i + 1, c)
                    continue
                if c == "`":
                    i = _scan_template(text, i + 1)
                    continue
                if c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                i += 1
            continue
        i += 1
    return n


def tokenize(text, lang, comments=None):
    toks = []
    n = len(text)
    i = 0
    depth = 0
    line_begin = True  # only whitespace seen since last newline

    def prev_sig():
        return toks[-1] if toks else None

    def add(kind, s, e):
        toks.append(Tok(kind, text[s:e], s, e))

    while i < n:
        ch = text[i]
        if ch == "\n":
            if lang == "python" and depth == 0 and toks and toks[-1].kind != "nl":
                add("nl", i, i + 1)
            i += 1
            line_begin = True
            continue
        if ch in " \t\r\f\v":
            i += 1
            continue
        if ch == "\\" and i + 1 < n and text[i + 1] in "\r\n":
            i += 2 if text[i + 1] == "\n" else 1
            continue
        at_line_begin = line_begin
        line_begin = False
        # comments
        if (lang == "python" and ch == "#") or (
            lang != "python" and ch == "/" and i + 1 < n and text[i + 1] == "/"
        ):
            j = text.find("\n", i)
            j = n if j == -1 else j
            if comments is not None:
                e = j - 1 if j > i and text[j - 1] == "\r" else j
                comments.append((i, e))
            i = j
            continue
        if lang != "python" and ch == "/" and i + 1 < n and text[i + 1] == "*":
            j = text.find("*/", i + 2)
            j = n if j == -1 else j + 2
            if comments is not None:
                comments.append((i, j))
            i = j
            continue
        if lang == "cpp" and ch == "#" and at_line_begin:
            j = i
            while True:
                k = text.find("\n", j)
                if k == -1:
                    j = n
                    break
                if text[k - 1] == "\\" or (text[k - 1] == "\r" and text[k - 2] == "\\"):
                    j = k + 1
                    continue
                j = k
                break
            add("sep", i, j)
            i = j
            continue
        # identifiers (and prefixed strings)
        if _is_ident_start(ch) and not (lang == "python" and ch == "$"):
            j = i + 1
            while j < n and _is_ident_char(text[j]) and not (lang == "python" and text[j] == "$"):
                j += 1
            word = text[i:j]
            if j < n and text[j] in "'\"":
                if lang == "python" and _PY_STR_PREFIX.match(word):
                    i = _py_string(text, i, j, add)
                    continue
                if lang == "cpp" and word and _CPP_STR_PREFIX.match(word):
                    if word.endswith("R") and text[j] == '"':
                        k = _cpp_raw(text, j)
                    else:
                        k = _scan_quoted(text, j + 1, text[j])
                    add("str", i, k)
                    i = k
                    continue
            add("id", i, j)
            i = j
            continue
        # numbers
        if ch.isdigit() or (ch == "." and i + 1 < n and text[i + 1].isdigit()):
            j = i + 1
            while j < n:
                c = text[j]
                if c.isalnum() or c == "_" or c == ".":
                    j += 1
                elif c in "+-" and text[j - 1] in "eEpP" and not text[i:j].lower().startswith("0x"):
                    j += 1
                elif lang == "cpp" and c == "'" and j + 1 < n and text[j + 1].isalnum():
                    j += 1
                else:
                    break
            add("num", i, j)
            i = j
            continue
        # strings
        if ch in "'\"":
            if lang == "python":
                i = _py_string(text, i, i, add)
            else:
                k = _scan_quoted(text, i + 1, ch)
                add("str", i, k)
                i = k
            continue
        if ch == "`" and lang == "javascript":
            k = _scan_template(text, i + 1)
            add("str", i, k)
            i = k
            continue
        if ch == "/" and lang == "javascript":
            p = prev_sig()
            if p is None or (p.kind in ("op", "open", "sep")) or (
                p.kind == "id" and p.text in _JS_REGEX_PREV_KW
            ):
                k = _js_regex(text, i)
                if k is not None:
                    add("str", i, k)
                    i = k
                    continue
        # brackets
        if ch in OPEN:
            add("open", i, i + 1)
            depth += 1
            i += 1
            continue
        if ch in CLOSE:
            add("close", i, i + 1)
            depth = max(0, depth - 1)
            i += 1
            continue
        # operators
        for op in OPERATORS:
            if text.startswith(op, i):
                if lang == "python" and op in ("?.", "??", "===", "!==", "&&", "||", "++", "--", "->*", "<=>", ".*"):
                    continue
                add("op", i, i + len(op))
                i += len(op)
                break
        else:
            add("op", i, i + 1)
            i += 1
    _finish(toks, lang)
    return toks


def _py_string(text, start, qpos, add):
    n = len(text)
    q = text[qpos]
    if text.startswith(q * 3, qpos):
        j = qpos + 3
        while j < n:
            if text[j] == "\\":
                j += 2
                continue
            if text.startswith(q * 3, j):
                j += 3
                break
            j += 1
        else:
            j = n
        j = min(j, n)
    else:
        j = _scan_quoted(text, qpos + 1, q)
    add("str", start, j)
    return j


def _cpp_raw(text, qpos):
    m = re.compile(r'"([^()\\\s]{0,16})\(').match(text, qpos)
    if not m:
        return _scan_quoted(text, qpos + 1, '"')
    end = text.find(")" + m.group(1) + '"', m.end())
    return len(text) if end == -1 else end + len(m.group(1)) + 2


def _js_regex(text, i):
    n = len(text)
    j = i + 1
    in_class = False
    while j < n:
        c = text[j]
        if c == "\n":
            return None
        if c == "\\":
            j += 2
            continue
        if in_class:
            if c == "]":
                in_class = False
        elif c == "[":
            in_class = True
        elif c == "/":
            j += 1
            while j < n and (text[j].isalnum() or text[j] == "_"):
                j += 1
            return j
        j += 1
    return None


def _finish(toks, lang):
    """Pair brackets and mark statement-start tokens."""
    stack = []
    for idx, t in enumerate(toks):
        if t.kind == "open":
            stack.append(idx)
        elif t.kind == "close":
            while stack and OPEN[toks[stack[-1]].text] != t.text:
                stack.pop()
            if stack:
                o = stack.pop()
                toks[o].mate = idx
                t.mate = o
    depth = 0
    prev = None
    for t in toks:
        if lang == "python":
            t.stmt_start = prev is None or prev.kind == "nl" or (
                depth == 0 and prev.text in (":", ";")
            )
        if t.kind == "open":
            depth += 1
        elif t.kind == "close":
            depth = max(0, depth - 1)
        prev = t


# ---------------------------------------------------------------------------
# Patterns
# ---------------------------------------------------------------------------

_MV_RE = re.compile(r"\$\$|\$([A-Za-z_][A-Za-z0-9_]*)(\?)?")


def _placeholder(i):
    return f"zzMV{i}zz"


def compile_pattern(pattern, lang):
    """Return a list of token-sequence variants (optional metavariables expand)."""
    pieces = []  # list of str or (name, optional)
    pos = 0
    for m in _MV_RE.finditer(pattern):
        pieces.append(pattern[pos:m.start()])
        if m.group(0) == "$$":
            pieces.append("$")
        else:
            pieces.append((m.group(1), bool(m.group(2))))
        pos = m.end()
    pieces.append(pattern[pos:])
    optional_idx = [k for k, p in enumerate(pieces) if isinstance(p, tuple) and p[1]]
    variants = []
    for mask in range(1 << len(optional_idx)):
        dropped = {optional_idx[b] for b in range(len(optional_idx)) if mask >> b & 1}
        src = []
        names = {}
        for k, p in enumerate(pieces):
            if isinstance(p, tuple):
                if k in dropped:
                    src.append(" ")
                    continue
                ph = _placeholder(k)
                names[ph] = "$" + p[0]
                src.append(" " + ph + " ")
            else:
                src.append(p)
        toks = tokenize("".join(src), lang)
        while toks and toks[-1].kind == "nl":
            toks.pop()
        while toks and toks[0].kind == "nl":
            toks.pop(0)
        for t in toks:
            if t.kind == "id" and t.text in names:
                t.kind = "mv"
                t.mv = names[t.text]
        if toks:
            variants.append(_annotate(toks, lang))
    return variants


def _annotate(toks, lang):
    """Compute per-metavariable context constraints."""
    binary = BINARY[lang]
    result = []
    for i, t in enumerate(toks):
        cons = None
        if t.kind == "mv":
            cons = {"member": False, "postfix": False, "unary": False,
                    "left_of": None, "right_of": None}
            left = toks[i - 1] if i > 0 else None
            right = toks[i + 1] if i + 1 < len(toks) else None
            if left is not None and left.kind == "op":
                left_binary = i >= 2 and _ends_operand(toks[i - 2], lang)
                if left.text in MEMBER_OPS and left_binary:
                    cons["member"] = True
                elif left_binary and left.text in binary:
                    cons["right_of"] = binary[left.text]
                elif not left_binary and left.text in PREFIX[lang]:
                    cons["unary"] = True
            elif left is not None and left.kind == "id" and left.text in binary and i >= 2 \
                    and _ends_operand(toks[i - 2], lang):
                cons["right_of"] = binary[left.text]
            elif left is not None and left.kind == "id" and left.text in PREFIX[lang]:
                if PREFIX[lang][left.text] is None:
                    cons["unary"] = True
            if right is not None:
                if right.kind == "open" and right.text in "([":
                    cons["postfix"] = True
                elif right.kind == "op" and right.text in MEMBER_OPS:
                    cons["postfix"] = True
                elif right.text in binary and right.kind in ("op", "id") and right.text not in POSTFIX[lang]:
                    cons["left_of"] = binary[right.text]
        result.append((t, cons))
    return result


def _ends_operand(t, lang):
    if t.kind in ("num", "str", "mv", "close"):
        return True
    if t.kind == "id":
        return not _is_operator_word(t.text, lang)
    return t.kind == "op" and t.text in POSTFIX[lang]


def _is_operator_word(word, lang):
    return word in BINARY[lang] or word in PREFIX[lang] or word in STATEMENT_KW[lang]


# ---------------------------------------------------------------------------
# Element analysis
# ---------------------------------------------------------------------------

INF = 1000


def analyze(toks, a, e, lang):
    """Analyze tokens[a:e] at top level. Returns (min_prec, starts_with_prefix,
    single_ident) or None if the span is not a single element."""
    binary = BINARY[lang]
    prefix = PREFIX[lang]
    stmt_kw = STATEMENT_KW[lang]
    expect = True
    min_prec = INF
    has_prefix = False
    allow_name = False  # after JS 'function'/'class'
    pending_q = 0
    i = a
    count = 0
    while i < e:
        t = toks[i]
        count += 1
        k = t.kind
        txt = t.text
        if k in ("nl", "sep") or k == "close":
            return None
        if k == "op" and txt in (",", ";"):
            return None
        if k == "id" and (txt in stmt_kw or (
                lang == "python" and t.stmt_start and txt in PY_STMT_START_KW)):
            return None
        if k == "open":
            if t.mate is None or t.mate >= e:
                return None
            # parenthesised operand or postfix call/index/body
            expect = False
            allow_name = False
            i = t.mate + 1
            continue
        if k == "id" and lang == "python" and txt == "lambda" and expect:
            # skip parameter list up to the top-level ':'
            j = i + 1
            while j < e and not (toks[j].kind == "op" and toks[j].text == ":"):
                if toks[j].kind == "open":
                    if toks[j].mate is None:
                        return None
                    j = toks[j].mate
                elif toks[j].kind in ("nl", "sep", "close"):
                    return None
                j += 1
            if j >= e:
                return None
            min_prec = min(min_prec, prefix["lambda"])
            if i == a:
                has_prefix = True
            i = j + 1
            expect = True
            continue
        if k in ("num", "str") or (k == "id" and not _is_operator_word(txt, lang)):
            if not expect:
                if allow_name and k == "id":
                    allow_name = False
                    i += 1
                    continue
                if not (k == "str" and toks[i - 1].kind == "str"):
                    return None
            if lang == "javascript" and txt in ("function", "class", "async"):
                allow_name = True
            expect = False
            i += 1
            continue
        # operator (symbolic or word)
        if expect:
            if txt in prefix:
                p = prefix[txt]
                if p is not None:
                    min_prec = min(min_prec, p)
                if i == a:
                    has_prefix = True
                i += 1
                continue
            return None
        if txt in MEMBER_OPS:
            if i + 1 >= e:
                return None
            nxt = toks[i + 1]
            if nxt.kind == "id" or (nxt.kind == "op" and nxt.text in ("~", "*")):
                i += 2
                continue
            if nxt.kind == "open" and txt == "?.":
                i += 1
                continue
            return None
        if txt in POSTFIX[lang]:
            i += 1
            continue
        if txt in binary:
            if txt == ":" and lang != "python":
                if pending_q <= 0:
                    return None
                pending_q -= 1
            elif txt == "?":
                pending_q += 1
            elif txt == "if" and lang == "python":
                pending_q += 1
            elif txt == "else" and lang == "python":
                if pending_q <= 0:
                    return None
                pending_q -= 1
            min_prec = min(min_prec, binary[txt])
            expect = True
            # python 'not in' / 'is not'
            if lang == "python" and txt in ("not", "is") and i + 1 < e:
                if (txt == "not" and toks[i + 1].text == "in") or (
                    txt == "is" and toks[i + 1].text == "not"
                ):
                    i += 1
            i += 1
            continue
        return None
    if expect or count == 0 or pending_q:
        return None
    single = e - a == 1 and toks[a].kind == "id"
    return min_prec, has_prefix, single


def _satisfies(info, cons, lang):
    min_prec, has_prefix, single = info
    if cons["member"]:
        return single
    if cons["postfix"] and (min_prec < INF or has_prefix):
        return False
    if cons["unary"] and min_prec < INF:
        return False
    right_assoc = RIGHT_ASSOC[lang]
    lo = cons["left_of"]
    if lo is not None and min_prec < INF:
        if not (min_prec > lo or (min_prec == lo and lo not in right_assoc)):
            return False
    ro = cons["right_of"]
    if ro is not None and min_prec < INF:
        if not (min_prec > ro or (min_prec == ro and ro in right_assoc)):
            return False
    return True


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

def _candidate_ends(toks, a, lang):
    """Yield exclusive end indices of balanced top-level spans starting at a."""
    n = len(toks)
    i = a
    lambda_pending = 0
    q_pending = 0
    while i < n:
        t = toks[i]
        if t.kind in ("nl", "sep", "close"):
            return
        if t.kind == "op":
            if t.text == ";":
                return
            if t.text == ",":
                if not lambda_pending:
                    return
            if t.text == ":":
                if lambda_pending:
                    lambda_pending -= 1
                elif q_pending:
                    q_pending -= 1
                else:
                    return
            if t.text == "?":
                q_pending += 1
        if t.kind == "id" and lang == "python" and t.text == "lambda":
            lambda_pending += 1
        if t.kind == "open":
            if t.mate is None:
                return
            i = t.mate + 1
        else:
            i += 1
        yield i


def _text_key(toks, a, e):
    return tuple(t.text for t in toks[a:e])


def match_at(ptoks, toks, s, lang):
    """Yield (end_index, bindings) for all matches of the pattern starting at s."""
    n = len(toks)
    plen = len(ptoks)

    def rec(pi, si, binds):
        if pi == plen:
            yield si, binds
            return
        pt, cons = ptoks[pi]
        if pt.kind != "mv":
            if si < n and toks[si].text == pt.text and (toks[si].kind == "nl") == (pt.kind == "nl"):
                yield from rec(pi + 1, si + 1, binds)
            elif (pt.kind == "close" and si + 1 < n and toks[si].text == ","
                  and toks[si + 1].text == pt.text):
                # tolerate a trailing comma before a closing bracket
                yield from rec(pi + 1, si + 2, binds)
            return
        if si >= n:
            return
        nxt = ptoks[pi + 1][0] if pi + 1 < plen else None
        bound = binds.get(pt.mv)
        if bound is not None:
            want = bound[0]
            e = si + len(want)
            if e <= n and _text_key(toks, si, e) == want:
                info = analyze(toks, si, e, lang)
                if info is not None and _satisfies(info, cons, lang):
                    nb = dict(binds)
                    nb[pt.mv] = (want, bound[1] + [(si, e)])
                    yield from rec(pi + 1, e, nb)
            return
        for e in _candidate_ends(toks, si, lang):
            if nxt is not None and nxt.kind != "mv":
                if e >= n:
                    continue
                if toks[e].text != nxt.text and not (
                    nxt.kind == "close" and toks[e].text == "," and e + 1 < n
                    and toks[e + 1].text == nxt.text
                ):
                    continue
            info = analyze(toks, si, e, lang)
            if info is None or not _satisfies(info, cons, lang):
                continue
            nb = dict(binds)
            nb[pt.mv] = (_text_key(toks, si, e), [(si, e)])
            yield from rec(pi + 1, e, nb)

    yield from rec(0, s, {})


def find_matches(variants, toks, lang):
    """Return a list of (start_off, end_off, captures) for a token stream, where
    captures maps name -> list of (start_off, end_off)."""
    found = {}
    for ptoks in variants:
        first = ptoks[0][0]
        for s in range(len(toks)):
            t = toks[s]
            if t.kind in ("nl", "sep"):
                continue
            if first.kind != "mv":
                if t.text != first.text:
                    continue
            elif t.kind == "close" or (t.kind == "op" and t.text not in PREFIX[lang]):
                continue
            if s > 0 and toks[s - 1].kind == "op" and toks[s - 1].text in MEMBER_OPS \
                    and not (lang == "cpp" and toks[s - 1].text == "::"
                             and (s < 2 or not _ends_operand(toks[s - 2], lang))):
                continue
            for e, binds in match_at(ptoks, toks, s, lang):
                if e <= s:
                    continue
                span = (toks[s].start, toks[e - 1].end)
                caps = {
                    name: [(toks[a].start, toks[b - 1].end) for a, b in occ]
                    for name, (_, occ) in binds.items()
                }
                prev = found.get(span)
                if prev is None or len(caps) > len(prev):
                    found[span] = caps
    # keep outermost matches only
    spans = sorted(found, key=lambda sp: (sp[0], -sp[1]))
    result = []
    max_end = -1
    for sp in spans:
        if sp[1] <= max_end:
            continue
        max_end = max(max_end, sp[1])
        result.append((sp[0], sp[1], found[sp]))
    return result
