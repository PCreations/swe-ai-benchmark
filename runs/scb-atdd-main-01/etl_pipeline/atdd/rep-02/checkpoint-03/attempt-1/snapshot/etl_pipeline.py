#!/usr/bin/env python3
"""ETL pipeline specification parser/normalizer and linear executor.

Reads a JSON request from STDIN, validates and normalizes the pipeline
(and, with ``--execute``, runs it over the dataset), and writes a JSON response to STDOUT. Exit code 0 on success, 1 on error.
"""
import json
import sys

from etl_expr import EvalError, ExprError, compile_expr, evaluate, truthy


class ETLError(Exception):
    def __init__(self, code, message, path):
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path


def schema_error(message, path):
    return ETLError("SCHEMA_VALIDATION_FAILED", message, path)


# ---------------------------------------------------------------------------
# Step normalization
# ---------------------------------------------------------------------------

def _require_trimmed_string(step, field, path):
    fpath = f"{path}.{field}"
    if field not in step:
        raise schema_error(f"missing required field '{field}'", fpath)
    value = step[field]
    if not isinstance(value, str):
        raise schema_error(f"field '{field}' must be a string", fpath)
    value = value.strip()
    if not value:
        raise schema_error(f"field '{field}' must not be empty", fpath)
    return value


def _require_expr(step, field, path):
    value = _require_trimmed_string(step, field, path)
    try:
        compile_expr(value)
    except ExprError as exc:
        detail = str(exc)
        if not detail.startswith("unsupported operator"):
            detail = f"invalid expression in '{field}': {detail}"
        raise ETLError("BAD_EXPR", detail, f"{path}.{field}")
    return value


def _norm_select(step, path):
    fpath = f"{path}.columns"
    if "columns" not in step:
        raise schema_error("missing required field 'columns'", fpath)
    cols = step["columns"]
    if not isinstance(cols, list):
        raise schema_error("field 'columns' must be an array of strings", fpath)
    for j, c in enumerate(cols):
        if not isinstance(c, str):
            raise schema_error("column names must be strings", f"{fpath}[{j}]")
        if not c.strip():
            raise schema_error("column names must not be empty", f"{fpath}[{j}]")
    return {"columns": list(cols)}


def _norm_filter(step, path):
    return {"where": _require_expr(step, "where", path)}


def _norm_map(step, path):
    as_ = _require_trimmed_string(step, "as", path)
    expr = _require_expr(step, "expr", path)
    return {"as": as_, "expr": expr}


def _norm_rename(step, path):
    if "mapping" in step:
        fpath = f"{path}.mapping"
        mapping = step["mapping"]
        if not isinstance(mapping, dict):
            raise schema_error("field 'mapping' must be an object", fpath)
        for k, v in mapping.items():
            if not isinstance(v, str):
                raise schema_error(f"mapping value for '{k}' must be a string",
                                   f"{fpath}.{k}")
            if not k.strip() or not v.strip():
                raise schema_error("mapping keys/values must not be empty",
                                   f"{fpath}.{k}")
        return {"mapping": dict(mapping)}
    if "from" not in step and "to" not in step:
        raise schema_error("rename requires 'mapping' or 'from'/'to'", path)
    src = _require_trimmed_string(step, "from", path)
    dst = _require_trimmed_string(step, "to", path)
    return {"mapping": {src: dst}}


def _norm_limit(step, path):
    fpath = f"{path}.n"
    if "n" not in step:
        raise schema_error("missing required field 'n'", fpath)
    n = step["n"]
    if isinstance(n, bool) or not isinstance(n, int):
        raise schema_error("field 'n' must be an integer", fpath)
    if n < 0:
        raise schema_error("field 'n' must be >= 0", fpath)
    return {"n": n}


