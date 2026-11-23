"""Selector support: find syntax nodes of a generic node type.

Python sources are analysed with the standard-library ``ast``/``tokenize``
modules.  JavaScript and C++ sources are analysed with a lightweight,
error-tolerant recursive-descent parser built on top of the shared lexer.

``find_nodes(text, language, selector)`` returns a sorted list of unique
``(start_offset, end_offset)`` character ranges.
"""

import ast
import io
import tokenize as pytokenize
import warnings

from pattern_match import (CLOSE, COMMENT, EXTRA_LANGUAGES, IDENT, NUMBER, OP, OPEN, STRING,
                           tokenize)
from selectors_extra import find_extra_nodes

SELECTOR_TYPES = (
    "program", "module", "namespace", "import", "export", "declaration", "definition",
    "variable_declaration", "constant_declaration", "type_declaration",
    "function_declaration", "method_declaration", "class_declaration",
    "interface_declaration", "struct_declaration", "enum_declaration", "field_declaration",
    "type", "generic_type", "parameter", "argument", "block", "statement",
    "return_statement", "throw_statement", "break_statement", "continue_statement",
    "if_statement", "else_clause", "switch_statement", "case_clause", "for_statement",
    "while_statement", "do_while_statement", "try_statement", "catch_clause",
    "finally_clause", "expression", "assignment_expression", "call_expression",
    "member_expression", "subscript_expression", "binary_expression", "unary_expression",
    "conditional_expression", "literal", "string_literal", "numeric_literal",
    "boolean_literal", "null_literal", "array_literal", "object_literal", "annotation",
    "decorator", "attribute", "access_modifier", "operator", "identifier", "comment",
)

DECLARATION_TYPES = {
    "variable_declaration", "constant_declaration", "type_declaration",
    "function_declaration", "method_declaration", "class_declaration",
    "interface_declaration", "struct_declaration", "enum_declaration", "field_declaration",
}
EXPRESSION_TYPES = {
    "assignment_expression", "call_expression", "member_expression", "subscript_expression",
    "binary_expression", "unary_expression", "conditional_expression", "literal",
    "array_literal", "object_literal", "identifier",
}
LITERAL_TYPES = {"string_literal", "numeric_literal", "boolean_literal", "null_literal"}


class NodeSet:
    def __init__(self):
        self.nodes = {}

    def add(self, kind, start, end, definition=False):
        if end <= start:
            return
        kinds = [kind]
        if kind in DECLARATION_TYPES:
            kinds.append("declaration")
        if definition:
            kinds.append("definition")
        if kind in LITERAL_TYPES:
            kinds.append("literal")
        if kind in EXPRESSION_TYPES or kind in LITERAL_TYPES:
            kinds.append("expression")
        if kind == "program":
            kinds.append("module")
        for k in kinds:
            self.nodes.setdefault(k, set()).add((start, end))

    def get(self, kind):
        return sorted(self.nodes.get(kind, ()))


_CACHE = {}


def find_nodes(text, language, selector):
    key = (id(text), len(text), language)
    cached = _CACHE.get(key)
    if cached is None or cached[0] is not text:
        nodes = NodeSet()
        if text:
            nodes.add("program", 0, len(text))
        try:
            if language == "python":
                _python_nodes(text, nodes)
            elif language in EXTRA_LANGUAGES:
                find_extra_nodes(text, language, nodes)
            else:
                CLikeParser(text, language, nodes).run()
        except RecursionError:
            pass
        _CACHE.clear()
        _CACHE[key] = (text, nodes)
        cached = _CACHE[key]
    return cached[1].get(selector)


# ---------------------------------------------------------------------------
# Python
# ---------------------------------------------------------------------------


class _PyOffsets:
    def __init__(self, text):
        self.text = text
        self.line_starts = [0]
        for i, c in enumerate(text):
            if c == "\n":
                self.line_starts.append(i + 1)
        self._bytes = {}

    def char(self, line, col):
        """Offset for a (1-based line, character column)."""
        if line - 1 >= len(self.line_starts):
            return len(self.text)
        return min(self.line_starts[line - 1] + col, len(self.text))

    def byte(self, line, col):
        """Offset for a (1-based line, UTF-8 byte column) as reported by ast."""
        if line - 1 >= len(self.line_starts):
            return len(self.text)
        ls = self.line_starts[line - 1]
        b = self._bytes.get(line)
        if b is None:
            nxt = self.line_starts[line] if line < len(self.line_starts) else len(self.text)
            b = self.text[ls:nxt].encode("utf-8", "surrogatepass")
            self._bytes[line] = b
        return ls + len(b[:col].decode("utf-8", "ignore"))


PY_STMT_KINDS = {
    ast.Return: "return_statement", ast.Raise: "throw_statement",
    ast.Break: "break_statement", ast.Continue: "continue_statement",
    ast.If: "if_statement", ast.For: "for_statement", ast.AsyncFor: "for_statement",
    ast.While: "while_statement", ast.Try: "try_statement",
    ast.Import: "import", ast.ImportFrom: "import",
}
if hasattr(ast, "TryStar"):
    PY_STMT_KINDS[ast.TryStar] = "try_statement"
if hasattr(ast, "Match"):
    PY_STMT_KINDS[ast.Match] = "switch_statement"

PY_BINOP_TEXT = ("+", "-", "*", "/", "//", "%", "**", "<<", ">>", "&", "|", "^", "~",
                 "<", ">", "<=", ">=", "==", "!=", "+=", "-=", "*=", "/=", "//=", "%=",
                 "**=", "@=", "<<=", ">>=", "&=", "|=", "^=", ":=", "->", "=")


def _python_nodes(text, nodes):
    off = _PyOffsets(text)
    # Comments and operators from the tokenizer.
    try:
        for tok in pytokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == pytokenize.COMMENT:
                nodes.add("comment", off.char(*tok.start), off.char(*tok.end))
            elif tok.type == pytokenize.OP and tok.string in PY_BINOP_TEXT:
                nodes.add("operator", off.char(*tok.start), off.char(*tok.end))
            elif tok.type == pytokenize.NAME and tok.string in ("and", "or", "not", "in", "is"):
                nodes.add("operator", off.char(*tok.start), off.char(*tok.end))
    except (pytokenize.TokenError, SyntaxError, IndentationError):
        pass
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(text)
    except (SyntaxError, ValueError, MemoryError):
        return
    _PyVisitor(text, off, nodes).visit_module(tree)


