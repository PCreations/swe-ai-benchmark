"""Command line interface."""
import argparse
import os
import shutil
import sys
import tomllib

from . import lang
from .cache import normalize_config
from .errors import CacheError, InvalidPipe, PipeSyntaxError
from .interp import Context, Evaluator
from .pipefile import parse_pipe
from .runner import Runner, bind_args, within
from .values import cast_dynamic, check_value

BUILTINS = {"len", "contains", "equals", "exists", "fail", "fails"}
LITERALS = {"num", "str", "bool", "list"}


def load_config(path):
    if path is None:
        return {}
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except tomllib.TOMLDecodeError as e:
        raise PipeSyntaxError(f"invalid TOML config: {e}")
    except OSError as e:
        raise PipeSyntaxError(f"cannot read config: {e}")
    if "entry" in data and not isinstance(data["entry"], str):
        raise PipeSyntaxError("entry must be a string")
    if "clean_cwd" in data and not isinstance(data["clean_cwd"], bool):
        raise PipeSyntaxError("clean_cwd must be a bool")
    if "env" in data and not isinstance(data["env"], dict):
        raise PipeSyntaxError("env must be a table")
    cache = data.get("cache", {})
    if not isinstance(cache, dict):
        raise CacheError("[cache] must be a table")
    if not isinstance(cache.get("enabled", True), bool):
        raise CacheError("cache.enabled must be a bool")
    loc = cache.get("location")
    if loc is not None and (not isinstance(loc, str) or not loc):
        raise CacheError("cache.location must be a non-empty string")
    fr = cache.get("force_refresh", [])
    if not isinstance(fr, list) or not all(isinstance(x, str) for x in fr):
        raise CacheError("cache.force_refresh must be a list of task names")
    return data


def env_str(v):
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    return str(v)


def const_eval(expr, env, workspace):
    ctx = Context({}, workspace, workspace, workspace, env)
    return Evaluator(ctx, "const").eval(expr)


def resolve_defaults(tasks, env, workspace):
    for task in tasks.values():
        for p in task.params:
            if not p.has_default:
                continue
            e = p.default_expr
            what = f"default of {task.name}.{p.name}"
            if e[0] == "env" or (e[0] == "dvar" and not e[1].startswith("params.")
                                 and e[1] not in ("workspace", "output")):
                name = e[1]
                if name not in env:
                    raise InvalidPipe(f"{what}: undefined environment variable {name!r}")
                p.default = cast_dynamic(env[name], p.type, what)
            else:
                val = const_eval(e, env, workspace)
                p.default = check_value(val, p.type, what)


def is_literal(e):
    if e[0] in ("num", "str", "bool"):
        return True
    if e[0] == "list":
        return all(is_literal(x) for x in e[1])
    if e[0] == "unary" and e[1] == "-" and e[2][0] == "num":
        return True
    return False


def check_call(tasks, name, args, kwargs, env, workspace):
    task = tasks[name]
    if len(args) > len(task.params):
        raise InvalidPipe(f"too many arguments for task {name!r}")
    names = [p.name for p in task.params]
    provided = set(names[:len(args)])
    for k, _ in kwargs:
        if k not in names:
            raise InvalidPipe(f"task {name!r} has no parameter {k!r}")
        if k in provided:
            raise InvalidPipe(f"multiple values for {k!r} in call to {name!r}")
        provided.add(k)
    for p in task.params:
        if p.name not in provided and not p.has_default:
            raise InvalidPipe(f"missing argument {p.name!r} for task {name!r}")
    pmap = {p.name: p for p in task.params}
    pairs = list(zip(names, args)) + list(kwargs)
    for pname, e in pairs:
        if is_literal(e) and not (e[0] == "str" and "${" in e[1]):
            check_value(const_eval(e, env, workspace), pmap[pname].type, f"{name}.{pname}")


def validate(tasks, env, workspace):
    graph = {}
    for task in tasks.values():
        if task.run is None and task.requires is None:
            raise InvalidPipe(f"task {task.name!r} needs a run or requires field")
        deps = []
        aliases = {}
        for st in lang.walk_stmts(task.requires or []):
            if st[0] == "cached_decl":
                if st[1] not in tasks:
                    raise InvalidPipe(f"undefined task {st[1]!r} required by {task.name!r}")
                aliases[st[2]] = st[1]
        for e in lang.walk_exprs(task.requires or []):
            if e[0] != "call":
                continue
            _, name, args, kwargs = e
            if name in BUILTINS:
                if name in ("fail", "fails") and (
                        len(args) != 1 or args[0][0] != "call"
                        or (args[0][1] not in tasks and args[0][1] not in aliases)):
                    raise InvalidPipe(f"{name}() expects a task invocation")
                continue
            if name not in tasks and name in aliases:
                name = aliases[name]
            if name not in tasks:
                raise InvalidPipe(f"undefined task {name!r} required by {task.name!r}")
            check_call(tasks, name, args, kwargs, env, workspace)
            deps.append(name)
        graph[task.name] = deps
        for _, kind, body in task.success:
            stmts = [("expr", body)] if kind == "expr" else body
            for e in lang.walk_exprs(stmts):
                if e[0] == "call" and e[1] not in BUILTINS - {"fail", "fails"}:
                    raise InvalidPipe(f"invalid function {e[1]!r} in success of {task.name!r}")

    WHITE, GREY, BLACK = 0, 1, 2
    color = {n: WHITE for n in graph}

    def dfs(n):
        color[n] = GREY
        for d in graph[n]:
            if color[d] == GREY:
                raise InvalidPipe(f"circular dependency involving {d!r}")
            if color[d] == WHITE:
                dfs(d)
        color[n] = BLACK

    for n in graph:
        if color[n] == WHITE:
            dfs(n)


