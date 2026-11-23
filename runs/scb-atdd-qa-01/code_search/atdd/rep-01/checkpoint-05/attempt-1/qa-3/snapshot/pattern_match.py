"""Structure-aware pattern matching with metavariables.

Source code and patterns are tokenized with a lightweight, language-aware
lexer (comments are dropped, string literals are single tokens).  A pattern is
a sequence of literal tokens and metavariables; a metavariable matches a
single, balanced code element (an expression-like token run that contains no
top-level separators).
"""

import re

OPEN = {"(": ")", "[": "]", "{": "}"}
CLOSE = {")": "(", "]": "[", "}": "{"}

OPERATORS = sorted(
    [
        ">>>=", "...", "===", "!==", "**=", "//=", ">>=", "<<=", ">>>", "<=>", "->*",
        "??=", "||=", "&&=", "?.", "->", "::", "==", "!=", "<=", ">=", "&&", "||",
        "++", "--", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "**", "//",
        "<<", ">>", "=>", ":=", "??", ".*", "@=",
    ],
    key=len,
    reverse=True,
)
SINGLE_CHARS = set("+-*/%=<>!&|^~?:;,.()[]{}@#\\")

IDENT, NUMBER, STRING, OP, NEWLINE, META, LITERAL_DOLLAR, COMMENT = (
    "ident", "number", "string", "op", "newline", "meta", "dollar", "comment",
)

NUMBER_RE = re.compile(
    r"(?:0[xXbBoO][0-9A-Fa-f_']+|(?:\d[\d_']*(?:\.(?!\.)[\d_']*)?|\.\d[\d_']*)(?:[eE][+-]?\d+)?)\w*"
)
IDENT_RE = {
    "python": re.compile(r"[^\W\d]\w*"),
    "javascript": re.compile(r"(?:[^\W\d]|\$)(?:\w|\$)*"),
    "cpp": re.compile(r"(?:[^\W\d]|\$)(?:\w|\$)*"),
    "rust": re.compile(r"[^\W\d]\w*"),
    "java": re.compile(r"(?:[^\W\d]|\$)(?:\w|\$)*"),
    "go": re.compile(r"[^\W\d]\w*"),
    "haskell": re.compile(r"[^\W\d][\w']*"),
}
# Languages added in the multi-language extension (Rust, Java, Go, Haskell).
EXTRA_LANGUAGES = ("rust", "java", "go", "haskell")
HASKELL_SYMBOLS = set("!#$%&*+./<=>?@\\^|-~:")
# Reserved Haskell operators that delimit expressions.
HASKELL_STOP_OPS = {"=", "|", "<-", "->", "::", "=>", "\\", "@", "~"}
RUST_RAW_STRING_RE = re.compile(r"b?r(#*)\"")
META_RE = re.compile(r"\$([A-Z_][A-Z0-9_]*)(\?)?")
PY_STRING_PREFIX_RE = re.compile(r"(?:[rRbBuUfF]{1,2})?(?:'''|\"\"\"|'|\")")
CPP_STRING_PREFIX_RE = re.compile(r"(?:u8|u|U|L)?R\"([^()\\\s]{0,16})\(|(?:u8|u|U|L)?['\"]")

