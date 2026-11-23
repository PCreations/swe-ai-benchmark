#!/usr/bin/env python3
"""circopt - combinational circuit checker / optimizer."""

import json
import os
import re
import sys

VERSION = "0.1.0"

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_PARSE = 2
EXIT_VALIDATION = 3
EXIT_INTERNAL = 4
EXIT_NONEQUIV = 10


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------

class CircoptError(Exception):
    type_name = "InternalError"
    exit_code = EXIT_INTERNAL

    def __init__(self, message, file=None, line=None, col=None):
        super().__init__(message)
        self.message = message
        self.file = file
        self.line = line
        self.col = col

    def to_dict(self):
        return {
            "type": self.type_name,
            "message": self.message,
            "file": self.file,
            "line": self.line,
            "col": self.col,
        }


def _err(name, code):
    return type(name, (CircoptError,), {"type_name": name, "exit_code": code})


CliUsageError = _err("CliUsageError", EXIT_USAGE)
FileNotFoundErr = _err("FileNotFoundError", EXIT_USAGE)
CircParseError = _err("CircParseError", EXIT_PARSE)
DeclarationAfterAssignmentError = _err("DeclarationAfterAssignmentError", EXIT_VALIDATION)
DuplicateNameError = _err("DuplicateNameError", EXIT_VALIDATION)
UndefinedNameError = _err("UndefinedNameError", EXIT_VALIDATION)
UnassignedSignalError = _err("UnassignedSignalError", EXIT_VALIDATION)
InputAssignmentError = _err("InputAssignmentError", EXIT_VALIDATION)
MultipleAssignmentError = _err("MultipleAssignmentError", EXIT_VALIDATION)
ArityError = _err("ArityError", EXIT_VALIDATION)
CycleError = _err("CycleError", EXIT_VALIDATION)


# --------------------------------------------------------------------------
# Circuit model
# --------------------------------------------------------------------------

# Operator name -> (min arity, max arity or None)
OPERATORS = {
    "NOT": (1, 1),
    "BUF": (1, 1),
    "AND": (2, None),
    "OR": (2, None),
    "XOR": (2, None),
    "NAND": (2, None),
    "NOR": (2, None),
    "XNOR": (2, None),
}

KEYWORDS = ("input", "output", "wire")


class Ident:
    __slots__ = ("name", "line", "col")

    def __init__(self, name, line, col):
        self.name, self.line, self.col = name, line, col


class Const:
    __slots__ = ("value", "line", "col")

    def __init__(self, value, line, col):
        self.value, self.line, self.col = value, line, col


class Call:
    __slots__ = ("op", "args", "line", "col")

    def __init__(self, op, args, line, col):
        self.op, self.args, self.line, self.col = op, args, line, col


class Signal:
    __slots__ = ("name", "kind", "line", "col")

    def __init__(self, name, kind, line, col):
        self.name, self.kind, self.line, self.col = name, kind, line, col


class Assignment:
    __slots__ = ("lhs", "expr", "line", "col")

    def __init__(self, lhs, expr, line, col):
        self.lhs, self.expr, self.line, self.col = lhs, expr, line, col


class Circuit:
    def __init__(self):
        self.inputs = []
        self.outputs = []
        self.wires = []
        self.signals = {}      # name -> Signal
        self.assigns = {}      # name -> Assignment (validated)
        self.assign_order = []


# --------------------------------------------------------------------------
# Lexer / parser
# --------------------------------------------------------------------------

TOKEN_RE = re.compile(
    r"(?P<ws>[ \t\r\f\v]+)"
    r"|(?P<ident>[A-Za-z_][A-Za-z0-9_]*)"
    r"|(?P<num>[0-9][A-Za-z0-9_]*)"
    r"|(?P<punct>[(),=])"
)


class Tok:
    __slots__ = ("kind", "text", "col")

    def __init__(self, kind, text, col):
        self.kind, self.text, self.col = kind, text, col

    def __repr__(self):
        return f"Tok({self.kind},{self.text!r},{self.col})"


def tokenize_line(text, lineno, path):
    toks = []
    pos = 0
    n = len(text)
    while pos < n:
        m = TOKEN_RE.match(text, pos)
        if not m:
            ch = text[pos]
            if ch in "[]":
                msg = f"brackets are not supported: unexpected '{ch}'"
            else:
                msg = f"unexpected character '{ch}'"
            raise CircParseError(msg, path, lineno, pos + 1)
        kind = m.lastgroup
        if kind != "ws":
            if kind == "num" and m.group() not in ("0", "1"):
                raise CircParseError(
                    f"invalid token '{m.group()}'", path, lineno, pos + 1)
            toks.append(Tok(kind, m.group(), pos + 1))
        pos = m.end()
    return toks


