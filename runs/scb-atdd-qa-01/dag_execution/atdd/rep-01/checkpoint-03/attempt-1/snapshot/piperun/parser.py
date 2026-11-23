"""Parsers for .pipe files and the embedded expression language."""
import re
from dataclasses import dataclass, field

from .errors import SyntaxErr
from .lexer import tokenize

TYPE_NAMES = ("int", "float", "string", "bool", "list")
BOOL_LITS = {"TRUE": True, "FALSE": False, "true": True, "false": False}
STREAMS = ("stdout", "stderr")
FIELDS = ("params", "inputs", "cache", "run", "success", "requires", "output", "timeout")


# --------------------------------------------------------------------------- data

@dataclass
class Param:
    name: str
    type: tuple  # ("int",) / ("list", subtype)
    default: object = None  # AST expression or None
    has_default: bool = False


@dataclass
class Task:
    name: str
    params: list = field(default_factory=list)
    run: str = None
    success: list = field(default_factory=list)  # [(name, kind, ast)]
    requires: list = None  # list of statements
    output: str = None
    timeout: float = None
    inputs: list = None
    cache: dict = None
    cache_raw: dict = None


def type_str(t):
    return t[0] if t[0] != "list" else f"list[{type_str(t[1])}]"


# --------------------------------------------------------------------------- expression parser

