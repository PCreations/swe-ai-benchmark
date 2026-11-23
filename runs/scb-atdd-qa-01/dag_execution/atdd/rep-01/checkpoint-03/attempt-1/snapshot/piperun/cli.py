"""Command line entry point."""
import argparse
import os
import shutil
import sys
import tomllib

from .cache import load_global
from .errors import InvalidPipe, PipeError, SyntaxErr
from .evaluator import Context, Interpreter
from .executor import Runner, validate
from .parser import parse_expression, parse_pipe


def load_config(path):
    if path is None:
        return {}
    try:
        with open(path, "rb") as fh:
            cfg = tomllib.load(fh)
    except tomllib.TOMLDecodeError as exc:
        raise SyntaxErr(f"invalid TOML config: {exc}")
    except OSError as exc:
        raise SyntaxErr(f"cannot read config: {exc}")
    env = cfg.get("env", {})
    if not isinstance(env, dict):
        raise SyntaxErr("[env] must be a table")
    entry = cfg.get("entry", "main")
    if not isinstance(entry, str):
        raise SyntaxErr("entry must be a string")
    clean = cfg.get("clean_cwd", False)
    if not isinstance(clean, bool):
        raise SyntaxErr("clean_cwd must be a boolean")
    return {"env": {k: (v if isinstance(v, str) else _env_str(v)) for k, v in env.items()},
            "entry": entry, "clean_cwd": clean, "cache": load_global(cfg)}


def _env_str(v):
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    return str(v)


def parse_entry(entry, env):
    node = parse_expression(entry)
    if node[0] == "var":
        return node[1], [], {}
    if node[0] == "call":
        interp = Interpreter(Context({}, "", "", "", env))
        return node[1], [interp.eval(a) for a in node[2]], {k: interp.eval(v) for k, v in node[3].items()}
    raise SyntaxErr(f"invalid entry {entry!r}")


def clean_dir(path):
    for name in os.listdir(path):
        p = os.path.join(path, name)
        if os.path.isdir(p) and not os.path.islink(p):
            shutil.rmtree(p)
        else:
            os.remove(p)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="launch.py")
    ap.add_argument("pipeline")
    ap.add_argument("--workspace", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--config", default=None)
    ns = ap.parse_args(argv)
    try:
        try:
            with open(ns.pipeline, encoding="utf-8") as fh:
                text = fh.read()
        except OSError as exc:
            raise SyntaxErr(f"cannot read pipeline: {exc}")
        tasks = parse_pipe(text)
        cfg = load_config(ns.config)
        env = cfg.get("env", {})
        entry_name, args, kwargs = parse_entry(cfg.get("entry", "main"), env)
        validate(tasks, env)
        if entry_name not in tasks:
            raise InvalidPipe(f"entry task {entry_name!r} is not defined")

        workspace = os.path.abspath(ns.workspace)
        out_dir = os.path.abspath(ns.output)
        os.makedirs(workspace, exist_ok=True)
        if cfg.get("clean_cwd"):
            clean_dir(workspace)
        os.makedirs(out_dir, exist_ok=True)
        runner = Runner(tasks, workspace, out_dir, env, cfg.get("cache") or load_global({}))
        ok = runner.call(entry_name, args, kwargs, None, workspace)
    except PipeError as exc:
        sys.stdout.flush()
        sys.stderr.write(f"{exc.prefix}:{exc}\n")
        return exc.code
    return 0 if ok else 1
