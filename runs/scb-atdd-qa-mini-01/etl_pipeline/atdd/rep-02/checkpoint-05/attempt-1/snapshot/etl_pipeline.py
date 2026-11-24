"""ETL pipeline specification parser: validates and normalizes a pipeline from STDIN."""
import json
import re
import sys

import etl_expr

SUPPORTED_OPS = ("select", "filter", "map", "rename", "limit", "branch", "call")
DEF_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
OTHERWISE = "otherwise"
MERGE_STRATEGIES = ("concat",)


class ETLError(Exception):
    def __init__(self, code, message, path):
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path


def schema_error(message, path):
    return ETLError("SCHEMA_VALIDATION_FAILED", message, path)


# ---------------------------------------------------------------------------
# Sub-pipeline definitions
# ---------------------------------------------------------------------------

class Defs:
    """Registry of top-level `defs`. Definitions are normalized lazily, the
    first time they are called, so unused definitions are never validated."""

    def __init__(self, raw_defs):
        self.raw = raw_defs
        self.normalized = {}   # name -> normalized steps
        self.raw_steps = {}    # name -> raw steps list
        self.stack = []        # names currently being normalized

    @staticmethod
    def base_path(name):
        return f"defs[{name}].steps"

    def resolve(self, name, name_path):
        if name not in self.raw:
            raise ETLError("UNKNOWN_DEF", f"unknown definition '{name}'", name_path)
        if name in self.stack:
            raise ETLError("RECURSION_FORBIDDEN",
                           f"recursive call to definition '{name}'", name_path)
        if name in self.normalized:
            return
        dpath = f"defs[{name}]"
        d = self.raw[name]
        if not isinstance(d, dict):
            raise schema_error("definition must be an object", dpath)
        if "steps" not in d:
            raise schema_error("missing required field 'steps'", f"{dpath}.steps")
        if not isinstance(d["steps"], list):
            raise schema_error("field 'steps' must be an array", f"{dpath}.steps")
        self.stack.append(name)
        try:
            base = self.base_path(name)
            self.normalized[name] = [normalize_step(st, f"{base}[{k}]", self)
                                     for k, st in enumerate(d["steps"])]
        finally:
            self.stack.pop()
        self.raw_steps[name] = d["steps"]


def _normalize_params(step, path):
    ppath = f"{path}.params"
    params = step.get("params")
    if params is None:
        return {}
    if not isinstance(params, dict):
        raise schema_error("field 'params' must be an object", ppath)
    for key, value in params.items():
        kpath = f"{ppath}.{key}"
        if isinstance(value, dict):
            raise schema_error("parameter values must not be objects", kpath)
        if isinstance(value, list):
            for j, item in enumerate(value):
                if isinstance(item, dict):
                    raise schema_error("parameter arrays must not contain objects",
                                       f"{kpath}[{j}]")
    return dict(params)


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


def normalize_step(step, path, defs):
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
    elif op == "branch":
        fields.update(_normalize_branch(step, path, defs))
    elif op == "call":
        name = _required_trimmed_string(step, "name", path)
        npath = f"{path}.name"
        if not DEF_NAME_RE.fullmatch(name):
            raise schema_error(f"invalid definition name '{name}'", npath)
        fields["params"] = _normalize_params(step, path)
        defs.resolve(name, npath)
        fields["name"] = name

    normalized = {"op": op}
    for key in sorted(fields):
        normalized[key] = fields[key]
    return normalized


def _normalize_branch(step, path, defs):
    bpath = f"{path}.branches"
    if "branches" not in step:
        raise schema_error("missing required field 'branches'", bpath)
    branches = step["branches"]
    if not isinstance(branches, list):
        raise schema_error("field 'branches' must be an array", bpath)
    if not branches:
        raise ETLError("MALFORMED_STEP", "field 'branches' must not be empty", bpath)

    # Shape validation of each branch.
    shaped = []
    for j, br in enumerate(branches):
        jpath = f"{bpath}[{j}]"
        if not isinstance(br, dict):
            raise schema_error("branch must be an object", jpath)
        bid = None
        if "id" in br and br["id"] is not None:
            if not isinstance(br["id"], str):
                raise schema_error("field 'id' must be a string", f"{jpath}.id")
            bid = br["id"]
        when = _required_trimmed_string(br, "when", jpath)
        spath = f"{jpath}.steps"
        if "steps" not in br:
            raise schema_error("missing required field 'steps'", spath)
        if not isinstance(br["steps"], list):
            raise schema_error("field 'steps' must be an array", spath)
        shaped.append((bid, when, br["steps"]))

    # Structural validation of 'otherwise'.
    otherwise_idx = [j for j, (_, w, _) in enumerate(shaped) if w == OTHERWISE]
    if len(otherwise_idx) > 1:
        raise ETLError("MALFORMED_STEP", "at most one 'otherwise' branch is allowed", bpath)
    if otherwise_idx and otherwise_idx[0] != len(shaped) - 1:
        raise ETLError("MALFORMED_STEP", "'otherwise' branch must be last", bpath)

    normalized_branches = []
    for j, (bid, when, sub_steps) in enumerate(shaped):
        jpath = f"{bpath}[{j}]"
        if when != OTHERWISE:
            validate_expr(when, f"{jpath}.when")
        nb = {}
        if bid is not None:
            nb["id"] = bid
        nb["when"] = when
        nb["steps"] = [normalize_step(s, f"{jpath}.steps[{k}]", defs)
                       for k, s in enumerate(sub_steps)]
        normalized_branches.append(nb)

    mpath = f"{path}.merge"
    strategy = "concat"
    if "merge" in step and step["merge"] is not None:
        merge = step["merge"]
        if not isinstance(merge, dict):
            raise schema_error("field 'merge' must be an object", mpath)
        if "strategy" in merge and merge["strategy"] is not None:
            st = merge["strategy"]
            if not isinstance(st, str):
                raise schema_error("field 'strategy' must be a string", f"{mpath}.strategy")
            st = st.strip().lower()
            if st not in MERGE_STRATEGIES:
                raise schema_error(f"unsupported merge strategy '{st}'", f"{mpath}.strategy")
            strategy = st
    return {"branches": normalized_branches, "merge": {"strategy": strategy}}


