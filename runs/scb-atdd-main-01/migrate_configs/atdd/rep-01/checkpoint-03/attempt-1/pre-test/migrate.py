#!/usr/bin/env python3
"""Apply transformation rules from a rules.json file to a tree of config files."""

import configparser
import copy
import datetime
import io
import json
import math
import os
import re
import sys
import tomllib

import yaml


class ParseError(Exception):
    pass


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def to_plain(obj):
    """Convert to plain JSON-compatible structure for change detection."""
    if isinstance(obj, dict):
        return {str(k): to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_plain(v) for v in obj]
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    return str(obj)


def fingerprint(obj):
    return json.dumps(to_plain(obj), sort_keys=False, ensure_ascii=False, default=str)


def glob_to_regex(pattern):
    """Path-aware glob: '*' and '?' don't cross '/', '**' matches any depth."""
    i, n = 0, len(pattern)
    out = []
    while i < n:
        c = pattern[i]
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                # '**'
                i += 2
                if i < n and pattern[i] == "/":
                    i += 1
                    out.append("(?:.*/)?")
                else:
                    out.append(".*")
                continue
            out.append("[^/]*")
        elif c == "?":
            out.append("[^/]")
        elif c == "[":
            j = i + 1
            if j < n and pattern[j] in "!^":
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            if j >= n:
                out.append("\\[")
            else:
                stuff = pattern[i + 1:j].replace("\\", "\\\\")
                if stuff and stuff[0] in "!^":
                    stuff = "^" + stuff[1:]
                out.append("[" + stuff + "]")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("(?s:" + "".join(out) + r")\Z")


def glob_match(pattern, rel_path):
    return glob_to_regex(pattern).match(rel_path) is not None


# ---------------------------------------------------------------------------
# Rule operations
# ---------------------------------------------------------------------------

def split_key(key):
    return [p for p in str(key).split(".")]


def resolve_parent(data, parts):
    cur = data
    for p in parts[:-1]:
        if not isinstance(cur, dict) or p not in cur:
            return None
        cur = cur[p]
    if not isinstance(cur, dict):
        return None
    return cur


def apply_replace(data, rule):
    parts = split_key(rule.get("key", ""))
    parent = resolve_parent(data, parts)
    if parent is None or parts[-1] not in parent:
        return
    parent[parts[-1]] = copy.deepcopy(rule.get("value"))


def apply_rename(data, rule):
    old = split_key(rule.get("old_key", ""))
    new = split_key(rule.get("new_key", ""))
    parent = resolve_parent(data, old)
    if parent is None or old[-1] not in parent:
        return
    if old == new:
        return
    value = parent[old[-1]]
    if old[:-1] == new[:-1]:
        # Same parent: rename in place, preserving key position.
        items = list(parent.items())
        parent.clear()
        for k, v in items:
            if k == old[-1]:
                parent[new[-1]] = v
            elif k == new[-1]:
                continue
            else:
                parent[k] = v
        return
    # Different parent: build the destination path.
    cur = data
    for p in new[:-1]:
        if p not in cur or not isinstance(cur[p], dict):
            if p in cur:
                return  # cannot descend into a non-mapping
            cur[p] = {}
        cur = cur[p]
    del parent[old[-1]]
    cur[new[-1]] = value


def deep_merge(target, src):
    for k, v in src.items():
        if k in target and isinstance(target[k], dict) and isinstance(v, dict):
            deep_merge(target[k], v)
        else:
            target[k] = copy.deepcopy(v)


def apply_merge(data, rule, rel_path):
    pattern = rule.get("glob")
    if pattern is not None and not glob_match(pattern, rel_path):
        return
    src = rule.get("data")
    if isinstance(src, dict):
        deep_merge(data, src)


# ---------------------------------------------------------------------------
# Checkpoint 2: pattern / template / conditional rules
# ---------------------------------------------------------------------------

VAR_COMPONENT = re.compile(r"^\$([A-Za-z_][A-Za-z0-9_]*)$")
TEMPLATE_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_MISSING = object()


def stringify(v):
    """Render a config value as text for templates and regex matching."""
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return "null"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, (dict, list, tuple)):
        return json.dumps(to_plain(v), ensure_ascii=False)
    if isinstance(v, (datetime.datetime, datetime.date, datetime.time)):
        return v.isoformat()
    return str(v)


def substitute(template, variables):
    def repl(m):
        name = m.group(1)
        if name in variables:
            return stringify(variables[name])
        return m.group(0)
    return TEMPLATE_REF.sub(repl, template)


