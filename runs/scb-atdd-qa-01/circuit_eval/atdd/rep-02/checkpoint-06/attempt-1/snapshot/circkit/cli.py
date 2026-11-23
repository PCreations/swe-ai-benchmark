"""Command-line interface."""
import json
import sys

from . import __version__
from .errors import CircError, CliUsageError, InternalError, RadixNotAllowedIn3ValError

HELP = """\
usage: circopt [--help] [--version] [--json] <command> [args]

Circuit optimizer toolkit.

Global flags:
  --help       Show this help and exit
  --version    Show version and exit
  --json       Emit exactly one JSON object on stdout

Commands:
  check <file> [--format auto|circ|json|bench]
                      Parse and validate a circuit file
  eval <file> [--format auto|circ|json|bench] [--set name=value ...] [--default 0|1] [--allow-extra]
                   [--radix bin|hex|dec] [--mode 2val|3val]
                      Evaluate the circuit and print outputs
  stats <file> [--format ...]
                      Print structural metrics
  lint <file> [--format ...] [--max-input-bits N]
                      Report warnings about potential issues
  dot <file> -o <dot_file> [--format ...] [--cone out1,out2,...]
                      Export the circuit as a Graphviz DOT graph

Exit codes:
  0 success, 1 usage error, 2 parse error, 3 validation error,
  4 internal error, 10 non-equivalence
"""

COMMANDS = ("check", "eval", "stats", "lint", "dot")
VALUE_FLAGS = ("--set", "--default", "--radix", "--mode", "--format",
               "--max-input-bits", "-o", "--cone")
MODES = ("2val", "3val")
RADIXES = ("bin", "hex", "dec")
# flags accepted per command
COMMAND_FLAGS = {
    "check": ("--format",),
    "eval": ("--format", "--set", "--default", "--allow-extra", "--radix", "--mode"),
    "stats": ("--format",),
    "lint": ("--format", "--max-input-bits"),
    "dot": ("--format", "-o", "--cone"),
}