def _norm_branch(step, path):
    bpath = f"{path}.branches"
    if "branches" not in step:
        raise schema_error("missing required field 'branches'", bpath)
    branches = step["branches"]
    if not isinstance(branches, list):
        raise schema_error("field 'branches' must be an array", bpath)
    if not branches:
        raise schema_error("field 'branches' must not be empty", bpath)

    # Shallow structural validation of every branch.
    whens = []
    for j, br in enumerate(branches):
        jpath = f"{bpath}[{j}]"
        if not isinstance(br, dict):
            raise schema_error("branch must be an object", jpath)
        if "id" in br and not isinstance(br["id"], str):
            raise schema_error("field 'id' must be a string", f"{jpath}.id")
        when = _require_trimmed_string(br, "when", jpath)
        if "steps" not in br:
            raise schema_error("missing required field 'steps'", f"{jpath}.steps")
        if not isinstance(br["steps"], list):
            raise schema_error("field 'steps' must be an array", f"{jpath}.steps")
        whens.append(when)

    otherwise = [j for j, w in enumerate(whens) if w == "otherwise"]
    if len(otherwise) > 1:
        raise ETLError("MALFORMED_STEP", "at most one 'otherwise' branch allowed",
                       bpath)
    if otherwise and otherwise[0] != len(whens) - 1:
        raise ETLError("MALFORMED_STEP", "'otherwise' branch must be last", bpath)

    out_branches = []
    for j, br in enumerate(branches):
        jpath = f"{bpath}[{j}]"
        nb = {}
        if "id" in br:
            nb["id"] = br["id"]
        if whens[j] == "otherwise":
            nb["when"] = "otherwise"
        else:
            nb["when"] = _require_expr(br, "when", jpath)
        nb["steps"] = [normalize_step(s, f"{jpath}.steps[{k}]")
                       for k, s in enumerate(br["steps"])]
        out_branches.append(nb)

    mpath = f"{path}.merge"
    strategy = "concat"
    if "merge" in step and step["merge"] is not None:
        merge = step["merge"]
        if not isinstance(merge, dict):
            raise schema_error("field 'merge' must be an object", mpath)
        if "strategy" in merge:
            strat = merge["strategy"]
            if not isinstance(strat, str):
                raise schema_error("field 'strategy' must be a string",
                                   f"{mpath}.strategy")
            strat = strat.strip().lower()
            if strat != "concat":
                raise ETLError("MALFORMED_STEP",
                               f"unsupported merge strategy '{strat}'",
                               f"{mpath}.strategy")
    return {"branches": out_branches, "merge": {"strategy": strategy}}


_OPS = {
    "branch": _norm_branch,
    "select": _norm_select,
    "filter": _norm_filter,
    "map": _norm_map,
    "rename": _norm_rename,
    "limit": _norm_limit,
}


def normalize_step(step, path):
    if not isinstance(step, dict):
        raise schema_error("step must be an object", path)
    if "op" not in step:
        raise schema_error("missing required field 'op'", f"{path}.op")
    op = step["op"]
    if not isinstance(op, str):
        raise schema_error("field 'op' must be a string", f"{path}.op")
    op = op.strip().lower()
    if not op:
        raise schema_error("field 'op' must not be empty", f"{path}.op")
    if op not in _OPS:
        raise ETLError("UNKNOWN_OP", f"unsupported op '{op}'", f"{path}.op")
    fields = _OPS[op](step, path)
    out = {"op": op}
    for key in sorted(fields):
        out[key] = fields[key]
    return out


def process(request, execute=False):
    if not isinstance(request, dict):
        raise schema_error("request must be a JSON object", "")
    if "pipeline" not in request:
        raise schema_error("missing required field 'pipeline'", "pipeline")
    pipeline = request["pipeline"]
    if not isinstance(pipeline, dict):
        raise schema_error("'pipeline' must be an object", "pipeline")
    if "steps" not in pipeline:
        raise schema_error("missing required field 'steps'", "pipeline.steps")
    steps = pipeline["steps"]
    if not isinstance(steps, list):
        raise schema_error("'steps' must be an array", "pipeline.steps")

    if "dataset" not in request:
        raise schema_error("missing required field 'dataset'", "dataset")
    dataset = request["dataset"]
    if not isinstance(dataset, list):
        raise schema_error("'dataset' must be an array", "dataset")
    for i, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_error("dataset rows must be objects", f"dataset[{i}]")

    normalized = [normalize_step(s, f"pipeline.steps[{i}]")
                  for i, s in enumerate(steps)]
    if not execute:
        return {"status": "ok", "normalized": {"steps": normalized}}
    rows = run_pipeline(normalized, steps, dataset)
    return {
        "status": "ok",
        "data": rows,
        "metrics": {"rows_in": len(dataset), "rows_out": len(rows)},
    }


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

def _missing_column(name, path):
    return ETLError("MISSING_COLUMN", f"column '{name}' not found in row", path)


def _eval(ast, row, path):
    try:
        return evaluate(ast, row)
    except EvalError as exc:
        raise ETLError("EXECUTION_FAILED", f"failed to evaluate expression: {exc}",
                       path)
    except (ArithmeticError, TypeError) as exc:
        raise ETLError("EXECUTION_FAILED", f"failed to evaluate expression: {exc}",
                       path)


