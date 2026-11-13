#!/usr/bin/env python3
"""circopt - combinational circuit checker / optimizer CLI."""

import json
import sys

VERSION = "circopt 0.1.0"

HELP_TEXT = """usage: circopt.py [--help] [--version] [--json] <command> [args]

Commands:
  check <file.circ>     Parse and validate a .circ circuit file
  eval <file.circ> [--set name=value ...] [--default 0|1] [--allow-extra]
                        Evaluate the circuit (2-valued) for the given inputs

Global flags:
  --help                Show this help and exit
  --version             Show version and exit
  --json                Emit exactly one JSON object on stdout

Exit codes:
  0 success, 1 usage error, 2 parse error, 3 validation error,
  4 internal error, 10 non-equivalence
"""


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class CircError(Exception):
    type_name = "CircError"
    exit_code = 4

    def __init__(self, message, file=None, line=None, col=None):
        super().__init__(message)
        self.message = message
        self.file = file
        self.line = line
        self.col = col


class CliUsageError(CircError):
    type_name = "CliUsageError"
    exit_code = 1


class CircFileNotFoundError(CircError):
    type_name = "FileNotFoundError"
    exit_code = 1


class CircParseError(CircError):
    type_name = "CircParseError"
    exit_code = 2


class MissingInputError(CircError):
    type_name = "MissingInputError"
    exit_code = 1


class UnknownInputError(CircError):
    type_name = "UnknownInputError"
    exit_code = 1


class InputValueParseError(CircError):
    type_name = "InputValueParseError"
    exit_code = 2


class ValidationError(CircError):
    exit_code = 3


def _verr(name):
    return type(name, (ValidationError,), {"type_name": name})


DeclarationAfterAssignmentError = _verr("DeclarationAfterAssignmentError")
DuplicateNameError = _verr("DuplicateNameError")
UndefinedNameError = _verr("UndefinedNameError")
UnassignedSignalError = _verr("UnassignedSignalError")
InputAssignmentError = _verr("InputAssignmentError")
MultipleAssignmentError = _verr("MultipleAssignmentError")
ArityError = _verr("ArityError")
CycleError = _verr("CycleError")


# ---------------------------------------------------------------------------
# .circ parsing
# ---------------------------------------------------------------------------

KEYWORDS = ("input", "output", "wire")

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


class Tok:
    __slots__ = ("kind", "text", "col")

    def __init__(self, kind, text, col):
        self.kind = kind  # 'id', 'num', 'punct'
        self.text = text
        self.col = col  # 1-based


# Expression AST nodes: ("id", name, line, col) | ("lit", 0/1, line, col)
#                       | ("call", OPNAME, [args], line, col)


def _tokenize(line_text, lineno, path):
    toks = []
    i = 0
    n = len(line_text)
    while i < n:
        c = line_text[i]
        if c in " \t\r\f\v":
            i += 1
            continue
        if c.isalpha() or c == "_":
            j = i + 1
            while j < n and (line_text[j].isalnum() or line_text[j] == "_"):
                j += 1
            toks.append(Tok("id", line_text[i:j], i + 1))
            i = j
            continue
        if c.isdigit():
            j = i + 1
            while j < n and (line_text[j].isalnum() or line_text[j] == "_"):
                j += 1
            toks.append(Tok("num", line_text[i:j], i + 1))
            i = j
            continue
        if c in "(),=":
            toks.append(Tok("punct", c, i + 1))
            i += 1
            continue
        if c in "[]":
            raise CircParseError(
                "brackets are not supported in scalar .circ files", path, lineno, i + 1
            )
        raise CircParseError("unexpected character %r" % c, path, lineno, i + 1)
    return toks


