"""Selector support for Rust, Java, Go and Haskell.

A lightweight, error-tolerant token-level analysis built on the shared lexer.
It recognises the common generic node types (comments, literals, identifiers,
calls, blocks, control-flow statements, declarations, imports, ...).
"""

from pattern_match import CLOSE, COMMENT, IDENT, NUMBER, OP, OPEN, STRING, tokenize

KEYWORDS = {
    "rust": {
        "as", "break", "const", "continue", "crate", "else", "enum", "extern", "false", "fn",
        "for", "if", "impl", "in", "let", "loop", "match", "mod", "move", "mut", "pub", "ref",
        "return", "self", "Self", "static", "struct", "super", "trait", "true", "type",
        "unsafe", "use", "where", "while", "async", "await", "dyn",
    },
    "java": {
        "abstract", "assert", "boolean", "break", "byte", "case", "catch", "char", "class",
        "const", "continue", "default", "do", "double", "else", "enum", "extends", "final",
        "finally", "float", "for", "goto", "if", "implements", "import", "instanceof", "int",
        "interface", "long", "native", "new", "package", "private", "protected", "public",
        "return", "short", "static", "strictfp", "super", "switch", "synchronized", "this",
        "throw", "throws", "transient", "try", "void", "volatile", "while", "true", "false",
        "null", "var", "record", "yield",
    },
    "go": {
        "break", "case", "chan", "const", "continue", "default", "defer", "else",
        "fallthrough", "for", "func", "go", "goto", "if", "import", "interface", "map",
        "package", "range", "return", "select", "struct", "switch", "type", "var", "true",
        "false", "nil",
    },
    "haskell": {
        "case", "class", "data", "default", "deriving", "do", "else", "foreign", "if",
        "import", "in", "infix", "infixl", "infixr", "instance", "let", "module", "newtype",
        "of", "then", "type", "where", "qualified", "hiding", "True", "False",
    },
}
BOOLEANS = {"true", "false", "True", "False"}
NULLS = {"rust": set(), "java": {"null"}, "go": {"nil"}, "haskell": set()}
JAVA_MODIFIERS = {
    "public", "private", "protected", "static", "final", "abstract", "synchronized",
    "native", "transient", "volatile", "strictfp", "default", "sealed",
}
NOT_DECL_BEFORE = {"return", "new", "throw", "else", "case", "yield", "assert", "await", "in"}


def find_extra_nodes(text, language, nodes):
    _Analyzer(text, language, nodes).run()


