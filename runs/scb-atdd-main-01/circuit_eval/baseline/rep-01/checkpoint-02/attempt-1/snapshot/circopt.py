#!/usr/bin/env python3
"""circopt - combinational circuit tool (check, eval)."""
from __future__ import annotations

import json
import sys

VERSION = "0.1.0"

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_PARSE = 2
EXIT_VALIDATION = 3
EXIT_INTERNAL = 4


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------

class CircError(Exception):
    type_name = "InternalError"
    exit_code = EXIT_INTERNAL

    def __init__(self, message, file=None, line=None, col=None):
        super().__init__(message)
        self.message = message
        self.file = file
        self.line = line
        self.col = col


def _mk(name, code):
    cls = type(name, (CircError,), {"type_name": name, "exit_code": code})
    return cls


CliUsageError = _mk("CliUsageError", EXIT_USAGE)
FileNotFoundErr = _mk("FileNotFoundError", EXIT_USAGE)
CircParseError = _mk("CircParseError", EXIT_PARSE)
DeclarationAfterAssignmentError = _mk("DeclarationAfterAssignmentError", EXIT_VALIDATION)
DuplicateNameError = _mk("DuplicateNameError", EXIT_VALIDATION)
UndefinedNameError = _mk("UndefinedNameError", EXIT_VALIDATION)
UnassignedSignalError = _mk("UnassignedSignalError", EXIT_VALIDATION)
InputAssignmentError = _mk("InputAssignmentError", EXIT_VALIDATION)
MultipleAssignmentError = _mk("MultipleAssignmentError", EXIT_VALIDATION)
ArityError = _mk("ArityError", EXIT_VALIDATION)
CycleError = _mk("CycleError", EXIT_VALIDATION)
MissingInputError = _mk("MissingInputError", EXIT_USAGE)
UnknownInputError = _mk("UnknownInputError", EXIT_USAGE)
InputValueParseError = _mk("InputValueParseError", EXIT_PARSE)


# ---------------------------------------------------------------------------
# Circuit model
# ---------------------------------------------------------------------------

# operator -> (min arity, max arity or None)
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

KEYWORDS = {"input", "output", "wire"}


class Expr:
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


class Circuit:
    def __init__(self):
        self.inputs = []
        self.outputs = []
        self.wires = []
        self.assigns = {}  # name -> Expr
        self.assign_order = []


# ---------------------------------------------------------------------------
# Lexer / parser
# ---------------------------------------------------------------------------

def _is_ident_start(c):
    return c.isascii() and (c.isalpha() or c == "_")


def _is_ident_char(c):
    return c.isascii() and (c.isalnum() or c == "_")


def tokenize_line(text, lineno, path):
    """Return list of (kind, value, col). Kinds: id, num, '(', ')', ',', '='."""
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
        col = i + 1
        if _is_ident_start(c):
            j = i
            while j < n and _is_ident_char(text[j]):
                j += 1
            toks.append(("id", text[i:j], col))
            i = j
            continue
        if c.isdigit():
            j = i
            while j < n and _is_ident_char(text[j]):
                j += 1
            word = text[i:j]
            if not word.isdigit():
                raise CircParseError(
                    "invalid identifier '%s' (identifiers cannot start with a digit)" % word,
                    path, lineno, col)
            toks.append(("num", word, col))
            i = j
            continue
        if c in "(),=":
            toks.append((c, c, col))
            i += 1
            continue
        if c in "[]":
            raise CircParseError(
                "brackets '[' and ']' are not supported in scalar .circ files",
                path, lineno, col)
        raise CircParseError("unexpected character %r" % c, path, lineno, col)
    return toks


