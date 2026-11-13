"""Parsers for .pipe files and the expression language."""
import re
import textwrap

from .errors import SyntaxErr
from .lexer import tokenize

TYPE_NAMES = ("int", "float", "string", "bool", "list")
ASSIGN_OPS = ("=", "+=", "-=", "*=", "/=")


# ---------------------------------------------------------------- tokens parser
class TokParser:
    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    @property
    def cur(self):
        return self.toks[self.i]

    def peek(self, k=1):
        j = min(self.i + k, len(self.toks) - 1)
        return self.toks[j]

    def advance(self):
        t = self.toks[self.i]
        if t.kind != "EOF":
            self.i += 1
        return t

    def is_op(self, *ops):
        t = self.cur
        return t.kind == "OP" and t.value in ops

    def is_kw(self, *kws):
        t = self.cur
        return t.kind == "IDENT" and t.value in kws

    def accept_op(self, op):
        if self.is_op(op):
            return self.advance()
        return None

    def expect_op(self, op):
        if not self.is_op(op):
            self.error("expected '%s'" % op)
        return self.advance()

    def expect_ident(self):
        if self.cur.kind != "IDENT":
            self.error("expected identifier")
        return self.advance().value

    def error(self, msg):
        t = self.cur
        got = "end of block" if t.kind == "EOF" else repr(t.value)
        raise SyntaxErr("%s at line %d, got %s" % (msg, t.line, got))

    def at_end(self):
        return self.cur.kind == "EOF"

    # ------------------------------------------------------------ types
    def is_type_start(self):
        t = self.cur
        if t.kind != "IDENT" or t.value not in TYPE_NAMES:
            return False
        nxt = self.peek()
        if t.value == "list":
            return nxt.kind == "OP" and nxt.value == "["
        return nxt.kind == "IDENT"

    def parse_type(self):
        name = self.expect_ident()
        if name not in TYPE_NAMES:
            raise SyntaxErr("unknown type '%s' at line %d" % (name, self.cur.line))
        if name == "list":
            self.expect_op("[")
            inner = self.parse_type()
            self.expect_op("]")
            return "list[%s]" % inner
        return name

    # ------------------------------------------------------------ statements
    def parse_block(self):
        self.expect_op("{")
        stmts = []
        while not self.is_op("}"):
            if self.at_end():
                self.error("expected '}'")
            if self.accept_op(";"):
                continue
            stmts.append(self.parse_stmt())
        self.expect_op("}")
        return stmts

    def end_stmt(self):
        self.accept_op(";")

    def parse_stmt(self):
        t = self.cur
        if t.kind == "IDENT":
            v = t.value
            if v == "if":
                return self.parse_if()
            if v == "for":
                return self.parse_for()
            if v == "while":
                self.advance()
                self.expect_op("(")
                cond = self.parse_expr()
                self.expect_op(")")
                body = self.parse_block()
                return ("while", cond, body)
            if v in ("break", "continue"):
                self.advance()
                self.end_stmt()
                return (v,)
            if v == "return":
                self.advance()
                expr = None
                if not (self.is_op(";") or self.is_op("}") or self.at_end()):
                    expr = self.parse_expr()
                self.end_stmt()
                return ("return", expr)
            if v in ("elif", "else"):
                self.error("unexpected '%s'" % v)
        s = self.parse_simple()
        self.end_stmt()
        return s

    def parse_simple(self):
        """declaration / assignment / inc-dec / expression (no trailing ';')."""
        if (self.cur.kind == "IDENT" and self.peek().kind == "IDENT"
                and self.peek(2).kind == "OP" and self.peek(2).value == "="
                and self.cur.value not in TYPE_NAMES):
            return self.parse_cached_decl()
        if self.is_type_start():
            typ = self.parse_type()
            name = self.expect_ident()
            if self.accept_op("="):
                expr = self.parse_expr()
            else:
                expr = None
            return ("decl", typ, name, expr)
        line = self.cur.line
        expr = self.parse_expr()
        if self.is_op(*ASSIGN_OPS):
            op = self.advance().value
            if expr[0] not in ("var", "idx"):
                raise SyntaxErr("invalid assignment target at line %d" % line)
            rhs = self.parse_expr()
            return ("assign", expr, op, rhs)
        if self.is_op("++", "--"):
            op = self.advance().value
            if expr[0] not in ("var", "idx"):
                raise SyntaxErr("invalid increment target at line %d" % line)
            return ("assign", expr, "+=" if op == "++" else "-=", ("lit", 1))
        return ("expr", expr)

    def parse_cached_decl(self):
        """<task> <var> = CachedTask(key=value, a.b=value, c={k: v})"""
        line = self.cur.line
        task = self.expect_ident()
        var = self.expect_ident()
        self.expect_op("=")
        if not self.is_kw("CachedTask"):
            self.error("expected 'CachedTask(...)'")
        self.advance()
        self.expect_op("(")
        overrides = []
        seen = set()
        while not self.is_op(")"):
            if self.at_end():
                self.error("expected ')'")
            path = [self.expect_ident()]
            while self.accept_op("."):
                path.append(self.expect_ident())
            if not (self.accept_op("=") or self.accept_op(":")):
                self.error("expected '='")
            key = ".".join(path)
            if key in seen:
                raise SyntaxErr("duplicate CachedTask argument '%s' at line %d" % (key, line))
            seen.add(key)
            overrides.append((path, self.parse_cached_value()))
            if not self.accept_op(","):
                break
        self.expect_op(")")
        return ("cached", task, var, overrides, line)

    def parse_cached_value(self):
        if self.is_op("{"):
            self.advance()
            items = []
            keys = set()
            while True:
                while self.accept_op(",") or self.accept_op(";"):
                    pass
                if self.accept_op("}"):
                    return ("dict", items)
                t = self.cur
                if t.kind not in ("IDENT", "STR"):
                    self.error("expected key")
                self.advance()
                if t.value in keys:
                    raise SyntaxErr("duplicate key '%s' at line %d" % (t.value, t.line))
                keys.add(t.value)
                if not (self.accept_op(":") or self.accept_op("=")):
                    self.error("expected ':'")
                items.append((t.value, self.parse_cached_value()))
        if self.is_op("["):
            self.advance()
            items = []
            while not self.is_op("]"):
                items.append(self.parse_cached_value())
                if not self.accept_op(","):
                    break
            self.expect_op("]")
            return ("list", items)
        return self.parse_expr()

    def parse_if(self):
        self.advance()  # if
        branches = []
        self.expect_op("(")
        cond = self.parse_expr()
        self.expect_op(")")
        branches.append((cond, self.parse_block()))
        else_block = None
        while True:
            if self.is_kw("elif"):
                self.advance()
                self.expect_op("(")
                c = self.parse_expr()
                self.expect_op(")")
                branches.append((c, self.parse_block()))
            elif self.is_kw("else"):
                self.advance()
                if self.is_kw("if"):
                    self.advance()
                    self.expect_op("(")
                    c = self.parse_expr()
                    self.expect_op(")")
                    branches.append((c, self.parse_block()))
                    continue
                else_block = self.parse_block()
                break
            else:
                break
        return ("if", branches, else_block)

    def parse_for(self):
        self.advance()  # for
        if self.accept_op("("):
            close = ")"
        elif self.accept_op("{"):
            close = "}"
        else:
            self.error("expected '(' after for")
        init = None
        if not self.is_op(";"):
            init = self.parse_simple()
        self.expect_op(";")
        cond = None
        if not self.is_op(";"):
            cond = self.parse_expr()
        self.expect_op(";")
        update = None
        if not self.is_op(close):
            update = self.parse_simple()
        self.expect_op(close)
        self.accept_op(";")
        body = self.parse_block()
        return ("for", init, cond, update, body)

    # ------------------------------------------------------------ expressions
    def parse_expr(self):
        return self.parse_or()

    def parse_or(self):
        left = self.parse_and()
        while self.is_op("||") or self.is_kw("or"):
            self.advance()
            left = ("bin", "||", left, self.parse_and())
        return left

    def parse_and(self):
        left = self.parse_eq()
        while self.is_op("&&") or self.is_kw("and"):
            self.advance()
            left = ("bin", "&&", left, self.parse_eq())
        return left

    def parse_eq(self):
        left = self.parse_cmp()
        while self.is_op("==", "!="):
            op = self.advance().value
            left = ("bin", op, left, self.parse_cmp())
        return left

    def parse_cmp(self):
        left = self.parse_add()
        while self.is_op("<", "<=", ">", ">="):
            op = self.advance().value
            left = ("bin", op, left, self.parse_add())
        return left

    def parse_add(self):
        left = self.parse_mul()
        while self.is_op("+", "-"):
            op = self.advance().value
            left = ("bin", op, left, self.parse_mul())
        return left

    def parse_mul(self):
        left = self.parse_unary()
        while self.is_op("*", "/", "%"):
            op = self.advance().value
            left = ("bin", op, left, self.parse_unary())
        return left

    def parse_unary(self):
        if self.is_op("!") or self.is_kw("not"):
            self.advance()
            return ("un", "!", self.parse_unary())
        if self.is_op("-"):
            self.advance()
            return ("un", "-", self.parse_unary())
        if self.is_op("+"):
            self.advance()
            return self.parse_unary()
        return self.parse_postfix()

    def parse_postfix(self):
        e = self.parse_primary()
        while self.is_op("["):
            self.advance()
            idx = self.parse_expr()
            self.expect_op("]")
            e = ("idx", e, idx)
        return e

    def parse_primary(self):
        t = self.cur
        if t.kind == "NUM":
            self.advance()
            return ("lit", t.value)
        if t.kind == "STR":
            self.advance()
            return ("lit", t.value)
        if t.kind == "REF":
            self.advance()
            return ("ref", t.value, t.line)
        if t.kind == "ENV":
            self.advance()
            return ("env", t.value)
        if t.kind == "IDENT":
            if t.value in ("TRUE", "true", "True"):
                self.advance()
                return ("lit", True)
            if t.value in ("FALSE", "false", "False"):
                self.advance()
                return ("lit", False)
            if t.value in ("if", "for", "while", "return", "else", "elif", "break", "continue"):
                self.error("unexpected keyword")
            self.advance()
            if self.is_op("("):
                return self.parse_call(t.value, t.line)
            return ("var", t.value)
        if self.is_op("("):
            self.advance()
            e = self.parse_expr()
            self.expect_op(")")
            return e
        if self.is_op("["):
            self.advance()
            items = []
            while not self.is_op("]"):
                items.append(self.parse_expr())
                if not self.accept_op(","):
                    break
            self.expect_op("]")
            return ("list", items)
        self.error("unexpected token")

    def parse_call(self, name, line):
        self.expect_op("(")
        args = []
        kwargs = []
        while not self.is_op(")"):
            if self.cur.kind == "IDENT" and self.peek().kind == "OP" and self.peek().value == "=":
                k = self.advance().value
                self.advance()
                if any(k == kk for kk, _ in kwargs):
                    raise SyntaxErr("duplicate keyword argument '%s' at line %d" % (k, line))
                kwargs.append((k, self.parse_expr()))
            else:
                if kwargs:
                    raise SyntaxErr("positional argument after keyword argument at line %d" % line)
                args.append(self.parse_expr())
            if not self.accept_op(","):
                break
        self.expect_op(")")
        return ("call", name, args, kwargs, line)


