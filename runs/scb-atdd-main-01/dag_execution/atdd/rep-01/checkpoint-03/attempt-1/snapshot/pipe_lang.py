"""Lexer, parser and AST for the pipeline (.pipe) language."""
import textwrap


class PipeSyntaxError(Exception):
    pass


class InvalidPipe(Exception):
    pass


# ----------------------------------------------------------------- lexer

class Tok:
    __slots__ = ("kind", "value", "start", "end")

    def __init__(self, kind, value, start, end):
        self.kind = kind
        self.value = value
        self.start = start
        self.end = end

    def __repr__(self):
        return f"Tok({self.kind},{self.value!r})"


MULTI_OPS = ("==", "!=", "<=", ">=", "&&", "||", "++", "--", "+=", "-=", "*=", "/=")
SINGLE_OPS = set("+-*/%<>=!(){}[],;:.")
ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", "\\": "\\", '"': '"', "'": "'"}


def line_col(src, pos):
    line = src.count("\n", 0, pos) + 1
    col = pos - (src.rfind("\n", 0, pos) + 1) + 1
    return line, col


class Parser:
    def __init__(self, src):
        self.src = src
        self.pos = 0
        self._cache = {}

    # -- lexing
    def error(self, msg, pos=None):
        pos = self.pos if pos is None else pos
        line, col = line_col(self.src, pos)
        raise PipeSyntaxError(f"line {line}, col {col}: {msg}")

    def skip_ws(self, pos):
        src = self.src
        n = len(src)
        while pos < n:
            c = src[pos]
            if c.isspace():
                pos += 1
            elif src.startswith("//", pos):
                nl = src.find("\n", pos)
                pos = n if nl < 0 else nl + 1
            elif src.startswith("/*", pos):
                e = src.find("*/", pos + 2)
                if e < 0:
                    self.error("unterminated comment", pos)
                pos = e + 2
            else:
                break
        return pos

    def lex(self, pos):
        if pos in self._cache:
            return self._cache[pos]
        tok = self._lex(pos)
        self._cache[pos] = tok
        return tok

    def _lex(self, pos):
        src = self.src
        pos = self.skip_ws(pos)
        n = len(src)
        if pos >= n:
            return Tok("EOF", None, pos, pos)
        c = src[pos]
        start = pos
        if c.isalpha() or c == "_":
            while pos < n and (src[pos].isalnum() or src[pos] == "_"):
                pos += 1
            return Tok("IDENT", src[start:pos], start, pos)
        if c.isdigit() or (c == "." and pos + 1 < n and src[pos + 1].isdigit()):
            is_float = False
            while pos < n and src[pos].isdigit():
                pos += 1
            if pos < n and src[pos] == "." and pos + 1 < n and src[pos + 1].isdigit():
                is_float = True
                pos += 1
                while pos < n and src[pos].isdigit():
                    pos += 1
            elif pos < n and src[pos] == "." and not (pos + 1 < n and src[pos + 1] == "."):
                is_float = True
                pos += 1
            if pos < n and src[pos] in "eE":
                p2 = pos + 1
                if p2 < n and src[p2] in "+-":
                    p2 += 1
                if p2 < n and src[p2].isdigit():
                    is_float = True
                    pos = p2
                    while pos < n and src[pos].isdigit():
                        pos += 1
            text = src[start:pos]
            return Tok("NUM", float(text) if is_float else int(text), start, pos)
        if c in "\"'":
            q = c
            pos += 1
            out = []
            while True:
                if pos >= n:
                    self.error("unterminated string", start)
                ch = src[pos]
                if ch == "\\":
                    if pos + 1 >= n:
                        self.error("unterminated string", start)
                    e = src[pos + 1]
                    out.append(ESCAPES.get(e, e))
                    pos += 2
                    continue
                if ch == q:
                    pos += 1
                    break
                out.append(ch)
                pos += 1
            return Tok("STR", "".join(out), start, pos)
        if c == "$":
            if pos + 1 < n and src[pos + 1] == "{":
                e = src.find("}", pos + 2)
                if e < 0:
                    self.error("unterminated ${", start)
                return Tok("REF", src[pos + 2:e].strip(), start, e + 1)
            pos += 1
            while pos < n and (src[pos].isalnum() or src[pos] == "_"):
                pos += 1
            if pos == start + 1:
                self.error("bad '$'", start)
            return Tok("ENV", src[start + 1:pos], start, pos)
        for op in MULTI_OPS:
            if src.startswith(op, pos):
                return Tok("OP", op, start, pos + len(op))
        if c in SINGLE_OPS:
            return Tok("OP", c, start, pos + 1)
        self.error(f"unexpected character {c!r}", pos)

    # -- token stream helpers
    def peek(self, k=0):
        pos = self.pos
        tok = self.lex(pos)
        for _ in range(k):
            if tok.kind == "EOF":
                return tok
            tok = self.lex(tok.end)
        return tok

    def next(self):
        tok = self.lex(self.pos)
        self.pos = tok.end
        return tok

    def is_op(self, op, k=0):
        t = self.peek(k)
        return t.kind == "OP" and t.value == op

    def is_ident(self, name=None, k=0):
        t = self.peek(k)
        return t.kind == "IDENT" and (name is None or t.value == name)

    def accept_op(self, op):
        if self.is_op(op):
            return self.next()
        return None

    def expect_op(self, op):
        t = self.peek()
        if not (t.kind == "OP" and t.value == op):
            self.error(f"expected '{op}', got {self._desc(t)}", t.start)
        return self.next()

    def expect_ident(self, name=None):
        t = self.peek()
        if t.kind != "IDENT" or (name is not None and t.value != name):
            self.error(f"expected {name or 'identifier'}, got {self._desc(t)}", t.start)
        return self.next()

    @staticmethod
    def _desc(t):
        if t.kind == "EOF":
            return "end of file"
        return repr(t.value)

    # -- raw blocks
    def read_raw_block(self):
        """Current token must be '{'; returns raw text up to the matching '}'."""
        t = self.expect_op("{")
        src = self.src
        n = len(src)
        pos = t.end
        start = pos
        depth = 1
        quote = None
        while pos < n:
            c = src[pos]
            if quote == "'":
                if c == "'":
                    quote = None
            elif quote == '"':
                if c == "\\":
                    pos += 1
                elif c == '"':
                    quote = None
            else:
                if c == "\\":
                    pos += 1
                elif c in "\"'":
                    quote = c
                elif c == "#" and (pos == 0 or src[pos - 1].isspace()) and not (pos > 0 and src[pos - 1] == "$"):
                    nl = src.find("\n", pos)
                    if nl < 0:
                        break
                    pos = nl
                    continue
                elif c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                    if depth == 0:
                        self.pos = pos + 1
                        return src[start:pos]
            pos += 1
        self.error("unterminated block", t.start)

    # ------------------------------------------------------------- file
    def parse_file(self):
        tasks = {}
        order = []
        while self.peek().kind != "EOF":
            task = self.parse_task()
            if task.name in tasks:
                raise InvalidPipe(f"duplicate task '{task.name}'")
            tasks[task.name] = task
            order.append(task.name)
        return tasks

    def parse_task(self):
        self.expect_ident("task")
        name_tok = self.expect_ident()
        task = Task(name_tok.value)
        self.expect_op("{")
        seen = set()
        while not self.is_op("}"):
            ft = self.peek()
            if ft.kind == "EOF":
                self.error("unterminated task block", name_tok.start)
            if ft.kind != "IDENT":
                self.error(f"expected field name, got {self._desc(ft)}", ft.start)
            field = self.next().value
            if field in seen:
                self.error(f"duplicate field '{field}'", ft.start)
            seen.add(field)
            self.accept_op(":")
            if field == "params":
                task.params = self.parse_params()
            elif field == "run":
                if not self.is_op("{"):
                    self.error("expected '{' after run")
                task.run = self.read_raw_block()
            elif field == "success":
                task.success = self.parse_success()
            elif field == "requires":
                self.expect_op("{")
                task.requires = self.parse_stmts_until("}")
                self.expect_op("}")
            elif field == "output":
                task.output = self.parse_output_value()
            elif field == "inputs":
                task.inputs = self.parse_inputs_list()
            elif field == "cache":
                if not self.is_op("{"):
                    self.error("expected '{' after cache")
                task.cache = self.parse_config_block()
            elif field == "timeout":
                neg = self.accept_op("-")
                t = self.peek()
                if t.kind != "NUM":
                    self.error("timeout must be a number", t.start)
                self.next()
                task.timeout = float(-t.value if neg else t.value)
            else:
                self.error(f"unknown field '{field}'", ft.start)
            while self.accept_op(";") or self.accept_op(","):
                pass
        self.expect_op("}")
        if task.run is None and task.requires is None:
            self.error(f"task '{task.name}' needs a run or requires field", name_tok.start)
        return task

    def parse_inputs_list(self):
        """Parse the inputs list; items may be expressions or bare path words."""
        t = self.peek()
        if not self.is_op("["):
            self.error("inputs must be a list", t.start)
        self.next()
        items = []
        while not self.is_op("]"):
            t = self.peek()
            if t.kind == "EOF":
                self.error("expected ']'", t.start)
            word = self._bare_word(t)
            items.append(Str(word) if word is not None else self.parse_expr())
            if not self.accept_op(","):
                break
        self.expect_op("]")
        return items

    def _bare_word(self, t):
        """An unquoted path starting with ${...} (e.g. ${params.x}.o): consume and return it."""
        if t.kind != "REF":
            return None
        src = self.src
        n = len(src)
        pos = t.start
        while pos < n and not src[pos].isspace() and src[pos] not in ",]":
            if src.startswith("${", pos):
                e = src.find("}", pos)
                if e < 0:
                    self.error("unterminated ${", pos)
                pos = e + 1
                continue
            pos += 1
        if pos == t.end:
            return None
        self.pos = pos
        return src[t.start:pos]

    def parse_cached_task(self):
        """Parse `CachedTask(k=v, a.b=v, t={...})` -> list of (path tuple, value)."""
        self.expect_ident("CachedTask")
        self.expect_op("(")
        overrides = []
        seen = set()
        while not self.is_op(")"):
            kt = self.expect_ident()
            path = [kt.value]
            while self.accept_op("."):
                path.append(self.expect_ident().value)
            path = tuple(path)
            if path in seen:
                self.error(f"duplicate keyword argument '{'.'.join(path)}'", kt.start)
            seen.add(path)
            if not self.accept_op(":"):
                self.expect_op("=")
            if self.is_op("{"):
                value = self.parse_config_block()
            else:
                vt = self.peek()
                value = self._literal(self.parse_expr(), vt.start)
            overrides.append((path, value))
            if not self.accept_op(","):
                break
        self.expect_op(")")
        return overrides

    def parse_config_block(self):
        """Parse a `{ key: value ... }` block of literal values into a dict."""
        self.expect_op("{")
        out = {}
        while not self.is_op("}"):
            kt = self.peek()
            if kt.kind not in ("IDENT", "STR"):
                self.error(f"expected key, got {self._desc(kt)}", kt.start)
            self.next()
            if kt.value in out:
                self.error(f"duplicate key '{kt.value}'", kt.start)
            if not self.accept_op(":"):
                self.accept_op("=")
            if self.is_op("{"):
                out[kt.value] = self.parse_config_block()
            else:
                vt = self.peek()
                out[kt.value] = self._literal(self.parse_expr(), vt.start)
            while self.accept_op(";") or self.accept_op(","):
                pass
        self.expect_op("}")
        return out

    def _literal(self, node, pos):
        if isinstance(node, (Lit, Str)):
            return node.v
        if isinstance(node, Unary) and node.op == "-" and isinstance(node.e, Lit) \
                and not isinstance(node.e.v, bool):
            return -node.e.v
        if isinstance(node, ListLit):
            return [self._literal(i, pos) for i in node.items]
        self.error("expected a literal value", pos)

    def parse_output_value(self):
        t = self.peek()
        if t.kind == "STR":
            # re-read raw (keep ${} intact; escapes already processed by lexer is fine)
            self.next()
            return t.value
        # bare word until end of line / ; / }
        src = self.src
        pos = self.skip_ws(self.pos)
        start = pos
        while pos < len(src) and src[pos] not in "\n;}" and not src.startswith("//", pos):
            if src.startswith("${", pos):
                e = src.find("}", pos)
                if e < 0:
                    self.error("unterminated ${", pos)
                pos = e + 1
                continue
            pos += 1
        val = src[start:pos].strip()
        if not val:
            self.error("empty output value", start)
        self.pos = pos
        return val

    # ------------------------------------------------------------- params
    def parse_type(self):
        t = self.expect_ident()
        if t.value == "list":
            self.expect_op("[")
            inner = self.parse_type()
            self.expect_op("]")
            return ("list", inner)
        if t.value not in ("string", "int", "float", "bool"):
            self.error(f"unknown type '{t.value}'", t.start)
        return t.value

    def parse_params(self):
        self.expect_op("{")
        params = []
        names = set()
        seen_default = False
        while not self.is_op("}"):
            nt = self.peek()
            if nt.kind != "IDENT":
                self.error(f"expected parameter name, got {self._desc(nt)}", nt.start)
            self.next()
            if nt.value in names:
                self.error(f"duplicate parameter '{nt.value}'", nt.start)
            names.add(nt.value)
            self.expect_op(":")
            typ = self.parse_type()
            default = None
            if self.accept_op("="):
                default = self.parse_expr()
                seen_default = True
            elif seen_default:
                self.error(f"parameter '{nt.value}' without default follows one with a default", nt.start)
            params.append(Param(nt.value, typ, default))
            while self.accept_op(";") or self.accept_op(","):
                pass
        self.expect_op("}")
        return params

    # ------------------------------------------------------------- success
    def parse_success(self):
        self.expect_op("{")
        crit = []
        while not self.is_op("}"):
            nt = self.peek()
            if nt.kind not in ("IDENT", "STR"):
                self.error(f"expected success criterion name, got {self._desc(nt)}", nt.start)
            self.next()
            self.expect_op(":")
            if self.is_op("{"):
                bt = self.next()
                body = self.parse_stmts_until("}")
                self.expect_op("}")
                if not contains_return(body):
                    self.error(f"multiline success criterion '{nt.value}' must have a return", bt.start)
                crit.append((nt.value, Block(body)))
            else:
                crit.append((nt.value, self.parse_expr()))
            while self.accept_op(";") or self.accept_op(","):
                pass
        self.expect_op("}")
        return crit

    # ------------------------------------------------------------- statements
    def parse_stmts_until(self, closer):
        stmts = []
        while not self.is_op(closer):
            if self.peek().kind == "EOF":
                self.error(f"expected '{closer}'")
            if self.accept_op(";"):
                continue
            stmts.append(self.parse_stmt())
        return stmts

    def parse_block(self):
        self.expect_op("{")
        body = self.parse_stmts_until("}")
        self.expect_op("}")
        return body

    def at_type_decl(self):
        t = self.peek()
        if t.kind != "IDENT":
            return False
        if t.value in ("int", "float", "string", "bool"):
            return self.peek(1).kind == "IDENT"
        if t.value == "list":
            return self.is_op("[", 1)
        return False

    def parse_simple_stmt(self):
        """Declaration, assignment, or expression (no trailing ';')."""
        if self.at_type_decl():
            typ = self.parse_type()
            name = self.expect_ident().value
            value = None
            if self.accept_op("="):
                value = self.parse_expr()
            return Decl(typ, name, value)
        t = self.peek()
        if t.kind == "IDENT" and self.peek(1).kind == "IDENT" and self.is_op("=", 2) \
                and self.is_ident("CachedTask", 3):
            self.next()
            name = self.next().value
            self.next()
            return TaskVariant(t.value, name, self.parse_cached_task(), t.start)
        if t.kind == "IDENT":
            t1 = self.peek(1)
            if t1.kind == "OP" and t1.value in ("=", "+=", "-=", "*=", "/="):
                self.next()
                self.next()
                return Assign(t.value, t1.value, self.parse_expr())
            if t1.kind == "OP" and t1.value in ("++", "--"):
                self.next()
                self.next()
                return Assign(t.value, "+=" if t1.value == "++" else "-=", Lit(1))
        if t.kind == "OP" and t.value in ("++", "--") and self.peek(1).kind == "IDENT":
            self.next()
            name = self.next().value
            return Assign(name, "+=" if t.value == "++" else "-=", Lit(1))
        return ExprStmt(self.parse_expr(), t.start)

    def parse_stmt(self):
        t = self.peek()
        if t.kind == "IDENT":
            kw = t.value
            if kw == "if":
                return self.parse_if()
            if kw == "while":
                self.next()
                self.expect_op("(")
                cond = self.parse_expr()
                self.expect_op(")")
                return While(cond, self.parse_block())
            if kw == "for":
                return self.parse_for()
            if kw == "break":
                self.next()
                self.accept_op(";")
                return Break()
            if kw == "continue":
                self.next()
                self.accept_op(";")
                return Continue()
            if kw == "return":
                self.next()
                value = None
                if not (self.is_op(";") or self.is_op("}")):
                    value = self.parse_expr()
                self.accept_op(";")
                return Return(value)
            if kw in ("elif", "else"):
                self.error(f"'{kw}' without 'if'", t.start)
        s = self.parse_simple_stmt()
        self.accept_op(";")
        return s

    def parse_if(self):
        self.expect_ident("if")
        branches = []
        self.expect_op("(")
        cond = self.parse_expr()
        self.expect_op(")")
        branches.append((cond, self.parse_block()))
        else_body = None
        while True:
            if self.is_ident("elif") or (self.is_ident("else") and self.is_ident("if", 1)):
                if self.is_ident("else"):
                    self.next()
                self.next()
                self.expect_op("(")
                c = self.parse_expr()
                self.expect_op(")")
                branches.append((c, self.parse_block()))
            elif self.is_ident("else"):
                self.next()
                else_body = self.parse_block()
                break
            else:
                break
        return If(branches, else_body)

    def parse_for(self):
        self.expect_ident("for")
        if self.is_op("("):
            closer = ")"
        elif self.is_op("{"):
            closer = "}"
        else:
            self.error("expected '(' after for")
        self.next()
        init = None if self.is_op(";") else self.parse_simple_stmt()
        self.expect_op(";")
        cond = None if self.is_op(";") else self.parse_expr()
        self.expect_op(";")
        step = None if self.is_op(closer) else self.parse_simple_stmt()
        self.expect_op(closer)
        self.accept_op(";")
        body = self.parse_block()
        return For(init, cond, step, body)

    # ------------------------------------------------------------- expressions
    def parse_expr(self):
        return self.parse_or()

    def _binary(self, sub, ops):
        left = sub()
        while True:
            t = self.peek()
            if t.kind == "OP" and t.value in ops:
                self.next()
                left = BinOp(t.value, left, sub())
            else:
                return left

    def parse_or(self):
        return self._binary(self.parse_and, ("||",))

    def parse_and(self):
        return self._binary(self.parse_eq, ("&&",))

    def parse_eq(self):
        return self._binary(self.parse_cmp, ("==", "!="))

    def parse_cmp(self):
        return self._binary(self.parse_concat, ("<", "<=", ">", ">="))

    def parse_concat(self):
        return self._binary(self.parse_add, ("%",))

    def parse_add(self):
        return self._binary(self.parse_mul, ("+", "-"))

    def parse_mul(self):
        return self._binary(self.parse_unary, ("*", "/"))

    def parse_unary(self):
        t = self.peek()
        if t.kind == "OP" and t.value in ("!", "-", "+"):
            self.next()
            return Unary(t.value, self.parse_unary())
        return self.parse_postfix()

    def parse_postfix(self):
        node = self.parse_primary()
        while self.is_op("["):
            self.next()
            idx = self.parse_expr()
            self.expect_op("]")
            node = Index(node, idx)
        return node

    def parse_primary(self):
        t = self.peek()
        if t.kind == "NUM" or t.kind == "STR":
            self.next()
            return Lit(t.value) if t.kind == "NUM" else Str(t.value)
        if t.kind == "REF":
            self.next()
            return Ref(t.value)
        if t.kind == "ENV":
            self.next()
            return Env(t.value)
        if t.kind == "IDENT":
            self.next()
            if t.value in ("TRUE", "true", "True"):
                return Lit(True)
            if t.value in ("FALSE", "false", "False"):
                return Lit(False)
            if self.is_op("("):
                self.next()
                args, kwargs = [], {}
                while not self.is_op(")"):
                    if self.is_ident() and self.is_op("=", 1):
                        k = self.next().value
                        self.next()
                        if k in kwargs:
                            self.error(f"duplicate keyword argument '{k}'")
                        kwargs[k] = self.parse_expr()
                    else:
                        if kwargs:
                            self.error("positional argument after keyword argument")
                        args.append(self.parse_expr())
                    if not self.accept_op(","):
                        break
                self.expect_op(")")
                return Call(t.value, args, kwargs, t.start)
            return Var(t.value)
        if t.kind == "OP" and t.value == "(":
            self.next()
            e = self.parse_expr()
            self.expect_op(")")
            return e
        if t.kind == "OP" and t.value == "[":
            self.next()
            items = []
            while not self.is_op("]"):
                items.append(self.parse_expr())
                if not self.accept_op(","):
                    break
            self.expect_op("]")
            return ListLit(items)
        self.error(f"unexpected {self._desc(t)} in expression", t.start)