class LineParser:
    def __init__(self, toks, text, lineno, path):
        self.toks = toks
        self.i = 0
        self.text = text
        self.lineno = lineno
        self.path = path

    def eol_col(self):
        return max(1, len(self.text.rstrip()))

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else None

    def fail(self, msg, tok=None):
        col = tok.col if tok is not None else self.eol_col()
        raise CircParseError(msg, self.path, self.lineno, col)

    def next(self, what):
        t = self.peek()
        if t is None:
            self.fail(f"unexpected end of line, expected {what}")
        self.i += 1
        return t

    def expect_punct(self, p):
        t = self.peek()
        if t is None:
            self.fail(f"unexpected end of line, expected '{p}'")
        if t.kind != "punct" or t.text != p:
            self.fail(f"expected '{p}', found '{t.text}'", t)
        self.i += 1
        return t

    def parse_expr(self):
        t = self.next("expression")
        if t.kind == "num":
            return Const(int(t.text), self.lineno, t.col)
        if t.kind == "ident":
            nxt = self.peek()
            if nxt is not None and nxt.kind == "punct" and nxt.text == "(":
                op = t.text.upper()
                if op not in OPERATORS:
                    self.fail(f"unknown operator '{t.text}'", t)
                self.i += 1
                args = []
                close = self.peek()
                if close is not None and close.kind == "punct" and close.text == ")":
                    self.i += 1
                    return Call(op, args, self.lineno, t.col)
                while True:
                    args.append(self.parse_expr())
                    sep = self.peek()
                    if sep is None:
                        self.fail("unexpected end of line, expected ',' or ')'")
                    if sep.kind == "punct" and sep.text == ",":
                        self.i += 1
                        continue
                    if sep.kind == "punct" and sep.text == ")":
                        self.i += 1
                        break
                    self.fail(f"expected ',' or ')', found '{sep.text}'", sep)
                return Call(op, args, self.lineno, t.col)
            if t.text == "X":
                self.fail("literal X values are not allowed in .circ files", t)
            return Ident(t.text, self.lineno, t.col)
        self.fail(f"unexpected '{t.text}', expected expression", t)

    def at_end(self):
        t = self.peek()
        if t is not None:
            self.fail(f"unexpected '{t.text}' after expression", t)


def parse_circ(text, path):
    """Parse .circ text. Raises parse errors immediately; semantic errors
    are raised after the whole file has been parsed."""
    circ = Circuit()
    deferred = []
    raw_assigns = []
    seen_assignment = False

    for lineno, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        toks = tokenize_line(line, lineno, path)
        if not toks:
            continue
        p = LineParser(toks, line, lineno, path)
        first = toks[0]
        is_decl = (
            first.kind == "ident"
            and first.text.lower() in KEYWORDS
            and not (len(toks) > 1 and toks[1].kind == "punct" and toks[1].text == "=")
        )
        if is_decl:
            kind = first.text.lower()
            if len(toks) == 1:
                p.fail(f"'{first.text}' declaration requires at least one name")
            names = []
            for t in toks[1:]:
                if t.kind != "ident":
                    p.fail(f"expected identifier in declaration, found '{t.text}'", t)
                names.append(t)
            if seen_assignment:
                deferred.append(DeclarationAfterAssignmentError(
                    f"'{kind}' declaration after assignment", path, lineno, first.col))
            for t in names:
                if t.text in circ.signals:
                    deferred.append(DuplicateNameError(
                        f"duplicate name '{t.text}'", path, lineno, t.col))
                    continue
                sig = Signal(t.text, kind, lineno, t.col)
                circ.signals[t.text] = sig
                {"input": circ.inputs, "output": circ.outputs,
                 "wire": circ.wires}[kind].append(sig)
            continue

        # assignment
        lhs = p.next("identifier")
        if lhs.kind != "ident":
            p.fail(f"expected identifier, found '{lhs.text}'", lhs)
        p.expect_punct("=")
        expr = p.parse_expr()
        p.at_end()
        seen_assignment = True
        raw_assigns.append(Assignment(lhs.text, expr, lineno, lhs.col))

    if deferred:
        raise deferred[0]
    validate(circ, raw_assigns, path)
    return circ


def _walk(expr):
    stack = [expr]
    while stack:
        e = stack.pop()
        yield e
        if isinstance(e, Call):
            stack.extend(reversed(e.args))


def validate(circ, raw_assigns, path):
    sigs = circ.signals
    for a in raw_assigns:
        s = sigs.get(a.lhs)
        if s is None:
            raise UndefinedNameError(
                f"assignment to undeclared name '{a.lhs}'", path, a.line, a.col)
        if s.kind == "input":
            raise InputAssignmentError(
                f"cannot assign to input '{a.lhs}'", path, a.line, a.col)
        if a.lhs in circ.assigns:
            raise MultipleAssignmentError(
                f"'{a.lhs}' is assigned more than once", path, a.line, a.col)
        circ.assigns[a.lhs] = a
        circ.assign_order.append(a.lhs)
        for e in _walk(a.expr):
            if isinstance(e, Ident) and e.name not in sigs:
                raise UndefinedNameError(
                    f"undefined name '{e.name}'", path, e.line, e.col)
            if isinstance(e, Call):
                lo, hi = OPERATORS[e.op]
                n = len(e.args)
                if n < lo or (hi is not None and n > hi):
                    want = f"exactly {lo}" if lo == hi else f"at least {lo}"
                    raise ArityError(
                        f"{e.op} expects {want} argument(s), got {n}",
                        path, e.line, e.col)
    for s in circ.wires + circ.outputs:
        if s.name not in circ.assigns:
            raise UnassignedSignalError(
                f"'{s.name}' is never assigned", path, s.line, s.col)
    check_cycles(circ, path)