class ExprParser:
    def __init__(self, text):
        self.toks = tokenize(text)
        self.i = 0

    # -- helpers
    @property
    def tok(self):
        return self.toks[self.i]

    def peek(self, k=1):
        j = min(self.i + k, len(self.toks) - 1)
        return self.toks[j]

    def advance(self):
        t = self.toks[self.i]
        if t.kind != "EOF":
            self.i += 1
        return t

    def expect_op(self, op):
        t = self.tok
        if not t.is_op(op):
            raise SyntaxErr(f"expected {op!r} but found {t.value!r}")
        return self.advance()

    def expect_ident(self):
        t = self.tok
        if t.kind != "IDENT":
            raise SyntaxErr(f"expected identifier but found {t.value!r}")
        return self.advance().value

    def accept_op(self, *ops):
        if self.tok.is_op(*ops):
            return self.advance()
        return None

    def at_eof(self):
        return self.tok.kind == "EOF"

    def skip_semis(self):
        while self.accept_op(";", ","):
            pass

    # -- types
    def parse_type(self):
        name = self.expect_ident()
        if name not in TYPE_NAMES:
            raise SyntaxErr(f"unknown type {name!r}")
        if name == "list":
            self.expect_op("[")
            sub = self.parse_type()
            self.expect_op("]")
            return ("list", sub)
        return (name,)

    def looks_like_decl(self):
        t = self.tok
        if t.kind != "IDENT" or t.value not in TYPE_NAMES:
            return False
        if t.value == "list":
            # list[ T ] name
            depth = 0
            j = self.i + 1
            while j < len(self.toks):
                tk = self.toks[j]
                if tk.is_op("["):
                    depth += 1
                elif tk.is_op("]"):
                    depth -= 1
                    if depth == 0:
                        return self.toks[j + 1].kind == "IDENT"
                elif tk.kind != "IDENT":
                    return False
                j += 1
            return False
        return self.peek().kind == "IDENT"

    # -- expressions
    BIN_PREC = [
        ("||",), ("&&",), ("==", "!="), ("<", "<=", ">", ">="), ("+", "-", "%"), ("*", "/"),
    ]

    def parse_expr(self, level=0):
        if level >= len(self.BIN_PREC):
            return self.parse_unary()
        left = self.parse_expr(level + 1)
        ops = self.BIN_PREC[level]
        while self.tok.kind == "OP" and self.tok.value in ops:
            op = self.advance().value
            right = self.parse_expr(level + 1)
            left = ("bin", op, left, right)
        return left

    def parse_unary(self):
        if self.accept_op("!"):
            return ("unary", "!", self.parse_unary())
        if self.accept_op("-"):
            return ("unary", "-", self.parse_unary())
        if self.accept_op("+"):
            return self.parse_unary()
        return self.parse_postfix(self.parse_primary())

    def parse_postfix(self, node):
        while True:
            if self.tok.is_op("["):
                self.advance()
                idx = self.parse_expr()
                self.expect_op("]")
                node = ("index", node, idx)
            else:
                return node

    def parse_call_args(self):
        args, kwargs = [], {}
        self.expect_op("(")
        while not self.tok.is_op(")"):
            if self.tok.kind == "IDENT" and self.peek().is_op("="):
                name = self.advance().value
                self.advance()
                if name in kwargs:
                    raise SyntaxErr(f"duplicate keyword argument {name!r}")
                kwargs[name] = self.parse_expr()
            else:
                if kwargs:
                    raise SyntaxErr("positional argument follows keyword argument")
                args.append(self.parse_expr())
            if not self.accept_op(","):
                break
        self.expect_op(")")
        return args, kwargs

    def parse_primary(self):
        t = self.tok
        if t.kind == "NUM":
            self.advance()
            return ("num", t.value)
        if t.kind == "STR":
            self.advance()
            return ("str", t.value)
        if t.kind == "REF":
            self.advance()
            return ("ref", t.value)
        if t.kind == "ENV":
            self.advance()
            return ("env", t.value)
        if t.is_op("("):
            self.advance()
            e = self.parse_expr()
            self.expect_op(")")
            return e
        if t.is_op("["):
            self.advance()
            items = []
            while not self.tok.is_op("]"):
                items.append(self.parse_expr())
                if not self.accept_op(","):
                    break
            self.expect_op("]")
            return ("list", items)
        if t.kind == "IDENT":
            name = t.value
            self.advance()
            if name in BOOL_LITS:
                return ("bool", BOOL_LITS[name])
            if self.tok.is_op("("):
                args, kwargs = self.parse_call_args()
                return ("call", name, args, kwargs)
            if name in STREAMS:
                return ("stream", name)
            if name == "exit_code":
                return ("stream", "exit_code")
            if name == "exit" and self.tok.kind == "IDENT" and self.tok.value == "code":
                self.advance()
                return ("stream", "exit_code")
            return ("var", name)
        raise SyntaxErr(f"unexpected token {t.value!r}")

    # -- statements
    def parse_block(self):
        self.expect_op("{")
        stmts = self.parse_statements(until_brace=True)
        self.expect_op("}")
        return stmts

    def parse_statements(self, until_brace=False):
        stmts = []
        while True:
            self.skip_semis()
            if self.at_eof():
                if until_brace:
                    raise SyntaxErr("missing '}'")
                return stmts
            if until_brace and self.tok.is_op("}"):
                return stmts
            stmts.append(self.parse_statement())

    def looks_like_cached_decl(self):
        return (self.tok.kind == "IDENT" and self.peek().kind == "IDENT"
                and self.peek(2).is_op("=") and self.peek(3).kind == "IDENT"
                and self.peek(3).value == "CachedTask" and self.peek(4).is_op("("))

    def parse_cached_decl(self):
        base = self.advance().value
        var = self.advance().value
        self.advance()  # =
        self.advance()  # CachedTask
        self.expect_op("(")
        overrides = []
        while not self.tok.is_op(")"):
            path = [self.expect_ident()]
            while self.accept_op("."):
                path.append(self.expect_ident())
            if not self.accept_op("="):
                self.expect_op(":")
            overrides.append((tuple(path), self.parse_cache_value()))
            if not self.accept_op(",", ";"):
                break
        self.expect_op(")")
        return ("cached_decl", base, var, overrides)

    def parse_cache_value(self):
        if self.tok.is_op("{"):
            self.advance()
            items = []
            while True:
                self.skip_semis()
                if self.tok.is_op("}"):
                    break
                t = self.advance()
                if t.kind not in ("IDENT", "STR"):
                    raise SyntaxErr(f"expected key but found {t.value!r}")
                self.expect_op(":")
                items.append((t.value, self.parse_cache_value()))
            self.expect_op("}")
            return ("obj", items)
        return self.parse_expr()

    def parse_simple(self):
        """Declaration, assignment, increment or expression (no trailing ';')."""
        if self.looks_like_cached_decl():
            return self.parse_cached_decl()
        if self.looks_like_decl():
            typ = self.parse_type()
            name = self.expect_ident()
            self.expect_op("=")
            return ("decl", typ, name, self.parse_expr())
        t = self.tok
        if t.kind == "IDENT":
            nxt = self.peek()
            if nxt.is_op("++", "--"):
                self.advance()
                self.advance()
                return ("incr", t.value, 1 if nxt.value == "++" else -1)
            if nxt.is_op("=", "+=", "-=", "*=", "/="):
                self.advance()
                op = self.advance().value
                return ("assign", t.value, op, self.parse_expr())
        if t.is_op("++", "--") and self.peek().kind == "IDENT":
            self.advance()
            name = self.advance().value
            return ("incr", name, 1 if t.value == "++" else -1)
        return ("expr", self.parse_expr())

    def parse_statement(self):
        t = self.tok
        if t.kind == "IDENT":
            kw = t.value
            if kw == "if":
                return self.parse_if()
            if kw == "while":
                self.advance()
                self.expect_op("(")
                cond = self.parse_expr()
                self.expect_op(")")
                self.skip_semis()
                return ("while", cond, self.parse_block())
            if kw == "for":
                return self.parse_for()
            if kw in ("break", "continue"):
                self.advance()
                return (kw,)
            if kw == "return":
                self.advance()
                if self.tok.is_op(";", "}") or self.at_eof():
                    return ("return", None)
                return ("return", self.parse_expr())
        if t.is_op("{"):
            return ("block", self.parse_block())
        return self.parse_simple()

    def parse_if(self):
        branches = []
        self.advance()  # if
        self.expect_op("(")
        cond = self.parse_expr()
        self.expect_op(")")
        branches.append((cond, self.parse_block()))
        else_block = None
        while self.tok.kind == "IDENT":
            if self.tok.value == "elif" or (
                self.tok.value == "else" and self.peek().kind == "IDENT" and self.peek().value == "if"
            ):
                if self.tok.value == "else":
                    self.advance()
                self.advance()
                self.expect_op("(")
                c = self.parse_expr()
                self.expect_op(")")
                branches.append((c, self.parse_block()))
            elif self.tok.value == "else":
                self.advance()
                else_block = self.parse_block()
                break
            else:
                break
        return ("if", branches, else_block)

    def parse_for(self):
        self.advance()  # for
        close = None
        if self.accept_op("("):
            close = ")"
        elif self.accept_op("{"):
            close = "}"
        else:
            raise SyntaxErr("expected '(' after for")
        init = None if self.tok.is_op(";") else self.parse_simple()
        self.expect_op(";")
        cond = None if self.tok.is_op(";") else self.parse_expr()
        self.expect_op(";")
        update = None if self.tok.is_op(close) else self.parse_simple()
        self.expect_op(close)
        self.skip_semis()
        return ("for", init, cond, update, self.parse_block())


