#!/usr/bin/env python3
"""circopt - combinational circuit tool (checker / optimizer)."""

import json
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

class CircError(Exception):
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
    cls = type(name, (CircError,), {"type_name": name, "exit_code": code})
    return cls


CliUsageError = _err("CliUsageError", EXIT_USAGE)
CircFileNotFoundError = _err("FileNotFoundError", EXIT_USAGE)
CircParseError = _err("CircParseError", EXIT_PARSE)
DeclarationAfterAssignmentError = _err("DeclarationAfterAssignmentError", EXIT_VALIDATION)
DuplicateNameError = _err("DuplicateNameError", EXIT_VALIDATION)
UndefinedNameError = _err("UndefinedNameError", EXIT_VALIDATION)
UnassignedSignalError = _err("UnassignedSignalError", EXIT_VALIDATION)
InputAssignmentError = _err("InputAssignmentError", EXIT_VALIDATION)
MultipleAssignmentError = _err("MultipleAssignmentError", EXIT_VALIDATION)
ArityError = _err("ArityError", EXIT_VALIDATION)
CycleError = _err("CycleError", EXIT_VALIDATION)
MissingInputError = _err("MissingInputError", EXIT_USAGE)
UnknownInputError = _err("UnknownInputError", EXIT_USAGE)
InputValueParseError = _err("InputValueParseError", EXIT_PARSE)
InternalError = _err("InternalError", EXIT_INTERNAL)


# ---------------------------------------------------------------------------
# Circuit model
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


class Expr(object):
    """Expression node.

    kind: 'ref' (value=name), 'const' (value=0/1), 'call' (op, args)
    """

    __slots__ = ("kind", "value", "op", "args", "line", "col")

    def __init__(self, kind, value=None, op=None, args=None, line=None, col=None):
        self.kind = kind
        self.value = value
        self.op = op
        self.args = args or []
        self.line = line
        self.col = col

    def refs(self, out=None):
        if out is None:
            out = []
        if self.kind == "ref":
            out.append(self)
        elif self.kind == "call":
            for a in self.args:
                a.refs(out)
        return out

    def calls(self, out=None):
        if out is None:
            out = []
        if self.kind == "call":
            out.append(self)
            for a in self.args:
                a.calls(out)
        return out


class Circuit(object):
    def __init__(self):
        self.inputs = []   # names, in declaration order
        self.outputs = []
        self.wires = []
        self.assigns = {}  # name -> Expr
        self.assign_order = []

    def interface(self):
        ins = [{"name": n, "msb": 0, "lsb": 0} for n in sorted(self.inputs)]
        outs = [{"name": n, "msb": 0, "lsb": 0} for n in sorted(self.outputs)]
        return ins, outs


# ---------------------------------------------------------------------------
# Lexer / parser for scalar .circ
# ---------------------------------------------------------------------------

def _is_ident_start(c):
    return (c.isalpha() and c.isascii()) or c == "_"


def _is_ident_char(c):
    return (c.isalnum() and c.isascii()) or c == "_"


class Token(object):
    __slots__ = ("kind", "text", "col")

    def __init__(self, kind, text, col):
        self.kind = kind  # 'ident', 'num', 'punct'
        self.text = text
        self.col = col  # 1-based

    def __repr__(self):
        return "Token(%s,%r,%d)" % (self.kind, self.text, self.col)


def tokenize_line(text, path, lineno):
    toks = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\f\v":
            i += 1
            continue
        if c == "#":
            break  # rest of line is a comment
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
            toks.append(Token("num", text[i:j], i + 1))
            i = j
            continue
        if c in "(),=":
            toks.append(Token("punct", c, i + 1))
            i += 1
            continue
        if c in "[]":
            raise CircParseError(
                "brackets '[' and ']' are not supported in scalar .circ files",
                path, lineno, i + 1)
        raise CircParseError("unexpected character %r" % c, path, lineno, i + 1)
    return toks