class _Analyzer:
    def __init__(self, text, language, nodes):
        self.text = text
        self.lang = language
        self.nodes = nodes
        self.toks = []
        for t in tokenize(text, language, keep_comments=True):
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
        self.kw = KEYWORDS[language]

    # -- helpers ------------------------------------------------------------
    def add(self, kind, a, b, definition=False):
        """Add a node spanning tokens [a, b)."""
        if 0 <= a < b <= self.n:
            self.nodes.add(kind, self.toks[a].start, self.toks[b - 1].end, definition)

    def tx(self, i):
        return self.toks[i].text if 0 <= i < self.n else None

    def is_op(self, i, text):
        return 0 <= i < self.n and self.toks[i].kind == OP and self.toks[i].text == text

    def is_ident(self, i):
        return 0 <= i < self.n and self.toks[i].kind == IDENT

    def is_name(self, i):
        return self.is_ident(i) and self.toks[i].text not in self.kw

    def newline_between(self, a, b):
        return "\n" in self.text[self.toks[a].end:self.toks[b].start]

    def go_asi(self, j):
        """Go: is a semicolon automatically inserted between tokens j-1 and j?"""
        if not self.newline_between(j - 1, j):
            return False
        prev = self.toks[j - 1]
        if prev.kind in (NUMBER, STRING):
            return True
        if prev.kind == IDENT:
            return prev.text not in KEYWORDS["go"] or prev.text in (
                "return", "break", "continue", "fallthrough", "true", "false", "nil")
        return prev.text in (")", "]", "}", "++", "--")

    def stmt_end(self, i):
        """Exclusive end of the simple statement starting at token i."""
        j = i + 1 if i < self.n else i
        while j < self.n:
            t = self.toks[j]
            if self.lang == "go" and self.go_asi(j):
                return j
            if t.kind == OP:
                if t.text in OPEN:
                    p = self.partner[j]
                    if p < 0:
                        return self.n
                    j = p + 1
                    continue
                if t.text == ";":
                    return j + 1
                if t.text in CLOSE:
                    return j
                if t.text == "," and self.lang == "rust":
                    return j
            j += 1
        return j

    def next_brace(self, i):
        """Index of the first depth-0 '{' at or after i (before ';' / a closer)."""
        j = i
        while j < self.n:
            t = self.toks[j]
            if t.kind == OP:
                if t.text == "{":
                    return j
                if t.text in ("(", "["):
                    p = self.partner[j]
                    if p < 0:
                        return None
                    j = p + 1
                    continue
                if t.text == ";" or t.text in CLOSE:
                    return None
            j += 1
        return None

    def block_end(self, i):
        """Given toks[i] == '{', exclusive end index of the block."""
        p = self.partner[i]
        return self.n if p < 0 else p + 1

    def body_end(self, i):
        """End of a construct whose body is the next brace block (or a statement)."""
        b = self.next_brace(i)
        if b is None:
            return self.stmt_end(i)
        return self.block_end(b)

    def decl_start(self, i):
        """Walk back over Java/Rust modifiers, annotations and attributes."""
        j = i
        while j > 0:
            p = self.toks[j - 1]
            if p.kind == IDENT and (p.text in JAVA_MODIFIERS or p.text in ("pub", "unsafe", "async", "extern", "const")):
                j -= 1
                continue
            if p.kind == OP and p.text == ")" and self.lang == "rust" and self.is_ident(self.partner[j - 1] - 1) \
                    and self.tx(self.partner[j - 1] - 1) == "pub":
                j = self.partner[j - 1] - 1
                continue
            if p.kind == OP and p.text in (")", "]"):
                q = self.partner[j - 1]
                if q < 0:
                    break
                if self.lang == "rust" and p.text == "]" and self.is_op(q - 1, "#"):
                    j = q - 1
                    continue
                if self.lang == "rust" and p.text == "]" and self.is_op(q - 1, "!") and self.is_op(q - 2, "#"):
                    j = q - 2
                    continue
                if self.lang == "java" and p.text == ")" and self.is_ident(q - 1) and self.is_op(q - 2, "@"):
                    j = q - 2
                    continue
                break
            if self.lang == "java" and p.kind == IDENT and self.is_op(j - 2, "@"):
                j -= 2
                continue
            break
        return j

    # -- driver -------------------------------------------------------------
    def run(self):
        self.tokens_pass()
        if self.lang == "haskell":
            self.haskell_pass()
        else:
            self.structure_pass()

    def tokens_pass(self):
        nulls = NULLS[self.lang]
        for i, t in enumerate(self.toks):
            if t.kind == STRING:
                if t.text.startswith("'") or t.text.startswith("b'"):
                    self.add("literal", i, i + 1)
                else:
                    self.add("string_literal", i, i + 1)
            elif t.kind == NUMBER:
                self.add("numeric_literal", i, i + 1)
            elif t.kind == IDENT:
                if t.text in BOOLEANS:
                    self.add("boolean_literal", i, i + 1)
                elif t.text in nulls:
                    self.add("null_literal", i, i + 1)
                elif t.text.startswith("'"):
                    continue  # Rust lifetime / label
                elif t.text not in self.kw:
                    self.add("identifier", i, i + 1)
            elif t.kind == OP and t.text in ("[", "{") and self.lang != "haskell":
                pass

    # -- C-like languages (Rust, Java, Go) ------------------------------------
    def structure_pass(self):
        toks = self.toks
        lang = self.lang
        for i, t in enumerate(toks):
            tx = t.text
            if t.kind == OP:
                if tx == "{":
                    prev = self.tx(i - 1)
                    if prev not in ("=", "(", ",", "[", ":") and not (
                            lang == "go" and self.is_ident(i - 1) and prev not in self.kw
                            and self.composite_literal(i)):
                        self.add("block", i, self.block_end(i))
                    else:
                        self.add("array_literal" if lang == "java" else "object_literal",
                                 i, self.block_end(i))
                elif tx == "(":
                    self.paren(i)
                elif tx == "@" and lang == "java" and self.is_ident(i + 1) and self.tx(i + 1) != "interface":
                    j = i + 2
                    while self.is_op(j, ".") and self.is_ident(j + 1):
                        j += 2
                    if self.is_op(j, "("):
                        j = self.block_end(j)
                    self.add("annotation", i, j)
                elif tx == "#" and lang == "rust" and (self.is_op(i + 1, "[") or (
                        self.is_op(i + 1, "!") and self.is_op(i + 2, "["))):
                    k = i + 1 if self.is_op(i + 1, "[") else i + 2
                    self.add("attribute", i, self.block_end(k))
                elif tx in (".", "::") and self.is_ident(i + 1) and not self.is_op(i - 1, "."):
                    self.member(i)
                elif tx == "[" and i > 0 and (self.is_name(i - 1) or self.tx(i - 1) in (")", "]")):
                    s = self.chain_start(i - 1)
                    self.add("subscript_expression", s, self.block_end(i))
                continue
            if t.kind != IDENT:
                continue
            handler = getattr(self, "kw_" + tx, None)
            if handler is not None and tx in self.kw | {"loop", "trait", "impl", "mod", "use"}:
                handler(i)

    def composite_literal(self, i):
        """Go: `T{...}` where T is a type name used as a composite literal."""
        j = i - 1
        while j > 0 and self.is_op(j - 1, ".") and self.is_ident(j - 2):
            j -= 2
        prev = self.tx(j - 1)
        return prev not in ("if", "for", "switch", "range", "func", "struct", "interface", "else", ")")

    def chain_start(self, i):
        """Start index of the postfix chain ending at token i."""
        j = i
        while True:
            t = self.toks[j]
            if t.kind == OP and t.text in (")", "]"):
                q = self.partner[j]
                if q <= 0:
                    return max(q, 0)
                if self.is_name(q - 1) or self.tx(q - 1) in (")", "]", "!", ">"):
                    j = q - 1
                    if self.is_op(j, "!") and self.is_name(j - 1):
                        j -= 1
                    continue
                return q
            if t.kind == OP and t.text == ">" and self.lang == "rust" and self.is_op(j - 1, "<"):
                j -= 1
                continue
            if j >= 2 and self.toks[j - 1].kind == OP and self.toks[j - 1].text in (".", "::") \
                    and (self.is_ident(j - 2) or self.tx(j - 2) in (")", "]", ">")):
                j -= 2
                continue
            return j

    def member(self, i):
        start = self.chain_start(i - 1) if i > 0 else i
        if start >= i:
            return
        self.add("member_expression", start, i + 2)

    def paren(self, i):
        close = self.partner[i]
        if close < 0 or i == 0:
            return
        prev = self.toks[i - 1]
        lang = self.lang
        callee_end = i - 1
        if lang == "rust" and prev.kind == OP and prev.text == "!" and self.is_name(i - 2):
            callee_end = i - 2
        elif lang == "rust" and prev.kind == OP and prev.text == ">" and self.is_op(i - 2, "<") is False:
            # turbofish `f::<T>(..)`
            k = i - 1
            depth = 0
            while k >= 0:
                if self.is_op(k, ">"):
                    depth += 1
                elif self.is_op(k, "<"):
                    depth -= 1
                    if depth == 0:
                        break
                k -= 1
            if k > 1 and self.is_op(k - 1, "::"):
                callee_end = k - 2
            else:
                return
        elif not (self.is_name(i - 1) or (prev.kind == OP and prev.text in (")", "]"))):
            if prev.kind == IDENT and prev.text in ("super", "this", "self", "Self"):
                pass
            else:
                return
        if self.is_declaration_paren(i, callee_end):
            if lang == "java":
                self.java_method(i, callee_end)
            return
        start = self.chain_start(callee_end)
        if self.is_op(start - 1, "@") or (self.is_op(start - 1, "[") and self.is_op(start - 2, "#")):
            return  # annotation / attribute arguments, not a call
        self.add("call_expression", start, close + 1)
        for a, b in self.split_commas(i + 1, close):
            self.add("argument", a, b)

    def is_declaration_paren(self, i, callee_end):
        lang = self.lang
        before = self.tx(callee_end - 1)
        if lang == "rust":
            return before == "fn" or (self.is_op(callee_end - 1, ">") and self.tx(self.decl_generic_start(callee_end - 1) - 1) == "fn")
        if lang == "go":
            if before == "func":
                return True
            # method: func (r T) name(...)
            if self.is_op(callee_end - 1, ")"):
                q = self.partner[callee_end - 1]
                return q > 0 and self.tx(q - 1) == "func"
            return False
        if lang == "java":
            prev2 = self.toks[callee_end - 1] if callee_end >= 1 else None
            if prev2 is None:
                return False
            if (self.is_name(i - 1) and self.is_op(self.partner[i] + 1, "{")
                    and self.chain_start(callee_end) == callee_end
                    and self.tx(callee_end - 1) not in ("new", ".", "->")):
                return True  # constructor declaration
            if prev2.kind == IDENT and prev2.text not in NOT_DECL_BEFORE and prev2.text not in ("this", "super"):
                return True
            if prev2.kind == OP and prev2.text in (">", "]") and self.is_name(i - 1):
                return self.java_method_like(i)
        return False

    def decl_generic_start(self, j):
        depth = 0
        while j >= 0:
            if self.is_op(j, ">"):
                depth += 1
            elif self.is_op(j, "<"):
                depth -= 1
                if depth == 0:
                    return j
            j -= 1
        return 0

    def java_method(self, i, name_i):
        """Java method/constructor declaration whose parameter list opens at i."""
        k = name_i
        while k > 0:
            p = self.toks[k - 1]
            if p.kind == IDENT and p.text not in JAVA_MODIFIERS and p.text not in ("class", "new"):
                k -= 1
            elif p.kind == OP and p.text in (".", "[", "]", "?", ","):
                k -= 1
            elif p.kind == OP and p.text in (">", ">>"):
                k = self.decl_generic_start(k - 1)
            else:
                break
        start = self.decl_start(k)
        close = self.partner[i]
        end = self.body_end(close + 1) if close + 1 < self.n else close + 1
        is_def = self.is_op(end - 1, "}")
        self.add("method_declaration", start, end, definition=is_def)
        self.add("function_declaration", start, end, definition=is_def)
        for a, b in self.split_commas(i + 1, close):
            self.add("parameter", a, b)

    def java_method_like(self, i):
        close = self.partner[i]
        nxt = self.tx(close + 1)
        return nxt in ("{", ";", "throws")

    def split_commas(self, a, b):
        chunks = []
        i = start = a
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

    # -- keyword handlers ---------------------------------------------------
    def simple(self, kind, i):
        j = self.stmt_end(i)
        self.add(kind, i, j)
        self.add("statement", i, j)

    def kw_return(self, i):
        self.simple("return_statement", i)

    def kw_throw(self, i):
        if self.lang == "java":
            self.simple("throw_statement", i)

    def kw_break(self, i):
        self.simple("break_statement", i)

    def kw_continue(self, i):
        self.simple("continue_statement", i)

    def kw_if(self, i):
        if self.tx(i - 1) == "else":
            return  # handled as part of the enclosing if
        self.add("if_statement", i, self.if_end(i))
        self.add("statement", i, self.if_end(i))

    def if_end(self, i):
        if self.lang == "java" and self.is_op(i + 1, "("):
            p = self.partner[i + 1]
            if p < 0:
                return self.n
            if self.is_op(p + 1, "{"):
                end = self.block_end(p + 1)
            else:
                end = self.stmt_end(p + 1) if p + 1 < self.n else p + 1
        else:
            end = self.body_end(i + 1)
        if self.tx(end) == "else":
            if self.tx(end + 1) == "if":
                else_end = self.if_end(end + 1)
                self.add("if_statement", end + 1, else_end)
            elif self.is_op(end + 1, "{"):
                else_end = self.block_end(end + 1)
            else:
                else_end = self.stmt_end(end + 1) if end + 1 < self.n else end + 1
            self.add("else_clause", end, else_end)
            return else_end
        return end

    def loop_kw(self, kind, i):
        if self.lang == "java" and self.is_op(i + 1, "("):
            p = self.partner[i + 1]
            if p < 0:
                return
            end = self.block_end(p + 1) if self.is_op(p + 1, "{") else self.stmt_end(p + 1)
        else:
            end = self.body_end(i + 1)
        if self.lang == "java" and kind == "while_statement" and self.is_op(i - 1, "}"):
            q = self.partner[i - 1]
            if q > 0 and self.tx(q - 1) == "do":
                return  # tail of a do-while
        self.add(kind, i, end)
        self.add("statement", i, end)

    def kw_for(self, i):
        if self.lang == "rust" and self.tx(i + 1) == "<":
            return  # higher-ranked trait bound `for<'a>`
        self.loop_kw("for_statement", i)

    def kw_while(self, i):
        self.loop_kw("while_statement", i)

    def kw_loop(self, i):
        if self.lang == "rust":
            self.loop_kw("while_statement", i)

    def kw_do(self, i):
        if self.lang != "java" or not self.is_op(i + 1, "{"):
            return
        end = self.block_end(i + 1)
        if self.tx(end) == "while":
            end = self.stmt_end(end)
        self.add("do_while_statement", i, end)
        self.add("statement", i, end)

    def kw_switch(self, i):
        self.loop_kw("switch_statement", i)
        if self.lang == "java" and self.is_op(i + 1, "("):
            p = self.partner[i + 1]
            if p > 0 and self.is_op(p + 1, "{"):
                self.case_clauses(p + 1)
        else:
            b = self.next_brace(i + 1)
            if b is not None:
                self.case_clauses(b)

    def kw_select(self, i):
        self.kw_switch(i)

    def kw_match(self, i):
        if self.lang == "rust":
            self.loop_kw("switch_statement", i)

    def case_clauses(self, b):
        close = self.partner[b]
        if close < 0:
            return
        starts = []
        j = b + 1
        while j < close:
            t = self.toks[j]
            if t.kind == OP and t.text in OPEN:
                p = self.partner[j]
                j = p + 1 if p > 0 else j + 1
                continue
            if t.kind == IDENT and t.text in ("case", "default"):
                starts.append(j)
            j += 1
        for k, s in enumerate(starts):
            e = starts[k + 1] if k + 1 < len(starts) else close
            self.add("case_clause", s, e)

    def kw_try(self, i):
        if self.lang != "java":
            return
        j = i + 1
        if self.is_op(j, "("):
            p = self.partner[j]
            j = p + 1 if p > 0 else j + 1
        if not self.is_op(j, "{"):
            return
        end = self.block_end(j)
        while self.tx(end) == "catch":
            k = end + 1
            if self.is_op(k, "("):
                p = self.partner[k]
                k = p + 1 if p > 0 else k + 1
            c_end = self.block_end(k) if self.is_op(k, "{") else k
            self.add("catch_clause", end, c_end)
            end = c_end
        if self.tx(end) == "finally" and self.is_op(end + 1, "{"):
            f_end = self.block_end(end + 1)
            self.add("finally_clause", end, f_end)
            end = f_end
        self.add("try_statement", i, end)
        self.add("statement", i, end)

    def kw_fn(self, i):
        if self.lang != "rust" or not self.is_name(i + 1):
            return
        end = self.body_end(i + 1)
        start = self.decl_start(i)
        self.add("function_declaration", start, end, definition=self.is_op(end - 1, "}"))
        self.params(i + 1)

    def kw_func(self, i):
        if self.lang != "go":
            return
        j = i + 1
        kind = "function_declaration"
        if self.is_op(j, "("):
            if not self.is_name(self.partner[j] + 1):
                return  # function literal / type
            self.params(j - 1)
            kind = "method_declaration"
            j = self.partner[j] + 1
        if not self.is_name(j):
            return
        end = self.body_end(j)
        self.add(kind, i, end, definition=self.is_op(end - 1, "}"))
        self.params(j)

    def params(self, name_i):
        """Add parameter nodes for the '(' following name (and optional generics)."""
        j = name_i + 1
        if self.is_op(j, "<") or self.is_op(j, "["):
            if self.is_op(j, "["):
                j = self.block_end(j)
            else:
                depth = 0
                while j < self.n:
                    if self.is_op(j, "<"):
                        depth += 1
                    elif self.is_op(j, ">"):
                        depth -= 1
                        if depth == 0:
                            j += 1
                            break
                    elif self.is_op(j, ">>"):
                        depth -= 2
                        if depth <= 0:
                            j += 1
                            break
                    j += 1
        if not self.is_op(j, "("):
            return
        p = self.partner[j]
        if p < 0:
            return
        for a, b in self.split_commas(j + 1, p):
            self.add("parameter", a, b)

    def type_like(self, kind, i):
        if not self.is_name(i + 1):
            return
        start = self.decl_start(i)
        end = self.body_end(i + 1)
        self.add(kind, start, end, definition=True)

    def kw_class(self, i):
        if self.lang == "java" and not self.is_op(i - 1, "."):
            self.type_like("class_declaration", i)

    def kw_record(self, i):
        if self.lang == "java":
            self.type_like("class_declaration", i)

    def kw_interface(self, i):
        if self.lang == "java":
            if self.is_op(i - 1, "@"):
                self.type_like("interface_declaration", i)
                return
            self.type_like("interface_declaration", i)

    def kw_enum(self, i):
        if self.lang in ("java", "rust"):
            self.type_like("enum_declaration", i)

    def kw_struct(self, i):
        if self.lang == "rust":
            self.type_like("struct_declaration", i)

    def kw_trait(self, i):
        if self.lang == "rust":
            self.type_like("interface_declaration", i)

    def kw_impl(self, i):
        if self.lang == "rust":
            start = self.decl_start(i)
            self.add("class_declaration", start, self.body_end(i + 1), definition=True)

    def kw_mod(self, i):
        if self.lang == "rust" and self.is_name(i + 1):
            self.add("module", self.decl_start(i), self.body_end(i + 1))
            self.add("namespace", self.decl_start(i), self.body_end(i + 1))

    def kw_type(self, i):
        if self.lang == "go":
            self.go_specs(i, self.go_type_spec)
        elif self.lang == "rust" and self.is_name(i + 1):
            self.add("type_declaration", self.decl_start(i), self.stmt_end(i))

    def go_type_spec(self, a, b, node_start=None):
        kind = "type_declaration"
        if self.is_name(a):
            k = a + 1
            if self.is_op(k, "["):
                k = self.block_end(k)
            if self.tx(k) == "=":
                k += 1
            if self.tx(k) == "struct":
                kind = "struct_declaration"
            elif self.tx(k) == "interface":
                kind = "interface_declaration"
        s0 = a if node_start is None else node_start
        self.add(kind, s0, b, definition=True)
        if kind != "type_declaration":
            self.add("type_declaration", s0, b, definition=True)

    def go_specs(self, i, spec):
        """Handle `kw spec` and `kw ( spec; spec )` forms in Go."""
        if self.is_op(i + 1, "("):
            end = self.block_end(i + 1)
            close = end - 1
            j = i + 2
            while j < close:
                e = j
                while e < close:
                    t = self.toks[e]
                    if e > j and self.go_asi(e):
                        break
                    if t.kind == OP and t.text in OPEN:
                        p = self.partner[e]
                        e = p + 1 if p > 0 else e + 1
                        continue
                    if t.kind == OP and t.text == ";":
                        break
                    e += 1
                if e > j:
                    spec(j, e)
                j = e + 1 if self.is_op(e, ";") else e
                if e == j and e < close and not self.is_op(e, ";"):
                    j += 1
            stmt_end = end
        else:
            stmt_end = self.stmt_end(i)
            if self.lang == "go" and i + 1 < stmt_end:
                e = stmt_end - 1 if self.is_op(stmt_end - 1, ";") else stmt_end
                if self.tx(i) == "type":
                    self.go_type_spec(i + 1, stmt_end, node_start=i)
                    return
                spec(i + 1, e)
        if self.tx(i) == "type" and self.is_op(i + 1, "("):
            return
        return stmt_end

    def kw_var(self, i):
        if self.lang == "go":
            end = self.go_specs(i, lambda a, b: None)
            self.add("variable_declaration", i, end if end else self.stmt_end(i))

    def kw_let(self, i):
        if self.lang == "rust" and not (self.tx(i - 1) in ("if", "while") or self.is_op(i - 1, "&&")):
            j = self.stmt_end(i)
            self.add("variable_declaration", i, j)
            self.add("statement", i, j)

    def kw_const(self, i):
        if self.lang == "go":
            end = self.go_specs(i, lambda a, b: None)
            self.add("constant_declaration", i, end if end else self.stmt_end(i))
        elif self.lang == "rust" and self.is_name(i + 1):
            self.add("constant_declaration", self.decl_start(i), self.stmt_end(i))

    def kw_static(self, i):
        if self.lang == "rust" and (self.is_name(i + 1) or self.tx(i + 1) == "mut"):
            self.add("variable_declaration", self.decl_start(i), self.stmt_end(i))

    def kw_import(self, i):
        if self.lang == "go":
            end = self.block_end(i + 1) if self.is_op(i + 1, "(") else self.stmt_end(i)
            self.add("import", i, end)
        elif self.lang == "java":
            self.add("import", i, self.stmt_end(i))

    def kw_use(self, i):
        if self.lang == "rust":
            self.add("import", self.decl_start(i), self.stmt_end(i))

    def kw_package(self, i):
        if self.lang in ("go", "java"):
            self.add("namespace", i, self.stmt_end(i))

    # -- Haskell --------------------------------------------------------------
    def haskell_pass(self):
        toks = self.toks
        # Line-oriented top-level declarations: a declaration extends until the
        # next token starting in column 1.
        line_start = {}
        for i, t in enumerate(toks):
            ls = self.text.rfind("\n", 0, t.start) + 1
            line_start[i] = (t.start == ls)
        tops = [i for i in range(self.n) if line_start[i]]
        for k, s in enumerate(tops):
            e = tops[k + 1] if k + 1 < len(tops) else self.n
            head = toks[s].text
            if head == "import":
                self.add("import", s, e)
            elif head == "module":
                self.add("module", s, e)
            elif head in ("data", "newtype"):
                self.add("type_declaration", s, e, definition=True)
            elif head == "type":
                self.add("type_declaration", s, e, definition=True)
            elif head == "class":
                self.add("class_declaration", s, e, definition=True)
            elif head == "instance":
                self.add("class_declaration", s, e, definition=True)
            elif toks[s].kind == IDENT and head not in self.kw:
                # function signature or equation
                j = s + 1
                while j < e and not (toks[j].kind == OP and toks[j].text in ("=", "|", "::")):
                    if toks[j].kind == OP and toks[j].text in OPEN:
                        p = self.partner[j]
                        j = p + 1 if p > 0 else j + 1
                        continue
                    j += 1
                if j < e and toks[j].text in ("=", "|"):
                    self.add("function_declaration", s, e, definition=True)
                    for a in range(s + 1, j):
                        if toks[a].kind == OP and toks[a].text in OPEN:
                            continue
                elif j < e and toks[j].text == "::":
                    self.add("declaration", s, e)
        for i, t in enumerate(toks):
            if t.kind == IDENT and t.text == "if":
                # if-then-else expression: up to the end of the else branch
                j = i + 1
                depth = 0
                seen_else = False
                while j < self.n:
                    u = toks[j]
                    if u.kind == OP and u.text in OPEN:
                        depth += 1
                    elif u.kind == OP and u.text in CLOSE:
                        if depth == 0:
                            break
                        depth -= 1
                    elif depth == 0 and u.kind == IDENT and u.text == "else":
                        seen_else = True
                    elif depth == 0 and line_start[j]:
                        break
                    elif depth == 0 and seen_else and u.kind == OP and u.text in (",", ";"):
                        break
                    j += 1
                self.add("conditional_expression", i, j)
            elif t.kind == OP and t.text == "[":
                p = self.partner[i]
                if p > 0:
                    self.add("array_literal", i, p + 1)
