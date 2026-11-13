"""Parser for the top-level structure of .pipe files."""
import re
import textwrap

from .errors import PipeSyntaxError, InvalidPipe
from .expr import tokenize, Parser, contains_return, read_string

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
MISSING = object()

FIELDS = ("params", "run", "success", "requires", "output", "timeout", "inputs", "cache")


class Param:
    def __init__(self, name, typ, default_expr):
        self.name = name
        self.type = typ
        self.default_expr = default_expr  # AST or None
        self.default = MISSING


class Task:
    def __init__(self, name, line):
        self.name = name
        self.line = line
        self.params = []          # list[Param]
        self.run = None           # str
        self.success = []         # list[(name, kind, ast)]
        self.requires = None      # list of statements
        self.output = None        # raw string
        self.timeout = None       # float
        self.inputs = None        # list[str] or None
        self.cache_raw = None     # dict parsed from cache block or None
        self.cache = None         # normalized cache config (set by validation)

    def param(self, name):
        for p in self.params:
            if p.name == name:
                return p
        return None


class Scanner:
    def __init__(self, text):
        self.s = text
        self.i = 0

    @property
    def line(self):
        return self.s.count("\n", 0, self.i) + 1

    def err(self, msg):
        raise PipeSyntaxError("%s (line %d)" % (msg, self.line))

    def eof(self):
        return self.i >= len(self.s)

    def skip(self, newlines=True):
        s = self.s
        while self.i < len(s):
            c = s[self.i]
            if c == "\n" and not newlines:
                return
            if c.isspace():
                self.i += 1
            elif s.startswith("//", self.i) or s.startswith("#", self.i):
                j = s.find("\n", self.i)
                self.i = len(s) if j < 0 else j
            elif s.startswith("/*", self.i):
                j = s.find("*/", self.i + 2)
                if j < 0:
                    self.err("unterminated comment")
                self.i = j + 2
            else:
                return

    def ident(self):
        m = _IDENT.match(self.s, self.i)
        if not m:
            self.err("expected identifier")
        self.i = m.end()
        return m.group(0)

    def peek(self):
        return self.s[self.i] if self.i < len(self.s) else ""

    def accept(self, ch):
        if self.peek() == ch:
            self.i += 1
            return True
        return False

    def expect(self, ch):
        if not self.accept(ch):
            self.err("expected '%s'" % ch)

    def block(self, shell=False, open_ch="{", close_ch="}"):
        """Extract balanced {...} content (opening brace at current position)."""
        s = self.s
        start_line = self.line
        self.expect(open_ch)
        start = self.i
        depth = 1
        i = self.i
        n = len(s)
        while i < n:
            c = s[i]
            if c in "\"'" or (shell and c == "`"):
                q = c
                i += 1
                esc = not (shell and q == "'")
                while i < n and s[i] != q:
                    if esc and s[i] == "\\":
                        i += 1
                    i += 1
                if i >= n:
                    raise PipeSyntaxError("unterminated quote in block starting at line %d" % start_line)
                i += 1
                continue
            if shell and c == "\\" and i + 1 < n:
                i += 2
                continue
            if shell and c == "#" and (i == start or s[i - 1].isspace() or s[i - 1] == ";"):
                j = s.find("\n", i)
                i = n if j < 0 else j
                continue
            if not shell and s.startswith("//", i):
                j = s.find("\n", i)
                i = n if j < 0 else j
                continue
            if not shell and s.startswith("/*", i):
                j = s.find("*/", i + 2)
                if j < 0:
                    raise PipeSyntaxError("unterminated comment")
                i = j + 2
                continue
            if c == open_ch:
                depth += 1
            elif c == close_ch:
                depth -= 1
                if depth == 0:
                    self.i = i + 1
                    return s[start:i], start_line
            i += 1
        raise PipeSyntaxError("unbalanced braces in block starting at line %d" % start_line)

    def rest_of_line(self):
        s = self.s
        j = self.i
        while j < len(s) and s[j] not in "\n}":
            if s.startswith("//", j):
                break
            j += 1
        val = s[self.i:j]
        self.i = j
        return val.strip().rstrip(";,").strip()