class _LineParser(object):
    def __init__(self, toks, text, path, lineno):
        self.toks = toks
        self.pos = 0
        self.path = path
        self.lineno = lineno
        stripped = text.rstrip()
        self.eol_col = max(1, len(stripped))

    def peek(self):
        if self.pos < len(self.toks):
            return self.toks[self.pos]
        return None

    def next(self):
        t = self.peek()
        if t is not None:
            self.pos += 1
        return t

    def error(self, msg, tok=None):
        col = tok.col if tok is not None else self.eol_col
        if tok is None:
            msg = msg + " (unexpected end of line)"
        return CircParseError(msg, self.path, self.lineno, col)

    def expect_punct(self, ch):
        t = self.next()
        if t is None or t.kind != "punct" or t.text != ch:
            raise self.error("expected '%s'" % ch, t)
        return t

    def parse_expr(self):
        t = self.next()
        if t is None:
            raise self.error("expected expression")
        if t.kind == "num":
            if t.text in ("0", "1"):
                return Expr("const", value=int(t.text), line=self.lineno, col=t.col)
            raise self.error("invalid literal %r (only 0 and 1 allowed)" % t.text, t)
        if t.kind == "ident":
            nxt = self.peek()
            if nxt is not None and nxt.kind == "punct" and nxt.text == "(":
                op = t.text.upper()
                if op not in OPERATORS:
                    raise self.error("unknown operator %r" % t.text, t)
                self.next()  # '('
                args = []
                p = self.peek()
                if p is not None and p.kind == "punct" and p.text == ")":
                    self.next()
                else:
                    while True:
                        args.append(self.parse_expr())
                        p = self.next()
                        if p is not None and p.kind == "punct" and p.text == ",":
                            continue
                        if p is not None and p.kind == "punct" and p.text == ")":
                            break
                        raise self.error("expected ',' or ')'", p)
                return Expr("call", op=op, args=args, line=self.lineno, col=t.col)
            if t.text in ("X", "x"):
                raise self.error("literal X values are not allowed in .circ files", t)
            return Expr("ref", value=t.text, line=self.lineno, col=t.col)
        raise self.error("unexpected %r, expected expression" % t.text, t)


class Statement(object):
    __slots__ = ("kind", "names", "lhs", "expr", "line", "col")

    def __init__(self, kind, line, col, names=None, lhs=None, expr=None):
        self.kind = kind  # 'input' | 'output' | 'wire' | 'assign'
        self.line = line
        self.col = col
        self.names = names or []  # list of (name, col)
        self.lhs = lhs
        self.expr = expr


def parse_statements(text, path):
    stmts = []
    lines = text.split("\n")
    for idx, raw in enumerate(lines):
        lineno = idx + 1
        if raw.endswith("\r"):
            raw = raw[:-1]
        s = raw.strip()
        if not s or s.startswith("#"):
            continue
        toks = tokenize_line(raw, path, lineno)
        if not toks:
            continue
        lp = _LineParser(toks, raw, path, lineno)
        first = toks[0]
        is_decl = (
            first.kind == "ident"
            and first.text.lower() in KEYWORDS
            and not (len(toks) > 1 and toks[1].kind == "punct" and toks[1].text == "=")
        )
        if is_decl:
            kind = first.text.lower()
            names = []
            for t in toks[1:]:
                if t.kind == "punct" and t.text == ",":
                    continue
                if t.kind != "ident":
                    raise lp.error("expected identifier in %s declaration" % kind, t)
                if t.text.lower() in KEYWORDS:
                    raise lp.error("keyword %r cannot be used as a name" % t.text, t)
                if t.text in ("X", "x"):
                    raise lp.error("'X' is reserved for the unknown literal", t)
                names.append((t.text, t.col))
            if not names:
                raise lp.error("%s declaration requires at least one name" % kind)
            stmts.append(Statement(kind, lineno, first.col, names=names))
            continue
        # assignment
        lhs = lp.next()
        if lhs.kind != "ident":
            raise lp.error("expected declaration or assignment", lhs)
        lp.expect_punct("=")
        expr = lp.parse_expr()
        extra = lp.peek()
        if extra is not None:
            raise lp.error("unexpected %r after expression" % extra.text, extra)
        stmts.append(Statement("assign", lineno, lhs.col, lhs=lhs.text, expr=expr))
    return stmts


