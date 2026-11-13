import argparse
import os
import re
import shutil
import sys

from .cache import normalize_task_cache, merge_cache_override
from .errors import PipeSyntaxError, InvalidPipe, CacheError
from .expr import tokenize, Parser, coerce
from .pipefile import parse_pipe, MISSING
from .runtime import Runner, BUILTINS, FAIL_FUNCS

try:
    import tomllib
except ImportError:  # Python < 3.11
    import tomli as tomllib


class ArgParser(argparse.ArgumentParser):
    def error(self, message):
        sys.stderr.write("SYNTAX_ERROR:%s\n" % message)
        sys.exit(2)


def load_config(path):
    if not path:
        return {}
    try:
        with open(path, "rb") as f:
            cfg = tomllib.load(f)
    except OSError as e:
        raise InvalidPipe("cannot read config %r: %s" % (path, e))
    except tomllib.TOMLDecodeError as e:
        raise PipeSyntaxError("invalid TOML config: %s" % e)
    except UnicodeDecodeError as e:
        raise PipeSyntaxError("invalid TOML config: %s" % e)
    return cfg


def env_str(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


# ---------------------------------------------------------------------------
# Constant evaluation (defaults and entry arguments)
# ---------------------------------------------------------------------------

class NotConst(Exception):
    pass


def const_eval(e, env):
    """Returns (value, from_env)."""
    k = e[0]
    if k == "lit":
        return e[1], False
    if k == "env":
        return env.get(e[1], ""), True
    if k == "ref":
        if e[1].startswith("params.") or e[1] in ("workspace", "output"):
            raise NotConst()
        return env.get(e[1], ""), True
    if k == "list":
        return [const_eval(x, env)[0] for x in e[1]], False
    if k == "un" and e[1] in ("-", "+"):
        v, fe = const_eval(e[2], env)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return (-v if e[1] == "-" else v), False
    raise NotConst()


# ---------------------------------------------------------------------------
# Static validation
# ---------------------------------------------------------------------------

def walk(node, fn):  # noqa
    """Generic AST walk over tuples/lists, calling fn on every tuple node."""
    if isinstance(node, tuple):
        if node and isinstance(node[0], str) and len(node) > 1 and (
                node[0] not in ("ref", "call") or isinstance(node[1], str)):
            fn(node)
        for x in node[1:] if node and isinstance(node[0], str) else node:
            walk(x, fn)
    elif isinstance(node, list):
        for x in node:
            walk(x, fn)


_PARAM_REF = re.compile(r"\$\{\s*params\.([^}\s]*)\s*\}")


def check_call_args(tasks, callee, args, kwargs, env, where):
    t = tasks[callee]
    if len(args) > len(t.params):
        raise InvalidPipe("%s: task %r takes %d arguments, %d given" % (where, callee, len(t.params), len(args)))
    given = {}
    for p, a in zip(t.params, args):
        given[p.name] = a
    for n, a in kwargs:
        p = t.param(n)
        if p is None:
            raise InvalidPipe("%s: task %r has no parameter %r" % (where, callee, n))
        if n in given:
            raise InvalidPipe("%s: parameter %r of task %r given twice" % (where, n, callee))
        given[n] = a
    for p in t.params:
        if p.name not in given:
            if p.default is MISSING:
                raise InvalidPipe("%s: missing argument %r for task %r" % (where, p.name, callee))
            continue
        try:
            v, _ = const_eval(given[p.name], env)
        except NotConst:
            continue
        if given[p.name][0] in ("env", "ref"):
            continue
        coerce(v, p.type, what="%s.%s" % (callee, p.name))


def const_cache_value(e, env):
    if e[0] == "dict":
        return {k: const_cache_value(v, env) for k, v in e[1]}
    if e[0] in ("env", "ref"):
        raise NotConst()
    return const_eval(e, env)[0]


def check_cached_decls(tasks, decls, env, glocation):
    """Statically validate CachedTask(...) overrides whose values are constant."""
    for owner, (_, tname, var, kwargs) in decls:
        try:
            vals = [(k, const_cache_value(v, env)) for k, v in kwargs]
        except NotConst:
            continue
        task = tasks[tname]
        where = "task %r: cached task %r (%s)" % (owner, var, tname)
        raw = merge_cache_override(task.cache_raw, vals, where)
        normalize_task_cache(task, glocation, raw=raw, where=where)


def validate(tasks, env):
    graph = {}
    decls = []
    for name, t in tasks.items():
        # defaults
        for p in t.params:
            if p.default_expr is not None:
                try:
                    v, from_env = const_eval(p.default_expr, env)
                except NotConst:
                    raise InvalidPipe("default of %s.%s must be a constant" % (name, p.name))
                p.default = coerce(v, p.type, from_env=from_env, what="default of %s.%s" % (name, p.name))
        pnames = {p.name for p in t.params}

        def check_ref(n, where):
            if n.startswith("params."):
                pn = n[7:].strip()
                if pn not in pnames:
                    raise InvalidPipe("task %r: unknown parameter %r in %s" % (name, pn, where))

        for txt, where in [(t.run, "run"), (t.output, "output")] + [
                (x, "inputs") for x in (t.inputs or [])]:
            if txt:
                for m in _PARAM_REF.finditer(txt):
                    check_ref("params." + m.group(1), where)

        callees = set()
        aliases = {}

        def collect(node):
            if node[0] == "cached_decl":
                if node[1] not in tasks:
                    raise InvalidPipe("task %r: CachedTask of undefined task %r" % (name, node[1]))
                if node[2] in aliases and aliases[node[2]] != node[1]:
                    raise InvalidPipe("task %r: cached task %r redefined for a different task" % (name, node[2]))
                aliases[node[2]] = node[1]
                decls.append((name, node))

        if t.requires:
            walk(t.requires, collect)

        def visit_req(node):
            if node[0] == "ref":
                check_ref(node[1], "requires")
            elif node[0] == "call":
                cn = node[1]
                if cn in aliases:
                    callees.add(aliases[cn])
                    check_call_args(tasks, aliases[cn], node[2], node[3], env, "task %r" % name)
                elif cn in tasks:
                    callees.add(cn)
                    check_call_args(tasks, cn, node[2], node[3], env, "task %r" % name)
                elif cn not in BUILTINS:
                    raise InvalidPipe("task %r: undefined task or function %r" % (name, cn))
                elif cn in FAIL_FUNCS:
                    a = node[2]
                    if len(a) != 1 or node[3] or a[0][0] != "call" or (
                            a[0][1] not in tasks and a[0][1] not in aliases):
                        raise InvalidPipe("task %r: %s() expects a single task call" % (name, cn))

        def visit_succ(node):
            if node[0] == "ref":
                check_ref(node[1], "success")
            elif node[0] == "call":
                cn = node[1]
                if cn in tasks:
                    raise InvalidPipe("task %r: task calls are not allowed in success" % name)
                if cn not in BUILTINS or cn in FAIL_FUNCS:
                    raise InvalidPipe("task %r: undefined function %r in success" % (name, cn))

        if t.requires:
            walk(t.requires, visit_req)
        for _, _, ast in t.success:
            walk(ast, visit_succ)
        graph[name] = callees

    # cycle detection
    WHITE, GREY, BLACK = 0, 1, 2
    color = {n: WHITE for n in tasks}

    def dfs(n, path):
        color[n] = GREY
        for m in sorted(graph[n]):
            if color[m] == GREY:
                cyc = path[path.index(m):] + [m] if m in path else [n, m]
                raise InvalidPipe("circular dependency: %s" % " -> ".join(cyc))
            if color[m] == WHITE:
                dfs(m, path + [m])
        color[n] = BLACK

    for n in tasks:
        if color[n] == WHITE:
            dfs(n, [n])
    return decls


def parse_entry(entry, tasks, env):
    if not isinstance(entry, str):
        raise InvalidPipe("entry must be a string")
    p = Parser(tokenize(entry))
    e = p.parse_expr()
    if not p.at_end():
        p.fail("unexpected trailing input in entry")
    if e[0] == "var":
        name, args, kwargs = e[1], [], []
    elif e[0] == "call":
        name, args, kwargs = e[1], e[2], e[3]
    else:
        raise PipeSyntaxError("invalid entry %r" % entry)
    if name not in tasks:
        raise InvalidPipe("entry task %r is not defined" % name)
    try:
        vals = [const_eval(a, env) for a in args]
        kvals = [(n, const_eval(a, env)) for n, a in kwargs]
    except NotConst:
        raise InvalidPipe("entry arguments must be constants")
    t = tasks[name]

    def conv(v, typ):
        val, fe = v
        return coerce(val, typ, from_env=fe) if fe else val

    pos = []
    for i, v in enumerate(vals):
        typ = t.params[i].type if i < len(t.params) else None
        pos.append(conv(v, typ) if typ else v[0])
    kw = []
    for n, v in kvals:
        prm = t.param(n)
        kw.append((n, conv(v, prm.type) if prm else v[0]))
    return name, pos, kw


def wipe(directory, keep=()):
    keep = {os.path.realpath(k) for k in keep}
    for entry in os.listdir(directory):
        full = os.path.join(directory, entry)
        if os.path.realpath(full) in keep:
            continue
        if any(k.startswith(os.path.realpath(full) + os.sep) for k in keep):
            continue
        if os.path.isdir(full) and not os.path.islink(full):
            shutil.rmtree(full, ignore_errors=True)
        else:
            try:
                os.remove(full)
            except OSError:
                pass


def run(argv):
    ap = ArgParser(prog="launch.py")
    ap.add_argument("pipeline")
    ap.add_argument("--workspace", default=".")
    ap.add_argument("--output", default=None)
    ap.add_argument("--config", default=None)
    a = ap.parse_args(argv)

    try:
        with open(a.pipeline, "r", encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise InvalidPipe("cannot read pipeline %r: %s" % (a.pipeline, e))

    tasks = parse_pipe(text)
    cfg = load_config(a.config)

    env = dict(os.environ)
    cenv = cfg.get("env", {})
    if not isinstance(cenv, dict):
        raise InvalidPipe("[env] must be a table")
    for k, v in cenv.items():
        if isinstance(v, (dict, list)):
            raise InvalidPipe("env variable %r must be a scalar" % k)
        env[k] = env_str(v)

    clean = cfg.get("clean_cwd", False)
    if not isinstance(clean, bool):
        raise InvalidPipe("clean_cwd must be a bool")

    gcache = cfg.get("cache", {})
    if not isinstance(gcache, dict):
        raise CacheError("[cache] must be a table")
    for k in gcache:
        if k not in ("enabled", "location", "force_refresh"):
            raise CacheError("unknown [cache] setting %r" % k)
    cache_enabled = gcache.get("enabled", True)
    if not isinstance(cache_enabled, bool):
        raise CacheError("cache.enabled must be a bool")
    glocation = gcache.get("location")
    if glocation is not None and (not isinstance(glocation, str) or not glocation):
        raise CacheError("cache.location must be a non-empty string")
    force_refresh = gcache.get("force_refresh", [])
    if isinstance(force_refresh, str):
        force_refresh = [force_refresh]
    if not isinstance(force_refresh, list) or not all(isinstance(x, str) for x in force_refresh):
        raise CacheError("cache.force_refresh must be a list of task names")

    decls = validate(tasks, env)
    for t in tasks.values():
        t.cache = normalize_task_cache(t, glocation)
    check_cached_decls(tasks, decls, env, glocation)
    entry = cfg.get("entry", "main")
    name, pos, kw = parse_entry(entry, tasks, env)

    workspace = os.path.realpath(os.path.abspath(a.workspace))
    os.makedirs(workspace, exist_ok=True)
    out_dir = os.path.abspath(a.output if a.output else workspace)
    if clean:
        wipe(workspace, keep=[out_dir])
    os.makedirs(out_dir, exist_ok=True)
    jobs_file = os.path.join(out_dir, "jobs.jsonl")
    open(jobs_file, "w").close()

    runner = Runner(tasks, workspace, out_dir, env, jobs_file,
                    cache_enabled=cache_enabled, force_refresh=force_refresh,
                    global_location=glocation)
    ok = runner.run_task(name, pos, kw, None, workspace)
    return 0 if ok else 1


def main(argv):
    try:
        return run(argv)
    except PipeSyntaxError as e:
        sys.stdout.flush()
        sys.stderr.write("SYNTAX_ERROR:%s\n" % e)
        return 2
    except InvalidPipe as e:
        sys.stdout.flush()
        sys.stderr.write("INVALID_PIPE:%s\n" % e)
        return 3
    except CacheError as e:
        sys.stdout.flush()
        sys.stderr.write("CACHE_ERROR:%s\n" % e)
        return 5
    except RecursionError:
        sys.stderr.write("INVALID_PIPE:expression nesting too deep\n")
        return 3
