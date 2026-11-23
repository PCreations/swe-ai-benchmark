#!/usr/bin/env python3
"""circopt - circuit checker/optimizer CLI."""
import json
import os
import sys

VERSION = "circopt 0.1.0"

EXIT_OK = 0
EXIT_USAGE = 1
EXIT_PARSE = 2
EXIT_VALIDATION = 3
EXIT_INTERNAL = 4

HELP_TEXT = """\
usage: circopt [--help] [--version] [--json] <command> [args]

Commands:
  check <file.circ>     Parse and validate a circuit file
  eval <file.circ> [--set name=value ...] [--default 0|1] [--allow-extra]
                        Evaluate the circuit with 2-valued inputs

Global flags:
  --help                Show this help and exit
  --version             Print version and exit
  --json                Emit exactly one JSON object on stdout

Exit codes:
  0 success, 1 usage error, 2 parse error, 3 validation error,
  4 internal error, 10 non-equivalence
"""


class CircError(Exception):
    type_name = "Error"
    exit_code = EXIT_INTERNAL

    def __init__(self, message, file=None, line=None, col=None):
        super().__init__(message)
        self.message = message
        self.file = file
        self.line = line
        self.col = col


def _mk(name, code):
    return type(name, (CircError,), {"type_name": name, "exit_code": code})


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


# --------------------------------------------------------------------------
# Lexer / parser
# --------------------------------------------------------------------------

KEYWORDS = ("input", "output", "wire")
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
        self.kind = kind  # IDENT, NUM, PUNCT, EOL
        self.text = text
        self.col = col  # 1-based


def _is_ident_start(c):
    return c.isascii() and (c.isalpha() or c == "_")


def _is_ident_char(c):
    return c.isascii() and (c.isalnum() or c == "_")


def tokenize(line, lineno, path):
    toks = []
    i = 0
    n = len(line)
    while i < n:
        c = line[i]
        if c in " \t\r\f\v":
            i += 1
            continue
        if c == "#":
            break
        if _is_ident_start(c):
            j = i
            while j < n and _is_ident_char(line[j]):
                j += 1
            toks.append(Tok("IDENT", line[i:j], i + 1))
            i = j
            continue
        if c.isdigit():
            j = i
            while j < n and _is_ident_char(line[j]):
                j += 1
            toks.append(Tok("NUM", line[i:j], i + 1))
            i = j
            continue
        if c in "(),=":
            toks.append(Tok("PUNCT", c, i + 1))
            i += 1
            continue
        if c in "[]":
            raise CircParseError(
                "bit-select brackets '%s' are not supported" % c, path, lineno, i + 1)
        raise CircParseError("unexpected character %r" % c, path, lineno, i + 1)
    # EOL column: point at last non-blank character (or 1 for empty).
    stripped = line.rstrip()
    toks.append(Tok("EOL", "", max(1, len(stripped))))
    return toks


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


class Decl:
    def __init__(self, kind, names, line):
        self.kind = kind  # input/output/wire
        self.names = names  # list of (name, col)
        self.line = line


class Assign:
    def __init__(self, lhs, lhs_col, expr, line):
        self.lhs, self.lhs_col, self.expr, self.line = lhs, lhs_col, expr, line


