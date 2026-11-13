"""Static validation of a parsed pipeline."""
import os

from .errors import InvalidPipe
from .interp import (Ctx, eval_expr, check_type, cast_str, BUILTINS,
                     REQUIRES_BUILTINS, REF_RE)
from .lang import find_calls, walk
from .pipefile import MISSING
from .runner import within

LITERAL_KINDS = ("num", "str", "bool", "list", "env", "unary")


def is_literal(node):
    k = node[0]
    if k in ("num", "bool", "env"):
        return True
    if k == "str":
        return "${" not in node[1]
    if k == "unary":
        return node[1] == "-" and is_literal(node[2])
    if k == "list":
        return all(is_literal(e) for e in node[1])
    return False


def eval_static(node, env, typ=None):
    """Evaluate a literal node; env vars are cast to typ when given."""
    if node[0] == "env":
        name = node[1]
        if name not in env:
            raise InvalidPipe(f"environment variable {name!r} is not set")
        if typ is None:
            return env[name]
        if typ[0] == "list":
            raise InvalidPipe(f"environment variable {name!r} cannot be used as a list")
        return cast_str(env[name], typ)
    ctx = Ctx("static", {}, "", None, env)
    return eval_expr(node, ctx)


def resolve_defaults(tasks, env):
    for t in tasks.values():
        for p in t.params:
            if p.default_node is MISSING:
                continue
            node = p.default_node
            if not is_literal(node):
                raise InvalidPipe(
                    f"default of parameter {p.name!r} in task {t.name!r} is not a literal")
            try:
                v = eval_static(node, env, p.type)
                p.default = check_type(v, p.type)
            except InvalidPipe as e:
                raise InvalidPipe(f"task {t.name!r} parameter {p.name!r} default: {e}")


def check_call(caller, name, args, kwargs, tasks, env):
    if name not in tasks:
        where = f" (called from {caller!r})" if caller else ""
        raise InvalidPipe(f"undefined task {name!r}{where}")
    t = tasks[name]
    names = t.param_names()
    if len(args) > len(names):
        raise InvalidPipe(
            f"task {name!r} takes {len(names)} arguments but {len(args)} were given")
    pairs = list(zip(names, args))
    given = set(names[:len(args)])
    for k, node in kwargs:
        if k not in names:
            raise InvalidPipe(f"task {name!r} has no parameter {k!r}")
        if k in given:
            raise InvalidPipe(f"parameter {k!r} of task {name!r} given twice")
        given.add(k)
        pairs.append((k, node))
    for p in t.params:
        if p.name not in given and p.default is MISSING:
            raise InvalidPipe(f"task {name!r} missing required argument {p.name!r}")
    ptypes = {p.name: p.type for p in t.params}
    for pname, node in pairs:
        if is_literal(node) and node[0] != "env":
            v = eval_static(node, env)
            try:
                check_type(v, ptypes[pname])
            except InvalidPipe as e:
                raise InvalidPipe(f"call to {name!r} parameter {pname!r}: {e}")


def check_refs(text, task, field):
    names = set(task.param_names())
    for m in REF_RE.finditer(text):
        ref = m.group(1)
        if ref.startswith("params.") and ref[len("params."):] not in names:
            raise InvalidPipe(
                f"task {task.name!r} {field} references unknown parameter {ref!r}")


def validate(tasks, env, workspace):
    resolve_defaults(tasks, env)
    graph = {}
    for t in tasks.values():
        edges = []
        if t.requires is not None:
            t.variant_decls = {}
            for n in walk(t.requires):
                if n[0] == "variant" and len(n) == 4:
                    _, base, vname, overrides = n
                    if base not in tasks:
                        raise InvalidPipe(
                            f"undefined task {base!r} in CachedTask declaration "
                            f"{vname!r} (in {t.name!r})")
                    t.variant_decls[vname] = (base, overrides)
            for call in find_calls(t.requires):
                _, name, args, kwargs = call
                if name in BUILTINS or name in REQUIRES_BUILTINS:
                    continue
                if name in t.variant_decls:
                    name = t.variant_decls[name][0]
                check_call(t.name, name, args, kwargs, tasks, env)
                edges.append(name)
        graph[t.name] = edges
        for sname, kind, node in t.success:
            for call in find_calls(node):
                if call[1] not in BUILTINS:
                    raise InvalidPipe(
                        f"function {call[1]!r} not allowed in success {sname!r} of {t.name!r}")
        if t.run is not None:
            check_refs(t.run, t, "run")
        if t.output is not None:
            check_refs(t.output, t, "output")
            if "${params." not in t.output:
                rel = t.output.replace("${workspace}", workspace)
                rel = REF_RE.sub(lambda m: m.group(0), rel)
                if not within(os.path.join(workspace, rel), workspace):
                    raise InvalidPipe(
                        f"output {t.output!r} of task {t.name!r} escapes the workspace")

    # cycle detection
    WHITE, GREY, BLACK = 0, 1, 2
    color = {n: WHITE for n in graph}

    def dfs(n, path):
        color[n] = GREY
        for m in graph[n]:
            if m == n:
                raise InvalidPipe(f"recursive call: task {n!r} requires itself")
            if color[m] == GREY:
                cyc = path[path.index(m):] + [m]
                raise InvalidPipe("circular dependency: " + " -> ".join(cyc))
            if color[m] == WHITE:
                dfs(m, path + [m])
        color[n] = BLACK

    for n in graph:
        if color[n] == WHITE:
            dfs(n, [n])