def apply_schema_steps(steps, raw_steps, columns, base_path, defs):
    for i, step in enumerate(steps):
        raw = raw_steps[i] if i < len(raw_steps) else None
        columns = apply_schema(step, raw, columns, f"{base_path}[{i}]", defs)
    return columns


def apply_schema(step, raw_step, columns, path, defs):
    """Track the set of available columns through a step and check that
    columns referenced by `rename` exist. Returns the updated column list."""
    if columns is None:
        return None
    op = step["op"]
    if op == "select":
        return list(step["columns"])
    if op == "map":
        return columns + ([step["as"]] if step["as"] not in columns else [])
    if op == "call":
        name = step["name"]
        return apply_schema_steps(defs.normalized[name], defs.raw_steps[name],
                                  list(columns), Defs.base_path(name), defs)
    if op == "branch":
        merged = []
        raw_branches = raw_step.get("branches", []) if isinstance(raw_step, dict) else []
        for j, br in enumerate(step["branches"]):
            raw_sub = raw_branches[j].get("steps", []) if j < len(raw_branches) else []
            out = apply_schema_steps(br["steps"], raw_sub, list(columns),
                                     f"{path}.branches[{j}].steps", defs)
            for c in out:
                if c not in merged:
                    merged.append(c)
        return merged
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


def _validate_dataset(request):
    if "dataset" not in request:
        raise schema_error("missing required field 'dataset'", "dataset")
    dataset = request["dataset"]
    if not isinstance(dataset, list):
        raise schema_error("'dataset' must be an array", "dataset")
    for i, row in enumerate(dataset):
        if not isinstance(row, dict):
            raise schema_error("dataset rows must be objects", f"dataset[{i}]")
    return dataset


def _resolve_lib_ref(library, ref, rpath):
    """Return (raw_steps, base_path) for a library reference 'ns:name'."""
    if not isinstance(ref, str):
        raise schema_error("field 'ref' must be a string", rpath)
    parts = ref.split(":")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise schema_error(f"invalid library reference '{ref}'", rpath)
    ns, name = parts
    if ns not in library:
        raise ETLError("UNKNOWN_NAMESPACE", f"unknown namespace '{ns}'", rpath)
    nspath = f"library.{ns}"
    namespace = library[ns]
    if not isinstance(namespace, dict):
        raise schema_error("namespace must be an object", nspath)
    ns_defs = namespace.get("defs")
    if ns_defs is None:
        ns_defs = {}
    if not isinstance(ns_defs, dict):
        raise schema_error("field 'defs' must be an object", f"{nspath}.defs")
    if name not in ns_defs:
        raise ETLError("UNKNOWN_LIB_REF", f"unknown library definition '{ref}'", rpath)
    dpath = f"{nspath}.defs.{name}"
    d = ns_defs[name]
    if not isinstance(d, dict):
        raise schema_error("definition must be an object", dpath)
    if "steps" not in d:
        raise schema_error("missing required field 'steps'", f"{dpath}.steps")
    if not isinstance(d["steps"], list):
        raise schema_error("field 'steps' must be an array", f"{dpath}.steps")
    return d["steps"], f"{dpath}.steps"