def parse_expression(text):
    p = ExprParser(text)
    e = p.parse_expr()
    if not p.at_eof():
        raise SyntaxErr(f"unexpected token {p.tok.value!r}")
    return e


def parse_statements(text):
    p = ExprParser(text)
    return p.parse_statements()


def has_return(stmts):
    for s in stmts:
        k = s[0]
        if k == "return":
            return True
        if k == "if":
            if any(has_return(b) for _, b in s[1]) or (s[2] and has_return(s[2])):
                return True
        elif k in ("while",):
            if has_return(s[2]):
                return True
        elif k == "for":
            if has_return(s[4]):
                return True
        elif k == "block":
            if has_return(s[1]):
                return True
    return False


def parse_params(text):
    p = ExprParser(text)
    params = []
    seen_default = False
    while True:
        p.skip_semis()
        if p.at_eof():
            break
        name = p.expect_ident()
        p.expect_op(":")
        typ = p.parse_type()
        prm = Param(name, typ)
        if p.accept_op("="):
            prm.default = p.parse_expr()
            prm.has_default = True
            seen_default = True
        elif seen_default:
            raise SyntaxErr(f"parameter {name!r} without default follows parameter with default")
        if any(x.name == name for x in params):
            raise SyntaxErr(f"duplicate parameter {name!r}")
        params.append(prm)
        if not (p.tok.is_op(";", ",") or p.at_eof() or p.tok.kind == "IDENT"):
            raise SyntaxErr(f"unexpected token {p.tok.value!r} in params")
    return params


def parse_success(text):
    p = ExprParser(text)
    entries = []
    while True:
        p.skip_semis()
        if p.at_eof():
            break
        name = p.expect_ident()
        p.expect_op(":")
        if p.tok.is_op("{"):
            body = p.parse_block()
            if not has_return(body):
                raise SyntaxErr(f"multiline success criteria {name!r} must have a return")
            entries.append((name, "block", body))
        else:
            entries.append((name, "expr", p.parse_expr()))
        if any(e[0] == name for e in entries[:-1]):
            raise SyntaxErr(f"duplicate success criteria {name!r}")
    return entries


# --------------------------------------------------------------------------- file scanner

