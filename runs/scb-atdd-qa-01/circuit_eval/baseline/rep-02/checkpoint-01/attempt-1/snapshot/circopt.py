#!/usr/bin/env python3
"""circopt - combinational circuit tool (check / analysis)."""
import json
import os
import sys

VERSION = "0.1.0"

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_PARSE = 2
EXIT_VALIDATION = 3
EXIT_INTERNAL = 4
EXIT_NONEQUIV = 10


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class CircoptError(Exception):
    type_name = "InternalError"
    exit_code = EXIT_INTERNAL

    def __init__(self, message, file=None, line=None, col=None):
        super().__init__(message)
        self.message = message
        self.file = file
        self.line = line
        self.col = col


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


# ---------------------------------------------------------------------------
# Circuit model
# ---------------------------------------------------------------------------

KEYWORDS = ("input", "output", "wire")

# op name -> (min arity, max arity or None)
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


class Expr(object):
    pass


class Ident(Expr):
    def __init__(self, name, line, col):
        self.name, self.line, self.col = name, line, col


class Const(Expr):
    def __init__(self, value, line, col):
        self.value, self.line, self.col = value, line, col


class Call(Expr):
    def __init__(self, op, args, line, col):
        self.op, self.args, self.line, self.col = op, args, line, col


class Assignment(object):
    def __init__(self, lhs, expr, line, col):
        self.lhs, self.expr, self.line, self.col = lhs, expr, line, col


class Circuit(object):
    def __init__(self):
        self.inputs = []   # names in declaration order
        self.outputs = []
        self.wires = []
        self.assignments = []  # list of Assignment, file order
        self.kind = {}  # name -> 'input' | 'output' | 'wire'

    def assign_map(self):
        return {a.lhs: a for a in self.assignments}


def expr_names(expr, out=None):
    if out is None:
        out = []
    if isinstance(expr, Ident):
        out.append(expr)
    elif isinstance(expr, Call):
        for a in expr.args:
            expr_names(a, out)
    return out


# ---------------------------------------------------------------------------
# Lexer / parser for scalar .circ
# ---------------------------------------------------------------------------

def _is_ident_start(c):
    return c.isalpha() or c == "_"


def _is_ident_char(c):
    return c.isalnum() or c == "_"


class Token(object):
    __slots__ = ("kind", "text", "col")

    def __init__(self, kind, text, col):
        self.kind, self.text, self.col = kind, text, col

    def __repr__(self):
        return "Token(%s,%r,%d)" % (self.kind, self.text, self.col)


def tokenize_line(text, lineno, path):
    """Return list of tokens. Columns are 1-based."""
    toks = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\f\v":
            i += 1
            continue
        if c == "#":
            break
        if _is_ident_start(c):
            j = i + 1
            while j < n and _is_ident_char(text[j]):
                j += 1
            toks.append(Token("ident", text[i:j], i + 1))
            i = j
            continue
        if c.isdigit():
            j = i + 1
            while j < n and _is_ident_char(text[j]):
                j += 1
            toks.append(Token("number", text[i:j], i + 1))
            i = j
            continue
        if c in "(),=":
            toks.append(Token(c, c, i + 1))
            i += 1
            continue
        if c in "[]":
            raise CircParseError(
                "brackets are not supported in scalar .circ files", path, lineno, i + 1)
        raise CircParseError("unexpected character %r" % c, path, lineno, i + 1)
    return toks


class LineParser(object):
    def __init__(self, toks, text, lineno, path):
        self.toks = toks
        self.pos = 0
        self.lineno = lineno
        self.path = path
        stripped = text.rstrip()
        self.eol_col = max(1, len(stripped))

    def peek(self):
        if self.pos < len(self.toks):
            return self.toks[self.pos]
        return None

    def error(self, msg, tok=None):
        col = tok.col if tok is not None else self.eol_col
        raise CircParseError(msg, self.path, self.lineno, col)

    def next(self, what):
        t = self.peek()
        if t is None:
            self.error("unexpected end of line, expected %s" % what)
        self.pos += 1
        return t

    def expect(self, kind, what):
        t = self.next(what)
        if t.kind != kind:
            self.error("expected %s, got %r" % (what, t.text), t)
        return t

    def parse_expr(self):
        t = self.next("expression")
        if t.kind == "number":
            if t.text in ("0", "1"):
                return Const(int(t.text), self.lineno, t.col)
            self.error("invalid literal %r (only 0 and 1 are allowed)" % t.text, t)
        if t.kind == "ident":
            nxt = self.peek()
            if nxt is not None and nxt.kind == "(":
                op = t.text.upper()
                if op not in OPERATORS:
                    self.error("unknown operator %r" % t.text, t)
                self.pos += 1
                args = []
                nt = self.peek()
                if nt is not None and nt.kind == ")":
                    self.pos += 1
                else:
                    while True:
                        args.append(self.parse_expr())
                        sep = self.next("',' or ')'")
                        if sep.kind == ")":
                            break
                        if sep.kind != ",":
                            self.error("expected ',' or ')', got %r" % sep.text, sep)
                return Call(op, args, self.lineno, t.col)
            if t.text == "X":
                self.error("literal X values are not allowed in .circ files", t)
            if t.text.upper() in OPERATORS:
                pass  # treated as identifier name
            return Ident(t.text, self.lineno, t.col)
        self.error("expected expression, got %r" % t.text, t)

    def at_end(self):
        t = self.peek()
        if t is not None:
            self.error("unexpected token %r" % t.text, t)


