"""Top-level parser for .pipe files."""
import re
from dataclasses import dataclass, field

from .errors import PipeSyntaxError
from . import lang
from .cache import parse_list, parse_object


@dataclass
class Task:
    name: str
    params: list = field(default_factory=list)
    run: str = None
    success: list = field(default_factory=list)
    requires: list = None
    output: str = None
    timeout: float = None
    inputs: list = None
    cache: dict = None
    line: int = 0


FIELDS = {"params", "run", "success", "requires", "output", "timeout",
          "inputs", "cache"}


class Scanner:
    def __init__(self, text):
        self.text = text
        self.i = 0

    @property
    def line(self):
        return self.text.count("\n", 0, self.i) + 1

    def skip_ws(self):
        t = self.text
        while self.i < len(t):
            if t[self.i].isspace():
                self.i += 1
            elif t.startswith("//", self.i) or t[self.i] == "#":
                while self.i < len(t) and t[self.i] != "\n":
                    self.i += 1
            elif t.startswith("/*", self.i):
                j = t.find("*/", self.i + 2)
                if j < 0:
                    raise PipeSyntaxError("unterminated comment")
                self.i = j + 2
            else:
                break

    def eof(self):
        self.skip_ws()
        return self.i >= len(self.text)

    def ident(self):
        self.skip_ws()
        m = re.compile(r"[A-Za-z_][A-Za-z0-9_]*").match(self.text, self.i)
        if not m:
            raise PipeSyntaxError(f"expected identifier at line {self.line}")
        self.i = m.end()
        return m.group(0)

    def peek_char(self):
        self.skip_ws()
        return self.text[self.i] if self.i < len(self.text) else ""

    def expect(self, ch):
        if self.peek_char() != ch:
            raise PipeSyntaxError(f"expected '{ch}' at line {self.line}")
        self.i += 1

    def braced(self):
        """Read a balanced {...} block and return inner raw text and its start line."""
        self.expect("{")
        start = self.i
        start_line = self.line
        depth = 1
        t = self.text
        quote = None
        while self.i < len(t):
            c = t[self.i]
            if quote:
                if c == "\\" and quote == '"':
                    self.i += 2
                    continue
                if c == quote:
                    quote = None
            elif c in "\"'":
                # treat apostrophes inside words (e.g. don't) as literal
                if c == "'" and self.i > 0 and t[self.i - 1].isalnum():
                    pass
                else:
                    quote = c
            elif c == "\\":
                self.i += 2
                continue
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    inner = t[start:self.i]
                    self.i += 1
                    return inner, start_line - 1
            self.i += 1
        raise PipeSyntaxError(f"unbalanced braces starting at line {start_line}")

    def bracketed(self):
        """Read a balanced [...] block and return it including brackets."""
        self.skip_ws()
        if self.peek_char() != "[":
            raise PipeSyntaxError(f"expected '[' at line {self.line}")
        start = self.i
        depth = 0
        quote = None
        t = self.text
        while self.i < len(t):
            c = t[self.i]
            if quote:
                if c == "\\" and quote == '"':
                    self.i += 2
                    continue
                if c == quote:
                    quote = None
            elif c in "\"'":
                quote = c
            elif c == "[":
                depth += 1
            elif c == "]":
                depth -= 1
                if depth == 0:
                    self.i += 1
                    return t[start:self.i]
            self.i += 1
        raise PipeSyntaxError("unbalanced brackets")

    def rest_of_line(self):
        self.skip_ws()
        j = self.text.find("\n", self.i)
        if j < 0:
            j = len(self.text)
        val = self.text[self.i:j]
        # stop at closing brace of task if on same line
        self.i = j
        return val


def _strip_value(raw):
    v = raw.strip()
    # remove trailing comment
    v = re.sub(r"\s//.*$", "", v).strip()
    if v.endswith(";"):
        v = v[:-1].strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        v = v[1:-1]
    return v


def _unmatched_close(raw):
    depth = 0
    quote = None
    for k, c in enumerate(raw):
        if quote:
            if c == quote:
                quote = None
        elif c in "\"'":
            quote = c
        elif c == "{":
            depth += 1
        elif c == "}":
            if depth == 0:
                return k
            depth -= 1
    return None


def parse_pipe(text):
    sc = Scanner(text)
    tasks = {}
    order = []
    while not sc.eof():
        kw = sc.ident()
        if kw != "task":
            raise PipeSyntaxError(f"expected 'task' but got {kw!r} at line {sc.line}")
        name = sc.ident()
        task = Task(name=name, line=sc.line)
        sc.expect("{")
        seen = set()
        while True:
            ch = sc.peek_char()
            if ch == "":
                raise PipeSyntaxError(f"unterminated task {name!r}")
            if ch == "}":
                sc.i += 1
                break
            if ch in ";,":
                sc.i += 1
                continue
            fname = sc.ident()
            if fname not in FIELDS:
                raise PipeSyntaxError(f"unknown field {fname!r} in task {name!r}")
            if fname in seen:
                raise PipeSyntaxError(f"duplicate field {fname!r} in task {name!r}")
            seen.add(fname)
            if sc.peek_char() == ":":
                sc.i += 1
            if fname == "inputs":
                items = parse_list(sc.bracketed())
                if not all(isinstance(x, str) for x in items):
                    raise PipeSyntaxError(f"inputs of task {name!r} must be strings")
                task.inputs = items
            elif fname == "cache":
                inner, _ = sc.braced()
                task.cache = parse_object(inner)
            elif fname in ("params", "run", "success", "requires"):
                inner, off = sc.braced()
                if fname == "params":
                    task.params = lang.parse_params(inner, off)
                elif fname == "run":
                    task.run = inner
                elif fname == "success":
                    task.success = lang.parse_success(inner, off)
                else:
                    task.requires = lang.parse_statements(inner, off)
            else:
                raw = sc.rest_of_line()
                # allow `output: x }` on one line
                k = _unmatched_close(raw)
                if k is not None:
                    sc.i -= len(raw) - k
                    raw = raw[:k]
                val = _strip_value(raw)
                if fname == "output":
                    task.output = val if val else None
                else:
                    try:
                        task.timeout = float(val)
                    except ValueError:
                        raise PipeSyntaxError(f"invalid timeout {val!r} in task {name!r}")
        if name in tasks:
            raise PipeSyntaxError(f"duplicate task {name!r}")
        tasks[name] = task
        order.append(name)
    return tasks
