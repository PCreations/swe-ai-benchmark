"""Command line interface."""
import argparse
import os
import shutil
import sys
import tomllib

from .errors import PipeSyntaxError, InvalidPipe, CacheError
from .cache import normalize_cache, build_variant
from .lang import parse_expression
from .pipefile import parse_pipe
from .runner import Runner
from .validate import check_call, eval_static, validate


def load_config(path):
    if path is None:
        return {}
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except OSError as e:
        raise PipeSyntaxError(f"cannot read config {path!r}: {e}")
    except tomllib.TOMLDecodeError as e:
        raise PipeSyntaxError(f"invalid TOML in {path!r}: {e}")


def parse_entry(entry):
    if not isinstance(entry, str) or not entry.strip():
        raise PipeSyntaxError("config 'entry' must be a non-empty string")
    node = parse_expression(entry.strip())
    if node[0] == "var":
        return node[1], [], []
    if node[0] == "call":
        return node[1], node[2], node[3]
    raise PipeSyntaxError(f"invalid entry {entry!r}")


def clean_dir(path):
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
    ap = argparse.ArgumentParser(prog="launch.py")
    ap.add_argument("pipeline")
    ap.add_argument("--workspace", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--config", default=None)
    args = ap.parse_args(argv)

    try:
        with open(args.pipeline, "r", encoding="utf-8") as f:
            text = f.read()
    except OSError as e:
        raise PipeSyntaxError(f"cannot read pipeline {args.pipeline!r}: {e}")

    tasks = parse_pipe(text)
    config = load_config(args.config)

    entry_name, entry_args, entry_kwargs = parse_entry(config.get("entry", "main"))
    clean_cwd = config.get("clean_cwd", False)
    if not isinstance(clean_cwd, bool):
        raise PipeSyntaxError("config 'clean_cwd' must be a bool")
    env_cfg = config.get("env", {})
    if not isinstance(env_cfg, dict):
        raise PipeSyntaxError("config 'env' must be a table")

    env = dict(os.environ)
    for k, v in env_cfg.items():
        if isinstance(v, bool):
            v = "TRUE" if v else "FALSE"
        env[str(k)] = str(v)

    cache_cfg = config.get("cache", {})
    if not isinstance(cache_cfg, dict):
        raise PipeSyntaxError("config 'cache' must be a table")
    g_enabled = cache_cfg.get("enabled", True)
    if not isinstance(g_enabled, bool):
        raise PipeSyntaxError("config 'cache.enabled' must be a bool")
    g_location = cache_cfg.get("location")
    if g_location is not None and (not isinstance(g_location, str) or not g_location):
        raise PipeSyntaxError("config 'cache.location' must be a non-empty string")
    force_refresh = cache_cfg.get("force_refresh", [])
    if not isinstance(force_refresh, list) or not all(
            isinstance(x, str) for x in force_refresh):
        raise PipeSyntaxError("config 'cache.force_refresh' must be a list of strings")

    workspace = os.path.abspath(args.workspace)
    outdir = os.path.abspath(args.output)

    validate(tasks, env, workspace)
    def apply_policy(t):
        if (not g_enabled or t.name in force_refresh or t.cache_cfg is None
                or not t.cache_cfg["enabled"]):
            t.cache_cfg = None
        elif g_location is not None:
            t.cache_cfg["location"] = g_location

    for t in tasks.values():
        t.cache_cfg = normalize_cache(t)
        apply_policy(t)
    for t in tasks.values():
        t.variants = {}
        for vname, (base, overrides) in t.variant_decls.items():
            v = build_variant(tasks[base], vname, overrides, env)
            apply_policy(v)
            t.variants[vname] = v
    check_call(None, entry_name, entry_args, entry_kwargs, tasks, env)
    e_args = [eval_static(a, env) for a in entry_args]
    e_kwargs = [(k, eval_static(a, env)) for k, a in entry_kwargs]

    os.makedirs(workspace, exist_ok=True)
    os.makedirs(outdir, exist_ok=True)
    if clean_cwd:
        clean_dir(workspace)

    runner = Runner(tasks, workspace, outdir, env)
    try:
        runner.prepare_caches()
        ok = runner.call(entry_name, e_args, e_kwargs, None)
    finally:
        runner.close()
    return 0 if ok else 1


def main(argv):
    try:
        return run(argv)
    except PipeSyntaxError as e:
        sys.stderr.write(f"SYNTAX_ERROR:{e}\n")
        return 2
    except InvalidPipe as e:
        sys.stderr.write(f"INVALID_PIPE:{e}\n")
        return 3
    except CacheError as e:
        sys.stderr.write(f"CACHE_ERROR:{e}\n")
        return 5
