"""Parser for .pipe files (top-level task structure)."""
import re
import textwrap

from .errors import PipeSyntaxError, InvalidPipe
from .lang import unescape, Parser, parse_expression, has_return

MISSING = object()
WORD_RE = re.compile(r"[A-Za-z_]\w*")


class Param:
    def __init__(self, name, typ, default_node):
        self.name = name
        self.type = typ
        self.default_node = default_node  # AST or MISSING
        self.default = MISSING  # evaluated during validation


class Task:
    def __init__(self, name):
        self.name = name
        self.params = []
        self.run = None
        self.success = []  # list of (name, kind, ast); kind in ('expr', 'block')
        self.requires = None
        self.output = None
        self.timeout = None
        self.inputs = None  # list of raw pattern strings or None
        self.cache = None  # raw dict from the pipe file or None
        self.cache_cfg = None  # effective cache config (None: not cacheable)
        self.variant_decls = {}  # name -> (base task name, overrides) from requires
        self.variants = {}  # name -> derived Task with overridden cache settings

    def param_names(self):
        return [p.name for p in self.params]


class Scanner:
    def __init__(self, text):
        self.s = text
        self.i = 0
        self.n = len(text)

    def eof(self):
        return self.i >= self.n

    def line_no(self):
        return self.s.count("\n", 0, self.i) + 1

    def err(self, msg):
        return PipeSyntaxError(f"line {self.line_no()}: {msg}")

    def skip(self, newlines=True):
        s = self.s
        while self.i < self.n:
            c = s[self.i]
            if c == "\n" and not newlines:
                break
            if c.isspace():
                self.i += 1
            elif s.startswith("//", self.i) or c == "#":
                j = s.find("\n", self.i)
                self.i = self.n if j < 0 else j
            elif s.startswith("/*", self.i):
                j = s.find("*/", self.i + 2)
                if j < 0:
                    raise self.err("unterminated comment")
                self.i = j + 2
            else:
                break

    def peek(self):
        return self.s[self.i] if self.i < self.n else ""

    def word(self):
        m = WORD_RE.match(self.s, self.i)
        if not m:
            return None
        self.i = m.end()
        return m.group()

    def expect(self, ch):
        if self.peek() != ch:
            found = self.peek() or "end of file"
            raise self.err(f"expected {ch!r} but found {found!r}")
        self.i += 1

    def block(self, mode):
        """Read a balanced {...} block starting at the current '{'; return inner text."""
        s = self.s
        if self.peek() != "{":
            raise self.err("expected '{'")
        start = self.i
        depth = 0
        j = self.i
        quote = None
        while j < self.n:
            c = s[j]
            if quote:
                if c == "\\" and not (mode == "shell" and quote == "'"):
                    j += 2
                    continue
                if c == quote:
                    quote = None
                j += 1
                continue
            if c in "\"'":
                quote = c
            elif mode == "expr" and s.startswith("//", j):
                k = s.find("\n", j)
                j = self.n if k < 0 else k
                continue
            elif mode == "shell" and c == "#" and (j == 0 or s[j - 1].isspace()):
                k = s.find("\n", j)
                j = self.n if k < 0 else k
                continue
            elif mode == "shell" and c == "\\":
                j += 2
                continue
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    self.i = j + 1
                    return s[start + 1:j]
            j += 1
        self.i = start
        raise self.err("unclosed '{'")

    def bracket(self):
        """Read a balanced [...] including the brackets; return the text."""
        s = self.s
        if self.peek() != "[":
            raise self.err("expected '['")
        start = self.i
        depth = 0
        j = self.i
        quote = None
        while j < self.n:
            c = s[j]
            if quote:
                if c == "\\":
                    j += 2
                    continue
                if c == quote:
                    quote = None
                j += 1
                continue
            if c in "\"'":
                quote = c
            elif s.startswith("//", j) or c == "#":
                k = s.find("\n", j)
                j = self.n if k < 0 else k
                continue
            elif c in "[{(":
                depth += 1
            elif c in "]})":
                depth -= 1
                if depth == 0:
                    self.i = j + 1
                    return s[start:j + 1]
            j += 1
        raise self.err("unclosed '['")

    def quoted(self):
        q = self.peek()
        j = self.i + 1
        while j < self.n:
            c = self.s[j]
            if c == "\\":
                j += 2
                continue
            if c == q:
                val = self.s[self.i + 1:j]
                self.i = j + 1
                return val
            if c == "\n":
                break
            j += 1
        raise self.err("unterminated string")

    def scalar(self):
        """Read a scalar field value (quoted string or rest of line)."""
        self.skip(newlines=False)
        if self.peek() in ("\"", "'"):
            return self.quoted()
        j = self.s.find("\n", self.i)
        if j < 0:
            j = self.n
        val = self.s[self.i:j]
        # do not swallow a closing brace of the task on the same line
        depth = 0
        cut = len(val)
        for k, c in enumerate(val):
            if c == "{":
                depth += 1
            elif c == "}":
                if depth == 0:
                    cut = k
                    break
                depth -= 1
        val = val[:cut]
        self.i += cut
        val = val.strip().rstrip(";").strip()
        if not val:
            raise self.err("missing value")
        return val