STATEMENT_KEYWORDS = {
    "python": {
        "def", "class", "return", "import", "from", "as", "with", "for", "while", "pass",
        "break", "continue", "raise", "try", "except", "finally", "global", "nonlocal",
        "del", "assert", "elif", "yield",
    },
    "javascript": {
        "return", "if", "else", "for", "while", "do", "switch", "case", "break", "continue",
        "throw", "try", "catch", "finally", "var", "let", "const", "class", "import",
        "export", "default", "with", "debugger",
    },
    "cpp": {
        "return", "if", "else", "for", "while", "do", "switch", "case", "break", "continue",
        "throw", "try", "catch", "goto", "typedef", "using", "namespace", "class", "struct",
        "union", "enum", "template", "public", "private", "protected", "default",
    },
    "rust": {
        "return", "let", "if", "else", "for", "while", "loop", "match", "break", "continue",
        "fn", "struct", "enum", "impl", "trait", "mod", "use", "pub", "type", "const",
        "static", "where", "extern", "crate", "unsafe", "macro_rules",
    },
    "java": {
        "return", "if", "else", "for", "while", "do", "switch", "case", "break", "continue",
        "throw", "try", "catch", "finally", "class", "interface", "enum", "import", "package",
        "public", "private", "protected", "static", "final", "abstract", "default",
        "synchronized", "extends", "implements", "throws", "record", "assert",
    },
    "go": {
        "return", "if", "else", "for", "switch", "case", "break", "continue", "go", "defer",
        "goto", "var", "const", "type", "package", "import", "select", "fallthrough",
        "default",
    },
    "haskell": {
        "module", "where", "import", "data", "type", "newtype", "class", "instance",
        "deriving", "let", "in", "of", "do", "case", "if", "then", "else", "infixl",
        "infixr", "infix", "qualified", "hiding", "foreign",
    },
}
# Keywords acting as operators (prefix or infix) inside expressions.
OPERATOR_KEYWORDS = {
    "python": {"not", "and", "or", "in", "is", "if", "else", "lambda", "await"},
    "javascript": {"typeof", "instanceof", "in", "new", "delete", "void", "await", "async", "function", "of", "yield"},
    "cpp": {"new", "delete", "sizeof", "co_await"},
    "rust": {"as", "move", "mut", "ref", "dyn", "await"},
    "java": {"new", "instanceof"},
    "go": {"func", "range", "chan", "map", "struct", "interface"},
    "haskell": set(),
}
PREFIX_KEYWORDS = {
    "python": {"not", "lambda", "await"},
    "javascript": {"typeof", "new", "delete", "void", "await", "async", "function", "yield"},
    "cpp": {"new", "delete", "sizeof", "co_await"},
    "rust": {"move", "mut", "ref", "dyn"},
    "java": {"new"},
    "go": {"func", "range", "chan", "map", "struct", "interface"},
    "haskell": set(),
}
UNARY_OPS = {"-", "+", "!", "~", "*", "**", "&", "++", "--", "...", "::", "@"}
POSTFIX_OPS = {"++", "--"}
MEMBER_OPS = {".", "?.", "->"}
ASSIGN_OPS = {
    "=", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "**=", "//=", ">>=", "<<=",
    ">>>=", "??=", "||=", "&&=", ":=", "@=",
}
SEPARATORS = {",", ";"}


class PatternError(Exception):
    pass


class Token:
    __slots__ = ("kind", "text", "start", "end", "name", "optional", "whole")

    def __init__(self, kind, text, start, end, name=None, optional=False):
        self.kind = kind
        self.text = text
        self.start = start
        self.end = end
        self.name = name
        self.optional = optional
        # Metavariable filling a whole bracket pair (e.g. `f($ARGS)`).
        self.whole = False

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"Token({self.kind}, {self.text!r})"


# ---------------------------------------------------------------------------
# Lexer
# ---------------------------------------------------------------------------


def _skip_string(text, i, quote, multiline):
    n = len(text)
    q = len(quote)
    while i < n:
        if text.startswith(quote, i):
            return i + q
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == "\n" and not multiline:
            return i
        i += 1
    return n


def _skip_template(text, i):
    """Skip a JS template literal starting after the opening backtick."""
    n = len(text)
    depth = 0
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if depth == 0 and c == "`":
            return i + 1
        if c == "$" and text.startswith("${", i):
            depth += 1
            i += 2
            continue
        if depth and c == "}":
            depth -= 1
        elif depth and c in "'\"":
            i = _skip_string(text, i + 1, c, False)
            continue
        elif depth and c == "`":
            i = _skip_template(text, i + 1)
            continue
        i += 1
    return n


