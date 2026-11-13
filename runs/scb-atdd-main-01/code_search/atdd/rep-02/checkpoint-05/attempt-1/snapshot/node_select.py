"""Selector rules: find generic AST node kinds in Python, JavaScript and C++ sources.

Python sources are analysed with the standard ``ast`` module (falling back to a
token-based approach on syntax errors); JavaScript and C++ sources use a
lightweight recursive statement parser built on top of ``structural.tokenize``.
Every node is reported as a half-open character range ``(start, end)``.
"""

import ast
import bisect
import keyword
import warnings

import structural

NODE_TYPES = frozenset(
    """
    program module namespace import export declaration definition variable_declaration
    constant_declaration type_declaration function_declaration method_declaration
    class_declaration interface_declaration struct_declaration enum_declaration
    field_declaration type generic_type parameter argument block statement
    return_statement throw_statement break_statement continue_statement if_statement
    else_clause switch_statement case_clause for_statement while_statement
    do_while_statement try_statement catch_clause finally_clause expression
    assignment_expression call_expression member_expression subscript_expression
    binary_expression unary_expression conditional_expression literal string_literal
    numeric_literal boolean_literal null_literal array_literal object_literal
    annotation decorator attribute access_modifier operator identifier comment
    """.split()
)

PUNCT = {",", ";", ":", ".", "?.", "::", "->", "=>", "...", "@"}

KEYWORDS = {
    "python": set(keyword.kwlist),
    "javascript": set(
        """break case catch class const continue debugger default delete do else export
        extends finally for function if import in instanceof new return super switch this
        throw try typeof var void while with yield let await true false null""".split()
    ),
    "cpp": set(
        """alignas alignof and and_eq asm auto bitand bitor bool break case catch char
        char8_t char16_t char32_t class compl concept const consteval constexpr constinit
        const_cast continue co_await co_return co_yield decltype default delete do double
        dynamic_cast else enum explicit export extern false float for friend goto if
        inline int long mutable namespace new noexcept not not_eq nullptr operator or
        or_eq private protected public register reinterpret_cast requires return short
        signed sizeof static static_assert static_cast struct switch template this
        thread_local throw true try typedef typeid typename union unsigned using virtual
        void volatile wchar_t while xor xor_eq""".split()
    ),
    "rust": set(
        """as async await break const continue crate dyn else enum extern false fn for if
        impl in let loop match mod move mut pub ref return self Self static struct super
        trait true type unsafe use where while""".split()
    ),
    "java": set(
        """abstract assert boolean break byte case catch char class const continue default
        do double else enum extends final finally float for goto if implements import
        instanceof int interface long native new package private protected public return
        short static strictfp super switch synchronized this throw throws transient try
        void volatile while true false null var""".split()
    ),
    "go": set(
        """break case chan const continue default defer else fallthrough for func go goto
        if import interface map package range return select struct switch type var true
        false nil""".split()
    ),
    "haskell": set(
        """case class data default deriving do else foreign if import in infix infixl
        infixr instance let module newtype of then type where True False""".split()
    ),
}
BOOL_WORDS = {"python": {"True", "False"}, "javascript": {"true", "false"}, "cpp": {"true", "false"},
              "rust": {"true", "false"}, "java": {"true", "false"}, "go": {"true", "false"},
              "haskell": {"True", "False"}}
NULL_WORDS = {"python": {"None"}, "javascript": {"null"}, "cpp": {"nullptr", "NULL"},
              "rust": set(), "java": {"null"}, "go": {"nil"}, "haskell": set()}
CPP_TYPE_WORDS = {
    "auto", "bool", "char", "char8_t", "char16_t", "char32_t", "double", "float", "int",
    "long", "short", "signed", "unsigned", "void", "wchar_t", "const", "constexpr",
    "static", "extern", "inline", "volatile", "mutable", "thread_local", "register",
}
CPP_FN_QUALIFIERS = {"const", "noexcept", "override", "final", "volatile", "&", "&&", "throw", "mutable"}
OPERATOR_WORDS = {"python": {"and", "or", "not", "in", "is"}, "javascript": {"typeof", "instanceof", "in", "delete", "void"}, "cpp": set(),
                  "rust": {"as"}, "java": {"instanceof"}, "go": set(), "haskell": set()}


def select(text, lang, selector):
    """Return a sorted list of unique (start, end) ranges for nodes of type ``selector``."""
    return select_all(text, lang).get(selector, [])


