"""Structure-aware pattern matching with metavariables.

Source and pattern are tokenized per language (comments dropped, string
literals kept as single tokens) and turned into a bracket tree. A pattern is
matched against every token position of the source tree; metavariables bind
to a single expression-like element (an operand with its postfix chain).
"""

import itertools
import re

# --------------------------------------------------------------------------
# Tokenizer
# --------------------------------------------------------------------------

_OPS = {
    "python": [
        "**=", "//=", ">>=", "<<=", "...",
        "**", "//", "<<", ">>", "<=", ">=", "==", "!=", "->", ":=",
        "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "@=",
    ],
    "javascript": [
        ">>>=", "===", "!==", "**=", "<<=", ">>=", ">>>", "...", "&&=", "||=",
        "??=", "=>", "==", "!=", "<=", ">=", "&&", "||", "??", "?.", "++", "--",
        "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "**", "<<", ">>",
    ],
    "cpp": [
        "<<=", ">>=", "->*", "<=>", "...",
        "::", "->", ".*", "++", "--", "<<", ">>", "<=", ">=", "==", "!=",
        "&&", "||", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "##",
    ],
    "rust": [
        "<<=", ">>=", "...", "..=", "::", "->", "=>", "==", "!=", "<=", ">=",
        "&&", "||", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "<<", ">>",
        "..",
    ],
    "java": [
        ">>>=", "<<=", ">>=", ">>>", "...", "->", "::", "++", "--", "==", "!=",
        "<=", ">=", "&&", "||", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=",
        "<<", ">>",
    ],
    "go": [
        "<<=", ">>=", "&^=", "...", ":=", "<-", "&^", "++", "--", "==", "!=",
        "<=", ">=", "&&", "||", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=",
        "<<", ">>",
    ],
    "haskell": [],  # operators are maximal runs of symbol characters
}
for _k in _OPS:
    _OPS[_k].sort(key=len, reverse=True)

_KEYWORDS = {
    "python": {
        "and", "as", "assert", "async", "await", "break", "class", "continue",
        "def", "del", "elif", "else", "except", "finally", "for", "from",
        "global", "if", "import", "in", "is", "lambda", "nonlocal", "not",
        "or", "pass", "raise", "return", "try", "while", "with", "yield",
    },
    "javascript": {
        "break", "case", "catch", "class", "const", "continue", "debugger",
        "default", "delete", "do", "else", "export", "extends", "finally",
        "for", "function", "if", "import", "in", "instanceof", "let", "new",
        "return", "switch", "throw", "try", "typeof", "var", "void", "while",
        "with", "yield", "await", "of", "static",
    },
    "cpp": {
        "alignas", "alignof", "asm", "auto", "bool", "break", "case", "catch",
        "char", "class", "const", "constexpr", "const_cast", "continue",
        "decltype", "default", "delete", "do", "double", "dynamic_cast",
        "else", "enum", "explicit", "export", "extern", "float", "for",
        "friend", "goto", "if", "inline", "int", "long", "mutable",
        "namespace", "new", "noexcept", "operator", "private", "protected",
        "public", "register", "reinterpret_cast", "return", "short", "signed",
        "sizeof", "static", "static_assert", "static_cast", "struct", "switch",
        "template", "throw", "try", "typedef", "typeid", "typename", "union",
        "unsigned", "using", "virtual", "void", "volatile", "while",
    },
    "rust": {
        "as", "async", "await", "break", "const", "continue", "crate", "dyn",
        "else", "enum", "extern", "fn", "for", "if", "impl", "in", "let",
        "loop", "match", "mod", "move", "mut", "pub", "ref", "return",
        "static", "struct", "trait", "type", "unsafe", "use", "where",
        "while", "yield",
    },
    "java": {
        "abstract", "assert", "boolean", "break", "byte", "case", "catch",
        "char", "class", "const", "continue", "default", "do", "double",
        "else", "enum", "extends", "final", "finally", "float", "for", "goto",
        "if", "implements", "import", "instanceof", "int", "interface",
        "long", "native", "new", "package", "private", "protected", "public",
        "return", "short", "static", "strictfp", "switch", "synchronized",
        "throw", "throws", "transient", "try", "void", "volatile", "while",
    },
    "go": {
        "break", "case", "chan", "const", "continue", "default", "defer",
        "else", "fallthrough", "for", "func", "go", "goto", "if", "import",
        "interface", "map", "package", "range", "return", "select", "struct",
        "switch", "type", "var",
    },
    "haskell": {
        "case", "class", "data", "default", "deriving", "do", "else",
        "foreign", "if", "import", "in", "infix", "infixl", "infixr",
        "instance", "let", "module", "newtype", "of", "then", "type", "where",
    },
}