def dedent_run(text):
    text = textwrap.dedent(text)
    lines = text.split("\n")
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


def parse_params(text):
    p = Parser(text)
    params = []
    seen_default = False
    names = set()
    while not p.eof():
        if p.at_op(";") or p.at_op(","):
            p.i += 1
            continue
        name = p.expect_id()
        p.expect_op(":")
        typ = p.parse_type()
        default = MISSING
        if p.at_op("="):
            p.i += 1
            default = p.parse_expr()
        if default is MISSING:
            if seen_default:
                raise PipeSyntaxError(
                    f"parameter {name!r} without default follows a parameter with a default")
        else:
            seen_default = True
        if name in names:
            raise PipeSyntaxError(f"duplicate parameter {name!r}")
        names.add(name)
        params.append(Param(name, typ, default))
    return params


def parse_success(text):
    sc = Scanner(text)
    entries = []
    names = set()
    while True:
        sc.skip()
        if sc.eof():
            break
        if sc.peek() in (";", ","):
            sc.i += 1
            continue
        name = sc.word()
        if not name:
            raise sc.err(f"expected success criteria name, found {sc.peek()!r}")
        sc.skip(newlines=False)
        sc.expect(":")
        sc.skip()
        if sc.peek() == "{":
            body = sc.block("expr")
            stmts = Parser(body).parse_program()
            if has_return(stmts):
                entries.append((name, "block", stmts))
            elif (len(stmts) == 1 and stmts[0][0] == "expr"
                  and "\n" not in body.strip()):
                entries.append((name, "expr", stmts[0][1]))
            else:
                raise PipeSyntaxError(
                    f"multiline success criteria {name!r} must have a return")
        else:
            # single-line expression up to newline/';' at depth 0
            s = sc.s
            j = sc.i
            depth = 0
            quote = None
            while j < sc.n:
                c = s[j]
                if quote:
                    if c == "\\":
                        j += 2
                        continue
                    if c == quote:
                        quote = None
                elif c in "\"'":
                    quote = c
                elif c in "([{":
                    depth += 1
                elif c in ")]}":
                    depth -= 1
                elif depth <= 0 and (c == "\n" or c == ";"):
                    break
                j += 1
            expr_text = s[sc.i:j]
            sc.i = j
            entries.append((name, "expr", parse_expression(expr_text)))
        if name in names:
            raise PipeSyntaxError(f"duplicate success criteria {name!r}")
        names.add(name)
    return entries


FIELDS = ("params", "run", "success", "requires", "output", "timeout",
          "inputs", "cache")


def literal_value(node):
    k = node[0]
    if k in ("num", "bool", "str"):
        return node[1]
    if k == "unary" and node[1] == "-" and node[2][0] == "num":
        return -node[2][1]
    if k == "list":
        return [literal_value(e) for e in node[1]]
    if k == "var":
        return node[1]  # bare word, treated as a string
    raise PipeSyntaxError("expected a literal value")


def _raw_list_items(text):
    """Split '[a, "b", ${x}.o]' into items; bare items are kept verbatim."""
    inner = text.strip()
    if not (inner.startswith("[") and inner.endswith("]")):
        raise PipeSyntaxError("expected a list")
    inner = inner[1:-1]
    items, cur, quote, i = [], [], None, 0
    while i < len(inner):
        ch = inner[i]
        if quote:
            cur.append(ch)
            if ch == "\\" and i + 1 < len(inner):
                cur.append(inner[i + 1])
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            cur.append(ch)
        elif ch in ",\n":
            items.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
        i += 1
    if quote:
        raise PipeSyntaxError("unterminated string in list")
    items.append("".join(cur))
    out = []
    for it in items:
        it = it.strip()
        if not it:
            continue
        if len(it) >= 2 and it[0] in "\"'" and it[-1] == it[0]:
            out.append(unescape(it[1:-1]))
        elif it[0] in "\"'" or "[" in it or "]" in it:
            raise PipeSyntaxError(f"invalid list item {it!r}")
        else:
            out.append(it)
    return out