def substitute_value(value, variables):
    if isinstance(value, str):
        return substitute(value, variables)
    if isinstance(value, dict):
        return {k: substitute_value(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute_value(v, variables) for v in value]
    return copy.deepcopy(value)


def _child(container, part):
    """Return container[part] supporting dict keys and list indices."""
    if isinstance(container, dict):
        return container.get(part, _MISSING)
    if isinstance(container, list) and part.isdigit():
        idx = int(part)
        if idx < len(container):
            return container[idx]
    return _MISSING


def get_path(data, key):
    cur = data
    for part in split_key(key):
        cur = _child(cur, part)
        if cur is _MISSING:
            return _MISSING
    return cur


def iter_children(container):
    if isinstance(container, dict):
        for k in list(container.keys()):
            yield str(k), k
    elif isinstance(container, list):
        for i in range(len(container)):
            yield str(i), i


def find_pattern_matches(node, parts, captures, out):
    """Collect (container, index, captures) for every path matching parts."""
    if not parts:
        return
    head, rest = parts[0], parts[1:]
    var = VAR_COMPONENT.match(head)
    if head == "*" or var:
        candidates = list(iter_children(node))
    else:
        candidates = []
        if isinstance(node, dict) and head in node:
            candidates = [(head, head)]
        elif isinstance(node, list) and head.isdigit() and int(head) < len(node):
            candidates = [(head, int(head))]
    for label, idx in candidates:
        caps = captures
        if var:
            name = var.group(1)
            if name in caps and caps[name] != label:
                continue  # repeated variable must bind consistently
            caps = dict(captures)
            caps[name] = label
        if rest:
            find_pattern_matches(node[idx], rest, caps, out)
        else:
            out.append((node, idx, caps))


def apply_pattern_replace(data, rule):
    parts = split_key(rule["key_pattern"])
    matches = []
    find_pattern_matches(data, parts, {}, matches)
    for container, idx, caps in matches:
        container[idx] = substitute_value(rule.get("value"), caps)


def apply_template(data, rule):
    parts = split_key(rule.get("key", ""))
    parent = resolve_parent(data, parts)
    if parent is None or parts[-1] not in parent:
        return
    if not isinstance(parent[parts[-1]], str):
        return
    values = {}
    for name, path in rule.get("variables", {}).items():
        v = get_path(data, path)
        if v is _MISSING:
            return
        values[name] = v
    parent[parts[-1]] = substitute(rule["template"], values)


def strict_equal(a, b):
    """Equality that does not conflate types (e.g. 1 vs True vs 1.0 vs "1")."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return type(a) is type(b) and a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(strict_equal(a[k], b[k]) for k in a)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(strict_equal(x, y) for x, y in zip(a, b))
    if type(a) is not type(b):
        return False
    return a == b


CONDITION_TYPES = ("current_value_equals", "current_value_not_equals", "current_value_matches")


def condition_holds(current, cond):
    if "current_value_equals" in cond and not strict_equal(current, cond["current_value_equals"]):
        return False
    if "current_value_not_equals" in cond and strict_equal(current, cond["current_value_not_equals"]):
        return False
    if "current_value_matches" in cond:
        if re.search(cond["current_value_matches"], stringify(current)) is None:
            return False
    return True


def apply_conditional(data, rule):
    parts = split_key(rule.get("key", ""))
    parent = resolve_parent(data, parts)
    if parent is None or parts[-1] not in parent:
        return
    if not condition_holds(parent[parts[-1]], rule["condition"]):
        return
    parent[parts[-1]] = copy.deepcopy(rule.get("value"))


def validate_rule(name, rule):
    """Return an error message for an invalid rule, or None."""
    if not isinstance(rule, dict):
        return None
    t = rule.get("type")
    if t == "pattern_replace":
        if "key_pattern" not in rule:
            return "pattern_replace rule is missing required field 'key_pattern'"
        if not isinstance(rule["key_pattern"], str) or not rule["key_pattern"]:
            return "'key_pattern' must be a non-empty string"
    elif t == "template_string":
        if "template" not in rule:
            return "template_string rule is missing required field 'template'"
        if not isinstance(rule["template"], str):
            return "'template' must be a string"
        if "variables" not in rule:
            return "template_string rule is missing required field 'variables'"
        variables = rule["variables"]
        if not isinstance(variables, dict):
            return "'variables' must be an object mapping names to key paths"
        for var, path in variables.items():
            if not isinstance(path, str):
                return f"variable '{var}' must be a string key path"
    elif t == "conditional_replace":
        if "condition" not in rule:
            return "conditional_replace rule is missing required field 'condition'"
        cond = rule["condition"]
        if not isinstance(cond, dict):
            return "'condition' must be an object"
        if not any(c in cond for c in CONDITION_TYPES):
            return ("'condition' must contain at least one of "
                    + ", ".join(CONDITION_TYPES))
        if "current_value_matches" in cond:
            pat = cond["current_value_matches"]
            if not isinstance(pat, str):
                return "'current_value_matches' must be a regex string"
            try:
                re.compile(pat)
            except re.error as exc:
                return f"invalid regex in 'current_value_matches': {exc}"
    return None


def apply_rule(data, rule, rel_path):
    t = rule.get("type")
    if t == "replace_value":
        apply_replace(data, rule)
    elif t == "rename_key":
        apply_rename(data, rule)
    elif t == "merge_data":
        apply_merge(data, rule, rel_path)
    elif t == "pattern_replace":
        apply_pattern_replace(data, rule)
    elif t == "template_string":
        apply_template(data, rule)
    elif t == "conditional_replace":
        apply_conditional(data, rule)


# ---------------------------------------------------------------------------
# JSON
# ---------------------------------------------------------------------------

def detect_json_indent(text):
    if "\n" not in text.strip():
        return None
    for line in text.splitlines()[1:]:
        stripped = line.lstrip(" \t")
        if stripped and len(stripped) != len(line):
            ws = line[: len(line) - len(stripped)]
            if "\t" in ws:
                return "\t"
            return len(ws)
    return None


def json_load(text):
    return json.loads(text)


def json_dump(data, original):
    indent = detect_json_indent(original)
    out = json.dumps(data, indent=indent, ensure_ascii=False)
    if original.endswith("\n"):
        out += "\n"
    return out


# ---------------------------------------------------------------------------
# YAML
# ---------------------------------------------------------------------------

def yaml_load(text):
    data = yaml.safe_load(text)
    return {} if data is None else data


def detect_yaml_indent(text):
    for line in text.splitlines():
        stripped = line.lstrip(" ")
        if stripped and not stripped.startswith("#") and not stripped.startswith("-") \
                and len(stripped) != len(line):
            return len(line) - len(stripped)
    return 2


def yaml_dump(data, original):
    indent = detect_yaml_indent(original)
    if indent < 2 or indent > 9:
        indent = 2
    out = yaml.safe_dump(
        data,
        sort_keys=False,
        default_flow_style=False,
        allow_unicode=True,
        indent=indent,
        width=4096,
    )
    if original.lstrip().startswith("---"):
        out = "---\n" + out
    return out


# ---------------------------------------------------------------------------
# TOML
# ---------------------------------------------------------------------------

BARE_KEY = re.compile(r"^[A-Za-z0-9_-]+$")


def toml_key(k):
    k = str(k)
    if BARE_KEY.match(k):
        return k
    return json.dumps(k, ensure_ascii=False)


def toml_value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if math.isnan(v):
            return "nan"
        if math.isinf(v):
            return "inf" if v > 0 else "-inf"
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, (datetime.datetime, datetime.date, datetime.time)):
        return v.isoformat()
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(toml_value(x) for x in v if x is not None) + "]"
    if isinstance(v, dict):
        items = [f"{toml_key(k)} = {toml_value(x)}" for k, x in v.items() if x is not None]
        return "{" + (" " + ", ".join(items) + " " if items else "") + "}"
    if v is None:
        return '""'
    return json.dumps(str(v), ensure_ascii=False)


def is_table_array(v):
    return isinstance(v, list) and len(v) > 0 and all(isinstance(x, dict) for x in v)


def toml_emit_table(lines, path, table, header_kind):
    scalars = []
    subtables = []
    for k, v in table.items():
        if v is None:
            continue  # TOML has no null
        if isinstance(v, dict) or is_table_array(v):
            subtables.append((k, v))
        else:
            scalars.append((k, v))
    if path is not None:
        has_only_tables = not scalars and subtables
        if header_kind == "array" or not has_only_tables:
            if lines:
                lines.append("")
            name = ".".join(toml_key(p) for p in path)
            lines.append(f"[[{name}]]" if header_kind == "array" else f"[{name}]")
    for k, v in scalars:
        lines.append(f"{toml_key(k)} = {toml_value(v)}")
    for k, v in subtables:
        sub_path = (path or []) + [k]
        if isinstance(v, dict):
            toml_emit_table(lines, sub_path, v, "table")
        else:
            for item in v:
                toml_emit_table(lines, sub_path, item, "array")


def toml_load(text):
    return tomllib.loads(text)


def toml_dump(data, original):
    lines = []
    toml_emit_table(lines, None, data, "table")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# INI
# ---------------------------------------------------------------------------

def _new_parser():
    cp = configparser.ConfigParser(interpolation=None, allow_no_value=True)
    cp.optionxform = str
    return cp


def ini_load(text):
    cp = _new_parser()
    cp.read_string(text)
    data = {}
    defaults = dict(cp.defaults())
    if defaults:
        data[cp.default_section] = defaults
    for section in cp.sections():
        data[section] = dict(cp._sections[section])  # excludes inherited defaults
    return data


def ini_str(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, str):
        return v
    if isinstance(v, (int, float)):
        return str(v)
    return json.dumps(v, ensure_ascii=False)


def ini_normalize(data):
    """Coerce data into the shape INI can represent: {section: {key: str}}."""
    for section in list(data.keys()):
        body = data[section]
        if not isinstance(body, dict):
            del data[section]
            continue
        for k in list(body.keys()):
            body[k] = ini_str(body[k])


def detect_ini_delimiter(text):
    for line in text.splitlines():
        s = line.strip()
        if not s or s[0] in "#;[":
            continue
        m = re.match(r"^[^=:]*?(\s*[=:]\s*)", s)
        if m:
            return m.group(1)
    return " = "


def ini_dump(data, original):
    delim = detect_ini_delimiter(original)
    sections = []
    default = data.get(configparser.DEFAULTSECT)
    if default:
        sections.append((configparser.DEFAULTSECT, default))
    for name, body in data.items():
        if name != configparser.DEFAULTSECT:
            sections.append((name, body))
    buf = io.StringIO()
    for idx, (name, body) in enumerate(sections):
        if idx:
            buf.write("\n")
        buf.write(f"[{name}]\n")
        for k, v in body.items():
            if v is None:
                buf.write(f"{k}\n")
            else:
                v = str(v).replace("\n", "\n\t")
                buf.write(f"{k}{delim}{v}\n")
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Driver
# ---------------------------------------------------------------------------

FORMATS = {
    ".json": (json_load, json_dump),
    ".yaml": (yaml_load, yaml_dump),
    ".yml": (yaml_load, yaml_dump),
    ".toml": (toml_load, toml_dump),
    ".ini": (ini_load, ini_dump),
}


def find_config_files(target):
    found = []
    for root, dirs, files in os.walk(target):
        dirs.sort()
        for name in files:
            ext = os.path.splitext(name)[1].lower()
            if ext in FORMATS:
                full = os.path.join(root, name)
                rel = os.path.relpath(full, target).replace(os.sep, "/")
                found.append((rel, full, ext))
    found.sort(key=lambda t: t[0])
    return found


def process_file(rel, full, ext, rules):
    load, dump = FORMATS[ext]
    try:
        with open(full, "r", encoding="utf-8") as f:
            text = f.read()
        data = load(text)
    except Exception as exc:  # noqa: BLE001
        raise ParseError(rel) from exc

    if not isinstance(data, dict):
        return None, []

    applied = []
    before = fingerprint(data)
    for name, rule in rules:
        if not isinstance(rule, dict):
            continue
        apply_rule(data, rule, rel)
        if ext == ".ini":
            ini_normalize(data)
        after = fingerprint(data)
        if after != before:
            applied.append(name)
            before = after
    if not applied:
        return None, []
    return dump(data, text), applied


def error(msg):
    print(f"Error: {msg}", file=sys.stderr)
    sys.exit(1)


def main(argv):
    if len(argv) != 2:
        print("Usage: python migrate.py RULES_FILE TARGET_DIR", file=sys.stderr)
        sys.exit(1)
    rules_path, target = argv

    if not os.path.isfile(rules_path):
        error(f"rules file not found: {rules_path}")
    try:
        with open(rules_path, "r", encoding="utf-8") as f:
            rules = json.load(f)
    except (OSError, ValueError):
        error(f"invalid rules file: {rules_path}")
    if not isinstance(rules, dict):
        error(f"invalid rules file: {rules_path}")

    if not os.path.isdir(target):
        error(f"target directory not found: {target}")

    ordered = sorted(rules.items(), key=lambda kv: kv[0])
    for name, rule in ordered:
        problem = validate_rule(name, rule)
        if problem:
            error(f"invalid rule '{name}': {problem}")

    results = []
    for rel, full, ext in find_config_files(target):
        try:
            new_text, applied = process_file(rel, full, ext, ordered)
        except ParseError:
            error(f"failed to parse {os.path.join(target, rel)}")
        if applied:
            results.append((rel, full, new_text, applied))

    # Only write once every file has parsed successfully.
    for rel, full, new_text, applied in results:
        with open(full, "w", encoding="utf-8") as f:
            f.write(new_text)

    for rel, _full, _text, applied in results:
        print(json.dumps({"event": "file_updated", "file": rel, "rules_applied": applied},
                         ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1:])