def select_all(text, lang):
    """Return {node_type: sorted list of unique (start, end) ranges} for a source text."""
    comments = []
    toks = structural.tokenize(text, lang, comments)
    collected = _Collector()
    for s, e in comments:
        collected.add("comment", s, e)
    done = False
    decl_parens = set()
    if lang == "python":
        done = _python_nodes(text, collected)
    if not done:
        parser = _Parser(text, [t for t in toks if t.kind != "nl"], lang, collected)
        try:
            parser.run()
        except RecursionError:
            pass
        decl_parens = parser.decl_parens
    _token_nodes(text, toks, lang, collected, decl_parens, call_nodes=not done)
    return {k: sorted(v) for k, v in collected.nodes.items()}


class _Collector:
    def __init__(self):
        self.nodes = {}

    def add(self, kind, s, e):
        if e > s:
            self.nodes.setdefault(kind, set()).add((s, e))


# ---------------------------------------------------------------------------
# Token-level nodes (all languages)
# ---------------------------------------------------------------------------


def _token_nodes(text, toks, lang, out, decl_parens=(), call_nodes=True):
    kws = KEYWORDS[lang]
    for t in toks:
        if t.kind == "id":
            if t.text in BOOL_WORDS[lang]:
                out.add("boolean_literal", t.start, t.end)
                out.add("literal", t.start, t.end)
            elif t.text in NULL_WORDS[lang]:
                out.add("null_literal", t.start, t.end)
                out.add("literal", t.start, t.end)
            elif t.text in OPERATOR_WORDS[lang]:
                out.add("operator", t.start, t.end)
            elif t.text not in kws:
                out.add("identifier", t.start, t.end)
        elif t.kind == "num":
            out.add("numeric_literal", t.start, t.end)
            out.add("literal", t.start, t.end)
        elif t.kind == "str":
            if lang == "javascript" and t.text.startswith("/"):
                out.add("literal", t.start, t.end)
            else:
                out.add("string_literal", t.start, t.end)
                out.add("literal", t.start, t.end)
        elif t.kind == "op":
            if t.text not in PUNCT:
                out.add("operator", t.start, t.end)
        elif t.kind == "sep" and lang == "cpp":
            if t.text[1:].lstrip().startswith("include") or t.text[1:].lstrip().startswith("import"):
                out.add("import", t.start, t.end)
            out.add("statement", t.start, t.end)
    if not call_nodes:
        return
    # call / member / subscript expressions (JS & C++; Python uses ast)
    for idx, t in enumerate(toks):
        if t.kind == "open" and t.text in "([" and idx > 0 and t.mate is not None:
            if t.start in decl_parens:
                continue
            p = toks[idx - 1]
            if p.kind == "id" and p.text in kws and p.text not in ("this", "super"):
                continue
            if p.kind not in ("id", "close", "str"):
                continue
            if p.kind == "close" and p.text == "}":
                continue
            s = _chain_start(toks, idx - 1)
            kind = "call_expression" if t.text == "(" else "subscript_expression"
            out.add(kind, toks[s].start, toks[t.mate].end)
            out.add("expression", toks[s].start, toks[t.mate].end)
        elif t.kind == "op" and t.text in (".", "?.", "->") and 0 < idx < len(toks) - 1:
            nxt = toks[idx + 1]
            if nxt.kind == "id":
                s = _chain_start(toks, idx - 1)
                out.add("member_expression", toks[s].start, nxt.end)
                out.add("expression", toks[s].start, nxt.end)


def _chain_start(toks, j):
    """Walk back from token j over a postfix/member chain; return the first token index."""
    while j >= 0:
        t = toks[j]
        if t.kind == "close" and t.mate is not None:
            j = t.mate
            if j > 0 and toks[j - 1].kind in ("id", "close") and toks[j - 1].text != "}":
                j -= 1
                continue
            return j
        if t.kind in ("id", "str", "num"):
            if j > 0 and toks[j - 1].kind == "op" and toks[j - 1].text in (".", "?.", "->", "::"):
                j -= 2
                continue
            return j
        return j + 1
    return 0


# ---------------------------------------------------------------------------
# Python (ast)
# ---------------------------------------------------------------------------