_PREFIX_OPS = {
    "python": {"-", "+", "~", "not", "await", "*", "**"},
    "javascript": {"-", "+", "!", "~", "++", "--", "new", "await", "typeof",
                   "void", "delete", "..."},
    "cpp": {"-", "+", "!", "~", "++", "--", "*", "&", "new", "delete", "sizeof"},
    "rust": {"-", "!", "*", "&", "&&", "mut"},
    "java": {"-", "+", "!", "~", "++", "--", "new"},
    "go": {"-", "+", "!", "^", "*", "&", "<-"},
    "haskell": {"-"},
}

_MEMBER_OPS = {".", "?.", "->", "::"}
_OPEN = {"(": ")", "[": "]", "{": "}"}
_CLOSE = {v: k for k, v in _OPEN.items()}

_PY_STR_PREFIX = re.compile(r"(?i)(?:r|u|b|f|br|rb|fr|rf)$")
_CPP_STR_PREFIX = re.compile(r"(?:L|u|U|u8)?R?$")
_MV_RE = re.compile(r"\$([A-Za-z_][A-Za-z0-9_]*)(\??)")


class Tok:
    __slots__ = ("type", "text", "start", "end", "name", "optional")

    def __init__(self, type_, text, start, end, name=None, optional=False):
        self.type = type_      # id, num, str, op, mv
        self.text = text
        self.start = start
        self.end = end
        self.name = name
        self.optional = optional

    def __repr__(self):
        return "Tok(%s,%r)" % (self.type, self.text)


class Group:
    __slots__ = ("open", "children", "close", "start", "end")
    type = "group"

    def __init__(self, open_tok, children, close_tok):
        self.open = open_tok
        self.children = children
        self.close = close_tok
        self.start = open_tok.start
        self.end = close_tok.end

    def __repr__(self):
        return "Group(%s%r%s)" % (self.open.text, self.children, self.close.text)


# Languages where a metavariable that is alone inside brackets may capture
# the whole bracket content (several comma-separated items), as in
# `log.Println($ARGS)` or `println!($MSG)`. Python/JavaScript/C++ keep the
# original single-element semantics (`print($A)` does not match `print(a, b)`).
_GROUP_CAPTURE_LANGS = {"rust", "java", "go", "haskell"}
_DOLLAR_IDENT_LANGS = {"javascript", "cpp", "java"}
_HS_SYMBOLS = set("!#$%&*+./<=>?@\\^|-~:")
_HS_LINE_COMMENT = re.compile(r"--+(?![!#$%&*+./<=>?@\\^|~:-])")
_SLASH_COMMENT_LANGS = {"javascript", "cpp", "rust", "java", "go"}
_RUST_STR_PREFIX = re.compile(r"(?:b|c)?r(#*)$|(?:b|c)$")


def _is_id_char(ch, lang):
    return ch.isalnum() or ch == "_" or (ch == "$" and lang in _DOLLAR_IDENT_LANGS)


def _scan_nested_comment(text, i, open_, close):
    """Scan a nestable block comment starting at text[i]; return end index."""
    n = len(text)
    depth = 0
    j = i
    while j < n:
        if text.startswith(open_, j):
            depth += 1
            j += len(open_)
        elif text.startswith(close, j):
            depth -= 1
            j += len(close)
            if depth == 0:
                return j
        else:
            j += 1
    return n