class _ExprParser:
    def __init__(self, toks, pos, lineno, path, eol_col):
        self.toks = toks
        self.pos = pos
        self.lineno = lineno
        self.path = path
        self.eol_col = eol_col

    def err(self, msg, col=None):
        if col is None:
            col = self.eol_col
        raise CircParseError(msg, self.path, self.lineno, col)

    def peek(self):
        if self.pos < len(self.toks):
            return self.toks[self.pos]
        return None

    def next(self):
        t = self.peek()
        if t is None:
            self.err("unexpected end of line")
        self.pos += 1
        return t

    def parse_expr(self):
        t = self.next()
        kind, val, col = t
        if kind == "num":
            if val not in ("0", "1"):
                self.err("invalid literal '%s' (only 0 and 1 are allowed)" % val, col)
            return Const(int(val), self.lineno, col)
        if kind == "id":
            nxt = self.peek()
            if nxt is not None and nxt[0] == "(":
                op = val.upper()
                if op not in OPERATORS:
                    self.err("unknown operator '%s'" % val, col)
                self.pos += 1  # consume '('
                args = []
                t2 = self.peek()
                if t2 is not None and t2[0] == ")":
                    self.pos += 1
                    return Call(op, args, self.lineno, col)
                while True:
                    args.append(self.parse_expr())
                    t2 = self.peek()
                    if t2 is None:
                        self.err("expected ',' or ')' but reached end of line")
                    if t2[0] == ",":
                        self.pos += 1
                        continue
                    if t2[0] == ")":
                        self.pos += 1
                        break
                    self.err("expected ',' or ')' but found '%s'" % t2[1], t2[2])
                return Call(op, args, self.lineno, col)
            if val == "X":
                self.err("literal X value is not allowed in .circ files", col)
            if val.lower() in KEYWORDS:
                self.err("keyword '%s' cannot be used in an expression" % val, col)
            return Ident(val, self.lineno, col)
        self.err("unexpected token '%s'" % val, col)


def parse_circ(text, path):
    circ = Circuit()
    declared = {}  # name -> kind
    deferred = []  # semantic errors in order of appearance
    seen_assignment = False

    lines = text.split("\n")
    for idx, raw in enumerate(lines):
        lineno = idx + 1
        line = raw.rstrip("\r")
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        toks = tokenize_line(line, lineno, path)
        if not toks:
            continue
        eol_col = max(1, len(line.split("#", 1)[0].rstrip()))
        first = toks[0]
        if first[0] == "id" and first[1].lower() in KEYWORDS and not (
                len(toks) > 1 and toks[1][0] == "="):
            kind = first[1].lower()
            names = []
            for t in toks[1:]:
                if t[0] == ",":
                    continue
                if t[0] != "id":
                    raise CircParseError(
                        "expected identifier in %s declaration, found '%s'" % (kind, t[1]),
                        path, lineno, t[2])
                if t[1].lower() in KEYWORDS:
                    raise CircParseError(
                        "keyword '%s' cannot be used as a signal name" % t[1],
                        path, lineno, t[2])
                names.append(t)
            if not names:
                raise CircParseError("empty %s declaration" % kind, path, lineno, eol_col)
            if seen_assignment:
                deferred.append(DeclarationAfterAssignmentError(
                    "%s declaration after assignment" % kind, path, lineno, first[2]))
            for _, name, col in names:
                if name in declared:
                    deferred.append(DuplicateNameError(
                        "duplicate name '%s' (already declared as %s)" % (name, declared[name]),
                        path, lineno, col))
                    continue
                declared[name] = kind
                {"input": circ.inputs, "output": circ.outputs, "wire": circ.wires}[kind].append(name)
            continue

        # assignment
        if first[0] != "id":
            raise CircParseError("expected declaration or assignment, found '%s'" % first[1],
                                 path, lineno, first[2])
        if len(toks) < 2 or toks[1][0] != "=":
            if len(toks) < 2:
                raise CircParseError("expected '=' after '%s'" % first[1], path, lineno, eol_col)
            raise CircParseError("expected '=' but found '%s'" % toks[1][1],
                                 path, lineno, toks[1][2])
        if first[1].lower() in KEYWORDS:
            raise CircParseError("keyword '%s' cannot be assigned" % first[1],
                                 path, lineno, first[2])
        p = _ExprParser(toks, 2, lineno, path, eol_col)
        if p.peek() is None:
            p.err("missing expression after '='")
        expr = p.parse_expr()
        if p.peek() is not None:
            t = p.peek()
            p.err("unexpected token '%s' after expression" % t[1], t[2])
        seen_assignment = True
        lhs = first[1]
        circ.assign_order.append((lhs, expr, lineno, first[2]))

    if deferred:
        raise deferred[0]
    validate(circ, declared, path)
    return circ


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def _walk(expr):
    stack = [expr]
    while stack:
        e = stack.pop()
        yield e
        if isinstance(e, Call):
            stack.extend(reversed(e.args))