def _skip_nested_comment(text, i, opener, closer):
    """End of a (possibly nested) block comment starting at text[i]."""
    n = len(text)
    depth = 0
    while i < n:
        if text.startswith(opener, i):
            depth += 1
            i += len(opener)
            continue
        if text.startswith(closer, i):
            depth -= 1
            i += len(closer)
            if depth == 0:
                return i
            continue
        i += 1
    return n


def _char_literal_end(text, i):
    """End of a character literal starting at text[i] == "'", or None."""
    n = len(text)
    if i + 1 < n and text[i + 1] == "\\":
        j = i + 2
        while j < n and text[j] not in "'\n":
            j += 1
        return j + 1 if j < n and text[j] == "'" else None
    if i + 2 < n and text[i + 1] != "\n" and text[i + 2] == "'":
        return i + 3
    return None


def _extra_literal(text, i, language):
    """Lex a string/char literal (or Rust lifetime) at i: (kind, end) or None."""
    c = text[i]
    n = len(text)
    if language == "rust":
        m = RUST_RAW_STRING_RE.match(text, i)
        if m:
            close = '"' + m.group(1)
            j = text.find(close, m.end())
            return STRING, (n if j == -1 else j + len(close))
        if c == "b" and i + 1 < n and text[i + 1] in "'\"":
            if text[i + 1] == '"':
                return STRING, _skip_string(text, i + 2, '"', True)
            end = _char_literal_end(text, i + 1)
            if end is not None:
                return STRING, end
            return None
        if c == '"':
            return STRING, _skip_string(text, i + 1, '"', True)
        if c == "'":
            end = _char_literal_end(text, i)
            if end is not None:
                return STRING, end
            m = IDENT_RE["rust"].match(text, i + 1)
            if m:  # lifetime / label
                return IDENT, m.end()
        return None
    if language == "java":
        if text.startswith('"""', i):
            return STRING, _skip_string(text, i + 3, '"""', True)
        if c == '"':
            return STRING, _skip_string(text, i + 1, '"', False)
        if c == "'":
            end = _char_literal_end(text, i)
            return (STRING, end) if end is not None else None
        return None
    if language == "go":
        if c == '"':
            return STRING, _skip_string(text, i + 1, '"', False)
        if c == "`":
            j = text.find("`", i + 1)
            return STRING, (n if j == -1 else j + 1)
        if c == "'":
            end = _char_literal_end(text, i)
            return (STRING, end) if end is not None else None
        return None
    # haskell
    if c == '"':
        return STRING, _skip_string(text, i + 1, '"', False)
    if c == "'":
        end = _char_literal_end(text, i)
        return (STRING, end) if end is not None else None
    return None


def _regex_allowed(prev):
    if prev is None:
        return True
    if prev.kind in (NUMBER, STRING):
        return False
    if prev.kind == IDENT:
        return prev.text in ("return", "typeof", "case", "do", "else", "in", "of",
                             "new", "delete", "void", "throw", "yield", "await",
                             "instanceof")
    if prev.kind in (META, LITERAL_DOLLAR):
        return False
    return prev.text not in (")", "]", "}")


def _skip_js_regex(text, i):
    """Return end of a regex literal starting at text[i] == '/', or None."""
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