class LineParser:
    def __init__(self, toks, lineno, path):
        self.toks = toks
        self.pos = 0
        self.lineno = lineno
        self.path = path

    def peek(self):
        return self.toks[self.pos]

    def next(self):
        t = self.toks[self.pos]
        if t.kind != "EOL":
            self.pos += 1
        return t

    def err(self, msg, tok):
        raise CircParseError(msg, self.path, self.lineno, tok.col)

    def describe(self, tok):
        if tok.kind == "EOL":
            return "end of line"
        return "'%s'" % tok.text

    def expect_punct(self, p):
        t = self.next()
        if t.kind != "PUNCT" or t.text != p:
            self.err("expected '%s' but found %s" % (p, self.describe(t)), t)
        return t

    def parse_expr(self):
        t = self.next()
        if t.kind == "NUM":
            if t.text in ("0", "1"):
                return Const(int(t.text), self.lineno, t.col)
            self.err("invalid literal '%s' (only 0 and 1 allowed)" % t.text, t)
        if t.kind == "IDENT":
            nxt = self.peek()
            if nxt.kind == "PUNCT" and nxt.text == "(":
                op = t.text.upper()
                if op not in OPERATORS:
                    self.err("unknown operator '%s'" % t.text, t)
                self.next()
                args = []
                if self.peek().kind == "PUNCT" and self.peek().text == ")":
                    self.next()
                    return Call(op, args, self.lineno, t.col)
                while True:
                    args.append(self.parse_expr())
                    s = self.next()
                    if s.kind == "PUNCT" and s.text == ",":
                        continue
                    if s.kind == "PUNCT" and s.text == ")":
                        break
                    self.err("expected ',' or ')' but found %s" % self.describe(s), s)
                return Call(op, args, self.lineno, t.col)
            if t.text == "X":
                self.err("literal X value is not allowed in .circ files", t)
            return Ident(t.text, self.lineno, t.col)
        self.err("expected expression but found %s" % self.describe(t), t)

    def parse_line(self):
        first = self.peek()
        second = self.toks[1] if len(self.toks) > 1 else first
        if (first.kind == "IDENT" and first.text.lower() in KEYWORDS
                and not (second.kind == "PUNCT" and second.text == "=")):
            self.next()
            kind = first.text.lower()
            names = []
            while self.peek().kind != "EOL":
                t = self.next()
                if t.kind != "IDENT":
                    self.err("expected identifier in %s declaration but found %s"
                             % (kind, self.describe(t)), t)
                names.append((t.text, t.col))
            if not names:
                self.err("empty %s declaration" % kind, self.peek())
            return Decl(kind, names, self.lineno)
        if first.kind != "IDENT":
            self.err("expected declaration or assignment but found %s"
                     % self.describe(first), first)
        self.next()
        self.expect_punct("=")
        expr = self.parse_expr()
        t = self.peek()
        if t.kind != "EOL":
            self.err("unexpected %s after expression" % self.describe(t), t)
        return Assign(first.text, first.col, expr, self.lineno)


def parse_circ(text, path):
    stmts = []
    for idx, raw in enumerate(text.splitlines()):
        lineno = idx + 1
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        toks = tokenize(raw, lineno, path)
        if toks[0].kind == "EOL":
            continue
        stmts.append(LineParser(toks, lineno, path).parse_line())
    return stmts


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

class Circuit:
    def __init__(self):
        self.inputs = []
        self.outputs = []
        self.wires = []
        self.assigns = {}  # name -> Expr
        self.assign_order = []


def expr_deps(expr, out):
    if isinstance(expr, Ident):
        out.append(expr.name)
    elif isinstance(expr, Call):
        for a in expr.args:
            expr_deps(a, out)
    return out


def validate(stmts, path):
    c = Circuit()
    kinds = {}
    seen_assign = False
    assign_line = {}
    for st in stmts:
        if isinstance(st, Decl):
            if seen_assign:
                raise DeclarationAfterAssignmentError(
                    "'%s' declaration appears after an assignment" % st.kind,
                    path, st.line, None)
            for name, col in st.names:
                if name in kinds:
                    raise DuplicateNameError(
                        "name '%s' is already declared as %s" % (name, kinds[name]),
                        path, st.line, col)
                kinds[name] = st.kind
                getattr(c, st.kind + "s").append(name)
            continue
        seen_assign = True
        lhs = st.lhs
        if lhs not in kinds:
            raise UndefinedNameError("assignment to undeclared name '%s'" % lhs,
                                     path, st.line, st.lhs_col)
        if kinds[lhs] == "input":
            raise InputAssignmentError("cannot assign to input '%s'" % lhs,
                                       path, st.line, st.lhs_col)
        if lhs in c.assigns:
            raise MultipleAssignmentError(
                "signal '%s' is assigned more than once (first at line %d)"
                % (lhs, assign_line[lhs]), path, st.line, st.lhs_col)
        _check_expr(st.expr, kinds, path)
        c.assigns[lhs] = st.expr
        assign_line[lhs] = st.line
        c.assign_order.append(lhs)

    for name in c.outputs + c.wires:
        if name not in c.assigns:
            raise UnassignedSignalError(
                "%s '%s' is never assigned" % (kinds[name], name), path, None, None)

    _check_cycles(c, path)
    return c