def validate(circ, declared, path):
    for lhs, expr, lineno, col in circ.assign_order:
        kind = declared.get(lhs)
        if kind is None:
            raise UndefinedNameError("assignment to undeclared signal '%s'" % lhs,
                                     path, lineno, col)
        if kind == "input":
            raise InputAssignmentError("cannot assign to input '%s'" % lhs, path, lineno, col)
        if lhs in circ.assigns:
            raise MultipleAssignmentError("signal '%s' is assigned more than once" % lhs,
                                          path, lineno, col)
        circ.assigns[lhs] = expr
        for e in _walk(expr):
            if isinstance(e, Ident) and e.name not in declared:
                raise UndefinedNameError("undefined signal '%s'" % e.name, path, e.line, e.col)
            if isinstance(e, Call):
                lo, hi = OPERATORS[e.op]
                n = len(e.args)
                if n < lo or (hi is not None and n > hi):
                    if hi == lo:
                        want = "exactly %d" % lo
                    else:
                        want = "at least %d" % lo
                    raise ArityError("%s expects %s argument(s), got %d" % (e.op, want, n),
                                     path, e.line, e.col)

    for name in circ.outputs + circ.wires:
        if name not in circ.assigns:
            raise UnassignedSignalError("signal '%s' (%s) is never assigned"
                                        % (name, declared[name]), path, None, None)

    # cycle detection (iterative DFS)
    deps = {}
    for name, expr in circ.assigns.items():
        ds = []
        seen = set()
        for e in _walk(expr):
            if isinstance(e, Ident) and e.name in circ.assigns and e.name not in seen:
                seen.add(e.name)
                ds.append(e.name)
        deps[name] = ds

    WHITE, GRAY, BLACK = 0, 1, 2
    color = {n: WHITE for n in deps}
    for root in [n for n, _, _, _ in circ.assign_order]:
        if color[root] != WHITE:
            continue
        path_stack = [root]
        iters = [iter(deps[root])]
        color[root] = GRAY
        while iters:
            try:
                nxt = next(iters[-1])
            except StopIteration:
                color[path_stack.pop()] = BLACK
                iters.pop()
                continue
            if color[nxt] == GRAY:
                i = path_stack.index(nxt)
                cyc = path_stack[i:] + [nxt]
                raise CycleError("combinational cycle detected: " + " -> ".join(cyc),
                                 path, None, None)
            if color[nxt] == WHITE:
                color[nxt] = GRAY
                path_stack.append(nxt)
                iters.append(iter(deps[nxt]))


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

HELP_TEXT = """\
usage: circopt.py [--help] [--version] [--json] <command> [args]

Combinational circuit tool.

Global flags:
  --help       Show this help and exit
  --version    Show version and exit
  --json       Emit exactly one JSON object on stdout

Commands:
  check <file.circ>   Parse and validate a .circ circuit file
  eval <file.circ> [--set name=value ...] [--default 0|1] [--allow-extra]
                      Evaluate the circuit with the given 0/1 inputs

Exit codes:
  0 success, 1 usage error, 2 parse error, 3 validation error,
  4 internal error, 10 non-equivalence
"""

COMMANDS = {"check", "eval"}
VALUE_FLAGS = {"--set", "--default"}
COMMAND_FLAGS = {"eval": {"--set", "--default", "--allow-extra"}}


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
        sys.stderr.write("%serror: %s: %s\n" % (loc, err.type_name, err.message))
    return err.exit_code


