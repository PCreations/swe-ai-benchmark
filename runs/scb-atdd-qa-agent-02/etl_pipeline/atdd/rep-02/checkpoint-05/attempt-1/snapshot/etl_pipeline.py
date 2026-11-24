#!/usr/bin/env python3
"""ETL pipeline: validates/normalizes a pipeline read from STDIN, optionally executing it (--execute)."""
import json
import re
import sys

import etl_expr

SCHEMA = "SCHEMA_VALIDATION_FAILED"
UNKNOWN_OP = "UNKNOWN_OP"
BAD_EXPR = "BAD_EXPR"
MISSING_COLUMN = "MISSING_COLUMN"
EXECUTION_FAILED = "EXECUTION_FAILED"
MALFORMED = "MALFORMED_STEP"
UNKNOWN_DEF = "UNKNOWN_DEF"
RECURSION_FORBIDDEN = "RECURSION_FORBIDDEN"
UNKNOWN_NAMESPACE = "UNKNOWN_NAMESPACE"
UNKNOWN_LIB_REF = "UNKNOWN_LIB_REF"
OTHERWISE = "otherwise"


class ETLError(Exception):
    def __init__(self, code, message, path):
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path


# ---------------------------------------------------------------- expressions

def validate_expr(text, path):
    try:
        return etl_expr.parse(text)
    except etl_expr.ExprError as e:
        msg = str(e)
        if not msg.startswith("unsupported operator"):
            msg = f"invalid expression {text!r}: {msg}"
        raise ETLError(BAD_EXPR, msg, path)


# ---------------------------------------------------------------- validation