# ---------------------------------------------------------------- helpers
def contains_return(stmts):
    for s in stmts:
        k = s[0]
        if k == "return":
            return True
        if k == "if":
            for _, b in s[1]:
                if contains_return(b):
                    return True
            if s[2] and contains_return(s[2]):
                return True
        if k in ("for",) and contains_return(s[4]):
            return True
        if k == "while" and contains_return(s[2]):
            return True
    return False


def parse_statements(text, line):
    p = TokParser(tokenize(text, line))
    stmts = []
    while not p.at_end():
        if p.accept_op(";"):
            continue
        stmts.append(p.parse_stmt())
    return stmts


def parse_single_expr(text, line=1):
    p = TokParser(tokenize(text, line))
    e = p.parse_expr()
    p.accept_op(";")
    if not p.at_end():
        p.error("unexpected trailing input")
    return e


def parse_params(text, line):
    p = TokParser(tokenize(text, line))
    params = []  # list of (name, type, default_node or None)
    seen_default = False
    names = set()
    while not p.at_end():
        if p.accept_op(";") or p.accept_op(","):
            continue
        ln = p.cur.line
        name = p.expect_ident()
        p.expect_op(":")
        typ = p.parse_type()
        default = None
        if p.accept_op("="):
            default = p.parse_expr()
            seen_default = True
        elif seen_default:
            raise SyntaxErr("parameter '%s' without default follows a parameter with default at line %d" % (name, ln))
        if name in names:
            raise SyntaxErr("duplicate parameter '%s' at line %d" % (name, ln))
        names.add(name)
        params.append((name, typ, default))
        if not (p.accept_op(";") or p.accept_op(",")):
            if not p.at_end() and p.cur.line == ln:
                p.error("expected ';' or newline")
    return params


