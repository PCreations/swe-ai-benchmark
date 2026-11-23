"""Parser for the structural part of ``.pipe`` files."""
import re
import textwrap

from .errors import PipeSyntaxError
from .exprparser import Parser, contains_return

FIELDS = ("params", "run", "success", "requires", "output", "timeout", "inputs", "cache")
IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class Param:
    def __init__(self, name, typ, default_node):
        self.name = name
        self.type = typ
        self.default_node = default_node  # None if no default


class Task:
    def __init__(self, name):
        self.name = name
        self.params = []  # list[Param]
        self.run = None  # str script or None
        self.success = []  # list of (name, stmts, is_block)
        self.requires = None  # list of statements or None
        self.output = None  # raw string or None
        self.timeout = None  # float or None
        self.inputs = None  # list of str patterns or None
        self.cache = None  # raw dict or None
        self.fields = set()

    def param(self, name):
        for p in self.params:
            if p.name == name:
                return p
        return None


class Scanner:
    def __init__(self, text):
        self.text = text
        self.pos = 0
        self.n = len(text)

    def line(self, pos=None):
        return self.text.count("\n", 0, self.pos if pos is None else pos) + 1

    def err(self, msg):
        return PipeSyntaxError("line %d: %s" % (self.line(), msg))

    def skip(self, newlines=True):
        t = self.text
        while self.pos < self.n:
            c = t[self.pos]
            if c == "\n" and not newlines:
                return
            if c.isspace():
                self.pos += 1
            elif t.startswith("//", self.pos):
                j = t.find("\n", self.pos)
                self.pos = self.n if j < 0 else j
            elif t.startswith("/*", self.pos):
                j = t.find("*/", self.pos + 2)
                if j < 0:
                    raise self.err("unterminated comment")
                self.pos = j + 2
            else:
                return

    def peek(self):
        return self.text[self.pos] if self.pos < self.n else ""

    def accept(self, ch):
        if self.peek() == ch:
            self.pos += 1
            return True
        return False

    def expect(self, ch):
        if not self.accept(ch):
            found = self.peek() or "end of file"
            raise self.err("expected %r but found %r" % (ch, found))

    def ident(self):
        m = IDENT_RE.match(self.text, self.pos)
        if not m:
            found = self.peek() or "end of file"
            raise self.err("expected identifier but found %r" % found)
        self.pos = m.end()
        return m.group(0)

    def expr_block(self):
        """Read a ``{...}`` block (expression syntax). Returns inner text."""
        t = self.text
        start = self.pos
        self.expect("{")
        depth = 1
        i = self.pos
        while i < self.n:
            c = t[i]
            if c in "\"'":
                j = i + 1
                while j < self.n and t[j] != c:
                    j += 2 if t[j] == "\\" else 1
                if j >= self.n:
                    self.pos = start
                    raise self.err("unterminated string")
                i = j + 1
                continue
            if t.startswith("//", i):
                j = t.find("\n", i)
                i = self.n if j < 0 else j
                continue
            if t.startswith("/*", i):
                j = t.find("*/", i + 2)
                if j < 0:
                    raise self.err("unterminated comment")
                i = j + 2
                continue
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    self.pos = i + 1
                    return t[start + 1:i]
            i += 1
        self.pos = start
        raise self.err("unterminated block")

    def shell_block(self):
        """Read a ``{...}`` block with shell quoting rules. Returns inner text."""
        t = self.text
        start = self.pos
        self.expect("{")
        depth = 1
        i = self.pos
        at_word_start = True
        while i < self.n:
            c = t[i]
            if c == "\\":
                i += 2
                at_word_start = False
                continue
            if c == "'":
                j = t.find("'", i + 1)
                if j < 0:
                    self.pos = start
                    raise self.err("unterminated quote in run block")
                i = j + 1
                at_word_start = False
                continue
            if c == '"':
                j = i + 1
                while j < self.n and t[j] != '"':
                    j += 2 if t[j] == "\\" else 1
                if j >= self.n:
                    self.pos = start
                    raise self.err("unterminated quote in run block")
                i = j + 1
                at_word_start = False
                continue
            if c == "#" and at_word_start:
                j = t.find("\n", i)
                i = self.n if j < 0 else j
                continue
            if c == "/" and t.startswith("//", i) and t[:i].rsplit("\n", 1)[-1].strip() == "":
                j = t.find("\n", i)
                i = self.n if j < 0 else j
                continue
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    self.pos = i + 1
                    return t[start + 1:i]
            at_word_start = c.isspace() or c in ";|&()"
            i += 1
        self.pos = start
        raise self.err("unterminated run block")

    def rest_of_line(self):
        t = self.text
        i = self.pos
        while i < self.n and t[i] not in "\n}":
            if t.startswith("//", i):
                break
            i += 1
        s = t[self.pos:i]
        self.pos = i
        return s.strip().rstrip(";,").strip()

    def quoted(self):
        q = self.peek()
        t = self.text
        j = self.pos + 1
        buf = []
        while j < self.n and t[j] != q:
            if t[j] == "\\" and j + 1 < self.n:
                nx = t[j + 1]
                buf.append({"n": "\n", "t": "\t"}.get(nx, nx) if nx in "nt\"'\\" else "\\" + nx)
                j += 2
                continue
            buf.append(t[j])
            j += 1
        if j >= self.n:
            raise self.err("unterminated string")
        self.pos = j + 1
        return "".join(buf)