def tokenize(text, language, pattern=False, keep_comments=False):
    tokens = []
    n = len(text)
    i = 0
    depth = 0
    ident_re = IDENT_RE[language]
    while i < n:
        c = text[i]
        if c == "\n":
            if language == "python" and depth == 0 and tokens and tokens[-1].kind != NEWLINE:
                tokens.append(Token(NEWLINE, "\n", i, i + 1))
            i += 1
            continue
        if c.isspace():
            i += 1
            continue
        if language == "python":
            if c == "#":
                j = text.find("\n", i)
                j = n if j == -1 else j
                if keep_comments:
                    tokens.append(Token(COMMENT, text[i:j].rstrip("\r"), i, i + len(text[i:j].rstrip("\r"))))
                i = j
                continue
            if c == "\\" and text.startswith("\n", i + 1):
                i += 2
                continue
        elif language == "haskell":
            if text.startswith("--", i):
                j = i
                while j < n and text[j] == "-":
                    j += 1
                if j >= n or text[j] not in HASKELL_SYMBOLS:
                    k = text.find("\n", i)
                    k = n if k == -1 else k
                    if keep_comments:
                        body = text[i:k].rstrip("\r")
                        tokens.append(Token(COMMENT, body, i, i + len(body)))
                    i = k
                    continue
            if text.startswith("{-", i):
                j = _skip_nested_comment(text, i, "{-", "-}")
                if keep_comments:
                    tokens.append(Token(COMMENT, text[i:j], i, j))
                i = j
                continue
        else:
            if text.startswith("//", i):
                j = text.find("\n", i)
                j = n if j == -1 else j
                if keep_comments:
                    body = text[i:j].rstrip("\r")
                    tokens.append(Token(COMMENT, body, i, i + len(body)))
                i = j
                continue
            if text.startswith("/*", i):
                if language == "rust":
                    j = _skip_nested_comment(text, i, "/*", "*/")
                else:
                    j = text.find("*/", i + 2)
                    j = n if j == -1 else j + 2
                if keep_comments:
                    tokens.append(Token(COMMENT, text[i:j], i, j))
                i = j
                continue
        if pattern and c == "$":
            if text.startswith("$$", i):
                m = ident_re.match(text, i + 2)
                end = m.end() if m and language != "python" else i + 2
                lit = "$" + text[i + 2:end]
                tokens.append(Token(IDENT, lit, i, end))
                i = end
                continue
            m = META_RE.match(text, i)
            if m:
                tokens.append(Token(META, m.group(0), i, m.end(), name="$" + m.group(1),
                                    optional=bool(m.group(2))))
                i = m.end()
                continue
        # string literals
        if language == "python":
            m = PY_STRING_PREFIX_RE.match(text, i)
            if m and (m.start() == i):
                quote = m.group(0).lstrip("rRbBuUfF")
                end = _skip_string(text, m.end(), quote, len(quote) == 3)
                tokens.append(Token(STRING, text[i:end], i, end))
                i = end
                continue
        elif language == "javascript":
            if c in "'\"":
                end = _skip_string(text, i + 1, c, False)
                tokens.append(Token(STRING, text[i:end], i, end))
                i = end
                continue
            if c == "`":
                end = _skip_template(text, i + 1)
                tokens.append(Token(STRING, text[i:end], i, end))
                i = end
                continue
            if c == "/" and _regex_allowed(tokens[-1] if tokens else None):
                end = _skip_js_regex(text, i)
                if end is not None:
                    tokens.append(Token(STRING, text[i:end], i, end))
                    i = end
                    continue
        elif language in EXTRA_LANGUAGES:
            res = _extra_literal(text, i, language)
            if res is not None:
                kind, end = res
                tokens.append(Token(kind, text[i:end], i, end))
                i = end
                continue
        else:
            m = CPP_STRING_PREFIX_RE.match(text, i)
            if m:
                if m.group(1) is not None:
                    close = ")" + m.group(1) + '"'
                    j = text.find(close, m.end())
                    end = n if j == -1 else j + len(close)
                else:
                    quote = text[m.end() - 1]
                    end = _skip_string(text, m.end(), quote, False)
                tokens.append(Token(STRING, text[i:end], i, end))
                i = end
                continue
        m = NUMBER_RE.match(text, i) if (c.isdigit() or (c == "." and i + 1 < n and text[i + 1].isdigit())) else None
        if m:
            tokens.append(Token(NUMBER, m.group(0), i, m.end()))
            i = m.end()
            continue
        m = ident_re.match(text, i)
        if m:
            tokens.append(Token(IDENT, m.group(0), i, m.end()))
            i = m.end()
            continue
        if language == "haskell" and c in HASKELL_SYMBOLS:
            j = i
            while j < n and text[j] in HASKELL_SYMBOLS:
                j += 1
            tokens.append(Token(OP, text[i:j], i, j))
            i = j
            continue
        for op in OPERATORS:
            if text.startswith(op, i):
                if op == "//" and language != "python":
                    continue
                tokens.append(Token(OP, op, i, i + len(op)))
                i += len(op)
                break
        else:
            if c in OPEN:
                depth += 1
            elif c in CLOSE:
                depth = max(0, depth - 1)
            tokens.append(Token(OP, c, i, i + 1))
            i += 1
    while tokens and tokens[-1].kind == NEWLINE:
        tokens.pop()
    return tokens