def _python_nodes(text, out):
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return False
    lines = text.splitlines(keepends=True)
    starts = [0]
    for ln in lines:
        starts.append(starts[-1] + len(ln))
    encoded = {}

    def off(lineno, col):
        idx = lineno - 1
        if idx >= len(lines):
            return len(text)
        if idx not in encoded:
            encoded[idx] = lines[idx].encode("utf-8")
        return starts[idx] + len(encoded[idx][:col].decode("utf-8", "ignore"))

    def rng(node):
        return off(node.lineno, node.col_offset), off(node.end_lineno, node.end_col_offset)

    def add(kind, node):
        out.add(kind, *rng(node))

    def body_block(body):
        if body:
            out.add("block", rng(body[0])[0], rng(body[-1])[1])

    def keyword_before(body, word):
        """Range from the keyword `word` preceding body[0] up to body[-1]'s end."""
        if not body:
            return None
        s, _ = rng(body[0])
        e = rng(body[-1])[1]
        k = text.rfind(word, 0, s)
        return (k, e) if k != -1 else None

    stripped = text.rstrip()
    out.add("program", len(text) - len(text.lstrip()), len(stripped))
    out.add("module", len(text) - len(text.lstrip()), len(stripped))

    def visit(node, parent_is_class):
        if isinstance(node, ast.stmt):
            add("statement", node)
        if isinstance(node, ast.expr):
            add("expression", node)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            s, e = rng(node)
            if node.decorator_list:
                d0 = node.decorator_list[0]
                at = text.rfind("@", 0, rng(d0)[0])
                if at != -1:
                    s = at
            out.add("definition", s, e)
            out.add("declaration", s, e)
            if isinstance(node, ast.ClassDef):
                out.add("class_declaration", s, e)
                out.add("type_declaration", s, e)
            else:
                out.add("method_declaration" if parent_is_class else "function_declaration", s, e)
                if node.returns is not None:
                    add("annotation", node.returns)
                    add("type", node.returns)
            for d in node.decorator_list:
                ds, de = rng(d)
                at = text.rfind("@", 0, ds)
                out.add("decorator", at if at != -1 else ds, de)
            body_block(node.body)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            add("import", node)
        elif isinstance(node, ast.Return):
            add("return_statement", node)
        elif isinstance(node, ast.Raise):
            add("throw_statement", node)
        elif isinstance(node, ast.Break):
            add("break_statement", node)
        elif isinstance(node, ast.Continue):
            add("continue_statement", node)
        elif isinstance(node, ast.If):
            if not text.startswith("elif", rng(node)[0]):
                add("if_statement", node)
            body_block(node.body)
            if node.orelse and not (
                len(node.orelse) == 1
                and isinstance(node.orelse[0], ast.If)
                and text.startswith("elif", rng(node.orelse[0])[0])
            ):
                r = keyword_before(node.orelse, "else")
                if r:
                    out.add("else_clause", *r)
                body_block(node.orelse)
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.While)):
            add("while_statement" if isinstance(node, ast.While) else "for_statement", node)
            body_block(node.body)
            if node.orelse:
                r = keyword_before(node.orelse, "else")
                if r:
                    out.add("else_clause", *r)
                body_block(node.orelse)
        elif isinstance(node, (ast.Try, getattr(ast, "TryStar", ast.Try))):
            add("try_statement", node)
            body_block(node.body)
            if node.orelse:
                r = keyword_before(node.orelse, "else")
                if r:
                    out.add("else_clause", *r)
                body_block(node.orelse)
            if node.finalbody:
                r = keyword_before(node.finalbody, "finally")
                if r:
                    out.add("finally_clause", *r)
                body_block(node.finalbody)
        elif isinstance(node, ast.ExceptHandler):
            add("catch_clause", node)
            body_block(node.body)
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            body_block(node.body)
        elif isinstance(node, ast.Match):
            add("switch_statement", node)
        elif isinstance(node, ast.match_case):
            s = text.rfind("case", 0, rng(node.pattern)[0])
            if node.body:
                out.add("case_clause", s if s != -1 else rng(node.pattern)[0], rng(node.body[-1])[1])
            body_block(node.body)
        elif isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
            add("assignment_expression", node)
            if isinstance(node, ast.AnnAssign):
                add("annotation", node.annotation)
                add("type", node.annotation)
                if parent_is_class:
                    add("field_declaration", node)
                else:
                    add("variable_declaration", node)
        elif isinstance(node, ast.NamedExpr):
            add("assignment_expression", node)
        elif isinstance(node, ast.Call):
            add("call_expression", node)
            for a in node.args:
                add("argument", a)
            for kw in node.keywords:
                add("argument", kw)
        elif isinstance(node, ast.Attribute):
            add("member_expression", node)
        elif isinstance(node, ast.Subscript):
            add("subscript_expression", node)
            if isinstance(node.ctx, ast.Load) and _looks_like_type(node.value):
                pass
        elif isinstance(node, (ast.BinOp, ast.BoolOp, ast.Compare)):
            add("binary_expression", node)
        elif isinstance(node, ast.UnaryOp):
            add("unary_expression", node)
        elif isinstance(node, ast.IfExp):
            add("conditional_expression", node)
        elif isinstance(node, ast.Constant):
            v = node.value
            if isinstance(v, (str, bytes)):
                add("string_literal", node)
            add("literal", node)
        elif isinstance(node, ast.JoinedStr):
            add("string_literal", node)
            add("literal", node)
        elif isinstance(node, ast.List):
            add("array_literal", node)
        elif isinstance(node, ast.Dict):
            add("object_literal", node)
        elif isinstance(node, ast.arg):
            add("parameter", node)
            if node.annotation is not None:
                add("annotation", node.annotation)
                add("type", node.annotation)
        is_class = isinstance(node, ast.ClassDef)
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.Constant) and isinstance(node, ast.JoinedStr):
                continue
            visit(child, is_class)

    visit(tree, False)
    # attributes in the generic-type sense: Python has none; generic types are subscripted annotations
    return True


