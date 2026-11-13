"""Pipeline runner CLI entry point."""
import argparse
import os
import sys

from pipeline.errors import CacheError, InvalidPipe, PipeError, SyntaxErr
from pipeline.interp import Interp, Context
from pipeline.parser import parse_pipeline, parse_single_expr
from pipeline.runner import Runner, clean_dir, prepare_cache, validate

def load_config(path):
    try:
        import tomllib as toml_lib
    except ImportError:  # Python < 3.11
        import tomli as toml_lib
    try:
        with open(path, "rb") as f:
            cfg = toml_lib.load(f)
    except OSError as e:
        raise SyntaxErr("cannot read config: %s" % e)
    except toml_lib.TOMLDecodeError as e:
        raise SyntaxErr("invalid TOML: %s" % e)
    entry = cfg.get("entry", "main")
    if not isinstance(entry, str) or not entry.strip():
        raise SyntaxErr("entry must be a non-empty string")
    clean = cfg.get("clean_cwd", False)
    if not isinstance(clean, bool):
        raise SyntaxErr("clean_cwd must be a boolean")
    env = cfg.get("env", {})
    if not isinstance(env, dict):
        raise SyntaxErr("[env] must be a table")
    env_out = {}
    for k, v in env.items():
        if isinstance(v, bool):
            env_out[k] = "TRUE" if v else "FALSE"
        elif isinstance(v, (dict, list)):
            raise SyntaxErr("env value for '%s' must be a scalar" % k)
        else:
            env_out[k] = str(v)
    cache = cfg.get("cache", {})
    if not isinstance(cache, dict):
        raise CacheError("[cache] must be a table")
    cache_cfg = {"enabled": True, "location": None, "force_refresh": []}
    for k, v in cache.items():
        if k == "enabled":
            if not isinstance(v, bool):
                raise CacheError("cache.enabled must be a boolean")
        elif k == "location":
            if not isinstance(v, str) or not v.strip():
                raise CacheError("cache.location must be a non-empty string")
        elif k == "force_refresh":
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                raise CacheError("cache.force_refresh must be a list of task names")
        else:
            continue
        cache_cfg[k] = v
    return entry.strip(), clean, env_out, cache_cfg


def parse_entry(entry, env):
    node = parse_single_expr(entry)
    if node[0] == "var":
        return node[1], [], []
    if node[0] != "call":
        raise SyntaxErr("invalid entry invocation %r" % entry)
    ctx = Context("", "", {}, env, "entry")
    interp = Interp(ctx)
    try:
        args = [interp.eval(a) for a in node[2]]
        kwargs = [(k, interp.eval(v)) for k, v in node[3]]
    except PipeError:
        raise
    return node[1], args, kwargs


def main(argv=None):
    ap = argparse.ArgumentParser(prog="launch.py")
    ap.add_argument("pipeline")
    ap.add_argument("--workspace", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--config", default=None)
    ns = ap.parse_args(argv)
    try:
        try:
            with open(ns.pipeline, "r", encoding="utf-8") as f:
                text = f.read()
        except OSError as e:
            raise SyntaxErr("cannot read pipeline: %s" % e)
        tasks = parse_pipeline(text)
        entry, clean, cfg_env = "main", False, {}
        cache_cfg = {"enabled": True, "location": None, "force_refresh": []}
        if ns.config:
            entry, clean, cfg_env, cache_cfg = load_config(ns.config)
        env = dict(os.environ)
        env.update(cfg_env)
        name, args, kwargs = parse_entry(entry, env)
        validate(tasks, env)
        prepare_cache(tasks, cache_cfg)
        if name not in tasks:
            raise InvalidPipe("entry task '%s' is not defined" % name)

        workspace = os.path.abspath(ns.workspace)
        output = os.path.abspath(ns.output)
        os.makedirs(workspace, exist_ok=True)
        if clean:
            clean_dir(workspace, [output])
        os.makedirs(output, exist_ok=True)
        runner = Runner(tasks, workspace, output, env, cache_cfg)
        ok = runner.run_entry(name, args, kwargs)
    except PipeError as e:
        sys.stdout.flush()
        msg = " ".join(str(e.msg).split())
        sys.stderr.write("%s:%s\n" % (e.kind, msg))
        sys.stderr.flush()
        return e.code
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