class _PyVisitor:
    def __init__(self, text, off, nodes):
        self.text = text
        self.off = off
        self.nodes = nodes

    def span(self, node):
        if getattr(node, "end_lineno", None) is None:
            return None
        return (self.off.byte(node.lineno, node.col_offset),
                self.off.byte(node.end_lineno, node.end_col_offset))

    def add(self, kind, node, definition=False):
        sp = self.span(node)
        if sp:
            self.nodes.add(kind, sp[0], sp[1], definition)
        return sp

    def keyword_before(self, word, offset, lower=0):
        """Offset of keyword `word` searching backwards from `offset`."""
        i = self.text.rfind(word, lower, offset)
        return i if i >= 0 else None

    def add_body(self, stmts, kind="block", keyword=None, lower=0):
        if not stmts:
            return
        a = self.span(stmts[0])
        b = self.span(stmts[-1])
        if not a or not b:
            return
        if keyword:
            k = self.keyword_before(keyword, a[0], lower)
            if k is not None:
                self.nodes.add(kind, k, b[1])
        else:
            self.nodes.add(kind, a[0], b[1])

    def visit_module(self, tree):
        self.stmts(tree.body, None)

    def stmts(self, body, owner):
        for s in body:
            self.stmt(s, owner)

    def stmt(self, s, owner):
        self.add("statement", s)
        kind = PY_STMT_KINDS.get(type(s))
        if kind:
            self.add(kind, s)
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
            sp = self.span(s)
            if sp:
                start = sp[0]
                if s.decorator_list:
                    # function span excludes decorators in tree-sitter-ish terms
                    k = self.text.find("def", self.span(s.decorator_list[-1])[1], sp[1])
                    if k >= 0:
                        start = self.text.rfind("async", self.span(s.decorator_list[-1])[1], k)
                        start = k if start < 0 else start
                kind = "method_declaration" if owner == "class" else "function_declaration"
                self.nodes.add(kind, start, sp[1], True)
            for d in s.decorator_list:
                self.decorator(d)
            self.arguments(s.args)
            if s.returns is not None:
                self.annotation(s.returns)
            self.add_body(s.body)
            self.stmts(s.body, "function")
            return
        if isinstance(s, ast.ClassDef):
            sp = self.span(s)
            if sp:
                start = sp[0]
                if s.decorator_list:
                    k = self.text.find("class", self.span(s.decorator_list[-1])[1], sp[1])
                    start = k if k >= 0 else start
                self.nodes.add("class_declaration", start, sp[1], True)
            for d in s.decorator_list:
                self.decorator(d)
            for b in s.bases:
                self.argument(b)
            for k in s.keywords:
                self.argument(k)
            self.add_body(s.body)
            self.stmts(s.body, "class")
            return
        if isinstance(s, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = s.targets if isinstance(s, ast.Assign) else [s.target]
            self.add("assignment_expression", s)
            if owner == "class" and not isinstance(s, ast.AugAssign):
                self.add("field_declaration", s)
            elif not isinstance(s, ast.AugAssign):
                self.add("variable_declaration", s)
                if all(isinstance(t, ast.Name) and t.id.isupper() for t in targets):
                    self.add("constant_declaration", s)
            for t in targets:
                self.expr(t)
            if isinstance(s, ast.AnnAssign):
                self.annotation(s.annotation)
            if s.value is not None:
                self.expr(s.value)
            return
        if hasattr(ast, "TypeAlias") and isinstance(s, ast.TypeAlias):
            self.add("type_declaration", s)
            self.expr(s.value)
            return
        if isinstance(s, ast.If):
            self.expr(s.test)
            self.add_body(s.body)
            self.stmts(s.body, owner)
            if s.orelse:
                first = s.orelse[0]
                is_elif = (len(s.orelse) == 1 and isinstance(first, ast.If)
                           and self.text.startswith("elif", self.span(first)[0]))
                if is_elif:
                    self.stmt(first, owner)
                else:
                    last = self.span(s.body[-1])[1] if s.body else 0
                    self.add_body(s.orelse)
                    self.add_body(s.orelse, "else_clause", "else", last)
                    self.stmts(s.orelse, owner)
            return
        if isinstance(s, (ast.For, ast.AsyncFor, ast.While)):
            if isinstance(s, ast.While):
                self.expr(s.test)
            else:
                self.expr(s.target)
                self.expr(s.iter)
            self.add_body(s.body)
            self.stmts(s.body, owner)
            if s.orelse:
                last = self.span(s.body[-1])[1]
                self.add_body(s.orelse)
                self.add_body(s.orelse, "else_clause", "else", last)
                self.stmts(s.orelse, owner)
            return
        if isinstance(s, ast.Try) or (hasattr(ast, "TryStar") and isinstance(s, ast.TryStar)):
            self.add_body(s.body)
            self.stmts(s.body, owner)
            last = self.span(s.body[-1])[1] if s.body else 0
            for h in s.handlers:
                self.add("catch_clause", h)
                if h.type is not None:
                    self.expr(h.type)
                self.add_body(h.body)
                self.stmts(h.body, owner)
                last = self.span(h)[1]
            if s.orelse:
                self.add_body(s.orelse)
                self.add_body(s.orelse, "else_clause", "else", last)
                self.stmts(s.orelse, owner)
                last = self.span(s.orelse[-1])[1]
            if s.finalbody:
                self.add_body(s.finalbody)
                self.add_body(s.finalbody, "finally_clause", "finally", last)
                self.stmts(s.finalbody, owner)
            return
        if isinstance(s, (ast.With, ast.AsyncWith)):
            for item in s.items:
                self.expr(item.context_expr)
                if item.optional_vars is not None:
                    self.expr(item.optional_vars)
            self.add_body(s.body)
            self.stmts(s.body, owner)
            return
        if hasattr(ast, "Match") and isinstance(s, ast.Match):
            self.expr(s.subject)
            prev = self.span(s.subject)[1]
            for case in s.cases:
                pat = self.span(case.pattern)
                if pat and case.body:
                    k = self.keyword_before("case", pat[0], prev)
                    end = self.span(case.body[-1])[1]
                    if k is not None:
                        self.nodes.add("case_clause", k, end)
                    prev = end
                if case.guard is not None:
                    self.expr(case.guard)
                self.add_body(case.body)
                self.stmts(case.body, owner)
            return
        # Generic: visit child expressions.
        for child in ast.iter_child_nodes(s):
            if isinstance(child, ast.expr):
                self.expr(child)

    def decorator(self, d):
        sp = self.span(d)
        if sp:
            k = self.text.rfind("@", 0, sp[0])
            if k >= 0:
                self.nodes.add("decorator", k, sp[1])
        self.expr(d)

    def annotation(self, a):
        self.add("type", a)
        self.add("annotation", a)
        if isinstance(a, ast.Subscript):
            self.add("generic_type", a)
        self.expr(a)

    def argument(self, a):
        self.add("argument", a)
        if isinstance(a, ast.keyword):
            self.expr(a.value)
        else:
            self.expr(a)

    def arguments(self, args):
        allargs = list(getattr(args, "posonlyargs", [])) + list(args.args)
        if args.vararg:
            allargs.append(args.vararg)
        allargs += list(args.kwonlyargs)
        if args.kwarg:
            allargs.append(args.kwarg)
        for a in allargs:
            self.add("parameter", a)
            if a.annotation is not None:
                self.annotation(a.annotation)
        for d in list(args.defaults) + [d for d in args.kw_defaults if d is not None]:
            self.expr(d)

    def expr(self, e):
        if e is None:
            return
        if isinstance(e, ast.Call):
            self.add("call_expression", e)
            self.expr(e.func)
            for a in e.args:
                self.argument(a)
            for k in e.keywords:
                self.argument(k)
            return
        if isinstance(e, ast.Attribute):
            self.add("member_expression", e)
            self.add("attribute", e)
        elif isinstance(e, ast.Subscript):
            self.add("subscript_expression", e)
        elif isinstance(e, (ast.BinOp, ast.BoolOp, ast.Compare)):
            self.add("binary_expression", e)
        elif isinstance(e, ast.UnaryOp):
            self.add("unary_expression", e)
        elif isinstance(e, ast.IfExp):
            self.add("conditional_expression", e)
        elif isinstance(e, ast.NamedExpr):
            self.add("assignment_expression", e)
        elif isinstance(e, ast.Name):
            self.add("identifier", e)
        elif isinstance(e, ast.Constant):
            v = e.value
            if isinstance(v, (str, bytes)):
                self.add("string_literal", e)
            elif isinstance(v, bool):
                self.add("boolean_literal", e)
            elif v is None:
                self.add("null_literal", e)
            elif isinstance(v, (int, float, complex)):
                self.add("numeric_literal", e)
            else:
                self.add("literal", e)
            return
        elif isinstance(e, ast.JoinedStr):
            self.add("string_literal", e)
            for v in e.values:
                if isinstance(v, ast.FormattedValue):
                    self.expr(v.value)
            return
        elif isinstance(e, ast.List):
            self.add("array_literal", e)
        elif isinstance(e, ast.Dict):
            self.add("object_literal", e)
        elif isinstance(e, ast.Lambda):
            self.add("expression", e)
            self.arguments(e.args)
            self.expr(e.body)
            return
        else:
            self.add("expression", e)
        for child in ast.iter_child_nodes(e):
            if isinstance(child, ast.expr):
                self.expr(child)
            elif isinstance(child, ast.comprehension):
                self.expr(child.target)
                self.expr(child.iter)
                for c in child.ifs:
                    self.expr(c)
            elif isinstance(child, ast.keyword):
                self.expr(child.value)


# ---------------------------------------------------------------------------
# JavaScript / C++
# ---------------------------------------------------------------------------

ASSIGN_OPS = {
    "=", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "**=", ">>=", "<<=",
    ">>>=", "??=", "||=", "&&=",
}
BIN_PREC = {
    "??": 3, "||": 4, "&&": 5, "|": 6, "^": 7, "&": 8,
    "==": 9, "!=": 9, "===": 9, "!==": 9,
    "<": 10, ">": 10, "<=": 10, ">=": 10, "instanceof": 10, "in": 10, "<=>": 11,
    "<<": 12, ">>": 12, ">>>": 12, "+": 13, "-": 13, "*": 14, "/": 14, "%": 14,
    "**": 15, ".*": 16, "->*": 16,
}
PREFIX_OPS = {"!", "-", "+", "~", "++", "--", "*", "&"}
PREFIX_KW = {
    "javascript": {"typeof", "void", "delete", "await", "yield"},
    "cpp": {"sizeof", "co_await", "alignof"},
}
OPERATOR_TOKENS = set(ASSIGN_OPS) | set(BIN_PREC) | PREFIX_OPS | {"?", "=>", "<<", ">>"}
OPERATOR_TOKENS -= {"instanceof", "in"}
JS_RESERVED = {
    "return", "if", "else", "for", "while", "do", "switch", "case", "break", "continue",
    "throw", "try", "catch", "finally", "var", "let", "const", "class", "import", "export",
    "default", "with", "debugger", "function", "new", "typeof", "instanceof", "in", "of",
    "delete", "void", "await", "yield", "async", "extends", "static", "this", "super",
    "true", "false", "null",
}
CPP_RESERVED = {
    "return", "if", "else", "for", "while", "do", "switch", "case", "break", "continue",
    "throw", "try", "catch", "goto", "typedef", "using", "namespace", "class", "struct",
    "union", "enum", "template", "public", "private", "protected", "default", "new",
    "delete", "sizeof", "this", "true", "false", "nullptr", "const", "static", "inline",
    "virtual", "extern", "constexpr", "unsigned", "signed", "long", "short", "mutable",
    "explicit", "friend", "volatile", "register", "thread_local", "typename", "operator",
    "override", "final", "noexcept", "auto", "void", "int", "char", "bool", "float",
    "double", "co_await", "co_return", "co_yield", "static_assert", "alignof", "decltype",
}
CPP_QUALIFIERS = {
    "const", "static", "inline", "virtual", "extern", "constexpr", "consteval", "constinit",
    "unsigned", "signed", "long", "short", "mutable", "explicit", "friend", "volatile",
    "register", "thread_local", "typename", "struct", "class", "enum", "union", "auto",
}
CPP_TRAILING = {"const", "override", "final", "noexcept", "volatile", "mutable", "throw"}


class CLikeParser:
    def __init__(self, text, language, nodes):
        self.text = text
        self.lang = language
        self.js = language == "javascript"
        self.nodes = nodes
        toks = tokenize(text, language, keep_comments=True)
        self.toks = []
        for t in toks:
            if t.kind == COMMENT:
                nodes.add("comment", t.start, t.end)
            else:
                self.toks.append(t)
        self.n = len(self.toks)
        self.partner = [-1] * self.n
        stack = []
        for i, t in enumerate(self.toks):
            if t.kind != OP:
                continue
            if t.text in OPEN:
                stack.append(i)
            elif t.text in CLOSE:
                for k in range(len(stack) - 1, -1, -1):
                    if self.toks[stack[k]].text == CLOSE[t.text]:
                        j = stack[k]
                        del stack[k:]
                        self.partner[i] = j
                        self.partner[j] = i
                        break
        self.reserved = JS_RESERVED if self.js else CPP_RESERVED

    # -- helpers ----------------------------------------------------------
    def add(self, kind, a, b, definition=False):
        """Add node spanning tokens [a, b)."""
        if a < b <= self.n:
            self.nodes.add(kind, self.toks[a].start, self.toks[b - 1].end, definition)

    def tx(self, i):
        return self.toks[i].text if i < self.n else None

    def is_op(self, i, text):
        return i < self.n and self.toks[i].kind == OP and self.toks[i].text == text

    def is_kw(self, i, text):
        return i < self.n and self.toks[i].kind == IDENT and self.toks[i].text == text

    def close_of(self, i, end):
        p = self.partner[i]
        if p < 0 or p >= end:
            return None
        return p

    def newline_between(self, a, b):
        return "\n" in self.text[self.toks[a].end:self.toks[b].start]

    def asi_break(self, j):
        """JS: does a statement end between tokens j-1 and j?"""
        if not self.newline_between(j - 1, j):
            return False
        prev, nxt = self.toks[j - 1], self.toks[j]
        prev_ok = (prev.kind in (NUMBER, STRING)
                   or (prev.kind == IDENT and prev.text not in ("typeof", "new", "delete", "void",
                                                                "in", "instanceof", "of"))
                   or (prev.kind == OP and prev.text in (")", "]", "}", "++", "--")))
        if not prev_ok:
            return False
        if nxt.kind == IDENT:
            return nxt.text not in ("instanceof", "in", "of")
        if nxt.kind in (NUMBER, STRING):
            return True
        return nxt.text in ("{", "!", "~", "++", "--", "#", "@")

    def split_commas(self, a, b):
        chunks = []
        i = a
        start = a
        while i < b:
            t = self.toks[i]
            if t.kind == OP and t.text in OPEN:
                p = self.partner[i]
                i = p + 1 if 0 <= p < b else i + 1
                continue
            if t.kind == OP and t.text == ",":
                chunks.append((start, i))
                start = i + 1
            i += 1
        if start < b:
            chunks.append((start, b))
        return chunks

    def scan_simple(self, i, end):
        """End (exclusive) of a simple statement starting at i."""
        j = i
        while j < end:
            t = self.toks[j]
            if j > i and self.js and self.asi_break(j):
                return j
            if t.kind == OP:
                if t.text in OPEN:
                    p = self.partner[j]
                    j = p + 1 if 0 <= p < end else j + 1
                    continue
                if t.text == ";":
                    return j + 1
                if t.text in CLOSE:
                    return j
            j += 1
        return j

    def skip_angles(self, i, end):
        """Given toks[i] == '<', return index after the matching '>'."""
        depth = 0
        j = i
        while j < end:
            t = self.toks[j].text
            if self.toks[j].kind == OP:
                if t == "<":
                    depth += 1
                elif t == ">":
                    depth -= 1
                elif t == ">>":
                    depth -= 2
                elif t in ("(", "[", "{"):
                    p = self.partner[j]
                    if p < 0 or p >= end:
                        return None
                    j = p + 1
                    continue
                elif t in (";", ")", "]", "}"):
                    return None
                if depth <= 0:
                    return j + 1
            j += 1
        return None

    # -- statements ---------------------------------------------------------
    def run(self):
        self.statements(0, self.n, None)

    def statements(self, i, end, ctx):
        while i < end:
            j = self.statement(i, end, ctx)
            if j <= i:
                j = i + 1
            i = j

    def block(self, i, end, ctx=None):
        p = self.close_of(i, end)
        if p is None:
            self.statements(i + 1, end, ctx)
            return end
        self.add("block", i, p + 1)
        self.statements(i + 1, p, ctx)
        return p + 1

    def body_statement(self, i, end):
        if i >= end:
            return end
        return self.statement(i, end, None)

    def paren_expr(self, i, end):
        """Parse '( ... )' starting at i; returns index after ')'."""
        if not self.is_op(i, "("):
            return i
        p = self.close_of(i, end)
        if p is None:
            return i + 1
        self.expr_list(i + 1, p)
        return p + 1

    def statement(self, i, end, ctx):
        t = self.toks[i]
        tx = t.text
        if t.kind == OP:
            if tx == "{":
                return self.block(i, end)
            if tx == ";":
                return i + 1
            if tx in CLOSE:
                return i + 1
            if tx == "#" and not self.js:
                return self.preprocessor(i, end)
            if tx == "@" and self.js:
                # decorator
                j = i + 1
                while j < end and (self.toks[j].kind == IDENT or self.is_op(j, ".")):
                    j += 1
                if self.is_op(j, "("):
                    p = self.close_of(j, end)
                    j = p + 1 if p is not None else j + 1
                self.add("decorator", i, j)
                return j
            if tx == "[" and self.is_op(i + 1, "[") and not self.js:
                p = self.close_of(i, end)
                if p is not None:
                    self.add("attribute", i, p + 1)
                    return p + 1
        if t.kind == IDENT:
            handler = getattr(self, "stmt_" + tx, None)
            if handler is not None and tx in self.reserved | {"interface"}:
                r = handler(i, end, ctx)
                if r is not None:
                    return r
            if (t.kind == IDENT and self.is_op(i + 1, ":") and tx not in self.reserved
                    and ctx != "class"):
                # label
                return self.statement(i + 2, end, ctx) if i + 2 < end else i + 2
            if self.js and tx == "async" and self.is_kw(i + 1, "function"):
                return self.stmt_function(i + 1, end, ctx, start=i)
        if ctx == "class" and self.js:
            return self.js_class_member(i, end)
        if not self.js:
            r = self.cpp_declaration(i, end, ctx)
            if r is not None:
                return r
        return self.expression_statement(i, end)

    def expression_statement(self, i, end):
        j = self.scan_simple(i, end)
        stop = j - 1 if j > i and self.is_op(j - 1, ";") else j
        self.expr_list(i, stop)
        self.add("statement", i, j)
        return j

    def simple_kw(self, kind, i, end):
        j = self.scan_simple(i + 1, end) if i + 1 < end and not (
            self.js and self.asi_break(i + 1)) and not self.is_op(i + 1, "}") else i + 1
        if i + 1 < end and self.is_op(i + 1, ";") and j == i + 1:
            j = i + 2
        stop = j - 1 if self.is_op(j - 1, ";") and j - 1 > i else j
        self.expr_list(i + 1, stop)
        self.add(kind, i, j)
        self.add("statement", i, j)
        return j

    def stmt_return(self, i, end, ctx):
        return self.simple_kw("return_statement", i, end)

    def stmt_co_return(self, i, end, ctx):
        return self.simple_kw("return_statement", i, end)

    def stmt_throw(self, i, end, ctx):
        return self.simple_kw("throw_statement", i, end)

    def stmt_break(self, i, end, ctx):
        return self.simple_kw("break_statement", i, end)

    def stmt_continue(self, i, end, ctx):
        return self.simple_kw("continue_statement", i, end)

    def stmt_goto(self, i, end, ctx):
        return self.simple_kw("statement", i, end)

    def stmt_debugger(self, i, end, ctx):
        return self.simple_kw("statement", i, end)

    def stmt_if(self, i, end, ctx):
        j = i + 1
        if self.is_kw(j, "constexpr"):
            j += 1
        j = self.paren_expr(j, end)
        j = self.body_statement(j, end)
        if j < end and self.is_kw(j, "else"):
            k = self.body_statement(j + 1, end)
            self.add("else_clause", j, k)
            j = k
        self.add("if_statement", i, j)
        self.add("statement", i, j)
        return j

    def for_header(self, i, end):
        if not self.is_op(i, "("):
            return i
        p = self.close_of(i, end)
        if p is None:
            return i + 1
        parts = []
        start = i + 1
        k = i + 1
        while k < p:
            if self.toks[k].kind == OP and self.toks[k].text in OPEN:
                q = self.partner[k]
                k = q + 1 if 0 <= q < p else k + 1
                continue
            if self.is_op(k, ";"):
                parts.append((start, k))
                start = k + 1
            k += 1
        parts.append((start, p))
        for a, b in parts:
            if a >= b:
                continue
            if self.js and self.tx(a) in ("var", "let", "const"):
                self.js_declarators(a, b)
                continue
            if not self.js:
                r = self.cpp_declaration(a, b, None, header=True)
                if r is not None:
                    continue
            self.expr_list(a, b)
        return p + 1

    def stmt_for(self, i, end, ctx):
        j = i + 1
        if self.is_kw(j, "await"):
            j += 1
        j = self.for_header(j, end)
        j = self.body_statement(j, end)
        self.add("for_statement", i, j)
        self.add("statement", i, j)
        return j

    def stmt_while(self, i, end, ctx):
        j = self.paren_expr(i + 1, end)
        j = self.body_statement(j, end)
        self.add("while_statement", i, j)
        self.add("statement", i, j)
        return j

    def stmt_do(self, i, end, ctx):
        j = self.body_statement(i + 1, end)
        if self.is_kw(j, "while"):
            j = self.paren_expr(j + 1, end)
            if self.is_op(j, ";"):
                j += 1
        self.add("do_while_statement", i, j)
        self.add("statement", i, j)
        return j

    def stmt_switch(self, i, end, ctx):
        j = self.paren_expr(i + 1, end)
        if self.is_op(j, "{"):
            p = self.close_of(j, end)
            inner_end = p if p is not None else end
            self.switch_body(j + 1, inner_end)
            j = inner_end + 1 if p is not None else end
        self.add("switch_statement", i, j)
        self.add("statement", i, j)
        return j

    def switch_body(self, i, end):
        while i < end:
            if self.is_kw(i, "case") or self.is_kw(i, "default"):
                start = i
                k = i + 1
                # find ':' at depth 0
                while k < end and not self.is_op(k, ":"):
                    if self.toks[k].kind == OP and self.toks[k].text in OPEN:
                        q = self.partner[k]
                        k = q + 1 if 0 <= q < end else k + 1
                        continue
                    k += 1
                if self.is_kw(i, "case"):
                    self.expr_list(i + 1, k)
                k += 1
                while k < end and not (self.is_kw(k, "case") or self.is_kw(k, "default")):
                    nk = self.statement(k, end, None)
                    k = nk if nk > k else k + 1
                self.add("case_clause", start, min(k, end))
                i = k
            else:
                nk = self.statement(i, end, None)
                i = nk if nk > i else i + 1

    def stmt_try(self, i, end, ctx):
        j = i + 1
        if self.is_op(j, "{"):
            j = self.block(j, end)
        while self.is_kw(j, "catch"):
            s = j
            j += 1
            if self.is_op(j, "("):
                p = self.close_of(j, end)
                if p is not None:
                    if self.js:
                        self.add("parameter", j + 1, p)
                    else:
                        self.parameters(j, p)
                    j = p + 1
            if self.is_op(j, "{"):
                j = self.block(j, end)
            self.add("catch_clause", s, j)
        if self.js and self.is_kw(j, "finally"):
            s = j
            j += 1
            if self.is_op(j, "{"):
                j = self.block(j, end)
            self.add("finally_clause", s, j)
        self.add("try_statement", i, j)
        self.add("statement", i, j)
        return j

    def stmt_else(self, i, end, ctx):
        return self.body_statement(i + 1, end)

    # JS declarations
    def js_declarators(self, i, end):
        j = i + 1
        while j < end:
            t = self.toks[j]
            if t.kind == OP and t.text in ("{", "["):
                p = self.close_of(j, end)
                j = p + 1 if p is not None else j + 1
            elif t.kind == IDENT:
                self.add("identifier", j, j + 1)
                j += 1
            else:
                break
            if self.is_op(j, "="):
                j = self.expr(j + 1, end)
            if self.is_op(j, ","):
                j += 1
                continue
            break

    def stmt_var(self, i, end, ctx):
        if not self.js:
            return None
        j = self.scan_simple(i, end)
        stop = j - 1 if self.is_op(j - 1, ";") else j
        self.js_declarators(i, stop)
        self.add("variable_declaration", i, j)
        if self.tx(i) == "const":
            self.add("constant_declaration", i, j)
        self.add("statement", i, j)
        return j

    def stmt_let(self, i, end, ctx):
        if not self.js or not (i + 1 < end and (self.toks[i + 1].kind == IDENT
                                                or self.tx(i + 1) in ("[", "{"))):
            return None
        return self.stmt_var(i, end, ctx)

    def stmt_const(self, i, end, ctx):
        if self.js:
            return self.stmt_var(i, end, ctx)
        return None

    def function_rest(self, j, end):
        """At '(' of a parameter list: parse params and body; return end index."""
        if not self.is_op(j, "("):
            return j
        p = self.close_of(j, end)
        if p is None:
            return j + 1
        self.parameters(j, p)
        k = p + 1
        if self.is_op(k, "{"):
            return self.block(k, end)
        return k

    def stmt_function(self, i, end, ctx, start=None):
        if not self.js:
            return None
        s = i if start is None else start
        j = i + 1
        if self.is_op(j, "*"):
            j += 1
        if j < end and self.toks[j].kind == IDENT:
            self.add("identifier", j, j + 1)
            j += 1
        if not self.is_op(j, "("):
            return None
        j = self.function_rest(j, end)
        self.add("function_declaration", s, j, True)
        self.add("statement", s, j)
        return j

    def stmt_async(self, i, end, ctx):
        if self.js and self.is_kw(i + 1, "function"):
            return self.stmt_function(i + 1, end, ctx, start=i)
        return None

    def class_like(self, i, end, kind, ctx):
        j = i + 1
        if not self.js and self.tx(j) in ("class", "struct") and kind == "enum_declaration":
            j += 1
        # find '{' before ';' at depth 0
        k = j
        while k < end:
            t = self.toks[k]
            if t.kind == OP and t.text == "{":
                break
            if t.kind == OP and t.text in (";", "(", ")", "=", "}"):
                return None
            if self.js and t.kind == OP and t.text in OPEN:
                q = self.partner[k]
                k = q + 1 if 0 <= q < end else k + 1
                continue
            k += 1
        if k >= end:
            return None
        heritage = k
        if self.js:
            # parse `extends` expression
            for m in range(j, heritage):
                if self.is_kw(m, "extends"):
                    self.expr(m + 1, heritage)
                    break
        p = self.close_of(k, end)
        body_end = p if p is not None else end
        if kind == "enum_declaration":
            for a, b in self.split_commas(k + 1, body_end):
                if a < b:
                    self.add("identifier", a, a + 1)
                    if self.is_op(a + 1, "="):
                        self.expr(a + 2, b)
        else:
            self.statements(k + 1, body_end, "class")
        j = body_end + 1 if p is not None else end
        if not self.js and self.is_op(j, ";"):
            j += 1
        self.add(kind, i, j, True)
        self.add("statement", i, j)
        return j

    def stmt_class(self, i, end, ctx):
        return self.class_like(i, end, "class_declaration", ctx)

    def stmt_struct(self, i, end, ctx):
        return self.class_like(i, end, "struct_declaration", ctx)

    def stmt_union(self, i, end, ctx):
        return self.class_like(i, end, "struct_declaration", ctx)

    def stmt_enum(self, i, end, ctx):
        return self.class_like(i, end, "enum_declaration", ctx)

    def stmt_interface(self, i, end, ctx):
        return None

    def stmt_namespace(self, i, end, ctx):
        if self.js:
            return None
        j = i + 1
        while j < end and (self.toks[j].kind == IDENT or self.is_op(j, "::")):
            j += 1
        if self.is_op(j, "{"):
            p = self.close_of(j, end)
            body_end = p if p is not None else end
            self.statements(j + 1, body_end, None)
            j = body_end + 1 if p is not None else end
            self.add("namespace", i, j)
            self.add("statement", i, j)
            return j
        return None

    def stmt_template(self, i, end, ctx):
        if self.js or not self.is_op(i + 1, "<"):
            return None
        j = self.skip_angles(i + 1, end)
        if j is None:
            return None
        self.parameters_range(i + 2, j - 1)
        return self.statement(j, end, ctx) if j < end else j

    def stmt_using(self, i, end, ctx):
        if self.js:
            return None
        j = self.scan_simple(i, end)
        if self.is_kw(i + 1, "namespace"):
            self.add("import", i, j)
        else:
            self.add("type_declaration", i, j)
        self.add("statement", i, j)
        return j

    def stmt_typedef(self, i, end, ctx):
        if self.js:
            return None
        j = self.scan_simple(i, end)
        self.add("type_declaration", i, j)
        self.add("statement", i, j)
        return j

    def access(self, i, end, ctx):
        if self.js:
            return None
        self.add("access_modifier", i, i + 1)
        if self.is_op(i + 1, ":"):
            return i + 2
        return i + 1

    stmt_public = access
    stmt_private = access
    stmt_protected = access

    def stmt_import(self, i, end, ctx):
        if not self.js or self.is_op(i + 1, "(") or self.is_op(i + 1, "."):
            return None
        j = self.scan_simple(i, end)
        self.add("import", i, j)
        self.add("statement", i, j)
        return j

    def stmt_export(self, i, end, ctx):
        if not self.js:
            return None
        j = i + 1
        if self.is_kw(j, "default"):
            j += 1
        if j >= end:
            return j
        if self.is_op(j, "{") or self.is_op(j, "*"):
            k = self.scan_simple(j, end)
        else:
            k = self.statement(j, end, None)
        self.add("export", i, k)
        self.add("statement", i, k)
        return k

    def preprocessor(self, i, end):
        line_end = self.text.find("\n", self.toks[i].start)
        while line_end != -1 and self.text[:line_end].rstrip("\r").endswith("\\"):
            line_end = self.text.find("\n", line_end + 1)
        if line_end == -1:
            line_end = len(self.text)
        j = i + 1
        while j < end and self.toks[j].start < line_end:
            j += 1
        if self.is_kw(i + 1, "include") or self.is_kw(i + 1, "import"):
            self.add("import", i, j)
        return j

    # JS class members
    def js_class_member(self, i, end):
        j = i
        while j < end and self.tx(j) in ("static", "async", "get", "set", "*", "#") and not (
                self.is_op(j + 1, "(") or self.is_op(j + 1, "=")):
            j += 1
        if j >= end:
            return end
        t = self.toks[j]
        if t.kind == OP and t.text == "[":
            p = self.close_of(j, end)
            name_end = p + 1 if p is not None else j + 1
        elif t.kind in (IDENT, STRING, NUMBER):
            name_end = j + 1
        elif t.kind == OP and t.text == "{":
            # static initialisation block
            return self.block(j, end)
        else:
            return self.expression_statement(i, end)
        if self.is_op(name_end, "("):
            k = self.function_rest(name_end, end)
            self.add("method_declaration", i, k, True)
            return k
        k = self.scan_simple(i, end)
        stop = k - 1 if self.is_op(k - 1, ";") else k
        if self.is_op(name_end, "="):
            self.expr(name_end + 1, stop)
        self.add("field_declaration", i, k)
        return k

    # parameters
    def parameters(self, open_i, close_i):
        self.parameters_range(open_i + 1, close_i)

    def parameters_range(self, a, b):
        for s, e in self.split_commas(a, b):
            if s >= e:
                continue
            self.add("parameter", s, e)
            # default value
            for k in range(s, e):
                if self.is_op(k, "="):
                    self.expr(k + 1, e)
                    if not self.js:
                        self.cpp_type(s, k)
                    break
            else:
                if not self.js:
                    self.cpp_type(s, e)

    # C++ declarations ---------------------------------------------------
    def cpp_type_end(self, i, end):
        """Parse a type at i; return index after it or None."""
        j = i
        saw_qual = False
        while j < end and self.toks[j].kind == IDENT and self.toks[j].text in CPP_QUALIFIERS:
            j += 1
            saw_qual = True
        if j > i and self.toks[j - 1].text == "auto":
            while j < end and self.tx(j) in ("*", "&", "&&", "const"):
                j += 1
            return j
        if j < end and self.is_op(j, "::"):
            j += 1
        if j >= end or self.toks[j].kind != IDENT or (
                self.toks[j].text in CPP_RESERVED and self.toks[j].text not in (
                    "void", "int", "char", "bool", "float", "double", "auto", "long",
                    "short", "unsigned", "signed", "decltype")):
            return j if saw_qual and j > i else None
        if self.tx(j) == "decltype" and self.is_op(j + 1, "("):
            p = self.close_of(j + 1, end)
            if p is None:
                return None
            j = p + 1
        else:
            j += 1
        while True:
            if self.is_op(j, "<"):
                k = self.skip_angles(j, end)
                if k is None:
                    return None
                j = k
            if self.is_op(j, "::") and j + 1 < end and self.toks[j + 1].kind == IDENT:
                j += 2
                continue
            break
        while j < end and self.tx(j) in ("int", "long", "short", "char", "double"):
            j += 1
        while j < end and (self.tx(j) in ("*", "&", "&&", "const", "volatile")):
            j += 1
        return j

    def cpp_type(self, a, b):
        """Record type nodes inside a parameter/declaration prefix."""
        j = self.cpp_type_end(a, b)
        if j is None:
            return
        k = a
        while k < j and self.tx(k) in CPP_QUALIFIERS and self.tx(k) not in (
                "unsigned", "signed", "long", "short", "auto"):
            k += 1
        end = j
        while end > k and self.tx(end - 1) in ("*", "&", "&&", "const", "volatile"):
            end -= 1
        if k < end:
            self.add("type", k, end)
            for m in range(k, end):
                if self.is_op(m, "<"):
                    self.add("generic_type", k, end)
                    break

    def cpp_declaration(self, i, end, ctx, header=False):
        t = self.toks[i]
        # constructor / destructor / qualified function definition: Name(::Name)* ( ... ) {
        j = i
        if self.is_op(j, "~"):
            j += 1
        if j < end and self.toks[j].kind == IDENT and self.toks[j].text not in CPP_RESERVED:
            k = j + 1
            while self.is_op(k, "::") and k + 1 < end and self.toks[k + 1].kind in (IDENT, OP):
                if self.is_op(k + 1, "~"):
                    k += 3
                else:
                    k += 2
            if self.is_op(k, "("):
                p = self.close_of(k, end)
                if p is not None:
                    r = self.cpp_function_tail(i, k, p, end, ctx, header)
                    if r is not None:
                        return r
        if t.kind != IDENT:
            return None
        tend = self.cpp_type_end(i, end)
        if tend is None or tend >= end:
            return None
        d = tend
        if self.is_op(d, "("):
            # function pointer or ctor-like; not handled
            return None
        if self.is_op(d, "::"):
            d += 1
        if self.toks[d].kind != IDENT or self.toks[d].text in CPP_RESERVED and self.toks[d].text != "operator":
            return None
        name_start = d
        if self.tx(d) == "operator":
            d += 1
            while d < end and not self.is_op(d, "("):
                d += 1
            if self.is_op(d, "(") and self.is_op(d + 1, ")") and self.is_op(d + 2, "("):
                d += 2
        else:
            d += 1
            while self.is_op(d, "::") and d + 1 < end and self.toks[d + 1].kind == IDENT:
                d += 2
        if self.is_op(d, "("):
            p = self.close_of(d, end)
            if p is not None:
                r = self.cpp_function_tail(i, d, p, end, ctx, header, type_end=tend)
                if r is not None:
                    return r
        if d < end and self.tx(d) not in ("=", ";", ",", "[", "{", ":", ")") and not header:
            return None
        if header and d < end and self.tx(d) not in ("=", ",", "[", "{", ":"):
            if d != end:
                return None
        # variable declaration
        self.cpp_type(i, tend)
        j = self.scan_simple(i, end) if not header else end
        stop = j - 1 if self.is_op(j - 1, ";") else j
        for a, b in self.split_commas(name_start, stop):
            k = a
            while k < b and self.tx(k) in ("*", "&", "&&"):
                k += 1
            if k < b and self.toks[k].kind == IDENT:
                self.add("identifier", k, k + 1)
            for m in range(k, b):
                tm = self.toks[m]
                if tm.kind == OP and tm.text in ("=", ":"):
                    self.expr_list(m + 1, b)
                    break
                if tm.kind == OP and tm.text in ("{", "(", "["):
                    q = self.close_of(m, b)
                    if q is not None:
                        self.expr_list(m + 1, q)
                    break
        kind = "field_declaration" if ctx == "class" else "variable_declaration"
        self.add(kind, i, j)
        if kind == "variable_declaration" and any(
                self.tx(m) in ("const", "constexpr") for m in range(i, tend)):
            self.add("constant_declaration", i, j)
        if not header:
            self.add("statement", i, j)
        return j

    def cpp_function_tail(self, start, open_i, close_i, end, ctx, header, type_end=None):
        k = close_i + 1
        while k < end:
            tx = self.tx(k)
            if tx in CPP_TRAILING or tx in ("&", "&&"):
                k += 1
                if self.is_op(k, "("):
                    q = self.close_of(k, end)
                    k = q + 1 if q is not None else k + 1
                continue
            if tx == "->":
                k += 1
                tend = self.cpp_type_end(k, end)
                if tend is None:
                    return None
                k = tend
                continue
            break
        if k >= end:
            return None
        tx = self.tx(k)
        body = None
        if tx == ":" and not header:
            # constructor initialiser list
            m = k + 1
            while m < end and not self.is_op(m, "{") and not self.is_op(m, ";"):
                if self.toks[m].kind == OP and self.toks[m].text in ("(",):
                    q = self.close_of(m, end)
                    if q is None:
                        return None
                    self.expr_list(m + 1, q)
                    m = q + 1
                    continue
                if self.is_op(m, "{") or self.is_op(m, "}"):
                    break
                m += 1
            if not self.is_op(m, "{"):
                return None
            body = m
        elif tx == "{":
            if type_end is None and ctx != "class" and not any(
                    self.is_op(m, "::") for m in range(start, open_i)):
                # e.g. `foo(x) {` in a function body – a call followed by a block? Treat as
                # function definition only at top level with a qualified name.
                pass
            body = k
        elif tx == ";" or (tx == "=" and self.tx(k + 1) in ("0", "default", "delete")):
            if type_end is None and ctx != "class":
                return None
            j = self.scan_simple(k, end)
            self.parameters(open_i, close_i)
            if type_end is not None:
                self.cpp_type(start, type_end)
            kind = "method_declaration" if ctx == "class" else "declaration"
            self.add(kind, start, j)
            self.add("statement", start, j)
            return j
        else:
            return None
        if type_end is None and ctx is None and not any(
                self.is_op(m, "::") for m in range(start, open_i)):
            return None
        self.parameters(open_i, close_i)
        if type_end is not None:
            self.cpp_type(start, type_end)
        j = self.block(body, end)
        is_method = ctx == "class" or any(self.is_op(m, "::") for m in range(start, open_i))
        kind = "method_declaration" if is_method else "function_declaration"
        self.add(kind, start, j, True)
        self.add("statement", start, j)
        return j

    # -- expressions --------------------------------------------------------
    def expr_list(self, a, b):
        i = a
        while i < b:
            if self.is_op(i, ","):
                i += 1
                continue
            j = self.expr(i, b)
            if j <= i:
                t = self.toks[i]
                if t.kind == OP and t.text in OPEN:
                    p = self.close_of(i, b)
                    if p is not None:
                        if t.text == "{":
                            self.statements(i + 1, p, None)
                        else:
                            self.expr_list(i + 1, p)
                        j = p + 1
                    else:
                        j = i + 1
                else:
                    if t.kind == OP and t.text in OPERATOR_TOKENS:
                        self.add("operator", i, i + 1)
                    j = i + 1
            i = j

    def expr(self, i, end, minp=1):
        if i >= end:
            return i
        start = i
        j = self.unary(i, end)
        if j == i:
            return i
        while j < end:
            t = self.toks[j]
            tx = t.text
            if t.kind == OP or (t.kind == IDENT and tx in ("instanceof", "in")):
                if t.kind == OP and tx in ASSIGN_OPS:
                    if minp > 1:
                        break
                    k = self.expr(j + 1, end, 1)
                    if k == j + 1:
                        break
                    self.add("operator", j, j + 1)
                    self.add("assignment_expression", start, k)
                    j = k
                    continue
                if tx == "?" and t.kind == OP:
                    if minp > 2:
                        break
                    k = self.expr(j + 1, end, 1)
                    if k < end and self.is_op(k, ":"):
                        m = self.expr(k + 1, end, 1)
                        if m > k + 1:
                            self.add("operator", j, j + 1)
                            self.add("conditional_expression", start, m)
                            j = m
                            continue
                    break
                p = BIN_PREC.get(tx)
                if p is None or p < minp:
                    break
                k = self.expr(j + 1, end, p if tx == "**" else p + 1)
                if k == j + 1:
                    break
                if t.kind == OP:
                    self.add("operator", j, j + 1)
                self.add("binary_expression", start, k)
                j = k
                continue
            break
        return j

    def unary(self, i, end):
        t = self.toks[i]
        tx = t.text
        if (t.kind == OP and tx in PREFIX_OPS) or (t.kind == IDENT and tx in PREFIX_KW[self.lang]):
            if t.kind == IDENT and tx == "sizeof" and self.is_op(i + 1, "("):
                p = self.close_of(i + 1, end)
                if p is not None:
                    self.expr_list(i + 2, p)
                    self.add("unary_expression", i, p + 1)
                    return p + 1
            k = self.unary(i + 1, end) if i + 1 < end else i + 1
            if k == i + 1:
                return i
            if t.kind == OP:
                self.add("operator", i, i + 1)
            self.add("unary_expression", i, k)
            return k
        if t.kind == OP and tx == "...":
            return self.unary(i + 1, end) if i + 1 < end else i + 1
        if t.kind == IDENT and tx == "new":
            j = i + 1
            if self.is_op(j, "("):
                # placement new
                p = self.close_of(j, end)
                j = p + 1 if p is not None else j + 1
            if j < end and self.toks[j].kind == IDENT and not self.js:
                tend = self.cpp_type_end(j, end)
                if tend is not None:
                    j = tend
                    if self.is_op(j, "(") or self.is_op(j, "{"):
                        p = self.close_of(j, end)
                        if p is not None:
                            self.expr_list(j + 1, p)
                            j = p + 1
                    elif self.is_op(j, "["):
                        p = self.close_of(j, end)
                        if p is not None:
                            self.expr_list(j + 1, p)
                            j = p + 1
                    return self.postfix_ops(i, j, end)
            k = self.postfix(j, end) if j < end else j
            return k if k > j else i
        if t.kind == IDENT and tx == "delete" and not self.js:
            j = i + 1
            if self.is_op(j, "[") and self.is_op(j + 1, "]"):
                j += 2
            k = self.unary(j, end) if j < end else j
            return k if k > j else i
        return self.postfix(i, end)

    def postfix(self, i, end):
        j = self.primary(i, end)
        if j == i:
            return i
        return self.postfix_ops(i, j, end)

    def postfix_ops(self, i, j, end):
        while j < end:
            t = self.toks[j]
            tx = t.text
            if t.kind == OP and tx == "(":
                p = self.close_of(j, end)
                if p is None:
                    break
                for a, b in self.split_commas(j + 1, p):
                    if a < b:
                        self.add("argument", a, b)
                        self.expr_list(a, b)
                self.add("call_expression", i, p + 1)
                j = p + 1
                continue
            if t.kind == OP and tx in (".", "?.", "->") and j + 1 < end:
                nxt = self.toks[j + 1]
                if nxt.kind == IDENT:
                    self.add("member_expression", i, j + 2)
                    j += 2
                    continue
                if self.js and nxt.kind == OP and nxt.text == "#" and j + 2 < end:
                    self.add("member_expression", i, j + 3)
                    j += 3
                    continue
                if tx == "?." and nxt.kind == OP and nxt.text in ("(", "["):
                    j += 1
                    continue
                break
            if t.kind == OP and tx == "::" and j + 1 < end and self.toks[j + 1].kind == IDENT:
                j += 2
                continue
            if t.kind == OP and tx == "[":
                p = self.close_of(j, end)
                if p is None:
                    break
                self.expr_list(j + 1, p)
                self.add("subscript_expression", i, p + 1)
                j = p + 1
                continue
            if t.kind == OP and tx in ("++", "--") and not self.newline_between(j - 1, j):
                self.add("operator", j, j + 1)
                self.add("unary_expression", i, j + 1)
                j += 1
                continue
            if self.js and t.kind == STRING and tx.startswith("`"):
                self.add("call_expression", i, j + 1)
                j += 1
                continue
            if (not self.js and t.kind == OP and tx == "<"
                    and self.toks[j - 1].kind == IDENT):
                # template arguments: `foo<int>(x)` / `std::vector<int>{}`
                k = self.skip_angles(j, end)
                if k is not None and k < end and self.tx(k) in ("(", "{", "::"):
                    j = k
                    continue
            if not self.js and t.kind == OP and tx == "{" and self.toks[j - 1].kind == IDENT:
                p = self.close_of(j, end)
                if p is not None:
                    self.expr_list(j + 1, p)
                    j = p + 1
                    continue
            break
        return j

    def arrow_body(self, k, end):
        if self.is_op(k, "{"):
            return self.block(k, end)
        return self.expr(k, end, 1) if k < end else k

    def primary(self, i, end):
        t = self.toks[i]
        tx = t.text
        if t.kind == NUMBER:
            self.add("numeric_literal", i, i + 1)
            return i + 1
        if t.kind == STRING:
            if self.js and tx.startswith("/"):
                self.add("literal", i, i + 1)
            elif not self.js and tx.rstrip("'").endswith("'") and not tx.endswith('"'):
                self.add("literal", i, i + 1)
            else:
                j = i + 1
                if not self.js:
                    while j < end and self.toks[j].kind == STRING and self.toks[j].text.endswith('"'):
                        j += 1
                for m in range(i, j):
                    self.add("string_literal", m, m + 1)
                return j
            return i + 1
        if t.kind == IDENT:
            if tx in ("true", "false"):
                self.add("boolean_literal", i, i + 1)
                return i + 1
            if tx in ("null", "nullptr", "NULL") or (self.js and tx == "undefined"):
                self.add("null_literal", i, i + 1)
                return i + 1
            if tx in ("this", "super"):
                return i + 1
            if self.js and tx == "async":
                if self.is_kw(i + 1, "function") or (
                        i + 1 < end and (self.toks[i + 1].kind == IDENT or self.is_op(i + 1, "("))
                        and not self.newline_between(i, i + 1)):
                    k = self.primary(i + 1, end)
                    return k if k > i + 1 else i + 1
            if self.js and tx == "function":
                j = i + 1
                if self.is_op(j, "*"):
                    j += 1
                if j < end and self.toks[j].kind == IDENT:
                    j += 1
                return self.function_rest(j, end)
            if self.js and tx == "class":
                k = j = i + 1
                while k < end and not self.is_op(k, "{"):
                    k += 1
                if k < end:
                    for m in range(j, k):
                        if self.is_kw(m, "extends"):
                            self.expr(m + 1, k)
                    p = self.close_of(k, end)
                    if p is not None:
                        self.statements(k + 1, p, "class")
                        return p + 1
                return i
            if tx in self.reserved and tx not in ("operator", "decltype", "auto", "int", "char",
                                                  "bool", "float", "double", "void", "long",
                                                  "short", "unsigned", "signed"):
                return i
            if self.js and self.is_op(i + 1, "=>"):
                self.add("parameter", i, i + 1)
                self.add("identifier", i, i + 1)
                return self.arrow_body(i + 2, end)
            self.add("identifier", i, i + 1)
            return i + 1
        if t.kind == OP:
            if tx == "(":
                p = self.close_of(i, end)
                if p is None:
                    return i
                if self.js and self.is_op(p + 1, "=>"):
                    self.parameters(i, p)
                    return self.arrow_body(p + 2, end)
                self.expr_list(i + 1, p)
                return p + 1
            if tx == "[":
                p = self.close_of(i, end)
                if p is None:
                    return i
                if not self.js:
                    # lambda
                    k = p + 1
                    if self.is_op(k, "("):
                        q = self.close_of(k, end)
                        if q is None:
                            return i
                        self.parameters(k, q)
                        k = q + 1
                    while k < end and not self.is_op(k, "{") and not self.is_op(k, ";"):
                        k += 1
                    if self.is_op(k, "{"):
                        return self.block(k, end)
                    return i
                self.add("array_literal", i, p + 1)
                self.expr_list(i + 1, p)
                return p + 1
            if tx == "{":
                p = self.close_of(i, end)
                if p is None:
                    return i
                if self.js:
                    self.add("object_literal", i, p + 1)
                    self.object_body(i + 1, p)
                else:
                    self.expr_list(i + 1, p)
                return p + 1
            if tx == "::" and i + 1 < end and self.toks[i + 1].kind == IDENT:
                return self.primary(i + 1, end)
        return i

    def object_body(self, a, b):
        for s, e in self.split_commas(a, b):
            if s >= e:
                continue
            # find top-level ':'
            colon = None
            k = s
            while k < e:
                tk = self.toks[k]
                if tk.kind == OP and tk.text in OPEN:
                    q = self.partner[k]
                    k = q + 1 if 0 <= q < e else k + 1
                    continue
                if tk.kind == OP and tk.text == ":":
                    colon = k
                    break
                k += 1
            if colon is not None:
                if self.is_op(s, "["):
                    q = self.close_of(s, e)
                    if q is not None:
                        self.expr_list(s + 1, q)
                self.expr_list(colon + 1, e)
                continue
            m = s
            while m < e and self.tx(m) in ("async", "get", "set", "*", "static"):
                m += 1
            if m < e and (self.toks[m].kind in (IDENT, STRING, NUMBER)) and self.is_op(m + 1, "("):
                q = self.close_of(m + 1, e)
                if q is not None and self.is_op(q + 1, "{"):
                    self.function_rest(m + 1, e)
                    continue
            self.expr_list(s, e)