def _looks_like_type(node):
    return isinstance(node, ast.Name) and node.id[:1].isupper()


# ---------------------------------------------------------------------------
# JavaScript / C++ (token-based statement parser)
# ---------------------------------------------------------------------------


class _Parser:
    def __init__(self, text, toks, lang, out):
        self.text = text
        self.toks = [t for t in toks if not (t.kind == "sep" and lang != "cpp")]
        self.lang = lang
        self.out = out
        self.decl_parens = set()
        # recompute bracket mates on the filtered list
        stack = []
        self.mate = {}
        for i, t in enumerate(self.toks):
            if t.kind == "open":
                stack.append(i)
            elif t.kind == "close":
                while stack and structural.OPEN[self.toks[stack[-1]].text] != t.text:
                    stack.pop()
                if stack:
                    o = stack.pop()
                    self.mate[o] = i
                    self.mate[i] = o

    # helpers -------------------------------------------------------------
    def tx(self, i):
        return self.toks[i].text if 0 <= i < len(self.toks) else None

    def kind(self, i):
        return self.toks[i].kind if 0 <= i < len(self.toks) else None

    def emit(self, kind, i, j):
        """Emit node covering tokens i..j inclusive."""
        if 0 <= i <= j < len(self.toks):
            self.out.add(kind, self.toks[i].start, self.toks[j].end)

    def skip_group(self, i):
        m = self.mate.get(i)
        return m + 1 if m is not None else i + 1

    def newline_between(self, i, j):
        return "\n" in self.text[self.toks[i].end:self.toks[j].start]

    def simple_end(self, i, end):
        """Return index of last token of a simple statement starting at i (inclusive)."""
        j = i
        last = i
        while j < end:
            t = self.toks[j]
            if t.kind == "open":
                last = self.mate.get(j, j)
                j = last + 1
                continue
            if t.kind == "close":
                return last
            if t.kind == "op" and t.text == ";":
                return j
            if t.kind == "sep":
                return last
            if (
                self.lang in ("javascript", "go")
                and j > i
                and self.newline_between(j - 1, j)
                and self.toks[j - 1].kind not in ("op", "open")
                and not (t.kind == "op" and t.text not in ("++", "--", "!", "~"))
                and not (t.kind == "id" and t.text in ("in", "instanceof", "of"))
            ):
                return last
            last = j
            j += 1
        return last

    # driver --------------------------------------------------------------
    def run(self):
        if not self.toks:
            return
        self.out.add("program", self.toks[0].start, self.toks[-1].end)
        self.out.add("module", self.toks[0].start, self.toks[-1].end)
        self.items(0, len(self.toks), "top")

    def items(self, i, end, ctx):
        while i < end:
            if self.kind(i) == "close":
                i += 1
                continue
            j = self.stmt(i, end, ctx)
            i = max(j, i + 1)

    def body(self, i, end, ctx="block"):
        """Parse a statement body at i; returns index past it and index of its last token."""
        if i >= end:
            return i, i - 1
        j = self.stmt(i, end, ctx)
        return j, j - 1

    def block(self, i, kind="block", ctx="block"):
        m = self.mate.get(i)
        if m is None:
            return i + 1
        self.emit(kind, i, m)
        self.items(i + 1, m, ctx)
        return m + 1

    def stmt(self, i, end, ctx):
        t = self.toks[i]
        w = t.text if t.kind == "id" else None
        lang = self.lang
        if t.kind == "sep":
            return i + 1
        if t.kind == "op" and t.text == ";":
            return i + 1
        if t.kind == "open" and t.text == "{" and ctx not in ("class",):
            j = self.block(i)
            self.emit("statement", i, j - 1)
            return j
        if ctx == "class":
            return self.member(i, end)
        if w == "if":
            j = i + 1
            if self.tx(j) == "constexpr":
                j += 1
            if self.tx(j) == "(":
                j = self.skip_group(j)
            j, last = self.body(j, end)
            if self.tx(j) == "else":
                k, last = self.body(j + 1, end)
                self.emit("else_clause", j, last)
                j = k
            self.emit("if_statement", i, last)
            self.emit("statement", i, last)
            return j
        if w in ("for", "while", "switch"):
            j = i + 1
            if self.tx(j) == "await":
                j += 1
            if self.tx(j) == "(":
                j = self.skip_group(j)
            if w == "switch" and self.tx(j) == "{":
                m = self.mate.get(j, end - 1)
                self.emit("block", j, m)
                self.cases(j + 1, m)
                last, j = m, m + 1
            else:
                j, last = self.body(j, end)
            self.emit(w + "_statement", i, last)
            self.emit("statement", i, last)
            return j
        if w == "do":
            j, last = self.body(i + 1, end)
            if self.tx(j) == "while":
                last = j
                j += 1
                if self.tx(j) == "(":
                    last = self.mate.get(j, j)
                    j = last + 1
                if self.tx(j) == ";":
                    last = j
                    j += 1
            self.emit("do_while_statement", i, last)
            self.emit("statement", i, last)
            return j
        if w == "try":
            j = i + 1
            last = i
            if self.tx(j) == "{":
                j = self.block(j)
                last = j - 1
            while self.tx(j) == "catch":
                k = j + 1
                if self.tx(k) == "(":
                    k = self.skip_group(k)
                if self.tx(k) == "{":
                    k = self.block(k)
                self.emit("catch_clause", j, k - 1)
                last, j = k - 1, k
            if self.tx(j) == "finally":
                k = j + 1
                if self.tx(k) == "{":
                    k = self.block(k)
                self.emit("finally_clause", j, k - 1)
                last, j = k - 1, k
            self.emit("try_statement", i, last)
            self.emit("statement", i, last)
            return j
        if w in ("return", "throw", "break", "continue"):
            last = self.simple_end(i, end)
            self.emit(w + "_statement", i, last)
            self.emit("statement", i, last)
            return last + 1
        if w == "function" or (w == "async" and self.tx(i + 1) == "function"):
            return self.js_function(i, end)
        if w == "class" and lang == "javascript":
            return self.js_class(i, end)
        if lang == "javascript" and w in ("var", "let", "const") and self.kind(i + 1) in ("id", "open"):
            last = self.simple_end(i, end)
            self.emit("variable_declaration", i, last)
            if w == "const":
                self.emit("constant_declaration", i, last)
            self.emit("declaration", i, last)
            self.emit("statement", i, last)
            self.params_like_declarators(i + 1, last)
            return last + 1
        if lang == "javascript" and w == "import" and self.tx(i + 1) not in ("(", "."):
            last = self.simple_end(i, end)
            self.emit("import", i, last)
            self.emit("statement", i, last)
            return last + 1
        if lang == "javascript" and w == "export":
            j = i + 1
            if self.tx(j) == "default":
                j += 1
            if self.tx(j) in ("function", "class", "var", "let", "const", "async"):
                k = self.stmt(j, end, ctx)
                last = k - 1
            else:
                last = self.simple_end(i, end)
                k = last + 1
            self.emit("export", i, last)
            self.emit("statement", i, last)
            return k
        if lang == "cpp":
            r = self.cpp_stmt(i, end, ctx)
            if r is not None:
                return r
        # expression statement / generic
        last = self.simple_end(i, end)
        self.emit("statement", i, last)
        if lang in structural.NEW_LANGS:
            self.nested_blocks(i, last)
        else:
            self.expr_stmt(i, last)
        return last + 1

    def nested_blocks(self, i, last):
        """Parse the contents of every top-level ``{...}`` group within tokens i..last."""
        has_block = False
        j = i
        while j <= last:
            if self.kind(j) == "open":
                m = self.mate.get(j)
                if m is None:
                    j += 1
                    continue
                if self.tx(j) == "{":
                    has_block = True
                    self.block(j)
                else:
                    self.nested_blocks(j + 1, m - 1)
                j = m + 1
                continue
            j += 1
        if not has_block:
            self.expr_stmt(i, last)

    def expr_stmt(self, i, last):
        e = last - 1 if self.tx(last) == ";" else last
        if e < i:
            return
        self.emit("expression", i, e)
        depth = 0
        j = i
        while j <= e:
            t = self.toks[j]
            if t.kind == "open":
                j = self.mate.get(j, j) + 1
                continue
            if t.kind == "op" and t.text in structural._ASSIGN and t.text != ":=":
                self.emit("assignment_expression", i, e)
                return
            if t.kind == "op" and t.text == "?":
                self.emit("conditional_expression", i, e)
                return
            j += 1
        _ = depth

    def cases(self, i, end):
        j = i
        while j < end:
            if self.tx(j) in ("case", "default"):
                k = j + 1
                # label up to ':'
                while k < end and self.tx(k) != ":":
                    k = self.skip_group(k) if self.kind(k) == "open" else k + 1
                k += 1
                start_body = k
                while k < end and self.tx(k) not in ("case", "default"):
                    k = max(self.stmt(k, end, "block"), k + 1)
                self.items(start_body, start_body, "block")
                self.emit("case_clause", j, min(k, end) - 1)
                j = k
            else:
                j = max(self.stmt(j, end, "block"), j + 1)

    def params(self, o):
        """Emit parameter nodes for the paren group opening at index o."""
        self.decl_parens.add(self.toks[o].start)
        m = self.mate.get(o)
        if m is None or m == o + 1:
            return
        s = o + 1
        k = s
        while k <= m:
            if k == m or self.tx(k) == ",":
                if k > s and not (self.lang == "cpp" and self.tx(s) == "void" and k == s + 1):
                    self.emit("parameter", s, k - 1)
                s = k + 1
                k += 1
                continue
            k = self.skip_group(k) if self.kind(k) == "open" else k + 1

    def params_like_declarators(self, i, last):
        pass

    def js_function(self, i, end):
        j = i
        if self.tx(j) == "async":
            j += 1
        j += 1
        if self.tx(j) == "*":
            j += 1
        if self.kind(j) == "id":
            j += 1
        if self.tx(j) == "(":
            self.params(j)
            j = self.skip_group(j)
        if self.tx(j) == "{":
            j = self.block(j)
        self.emit("function_declaration", i, j - 1)
        self.emit("declaration", i, j - 1)
        self.emit("definition", i, j - 1)
        self.emit("statement", i, j - 1)
        return j

    def js_class(self, i, end):
        j = i + 1
        while j < end and self.tx(j) != "{":
            j = self.skip_group(j) if self.kind(j) == "open" else j + 1
        if self.tx(j) == "{":
            m = self.mate.get(j, end - 1)
            self.emit("block", j, m)
            self.items(j + 1, m, "class")
            j = m + 1
        self.emit("class_declaration", i, j - 1)
        self.emit("type_declaration", i, j - 1)
        self.emit("declaration", i, j - 1)
        self.emit("definition", i, j - 1)
        self.emit("statement", i, j - 1)
        return j

    def member(self, i, end):
        """Parse one class member (JS or C++ class body)."""
        lang = self.lang
        if lang == "cpp" and self.tx(i) in ("public", "private", "protected") and self.tx(i + 1) == ":":
            self.emit("access_modifier", i, i)
            return i + 2
        if self.tx(i) == "@":
            j = i + 1
            if self.kind(j) == "id":
                j += 1
            while self.tx(j) == "." and self.kind(j + 1) == "id":
                j += 2
            if self.tx(j) == "(":
                j = self.skip_group(j)
            self.emit("decorator", i, j - 1)
            return j
        # scan header until '(' followed by body '{', or ';' / '=' (field)
        j = i
        while j < end:
            t = self.toks[j]
            if t.text == "(" and t.kind == "open":
                k = self.skip_group(j)
                while k < end and (self.tx(k) in CPP_FN_QUALIFIERS or self.tx(k) == "->"
                                   or (lang == "cpp" and self.kind(k) == "id" and self.tx(k - 1) == "->")):
                    k = self.skip_group(k) if self.kind(k) == "open" else k + 1
                if lang == "cpp" and self.tx(k) == ":":
                    # constructor initializer list
                    while k < end and self.tx(k) != "{":
                        k = self.skip_group(k) if self.kind(k) == "open" and self.tx(k) != "{" else k + 1
                        if self.tx(k) == "{" and self.tx(k - 1) in (",", ":") or self.kind(k - 1) == "id" and self.tx(k) == "{" and self.tx(k - 2) in (",", ":"):
                            k = self.skip_group(k)
                if self.tx(k) == "{":
                    self.params(j)
                    m = self.block(k)
                    self.emit("method_declaration", i, m - 1)
                    self.emit("definition", i, m - 1)
                    self.emit("declaration", i, m - 1)
                    return m
                if lang == "cpp" and self.tx(k) in (";", "="):
                    while k < end and self.tx(k) != ";":
                        k += 1
                    self.params(j)
                    self.emit("method_declaration", i, k)
                    self.emit("declaration", i, k)
                    return k + 1
                break
            if t.kind == "op" and t.text in (";", "=", ",") or t.kind == "close" or t.text == "{":
                break
            j += 1
        if lang == "cpp" and self.tx(i) in ("class", "struct", "enum", "union"):
            r = self.cpp_stmt(i, end, "class")
            if r is not None:
                return r
        last = self.simple_end(i, end)
        self.emit("field_declaration", i, last)
        self.emit("declaration", i, last)
        return last + 1

    def cpp_stmt(self, i, end, ctx):
        w = self.tx(i) if self.kind(i) == "id" else None
        if w == "template" and self.tx(i + 1) == "<":
            depth = 0
            j = i + 1
            while j < end:
                if self.tx(j) == "<":
                    depth += 1
                elif self.tx(j) == ">":
                    depth -= 1
                elif self.tx(j) == ">>":
                    depth -= 2
                j += 1
                if depth <= 0:
                    break
            k = self.stmt(j, end, ctx) if j < end else j
            return k
        if w == "namespace":
            j = i + 1
            while j < end and self.tx(j) not in ("{", ";"):
                j += 1
            if self.tx(j) == "{":
                m = self.mate.get(j, end - 1)
                self.emit("block", j, m)
                self.items(j + 1, m, "top")
                self.emit("namespace", i, m)
                self.emit("statement", i, m)
                return m + 1
            self.emit("statement", i, j)
            return j + 1
        if w == "using" or w == "typedef":
            last = self.simple_end(i, end)
            self.emit("type_declaration" if w == "typedef" or self.tx(i + 1) != "namespace" else "declaration", i, last)
            self.emit("declaration", i, last)
            self.emit("statement", i, last)
            return last + 1
        if w in ("class", "struct", "enum", "union"):
            j = i + 1
            while j < end and self.tx(j) not in ("{", ";", "(", "="):
                j = self.skip_group(j) if self.kind(j) == "open" else j + 1
            if self.tx(j) == "{":
                m = self.mate.get(j, end - 1)
                self.emit("block", j, m)
                if w == "enum":
                    pass
                else:
                    self.items(j + 1, m, "class")
                last = m
                if self.tx(m + 1) == ";":
                    last = m + 1
                else:
                    k = m + 1
                    while k < end and self.tx(k) != ";" and self.kind(k) != "close":
                        k += 1
                    if self.tx(k) == ";":
                        last = k
                kind = {"class": "class_declaration", "struct": "struct_declaration",
                        "enum": "enum_declaration", "union": "struct_declaration"}[w]
                self.emit(kind, i, last)
                self.emit("type_declaration", i, last)
                self.emit("declaration", i, last)
                self.emit("definition", i, last)
                self.emit("statement", i, last)
                return last + 1
            if self.tx(j) == ";":
                self.emit("declaration", i, j)
                self.emit("statement", i, j)
                return j + 1
            return None
        # function definition / declaration: header tokens then (...) [quals] { ... }
        j = i
        saw_assign = False
        while j < end:
            t = self.toks[j]
            if t.kind == "op" and t.text in (";", "=") or t.kind == "close":
                saw_assign = t.text == "="
                break
            if t.kind == "open" and t.text == "{":
                break
            if t.kind == "open" and t.text == "(":
                if j == i or self.kind(j - 1) not in ("id", "op") or (self.kind(j - 1) == "id" and self.tx(j - 1) in KEYWORDS["cpp"] and self.tx(j - 1) not in ("operator",)):
                    break
                k = self.skip_group(j)
                while k < end and (self.tx(k) in CPP_FN_QUALIFIERS or self.tx(k) == "->"
                                   or (self.kind(k) == "id" and self.tx(k - 1) in ("->", "::"))
                                   or self.tx(k) == "::"):
                    k = self.skip_group(k) if self.kind(k) == "open" else k + 1
                if self.tx(k) == ":" and j > i:
                    while k < end and self.tx(k) != "{":
                        k = self.skip_group(k) if self.kind(k) == "open" else k + 1
                        if self.tx(k) == "{" and self.kind(k - 1) == "id":
                            k = self.skip_group(k)
                if self.tx(k) == "{" and j > i:
                    self.params(j)
                    m = self.block(k)
                    kind = "method_declaration" if "::" in [self.tx(x) for x in range(i, j)] else "function_declaration"
                    self.emit(kind, i, m - 1)
                    self.emit("definition", i, m - 1)
                    self.emit("declaration", i, m - 1)
                    self.emit("statement", i, m - 1)
                    return m
                if self.tx(k) == ";" and j > i and self.kind(i) == "id" and (
                    self.tx(i) in CPP_TYPE_WORDS or self.kind(i + 1) in ("id",) or self.tx(i + 1) in ("::", "<", "*", "&")
                ) and j - i >= 2:
                    self.params(j)
                    self.emit("function_declaration", i, k)
                    self.emit("declaration", i, k)
                    self.emit("statement", i, k)
                    return k + 1
                break
            j += 1
        # variable declaration: starts with type keyword, or "T name"
        if self.cpp_decl_header(i, end) or self.kind(i) == "id" and (
            self.tx(i) in CPP_TYPE_WORDS
            or (self.tx(i) not in KEYWORDS["cpp"] and self.kind(i + 1) == "id" and self.tx(i + 1) not in KEYWORDS["cpp"])
            or (self.tx(i) not in KEYWORDS["cpp"] and self.tx(i + 1) in ("*", "&", "::", "<") and self.kind(i + 2) == "id"
                and self.tx(i + 1) != "<" and self.tx(i + 3) in ("=", ";", ",", "[", "(", "{"))
        ):
            last = self.simple_end(i, end)
            if self.tx(last) == ";" or saw_assign:
                self.emit("variable_declaration", i, last)
                if self.tx(i) in ("const", "constexpr"):
                    self.emit("constant_declaration", i, last)
                self.emit("declaration", i, last)
                self.emit("statement", i, last)
                return last + 1
        return None

    def cpp_decl_header(self, i, end):
        """True if tokens from i look like `Type [qualifiers] name` before = ; { [ ( or ,"""
        j = i
        angle = 0
        last_id = None
        count = 0
        while j < end:
            t = self.toks[j]
            if angle > 0:
                if t.text == "<":
                    angle += 1
                elif t.text == ">":
                    angle -= 1
                elif t.text == ">>":
                    angle -= 2
                elif t.kind == "open":
                    j = self.skip_group(j)
                    continue
                elif t.text in (";", "{", "}"):
                    return False
                j += 1
                continue
            if t.kind == "id":
                if t.text in KEYWORDS["cpp"] and t.text not in CPP_TYPE_WORDS and t.text not in ("struct", "class", "enum", "typename"):
                    return False
                last_id = j
            elif t.text == "<" and j > i and self.kind(j - 1) == "id":
                angle = 1
            elif t.text in ("::", "*", "&", "&&"):
                pass
            elif t.text in ("=", ";", "{", "[", ",", "(", ":") and t.kind in ("op", "open"):
                return last_id is not None and last_id == j - 1 and count >= 2
            else:
                return False
            count += 1
            j += 1
        return False