def parse_entry(entry):
    try:
        e = lang.parse_single_expr(entry)
    except PipeSyntaxError as ex:
        raise PipeSyntaxError(f"invalid entry {entry!r}: {ex}")
    if e[0] == "var":
        return e[1], [], []
    if e[0] == "call":
        return e[1], e[2], e[3]
    raise PipeSyntaxError(f"invalid entry {entry!r}")


def clean_dir(path, keep):
    for name in os.listdir(path):
        full = os.path.join(path, name)
        if any(os.path.realpath(k) == os.path.realpath(full)
               or within(k, full) for k in keep):
            continue
        if os.path.isdir(full) and not os.path.islink(full):
            shutil.rmtree(full, ignore_errors=True)
        else:
            try:
                os.remove(full)
            except OSError:
                pass


def run(argv):
    ap = argparse.ArgumentParser(prog="launch.py")
    ap.add_argument("pipeline")
    ap.add_argument("--workspace", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--config", default=None)
    ns = ap.parse_args(argv)

    try:
        with open(ns.pipeline, "r", encoding="utf-8") as f:
            text = f.read()
    except OSError as e:
        raise PipeSyntaxError(f"cannot read pipeline: {e}")
    config = load_config(ns.config)
    tasks = parse_pipe(text)
    entry = config.get("entry", "main")
    entry_name, entry_args, entry_kwargs = parse_entry(entry)

    workspace = os.path.abspath(ns.workspace)
    out_dir = os.path.abspath(ns.output)
    env = dict(os.environ)
    cfg_env = {k: env_str(v) for k, v in config.get("env", {}).items()}
    env.update(cfg_env)

    for task in tasks.values():
        task.cache_cfg = None if task.cache is None else normalize_config(task.cache, task.name)
    resolve_defaults(tasks, env, workspace)
    validate(tasks, env, workspace)
    if entry_name not in tasks:
        raise InvalidPipe(f"entry task {entry_name!r} is not defined")
    check_call(tasks, entry_name, entry_args, entry_kwargs, env, workspace)
    args = [const_eval(a, env, workspace) for a in entry_args]
    kwargs = {k: const_eval(v, env, workspace) for k, v in entry_kwargs}
    bind_args(tasks[entry_name], args, kwargs)
    etask = tasks[entry_name]
    if etask.output is not None and "${params." not in etask.output:
        p = etask.output.replace("${workspace}", workspace)
        if not within(os.path.join(workspace, p), workspace):
            raise InvalidPipe(f"output path {etask.output!r} escapes the workspace")

    os.makedirs(workspace, exist_ok=True)
    os.makedirs(out_dir, exist_ok=True)
    if config.get("clean_cwd", False):
        keep = [out_dir, os.path.abspath(ns.pipeline)]
        if ns.config:
            keep.append(os.path.abspath(ns.config))
        clean_dir(workspace, keep)

    cache_cfg = config.get("cache", {})
    loc = cache_cfg.get("location")
    if loc is not None:
        loc = os.path.join(workspace, os.path.expanduser(loc))
    cache_settings = {"enabled": cache_cfg.get("enabled", True), "location": loc,
                      "force_refresh": cache_cfg.get("force_refresh", [])}
    runner = Runner(tasks, workspace, out_dir, cfg_env_merged(cfg_env), cache_settings)
    ok = runner.run_task(entry_name, args, kwargs, None, workspace)
    return 0 if ok else 1


def cfg_env_merged(cfg_env):
    env = dict(os.environ)
    env.update(cfg_env)
    return env


def main(argv):
    try:
        return run(argv)
    except PipeSyntaxError as e:
        sys.stdout.flush()
        print(f"SYNTAX_ERROR:{e}", file=sys.stderr)
        return 2
    except InvalidPipe as e:
        sys.stdout.flush()
        print(f"INVALID_PIPE:{e}", file=sys.stderr)
        return 3
    except CacheError as e:
        sys.stdout.flush()
        print(f"CACHE_ERROR:{e}", file=sys.stderr)
        return 5
    except RecursionError:
        print("INVALID_PIPE:recursion too deep", file=sys.stderr)
        return 3
