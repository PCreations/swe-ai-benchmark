"""Command-line interface."""
import json
import sys

from . import __version__
from .errors import CircError, CliUsageError, InternalError

HELP = """\
usage: circopt [--help] [--version] [--json] <command> [args]

Circuit optimizer toolkit.

Global flags:
  --help       Show this help and exit
  --version    Show version and exit
  --json       Emit exactly one JSON object on stdout

Commands:
  check <file.circ>   Parse and validate a circuit file

Exit codes:
  0 success, 1 usage error, 2 parse error, 3 validation error,
  4 internal error, 10 non-equivalence
"""

COMMANDS = ("check",)


def _emit_json(obj):
    sys.stdout.write(json.dumps(obj, separators=(",", ":")) + "\n")


def _sig(name, msb=0, lsb=0):
    return {"name": name, "msb": msb, "lsb": lsb}


def cmd_check(args):
    from .circ import load_circ
    if len(args) != 1:
        raise CliUsageError("check requires exactly one file argument")
    circ = load_circ(args[0])
    return {
        "format": "circ",
        "inputs": [_sig(n) for n in sorted(circ.inputs)],
        "outputs": [_sig(n) for n in sorted(circ.outputs)],
    }


def _format_check_text(res):
    def fmt(lst):
        return ", ".join(s["name"] for s in lst) or "(none)"
    return f"ok: inputs: {fmt(res['inputs'])}; outputs: {fmt(res['outputs'])}"


HANDLERS = {"check": (cmd_check, _format_check_text)}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    json_mode = "--json" in argv
    if "--help" in argv or "-h" in argv:
        sys.stdout.write(HELP)
        return 0

    command = "__cli__"
    try:
        flags = []
        positionals = []
        for a in argv:
            if a == "--json":
                continue
            if a.startswith("-") and a != "-":
                flags.append(a)
            else:
                positionals.append(a)
        if positionals and positionals[0] in COMMANDS:
            command = positionals[0]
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
        if flags:
            raise CliUsageError(f"unknown flag for {command}: {flags[0]}")
        handler, text_fmt = HANDLERS[command]
        result = handler(positionals[1:])
        if json_mode:
            _emit_json({"ok": True, "command": command, **result})
        else:
            print(text_fmt(result))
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