def _scan_raw(text, i, closing):
    """Scan from text[i] (opening delimiter already at i) without escapes."""
    end = text.find(closing, i + 1)
    return len(text) if end == -1 else end + len(closing)


def _scan_quoted(text, i, quote):
    """Scan a quoted string starting at text[i] == first char of quote."""
    n = len(text)
    j = i + len(quote)
    while j < n:
        ch = text[j]
        if ch == "\\":
            j += 2
            continue
        if text.startswith(quote, j):
            return j + len(quote)
        if ch == "\n" and len(quote) == 1 and quote != "`":
            return j  # unterminated single-line string
        j += 1
    return n


def tokenize(text, lang, pattern=False):
    toks = []
    n = len(text)
    i = 0
    ops = _OPS[lang]
    prev_significant = None
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        # metavariables / literal dollar in patterns
        if pattern and ch == "$":
            if text.startswith("$$", i):
                toks.append(Tok("id", "$", i, i + 2))
                i += 2
                prev_significant = toks[-1]
                continue
            m = _MV_RE.match(text, i)
            if m:
                toks.append(Tok("mv", m.group(0), i, m.end(),
                                name="$" + m.group(1), optional=bool(m.group(2))))
                i = m.end()
                prev_significant = toks[-1]
                continue
        # comments
        if lang == "python" and ch == "#":
            j = text.find("\n", i)
            i = n if j == -1 else j
            continue
        if lang in _SLASH_COMMENT_LANGS and text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j == -1 else j
            continue
        if lang == "rust" and text.startswith("/*", i):
            i = _scan_nested_comment(text, i, "/*", "*/")
            continue
        if lang in _SLASH_COMMENT_LANGS and text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j == -1 else j + 2
            continue
        if lang == "haskell":
            if text.startswith("{-", i):
                i = _scan_nested_comment(text, i, "{-", "-}")
                continue
            if ch == "-" and _HS_LINE_COMMENT.match(text, i) \
                    and (i == 0 or text[i - 1] not in _HS_SYMBOLS):
                j = text.find("\n", i)
                i = n if j == -1 else j
                continue
            # character literal vs. primed identifier handled below
        if lang == "rust" and ch == "'":
            # lifetime / label ('a) vs. char literal ('a', '\n')
            m = re.match(r"'([A-Za-z_][A-Za-z0-9_]*)(?!')", text[i:i + 256])
            if m and not text.startswith("'", i + m.end()):
                toks.append(Tok("id", m.group(0), i, i + m.end()))
                i += m.end()
                prev_significant = toks[-1]
                continue
        # identifiers (and prefixed strings)
        if _is_id_char(ch, lang) and not ch.isdigit():
            j = i
            while j < n and (_is_id_char(text[j], lang)
                             or (lang == "haskell" and text[j] == "'")):
                j += 1
            word = text[i:j]
            if lang == "rust":
                m = _RUST_STR_PREFIX.match(word)
                hashes = 0
                k = j
                if m and m.group(1) is not None:
                    while k < n and text[k] == "#":
                        k += 1
                    hashes = k - j
                if m and k < n and text[k] == '"':
                    if m.group(1) is not None:
                        end = _scan_raw(text, k, '"' + "#" * hashes)
                    else:
                        end = _scan_quoted(text, k, '"')
                    toks.append(Tok("str", text[i:end], i, end))
                    i = end
                    prev_significant = toks[-1]
                    continue
                if word == "b" and j < n and text[j] == "'":
                    end = _scan_quoted(text, j, "'")
                    toks.append(Tok("str", text[i:end], i, end))
                    i = end
                    prev_significant = toks[-1]
                    continue
            if j < n and text[j] in "'\"":
                if lang == "python" and _PY_STR_PREFIX.match(word):
                    end = _scan_python_string(text, j)
                    toks.append(Tok("str", text[i:end], i, end))
                    i = end
                    prev_significant = toks[-1]
                    continue
                if lang == "cpp" and _CPP_STR_PREFIX.match(word):
                    if word.endswith("R") and text[j] == '"':
                        end = _scan_cpp_raw(text, j)
                    else:
                        end = _scan_quoted(text, j, text[j])
                    toks.append(Tok("str", text[i:end], i, end))
                    i = end
                    prev_significant = toks[-1]
                    continue
            toks.append(Tok("id", word, i, j))
            i = j
            prev_significant = toks[-1]
            continue
        # numbers
        if ch.isdigit() or (ch == "." and i + 1 < n and text[i + 1].isdigit()):
            j = i + 1
            while j < n:
                c = text[j]
                if c == "." and text.startswith("..", j):
                    break
                if c.isalnum() or c in "._":
                    j += 1
                elif c in "+-" and text[j - 1] in "eEpP" and not text[i:j].lower().startswith("0x"):
                    j += 1
                elif c == "'" and lang == "cpp" and j + 1 < n and text[j + 1].isalnum():
                    j += 1
                else:
                    break
            toks.append(Tok("num", text[i:j], i, j))
            i = j
            prev_significant = toks[-1]
            continue
        # strings
        if ch in "'\"" or (ch == "`" and lang in ("javascript", "go")):
            if lang == "python":
                end = _scan_python_string(text, i)
            elif lang == "go" and ch == "`":
                end = _scan_raw(text, i, "`")
            elif lang == "java" and text.startswith('"""', i):
                end = _scan_quoted(text, i, '"""')
            else:
                end = _scan_quoted(text, i, ch)
            toks.append(Tok("str", text[i:end], i, end))
            i = end
            prev_significant = toks[-1]
            continue
        # JS regex literal
        if (lang == "javascript" and ch == "/" and not pattern
                and _regex_allowed(prev_significant)):
            end = _scan_js_regex(text, i)
            if end is not None:
                toks.append(Tok("str", text[i:end], i, end))
                i = end
                prev_significant = toks[-1]
                continue
        # operators / punctuation
        if lang == "haskell" and ch in _HS_SYMBOLS:
            j = i
            while j < n and text[j] in _HS_SYMBOLS:
                j += 1
            toks.append(Tok("op", text[i:j], i, j))
            i = j
            prev_significant = toks[-1]
            continue
        for op in ops:
            if text.startswith(op, i):
                toks.append(Tok("op", op, i, i + len(op)))
                i += len(op)
                break
        else:
            toks.append(Tok("op", ch, i, i + 1))
            i += 1
        prev_significant = toks[-1]
    return toks