def _build_segments(request):
    """Return a list of (raw_steps, base_path, params) segments."""
    has_compose = "compose" in request
    pipeline = request.get("pipeline")
    if has_compose:
        if isinstance(pipeline, dict) and "steps" in pipeline:
            raise schema_error("'compose' and 'pipeline.steps' are mutually exclusive",
                               "compose")
        compose = request["compose"]
        if not isinstance(compose, list):
            raise schema_error("'compose' must be an array", "compose")
        library = request.get("library")
        if library is None:
            library = {}
        if not isinstance(library, dict):
            raise schema_error("'library' must be an object", "library")
        segments = []
        for i, item in enumerate(compose):
            ipath = f"compose[{i}]"
            if not isinstance(item, dict):
                raise schema_error("compose item must be an object", ipath)
            if "ref" in item and "steps" in item:
                raise schema_error("compose item accepts either 'ref' or 'steps', not both",
                                   ipath)
            if "ref" in item:
                params = _normalize_params(item, ipath)
                raw_steps, base = _resolve_lib_ref(library, item["ref"], f"{ipath}.ref")
                segments.append((raw_steps, base, params))
            elif "steps" in item:
                if not isinstance(item["steps"], list):
                    raise schema_error("field 'steps' must be an array", f"{ipath}.steps")
                segments.append((item["steps"], f"{ipath}.steps", {}))
            else:
                raise schema_error("compose item requires 'ref' or 'steps'", ipath)
        return segments

    if "pipeline" not in request:
        raise schema_error("missing required field 'pipeline'", "pipeline")
    if not isinstance(pipeline, dict):
        raise schema_error("'pipeline' must be an object", "pipeline")
    if "steps" not in pipeline:
        raise schema_error("missing required field 'steps'", "pipeline.steps")
    steps = pipeline["steps"]
    if not isinstance(steps, list):
        raise schema_error("'steps' must be an array", "pipeline.steps")
    return [(steps, "pipeline.steps", {})]


def process(request, execute=False):
    if not isinstance(request, dict):
        raise schema_error("request must be an object", "")
    segments = _build_segments(request)
    dataset = _validate_dataset(request)

    raw_defs = request.get("defs")
    if raw_defs is None:
        raw_defs = {}
    if not isinstance(raw_defs, dict):
        raise schema_error("'defs' must be an object", "defs")
    defs = Defs(raw_defs)

    # Known columns are derived from the dataset rows; with an empty dataset
    # the schema is unknown and column existence is not checked.
    columns = None
    if dataset:
        columns = []
        for row in dataset:
            for key in row:
                if key not in columns:
                    columns.append(key)

    normalized_segments = []
    for raw_steps, base, params in segments:
        norm = []
        for i, s in enumerate(raw_steps):
            path = f"{base}[{i}]"
            step = normalize_step(s, path, defs)
            if not execute:
                columns = apply_schema(step, s, columns, path, defs)
            norm.append(step)
        normalized_segments.append((norm, raw_steps, base, params))

    if not execute:
        flat = [st for norm, _, _, _ in normalized_segments for st in norm]
        return {"status": "ok", "normalized": {"steps": flat}}

    rows = [dict(r) for r in dataset]
    for norm, raw_steps, base, params in normalized_segments:
        rows = execute_pipeline(norm, raw_steps, rows, defs, base, params)
    return {
        "status": "ok",
        "data": rows,
        "metrics": {"rows_in": len(dataset), "rows_out": len(rows)},
    }


# ---------------------------------------------------------------------------
# Execution
# ---------------------------------------------------------------------------

def _eval(ast, row, path, params):
    try:
        return etl_expr.evaluate(ast, row, params)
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


def _execute_branch(step, raw, rows, path, defs, params):
    raw_branches = raw.get("branches", []) if isinstance(raw, dict) else []
    branches = step["branches"]
    conds = []
    for j, br in enumerate(branches):
        if br["when"] == OTHERWISE:
            conds.append(None)
        else:
            conds.append(etl_expr.parse(br["when"]))
    groups = [[] for _ in branches]
    for row in rows:
        for j, ast in enumerate(conds):
            if ast is None or etl_expr.truthy(_eval(ast, row, f"{path}.branches[{j}].when", params)):
                groups[j].append(row)
                break
    out = []
    for j, br in enumerate(branches):
        raw_sub = raw_branches[j].get("steps", []) if j < len(raw_branches) else []
        out.extend(execute_pipeline(br["steps"], raw_sub, groups[j], defs,
                                    f"{path}.branches[{j}].steps", params))
    return out


def execute_pipeline(steps, raw_steps, rows, defs, base_path="pipeline.steps", params=None):
    if params is None:
        params = {}
    for i, step in enumerate(steps):
        path = f"{base_path}[{i}]"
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
            rows = [r for r in rows if etl_expr.truthy(_eval(ast, r, wpath, params))]
        elif op == "map":
            ast = etl_expr.parse(step["expr"])
            epath = f"{path}.expr"
            target = step["as"]
            for row in rows:
                row[target] = _eval(ast, row, epath, params)
        elif op == "rename":
            mapping = step["mapping"]
            raw = raw_steps[i] if i < len(raw_steps) else None
            if isinstance(raw, dict) and "mapping" in raw:
                src_paths = {k: f"{path}.mapping.{k}" for k in mapping}
            else:
                src_paths = {k: f"{path}.from" for k in mapping}
            rows = [_rename_row(r, mapping, src_paths) for r in rows]
        elif op == "limit":
            rows = rows[: step["n"]]
        elif op == "branch":
            raw = raw_steps[i] if i < len(raw_steps) else None
            rows = _execute_branch(step, raw, rows, path, defs, params)
        elif op == "call":
            name = step["name"]
            rows = execute_pipeline(defs.normalized[name], defs.raw_steps[name], rows,
                                    defs, Defs.base_path(name), step["params"])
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