# ---------------------------------------------------------------------------
# Pattern compilation
# ---------------------------------------------------------------------------


class CompiledPattern:
    def __init__(self, variants):
        self.variants = variants  # list of token lists


def compile_pattern(pattern, language):
    tokens = tokenize(pattern, language, pattern=True)
    while tokens and tokens[0].kind == NEWLINE:
        tokens.pop(0)
    if not tokens:
        raise PatternError("pattern is empty")
    stack = []
    for t in tokens:
        if t.kind == OP and t.text in OPEN:
            stack.append(t.text)
        elif t.kind == OP and t.text in CLOSE:
            if not stack or stack.pop() != CLOSE[t.text]:
                raise PatternError("unbalanced brackets in pattern")
    if stack:
        raise PatternError("unbalanced brackets in pattern")

    if language in EXTRA_LANGUAGES:
        for k in range(1, len(tokens) - 1):
            t = tokens[k]
            if (t.kind == META and tokens[k - 1].kind == OP and tokens[k - 1].text in OPEN
                    and tokens[k + 1].kind == OP
                    and tokens[k + 1].text == OPEN[tokens[k - 1].text]):
                t.whole = True

    variants = [tokens]
    # Each optional occurrence may be absent independently of the others.
    optional_tokens = [t for t in tokens if t.kind == META and t.optional]
    for target in optional_tokens:
        new_variants = []
        for v in variants:
            new_variants.append(v)
            if any(t is target for t in v):
                new_variants.append(_remove_optional(v, target))
        variants = new_variants
    # Deduplicate while keeping order.
    seen = set()
    unique = []
    for v in variants:
        key = tuple((t.kind, t.text) for t in v)
        if key not in seen and v:
            seen.add(key)
            unique.append(v)
    return CompiledPattern(unique)


def _remove_optional(tokens, target):
    out = list(tokens)
    i = 0
    while i < len(out):
        t = out[i]
        if t is target:
            nxt = out[i + 1] if i + 1 < len(out) else None
            if (i >= 3 and out[i - 1].kind == OP and out[i - 1].text == "="
                    and out[i - 2].kind == IDENT
                    and out[i - 3].kind == OP and out[i - 3].text in (",", "(")):
                # Keyword argument `name=$X?`: drop the whole argument.
                if out[i - 3].text == ",":
                    del out[i - 3:i + 1]
                    i -= 3
                elif nxt is not None and nxt.kind == OP and nxt.text == ",":
                    del out[i - 2:i + 2]
                    i -= 2
                else:
                    del out[i - 2:i + 1]
                    i -= 2
                continue
            if (i >= 3 and nxt is not None and nxt.kind == OP and nxt.text == ")"
                    and out[i - 1].kind == OP and out[i - 1].text == "("
                    and out[i - 2].kind in (IDENT, META)
                    and out[i - 3].kind == IDENT and out[i - 3].text == "class"):
                # Optional base list: `class $N($B?):` -> `class $N:`.
                del out[i - 1:i + 2]
                i -= 1
                continue
            if (i >= 2 and nxt is not None and nxt.kind == OP and nxt.text == ")"
                    and out[i - 1].kind == OP and out[i - 1].text == "("
                    and out[i - 2].kind == IDENT and out[i - 2].text == "catch"):
                # Optional catch binding: `catch ($E?)` -> `catch`.
                del out[i - 1:i + 2]
                i -= 1
                continue
            if i > 0 and out[i - 1].kind == IDENT and out[i - 1].text in ("as", "extends"):
                # Alias / base clause: `as $N?`, `extends $B?`.
                del out[i - 1:i + 1]
                i -= 1
                continue
            if i > 0 and out[i - 1].kind == OP and out[i - 1].text == "->":
                # Return type annotation `-> $R?`.
                del out[i - 1:i + 1]
                i -= 1
                continue
            if (i > 0 and out[i - 1].kind == OP and out[i - 1].text == ":"
                    and nxt is not None and nxt.kind == OP and nxt.text == "="):
                # Variable annotation `name: $T? = value`.
                del out[i - 1:i + 1]
                i -= 1
                continue
            if i > 0 and out[i - 1].kind == OP and (out[i - 1].text == ","
                                                   or out[i - 1].text in ASSIGN_OPS):
                del out[i - 1:i + 1]
                i -= 1
            elif i + 1 < len(out) and out[i + 1].kind == OP and out[i + 1].text == ",":
                del out[i:i + 2]
            else:
                del out[i]
            continue
        i += 1
    return out


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------


