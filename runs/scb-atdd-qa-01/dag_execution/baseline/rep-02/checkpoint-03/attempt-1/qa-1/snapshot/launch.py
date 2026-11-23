"""Pipeline runner entry point."""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pipelang import PipeError, invalid, parse_pipeline, syntax  # noqa: E402
from runner import Interp, Pipeline, parse_entry, wipe_dir  # noqa: E402

try:
    import tomllib as _toml
except ImportError:  # pragma: no cover
    try:
        import tomli as _toml
    except ImportError:
        import minitoml as _toml


def load_config(path):
    if path is None:
        return {}
    try:
        with open(path, "rb") as f:
            raw = f.read()
    except OSError as e:
        raise syntax("cannot read config %s: %s" % (path, e))
    try:
        return _toml.loads(raw.decode("utf-8"))
    except Exception as e:
        raise syntax("invalid TOML config: %s" % e)


def env_str(v):
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (list, dict)):
        raise syntax("environment values must be scalars")
    return str(v)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="launch.py")
    ap.add_argument("pipeline")
    ap.add_argument("--workspace", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--config", default=None)
    args = ap.parse_args(argv)

    try:
        cfg = load_config(args.config)
        entry = cfg.get("entry", "main")
        if not isinstance(entry, str):
            raise syntax("entry must be a string")
        clean_cwd = cfg.get("clean_cwd", False)
        if not isinstance(clean_cwd, bool):
            raise syntax("clean_cwd must be a boolean")
        env_tbl = cfg.get("env", {})
        if not isinstance(env_tbl, dict):
            raise syntax("[env] must be a table")
        env = {str(k): env_str(v) for k, v in env_tbl.items()}

        try:
            with open(args.pipeline, "r", encoding="utf-8") as f:
                text = f.read()
        except OSError as e:
            raise syntax("cannot read pipeline %s: %s" % (args.pipeline, e))
        tasks = parse_pipeline(text)
        entry_name, entry_args, entry_kwargs = parse_entry(entry.strip())

        workspace = os.path.abspath(args.workspace)
        outdir = os.path.abspath(args.output)
        pipe = Pipeline(tasks, env, workspace, outdir, clean_cwd)
        pipe.configure_cache(cfg.get("cache"))
        pipe.protected = [os.path.abspath(args.pipeline), outdir]
        if args.config:
            pipe.protected.append(os.path.abspath(args.config))
        pipe.validate()
        pipe.protected.extend(pipe.cache_roots())
        if entry_name not in tasks:
            raise invalid("entry task %r is not defined" % entry_name)
        const = Interp(pipe, None, {}, workspace, "const")
        e_args = [const.eval(a) for a in entry_args]
        e_kwargs = [(k, const.eval(a)) for k, a in entry_kwargs]
        # validate binding before running anything
        pipe.bind(tasks[entry_name], e_args, e_kwargs)

        os.makedirs(workspace, exist_ok=True)
        os.makedirs(outdir, exist_ok=True)
        if clean_cwd:
            wipe_dir(workspace, pipe.protected)
            os.makedirs(outdir, exist_ok=True)
        with open(pipe.jobs_path, "w", encoding="utf-8"):
            pass
        ok = pipe.run_job(tasks[entry_name], e_args, e_kwargs, None, workspace)
    except PipeError as e:
        sys.stdout.flush()
        sys.stderr.write("%s:%s\n" % (e.kind, e.msg))
        sys.stderr.flush()
        return {"SYNTAX_ERROR": 2, "CACHE_ERROR": 5}.get(e.kind, 3)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