class _ExprParser:
    def __init__(self, toks, start, line_text, lineno, path):
        self.toks = toks
        self.pos = start
        self.lineno = lineno
        self.path = path
        self.eol_col = max(1, len(line_text.rstrip()))

    def _err(self, msg, tok=None):
        col = tok.col if tok is not None else self.eol_col
        return CircParseError(msg, self.path, self.lineno, col)

    def peek(self):
        return self.toks[self.pos] if self.pos < len(self.toks) else None

    def next(self):
        t = self.peek()
        if t is not None:
            self.pos += 1
        return t

    def parse_expr(self):
        t = self.next()
        if t is None:
            raise self._err("unexpected end of line, expected expression")
        if t.kind == "num":
            if t.text in ("0", "1"):
                return ("lit", int(t.text), self.lineno, t.col)
            raise self._err("invalid literal %r (only 0 and 1 allowed)" % t.text, t)
        if t.kind == "id":
            nxt = self.peek()
            if nxt is not None and nxt.kind == "punct" and nxt.text == "(":
                op = t.text.upper()
                if op not in OPERATORS:
                    raise self._err("unknown operator %r" % t.text, t)
                self.next()
                args = []
                close = self.peek()
                if close is not None and close.kind == "punct" and close.text == ")":
                    self.next()
                    return ("call", op, args, self.lineno, t.col)
                while True:
                    args.append(self.parse_expr())
                    sep = self.next()
                    if sep is None:
                        raise self._err("unexpected end of line, expected ',' or ')'")
                    if sep.kind == "punct" and sep.text == ",":
                        continue
                    if sep.kind == "punct" and sep.text == ")":
                        break
                    raise self._err("expected ',' or ')', got %r" % sep.text, sep)
                return ("call", op, args, self.lineno, t.col)
            if t.text == "X":
                raise self._err("literal X is not allowed in .circ files", t)
            return ("id", t.text, self.lineno, t.col)
        raise self._err("unexpected token %r, expected expression" % t.text, t)


class Circuit:
    def __init__(self):
        self.inputs = []
        self.outputs = []
        self.wires = []
        self.assignments = []  # (lhs, expr, line, col)


def parse_circ(text, path):
    """Parse .circ text into a raw structure (syntax only)."""
    decls = []  # (kind, [(name, col)], line)
    assigns = []  # (lhs, lhs_col, expr, line)
    order = []  # ("decl"|"assign", index)
    for lineno, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        toks = _tokenize(raw, lineno, path)
        if not toks:
            continue
        first = toks[0]
        is_decl = (
            first.kind == "id"
            and first.text.lower() in KEYWORDS
            and not (len(toks) > 1 and toks[1].kind == "punct" and toks[1].text == "=")
        )
        if is_decl:
            names = []
            for t in toks[1:]:
                if t.kind != "id":
                    raise CircParseError(
                        "expected identifier in declaration, got %r" % t.text,
                        path, lineno, t.col,
                    )
                if t.text == "X":
                    raise CircParseError(
                        "'X' is reserved and cannot be used as a signal name",
                        path, lineno, t.col,
                    )
                names.append((t.text, t.col))
            if not names:
                raise CircParseError(
                    "declaration requires at least one name",
                    path, lineno, max(1, len(raw.rstrip())),
                )
            order.append(("decl", len(decls)))
            decls.append((first.text.lower(), names, lineno))
            continue
        # assignment
        if first.kind != "id":
            raise CircParseError(
                "expected declaration or assignment, got %r" % first.text,
                path, lineno, first.col,
            )
        if first.text == "X":
            raise CircParseError("literal X is not allowed", path, lineno, first.col)
        if len(toks) < 2 or toks[1].kind != "punct" or toks[1].text != "=":
            bad = toks[1] if len(toks) > 1 else None
            col = bad.col if bad else max(1, len(raw.rstrip()))
            raise CircParseError("expected '='", path, lineno, col)
        ep = _ExprParser(toks, 2, raw, lineno, path)
        expr = ep.parse_expr()
        extra = ep.peek()
        if extra is not None:
            raise CircParseError(
                "unexpected trailing token %r" % extra.text, path, lineno, extra.col
            )
        order.append(("assign", len(assigns)))
        assigns.append((first.text, first.col, expr, lineno))
    return decls, assigns, order


def validate_circ(decls, assigns, order, path):
    # Declarations must precede assignments.
    seen_assign = False
    for kind, idx in order:
        if kind == "assign":
            seen_assign = True
        elif seen_assign:
            _, names, line = decls[idx]
            raise DeclarationAfterAssignmentError(
                "declaration after assignment", path, line, names[0][1] if names else None
            )

    circ = Circuit()
    kinds = {}
    for kind, names, line in decls:
        for name, col in names:
            if name in kinds:
                raise DuplicateNameError(
                    "duplicate name %r (already declared as %s)" % (name, kinds[name]),
                    path, line, col,
                )
            kinds[name] = kind
            {"input": circ.inputs, "output": circ.outputs, "wire": circ.wires}[kind].append(name)

    def check_expr(e):
        tag = e[0]
        if tag == "id":
            if e[1] not in kinds:
                raise UndefinedNameError("undefined name %r" % e[1], path, e[2], e[3])
        elif tag == "call":
            op, args = e[1], e[2]
            lo, hi = OPERATORS[op]
            if len(args) < lo or (hi is not None and len(args) > hi):
                want = ("exactly %d" % lo) if hi == lo else ("at least %d" % lo)
                raise ArityError(
                    "%s expects %s argument(s), got %d" % (op, want, len(args)),
                    path, e[3], e[4],
                )
            for a in args:
                check_expr(a)

    assigned = {}
    for lhs, lcol, expr, line in assigns:
        if lhs not in kinds:
            raise UndefinedNameError("assignment to undeclared name %r" % lhs, path, line, lcol)
        if kinds[lhs] == "input":
            raise InputAssignmentError("cannot assign to input %r" % lhs, path, line, lcol)
        if lhs in assigned:
            raise MultipleAssignmentError(
                "%r assigned multiple times (first at line %d)" % (lhs, assigned[lhs]),
                path, line, lcol,
            )
        assigned[lhs] = line
        check_expr(expr)
        circ.assignments.append((lhs, expr, line, lcol))

    for name in circ.outputs + circ.wires:
        if name not in assigned:
            raise UnassignedSignalError(
                "%s %r is never assigned" % (kinds[name], name), path
            )

    _check_cycles(circ, path)
    return circ