class SourceIndex:
    def __init__(self, text, language):
        self.text = text
        self.language = language
        self.tokens = tokenize(text, language)
        self.texts = [t.text for t in self.tokens]
        self.partner = self._pair_brackets()
        self.stmt_kw = STATEMENT_KEYWORDS[language]
        self.op_kw = OPERATOR_KEYWORDS[language]
        self.prefix_kw = PREFIX_KEYWORDS[language]

    def _pair_brackets(self):
        partner = [-1] * len(self.tokens)
        self.enclosing = [-1] * len(self.tokens)
        stack = []
        for i, t in enumerate(self.tokens):
            self.enclosing[i] = stack[-1] if stack else -1
            if t.kind != OP:
                continue
            if t.text in OPEN:
                stack.append(i)
            elif t.text in CLOSE:
                # pop until a matching opener (tolerate malformed code)
                for k in range(len(stack) - 1, -1, -1):
                    if self.tokens[stack[k]].text == CLOSE[t.text]:
                        j = stack[k]
                        del stack[k:]
                        partner[i] = j
                        partner[j] = i
                        break
        return partner

    def _role(self, tok):
        """Classify a token: 'operand', 'operator', 'prefix', 'stop'."""
        k = tok.kind
        if k in (NUMBER, STRING):
            return "operand"
        if k == NEWLINE:
            return "stop"
        if k == OP and self.language == "haskell" and tok.text in HASKELL_STOP_OPS:
            return "stop"
        if k == IDENT:
            if tok.text in self.stmt_kw:
                return "stop"
            if tok.text in self.prefix_kw:
                return "prefix"
            if tok.text in self.op_kw:
                return "operator"
            return "operand"
        return "op"

    def _is_parameter_list(self, enc):
        """True when the `(` at index `enc` opens a function definition's parameter list."""
        toks = self.tokens
        close = self.partner[enc]
        if close == -1:
            return False
        prev1 = toks[enc - 1] if enc >= 1 else None
        prev2 = toks[enc - 2] if enc >= 2 else None
        nxt = toks[close + 1] if close + 1 < len(toks) else None
        lang = self.language
        if lang == "python":
            return prev2 is not None and prev2.text == "def" and prev1.kind == IDENT
        if lang == "javascript":
            if prev1 is not None and prev1.text in ("function", "*"):
                return True
            if prev2 is not None and prev2.text in ("function", "*") and prev1.kind == IDENT:
                return True
            return nxt is not None and nxt.text == "=>"
        # C++: `<type> name(...)` followed by a body, `;` or a qualifier.
        if prev1 is None or prev1.kind != IDENT or prev1.text in self.stmt_kw:
            return False
        if prev2 is None or prev2.text in self.stmt_kw or prev2.text in ("new", "delete"):
            return False
        if not (prev2.kind == IDENT or prev2.text in ("*", "&", "&&", ">", "::", "~")):
            return False
        return nxt is not None and nxt.text in ("{", ";", "const", "override", "noexcept", "final", ":")

    def _parameter_end(self, si):
        """Exclusive end of the parameter starting at `si`, or None if not a parameter."""
        toks = self.tokens
        enc = self.enclosing[si]
        if enc < 0 or toks[enc].text != "(":
            return None
        if toks[si - 1].text not in ("(", ","):
            return None
        if not self._is_parameter_list(enc):
            return None
        i = si
        close = self.partner[enc]
        while i < close:
            t = toks[i]
            if t.kind == OP and t.text in OPEN:
                j = self.partner[i]
                if j == -1:
                    return None
                i = j + 1
                continue
            if t.kind == NEWLINE:
                i += 1
                continue
            if t.kind == OP and t.text == ",":
                break
            i += 1
        # Trim trailing newline tokens.
        while i > si and toks[i - 1].kind == NEWLINE:
            i -= 1
        return i if i > si else None

    def _for_init_end(self, si):
        """Exclusive end of a C-style `for` initializer starting at `si`, or None."""
        if self.language == "python" or si == 0:
            return None
        toks = self.tokens
        enc = self.enclosing[si]
        if enc < 1 or toks[enc].text != "(" or toks[enc - 1].text != "for" or si != enc + 1:
            return None
        close = self.partner[enc]
        if close == -1:
            return None
        i = si
        while i < close:
            t = toks[i]
            if t.kind == OP and t.text in OPEN:
                j = self.partner[i]
                if j == -1:
                    return None
                i = j + 1
                continue
            if t.kind == OP and t.text == ";":
                return i if i > si else None
            i += 1
        return None

    def element_ends(self, si):
        """Yield exclusive end indices e such that tokens[si:e] form a single element."""
        toks = self.tokens
        n = len(toks)
        if si >= n:
            return
        first = toks[si]
        role = self._role(first)
        if role == "stop":
            return
        init_end = self._for_init_end(si)
        if init_end is not None:
            # A whole `for` initializer (`i = 0`, `int i = 0`).
            yield init_end
        param_end = self._parameter_end(si)
        if param_end is not None:
            # A whole parameter (with its annotation, type or default value).
            yield param_end
        if (self.language == "python" and role == "operand" and first.kind == IDENT
                and si + 2 < n and toks[si + 1].kind == OP and toks[si + 1].text == "="
                and si > 0 and toks[si - 1].kind == OP and toks[si - 1].text in ("(", ",")):
            # Keyword argument `name=value` inside a call's parentheses.
            enc = self.enclosing[si]
            if enc >= 0 and toks[enc].text == "(":
                yield from self.element_ends(si + 2)
                # The bare name alone (e.g. `$K=$V` in a pattern).
                yield si + 1
                return
        if role == "operator":
            if not (self.language == "python" and first.text == "not"):
                return
        if role == "op":
            if first.text in CLOSE or first.text in SEPARATORS:
                return
            if first.text not in OPEN and first.text not in UNARY_OPS:
                return
        i = si
        prev_operand = False  # last depth-0 element was operand-like
        allow_colon = False
        while i < n:
            t = toks[i]
            r = self._role(t)
            if r == "stop":
                return
            if t.kind == OP and t.text in OPEN:
                j = self.partner[i]
                if j == -1:
                    return
                i = j + 1
                prev_operand = True
                yield i
                continue
            if t.kind == OP:
                txt = t.text
                if txt in CLOSE or txt in SEPARATORS or txt in ASSIGN_OPS:
                    return
                if txt == ":" and not allow_colon:
                    return
                if txt in ("?",):
                    allow_colon = True
                i += 1
                if txt in POSTFIX_OPS and prev_operand:
                    yield i
                    continue
                prev_operand = False
                continue
            if r in ("operator", "prefix"):
                if r == "prefix" and prev_operand and not (
                        self.language == "python" and t.text == "not"
                        and i + 1 < n and toks[i + 1].text == "in"):
                    # e.g. `f() {}` followed by `function g` – a new element.
                    return
                if t.text == "lambda":
                    allow_colon = True
                prev_operand = False
                i += 1
                continue
            # operand
            if prev_operand and not (t.kind == STRING and toks[i - 1].kind == STRING):
                return
            prev_operand = True
            i += 1
            yield i


