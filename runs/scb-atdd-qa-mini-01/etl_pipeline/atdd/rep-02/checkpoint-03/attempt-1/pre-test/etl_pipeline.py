"""ETL pipeline specification parser: validates and normalizes a pipeline from STDIN."""
import json
import sys

import etl_expr

SUPPORTED_OPS = ("select", "filter", "map", "rename", "limit")


class ETLError(Exception):
    def __init__(self, code, message, path):
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path


def schema_error(message, path):
    return ETLError("SCHEMA_VALIDATION_FAILED", message, path)


# ---------------------------------------------------------------------------
# Expression validation
# ---------------------------------------------------------------------------

def validate_expr(expr, path):
    """Parse an expression, returning its AST; raises BAD_EXPR on failure."""
    try:
        return etl_expr.parse(expr)
    except etl_expr.ExprError as exc:
        raise ETLError("BAD_EXPR", str(exc), path)


# ---------------------------------------------------------------------------
# Step normalization
# ---------------------------------------------------------------------------

def _required_trimmed_string(step, field, path):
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


def normalize_step(step, path):
    if not isinstance(step, dict):
        raise schema_error("step must be an object", path)
    op_path = f"{path}.op"
    if "op" not in step:
        raise schema_error("missing required field 'op'", op_path)
    if not isinstance(step["op"], str):
        raise schema_error("field 'op' must be a string", op_path)
    op = step["op"].strip().lower()
    if not op:
        raise schema_error("field 'op' must not be empty", op_path)
    if op not in SUPPORTED_OPS:
        raise ETLError("UNKNOWN_OP", f"unsupported op '{op}'", op_path)

    fields = {}
    if op == "select":
        cpath = f"{path}.columns"
        if "columns" not in step:
            raise schema_error("missing required field 'columns'", cpath)
        cols = step["columns"]
        if not isinstance(cols, list):
            raise schema_error("field 'columns' must be an array of strings", cpath)
        for j, c in enumerate(cols):
            if not isinstance(c, str):
                raise schema_error("column names must be strings", f"{cpath}[{j}]")
            if not c.strip():
                raise schema_error("column names must not be empty", f"{cpath}[{j}]")
        fields["columns"] = list(cols)
    elif op == "filter":
        where = _required_trimmed_string(step, "where", path)
        validate_expr(where, f"{path}.where")
        fields["where"] = where
    elif op == "map":
        fields["as"] = _required_trimmed_string(step, "as", path)
        expr = _required_trimmed_string(step, "expr", path)
        validate_expr(expr, f"{path}.expr")
        fields["expr"] = expr
    elif op == "rename":
        has_mapping = "mapping" in step
        has_from_to = "from" in step or "to" in step
        if has_mapping and has_from_to:
            raise schema_error("rename accepts either 'mapping' or 'from'/'to', not both", path)
        if has_mapping:
            mpath = f"{path}.mapping"
            mapping = step["mapping"]
            if not isinstance(mapping, dict):
                raise schema_error("field 'mapping' must be an object", mpath)
            for k, v in mapping.items():
                if not isinstance(v, str):
                    raise schema_error("mapping values must be strings", f"{mpath}.{k}")
                if not k.strip() or not v.strip():
                    raise schema_error("mapping keys/values must not be empty", f"{mpath}.{k}")
            fields["mapping"] = dict(mapping)
        elif has_from_to:
            src = _required_trimmed_string(step, "from", path)
            dst = _required_trimmed_string(step, "to", path)
            fields["mapping"] = {src: dst}
        else:
            raise schema_error("rename requires 'mapping' or 'from' and 'to'", path)
    elif op == "limit":
        npath = f"{path}.n"
        if "n" not in step:
            raise schema_error("missing required field 'n'", npath)
        n = step["n"]
        if isinstance(n, bool) or not isinstance(n, int):
            raise schema_error("field 'n' must be an integer", npath)
        if n < 0:
            raise schema_error("field 'n' must be >= 0", npath)
        fields["n"] = n

    normalized = {"op": op}
    for key in sorted(fields):
        normalized[key] = fields[key]
    return normalized


def apply_schema(step, raw_step, columns, path):
    """Track the set of available columns through a step and check that
    columns referenced by `rename` exist. Returns the updated column list."""
    if columns is None:
        return None
    op = step["op"]
    if op == "select":
        return list(step["columns"])
    if op == "map":
        return columns + ([step["as"]] if step["as"] not in columns else [])
    if op == "rename":
        mapping = step["mapping"]
        for src in mapping:
            if src not in columns:
                raise ETLError(
                    "MISSING_COLUMN",
                    f"rename source column '{src}' does not exist",
                    f"{path}.mapping.{src}",
                )
        renamed = []
        for col in columns:
            new = mapping.get(col, col)
            if new not in renamed:
                renamed.append(new)
        return renamed
    return columns