def _expr_deps(e, out):
    if e[0] == "id":
        out.append(e[1])
    elif e[0] == "call":
        for a in e[2]:
            _expr_deps(a, out)
    return out


def _check_cycles(circ, path):
    deps = {}
    lines = {}
    for lhs, expr, line, _ in circ.assignments:
        seen = []
        for d in _expr_deps(expr, []):
            if d not in seen:
                seen.append(d)
        deps[lhs] = seen
        lines[lhs] = line
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {n: WHITE for n in deps}
    for root in deps:
        if color[root] != WHITE:
            continue
        stack = [(root, iter(deps[root]))]
        pathlist = [root]
        color[root] = GRAY
        while stack:
            node, it = stack[-1]
            advanced = False
            for d in it:
                if d not in deps:
                    continue  # input
                if color[d] == GRAY:
                    i = pathlist.index(d)
                    cyc = pathlist[i:] + [d]
                    raise CycleError(
                        "combinational cycle detected: " + " -> ".join(cyc),
                        path, lines.get(d),
                    )
                if color[d] == WHITE:
                    color[d] = GRAY
                    stack.append((d, iter(deps[d])))
                    pathlist.append(d)
                    advanced = True
                    break
            if not advanced:
                color[node] = BLACK
                stack.pop()
                pathlist.pop()