def build_circuit(stmts, path):
    c = Circuit()
    kinds = {}  # name -> kind
    seen_assign = False

    # declarations
    for st in stmts:
        if st.kind == "assign":
            seen_assign = True
            continue
        if seen_assign:
            raise DeclarationAfterAssignmentError(
                "%s declaration appears after an assignment" % st.kind,
                path, st.line, st.col)
        for name, col in st.names:
            if name in kinds:
                raise DuplicateNameError(
                    "name %r is already declared as %s" % (name, kinds[name]),
                    path, st.line, col)
            kinds[name] = st.kind
            getattr(c, st.kind + "s").append(name)

    # assignments
    assign_line = {}
    for st in stmts:
        if st.kind != "assign":
            continue
        name = st.lhs
        if name not in kinds:
            raise UndefinedNameError(
                "assignment to undeclared signal %r" % name, path, st.line, st.col)
        if kinds[name] == "input":
            raise InputAssignmentError(
                "cannot assign to input %r" % name, path, st.line, st.col)
        if name in c.assigns:
            raise MultipleAssignmentError(
                "signal %r is assigned more than once (first at line %d)"
                % (name, assign_line[name]), path, st.line, st.col)
        for ref in st.expr.refs():
            if ref.value not in kinds:
                raise UndefinedNameError(
                    "undefined name %r" % ref.value, path, ref.line, ref.col)
        for call in st.expr.calls():
            lo, hi = OPERATORS[call.op]
            n = len(call.args)
            if n < lo or (hi is not None and n > hi):
                if hi == lo:
                    want = "exactly %d" % lo
                else:
                    want = "at least %d" % lo
                raise ArityError(
                    "%s expects %s argument(s), got %d" % (call.op, want, n),
                    path, call.line, call.col)
        c.assigns[name] = st.expr
        c.assign_order.append(name)
        assign_line[name] = st.line

    for name in c.outputs + c.wires:
        if name not in c.assigns:
            raise UnassignedSignalError(
                "%s %r is never assigned" % (kinds[name], name), path)

    check_acyclic(c, path)
    return c


def check_acyclic(c, path):
    deps = {}
    for name, expr in c.assigns.items():
        ds = []
        for r in expr.refs():
            if r.value in c.assigns and r.value not in ds:
                ds.append(r.value)
        deps[name] = ds

    WHITE, GREY, BLACK = 0, 1, 2
    color = dict((n, WHITE) for n in deps)
    for root in c.assign_order:
        if color[root] != WHITE:
            continue
        stack = [(root, iter(deps[root]))]
        trail = [root]
        color[root] = GREY
        while stack:
            node, it = stack[-1]
            advanced = False
            for d in it:
                if color[d] == GREY:
                    i = trail.index(d)
                    cyc = trail[i:] + [d]
                    raise CycleError(
                        "combinational cycle detected: %s" % " -> ".join(cyc), path)
                if color[d] == WHITE:
                    color[d] = GREY
                    stack.append((d, iter(deps[d])))
                    trail.append(d)
                    advanced = True
                    break
            if not advanced:
                color[node] = BLACK
                stack.pop()
                trail.pop()


def load_circ(path):
    try:
        with open(path, "rb") as f:
            data = f.read()
    except (IOError, OSError) as e:
        raise CircFileNotFoundError(
            "cannot read file %r: %s" % (path, getattr(e, "strerror", None) or e), path)
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as e:
        raise CircParseError("file is not valid UTF-8: %s" % e, path, 1, 1)
    if text.startswith("﻿"):
        text = text[1:]
    stmts = parse_statements(text, path)
    return build_circuit(stmts, path)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