def _check_expr(expr, kinds, path):
    if isinstance(expr, Ident):
        if expr.name not in kinds:
            raise UndefinedNameError("undefined name '%s'" % expr.name,
                                     path, expr.line, expr.col)
    elif isinstance(expr, Call):
        lo, hi = OPERATORS[expr.op]
        n = len(expr.args)
        if n < lo or (hi is not None and n > hi):
            if hi == lo:
                want = "exactly %d" % lo
            else:
                want = "at least %d" % lo
            raise ArityError("%s expects %s argument(s), got %d" % (expr.op, want, n),
                             path, expr.line, expr.col)
        for a in expr.args:
            _check_expr(a, kinds, path)


def _check_cycles(c, path):
    deps = {name: expr_deps(c.assigns[name], []) for name in c.assign_order}
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {name: WHITE for name in deps}
    for root in c.assign_order:
        if color[root] != WHITE:
            continue
        stack = [(root, iter(deps[root]))]
        trail = [root]
        color[root] = GRAY
        while stack:
            node, it = stack[-1]
            advanced = False
            for d in it:
                if d not in deps:
                    continue  # input
                if color[d] == GRAY:
                    i = trail.index(d)
                    cyc = trail[i:] + [d]
                    raise CycleError("combinational cycle detected: " + " -> ".join(cyc),
                                     path, None, None)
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


def load_circ(path):
    if not os.path.isfile(path):
        raise FileNotFoundErr("file not found: %s" % path, path, None, None)
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except UnicodeDecodeError as e:
        raise CircParseError("file is not valid UTF-8: %s" % e, path, 1, 1)
    except OSError as e:
        raise FileNotFoundErr("cannot read file %s: %s" % (path, e), path, None, None)
    stmts = parse_circ(text, path)
    return validate(stmts, path)


# --------------------------------------------------------------------------
# Commands
# --------------------------------------------------------------------------

def _ports(names):
    return [{"name": n, "msb": 0, "lsb": 0} for n in sorted(names)]


def cmd_check(args, json_mode):
    files = []
    for a in args:
        if a.startswith("-") and a != "-":
            raise CliUsageError("unknown option for check: %s" % a)
        files.append(a)
    if len(files) != 1:
        raise CliUsageError("check requires exactly one file argument")
    path = files[0]
    c = load_circ(path)
    result = {
        "ok": True,
        "command": "check",
        "format": "circ",
        "inputs": _ports(c.inputs),
        "outputs": _ports(c.outputs),
    }
    if json_mode:
        emit_json(result)
    else:
        print("OK: %s" % path)
        print("inputs: %s" % ", ".join(p["name"] for p in result["inputs"]))
        print("outputs: %s" % ", ".join(p["name"] for p in result["outputs"]))
    return EXIT_OK


def _parse_bit(text, what):
    t = text.strip()
    if t in ("0", "1"):
        return int(t)
    raise InputValueParseError("invalid value %r for %s (expected 0 or 1)" % (text, what))


def _topo_order(c):
    """Return assigned signal names in dependency order (iterative DFS)."""
    order = []
    done = set()
    for root in c.assign_order:
        if root in done:
            continue
        stack = [(root, iter(expr_deps(c.assigns[root], [])))]
        done.add(root)
        while stack:
            node, it = stack[-1]
            pushed = False
            for d in it:
                if d in c.assigns and d not in done:
                    done.add(d)
                    stack.append((d, iter(expr_deps(c.assigns[d], []))))
                    pushed = True
                    break
            if not pushed:
                order.append(node)
                stack.pop()
    return order


def _eval2(expr, env):
    if isinstance(expr, Const):
        return expr.value
    if isinstance(expr, Ident):
        return env[expr.name]
    vals = [_eval2(a, env) for a in expr.args]
    op = expr.op
    if op == "BUF":
        return vals[0]
    if op == "NOT":
        return 1 - vals[0]
    if op in ("AND", "NAND"):
        r = 1 if all(vals) else 0
        return r if op == "AND" else 1 - r
    if op in ("OR", "NOR"):
        r = 1 if any(vals) else 0
        return r if op == "OR" else 1 - r
    if op in ("XOR", "XNOR"):
        r = 0
        for v in vals:
            r ^= v
        return r if op == "XOR" else 1 - r
    raise CircError("unsupported operator %s" % op)