def clean_script(raw):
    lines = raw.split("\n")
    lines = [ln for ln in lines if not ln.strip().startswith("//")]
    text = textwrap.dedent("\n".join(lines))
    lines = text.split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(ln.rstrip() for ln in lines)


def parse_params(text):
    p = Parser(text)
    params = []
    names = set()
    seen_default = False
    while True:
        while p.accept_op(";") or p.accept_op(","):
            pass
        if p.at_eof():
            break
        name = p.expect_id()
        if name in names:
            raise PipeSyntaxError("duplicate parameter %r" % name)
        names.add(name)
        p.expect_op(":")
        typ = p.parse_type()
        default = None
        if p.accept_op("="):
            default = p.parse_expr()
            seen_default = True
        elif seen_default:
            raise PipeSyntaxError("parameter %r without a default follows a parameter "
                                  "with a default" % name)
        params.append(Param(name, typ, default))
        if not (p.is_op(";") or p.is_op(",") or p.at_eof() or p.peek()[0] == "id"):
            raise PipeSyntaxError("unexpected %s in params" % p.desc(p.peek()))
    return params


def parse_block_body(text, what):
    p = Parser(text)
    stmts = p.parse_statements(None)
    if not p.at_eof():
        raise PipeSyntaxError("unexpected %s in %s" % (p.desc(p.peek()), what))
    return stmts


def parse_success(text):
    p = Parser(text)
    entries = []
    names = set()
    while True:
        while p.accept_op(";") or p.accept_op(","):
            pass
        if p.at_eof():
            break
        name = p.expect_id()
        if name in names:
            raise PipeSyntaxError("duplicate success criterion %r" % name)
        names.add(name)
        p.expect_op(":")
        if p.accept_op("{"):
            body = p.parse_statements("}")
            p.expect_op("}")
            if not body:
                raise PipeSyntaxError("empty success criterion %r" % name)
            single_expr = len(body) == 1 and body[0][0] == "expr"
            if not single_expr and not contains_return(body):
                raise PipeSyntaxError("multiline success criterion %r must have a "
                                      "return" % name)
            entries.append((name, body))
        else:
            entries.append((name, [("expr", p.parse_expr())]))
    return entries


def parse_pipe(text):
    sc = Scanner(text)
    tasks = []
    while True:
        sc.skip()
        if sc.pos >= sc.n:
            break
        kw = sc.ident()
        if kw != "task":
            raise sc.err("expected 'task' but found %r" % kw)
        sc.skip()
        task = Task(sc.ident())
        sc.skip()
        sc.expect("{")
        while True:
            sc.skip()
            if sc.accept("}"):
                break
            if sc.pos >= sc.n:
                raise sc.err("unterminated task %r" % task.name)
            field = sc.ident()
            if field not in FIELDS:
                raise sc.err("unknown field %r in task %r" % (field, task.name))
            if field in task.fields:
                raise sc.err("duplicate field %r in task %r" % (field, task.name))
            task.fields.add(field)
            sc.skip()
            sc.accept(":")
            sc.skip()
            line = sc.line()
            try:
                parse_field(sc, task, field)
            except PipeSyntaxError as e:
                if e.msg.startswith("line "):
                    raise
                raise PipeSyntaxError("line %d: task %r field %r: %s"
                                      % (line, task.name, field, e.msg))
            sc.skip(newlines=False)
            while sc.accept(";") or sc.accept(","):
                sc.skip(newlines=False)
        if "run" not in task.fields and "requires" not in task.fields:
            raise PipeSyntaxError("task %r must have a run or requires field" % task.name)
        tasks.append(task)
    return tasks