def parse_circ(text, path):
    circ = Circuit()
    seen_assignment = False
    lines = text.split("\n")
    for idx, raw in enumerate(lines):
        lineno = idx + 1
        toks = tokenize_line(raw, lineno, path)
        if not toks:
            continue
        first = toks[0]
        is_decl = (first.kind == "ident" and first.text.lower() in KEYWORDS
                   and not (len(toks) > 1 and toks[1].kind == "="))
        p = LineParser(toks, raw, lineno, path)
        if is_decl:
            kw = first.text.lower()
            if len(toks) < 2:
                p.error("declaration '%s' requires at least one name" % kw)
            names = []
            for t in toks[1:]:
                if t.kind != "ident":
                    p.error("expected identifier in declaration, got %r" % t.text, t)
                if t.text.lower() in KEYWORDS:
                    p.error("keyword %r cannot be used as a name" % t.text, t)
                names.append(t)
            if seen_assignment:
                raise DeclarationAfterAssignmentError(
                    "declaration '%s' appears after an assignment" % kw,
                    path, lineno, first.col)
            for t in names:
                if t.text in circ.kind:
                    raise DuplicateNameError(
                        "duplicate name %r (already declared as %s)"
                        % (t.text, circ.kind[t.text]), path, lineno, t.col)
                circ.kind[t.text] = kw
                {"input": circ.inputs, "output": circ.outputs,
                 "wire": circ.wires}[kw].append(t.text)
            continue
        # assignment
        lhs = p.next("identifier")
        if lhs.kind != "ident":
            p.error("expected identifier at start of assignment, got %r" % lhs.text, lhs)
        p.expect("=", "'='")
        expr = p.parse_expr()
        p.at_end()
        seen_assignment = True
        circ.assignments.append(Assignment(lhs.text, expr, lineno, lhs.col))
    return circ


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def _check_arity(expr, path):
    if isinstance(expr, Call):
        lo, hi = OPERATORS[expr.op]
        n = len(expr.args)
        if n < lo or (hi is not None and n > hi):
            if hi == lo:
                req = "exactly %d" % lo
            else:
                req = "at least %d" % lo
            raise ArityError("%s expects %s argument(s), got %d" % (expr.op, req, n),
                             path, expr.line, expr.col)
        for a in expr.args:
            _check_arity(a, path)


def validate_circuit(circ, path):
    assigned = {}
    for a in circ.assignments:
        kind = circ.kind.get(a.lhs)
        if kind is None:
            raise UndefinedNameError("assignment to undeclared name %r" % a.lhs,
                                     path, a.line, a.col)
        if kind == "input":
            raise InputAssignmentError("cannot assign to input %r" % a.lhs,
                                       path, a.line, a.col)
        if a.lhs in assigned:
            raise MultipleAssignmentError(
                "signal %r assigned more than once (first at line %d)"
                % (a.lhs, assigned[a.lhs].line), path, a.line, a.col)
        assigned[a.lhs] = a
        for ident in expr_names(a.expr):
            if ident.name not in circ.kind:
                raise UndefinedNameError("undefined name %r" % ident.name,
                                         path, ident.line, ident.col)
        _check_arity(a.expr, path)
    for name in circ.outputs + circ.wires:
        if name not in assigned:
            raise UnassignedSignalError("signal %r is never assigned" % name, path)
    _check_cycles(circ, assigned, path)


def _check_cycles(circ, assigned, path):
    deps = {}
    for name, a in assigned.items():
        ds = []
        for ident in expr_names(a.expr):
            if ident.name in assigned and ident.name not in ds:
                ds.append(ident.name)
        deps[name] = ds
    WHITE, GRAY, BLACK = 0, 1, 2
    color = dict((n, WHITE) for n in deps)
    order = [a.lhs for a in circ.assignments]
    for root in order:
        if color[root] != WHITE:
            continue
        stack = [(root, iter(deps[root]))]
        trail = [root]
        color[root] = GRAY
        while stack:
            node, it = stack[-1]
            advanced = False
            for d in it:
                if color[d] == GRAY:
                    i = trail.index(d)
                    cyc = trail[i:] + [d]
                    raise CycleError("combinational cycle detected: %s"
                                     % " -> ".join(cyc), path,
                                     assigned[d].line, assigned[d].col)
                if color[d] == WHITE:
                    color[d] = GRAY
                    stack.append((d, iter(deps[d])))
                    trail.append(d)
                    advanced = True
                    break
            if not advanced:
                color[node] = BLACK
                stack.pop()
                trail.pop()