def evaluate_circuit(c, inputs):
    env = dict(inputs)
    for name in _topo_order(c):
        env[name] = _eval2(c.assigns[name], env)
    return env


def cmd_eval(args, json_mode):
    files = []
    sets = []  # (name, value)
    default = None
    allow_extra = False
    i = 0
    n = len(args)
    while i < n:
        a = args[i]
        if a == "--set" or a.startswith("--set="):
            if a == "--set":
                if i + 1 >= n:
                    raise CliUsageError("--set requires an argument name=value")
                spec = args[i + 1]
                i += 2
            else:
                spec = a[len("--set="):]
                i += 1
            if "=" not in spec:
                raise InputValueParseError(
                    "invalid --set argument %r (expected name=value)" % spec)
            name, val = spec.split("=", 1)
            name = name.strip()
            if not name:
                raise InputValueParseError(
                    "invalid --set argument %r (empty input name)" % spec)
            sets.append((name, _parse_bit(val, "input '%s'" % name)))
            continue
        if a == "--default" or a.startswith("--default="):
            if a == "--default":
                if i + 1 >= n:
                    raise CliUsageError("--default requires a value (0 or 1)")
                val = args[i + 1]
                i += 2
            else:
                val = a[len("--default="):]
                i += 1
            default = _parse_bit(val, "--default")
            continue
        if a == "--allow-extra":
            allow_extra = True
            i += 1
            continue
        if a.startswith("-") and a != "-":
            raise CliUsageError("unknown option for eval: %s" % a)
        files.append(a)
        i += 1
    if len(files) != 1:
        raise CliUsageError("eval requires exactly one file argument")
    path = files[0]
    c = load_circ(path)

    input_set = set(c.inputs)
    values = {}
    unknown = []
    for name, v in sets:
        if name in input_set:
            values[name] = v
        elif name not in unknown:
            unknown.append(name)
    if unknown and not allow_extra:
        raise UnknownInputError("unknown input(s): %s" % ", ".join(sorted(unknown)))
    missing = [nm for nm in c.inputs if nm not in values]
    if missing:
        if default is None:
            raise MissingInputError("missing value for input(s): %s"
                                    % ", ".join(sorted(missing)))
        for nm in missing:
            values[nm] = default

    env = evaluate_circuit(c, values)
    outs = sorted(c.outputs)
    if json_mode:
        emit_json({
            "ok": True,
            "command": "eval",
            "mode": "2val",
            "radix": "bin",
            "outputs": [{"name": o, "msb": 0, "lsb": 0, "value": str(env[o])}
                        for o in outs],
        })
    else:
        for o in outs:
            print("%s=%d" % (o, env[o]))
    return EXIT_OK


COMMANDS = {"check": cmd_check, "eval": cmd_eval}


def emit_json(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")
    sys.stdout.flush()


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
        sys.stderr.write("%s%s: %s\n" % (loc, err.type_name, err.message))
    return err.exit_code


def main(argv):
    json_mode = "--json" in argv
    if "--help" in argv or "-h" in argv:
        sys.stdout.write(HELP_TEXT)
        return EXIT_OK
    command = "__cli__"
    try:
        rest = []
        version = False
        for a in argv:
            if a == "--json":
                continue
            if a == "--version":
                version = True
                continue
            rest.append(a)
        if version:
            if json_mode:
                emit_json({"ok": True, "command": "__version__", "version": VERSION})
            else:
                print(VERSION)
            return EXIT_OK
        if not rest:
            raise CliUsageError("no command given (try --help)")
        cmd = rest[0]
        if cmd.startswith("-"):
            raise CliUsageError("unknown option: %s" % cmd)
        if cmd not in COMMANDS:
            raise CliUsageError("unknown command: %s" % cmd)
        command = cmd
        return COMMANDS[cmd](rest[1:], json_mode)
    except CircError as e:
        return report_error(e, command, json_mode)
    except RecursionError:
        e = CircError("expression nesting too deep")
        return report_error(e, command, json_mode)
    except Exception as ex:  # pragma: no cover
        e = CircError("internal error: %s: %s" % (type(ex).__name__, ex))
        e.type_name = "InternalError"
        return report_error(e, command, json_mode)


if __name__ == "__main__":
    sys.setrecursionlimit(20000)
    sys.exit(main(sys.argv[1:]))