def _exec_select(step, raw, path, rows):
    cols = step["columns"]
    out = []
    for row in rows:
        new = {}
        for j, c in enumerate(cols):
            if c not in row:
                raise _missing_column(c, f"{path}.columns[{j}]")
            new[c] = row[c]
        out.append(new)
    return out


def _exec_filter(step, raw, path, rows):
    ast = compile_expr(step["where"])
    fpath = f"{path}.where"
    return [row for row in rows if truthy(_eval(ast, row, fpath))]


def _exec_map(step, raw, path, rows):
    ast = compile_expr(step["expr"])
    fpath = f"{path}.expr"
    target = step["as"]
    out = []
    for row in rows:
        new = dict(row)
        new[target] = _eval(ast, row, fpath)
        out.append(new)
    return out


def _rename_one(row, src, dst):
    if src == dst:
        return row
    new = {}
    for k, v in row.items():
        if k == src:
            new[dst] = v
        elif k != dst:
            new[k] = v
    return new


def _exec_rename(step, raw, path, rows):
    if isinstance(raw, dict) and "mapping" in raw:
        def src_path(src):
            return f"{path}.mapping.{src}"
    else:
        def src_path(src):
            return f"{path}.from"
    items = list(step["mapping"].items())
    out = []
    for row in rows:
        for src, dst in items:
            if src not in row:
                raise _missing_column(src, src_path(src))
            row = _rename_one(row, src, dst)
        out.append(row)
    return out


def _exec_limit(step, raw, path, rows):
    return rows[:step["n"]]


def _exec_branch(step, raw, path, rows):
    raw_branches = raw.get("branches", []) if isinstance(raw, dict) else []
    compiled = []
    for br in step["branches"]:
        if br["when"] == "otherwise":
            compiled.append(None)
        else:
            compiled.append(compile_expr(br["when"]))
    buckets = [[] for _ in step["branches"]]
    for row in rows:
        for j, ast in enumerate(compiled):
            if ast is None or truthy(_eval(ast, row,
                                           f"{path}.branches[{j}].when")):
                buckets[j].append(row)
                break
    out = []
    for j, br in enumerate(step["branches"]):
        if not buckets[j]:
            continue
        raw_br = raw_branches[j] if j < len(raw_branches) else {}
        raw_steps = raw_br.get("steps", []) if isinstance(raw_br, dict) else []
        out.extend(_run_steps(br["steps"], raw_steps, buckets[j],
                              f"{path}.branches[{j}]"))
    return out


_EXEC = {
    "branch": _exec_branch,
    "select": _exec_select,
    "filter": _exec_filter,
    "map": _exec_map,
    "rename": _exec_rename,
    "limit": _exec_limit,
}


def run_pipeline(normalized, raw_steps, dataset):
    rows = [dict(r) for r in dataset]
    return _run_steps(normalized, raw_steps, rows, "pipeline")


def _run_steps(normalized, raw_steps, rows, prefix):
    for i, (step, raw) in enumerate(zip(normalized, raw_steps)):
        rows = _EXEC[step["op"]](step, raw, f"{prefix}.steps[{i}]", rows)
    return rows


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

_TRUE = {"true", "1", "yes", "on"}
_FALSE = {"false", "0", "no", "off"}


def parse_args(argv):
    """Return the value of the ``--execute`` flag (default False)."""
    execute = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--execute":
            execute = True
            if i + 1 < len(argv) and argv[i + 1].lower() in _TRUE | _FALSE:
                execute = argv[i + 1].lower() in _TRUE
                i += 1
        elif arg.startswith("--execute="):
            val = arg.split("=", 1)[1].lower()
            if val not in _TRUE | _FALSE:
                raise schema_error(f"invalid value for --execute: {val!r}", "")
            execute = val in _TRUE
        elif arg == "--no-execute":
            execute = False
        i += 1
    return execute


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    raw = sys.stdin.read()
    try:
        execute = parse_args(argv)
        try:
            request = json.loads(raw)
        except (json.JSONDecodeError, ValueError) as exc:
            raise schema_error(f"invalid JSON input: {exc}", "")
        result = process(request, execute=execute)
    except ETLError as err:
        msg = err.message
        if not msg.startswith("ETL_ERROR:"):
            msg = f"ETL_ERROR: {msg}"
        out = {
            "status": "error",
            "error_code": err.code,
            "message": msg,
            "path": err.path,
        }
        sys.stdout.write(json.dumps(out) + "\n")
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