def load_circuit(path):
    if not os.path.isfile(path):
        raise FileNotFoundErr("file not found: %s" % path, path)
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except (IOError, OSError) as e:
        raise FileNotFoundErr("cannot read file %s: %s" % (path, e), path)
    except UnicodeDecodeError as e:
        raise CircParseError("file is not valid UTF-8: %s" % e, path, 1, 1)
    circ = parse_circ(text, path)
    validate_circuit(circ, path)
    return circ


def port_list(names):
    return [{"name": n, "msb": 0, "lsb": 0} for n in sorted(names)]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

HELP_TEXT = """\
usage: circopt [--help] [--version] [--json] <command> [args]

Combinational circuit checker / optimizer.

Global flags:
  --help       Show this help and exit
  --version    Show version and exit
  --json       Emit exactly one JSON object on stdout

Commands:
  check <file.circ>   Parse and validate a circuit file; report its interface

Exit codes:
  0  success
  1  CLI usage error (bad flags, unknown command, missing args, missing file)
  2  parse error
  3  validation error
  4  internal error
  10 non-equivalence
"""

COMMANDS = ("check",)


def emit_json(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")


def report_error(err, command, json_mode):
    if json_mode:
        emit_json({
            "ok": False,
            "command": command,
            "exit_code": err.exit_code,
            "error": {
                "type": err.type_name,
                "message": err.message,
                "file": err.file,
                "line": err.line,
                "col": err.col,
            },
        })
    else:
        loc = ""
        if err.file is not None:
            loc = err.file
            if err.line is not None:
                loc += ":%d" % err.line
                if err.col is not None:
                    loc += ":%d" % err.col
            loc += ": "
        sys.stderr.write("error: %s%s: %s\n" % (loc, err.type_name, err.message))
    return err.exit_code


def cmd_check(args, json_mode):
    if len(args) < 1:
        raise CliUsageError("check requires a circuit file argument")
    if len(args) > 1:
        raise CliUsageError("check takes exactly one file argument")
    path = args[0]
    circ = load_circuit(path)
    if json_mode:
        emit_json({
            "ok": True,
            "command": "check",
            "format": "circ",
            "inputs": port_list(circ.inputs),
            "outputs": port_list(circ.outputs),
        })
    else:
        sys.stdout.write("OK: %s\n" % path)
        sys.stdout.write("inputs: %s\n" % " ".join(sorted(circ.inputs)))
        sys.stdout.write("outputs: %s\n" % " ".join(sorted(circ.outputs)))
    return EXIT_OK


COMMAND_FUNCS = {"check": cmd_check}


def main(argv):
    json_mode = "--json" in argv
    want_help = "--help" in argv or "-h" in argv
    want_version = "--version" in argv
    command = "__cli__"
    try:
        if want_help:
            sys.stdout.write(HELP_TEXT)
            return EXIT_OK
        positional = []
        unknown_flags = []
        for a in argv:
            if a in ("--json", "--version"):
                continue
            if a.startswith("-") and a != "-":
                unknown_flags.append(a)
            else:
                positional.append(a)
        if want_version and not positional:
            if unknown_flags:
                raise CliUsageError("unknown flag: %s" % unknown_flags[0])
            if json_mode:
                emit_json({"ok": True, "command": "__version__", "version": VERSION})
            else:
                sys.stdout.write(VERSION + "\n")
            return EXIT_OK
        if not positional:
            if unknown_flags:
                raise CliUsageError("unknown flag: %s" % unknown_flags[0])
            raise CliUsageError("no command given (try --help)")
        cmd = positional[0]
        if cmd not in COMMAND_FUNCS:
            raise CliUsageError("unknown command: %s" % cmd)
        command = cmd
        if want_version:
            if json_mode:
                emit_json({"ok": True, "command": "__version__", "version": VERSION})
            else:
                sys.stdout.write(VERSION + "\n")
            return EXIT_OK
        if unknown_flags:
            raise CliUsageError("unknown flag: %s" % unknown_flags[0])
        return COMMAND_FUNCS[cmd](positional[1:], json_mode)
    except CircoptError as e:
        return report_error(e, command, json_mode)
    except Exception as e:  # pragma: no cover - safety net
        err = CircoptError("internal error: %s: %s" % (type(e).__name__, e))
        return report_error(err, command, json_mode)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