def parse_params(src, line):
    p = Parser(tokenize(src, line))
    params = []
    seen_default = False
    while not p.at_end():
        if p.accept_op(";") or p.accept_op(","):
            continue
        name = p.expect_id()
        p.expect_op(":")
        typ = p.parse_type()
        default = None
        if p.accept_op("="):
            default = p.parse_expr()
            seen_default = True
        elif seen_default:
            raise PipeSyntaxError("parameter %r without default follows a parameter with a default" % name)
        if any(x.name == name for x in params):
            raise PipeSyntaxError("duplicate parameter %r" % name)
        params.append(Param(name, typ, default))
        if not (p.at_end() or p.accept_op(";") or p.accept_op(",")):
            if p.peek().kind != "ID":
                p.fail("expected ';' or new parameter")
    return params


def parse_success(src, line):
    p = Parser(tokenize(src, line))
    out = []
    while not p.at_end():
        if p.accept_op(";") or p.accept_op(","):
            continue
        t = p.peek()
        if t.kind in ("ID", "STR"):
            p.next()
            name = t.val
        else:
            p.fail("expected success criteria name")
        p.expect_op(":")
        if p.is_op("{"):
            stmts = p.parse_block()
            if len(stmts) == 1 and stmts[0][0] == "expr":
                out.append((name, "expr", stmts[0][1]))
            elif stmts and contains_return(stmts):
                out.append((name, "block", stmts))
            else:
                raise PipeSyntaxError("success criteria %r must have a return statement" % name)
        else:
            out.append((name, "expr", p.parse_expr()))
        if any(n == name for n, _, _ in out[:-1]):
            raise PipeSyntaxError("duplicate success criteria %r" % name)
    return out


def _parse_bare_inputs(src, line):
    """Parse inputs entries that may be unquoted paths, separated by
    commas and/or newlines."""
    out = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c.isspace() or c == ",":
            i += 1
            continue
        if src.startswith("//", i) or c == "#":
            j = src.find("\n", i)
            i = n if j < 0 else j
            continue
        if src.startswith("/*", i):
            j = src.find("*/", i + 2)
            if j < 0:
                raise PipeSyntaxError("unterminated comment (line %d)" % line)
            i = j + 2
            continue
        if c in "\"'":
            val, i = read_string(src, i)
            out.append(val)
            continue
        j = i
        while j < n and src[j] not in ",\n" and not src.startswith("//", j):
            if src.startswith("${", j):
                k = src.find("}", j)
                if k < 0:
                    raise PipeSyntaxError("unterminated ${ reference in inputs (line %d)" % line)
                j = k + 1
                continue
            j += 1
        val = src[i:j].strip()
        if any(ch in val for ch in "\"'[]{}") and "${" not in val:
            raise InvalidPipe("inputs must be a list of strings")
        out.append(val)
        i = j
    return out


def parse_inputs(src, line):
    try:
        toks = tokenize("[" + src + "]", line)
        p = Parser(toks)
        e = p.parse_expr()
        ok = p.at_end()
    except PipeSyntaxError:
        ok = False
    if not ok:
        return _parse_bare_inputs(src, line)
    p = Parser(tokenize("[" + src + "]", line))
    e = p.parse_expr()
    if not p.at_end():
        p.fail("unexpected trailing input in inputs")
    out = []
    for item in e[1]:
        if item[0] != "lit" or not isinstance(item[1], str):
            raise InvalidPipe("inputs must be a list of strings")
        out.append(item[1])
    return out