def read_file(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        raise FileNotFoundErr("file not found: %s" % path, path, None, None)
    except IsADirectoryError:
        raise FileNotFoundErr("not a file: %s" % path, path, None, None)
    except UnicodeDecodeError as e:
        raise CircParseError("file is not valid UTF-8: %s" % e, path, 1, 1)
    except OSError as e:
        raise FileNotFoundErr("cannot read file %s: %s" % (path, e), path, None, None)


def sig_list(names):
    return [{"name": n, "msb": 0, "lsb": 0} for n in sorted(names)]


def cmd_check(args, json_mode):
    if len(args) != 1:
        if not args:
            raise CliUsageError("check: missing required argument <file.circ>")
        raise CliUsageError("check: unexpected extra arguments: %s" % " ".join(args[1:]))
    path = args[0]
    text = read_file(path)
    circ = parse_circ(text, path)
    if json_mode:
        emit_json({
            "ok": True,
            "command": "check",
            "format": "circ",
            "inputs": sig_list(circ.inputs),
            "outputs": sig_list(circ.outputs),
        })
    else:
        sys.stdout.write("OK: %s\n" % path)
        sys.stdout.write("inputs: %s\n" % " ".join(sorted(circ.inputs)))
        sys.stdout.write("outputs: %s\n" % " ".join(sorted(circ.outputs)))
    return EXIT_OK


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------

def _apply_op(op, vals):
    if op == "NOT":
        return 1 - vals[0]
    if op == "BUF":
        return vals[0]
    if op in ("AND", "NAND"):
        r = 1 if all(vals) else 0
    elif op in ("OR", "NOR"):
        r = 1 if any(vals) else 0
    else:  # XOR / XNOR
        r = 0
        for v in vals:
            r ^= v
    if op in ("NAND", "NOR", "XNOR"):
        r = 1 - r
    return r


def _eval_expr(expr, values):
    """Iterative post-order evaluation of an expression tree."""
    stack = [(expr, False)]
    out = []
    while stack:
        e, done = stack.pop()
        if isinstance(e, Const):
            out.append(e.value)
        elif isinstance(e, Ident):
            out.append(values[e.name])
        elif not done:
            stack.append((e, True))
            for a in reversed(e.args):
                stack.append((a, False))
        else:
            n = len(e.args)
            args = out[len(out) - n:]
            del out[len(out) - n:]
            out.append(_apply_op(e.op, args))
    return out[0]


def evaluate(circ, input_values):
    """Evaluate all assigned signals; returns dict name -> 0/1."""
    values = dict(input_values)
    for root in [n for n, _, _, _ in circ.assign_order]:
        stack = [root]
        while stack:
            name = stack[-1]
            if name in values:
                stack.pop()
                continue
            expr = circ.assigns[name]
            pending = [e.name for e in _walk(expr)
                       if isinstance(e, Ident) and e.name not in values]
            if pending:
                stack.extend(pending)
                continue
            values[name] = _eval_expr(expr, values)
            stack.pop()
    return values


def parse_bit(text, what):
    t = text.strip()
    if t in ("0", "1"):
        return int(t)
    raise InputValueParseError("invalid value %r for %s (expected 0 or 1)" % (text, what))


def cmd_eval(args, opts, json_mode):
    if len(args) != 1:
        if not args:
            raise CliUsageError("eval: missing required argument <file.circ>")
        raise CliUsageError("eval: unexpected extra arguments: %s" % " ".join(args[1:]))
    sets = []
    default = None
    allow_extra = False
    for flag, val in opts:
        if flag == "--set":
            if val is None:
                raise CliUsageError("--set requires an argument name=value")
            if "=" not in val:
                raise CliUsageError("--set expects name=value, got %r" % val)
            name, v = val.split("=", 1)
            name = name.strip()
            if not name:
                raise CliUsageError("--set expects name=value, got %r" % val)
            sets.append((name, v))
        elif flag == "--default":
            if val is None:
                raise CliUsageError("--default requires a value (0 or 1)")
            if val.strip() not in ("0", "1"):
                raise InputValueParseError("--default expects 0 or 1, got %r" % val)
            default = int(val.strip())
        elif flag == "--allow-extra":
            if val is not None:
                raise CliUsageError("--allow-extra does not take a value")
            allow_extra = True
    path = args[0]
    text = read_file(path)
    circ = parse_circ(text, path)
    inputs = set(circ.inputs)
    given = {}
    for name, v in sets:
        bit = parse_bit(v, "input '%s'" % name)
        if name not in inputs:
            if allow_extra:
                continue
            raise UnknownInputError("unknown input '%s'" % name)
        given[name] = bit
    missing = [n for n in circ.inputs if n not in given]
    if missing:
        if default is None:
            raise MissingInputError("missing value for input(s): %s"
                                    % ", ".join(sorted(missing)))
        for n in missing:
            given[n] = default
    values = evaluate(circ, given)
    outs = sorted(circ.outputs)
    if json_mode:
        emit_json({
            "ok": True,
            "command": "eval",
            "mode": "2val",
            "radix": "bin",
            "outputs": [{"name": n, "msb": 0, "lsb": 0, "value": str(values[n])}
                        for n in outs],
        })
    else:
        for n in outs:
            sys.stdout.write("%s=%d\n" % (n, values[n]))
    return EXIT_OK


def main(argv):
    json_mode = "--json" in argv
    want_help = False
    want_version = False
    command = None
    positional = []
    unknown_flag = None
    after_dd = False
    opts = []  # (flag, value) for command-specific flags
    i = 0
    while i < len(argv):
        a = argv[i]
        i += 1
        if not after_dd and a == "--":
            after_dd = True
            continue
        if not after_dd and a.startswith("-") and a != "-":
            flag, eq, inline = a.partition("=")
            if a == "--json":
                pass
            elif a in ("--help", "-h"):
                want_help = True
            elif a == "--version":
                want_version = True
            elif flag in VALUE_FLAGS:
                if eq:
                    opts.append((flag, inline))
                elif i < len(argv):
                    opts.append((flag, argv[i]))
                    i += 1
                else:
                    opts.append((flag, None))
            elif flag == "--allow-extra":
                opts.append((flag, inline if eq else None))
            elif unknown_flag is None:
                unknown_flag = a
            continue
        if command is None:
            command = a
        else:
            positional.append(a)

    if want_help:
        sys.stdout.write(HELP_TEXT)
        return EXIT_OK
    if want_version:
        if json_mode:
            emit_json({"ok": True, "command": "__version__", "version": VERSION})
        else:
            sys.stdout.write(VERSION + "\n")
        return EXIT_OK

    cmd_name = "__cli__"
    try:
        if command is None:
            if unknown_flag is not None:
                raise CliUsageError("unknown flag '%s'" % unknown_flag)
            raise CliUsageError("no command given (try --help)")
        if command not in COMMANDS:
            raise CliUsageError("unknown command '%s'" % command)
        cmd_name = command
        if unknown_flag is not None:
            raise CliUsageError("unknown flag '%s' for command '%s'" % (unknown_flag, command))
        allowed = COMMAND_FLAGS.get(command, set())
        for flag, _ in opts:
            if flag not in allowed:
                raise CliUsageError("unknown flag '%s' for command '%s'" % (flag, command))
        if command == "check":
            return cmd_check(positional, json_mode)
        if command == "eval":
            return cmd_eval(positional, opts, json_mode)
        raise CliUsageError("unknown command '%s'" % command)
    except CircError as e:
        return report_error(e, cmd_name, json_mode)
    except Exception as e:  # pragma: no cover - internal failure
        err = CircError("internal error: %s: %s" % (type(e).__name__, e))
        return report_error(err, cmd_name, json_mode)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