def parse_success(text, line):
    p = TokParser(tokenize(text, line))
    crit = []
    names = set()
    while not p.at_end():
        if p.accept_op(";") or p.accept_op(","):
            continue
        ln = p.cur.line
        if p.cur.kind == "STR":
            name = p.advance().value
        else:
            name = p.expect_ident()
        p.expect_op(":")
        if name in names:
            raise SyntaxErr("duplicate success criteria '%s' at line %d" % (name, ln))
        names.add(name)
        if p.is_op("{"):
            body = p.parse_block()
            if len(body) == 1 and body[0][0] == "expr":
                crit.append((name, ("expr", body[0][1])))
            elif not contains_return(body):
                raise SyntaxErr("multiline success criteria '%s' must have a return" % name)
            else:
                crit.append((name, ("block", body)))
        else:
            crit.append((name, ("expr", p.parse_expr())))
    return crit


# ---------------------------------------------------------------- pipe file
FIELDS = ("params", "inputs", "cache", "run", "success", "requires", "output", "timeout")


class Task:
    def __init__(self, name, line):
        self.name = name
        self.line = line
        self.params = []
        self.run = None
        self.success = []
        self.requires = None
        self.output = None
        self.timeout = None
        self.inputs = None
        self.cache = None
        self.fields = set()


