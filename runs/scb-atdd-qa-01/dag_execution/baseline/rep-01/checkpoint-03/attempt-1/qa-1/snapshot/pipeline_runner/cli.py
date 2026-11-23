"""Command line interface."""
import argparse
import os
import shutil
import sys

try:
    import tomllib  # type: ignore
except ImportError:  # pragma: no cover
    import tomli as tomllib  # type: ignore

from .errors import InvalidPipe, PipelineError, PipeSyntaxError
from .evaluator import eval_const
from .exprparser import parse_expression
from .pipefile import parse_pipe
from .cache import load_global_config
from .runner import Runner, check_call_static, validate


class ArgParser(argparse.ArgumentParser):
    def error(self, message):
        sys.stderr.write("SYNTAX_ERROR:%s\n" % message)
        sys.exit(2)


def env_str(v):
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (list, dict)):
        raise PipeSyntaxError("environment value must be a scalar")
    return str(v)


def load_config(path):
    if path is None:
        return {}
    try:
        with open(path, "rb") as fh:
            data = tomllib.load(fh)
    except OSError as e:
        raise PipeSyntaxError("cannot read config %r: %s" % (path, e.strerror))
    except Exception as e:  # TOMLDecodeError
        raise PipeSyntaxError("invalid TOML: %s" % e)
    if "entry" in data and not isinstance(data["entry"], str):
        raise PipeSyntaxError("entry must be a string")
    if "clean_cwd" in data and not isinstance(data["clean_cwd"], bool):
        raise PipeSyntaxError("clean_cwd must be a bool")
    if "env" in data and not isinstance(data["env"], dict):
        raise PipeSyntaxError("env must be a table")
    return data


def parse_entry(text, env):
    text = text.strip()
    if not text:
        raise PipeSyntaxError("empty entry")
    node = parse_expression(text)
    if node[0] == "var":
        return node[1], [], [], [], []
    if node[0] != "call":
        raise PipeSyntaxError("invalid entry %r" % text)
    args = [eval_const(a, env) for a in node[2]]
    kwargs = [(k, eval_const(a, env)) for k, a in node[3]]
    return node[1], args, kwargs, node[2], node[3]


def wipe_dir(path):
    for name in os.listdir(path):
        p = os.path.join(path, name)
        if os.path.isdir(p) and not os.path.islink(p):
            shutil.rmtree(p, ignore_errors=True)
        else:
            try:
                os.remove(p)
            except OSError:
                pass


def run(argv):
    ap = ArgParser(prog="launch.py")
    ap.add_argument("pipeline")
    ap.add_argument("--workspace", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--config", default=None)
    ns = ap.parse_args(argv)

    config = load_config(ns.config)
    try:
        with open(ns.pipeline, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError as e:
        raise PipeSyntaxError("cannot read pipeline %r: %s" % (ns.pipeline, e.strerror))
    tasks_list = parse_pipe(text)

    env = dict(os.environ)
    for k, v in (config.get("env") or {}).items():
        env[str(k)] = env_str(v)

    entry_text = config.get("entry", "main")
    name, args, kwargs, arg_nodes, kwarg_nodes = parse_entry(entry_text, env)

    cache_global = load_global_config(config)
    tasks = validate(tasks_list, env)
    if name not in tasks:
        raise InvalidPipe("entry task %r is not defined" % name)
    check_call_static(tasks[name], arg_nodes, kwarg_nodes, "entry")

    workspace = os.path.abspath(ns.workspace)
    os.makedirs(workspace, exist_ok=True)
    if config.get("clean_cwd", False):
        wipe_dir(workspace)
    output_dir = os.path.abspath(ns.output)
    os.makedirs(output_dir, exist_ok=True)

    with open(os.path.join(output_dir, "jobs.jsonl"), "w", encoding="utf-8") as fh:
        runner = Runner(tasks, workspace, env, fh, cache_global)
        ok = runner.run_task(name, args, kwargs, None)
    return 0 if ok else 1


def main(argv):
    try:
        return run(argv)
    except PipelineError as e:
        sys.stdout.flush()
        sys.stderr.write(e.render() + "\n")
        return e.exit_code
    except RecursionError:
        sys.stderr.write("INVALID_PIPE:expression nesting too deep\n")
        return 3