def deps_of(expr):
    out = []
    for e in _walk(expr):
        if isinstance(e, Ident) and e.name not in out:
            out.append(e.name)
    return out


def check_cycles(circ, path):
    deps = {n: [d for d in deps_of(a.expr) if d in circ.assigns]
            for n, a in circ.assigns.items()}
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {n: WHITE for n in deps}
    for root in circ.assign_order:
        if color[root] != WHITE:
            continue
        stack = [(root, iter(deps[root]))]
        pathlist = [root]
        color[root] = GRAY
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                color[node] = BLACK
                stack.pop()
                pathlist.pop()
                continue
            if color[nxt] == GRAY:
                idx = pathlist.index(nxt)
                cyc = pathlist[idx:] + [nxt]
                a = circ.assigns[nxt]
                raise CycleError("combinational cycle: " + " -> ".join(cyc),
                                 path, a.line, a.col)
            if color[nxt] == WHITE:
                color[nxt] = GRAY
                pathlist.append(nxt)
                stack.append((nxt, iter(deps[nxt])))


def load_circ(path):
    if not os.path.isfile(path):
        raise FileNotFoundErr(f"file not found: {path}", path)
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise FileNotFoundErr(f"cannot read file: {path}: {e}", path)
    return parse_circ(text, path)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

HELP = """usage: circopt.py [--help] [--version] [--json] <command> [args]

Commands:
  check <file.circ>     Parse and validate a circuit file

Global flags:
  --help                Show this help and exit
  --version             Show version and exit
  --json                Emit a single JSON object on stdout

Exit codes:
  0 success, 1 usage error, 2 parse error, 3 validation error,
  4 internal error, 10 non-equivalence
"""

COMMANDS = ("check",)


def sig_info(sigs):
    return [{"name": s.name, "msb": 0, "lsb": 0}
            for s in sorted(sigs, key=lambda s: s.name)]


def cmd_check(args, ctx):
    if len(args) != 1:
        raise CliUsageError("check requires exactly one file argument")
    circ = load_circ(args[0])
    result = {
        "format": "circ",
        "inputs": sig_info(circ.inputs),
        "outputs": sig_info(circ.outputs),
    }
    text = (
        f"OK: {args[0]}\n"
        f"inputs: {' '.join(s['name'] for s in result['inputs'])}\n"
        f"outputs: {' '.join(s['name'] for s in result['outputs'])}"
    )
    return result, text


HANDLERS = {"check": cmd_check}


def emit_json(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")


def main(argv):
    json_mode = "--json" in argv
    want_help = "--help" in argv or "-h" in argv
    command = "__cli__"

    def fail(err):
        if json_mode:
            emit_json({"ok": False, "command": command,
                       "exit_code": err.exit_code, "error": err.to_dict()})
        else:
            loc = ""
            if err.file:
                loc = err.file
                if err.line is not None:
                    loc += f":{err.line}"
                    if err.col is not None:
                        loc += f":{err.col}"
                loc += ": "
            sys.stderr.write(f"{loc}{err.type_name}: {err.message}\n")
        return err.exit_code

    if want_help:
        sys.stdout.write(HELP)
        return EXIT_OK

    try:
        positional = []
        version = False
        for a in argv:
            if a == "--json":
                continue
            if a == "--version":
                version = True
            elif a.startswith("-") and a != "-":
                raise CliUsageError(f"unknown flag: {a}")
            else:
                positional.append(a)

        if version and not positional:
            if json_mode:
                emit_json({"ok": True, "command": "__version__", "version": VERSION})
            else:
                sys.stdout.write(VERSION + "\n")
            return EXIT_OK

        if not positional:
            raise CliUsageError("no command given (try --help)")
        name = positional[0]
        if name not in HANDLERS:
            raise CliUsageError(f"unknown command: {name}")
        command = name
        if version:
            raise CliUsageError("--version cannot be combined with a command")
        result, text = HANDLERS[name](positional[1:], {"json": json_mode})
        if json_mode:
            out = {"ok": True, "command": command}
            out.update(result)
            emit_json(out)
        else:
            sys.stdout.write(text + "\n")
        return EXIT_OK
    except CircoptError as e:
        return fail(e)
    except Exception as e:  # pragma: no cover - safety net
        err = CircoptError(f"internal error: {type(e).__name__}: {e}")
        return fail(err)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