def _type_name(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    return "object"


def _require(step, key, path):
    if key not in step:
        raise ETLError(SCHEMA, f"missing required field '{key}'", f"{path}.{key}")
    return step[key]


def _trimmed_string(step, key, path):
    value = _require(step, key, path)
    fpath = f"{path}.{key}"
    if not isinstance(value, str):
        raise ETLError(SCHEMA, f"field '{key}' must be a string, got {_type_name(value)}", fpath)
    value = value.strip()
    if not value:
        raise ETLError(SCHEMA, f"field '{key}' must not be empty", fpath)
    return value


def _norm_select(step, path, ctx):
    cols = _require(step, "columns", path)
    cpath = f"{path}.columns"
    if not isinstance(cols, list):
        raise ETLError(SCHEMA, f"field 'columns' must be an array, got {_type_name(cols)}", cpath)
    for j, c in enumerate(cols):
        if not isinstance(c, str):
            raise ETLError(SCHEMA, f"column must be a string, got {_type_name(c)}", f"{cpath}[{j}]")
        if not c.strip():
            raise ETLError(SCHEMA, "column name must not be empty", f"{cpath}[{j}]")
    return {"columns": list(cols)}


def _norm_filter(step, path, ctx):
    where = _trimmed_string(step, "where", path)
    validate_expr(where, f"{path}.where")
    return {"where": where}


def _norm_map(step, path, ctx):
    as_ = _trimmed_string(step, "as", path)
    expr = _trimmed_string(step, "expr", path)
    validate_expr(expr, f"{path}.expr")
    return {"as": as_, "expr": expr}


def _norm_rename(step, path, ctx):
    if "mapping" in step:
        mapping = step["mapping"]
        mpath = f"{path}.mapping"
        if not isinstance(mapping, dict):
            raise ETLError(SCHEMA, f"field 'mapping' must be an object, got {_type_name(mapping)}", mpath)
        for k, v in mapping.items():
            if not k.strip():
                raise ETLError(SCHEMA, "mapping key must not be empty", mpath)
            if not isinstance(v, str):
                raise ETLError(SCHEMA, f"mapping value for '{k}' must be a string, got {_type_name(v)}",
                               f"{mpath}.{k}")
            if not v.strip():
                raise ETLError(SCHEMA, f"mapping value for '{k}' must not be empty", f"{mpath}.{k}")
        return {"mapping": dict(mapping)}
    if "from" not in step and "to" not in step:
        raise ETLError(SCHEMA, "rename requires 'mapping' or 'from'/'to'", f"{path}.mapping")
    src = _trimmed_string(step, "from", path)
    dst = _trimmed_string(step, "to", path)
    return {"mapping": {src: dst}}


def _norm_limit(step, path, ctx):
    n = _require(step, "n", path)
    npath = f"{path}.n"
    if isinstance(n, bool) or not isinstance(n, int):
        raise ETLError(SCHEMA, f"field 'n' must be an integer, got {_type_name(n)}", npath)
    if n < 0:
        raise ETLError(SCHEMA, "field 'n' must be >= 0", npath)
    return {"n": n}


def _norm_branch(step, path, ctx):
    branches = _require(step, "branches", path)
    bpath = f"{path}.branches"
    if not isinstance(branches, list):
        raise ETLError(SCHEMA, f"field 'branches' must be an array, got {_type_name(branches)}", bpath)
    if not branches:
        raise ETLError(MALFORMED, "field 'branches' must not be empty", bpath)
    out_branches = []
    seen_otherwise = False
    for j, b in enumerate(branches):
        jpath = f"{bpath}[{j}]"
        if not isinstance(b, dict):
            raise ETLError(SCHEMA, f"branch must be an object, got {_type_name(b)}", jpath)
        nb = {}
        if "id" in b:
            if not isinstance(b["id"], str):
                raise ETLError(SCHEMA, f"field 'id' must be a string, got {_type_name(b['id'])}",
                               f"{jpath}.id")
            nb["id"] = b["id"]
        when = _trimmed_string(b, "when", jpath)
        if seen_otherwise:
            raise ETLError(MALFORMED, "'otherwise' branch must be the last branch", bpath)
        if when == OTHERWISE:
            seen_otherwise = True
        else:
            validate_expr(when, f"{jpath}.when")
        nb["when"] = when
        sub = _require(b, "steps", jpath)
        spath = f"{jpath}.steps"
        if not isinstance(sub, list):
            raise ETLError(SCHEMA, f"field 'steps' must be an array, got {_type_name(sub)}", spath)
        nb["steps"] = [normalize_step(s, f"{spath}[{k}]", ctx) for k, s in enumerate(sub)]
        out_branches.append(nb)

    strategy = "concat"
    if "merge" in step:
        merge = step["merge"]
        mpath = f"{path}.merge"
        if not isinstance(merge, dict):
            raise ETLError(SCHEMA, f"field 'merge' must be an object, got {_type_name(merge)}", mpath)
        if "strategy" in merge:
            strategy = merge["strategy"]
            if not isinstance(strategy, str):
                raise ETLError(SCHEMA, f"field 'strategy' must be a string, got {_type_name(strategy)}",
                               f"{mpath}.strategy")
            if strategy != "concat":
                raise ETLError(SCHEMA, f"unsupported merge strategy '{strategy}', must be 'concat'",
                               f"{mpath}.strategy")
    return {"branches": out_branches, "merge": {"strategy": strategy}}


_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _check_param_value(value, path):
    if isinstance(value, dict):
        raise ETLError(SCHEMA, "parameter values must not be objects", path)
    if isinstance(value, list):
        for j, item in enumerate(value):
            _check_param_value(item, f"{path}[{j}]")


def _norm_call(step, path, ctx):
    name = _require(step, "name", path)
    npath = f"{path}.name"
    if not isinstance(name, str):
        raise ETLError(SCHEMA, f"field 'name' must be a string, got {_type_name(name)}", npath)
    if not _NAME_RE.fullmatch(name):
        raise ETLError(SCHEMA, f"invalid definition name {name!r}", npath)
    params = _check_params(step.get("params", {}), f"{path}.params")
    ctx.resolve(name, npath)
    return {"name": name, "params": params}


class Context:
    """Holds sub-pipeline definitions and validates them on first use (with recursion detection)."""

    def __init__(self, defs):
        self.raw = defs
        self.normalized = {}
        self.stack = []

    def resolve(self, name, path):
        if name not in self.raw:
            raise ETLError(UNKNOWN_DEF, f"unknown definition '{name}'", path)
        if name in self.stack:
            raise ETLError(RECURSION_FORBIDDEN, f"recursive call to '{name}'", path)
        if name in self.normalized:
            return
        base = f"defs[{name}]"
        d = self.raw[name]
        if not isinstance(d, dict):
            raise ETLError(SCHEMA, f"definition must be an object, got {_type_name(d)}", base)
        steps = _require(d, "steps", base)
        if not isinstance(steps, list):
            raise ETLError(SCHEMA, f"field 'steps' must be an array, got {_type_name(steps)}", f"{base}.steps")
        self.stack.append(name)
        try:
            norm = [normalize_step(s, f"{base}.steps[{k}]", self) for k, s in enumerate(steps)]
        finally:
            self.stack.pop()
        self.normalized[name] = (norm, steps)

    def steps(self, name):
        return self.normalized[name]


_OPS = {
    "call": _norm_call,
    "branch": _norm_branch,
    "select": _norm_select,
    "filter": _norm_filter,
    "map": _norm_map,
    "rename": _norm_rename,
    "limit": _norm_limit,
}


def normalize_step(step, path, ctx):
    if not isinstance(step, dict):
        raise ETLError(SCHEMA, f"step must be an object, got {_type_name(step)}", path)
    op = _trimmed_string(step, "op", path).lower()
    handler = _OPS.get(op)
    if handler is None:
        raise ETLError(UNKNOWN_OP, f"unsupported op '{op}'", f"{path}.op")
    fields = handler(step, path, ctx)
    out = {"op": op}
    for key in sorted(fields):
        out[key] = fields[key]
    return out


def _apply_columns(step, raw_step, available, path, ctx):
    """Check column references of a normalized step and return the columns available after it."""
    op = step["op"]
    if op == "branch":
        result = set()
        for j, b in enumerate(step["branches"]):
            raw_sub = raw_step["branches"][j]["steps"]
            result |= _columns_through(b["steps"], raw_sub, set(available),
                                       f"{path}.branches[{j}].steps", ctx)
        return result
    if op == "call":
        norm, raw = ctx.steps(step["name"])
        return _columns_through(norm, raw, set(available), f"defs[{step['name']}].steps", ctx)
    if op == "map":
        return available | {step["as"]}
    if op == "select":
        return set(step["columns"])
    if op == "rename":
        mapping = step["mapping"]
        uses_mapping = "mapping" in raw_step
        for src in mapping:
            if src not in available:
                epath = f"{path}.mapping.{src}" if uses_mapping else f"{path}.from"
                raise ETLError(MISSING_COLUMN, f"cannot rename missing column '{src}'", epath)
        return (available - set(mapping)) | set(mapping.values())
    return available


def _columns_through(steps, raw_steps, available, base, ctx):
    for k, (step, raw) in enumerate(zip(steps, raw_steps)):
        available = _apply_columns(step, raw, available, f"{base}[{k}]", ctx)
    return available


def _check_params(params, ppath):
    if not isinstance(params, dict):
        raise ETLError(SCHEMA, f"field 'params' must be an object, got {_type_name(params)}", ppath)
    for k, v in params.items():
        _check_param_value(v, f"{ppath}.{k}")
    return dict(params)


def _steps_list(container, path):
    steps = _require(container, "steps", path)
    if not isinstance(steps, list):
        raise ETLError(SCHEMA, f"field 'steps' must be an array, got {_type_name(steps)}", f"{path}.steps")
    return steps


def _resolve_ref(library, item, ipath):
    """Return (raw_steps, base_path) for a compose reference item."""
    r = item["ref"]
    rpath = f"{ipath}.ref"
    if not isinstance(r, str):
        raise ETLError(SCHEMA, f"field 'ref' must be a string, got {_type_name(r)}", rpath)
    parts = r.split(":")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise ETLError(SCHEMA, f"invalid reference {r!r}, expected 'ns:name'", rpath)
    ns, name = parts
    if ns not in library:
        raise ETLError(UNKNOWN_NAMESPACE, f"unknown namespace '{ns}'", rpath)
    entry = library[ns]
    npath = f"library.{ns}"
    if not isinstance(entry, dict):
        raise ETLError(SCHEMA, f"namespace must be an object, got {_type_name(entry)}", npath)
    defs = entry.get("defs", {})
    if not isinstance(defs, dict):
        raise ETLError(SCHEMA, f"field 'defs' must be an object, got {_type_name(defs)}", f"{npath}.defs")
    if name not in defs:
        raise ETLError(UNKNOWN_LIB_REF, f"unknown definition '{name}' in namespace '{ns}'", rpath)
    d = defs[name]
    dpath = f"{npath}.defs.{name}"
    if not isinstance(d, dict):
        raise ETLError(SCHEMA, f"definition must be an object, got {_type_name(d)}", dpath)
    return _steps_list(d, dpath), f"{dpath}.steps"


def _compose_segments(request):
    """Expand `compose` into segments: (raw_steps, base_path, params)."""
    compose = request["compose"]
    if not isinstance(compose, list):
        raise ETLError(SCHEMA, f"'compose' must be an array, got {_type_name(compose)}", "compose")
    library = request.get("library", {})
    if not isinstance(library, dict):
        raise ETLError(SCHEMA, f"'library' must be an object, got {_type_name(library)}", "library")
    segments = []
    for i, item in enumerate(compose):
        ipath = f"compose[{i}]"
        if not isinstance(item, dict):
            raise ETLError(SCHEMA, f"compose item must be an object, got {_type_name(item)}", ipath)
        if "ref" in item:
            if "steps" in item:
                raise ETLError(SCHEMA, "compose item must have either 'ref' or 'steps', not both", ipath)
            raw, base = _resolve_ref(library, item, ipath)
            params = _check_params(item.get("params", {}), f"{ipath}.params")
            segments.append((raw, base, params))
        elif "steps" in item:
            segments.append((_steps_list(item, ipath), f"{ipath}.steps", None))
        else:
            raise ETLError(SCHEMA, "compose item requires 'ref' or 'steps'", f"{ipath}.ref")
    return segments


def process(request, execute=False):
    if not isinstance(request, dict):
        raise ETLError(SCHEMA, "request must be a JSON object", "")
    if "compose" in request:
        pipeline = request.get("pipeline")
        if "pipeline" in request and (not isinstance(pipeline, dict) or "steps" in pipeline):
            raise ETLError(SCHEMA, "'compose' and 'pipeline.steps' are mutually exclusive", "compose")
        segments = _compose_segments(request)
    else:
        if "pipeline" not in request:
            raise ETLError(SCHEMA, "missing required field 'pipeline'", "pipeline")
        pipeline = request["pipeline"]
        if not isinstance(pipeline, dict):
            raise ETLError(SCHEMA, "'pipeline' must be an object", "pipeline")
        if "steps" not in pipeline:
            raise ETLError(SCHEMA, "missing required field 'steps'", "pipeline.steps")
        steps = pipeline["steps"]
        if not isinstance(steps, list):
            raise ETLError(SCHEMA, "'steps' must be an array", "pipeline.steps")
        segments = [(steps, "pipeline.steps", None)]

    if "dataset" not in request:
        raise ETLError(SCHEMA, "missing required field 'dataset'", "dataset")
    dataset = request["dataset"]
    if not isinstance(dataset, list):
        raise ETLError(SCHEMA, "'dataset' must be an array", "dataset")
    for i, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise ETLError(SCHEMA, f"dataset row must be an object, got {_type_name(row)}", f"dataset[{i}]")

    defs = request.get("defs", {})
    if not isinstance(defs, dict):
        raise ETLError(SCHEMA, "'defs' must be an object", "defs")
    ctx = Context(defs)

    if execute:
        normalized = [([normalize_step(s, f"{base}[{i}]", ctx) for i, s in enumerate(raw)], raw, base, params)
                      for raw, base, params in segments]
        rows = [dict(r) for r in dataset]
        for norm, raw, base, params in normalized:
            rows = execute_pipeline(norm, raw, rows, ctx, base, params)
        return {"status": "ok", "data": rows,
                "metrics": {"rows_in": len(dataset), "rows_out": len(rows)}}

    # Column availability is only tracked when there is data to derive it from.
    available = None
    if dataset:
        available = set()
        for row in dataset:
            available.update(row.keys())

    normalized = []
    for raw, base, _params in segments:
        for i, s in enumerate(raw):
            path = f"{base}[{i}]"
            step = normalize_step(s, path, ctx)
            if available is not None:
                available = _apply_columns(step, s, available, path, ctx)
            normalized.append(step)
    return {"status": "ok", "normalized": {"steps": normalized}}


# ---------------------------------------------------------------- execution

def _missing(col, path):
    return ETLError(MISSING_COLUMN, f"column '{col}' not found in row", path)


def _eval(ast, row, path, params):
    try:
        return etl_expr.evaluate(ast, row, params)
    except etl_expr.EvalError as e:
        raise ETLError(EXECUTION_FAILED, str(e), path)
    except RecursionError:
        raise ETLError(EXECUTION_FAILED, "expression too deeply nested", path)


def _rename_row(row, mapping, raw_step, path):
    uses_mapping = "mapping" in raw_step
    for src, dst in mapping.items():
        if src not in row:
            epath = f"{path}.mapping.{src}" if uses_mapping else f"{path}.from"
            raise _missing(src, epath)
        if src == dst:
            continue
        value = row[src]
        new_row = {}
        for k, v in row.items():
            if k == src:
                new_row[dst] = value
            elif k != dst:
                new_row[k] = v
        row = new_row
    return row


def _execute_branch(step, raw, rows, path, ctx, params):
    branches = step["branches"]
    conds = []
    for j, b in enumerate(branches):
        if b["when"] == OTHERWISE:
            conds.append(None)
        else:
            conds.append(etl_expr.parse(b["when"]))
    buckets = [[] for _ in branches]
    for row in rows:
        for j, ast in enumerate(conds):
            if ast is None or etl_expr.truthy(_eval(ast, row, f"{path}.branches[{j}].when", params)):
                buckets[j].append(row)
                break
    out = []
    for j, b in enumerate(branches):
        raw_sub = raw["branches"][j]["steps"]
        out.extend(execute_pipeline(b["steps"], raw_sub, buckets[j], ctx,
                                    f"{path}.branches[{j}].steps", params))
    return out


def execute_pipeline(steps, raw_steps, rows, ctx, base="pipeline.steps", params=None):
    for i, (step, raw) in enumerate(zip(steps, raw_steps)):
        path = f"{base}[{i}]"
        op = step["op"]
        if op == "branch":
            rows = _execute_branch(step, raw, rows, path, ctx, params)
        elif op == "call":
            name = step["name"]
            norm, raw_sub = ctx.steps(name)
            rows = execute_pipeline(norm, raw_sub, rows, ctx, f"defs[{name}].steps", step["params"])
        elif op == "select":
            cols = step["columns"]
            out = []
            for row in rows:
                for j, c in enumerate(cols):
                    if c not in row:
                        raise _missing(c, f"{path}.columns[{j}]")
                out.append({c: row[c] for c in cols})
            rows = out
        elif op == "map":
            ast = etl_expr.parse(step["expr"])
            epath = f"{path}.expr"
            for row in rows:
                row[step["as"]] = _eval(ast, row, epath, params)
        elif op == "filter":
            ast = etl_expr.parse(step["where"])
            epath = f"{path}.where"
            rows = [row for row in rows if etl_expr.truthy(_eval(ast, row, epath, params))]
        elif op == "rename":
            rows = [_rename_row(row, step["mapping"], raw, path) for row in rows]
        elif op == "limit":
            rows = rows[:step["n"]]
    return rows


_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def parse_args(argv):
    execute = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--execute":
            if i + 1 < len(argv) and argv[i + 1].lower() in _TRUE | _FALSE:
                execute = argv[i + 1].lower() in _TRUE
                i += 1
            else:
                execute = True
        elif arg.startswith("--execute="):
            val = arg.split("=", 1)[1].lower()
            if val not in _TRUE | _FALSE:
                raise ETLError(SCHEMA, f"invalid value for --execute: {val!r}", "")
            execute = val in _TRUE
        i += 1
    return execute


def main():
    raw = sys.stdin.read()
    try:
        execute = parse_args(sys.argv[1:])
        try:
            request = json.loads(raw)
        except (ValueError, RecursionError) as e:
            raise ETLError(SCHEMA, f"invalid JSON input: {e}", "")
        result = process(request, execute=execute)
    except ETLError as e:
        out = {
            "status": "error",
            "error_code": e.code,
            "message": f"ETL_ERROR: {e.message}",
            "path": e.path,
        }
        sys.stdout.write(json.dumps(out) + "\n")
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