def _config_value(p):
    t = p.peek()
    if t.kind == "OP" and t.val == "{":
        p.next()
        return _config_items(p, "}")
    if t.kind == "OP" and t.val == "[":
        p.next()
        items = []
        while True:
            if p.accept_op("]"):
                return items
            items.append(_config_value(p))
            if not p.accept_op(","):
                p.expect_op("]")
                return items
    if t.kind == "OP" and t.val == "-" and p.peek(1).kind == "NUM":
        p.next()
        return -p.next().val
    if t.kind in ("NUM", "STR"):
        p.next()
        return t.val
    if t.kind == "ID":
        p.next()
        low = t.val.lower()
        if low == "true":
            return True
        if low == "false":
            return False
        if low in ("null", "none"):
            return None
        return t.val
    p.fail("expected value")


def _config_items(p, end):
    out = {}
    while True:
        if end is None and p.at_end():
            return out
        if end is not None and p.accept_op(end):
            return out
        if p.accept_op(";") or p.accept_op(","):
            continue
        t = p.next()
        if t.kind not in ("ID", "STR"):
            p.i -= 1
            p.fail("expected key")
        p.expect_op(":")
        if t.val in out:
            raise PipeSyntaxError("duplicate key %r" % t.val)
        out[t.val] = _config_value(p)


def parse_config_block(src, line):
    return _config_items(Parser(tokenize(src, line)), None)


def parse_requires(src, line):
    return Parser(tokenize(src, line)).parse_program()


def dedent_run(src):
    lines = src.split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return textwrap.dedent("\n".join(lines))


def parse_pipe(text):
    sc = Scanner(text)
    tasks = {}
    order = []
    while True:
        sc.skip()
        if sc.eof():
            break
        kw = sc.ident()
        if kw != "task":
            sc.err("expected 'task', got %r" % kw)
        sc.skip()
        tline = sc.line
        name = sc.ident()
        sc.skip()
        task = Task(name, tline)
        sc.expect("{")
        seen = set()
        while True:
            sc.skip()
            if sc.eof():
                sc.err("unterminated task %r" % name)
            if sc.accept("}"):
                break
            if sc.peek() in ";,":
                sc.i += 1
                continue
            field = sc.ident()
            if field not in FIELDS:
                sc.err("unknown field %r in task %r" % (field, name))
            if field in seen:
                sc.err("duplicate field %r in task %r" % (field, name))
            seen.add(field)
            sc.skip(newlines=False)
            sc.accept(":")
            sc.skip()
            if field == "run":
                if sc.peek() == "{":
                    body, _ = sc.block(shell=True)
                else:
                    body = sc.rest_of_line()
                task.run = dedent_run(body)
            elif field in ("params", "success", "requires"):
                if sc.peek() == "{":
                    body, bl = sc.block()
                else:
                    if field != "requires":
                        sc.err("expected '{' after %s" % field)
                    bl = sc.line
                    body = sc.rest_of_line()
                if field == "params":
                    task.params = parse_params(body, bl)
                elif field == "success":
                    task.success = parse_success(body, bl)
                else:
                    task.requires = parse_requires(body, bl)
            elif field == "inputs":
                if sc.peek() != "[":
                    sc.err("expected '[' after inputs")
                body, bl = sc.block(open_ch="[", close_ch="]")
                task.inputs = parse_inputs(body, bl)
            elif field == "cache":
                if sc.peek() != "{":
                    sc.err("expected '{' after cache")
                body, bl = sc.block()
                task.cache_raw = parse_config_block(body, bl)
            elif field == "output":
                if sc.peek() in "\"'":
                    val, j = read_string(sc.s, sc.i)
                    sc.i = j
                else:
                    val = sc.rest_of_line()
                    if not val:
                        sc.err("empty output")
                task.output = val
            elif field == "timeout":
                val = sc.rest_of_line()
                try:
                    task.timeout = float(val)
                except ValueError:
                    sc.err("invalid timeout %r" % val)
                if task.timeout < 0:
                    sc.err("negative timeout")
        if task.run is None and task.requires is None:
            raise InvalidPipe("task %r must have a run or requires field" % name)
        if name in tasks:
            raise InvalidPipe("duplicate task %r" % name)
        tasks[name] = task
        order.append(name)
    return tasks