def load_circ(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        raise CircFileNotFoundError("file not found: %s" % path, path)
    except IsADirectoryError:
        raise CircFileNotFoundError("not a file: %s" % path, path)
    except UnicodeDecodeError as ex:
        raise CircParseError("file is not valid UTF-8: %s" % ex, path, 1, 1)
    except OSError as ex:
        raise CircFileNotFoundError("cannot read %s: %s" % (path, ex), path)
    decls, assigns, order = parse_circ(text, path)
    return validate_circ(decls, assigns, order, path)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


def _sig(name):
    return {"name": name, "msb": 0, "lsb": 0}


def cmd_check(args):
    for a in args:
        if a.startswith("-") and a != "-":
            raise CliUsageError("unknown option: %s" % a)
    if len(args) != 1:
        raise CliUsageError("check requires exactly one <file.circ> argument")
    circ = load_circ(args[0])
    result = {
        "format": "circ",
        "inputs": [_sig(n) for n in sorted(circ.inputs)],
        "outputs": [_sig(n) for n in sorted(circ.outputs)],
    }

    def plain():
        lines = ["OK: %s" % args[0]]
        lines.append("inputs: " + " ".join(s["name"] for s in result["inputs"]))
        lines.append("outputs: " + " ".join(s["name"] for s in result["outputs"]))
        return "\n".join(lines)

    return result, plain


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------


def _parse_bit(text, what):
    if text in ("0", "1"):
        return int(text)
    raise InputValueParseError(
        "invalid value %r for %s (expected 0 or 1)" % (text, what)
    )


def _eval_op(op, vals):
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


def _eval_expr(e, env):
    tag = e[0]
    if tag == "lit":
        return e[1]
    if tag == "id":
        return env[e[1]]
    return _eval_op(e[1], [_eval_expr(a, env) for a in e[2]])


def _topo_order(circ):
    exprs = {lhs: expr for lhs, expr, _, _ in circ.assignments}
    order = []
    done = set()
    for root in sorted(exprs):
        if root in done:
            continue
        stack = [(root, iter(_expr_deps(exprs[root], [])))]
        done.add(root)
        while stack:
            node, it = stack[-1]
            for d in it:
                if d in exprs and d not in done:
                    done.add(d)
                    stack.append((d, iter(_expr_deps(exprs[d], []))))
                    break
            else:
                stack.pop()
                order.append(node)
    return order, exprs


def evaluate(circ, env):
    env = dict(env)
    order, exprs = _topo_order(circ)
    for name in order:
        env[name] = _eval_expr(exprs[name], env)
    return env


def cmd_eval(args):
    path = None
    sets = {}
    default = None
    allow_extra = False
    i = 0
    n = len(args)

    def need_value(opt):
        if i + 1 >= n:
            raise CliUsageError("%s requires a value" % opt)
        return args[i + 1]

    while i < n:
        a = args[i]
        if a == "--set" or a.startswith("--set="):
            if a == "--set":
                spec = need_value(a)
                i += 2
            else:
                spec = a[len("--set="):]
                i += 1
            if "=" not in spec or spec.startswith("="):
                raise CliUsageError("--set expects name=value, got %r" % spec)
            name, value = spec.split("=", 1)
            sets[name] = value
            continue
        if a == "--default" or a.startswith("--default="):
            if a == "--default":
                default = need_value(a)
                i += 2
            else:
                default = a[len("--default="):]
                i += 1
            continue
        if a == "--allow-extra":
            allow_extra = True
            i += 1
            continue
        if a.startswith("-") and a != "-":
            raise CliUsageError("unknown option: %s" % a)
        if path is not None:
            raise CliUsageError("eval accepts exactly one <file.circ> argument")
        path = a
        i += 1
    if path is None:
        raise CliUsageError("eval requires a <file.circ> argument")

    values = {name: _parse_bit(v, "input %r" % name) for name, v in sets.items()}
    default_bit = None if default is None else _parse_bit(default, "--default")

    circ = load_circ(path)
    inputs = set(circ.inputs)
    if not allow_extra:
        extra = sorted(k for k in values if k not in inputs)
        if extra:
            raise UnknownInputError("unknown input(s): " + ", ".join(extra))
    env = {}
    missing = []
    for name in circ.inputs:
        if name in values:
            env[name] = values[name]
        elif default_bit is not None:
            env[name] = default_bit
        else:
            missing.append(name)
    if missing:
        raise MissingInputError(
            "missing value for input(s): " + ", ".join(sorted(missing))
        )

    env = evaluate(circ, env)
    outs = sorted(circ.outputs)
    result = {
        "mode": "2val",
        "radix": "bin",
        "outputs": [dict(_sig(o), value=str(env[o])) for o in outs],
    }

    def plain():
        return "\n".join("%s=%d" % (o, env[o]) for o in outs)

    return result, plain


COMMANDS = {"check": cmd_check, "eval": cmd_eval}


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def _emit_json(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")


def _emit_error(err, command, json_mode):
    if json_mode:
        _emit_json({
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
        sys.stderr.write("%s%s: %s\n" % (loc, err.type_name, err.message))
    return err.exit_code


def main(argv):
    json_mode = "--json" in argv
    want_help = "--help" in argv or "-h" in argv
    if want_help:
        sys.stdout.write(HELP_TEXT)
        return 0

    command = "__cli__"
    try:
        positionals = []
        want_version = False
        rest = [a for a in argv if a != "--json"]
        for idx, a in enumerate(rest):
            if a == "--version":
                want_version = True
                continue
            if a.startswith("-") and a != "-":
                raise CliUsageError("unknown option: %s" % a)
            # first positional is the command; the rest belongs to it
            positionals = rest[idx:]
            break
        if want_version:
            if json_mode:
                _emit_json({"ok": True, "command": "__version__", "version": VERSION})
            else:
                sys.stdout.write(VERSION + "\n")
            return 0
        if not positionals:
            raise CliUsageError("no command given (try --help)")
        name = positionals[0]
        if name not in COMMANDS:
            raise CliUsageError("unknown command: %s" % name)
        command = name
        result, plain = COMMANDS[name](positionals[1:])
        if json_mode:
            out = {"ok": True, "command": command}
            out.update(result)
            _emit_json(out)
        else:
            sys.stdout.write(plain() + "\n")
        return 0
    except CircError as err:
        return _emit_error(err, command, json_mode)
    except Exception as ex:  # pragma: no cover - internal failure
        err = CircError("internal error: %s: %s" % (type(ex).__name__, ex))
        err.type_name = "InternalError"
        err.exit_code = 4
        return _emit_error(err, command, json_mode)


if __name__ == "__main__":
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 20000))
    sys.exit(main(sys.argv[1:]))