def _seq_equal(texts, a0, a1, b0):
    length = a1 - a0
    if b0 + length > len(texts):
        return False
    return texts[a0:a1] == texts[b0:b0 + length]


def _match(src, pat, pi, si, bindings):
    """Return (end_index, bindings) of the first match or None."""
    if pi == len(pat):
        return si, bindings
    ptok = pat[pi]
    texts = src.texts
    if ptok.kind != META:
        if si < len(texts) and texts[si] == ptok.text and (
            ptok.kind != NEWLINE or src.tokens[si].kind == NEWLINE
        ):
            return _match(src, pat, pi + 1, si + 1, bindings)
        if (ptok.kind == OP and ptok.text in CLOSE and si < len(texts)
                and src.tokens[si].kind == OP and texts[si] == ","):
            # Trailing comma before a closing bracket: `foo(a, b,)`.
            j = si + 1
            while j < len(texts) and src.tokens[j].kind == NEWLINE:
                j += 1
            if j < len(texts) and texts[j] == ptok.text and src.tokens[j].kind == OP:
                return _match(src, pat, pi + 1, j + 1, bindings)
        return None
    bound = bindings.get(ptok.name)
    if bound is not None:
        b0, b1 = bound[0]
        if _seq_equal(texts, b0, b1, si):
            e = si + (b1 - b0)
            new = dict(bindings)
            new[ptok.name] = bound + [(si, e)]
            return _match(src, pat, pi + 1, e, new)
        return None
    # Prefer the largest complete element; backtrack to smaller ones.
    ends = sorted(set(src.element_ends(si)), reverse=True)
    if ptok.whole and src.language in EXTRA_LANGUAGES and si > 0:
        # A metavariable filling a whole bracket pair may capture its entire
        # (possibly comma-separated) contents, e.g. `log.Println($ARGS)`.
        close = src.partner[si - 1]
        if close > si and src.tokens[si - 1].kind == OP and src.tokens[si - 1].text in OPEN:
            ends = [close] + [e for e in ends if e != close]
    for e in ends:
        new = dict(bindings)
        new[ptok.name] = [(si, e)]
        res = _match(src, pat, pi + 1, e, new)
        if res is not None:
            return res
    return None