def parse_input_list(text):
    try:
        vals = literal_value(parse_expression(text))
    except PipeSyntaxError:
        return _raw_list_items(text)
    return vals


def parse_dict_block(text):
    """Parse 'key: value' entries (values: literal, [list] or {nested})."""
    sc = Scanner(text)
    out = {}
    while True:
        sc.skip()
        if sc.eof():
            break
        if sc.peek() in (";", ","):
            sc.i += 1
            continue
        key = sc.word()
        if not key:
            raise sc.err(f"expected key, found {sc.peek()!r}")
        sc.skip(newlines=False)
        sc.expect(":")
        sc.skip()
        c = sc.peek()
        if c == "{":
            val = parse_dict_block(sc.block("expr"))
        elif c == "[":
            val = literal_value(parse_expression(sc.bracket()))
        else:
            s = sc.s
            j = sc.i
            quote = None
            while j < sc.n:
                ch = s[j]
                if quote:
                    if ch == "\\":
                        j += 2
                        continue
                    if ch == quote:
                        quote = None
                elif ch in "\"'":
                    quote = ch
                elif ch in "\n;,#" or s.startswith("//", j):
                    break
                j += 1
            raw = s[sc.i:j].strip()
            sc.i = j
            if not raw:
                raise sc.err(f"missing value for {key!r}")
            val = literal_value(parse_expression(raw))
        if key in out:
            raise PipeSyntaxError(f"duplicate key {key!r}")
        out[key] = val
    return out


def parse_pipe(text):
    sc = Scanner(text)
    tasks = {}
    problems = []
    while True:
        sc.skip()
        if sc.eof():
            break
        kw = sc.word()
        if kw != "task":
            raise sc.err(f"expected 'task', found {kw or sc.peek()!r}")
        sc.skip()
        name = sc.word()
        if not name:
            raise sc.err("expected task name")
        sc.skip()
        sc.expect("{")
        task = Task(name)
        seen = set()
        while True:
            sc.skip()
            if sc.eof():
                raise sc.err(f"unclosed task {name!r}")
            if sc.peek() == "}":
                sc.i += 1
                break
            if sc.peek() in (";", ","):
                sc.i += 1
                continue
            field = sc.word()
            if field not in FIELDS:
                raise sc.err(f"unknown field {field or sc.peek()!r} in task {name!r}")
            if field in seen:
                raise sc.err(f"duplicate field {field!r} in task {name!r}")
            seen.add(field)
            sc.skip()
            if sc.peek() == ":":
                sc.i += 1
            if field in ("params", "run", "success", "requires"):
                sc.skip()
                if sc.peek() != "{":
                    raise sc.err(f"expected '{{' after {field!r}")
                body = sc.block("shell" if field == "run" else "expr")
                if field == "params":
                    task.params = parse_params(body)
                elif field == "run":
                    task.run = dedent_run(body)
                elif field == "success":
                    task.success = parse_success(body)
                else:
                    task.requires = Parser(body).parse_program()
            elif field == "inputs":
                sc.skip()
                if sc.peek() != "[":
                    raise sc.err("expected '[' after 'inputs'")
                vals = parse_input_list(sc.bracket())
                if not all(isinstance(v, str) for v in vals):
                    raise sc.err(f"inputs of task {name!r} must be strings")
                task.inputs = vals
            elif field == "cache":
                sc.skip()
                if sc.peek() != "{":
                    raise sc.err("expected '{' after 'cache'")
                task.cache = parse_dict_block(sc.block("expr"))
            elif field == "output":
                task.output = sc.scalar()
            else:
                val = sc.scalar()
                try:
                    task.timeout = float(val)
                except ValueError:
                    raise sc.err(f"invalid timeout {val!r}")
                if task.timeout <= 0:
                    raise sc.err(f"invalid timeout {val!r}")
        if name in tasks:
            problems.append(f"duplicate task {name!r}")
        if task.run is None and task.requires is None:
            problems.append(f"task {name!r} needs a 'run' or 'requires' field")
        tasks[name] = task
    if problems:
        raise InvalidPipe(problems[0])
    return tasks