# ----------------------------------------------------------------- AST

class Task:
    def __init__(self, name):
        self.name = name
        self.params = []
        self.run = None
        self.success = []
        self.requires = None
        self.output = None
        self.timeout = None
        self.inputs = None  # list of expression nodes or None
        self.cache = None  # dict from the cache block or None


class Param:
    def __init__(self, name, typ, default):
        self.name = name
        self.type = typ
        self.default = default  # expression node or None
        self.default_value = None
        self.has_default = default is not None


class Node:
    pass


class Lit(Node):
    def __init__(self, v):
        self.v = v


class Str(Node):
    def __init__(self, v):
        self.v = v


class Ref(Node):
    def __init__(self, name):
        self.name = name


class Env(Node):
    def __init__(self, name):
        self.name = name


class Var(Node):
    def __init__(self, name):
        self.name = name


class ListLit(Node):
    def __init__(self, items):
        self.items = items


class Index(Node):
    def __init__(self, target, idx):
        self.target = target
        self.idx = idx


class Unary(Node):
    def __init__(self, op, e):
        self.op = op
        self.e = e


class BinOp(Node):
    def __init__(self, op, l, r):
        self.op = op
        self.l = l
        self.r = r


class Call(Node):
    def __init__(self, name, args, kwargs, pos):
        self.name = name
        self.args = args
        self.kwargs = kwargs
        self.pos = pos