def _line_of(text, pos):
    return text.count("\n", 0, pos) + 1


def match_brace(text, pos, run_mode=False):
    """text[pos] == '{'; return index of the matching '}'."""
    depth = 0
    i = pos
    n = len(text)
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == '"' or (c == "'" and not run_mode):
            j = i + 1
            while j < n and text[j] != c:
                if text[j] == "\\":
                    j += 1
                j += 1
            if j >= n:
                raise SyntaxErr("unterminated string at line %d" % _line_of(text, i))
            i = j + 1
            continue
        if c == "'" and run_mode:
            j = text.find("'", i + 1)
            if j < 0:
                raise SyntaxErr("unterminated string at line %d" % _line_of(text, i))
            i = j + 1
            continue
        if not run_mode and text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if run_mode and c == "#" and (i == 0 or text[i - 1].isspace()):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise SyntaxErr("unmatched '{' at line %d" % _line_of(text, pos))


def match_bracket(text, pos):
    """text[pos] == '['; return index of the matching ']'."""
    depth = 0
    i = pos
    n = len(text)
    while i < n:
        c = text[i]
        if c in "\"'":
            j = i + 1
            while j < n and text[j] != c:
                if text[j] == "\\":
                    j += 1
                j += 1
            if j >= n:
                raise SyntaxErr("unterminated string at line %d" % _line_of(text, i))
            i = j + 1
            continue
        if text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if c == "[":
            depth += 1
        elif c == "]":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    raise SyntaxErr("unmatched '[' at line %d" % _line_of(text, pos))


def _skip_ws(text, i, newlines=True):
    n = len(text)
    while i < n:
        if text[i] in " \t\r" or (newlines and text[i] == "\n"):
            i += 1
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            if j < 0:
                raise SyntaxErr("unterminated comment")
            i = j + 2
        elif text[i] == "#" and newlines:
            j = text.find("\n", i)
            i = n if j < 0 else j
        else:
            break
    return i


IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _clean_run(body):
    lines = body.split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return textwrap.dedent("\n".join(lines))


def _read_line_value(text, i):
    """Read a scalar field value up to end of line. Returns (value, end)."""
    n = len(text)
    if i < n and text[i] in "\"'":
        q = text[i]
        j = i + 1
        buf = []
        while j < n and text[j] != q:
            if text[j] == "\n":
                raise SyntaxErr("unterminated string at line %d" % _line_of(text, i))
            if text[j] == "\\" and j + 1 < n:
                buf.append(text[j + 1])
                j += 2
                continue
            buf.append(text[j])
            j += 1
        if j >= n:
            raise SyntaxErr("unterminated string at line %d" % _line_of(text, i))
        j += 1
        k = _skip_ws(text, j, newlines=False)
        if k < n and text[k] == ";":
            k += 1
        k = _skip_ws(text, k, newlines=False)
        if k < n and text[k] not in "\n}":
            raise SyntaxErr("unexpected text after value at line %d" % _line_of(text, k))
        return "".join(buf), k
    j = i
    depth = 0
    while j < n and text[j] != "\n":
        if text.startswith("${", j):
            depth += 1
            j += 2
            continue
        if text[j] == "}":
            if depth == 0:
                break
            depth -= 1
        j += 1
    val = text[i:j]
    c = val.find("//")
    if c >= 0 and (c == 0 or val[c - 1] != ":"):
        val = val[:c]
    val = val.strip()
    if val.endswith(";"):
        val = val[:-1].strip()
    return val, j