def find_matches(src, compiled):
    """Return list of (start_tok, end_tok_exclusive, bindings) – outermost only."""
    toks = src.tokens
    n = len(toks)
    found = []
    for si in range(n):
        if si > 0 and toks[si - 1].kind == OP and toks[si - 1].text in MEMBER_OPS:
            continue
        for variant in compiled.variants:
            first = variant[0]
            if first.kind != META and toks[si].text != first.text:
                continue
            res = _match(src, variant, 0, si, {})
            if res is not None and res[0] > si:
                found.append((si, res[0], res[1]))
                break
    # Drop matches nested inside an earlier (enclosing) match.
    found.sort(key=lambda m: (toks[m[0]].start, -toks[m[1] - 1].end))
    kept = []
    max_end = -1
    for m in found:
        start = toks[m[0]].start
        end = toks[m[1] - 1].end
        if kept and end <= max_end and start >= toks[kept[-1][0]].start:
            continue
        kept.append(m)
        max_end = max(max_end, end)
    results = []
    for si, ei, bindings in kept:
        caps = {}
        for name in sorted(bindings):
            spans = bindings[name]
            ranges = [(toks[a].start, toks[b - 1].end) for a, b in spans]
            caps[name] = ranges
        results.append((toks[si].start, toks[ei - 1].end, caps))
    return results