def _scan_python_string(text, i):
    q = text[i]
    if text.startswith(q * 3, i):
        return _scan_quoted(text, i, q * 3)
    return _scan_quoted(text, i, q)


def _scan_cpp_raw(text, i):
    # text[i] == '"'
    paren = text.find("(", i + 1)
    if paren == -1:
        return _scan_quoted(text, i, '"')
    delim = text[i + 1:paren]
    closing = ")" + delim + '"'
    end = text.find(closing, paren + 1)
    return len(text) if end == -1 else end + len(closing)


def _regex_allowed(prev):
    if prev is None:
        return True
    if prev.type in ("num", "str"):
        return False
    if prev.type == "id":
        return prev.text in ("return", "typeof", "case", "do", "else", "in",
                             "of", "new", "delete", "void", "throw", "yield",
                             "await", "instanceof")
    return prev.text not in (")", "]", "}", "++", "--")


def _scan_js_regex(text, i):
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
        if c == "[":
            in_class = True
        elif c == "]":
            in_class = False
        elif c == "/" and not in_class:
            j += 1
            while j < n and (text[j].isalnum() or text[j] == "_"):
                j += 1
            return j
        j += 1
    return None


def build_tree(toks):
    """Group tokens into a bracket tree; unbalanced brackets become plain leaves."""
    stack = [(None, [])]
    for t in toks:
        if t.type == "op" and t.text in _OPEN:
            stack.append((t, []))
        elif t.type == "op" and t.text in _CLOSE:
            # find matching open in stack
            k = len(stack) - 1
            while k > 0 and stack[k][0].text != _CLOSE[t.text]:
                k -= 1
            if k == 0:
                stack[-1][1].append(t)
                continue
            while len(stack) - 1 > k:
                _flatten_top(stack)
            open_tok, children = stack.pop()
            stack[-1][1].append(Group(open_tok, children, t))
        else:
            stack[-1][1].append(t)
    while len(stack) > 1:
        _flatten_top(stack)
    return stack[0][1]