def process(request, execute=False):
    if not isinstance(request, dict):
        raise schema_error("request must be an object", "")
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

    # Known columns are derived from the dataset rows; with an empty dataset
    # the schema is unknown and column existence is not checked.
    columns = None
    if dataset:
        columns = []
        for row in dataset:
            for key in row:
                if key not in columns:
                    columns.append(key)

    normalized = []
    for i, s in enumerate(steps):
        path = f"pipeline.steps[{i}]"
        step = normalize_step(s, path)
        if not execute:
            columns = apply_schema(step, s, columns, path)
        normalized.append(step)

    if not execute:
        return {"status": "ok", "normalized": {"steps": normalized}}

    rows = execute_pipeline(normalized, steps, dataset)
    return {
        "status": "ok",
        "data": rows,
        "metrics": {"rows_in": len(dataset), "rows_out": len(rows)},
    }


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

def _eval(ast, row, path):
    try:
        return etl_expr.evaluate(ast, row)
    except etl_expr.EvalError as exc:
        raise ETLError("EXECUTION_FAILED", str(exc), path)
    except (OverflowError, RecursionError, ArithmeticError) as exc:
        raise ETLError("EXECUTION_FAILED", f"evaluation failed: {exc}", path)


def _rename_row(row, mapping, src_paths):
    for src in mapping:
        if src not in row:
            raise ETLError("MISSING_COLUMN", f"column '{src}' not found in row", src_paths[src])
    # Later mappings to the same target overwrite earlier ones.
    target_values = {}
    for src, dst in mapping.items():
        target_values[dst] = row[src]
    out = {}
    for key, value in row.items():
        name = mapping.get(key, key)
        if name in out:
            continue
        out[name] = target_values[name] if name in target_values else value
    return out


def execute_pipeline(steps, raw_steps, dataset):
    rows = [dict(r) for r in dataset]
    for i, step in enumerate(steps):
        path = f"pipeline.steps[{i}]"
        op = step["op"]
        if op == "select":
            cols = step["columns"]
            new_rows = []
            for row in rows:
                for j, c in enumerate(cols):
                    if c not in row:
                        raise ETLError("MISSING_COLUMN", f"column '{c}' not found in row",
                                       f"{path}.columns[{j}]")
                new_rows.append({c: row[c] for c in cols})
            rows = new_rows
        elif op == "filter":
            ast = etl_expr.parse(step["where"])
            wpath = f"{path}.where"
            rows = [r for r in rows if etl_expr.truthy(_eval(ast, r, wpath))]
        elif op == "map":
            ast = etl_expr.parse(step["expr"])
            epath = f"{path}.expr"
            target = step["as"]
            for row in rows:
                row[target] = _eval(ast, row, epath)
        elif op == "rename":
            mapping = step["mapping"]
            raw = raw_steps[i]
            if isinstance(raw, dict) and "mapping" in raw:
                src_paths = {k: f"{path}.mapping.{k}" for k in mapping}
            else:
                src_paths = {k: f"{path}.from" for k in mapping}
            rows = [_rename_row(r, mapping, src_paths) for r in rows]
        elif op == "limit":
            rows = rows[: step["n"]]
    return rows


_TRUE_WORDS = {"true", "1", "yes", "on"}
_FALSE_WORDS = {"false", "0", "no", "off"}


def parse_args(argv):
    """Return the value of the --execute flag (default False)."""
    execute = False
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--execute":
            execute = True
            if i + 1 < len(argv) and argv[i + 1].lower() in _TRUE_WORDS | _FALSE_WORDS:
                execute = argv[i + 1].lower() in _TRUE_WORDS
                i += 1
        elif arg.startswith("--execute="):
            value = arg.split("=", 1)[1].lower()
            execute = value in _TRUE_WORDS
        i += 1
    return execute


def main(argv=None):
    execute = parse_args(sys.argv[1:] if argv is None else argv)
    try:
        raw = sys.stdin.read()
        try:
            request = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise schema_error(f"invalid JSON input: {exc.msg}", "")
        result = process(request, execute=execute)
    except ETLError as err:
        out = {
            "status": "error",
            "error_code": err.code,
            "message": f"ETL_ERROR: {err.message}",
            "path": err.path,
        }
        sys.stdout.write(json.dumps(out) + "\n")
        return 1
    sys.stdout.write(json.dumps(result) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