def parse_pipeline(text):
    tasks = {}
    order = []
    i = 0
    n = len(text)
    while True:
        i = _skip_ws(text, i)
        if i >= n:
            break
        m = IDENT.match(text, i)
        if not m or m.group(0) != "task":
            raise SyntaxErr("expected 'task' at line %d" % _line_of(text, i))
        i = _skip_ws(text, m.end())
        m = IDENT.match(text, i)
        if not m:
            raise SyntaxErr("expected task name at line %d" % _line_of(text, i))
        name = m.group(0)
        tline = _line_of(text, i)
        i = _skip_ws(text, m.end())
        if i >= n or text[i] != "{":
            raise SyntaxErr("expected '{' after task name at line %d" % _line_of(text, i))
        end = match_brace(text, i)
        task = parse_task_body(name, text, i + 1, end, tline)
        if name in tasks:
            from .errors import InvalidPipe
            raise InvalidPipe("duplicate task '%s'" % name)
        tasks[name] = task
        order.append(name)
        i = end + 1
    return tasks


def parse_task_body(name, text, start, end, tline):
    task = Task(name, tline)
    i = start
    while True:
        i = _skip_ws(text, i)
        while i < end and text[i] in ";,":
            i = _skip_ws(text, i + 1)
        if i >= end:
            break
        m = IDENT.match(text, i, end)
        if not m:
            raise SyntaxErr("unexpected character %r in task '%s' at line %d" % (text[i], name, _line_of(text, i)))
        field = m.group(0)
        fline = _line_of(text, i)
        if field not in FIELDS:
            raise SyntaxErr("unknown field '%s' in task '%s' at line %d" % (field, name, fline))
        if field in task.fields:
            raise SyntaxErr("duplicate field '%s' in task '%s' at line %d" % (field, name, fline))
        task.fields.add(field)
        i = _skip_ws(text, m.end(), newlines=False)
        if i < end and text[i] == ":":
            i += 1
        i = _skip_ws(text, i, newlines=field not in ("output", "timeout"))
        if field == "inputs":
            if i >= end or text[i] != "[":
                raise SyntaxErr("expected '[' after 'inputs' in task '%s' at line %d" % (name, fline))
            bend = match_bracket(text, i)
            if bend > end:
                raise SyntaxErr("unmatched '[' in task '%s'" % name)
            from .cache import parse_inputs
            task.inputs = parse_inputs(text[i + 1:bend], _line_of(text, i))
            i = bend + 1
            continue
        if field == "cache":
            if i >= end or text[i] != "{":
                raise SyntaxErr("expected '{' after 'cache' in task '%s' at line %d" % (name, fline))
            bend = match_brace(text, i)
            if bend > end:
                raise SyntaxErr("unmatched brace in task '%s'" % name)
            from .cache import parse_cache_block
            task.cache = parse_cache_block(text[i + 1:bend], _line_of(text, i))
            i = bend + 1
            continue
        if field in ("params", "run", "success", "requires"):
            if i < end and text[i] == "{":
                bend = match_brace(text, i, run_mode=(field == "run"))
                if bend > end:
                    raise SyntaxErr("unmatched brace in task '%s'" % name)
                body = text[i + 1:bend]
                bline = _line_of(text, i)
                i = bend + 1
            elif field in ("requires", "run"):
                j = text.find("\n", i)
                if j < 0 or j > end:
                    j = end
                body = text[i:j]
                bline = _line_of(text, i)
                i = j
            else:
                raise SyntaxErr("expected '{' after '%s' in task '%s' at line %d" % (field, name, fline))
            if field == "params":
                task.params = parse_params(body, bline)
            elif field == "run":
                task.run = _clean_run(body)
            elif field == "success":
                task.success = parse_success(body, bline)
            else:
                task.requires = parse_statements(body, bline)
        else:
            val, i = _read_line_value(text, i)
            if i > end:
                i = end
            if field == "output":
                if val == "":
                    raise SyntaxErr("empty output in task '%s' at line %d" % (name, fline))
                task.output = val
            else:
                try:
                    task.timeout = float(val)
                except ValueError:
                    raise SyntaxErr("invalid timeout %r in task '%s' at line %d" % (val, name, fline))
                if task.timeout < 0:
                    raise SyntaxErr("negative timeout in task '%s'" % name)
    return task