def _flatten_top(stack):
    open_tok, children = stack.pop()
    stack[-1][1].append(open_tok)
    stack[-1][1].extend(children)


# --------------------------------------------------------------------------
# Pattern compilation
# --------------------------------------------------------------------------

class PatternError(Exception):
    pass


def _iter_mvs(items):
    for it in items:
        if isinstance(it, Group):
            yield from _iter_mvs(it.children)
        elif it.type == "mv":
            yield it


def _drop_optionals(items, drop):
    """Return a copy of `items` with optional metavariables in `drop` removed
    (along with an adjacent comma separator)."""
    out = []
    for it in items:
        if isinstance(it, Group):
            out.append(Group(it.open, _drop_optionals(it.children, drop), it.close))
        else:
            out.append(it)
    result = []
    i = 0
    while i < len(out):
        it = out[i]
        if not isinstance(it, Group) and it.type == "mv" and id(it) in drop:
            if result and _is_comma(result[-1]):
                result.pop()
            elif i + 1 < len(out) and _is_comma(out[i + 1]):
                i += 1
            i += 1
            continue
        result.append(it)
        i += 1
    return result


def _is_comma(it):
    return not isinstance(it, Group) and it.type == "op" and it.text == ","


def compile_pattern(pattern, lang):
    tree = build_tree(tokenize(pattern, lang, pattern=True))
    if not tree:
        raise PatternError("empty pattern")
    optionals = [mv for mv in _iter_mvs(tree) if mv.optional]
    variants = []
    # Variants ordered: all optionals present first, then progressively fewer.
    for r in range(len(optionals) + 1):
        for combo in itertools.combinations(optionals, r):
            drop = {id(mv) for mv in combo}
            v = _drop_optionals(tree, drop) if drop else tree
            if v:
                variants.append(v)
    return variants


# --------------------------------------------------------------------------
# Matching
# --------------------------------------------------------------------------