class Block(Node):
    def __init__(self, body):
        self.body = body


class TaskVariant(Node):
    """`<base> <name> = CachedTask(...)`: a task alias with cache overrides."""

    def __init__(self, base, name, overrides, pos):
        self.base = base
        self.name = name
        self.overrides = overrides
        self.pos = pos


class Decl(Node):
    def __init__(self, typ, name, value):
        self.typ = typ
        self.name = name
        self.value = value


class Assign(Node):
    def __init__(self, name, op, value):
        self.name = name
        self.op = op
        self.value = value


class ExprStmt(Node):
    def __init__(self, e, pos):
        self.e = e
        self.pos = pos


class If(Node):
    def __init__(self, branches, else_body):
        self.branches = branches
        self.else_body = else_body


class While(Node):
    def __init__(self, cond, body):
        self.cond = cond
        self.body = body


class For(Node):
    def __init__(self, init, cond, step, body):
        self.init = init
        self.cond = cond
        self.step = step
        self.body = body


class Break(Node):
    pass


class Continue(Node):
    pass


class Return(Node):
    def __init__(self, value):
        self.value = value


def contains_return(stmts):
    for s in stmts:
        if isinstance(s, Return):
            return True
        if isinstance(s, If):
            if any(contains_return(b) for _, b in s.branches):
                return True
            if s.else_body and contains_return(s.else_body):
                return True
        if isinstance(s, (While, For)) and contains_return(s.body):
            return True
    return False


BUILTINS = {"len", "contains", "equals", "exists", "fail", "fails"}


def walk(node):
    """Yield all nodes in a statement list / node tree."""
    if isinstance(node, list):
        for n in node:
            yield from walk(n)
        return
    if node is None or not isinstance(node, Node):
        return
    yield node
    for attr in ("e", "l", "r", "target", "idx", "value", "cond", "init", "step", "body"):
        if hasattr(node, attr):
            yield from walk(getattr(node, attr))
    if isinstance(node, ListLit):
        yield from walk(node.items)
    if isinstance(node, Call):
        yield from walk(node.args)
        yield from walk(list(node.kwargs.values()))
    if isinstance(node, If):
        for c, b in node.branches:
            yield from walk(c)
            yield from walk(b)
        yield from walk(node.else_body)


def dedent_run(text):
    text = textwrap.dedent(text)
    lines = text.split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(line.rstrip() for line in lines)