HELP_TEXT = """\
usage: circopt.py [--help] [--version] [--json] <command> [args...]

Combinational circuit checker / optimizer.

Global flags:
  --help       Show this help and exit
  --version    Show version and exit
  --json       Emit exactly one JSON object on stdout

Commands:
  check <file.circ>   Parse and validate a circuit file; report its interface
  eval <file.circ> [--set name=value ...] [--default 0|1] [--allow-extra]
                      Evaluate the circuit with the given 0/1 input values

Exit codes:
  0 success, 1 usage error, 2 parse error, 3 validation error,
  4 internal error, 10 non-equivalence
"""

COMMANDS = ("check", "eval")


class Output(object):
    def __init__(self, json_mode):
        self.json_mode = json_mode

    def emit_json(self, obj):
        sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")
        sys.stdout.flush()

    def success(self, command, payload, text):
        if self.json_mode:
            obj = {"ok": True, "command": command}
            obj.update(payload)
            self.emit_json(obj)
        else:
            if text:
                sys.stdout.write(text if text.endswith("\n") else text + "\n")
        return EXIT_OK

    def error(self, command, err):
        if self.json_mode:
            self.emit_json({
                "ok": False,
                "command": command,
                "exit_code": err.exit_code,
                "error": err.to_dict(),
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


def cmd_check(args, out):
    for a in args:
        if a.startswith("-") and a != "-":
            raise CliUsageError("unknown option: %s" % a)
    if len(args) < 1:
        raise CliUsageError("check: missing required argument <file.circ>")
    if len(args) > 1:
        raise CliUsageError("check: unexpected extra arguments: %s" % " ".join(args[1:]))
    path = args[0]
    c = load_circ(path)
    ins, outs = c.interface()
    text = "OK: %s\ninputs: %s\noutputs: %s" % (
        path,
        " ".join(i["name"] for i in ins),
        " ".join(o["name"] for o in outs),
    )
    return out.success("check", {"format": "circ", "inputs": ins, "outputs": outs}, text)


def parse_bit(text, what):
    t = text.strip()
    if t in ("0", "1"):
        return int(t)
    tl = t.lower().replace("_", "")
    for pre in ("0b", "0x", "0d", "1'b", "1'h", "1'd"):
        if tl.startswith(pre) and len(tl) > len(pre):
            body = tl[len(pre):]
            if all(ch == "0" for ch in body[:-1]) and body[-1] in "01":
                return int(body[-1])
            break
    raise InputValueParseError(
        "invalid value %r for %s (expected 0 or 1)" % (text, what))


OP_FUNCS = {
    "NOT": lambda v: 1 - v[0],
    "BUF": lambda v: v[0],
    "AND": lambda v: int(all(v)),
    "OR": lambda v: int(any(v)),
    "XOR": lambda v: sum(v) & 1,
    "NAND": lambda v: 1 - int(all(v)),
    "NOR": lambda v: 1 - int(any(v)),
    "XNOR": lambda v: 1 - (sum(v) & 1),
}


def topo_order(c):
    order = []
    state = set()
    for root in c.assign_order:
        if root in state:
            continue
        state.add(root)
        stack = [(root, iter([r.value for r in c.assigns[root].refs()]))]
        while stack:
            node, it = stack[-1]
            pushed = False
            for d in it:
                if d in c.assigns and d not in state:
                    state.add(d)
                    stack.append((d, iter([r.value for r in c.assigns[d].refs()])))
                    pushed = True
                    break
            if not pushed:
                stack.pop()
                order.append(node)
    return order


def eval_expr(expr, values):
    stack = [(expr, False)]
    results = []
    while stack:
        node, done = stack.pop()
        if node.kind == "const":
            results.append(node.value)
        elif node.kind == "ref":
            results.append(values[node.value])
        elif not done:
            stack.append((node, True))
            for a in reversed(node.args):
                stack.append((a, False))
        else:
            n = len(node.args)
            vals = results[len(results) - n:]
            del results[len(results) - n:]
            results.append(OP_FUNCS[node.op](vals))
    return results[0]


def evaluate(c, inputs):
    """Evaluate all signals of circuit c given dict input name -> 0/1."""
    values = dict(inputs)
    for name in topo_order(c):
        values[name] = eval_expr(c.assigns[name], values)
    return values


def _opt_value(args, i, opt):
    a = args[i]
    if a == opt:
        if i + 1 >= len(args):
            raise CliUsageError("%s requires a value" % opt)
        return args[i + 1], i + 2
    return a[len(opt) + 1:], i + 1


def cmd_eval(args, out):
    path = None
    sets = []
    default = None
    allow_extra = False
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--set" or a.startswith("--set="):
            val, i = _opt_value(args, i, "--set")
            if "=" not in val or not val.split("=", 1)[0].strip():
                raise CliUsageError("eval: --set expects name=value, got %r" % val)
            name, v = val.split("=", 1)
            sets.append((name.strip(), v))
        elif a == "--default" or a.startswith("--default="):
            val, i = _opt_value(args, i, "--default")
            default = parse_bit(val, "--default")
        elif a == "--allow-extra":
            allow_extra = True
            i += 1
        elif a.startswith("-") and a != "-":
            raise CliUsageError("unknown option: %s" % a)
        else:
            if path is not None:
                raise CliUsageError("eval: unexpected extra argument: %s" % a)
            path = a
            i += 1
    if path is None:
        raise CliUsageError("eval: missing required argument <file.circ>")

    c = load_circ(path)
    inset = set(c.inputs)
    values = {}
    unknown = []
    for name, v in sets:
        bit = parse_bit(v, "input %r" % name)
        if name not in inset:
            if name not in unknown:
                unknown.append(name)
            continue
        values[name] = bit
    if unknown and not allow_extra:
        raise UnknownInputError(
            "unknown input%s: %s" % ("s" if len(unknown) > 1 else "", ", ".join(unknown)))
    missing = [n for n in sorted(c.inputs) if n not in values]
    if missing:
        if default is None:
            raise MissingInputError(
                "missing value for input%s: %s" % ("s" if len(missing) > 1 else "",
                                                   ", ".join(missing)))
        for n in missing:
            values[n] = default

    result = evaluate(c, values)
    outs = [{"name": n, "msb": 0, "lsb": 0, "value": str(result[n])}
            for n in sorted(c.outputs)]
    text = "\n".join("%s=%s" % (o["name"], o["value"]) for o in outs)
    return out.success("eval", {"mode": "2val", "radix": "bin", "outputs": outs}, text)


HANDLERS = {"check": cmd_check, "eval": cmd_eval}


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]

    json_mode = "--json" in argv
    out = Output(json_mode)
    command = "__cli__"
    try:
        if "--help" in argv or "-h" in argv:
            sys.stdout.write(HELP_TEXT)
            return EXIT_OK

        rest = [a for a in argv if a != "--json"]
        command_idx = None
        for idx, a in enumerate(rest):
            if not (a.startswith("-") and a != "-"):
                command_idx = idx
                break
        pre = rest[:command_idx] if command_idx is not None else rest
        sub = rest[command_idx + 1:] if command_idx is not None else []
        if command_idx is not None and rest[command_idx] in COMMANDS:
            command = rest[command_idx]

        unknown = [f for f in pre if f != "--version"]

        if ("--version" in pre or "--version" in sub) and not unknown:
            if json_mode:
                out.emit_json({"ok": True, "command": "__version__", "version": VERSION})
            else:
                sys.stdout.write(VERSION + "\n")
            return EXIT_OK

        if unknown:
            raise CliUsageError("unknown option: %s" % unknown[0])
        if command_idx is None:
            raise CliUsageError("no command given (try --help)")
        if command == "__cli__":
            raise CliUsageError("unknown command: %r" % rest[command_idx])
        return HANDLERS[command](sub, out)
    except CircError as e:
        return out.error(command, e)
    except Exception as e:  # pragma: no cover - safety net
        return out.error(command, InternalError("internal error: %s: %s" % (type(e).__name__, e)))


if __name__ == "__main__":
    sys.exit(main())