class Matcher:
    def __init__(self, lang):
        self.lang = lang
        self.keywords = _KEYWORDS[lang]
        self.prefix_ops = _PREFIX_OPS[lang]

    def _is_primary(self, it):
        if isinstance(it, Group):
            return True
        if it.type in ("num", "str"):
            return True
        if it.type == "id":
            return it.text not in self.keywords
        return False

    def _is_prefix(self, it):
        return not isinstance(it, Group) and it.type in ("op", "id") \
            and it.text in self.prefix_ops

    def operand_ends(self, src, si, ident_only):
        """Possible exclusive end indices (longest first) for an operand
        starting at src[si]."""
        n = len(src)
        if si >= n:
            return []
        first = src[si]
        if ident_only:
            if not isinstance(first, Group) and first.type == "id":
                return [si + 1]
            return []
        i = si
        prefix_ok = si == 0 or (not isinstance(src[si - 1], Group)
                                and src[si - 1].type == "op"
                                and src[si - 1].text not in (")", "]", "}"))
        if prefix_ok:
            while i < n and self._is_prefix(src[i]) and i + 1 < n:
                i += 1
        if i >= n or not self._is_primary(src[i]):
            return []
        ends = [i + 1]
        i += 1
        while i < n:
            it = src[i]
            if isinstance(it, Group) and it.open.text in "([":
                i += 1
                ends.append(i)
            elif (not isinstance(it, Group) and it.type == "op"
                  and it.text in _MEMBER_OPS and i + 1 < n
                  and not isinstance(src[i + 1], Group)
                  and src[i + 1].type == "id"):
                i += 2
                ends.append(i)
            else:
                break
        ends.reverse()
        return ends

    def match_seq(self, pat, pi, src, si, binds, full):
        """Generate (end_index, bindings) for matching pat[pi:] at src[si:]."""
        if pi == len(pat):
            if not full or si == len(src):
                yield si, binds
            return
        p = pat[pi]
        if isinstance(p, Group):
            if si < len(src) and isinstance(src[si], Group) \
                    and src[si].open.text == p.open.text:
                for _, b in self.match_seq(p.children, 0, src[si].children, 0,
                                           binds, True):
                    yield from self.match_seq(pat, pi + 1, src, si + 1, b, full)
            return
        if p.type == "mv":
            prev = pat[pi - 1] if pi > 0 else None
            ident_only = (prev is not None and not isinstance(prev, Group)
                          and prev.type == "op" and prev.text in _MEMBER_OPS)
            ends = self.operand_ends(src, si, ident_only)
            if self.lang in _GROUP_CAPTURE_LANGS and full and pi == 0 \
                    and len(pat) == 1 and si == 0 \
                    and len(src) > 1 and len(src) not in ends:
                # A metavariable alone inside brackets may capture the whole
                # bracket content (e.g. an argument list `"hi", 42`).
                ends = ends + [len(src)]
            for end in ends:
                seg = src[si:end]
                key = tuple(_flat_texts(seg))
                span = (seg[0].start, seg[-1].end)
                existing = binds.get(p.name)
                if existing is not None:
                    if existing[0] != key:
                        continue
                    nb = dict(binds)
                    nb[p.name] = (key, existing[1] + [span])
                else:
                    nb = dict(binds)
                    nb[p.name] = (key, [span])
                yield from self.match_seq(pat, pi + 1, src, end, nb, full)
            return
        if si < len(src) and not isinstance(src[si], Group) \
                and src[si].text == p.text:
            yield from self.match_seq(pat, pi + 1, src, si + 1, binds, full)


def _flat_texts(items):
    for it in items:
        if isinstance(it, Group):
            yield it.open.text
            yield from _flat_texts(it.children)
            yield it.close.text
        else:
            yield it.text


def _positions(items, out):
    """Collect (sequence, index) positions in document order."""
    for i, it in enumerate(items):
        out.append((items, i))
        if isinstance(it, Group):
            _positions(it.children, out)
    return out


class SourceIndex:
    """Tokenized form of a source file, shared by all pattern rules."""

    def __init__(self, text, lang):
        self.tree = build_tree(tokenize(text, lang))
        self.positions = _positions(self.tree, [])
        self.matcher = Matcher(lang)


def find_pattern(index, variants, nested=False):
    """Yield (start, end, captures) where captures maps name -> list of spans.

    By default matches do not overlap (a match nested inside an earlier one is
    not reported); with `nested=True` every match position is reported."""
    matcher = index.matcher
    last_end = -1
    for seq, i in index.positions:
        it = seq[i]
        if not nested and it.start < last_end:
            continue
        if i > 0:
            prev = seq[i - 1]
            if not isinstance(prev, Group) and prev.type == "op" \
                    and prev.text in _MEMBER_OPS:
                continue
        best = None
        for variant in variants:
            for end_idx, binds in matcher.match_seq(variant, 0, seq, i, {}, False):
                end = seq[end_idx - 1].end
                if best is None or end > best[0]:
                    best = (end, binds)
                break
        if best is None:
            continue
        end, binds = best
        if end <= it.start:
            continue
        last_end = end
        yield it.start, end, {name: spans for name, (_, spans) in binds.items()}