def parse_field(sc, task, field):
    if field == "params":
        if sc.peek() != "{":
            raise sc.err("expected '{' after params")
        task.params = parse_params(sc.expr_block())
    elif field == "run":
        if sc.peek() == "{":
            task.run = clean_script(sc.shell_block())
        elif sc.peek() in "\"'" and sc.peek():
            task.run = sc.quoted()
        else:
            raise sc.err("expected '{' after run")
    elif field == "success":
        if sc.peek() != "{":
            raise sc.err("expected '{' after success")
        task.success = parse_success(sc.expr_block())
    elif field == "requires":
        if sc.peek() == "{":
            task.requires = parse_block_body(sc.expr_block(), "requires")
        else:
            text = sc.rest_of_line()
            if not text:
                raise sc.err("empty requires")
            task.requires = parse_block_body(text, "requires")
    elif field == "output":
        if sc.peek() and sc.peek() in "\"'":
            val = sc.quoted()
        else:
            val = sc.rest_of_line()
        if not val:
            raise sc.err("empty output")
        task.output = val
    elif field == "inputs":
        if sc.peek() != "[":
            raise sc.err("expected '[' after inputs")
        val = parse_value(sc)
        for v in val:
            if not isinstance(v, str):
                raise sc.err("inputs must be a list of strings")
        task.inputs = val
    elif field == "cache":
        if sc.peek() != "{":
            raise sc.err("expected '{' after cache")
        task.cache = parse_value(sc)
    elif field == "timeout":
        val = sc.rest_of_line()
        try:
            task.timeout = float(val)
        except ValueError:
            raise sc.err("invalid timeout %r" % val)
        if task.timeout < 0:
            raise sc.err("invalid timeout %r" % val)


def _skip_cfg(sc, newlines=True):
    """Skip whitespace and comments (``//``, ``/* */`` and ``#``) in config values."""
    while True:
        sc.skip(newlines)
        if sc.peek() == "#":
            j = sc.text.find("\n", sc.pos)
            sc.pos = sc.n if j < 0 else j
            continue
        return


def _scan_bare(sc):
    """Scan an unquoted scalar; ``${...}`` interpolations may contain braces."""
    t = sc.text
    i = sc.pos
    while i < sc.n:
        c = t[i]
        if c == "$" and t.startswith("${", i):
            j = t.find("}", i + 2)
            if j < 0:
                raise sc.err("unterminated interpolation")
            i = j + 1
            continue
        if c in ",;\n]}[{":
            break
        if (t.startswith("//", i) or t.startswith("/*", i)) and (
                i == sc.pos or t[i - 1].isspace()):
            break
        if c == "#" and (i == sc.pos or t[i - 1].isspace()):
            break
        if c in "\"'" and i > sc.pos:
            # embedded quoted section (e.g. data_"x".txt)
            j = t.find(c, i + 1)
            if j < 0:
                break
            i = j + 1
            continue
        i += 1
    raw = t[sc.pos:i]
    sc.pos = i
    return raw.strip()


def _convert_bare(raw):
    low = raw.lower()
    if low == "true":
        return True
    if low == "false":
        return False
    if low in ("null", "none"):
        return None
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        pass
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        return raw[1:-1]
    return raw


def _set_key(sc, obj, key, value):
    parts = key.split(".")
    cur = obj
    for part in parts[:-1]:
        nxt = cur.get(part)
        if nxt is None:
            nxt = cur[part] = {}
        elif not isinstance(nxt, dict):
            raise sc.err("duplicate key %r" % key)
        cur = nxt
    if parts[-1] in cur:
        raise sc.err("duplicate key %r" % key)
    cur[parts[-1]] = value


KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_\-]*(?:\.[A-Za-z_][A-Za-z0-9_\-]*)*")


def parse_value(sc, allow_empty=False):
    """Parse a simple config value: object, list, string, number or bool."""
    if allow_empty:
        _skip_cfg(sc, newlines=False)
        if sc.pos >= sc.n or sc.peek() in "\n,;}":
            return None
    _skip_cfg(sc)
    c = sc.peek()
    if c == "{":
        sc.pos += 1
        obj = {}
        while True:
            _skip_cfg(sc)
            while sc.accept(",") or sc.accept(";"):
                _skip_cfg(sc)
            if sc.accept("}"):
                return obj
            if sc.pos >= sc.n:
                raise sc.err("unterminated block")
            if sc.peek() in "\"'":
                key = sc.quoted()
            else:
                m = KEY_RE.match(sc.text, sc.pos)
                if not m:
                    raise sc.err("expected identifier but found %r" % sc.peek())
                key = m.group(0)
                sc.pos = m.end()
            _skip_cfg(sc, newlines=False)
            if not (sc.accept(":") or sc.accept("=")):
                if sc.peek() == "{":
                    # ``key { ... }`` without a separator
                    _set_key(sc, obj, key, parse_value(sc))
                    continue
                raise sc.err("expected ':' after %r" % key)
            _set_key(sc, obj, key, parse_value(sc, allow_empty=True))
    if c == "[":
        sc.pos += 1
        items = []
        while True:
            _skip_cfg(sc)
            while sc.accept(",") or sc.accept(";"):
                _skip_cfg(sc)
            if sc.accept("]"):
                return items
            if sc.pos >= sc.n:
                raise sc.err("unterminated list")
            items.append(parse_value(sc))
    if c and c in "\"'":
        return sc.quoted()
    raw = _scan_bare(sc)
    if not raw:
        raise sc.err("expected a value but found %r" % (sc.peek() or "end of file"))
    return _convert_bare(raw)