class FileScanner:
    def __init__(self, text):
        self.text = text
        self.i = 0

    def skip_ws(self, newlines=True):
        t = self.text
        while self.i < len(t):
            c = t[self.i]
            if c == "\n" and not newlines:
                return
            if c.isspace():
                self.i += 1
            elif t.startswith("//", self.i) or c == "#":
                while self.i < len(t) and t[self.i] != "\n":
                    self.i += 1
            elif t.startswith("/*", self.i):
                end = t.find("*/", self.i + 2)
                if end < 0:
                    raise SyntaxErr("unterminated comment")
                self.i = end + 2
            else:
                return

    def eof(self):
        return self.i >= len(self.text)

    def ident(self):
        m = re.compile(r"[A-Za-z_][A-Za-z0-9_]*").match(self.text, self.i)
        if not m:
            raise SyntaxErr(f"expected identifier at offset {self.i}")
        self.i = m.end()
        return m.group(0)

    def expect(self, ch):
        self.skip_ws()
        if not self.text.startswith(ch, self.i):
            got = self.text[self.i:self.i + 10]
            raise SyntaxErr(f"expected {ch!r} at offset {self.i}, found {got!r}")
        self.i += len(ch)

    def accept(self, ch):
        self.skip_ws()
        if self.text.startswith(ch, self.i):
            self.i += len(ch)
            return True
        return False

    def braced(self, quote_aware=True):
        """Return raw content of a balanced { ... } block."""
        self.expect("{")
        start = self.i
        depth = 1
        t = self.text
        quote = None
        while self.i < len(t):
            c = t[self.i]
            if quote:
                if c == "\\":
                    self.i += 2
                    continue
                if c == quote:
                    quote = None
            elif quote_aware and c in "\"'":
                quote = c
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    content = t[start:self.i]
                    self.i += 1
                    return content
            self.i += 1
        raise SyntaxErr("unbalanced braces")

    def line_value(self):
        self.skip_ws(newlines=False)
        t = self.text
        if self.i < len(t) and t[self.i] in "\"'":
            q = t[self.i]
            end = self.i + 1
            while end < len(t) and t[end] != q:
                if t[end] == "\\":
                    end += 1
                end += 1
            if end >= len(t):
                raise SyntaxErr("unterminated string")
            val = t[self.i + 1:end]
            self.i = end + 1
            self.skip_ws(newlines=False)
            if self.i < len(t) and t[self.i] == ";":
                self.i += 1
            return val
        start = self.i
        while self.i < len(t) and t[self.i] not in "\n}":
            if t.startswith("${", self.i):
                end = t.find("}", self.i)
                if end < 0:
                    raise SyntaxErr("unterminated ${...} reference")
                self.i = end + 1
                continue
            self.i += 1
        val = t[start:self.i].strip()
        if val.endswith(";"):
            val = val[:-1].strip()
        if "//" in val:
            val = val.split("//", 1)[0].strip()
        return val


def dedent_run(raw):
    lines = raw.split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    indents = [len(l) - len(l.lstrip()) for l in lines if l.strip()]
    ind = min(indents) if indents else 0
    return "\n".join(l[ind:] if len(l) >= ind else l.lstrip() for l in lines).strip("\n")


def parse_pipe(text):
    s = FileScanner(text)
    tasks = {}
    order = []
    while True:
        s.skip_ws()
        if s.eof():
            break
        kw = s.ident()
        if kw != "task":
            raise SyntaxErr(f"expected 'task', found {kw!r}")
        s.skip_ws()
        name = s.ident()
        task = Task(name)
        s.expect("{")
        seen = set()
        while True:
            s.skip_ws()
            if s.eof():
                raise SyntaxErr(f"missing '}}' for task {name!r}")
            if s.accept("}"):
                break
            fld = s.ident()
            if fld not in FIELDS:
                raise SyntaxErr(f"unknown field {fld!r} in task {name!r}")
            if fld in seen:
                raise SyntaxErr(f"duplicate field {fld!r} in task {name!r}")
            seen.add(fld)
            s.accept(":")
            if fld == "params":
                task.params = parse_params(s.braced())
            elif fld == "run":
                task.run = dedent_run(s.braced())
            elif fld == "success":
                task.success = parse_success(s.braced())
            elif fld == "requires":
                task.requires = parse_statements(s.braced())
            elif fld == "output":
                v = s.line_value()
                if not v:
                    raise SyntaxErr(f"empty output in task {name!r}")
                task.output = v
            elif fld == "inputs":
                from .cache import scan_value
                v = scan_value(s)
                if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                    raise SyntaxErr(f"inputs of task {name!r} must be a list of strings")
                task.inputs = v
            elif fld == "cache":
                from .cache import normalize_task_cache, scan_value
                s.skip_ws()
                if not s.text.startswith("{", s.i):
                    raise SyntaxErr(f"cache of task {name!r} must be a {{...}} block")
                raw = scan_value(s)
                task.cache = normalize_task_cache(raw, name)
                task.cache_raw = raw
            elif fld == "timeout":
                v = s.line_value()
                try:
                    task.timeout = float(v)
                except ValueError:
                    raise SyntaxErr(f"invalid timeout {v!r} in task {name!r}")
            s.skip_ws()
            s.accept(";")
            s.accept(",")
        if name in tasks:
            raise SyntaxErr(f"duplicate task {name!r}")
        tasks[name] = task
        order.append(name)
    return tasks
