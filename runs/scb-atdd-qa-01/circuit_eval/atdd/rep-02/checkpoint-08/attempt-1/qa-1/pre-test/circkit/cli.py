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
  --seed S     Seed for randomized behavior (non-negative integer)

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
  cone <file> -o <out_file> --outputs y,z [--format ...] [--out-format circ|json]
                      Extract the subcircuit needed for the given outputs
  truth-table <file> --max-input-bits N [--format ...] [--radix bin|hex|dec]
                   [-o <path>] [--out-format csv|json]
                      Print the complete 2val truth table
  equiv <a> <b> --max-input-bits N [--format ...] [--trials T] [--outputs y,z]
                      Check functional equivalence of two circuits
  opt <file> -o <out_file> [--format ...] [--out-format circ|json|bench]
                   [--pipeline default|clean|area|depth] [--passes p1,p2,...]
                   [--max-iters K] [--fanin-limit none|2|3|4] [--rename keep|compact]
                   [--verify --max-input-bits N [--trials T]] [--report <path>]
                      Optimize a circuit

Exit codes:
  0 success, 1 usage error, 2 parse error, 3 validation error,
  4 internal error, 10 non-equivalence
"""

COMMANDS = ("check", "eval", "stats", "lint", "dot", "cone", "truth-table", "equiv", "opt")
VALUE_FLAGS = ("--set", "--default", "--radix", "--mode", "--format",
               "--max-input-bits", "-o", "--cone", "--outputs", "--out-format",
               "--trials", "--seed", "--pipeline", "--passes", "--max-iters",
               "--fanin-limit", "--rename", "--report")
GLOBAL_FLAGS = ("--seed",)
MODES = ("2val", "3val")
RADIXES = ("bin", "hex", "dec")
# flags accepted per command
COMMAND_FLAGS = {
    "check": ("--format",),
    "eval": ("--format", "--set", "--default", "--allow-extra", "--radix", "--mode"),
    "stats": ("--format",),
    "lint": ("--format", "--max-input-bits"),
    "dot": ("--format", "-o", "--cone"),
    "cone": ("--format", "-o", "--outputs", "--out-format"),
    "truth-table": ("--format", "--max-input-bits", "--radix", "-o", "--out-format",
                    "--mode"),
    "equiv": ("--format", "--max-input-bits", "--trials", "--outputs"),
    "opt": ("--format", "-o", "--out-format", "--pipeline", "--passes", "--max-iters",
            "--fanin-limit", "--rename", "--verify", "--max-input-bits", "--trials",
            "--report"),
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


def _last(opts, flag, default=None):
    val = default
    for f, v in opts:
        if f == flag:
            val = v
    return val


def _nonneg_int(opts, flag, default):
    v = _last(opts, flag)
    if v is None:
        return default
    if not v.isdigit():
        raise CliUsageError(f"invalid {flag} '{v}' (expected a non-negative integer)")
    return int(v, 10)


def _parse_seed(opts):
    return _nonneg_int(opts, "--seed", 0)


def _split_names(v):
    return [c.strip() for c in v.split(",") if c.strip()]


def _write(path, text):
    try:
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    except OSError as e:
        raise CliUsageError(f"cannot write '{path}': {e.strerror or e}")


def cmd_cone(args, opts):
    from .errors import UnknownOutputFormatError, UnsupportedFeatureError
    from .tools import extract_cone, write_circ_text, write_json_text
    _check_format_opt(opts)
    out = _last(opts, "-o")
    if out is None:
        raise CliUsageError("cone requires -o <out_file>")
    outs = _last(opts, "--outputs")
    if outs is None or not _split_names(outs):
        raise CliUsageError("cone requires --outputs name1,name2,...")
    fmt = _last(opts, "--out-format")
    if fmt is not None:
        if fmt == "bench":
            raise UnsupportedFeatureError("BENCH output is not supported by cone")
        if fmt not in ("circ", "json"):
            raise CliUsageError(f"invalid --out-format '{fmt}' (expected circ or json)")
    else:
        low = out.lower()
        if low.endswith(".circ"):
            fmt = "circ"
        elif low.endswith(".json"):
            fmt = "json"
        elif low.endswith(".bench"):
            raise UnsupportedFeatureError("BENCH output is not supported by cone")
        else:
            raise UnknownOutputFormatError(
                f"cannot infer output format from '{out}' (use .circ or .json)")
    path = _single_file(args, "cone")
    circ, _fmt = _load(path, opts)
    cone = extract_cone(circ, _split_names(outs))
    text = write_circ_text(circ, cone) if fmt == "circ" else write_json_text(circ, cone)
    _write(out, text)
    return {"out_path": out}


def _format_cone_text(res):
    return f"wrote {res['out_path']}"


def cmd_truth_table(args, opts):
    from .errors import UnsupportedFeatureError
    from .tools import truth_table, truth_table_csv
    _check_format_opt(opts)
    radix = _last(opts, "--radix", "bin")
    if radix not in RADIXES:
        raise CliUsageError(f"invalid --radix '{radix}' (expected bin, hex or dec)")
    mode = _last(opts, "--mode", "2val")
    if mode not in MODES:
        raise CliUsageError(f"invalid --mode '{mode}' (expected 2val or 3val)")
    if mode == "3val":
        raise UnsupportedFeatureError("truth-table supports only 2val mode")
    out_fmt = _last(opts, "--out-format")
    if out_fmt is not None and out_fmt not in ("csv", "json"):
        raise CliUsageError(f"invalid --out-format '{out_fmt}' (expected csv or json)")
    limit = _nonneg_int(opts, "--max-input-bits", 16)
    out = _last(opts, "-o")
    path = _single_file(args, "truth-table")
    circ, _fmt = _load(path, opts)
    ins, outs, rows = truth_table(circ, limit, radix)
    result = {
        "radix": radix,
        "inputs": [_sig(n, *circ.ranges[n]) for n in ins],
        "outputs": [_sig(n, *circ.ranges[n]) for n in outs],
        "rows": rows,
    }
    csv = truth_table_csv(ins, outs, rows)
    if out is not None:
        if out_fmt == "json":
            _write(out, json.dumps({"ok": True, "command": "truth-table", **result},
                                   indent=2) + "\n")
        else:
            _write(out, csv)
        result["_text"] = ""
    else:
        result["_text"] = csv.rstrip("\n")
    return result


def _format_truth_table_text(res):
    return res["_text"]


def cmd_equiv(args, opts):
    from .tools import check_equiv
    _check_format_opt(opts)
    if len(args) != 2:
        raise CliUsageError("equiv requires exactly two circuit files")
    limit = _nonneg_int(opts, "--max-input-bits", 16)
    trials = _nonneg_int(opts, "--trials", 10000)
    seed = _parse_seed(opts)
    outs = _last(opts, "--outputs")
    outputs = _split_names(outs) if outs is not None else None
    ca, _ = _load(args[0], opts)
    cb, _ = _load(args[1], opts)
    res = check_equiv(ca, cb, limit, trials, outputs, seed)
    if not res["equivalent"]:
        res["_exit_code"] = 10
    return res


def _format_equiv_text(res):
    if res["equivalent"]:
        return f"equivalent ({res['method']}, {res['comparisons']} comparisons)"
    cex = res["counterexample"]
    lines = [f"not equivalent ({res['method']}, {res['comparisons']} comparisons)"]
    lines.append("inputs: " + " ".join(f"{i['name']}={i['value']}" for i in cex["inputs"]))
    lines.append("a: " + " ".join(f"{o['name']}={o['value']}" for o in cex["a_outputs"]))
    lines.append("b: " + " ".join(f"{o['name']}={o['value']}" for o in cex["b_outputs"]))
    return "\n".join(lines)


def cmd_opt(args, opts):
    from .analysis import stats
    from .errors import UnknownOutputFormatError
    from .formats import load_circuit
    from .optimize import (PASSES, PIPELINES, finalize, optimize, write_bench,
                           write_circ, write_json)
    from .tools import check_equiv
    _check_format_opt(opts)
    out = _last(opts, "-o")
    if out is None:
        raise CliUsageError("opt requires -o <out_file>")
    pipeline = _last(opts, "--pipeline", "default")
    if pipeline not in PIPELINES:
        raise CliUsageError(f"invalid --pipeline '{pipeline}' "
                            "(expected default, clean, area or depth)")
    passes_opt = _last(opts, "--passes")
    if passes_opt is not None:
        passes = _split_names(passes_opt)
        if not passes:
            raise CliUsageError("--passes requires at least one pass name")
        for p in passes:
            if p not in PASSES:
                raise CliUsageError(f"unknown pass '{p}' (expected one of "
                                    + ", ".join(PASSES) + ")")
    else:
        passes = list(PIPELINES[pipeline])
    max_iters = _nonneg_int(opts, "--max-iters", 6)
    fl = _last(opts, "--fanin-limit", "none")
    if fl not in ("none", "2", "3", "4"):
        raise CliUsageError(f"invalid --fanin-limit '{fl}' (expected none, 2, 3 or 4)")
    limit = None if fl == "none" else int(fl)
    rename = _last(opts, "--rename", "keep")
    if rename not in ("keep", "compact"):
        raise CliUsageError(f"invalid --rename '{rename}' (expected keep or compact)")
    verify = any(f == "--verify" for f, _ in opts)
    if verify and _last(opts, "--max-input-bits") is None:
        raise CliUsageError("--verify requires --max-input-bits")
    limit_bits = _nonneg_int(opts, "--max-input-bits", 16)
    trials = _nonneg_int(opts, "--trials", 10000)
    seed = _parse_seed(opts)
    report = _last(opts, "--report")
    fmt = _last(opts, "--out-format")
    if fmt is not None:
        if fmt not in ("circ", "json", "bench"):
            raise CliUsageError(f"invalid --out-format '{fmt}' (expected circ, json or bench)")
    else:
        low = out.lower()
        for ext in ("circ", "json", "bench"):
            if low.endswith("." + ext):
                fmt = ext
                break
        else:
            raise UnknownOutputFormatError(
                f"cannot infer output format from '{out}' (use .circ, .json or .bench)")
    path = _single_file(args, "opt")
    circ, _fmt = _load(path, opts)
    st, log = optimize(circ, passes, max_iters, limit)
    st = finalize(st, rename)
    writer = {"circ": write_circ, "json": write_json, "bench": write_bench}[fmt]
    text = writer(st)
    _write(out, text)
    result = {"out_path": out}
    out_circ = None
    if verify or report is not None:
        out_circ, _ = load_circuit(out, fmt)
    if report is not None:
        rep = {"input_stats": stats(circ), "output_stats": stats(out_circ),
               "passes": log}
        _write(report, json.dumps(rep, indent=2) + "\n")
        result["report_path"] = report
    if verify:
        res = check_equiv(circ, out_circ, limit_bits, trials, None, seed)
        if not res["equivalent"]:
            return {"equivalent": False, "counterexample": res["counterexample"],
                    "_exit_code": 10, "_text": "verification failed: not equivalent"}
    return result


def _format_opt_text(res):
    if "_text" in res:
        return res["_text"]
    return f"wrote {res['out_path']}"


HANDLERS = {
    "opt": (cmd_opt, _format_opt_text),
    "cone": (cmd_cone, _format_cone_text),
    "truth-table": (cmd_truth_table, _format_truth_table_text),
    "equiv": (cmd_equiv, _format_equiv_text),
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
            if f not in COMMAND_FLAGS[command] and f not in GLOBAL_FLAGS:
                raise CliUsageError(f"unknown flag for {command}: {f}")
        _parse_seed(opts)
        handler, text_fmt = HANDLERS[command]
        result = handler(positionals[1:], opts)
        exit_code = result.pop("_exit_code", 0)
        if json_mode:
            _emit_json({"ok": True, "command": command,
                        **{k: v for k, v in result.items() if not k.startswith("_")}})
        else:
            text = text_fmt(result)
            if text:
                print(text)
        return exit_code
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