def _emit_json(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")


def _sig(name, msb=0, lsb=0):
    return {"name": name, "msb": msb, "lsb": lsb}


def _load(path, opts):
    from .formats import load_circuit
    fmt = "auto"
    for f, v in opts:
        if f == "--format":
            fmt = v
    return load_circuit(path, fmt)


def _check_format_opt(opts):
    from .formats import FORMATS
    for f, v in opts:
        if f == "--format" and v not in FORMATS:
            raise CliUsageError(
                f"invalid --format '{v}' (expected auto, circ, json or bench)")


def cmd_check(args, opts):
    _check_format_opt(opts)
    if len(args) != 1:
        raise CliUsageError("check requires exactly one file argument")
    circ, fmt = _load(args[0], opts)
    return {
        "format": fmt,
        "inputs": [_sig(n, *circ.ranges[n]) for n in sorted(circ.inputs)],
        "outputs": [_sig(n, *circ.ranges[n]) for n in sorted(circ.outputs)],
    }


def _format_check_text(res):
    def fmt(lst):
        return ", ".join(s["name"] for s in lst) or "(none)"
    return f"ok: inputs: {fmt(res['inputs'])}; outputs: {fmt(res['outputs'])}"


def cmd_eval(args, opts):
    from .evaluate import evaluate, parse_bit, resolve_inputs
    from .evaluate3 import evaluate3, format_value3, parse_bit3, resolve_inputs3
    from .literals import format_value
    _check_format_opt(opts)
    if len(args) != 1:
        raise CliUsageError("eval requires exactly one file argument")
    radix = "bin"
    for f, v in opts:
        if f == "--radix":
            if v not in RADIXES:
                raise CliUsageError(f"invalid --radix '{v}' (expected bin, hex or dec)")
            radix = v
    mode = "2val"
    for f, v in opts:
        if f == "--mode":
            if v not in MODES:
                raise CliUsageError(f"invalid --mode '{v}' (expected 2val or 3val)")
            mode = v
    if mode == "3val" and radix != "bin":
        raise RadixNotAllowedIn3ValError(
            f"--radix {radix} is not allowed with --mode 3val (only bin)")
    default = None
    defaults = [v for f, v in opts if f == "--default"]
    if defaults:
        if mode == "3val":
            default = parse_bit3(defaults[-1], "--default")
        else:
            default = parse_bit(defaults[-1], "--default")
    assignments = []
    for f, v in opts:
        if f != "--set":
            continue
        name, eq, raw = v.partition("=")
        if not eq or not name:
            raise CliUsageError(f"--set expects name=value, got '{v}'")
        assignments.append((name, raw))
    allow_extra = any(f == "--allow-extra" for f, _ in opts)
    circ, _fmt = _load(args[0], opts)
    if mode == "3val":
        values = resolve_inputs3(circ, assignments, default, allow_extra)
        env = evaluate3(circ, values)
        return {
            "mode": "3val",
            "radix": radix,
            "outputs": [{**_sig(n, *circ.ranges[n]),
                         "value": format_value3(env[n], circ.width(n))}
                        for n in sorted(circ.outputs)],
        }
    values = resolve_inputs(circ, assignments, default, allow_extra)
    env = evaluate(circ, values)
    return {
        "mode": "2val",
        "radix": radix,
        "outputs": [{**_sig(n, *circ.ranges[n]),
                     "value": format_value(env[n], circ.width(n), radix)}
                    for n in sorted(circ.outputs)],
    }


def _format_eval_text(res):
    return "\n".join(f"{o['name']}={o['value']}" for o in res["outputs"])


def _single_file(args, command):
    if len(args) != 1:
        raise CliUsageError(f"{command} requires exactly one file argument")
    return args[0]


def cmd_stats(args, opts):
    from .analysis import stats
    _check_format_opt(opts)
    path = _single_file(args, "stats")
    circ, _fmt = _load(path, opts)
    return stats(circ)


def _format_stats_text(res):
    lines = [f"{k}: {v}" for k, v in res.items() if k != "op_histogram"]
    lines.append("op_histogram: " + ", ".join(
        f"{k}={v}" for k, v in res["op_histogram"].items()))
    return "\n".join(lines)


def cmd_lint(args, opts):
    from .analysis import lint
    _check_format_opt(opts)
    limit = 16
    for f, v in opts:
        if f == "--max-input-bits":
            try:
                limit = int(v, 10)
            except ValueError:
                limit = -1
            if limit < 0 or not v.strip().isdigit():
                raise CliUsageError(
                    f"invalid --max-input-bits '{v}' (expected a non-negative integer)")
    path = _single_file(args, "lint")
    circ, _fmt = _load(path, opts)
    return {"warnings": lint(circ, limit)}


def _format_lint_text(res):
    out = []
    for w in res["warnings"]:
        out.append(f"{w['type']}: {w['message']}")
    return "\n".join(out) or "no warnings"


def cmd_dot(args, opts):
    from .analysis import to_dot
    _check_format_opt(opts)
    out = None
    cone = None
    for f, v in opts:
        if f == "-o":
            out = v
        elif f == "--cone":
            cone = [c.strip() for c in v.split(",") if c.strip()]
    if out is None:
        raise CliUsageError("dot requires -o <dot_file>")
    path = _single_file(args, "dot")
    circ, _fmt = _load(path, opts)
    text = to_dot(circ, cone)
    try:
        with open(out, "w", encoding="utf-8") as fh:
            fh.write(text)
    except OSError as e:
        raise CliUsageError(f"cannot write '{out}': {e.strerror or e}")
    return {"dot_path": out}


def _format_dot_text(res):
    return f"wrote {res['dot_path']}"


HANDLERS = {
    "stats": (cmd_stats, _format_stats_text),
    "lint": (cmd_lint, _format_lint_text),
    "dot": (cmd_dot, _format_dot_text),
    "check": (cmd_check, _format_check_text),
    "eval": (cmd_eval, _format_eval_text),
}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    json_mode = "--json" in argv
    if "--help" in argv or "-h" in argv:
        sys.stdout.write(HELP)
        return 0

    command = "__cli__"
    try:
        flags = []
        opts = []  # (flag, value-or-None) in order
        positionals = []
        pending_error = None
        i = 0
        while i < len(argv):
            a = argv[i]
            i += 1
            if a == "--json":
                continue
            if a in VALUE_FLAGS:
                if i >= len(argv):
                    pending_error = pending_error or CliUsageError(f"{a} requires a value")
                    flags.append(a)
                    continue
                flags.append(a)
                opts.append((a, argv[i]))
                i += 1
            elif a.startswith("--") and "=" in a and a.split("=", 1)[0] in VALUE_FLAGS:
                f, v = a.split("=", 1)
                flags.append(f)
                opts.append((f, v))
            elif a.startswith("-") and a != "-":
                flags.append(a)
                opts.append((a, None))
            else:
                positionals.append(a)
        if positionals and positionals[0] in COMMANDS:
            command = positionals[0]
        if pending_error is not None:
            raise pending_error
        if "--version" in flags and command == "__cli__":
            others = [f for f in flags if f != "--version"]
            if others:
                raise CliUsageError(f"unknown flag: {others[0]}")
            if json_mode:
                _emit_json({"ok": True, "command": "__version__", "version": __version__})
            else:
                print(__version__)
            return 0
        if not positionals:
            if flags:
                raise CliUsageError(f"unknown flag: {flags[0]}")
            raise CliUsageError("no command given (see --help)")
        if command == "__cli__":
            raise CliUsageError(f"unknown command: {positionals[0]}")
        for f in flags:
            if f not in COMMAND_FLAGS[command]:
                raise CliUsageError(f"unknown flag for {command}: {f}")
        handler, text_fmt = HANDLERS[command]
        result = handler(positionals[1:], opts)
        if json_mode:
            _emit_json({"ok": True, "command": command, **result})
        else:
            text = text_fmt(result)
            if text:
                print(text)
        return 0
    except CircError as e:
        return _report(e, command, json_mode)
    except Exception as e:  # pragma: no cover - safety net
        return _report(InternalError(f"internal error: {type(e).__name__}: {e}"),
                       command, json_mode)


def _report(err, command, json_mode):
    if json_mode:
        _emit_json({"ok": False, "command": command, "exit_code": err.exit_code,
                    "error": err.to_dict()})
    else:
        loc = ""
        if err.file is not None:
            loc = err.file
            if err.line is not None:
                loc += f":{err.line}"
                if err.col is not None:
                    loc += f":{err.col}"
            loc += ": "
        sys.stderr.write(f"{loc}{err.type_name}: {err.message}\n")
    return err.exit_code
