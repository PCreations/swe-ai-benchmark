"""Entry point: python launch.py <pipeline> --workspace <dir> --output <dir> [--config <toml>]"""
import argparse
import os
import sys
import tomllib

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pipe_lang import InvalidPipe, Parser, PipeSyntaxError  # noqa: E402
from pipe_engine import Context, Engine, EvalError, _plain, eval_expr, parse_entry  # noqa: E402


def fail(kind, msg, code):
    sys.stdout.flush()
    sys.stderr.write(f"{kind}:{msg}\n")
    sys.stderr.flush()
    sys.exit(code)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="launch.py")
    ap.add_argument("pipeline")
    ap.add_argument("--workspace", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--config", default=None)
    args = ap.parse_args(argv)

    try:
        try:
            with open(args.pipeline, "r", encoding="utf-8") as f:
                src = f.read()
        except OSError as e:
            raise PipeSyntaxError(f"cannot read pipeline file: {e}")
        tasks = Parser(src).parse_file()

        cfg = {}
        if args.config is not None:
            try:
                with open(args.config, "rb") as f:
                    cfg = tomllib.load(f)
            except tomllib.TOMLDecodeError as e:
                raise PipeSyntaxError(f"invalid TOML config: {e}")
            except OSError as e:
                raise PipeSyntaxError(f"cannot read config file: {e}")

        entry = cfg.get("entry", "main")
        if not isinstance(entry, str):
            raise PipeSyntaxError("config 'entry' must be a string")
        entry_name, entry_args, entry_kwargs = parse_entry(entry)

        env_tbl = cfg.get("env", {})
        if not isinstance(env_tbl, dict):
            raise PipeSyntaxError("config 'env' must be a table")
        env = {}
        for k, v in env_tbl.items():
            if isinstance(v, bool):
                env[k] = "TRUE" if v else "FALSE"
            elif isinstance(v, (dict, list)):
                raise InvalidPipe(f"env variable '{k}' must be a scalar")
            else:
                env[k] = str(v)
        clean_cwd = cfg.get("clean_cwd", False)
        if not isinstance(clean_cwd, bool):
            raise InvalidPipe("config 'clean_cwd' must be a bool")

        workspace = os.path.abspath(args.workspace)
        os.makedirs(workspace, exist_ok=True)
        out_dir = os.path.abspath(args.output)

        engine = Engine(tasks, workspace, out_dir, env, clean_cwd)
        engine.validate()

        ctx = Context(engine, {}, engine.workspace, None)
        try:
            pos = [_plain(eval_expr(a, ctx)) for a in entry_args]
            kw = {k: _plain(eval_expr(v, ctx)) for k, v in entry_kwargs.items()}
        except EvalError as e:
            raise InvalidPipe(f"entry arguments: {e}")
        ok = engine.start(entry_name, pos, kw)
    except PipeSyntaxError as e:
        fail("SYNTAX_ERROR", str(e), 2)
    except InvalidPipe as e:
        fail("INVALID_PIPE", str(e), 3)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
