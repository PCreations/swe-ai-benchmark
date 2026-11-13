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
    key = rule.get("key", "")
    if "[" not in str(key):
        parts = split_key(key)
        parent = resolve_parent(data, parts)
        if parent is None or parts[-1] not in parent:
            return
        parent[parts[-1]] = copy.deepcopy(rule.get("value"))
        return
    for c, i, _ in find_matches(data, parse_path(key)):
        c[i] = copy.deepcopy(rule.get("value"))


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


# ---------------------------------------------------------------------------
# Path parsing (dot notation + array brackets)
# ---------------------------------------------------------------------------
# Segments:
#   ("key", name)          - literal mapping key (or list index if numeric)
#   ("any",)               - '*' component (wildcard patterns only)
#   ("var", name)          - '$name' component (wildcard patterns only)
#   ("index", n)           - [n]
#   ("all",)               - [*]
#   ("filter", [(k, raw)]) - [?k=v&k2=v2]

BRACKET_COMPONENT = re.compile(r"^([^\[\]]*)((?:\[[^\[\]]*\])+)$")
BRACKET_ITEM = re.compile(r"\[([^\[\]]*)\]")


def split_components(path):
    """Split on '.' that are not inside brackets."""
    parts, buf, depth = [], [], 0
    for ch in str(path):
        if ch == "[":
            depth += 1
        elif ch == "]" and depth:
            depth -= 1
        if ch == "." and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    return parts


def _parse_bracket(body):
    body = body.strip()
    if body == "*":
        return ("all",)
    if re.fullmatch(r"\d+", body):
        return ("index", int(body))
    if body.startswith("?") and len(body) > 1:
        conds = []
        for clause in body[1:].split("&"):
            if "=" not in clause:
                return None
            k, v = clause.split("=", 1)
            k = k.strip()
            if not k:
                return None
            conds.append((k, v.strip()))
        return ("filter", conds)
    return None


def _name_segment(name, wildcards):
    if wildcards:
        if name == "*":
            return ("any",)
        var = VAR_COMPONENT.match(name)
        if var:
            return ("var", var.group(1))
    return ("key", name)


def parse_path(path, wildcards=False):
    segs = []
    for comp in split_components(path):
        m = BRACKET_COMPONENT.match(comp)
        brackets = None
        if m:
            brackets = [_parse_bracket(b) for b in BRACKET_ITEM.findall(m.group(2))]
            if any(b is None for b in brackets):
                brackets = None
        if brackets is not None:
            if m.group(1):
                segs.append(_name_segment(m.group(1), wildcards))
            segs.extend(brackets)
        else:
            segs.append(_name_segment(comp, wildcards))
    return segs


def _filter_literal(raw):
    """Interpret a filter value: (value, typed). Typed = bool/number/null literal."""
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        return raw[1:-1], False
    if raw in ("true", "false", "null"):
        return json.loads(raw), True
    if re.fullmatch(r"-?\d+", raw):
        return int(raw), True
    if re.fullmatch(r"-?(\d+\.\d*|\.\d+|\d+)([eE][-+]?\d+)?", raw):
        return float(raw), True
    return raw, False


def _filter_value_matches(actual, raw):
    expected, typed = _filter_literal(raw)
    if not typed:
        return isinstance(actual, str) and actual == expected
    if isinstance(expected, bool) or expected is None:
        if strict_equal(actual, expected):
            return True
    elif isinstance(actual, (int, float)) and not isinstance(actual, bool) and actual == expected:
        return True
    # String-typed values (e.g. "8080") still match their textual form.
    return isinstance(actual, str) and actual == raw


def element_matches(elem, conds):
    if not isinstance(elem, dict):
        return False
    return all(k in elem and _filter_value_matches(elem[k], raw) for k, raw in conds)


def iter_children(container):
    if isinstance(container, dict):
        for k in list(container.keys()):
            yield str(k), k
    elif isinstance(container, list):
        for i in range(len(container)):
            yield str(i), i


def _candidates(node, seg):
    kind = seg[0]
    if kind == "key":
        name = seg[1]
        if isinstance(node, dict):
            return [(name, name)] if name in node else []
        if isinstance(node, list) and name.isdigit() and int(name) < len(node):
            return [(name, int(name))]
        return []
    if kind in ("any", "var"):
        return list(iter_children(node))
    if not isinstance(node, list):
        return []
    if kind == "index":
        return [(str(seg[1]), seg[1])] if seg[1] < len(node) else []
    if kind == "all":
        return [(str(i), i) for i in range(len(node))]
    if kind == "filter":
        return [(str(i), i) for i, e in enumerate(node) if element_matches(e, seg[1])]
    return []


def find_matches(node, segs, captures=None, out=None):
    """Collect (container, index, captures) for every location matching segs."""
    if out is None:
        out = []
    if captures is None:
        captures = {}
    if not segs:
        return out
    seg, rest = segs[0], segs[1:]
    for label, idx in _candidates(node, seg):
        caps = captures
        if seg[0] == "var":
            name = seg[1]
            if name in caps and caps[name] != label:
                continue  # repeated variable must bind consistently
            caps = dict(captures)
            caps[name] = label
        if rest:
            find_matches(node[idx], rest, caps, out)
        else:
            out.append((node, idx, caps))
    return out


def get_path(data, key):
    matches = find_matches(data, parse_path(key))
    if not matches:
        return _MISSING
    container, idx, _ = matches[0]
    return container[idx]


def apply_pattern_replace(data, rule):
    for container, idx, caps in find_matches(data, parse_path(rule["key_pattern"], True)):
        container[idx] = substitute_value(rule.get("value"), caps)


def apply_template(data, rule):
    key = rule.get("key", "")
    if "[" not in str(key):
        parts = split_key(key)
        parent = resolve_parent(data, parts)
        if parent is None or parts[-1] not in parent:
            return
        targets = [(parent, parts[-1])]
    else:
        targets = [(c, i) for c, i, _ in find_matches(data, parse_path(key))]
    targets = [(c, i) for c, i in targets if isinstance(c[i], str)]
    if not targets:
        return
    values = {}
    for name, path in rule.get("variables", {}).items():
        v = get_path(data, path)
        if v is _MISSING:
            return
        values[name] = v
    text = substitute(rule["template"], values)
    for c, i in targets:
        c[i] = text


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
    key = rule.get("key", "")
    if "[" not in str(key):
        parts = split_key(key)
        parent = resolve_parent(data, parts)
        if parent is None or parts[-1] not in parent:
            return
        targets = [(parent, parts[-1])]
    else:
        targets = [(c, i) for c, i, _ in find_matches(data, parse_path(key))]
    for c, i in targets:
        if condition_holds(c[i], rule["condition"]):
            c[i] = copy.deepcopy(rule.get("value"))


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


# ---------------------------------------------------------------------------
# Config inheritance
# ---------------------------------------------------------------------------

class InheritanceError(Exception):
    pass


EXT_KEYS = {".json": "json", ".yaml": "yaml", ".yml": "yaml", ".toml": "toml", ".ini": "ini"}


def load_inheritance_config(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        error(f"invalid inheritance config: {path}")
    if not isinstance(cfg, dict):
        error(f"invalid inheritance config: {path}")
    patterns = {}
    for ext, spec in cfg.items():
        if not isinstance(spec, dict):
            error(f"invalid inheritance config: {path}")
        pattern = spec.get("pattern")
        if not isinstance(pattern, str) or not pattern or any(p == "" for p in split_key(pattern)):
            error(f"invalid inheritance config: {path}")
        patterns[str(ext).lower().lstrip(".")] = split_key(pattern)
    return patterns


def inherit_merge(child, parent):
    """Deep merge parent under child: child wins; child arrays replace parent arrays."""
    result = copy.deepcopy(child)
    for k, pv in parent.items():
        if k not in result:
            result[k] = copy.deepcopy(pv)
        elif isinstance(result[k], dict) and isinstance(pv, dict):
            result[k] = inherit_merge(result[k], pv)
    return result


def _directive(data, parts):
    cur = data
    for p in parts:
        if not isinstance(cur, dict) or p not in cur:
            return _MISSING
        cur = cur[p]
    return cur


def remove_directive(data, parts):
    """Delete the directive key and any mapping left empty along its path."""
    chain = [data]
    for p in parts[:-1]:
        nxt = chain[-1].get(p) if isinstance(chain[-1], dict) else None
        if not isinstance(nxt, dict):
            return
        chain.append(nxt)
    if parts[-1] not in chain[-1]:
        return
    del chain[-1][parts[-1]]
    for depth in range(len(parts) - 1, 0, -1):
        if chain[depth]:
            break
        del chain[depth - 1][parts[depth - 1]]


def load_parent(path, label):
    ext = os.path.splitext(path)[1].lower()
    if ext not in FORMATS:
        raise InheritanceError(f"failed to parse parent config: {label}")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = FORMATS[ext][0](f.read())
    except Exception:  # noqa: BLE001
        raise InheritanceError(f"failed to parse parent config: {label}")
    if not isinstance(data, dict):
        raise InheritanceError(f"failed to parse parent config: {label}")
    return data, ext


def resolve_inheritance(data, full, ext, patterns, chain, labels, keep_directive=False):
    """Return data with its inheritance chain resolved (data is not mutated)."""
    parts = patterns.get(EXT_KEYS.get(ext, ""))
    if parts is None:
        return data
    ref = _directive(data, parts)
    if not isinstance(ref, str) or not ref:
        return data
    parent_path = os.path.realpath(os.path.join(os.path.dirname(full), ref))
    if parent_path in chain:
        raise InheritanceError(
            "circular dependency detected: " + " -> ".join(labels + [ref]))
    if not os.path.isfile(parent_path):
        return data  # parent missing: keep directive, skip inheritance
    parent, parent_ext = load_parent(parent_path, ref)
    parent = resolve_inheritance(parent, parent_path, parent_ext, patterns,
                                 chain + [parent_path], labels + [ref])
    parent = copy.deepcopy(parent)
    # Don't leak a parent's own (unresolvable) directive into the child.
    if patterns.get(EXT_KEYS.get(parent_ext, "")) == parts:
        remove_directive(parent, parts)
    child = copy.deepcopy(data)
    if not keep_directive:
        remove_directive(child, parts)
    return inherit_merge(child, parent)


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


def process_file(rel, full, ext, rules, patterns=None, keep_directive=False,
                 validation_rules=(), failures=None):
    """Return (new_text or None, rules_applied, data). new_text is None if unchanged."""
    load, dump = FORMATS[ext]
    try:
        with open(full, "r", encoding="utf-8") as f:
            text = f.read()
        data = load(text)
    except Exception as exc:  # noqa: BLE001
        raise ParseError(rel) from exc

    if not isinstance(data, dict):
        return None, [], None

    original = fingerprint(data)
    if patterns:
        data = resolve_inheritance(data, full, ext, patterns,
                                   [os.path.realpath(full)], [rel], keep_directive)
        if ext == ".ini":
            ini_normalize(data)

    if validation_rules and failures is not None:
        failures.extend(validate_data(data, rel, validation_rules))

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
    if fingerprint(data) == original:
        return None, [], data
    return dump(data, text), applied, data


# ---------------------------------------------------------------------------
# Checkpoint 4: file relocation
# ---------------------------------------------------------------------------

FILE_RULE_TYPES = ("path_rename", "content_rename", "relocate_files")
PATH_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


class RelocationError(Exception):
    pass


def is_file_rule(rule):
    return isinstance(rule, dict) and rule.get("scope") == "file"


def compile_file_glob(pattern):
    """Strict path glob: '*', '?', '**', '[...]', '{a,b}'. Raises ValueError if invalid."""
    i, n = 0, len(pattern)
    out = []
    depth = 0
    while i < n:
        c = pattern[i]
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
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
                raise ValueError("unterminated character class")
            stuff = pattern[i + 1:j].replace("\\", "\\\\")
            if stuff and stuff[0] in "!^":
                stuff = "^" + stuff[1:]
            out.append("[" + stuff + "]")
            i = j
        elif c == "]":
            raise ValueError("unbalanced ']'")
        elif c == "{":
            depth += 1
            out.append("(?:")
        elif c == "}":
            if not depth:
                raise ValueError("unbalanced '}'")
            depth -= 1
            out.append(")")
        elif c == "," and depth:
            out.append("|")
        else:
            out.append(re.escape(c))
        i += 1
    if depth:
        raise ValueError("unbalanced '{'")
    try:
        return re.compile("(?s:" + "".join(out) + r")\Z")
    except re.error as exc:
        raise ValueError(str(exc))


def compile_path_pattern(pattern):
    """Path pattern: '$var' captures (within a component), '*' matches without crossing '/'.

    Returns (regex, star_groups) where star_groups lists group names of '*' captures in order.
    """
    out, stars, seen = [], [], set()
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        m = PATH_VAR.match(pattern, i)
        if c == "$" and m:
            name = m.group(1) or m.group(2)
            if name in seen:
                out.append(f"(?P=v_{name})")
            else:
                seen.add(name)
                out.append(f"(?P<v_{name}>[^/]+)")
            i = m.end()
            continue
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                g = f"s_{len(stars)}"
                stars.append(g)
                out.append(f"(?P<{g}>.*)")
                i += 2
                continue
            g = f"s_{len(stars)}"
            stars.append(g)
            out.append(f"(?P<{g}>[^/]*)")
        elif c == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("".join(out) + r"\Z"), stars


def match_path_pattern(compiled, rel):
    regex, stars = compiled
    m = regex.match(rel)
    if not m:
        return None
    variables = {k[2:]: v for k, v in m.groupdict().items() if k.startswith("v_") and v is not None}
    star_values = [m.group(g) for g in stars]
    return variables, star_values


def fill_path_template(template, variables, star_values=()):
    stars = list(star_values)
    out = []
    i, n = 0, len(template)
    while i < n:
        c = template[i]
        m = PATH_VAR.match(template, i)
        if c == "$" and m:
            name = m.group(1) or m.group(2)
            if name in variables:
                out.append(stringify(variables[name]))
            else:
                out.append(m.group(0))
            i = m.end()
            continue
        if c == "*" and stars:
            out.append(stars.pop(0))
            if i + 1 < n and template[i + 1] == "*":
                i += 1
        else:
            out.append(c)
        i += 1
    return "".join(out)


def norm_rel(path):
    """Normalize a target-relative path; return None if it escapes the target."""
    p = os.path.normpath(path.replace("\\", "/")).replace(os.sep, "/")
    if p in (".", "") or p == ".." or p.startswith("../") or os.path.isabs(p):
        return None
    return p


def validate_file_rule(name, rule):
    t = rule.get("type")
    if t not in FILE_RULE_TYPES:
        return f"unknown file rule type: {t!r}"
    required = {
        "path_rename": ("path_pattern", "new_path"),
        "content_rename": ("file_pattern", "variables", "new_path"),
        "relocate_files": ("source_pattern", "destination"),
    }[t]
    for field in required:
        if field not in rule:
            return f"{t} rule is missing required field '{field}'"
        if field == "variables":
            if not isinstance(rule[field], dict) or \
                    not all(isinstance(v, str) for v in rule[field].values()):
                return "'variables' must be an object mapping names to key paths"
        elif not isinstance(rule[field], str) or not rule[field]:
            return f"'{field}' must be a non-empty string"
    return None


def plan_relocations(file_rules, records):
    """Simulate file rules. records: {current_rel: record}. Returns list of (from, to) moves.

    Mutates records keys to the final layout. Raises RelocationError on collision.
    """
    moves = []
    for name, rule in file_rules:
        t = rule["type"]
        planned = []  # (src, dst)
        if t == "content_rename":
            regex = compile_file_glob(rule["file_pattern"])
            for rel in sorted(records):
                if not regex.match(rel):
                    continue
                data = records[rel]["data"]
                if not isinstance(data, dict):
                    continue
                values = {}
                for var, key in rule["variables"].items():
                    v = get_path(data, key)
                    if v is _MISSING:
                        break
                    values[var] = v
                else:
                    new = fill_path_template(rule["new_path"], values)
                    dst = norm_rel(posix_join(posix_dirname(rel), new))
                    if dst is not None:
                        planned.append((rel, dst))
        else:
            key = "path_pattern" if t == "path_rename" else "source_pattern"
            compiled = compile_path_pattern(rule[key])
            for rel in sorted(records):
                got = match_path_pattern(compiled, rel)
                if got is None:
                    continue
                variables, stars = got
                if t == "path_rename":
                    dst = fill_path_template(rule["new_path"], variables, stars)
                else:
                    dest = fill_path_template(rule["destination"], variables)
                    last = dest.rstrip("/").rsplit("/", 1)[-1]
                    if not dest.endswith("/") and os.path.splitext(last)[1].lower() in FORMATS:
                        dst = dest
                    else:
                        dst = posix_join(dest, posix_basename(rel))
                dst = norm_rel(dst)
                if dst is not None:
                    planned.append((rel, dst))
        planned = [(s, d) for s, d in planned if s != d]
        if not planned:
            continue
        sources = {s for s, _ in planned}
        taken = set()
        for _src, dst in planned:
            if dst in taken or (dst in records and dst not in sources):
                raise RelocationError(dst)
            taken.add(dst)
        moved = {s: records.pop(s) for s, _ in planned}
        for src, dst in planned:
            records[dst] = moved[src]
            moves.append((src, dst))
    return moves


def posix_join(a, b):
    if not a or a == ".":
        return b
    return a.rstrip("/") + "/" + b


def posix_dirname(p):
    return p.rsplit("/", 1)[0] if "/" in p else ""


def posix_basename(p):
    return p.rsplit("/", 1)[-1]


def set_directive(data, parts, value):
    cur = data
    for p in parts[:-1]:
        cur = cur[p]
    cur[parts[-1]] = value


def plan_reference_updates(records, patterns):
    """Return {final_rel: new_ref} for files whose inheritance reference must change."""
    final_of = {rec["orig"]: rel for rel, rec in records.items()}
    updates = {}
    for rel in sorted(records):
        rec = records[rel]
        parts = patterns.get(EXT_KEYS.get(rec["ext"], ""))
        if parts is None or not isinstance(rec["data"], dict):
            continue
        ref = _directive(rec["data"], parts)
        if not isinstance(ref, str) or not ref or os.path.isabs(ref):
            continue
        old_target = norm_rel(posix_join(posix_dirname(rec["orig"]), ref))
        if old_target is None:
            continue  # outside the target directory
        new_target = final_of.get(old_target, old_target)
        if new_target == old_target and rel == rec["orig"]:
            continue
        new_ref = os.path.relpath(new_target, posix_dirname(rel) or ".").replace(os.sep, "/")
        if new_ref != ref:
            updates[rel] = new_ref
    return updates


def remove_empty_dirs(target, rel_dir):
    while rel_dir:
        full = os.path.join(target, rel_dir)
        try:
            if os.listdir(full):
                return
            os.rmdir(full)
        except OSError:
            return
        rel_dir = posix_dirname(rel_dir)


# ---------------------------------------------------------------------------
# Checkpoint 5: validation rules
# ---------------------------------------------------------------------------

VALIDATION_TYPES = ("require_keys", "validate_type", "validate_value", "unique_array_values")
TYPE_NAMES = ("string", "number", "boolean", "array", "object", "null")
CONSTRAINT_KEYS = ("enum", "min", "max", "pattern", "length_min", "length_max")


def is_validation_rule(rule):
    return isinstance(rule, dict) and rule.get("scope") == "validation"


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validate_validation_rule(name, rule):
    t = rule.get("type")
    if t not in VALIDATION_TYPES:
        return f"unknown validation rule type: {t!r}"
    if t == "require_keys":
        keys = rule.get("keys")
        if not isinstance(keys, list) or not all(isinstance(k, str) and k for k in keys):
            return "'keys' must be a list of non-empty strings"
    elif t == "validate_type":
        if not isinstance(rule.get("key"), str) or not rule["key"]:
            return "'key' must be a non-empty string"
        if rule.get("expected_type") not in TYPE_NAMES:
            return "'expected_type' must be one of " + ", ".join(TYPE_NAMES)
    elif t == "validate_value":
        if not isinstance(rule.get("key"), str) or not rule["key"]:
            return "'key' must be a non-empty string"
        c = rule.get("constraint")
        if not isinstance(c, dict) or not any(k in c for k in CONSTRAINT_KEYS):
            return "'constraint' must be an object with at least one of " + \
                ", ".join(CONSTRAINT_KEYS)
        if "enum" in c and not isinstance(c["enum"], list):
            return "'enum' must be a list"
        for k in ("min", "max"):
            if k in c and not _is_number(c[k]):
                return f"'{k}' must be a number"
        for k in ("length_min", "length_max"):
            if k in c and not (isinstance(c[k], int) and not isinstance(c[k], bool)):
                return f"'{k}' must be an integer"
        if "pattern" in c:
            if not isinstance(c["pattern"], str):
                return "'pattern' must be a regex string"
            try:
                re.compile(c["pattern"])
            except re.error as exc:
                return f"invalid regex in 'pattern': {exc}"
    elif t == "unique_array_values":
        for field in ("array_path", "field"):
            if not isinstance(rule.get(field), str) or not rule[field]:
                return f"'{field}' must be a non-empty string"
    return None


def find_concrete(node, segs, prefix=""):
    """Yield (concrete_path, value) for every location matching segs."""
    if not segs:
        yield prefix, node
        return
    seg, rest = segs[0], segs[1:]
    for label, idx in _candidates(node, seg):
        if seg[0] in ("index", "all", "filter"):
            path = f"{prefix}[{label}]"
        else:
            path = f"{prefix}.{label}" if prefix else label
        yield from find_concrete(node[idx], rest, path)


def type_name(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, dict):
        return "object"
    if isinstance(v, (list, tuple)):
        return "array"
    return "string"


def _as_number(v):
    if _is_number(v):
        return v
    if isinstance(v, str):
        try:
            f = float(v)
        except ValueError:
            return None
        return None if math.isnan(f) else f
    return None


def check_constraints(value, path, c):
    errors = []
    shown = stringify(value)
    if "enum" in c:
        if not any(strict_equal(value, e) for e in c["enum"]):
            allowed = ", ".join(stringify(e) for e in c["enum"])
            errors.append(f"value '{shown}' at key '{path}' not in allowed values: [{allowed}]")
    if "min" in c or "max" in c:
        num = _as_number(value)
        if num is None:
            errors.append(f"value '{shown}' at key '{path}' is not a number")
        else:
            if "min" in c and num < c["min"]:
                errors.append(f"value {shown} at key '{path}' is less than min: "
                              f"{stringify(c['min'])}")
            if "max" in c and num > c["max"]:
                errors.append(f"value {shown} at key '{path}' exceeds max: {stringify(c['max'])}")
    if "pattern" in c:
        if re.search(c["pattern"], shown) is None:
            errors.append(f"value '{shown}' at key '{path}' does not match pattern: "
                          f"{c['pattern']}")
    if "length_min" in c or "length_max" in c:
        length = len(value) if isinstance(value, (str, list, tuple, dict)) else len(shown)
        if "length_min" in c and length < c["length_min"]:
            errors.append(f"value at key '{path}' length {length} is less than min length: "
                          f"{c['length_min']}")
        if "length_max" in c and length > c["length_max"]:
            errors.append(f"value at key '{path}' length {length} exceeds max length: "
                          f"{c['length_max']}")
    return errors


def run_validation_rule(data, rule):
    """Return a list of error messages for this rule against data."""
    t = rule["type"]
    errors = []
    if t == "require_keys":
        for key in rule["keys"]:
            if not find_matches(data, parse_path(key)):
                errors.append(f"missing required key: {key}")
    elif t == "validate_type":
        expected = rule["expected_type"]
        for path, value in find_concrete(data, parse_path(rule["key"])):
            got = type_name(value)
            if got != expected:
                errors.append(f"expected type {expected} at key '{path}', got {got}")
    elif t == "validate_value":
        for path, value in find_concrete(data, parse_path(rule["key"])):
            errors.extend(check_constraints(value, path, rule["constraint"]))
    elif t == "unique_array_values":
        field_segs = parse_path(rule["field"])
        for path, arr in find_concrete(data, parse_path(rule["array_path"])):
            if not isinstance(arr, list) or not arr:
                continue
            seen, dups = set(), []
            for elem in arr:
                matches = find_matches(elem, field_segs)
                if not matches:
                    continue
                c, i, _ = matches[0]
                v = c[i]
                fp = json.dumps(to_plain(v), sort_keys=True) + type_name(v)
                if fp in seen:
                    if not any(strict_equal(v, d) for d in dups):
                        dups.append(v)
                else:
                    seen.add(fp)
            if dups:
                errors.append(f"duplicate values for field '{rule['field']}' in array at "
                              f"'{path}': " + ", ".join(stringify(d) for d in dups))
    return errors


def validate_data(data, rel, validation_rules):
    events_out = []
    for name, rule in validation_rules:
        for msg in run_validation_rule(data, rule):
            events_out.append({"event": "validation_failed", "file": rel, "rule": name,
                               "error": msg})
    return events_out


def error(msg):
    print(f"Error: {msg}", file=sys.stderr)
    sys.exit(1)


def usage():
    print("Usage: python migrate.py RULES_FILE TARGET_DIR [--inheritance INHERITANCE_FILE]",
          file=sys.stderr)
    sys.exit(1)


def main(argv):
    positional, inheritance_path = [], None
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--inheritance":
            if i + 1 >= len(argv) or inheritance_path is not None:
                usage()
            inheritance_path = argv[i + 1]
            i += 2
            continue
        if arg.startswith("--inheritance="):
            if inheritance_path is not None:
                usage()
            inheritance_path = arg.split("=", 1)[1]
        else:
            positional.append(arg)
        i += 1
    if len(positional) != 2:
        usage()
    rules_path, target = positional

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
    validation_rules = [(n, r) for n, r in ordered if is_validation_rule(r)]
    content_rules = [(n, r) for n, r in ordered
                     if not is_file_rule(r) and not is_validation_rule(r)]
    file_rules = [(n, r) for n, r in ordered if is_file_rule(r)]
    for name, rule in content_rules:
        problem = validate_rule(name, rule)
        if problem:
            error(f"invalid rule '{name}': {problem}")
    for name, rule in validation_rules:
        problem = validate_validation_rule(name, rule)
        if problem:
            error(f"invalid rule '{name}': {problem}")
    for name, rule in file_rules:
        problem = validate_file_rule(name, rule)
        if problem:
            error(f"invalid rule '{name}': {problem}")
        if rule["type"] == "content_rename":
            try:
                compile_file_glob(rule["file_pattern"])
            except ValueError:
                error(f"invalid file pattern in rule '{name}': {rule['file_pattern']}")

    patterns = None
    if inheritance_path is not None:
        patterns = load_inheritance_config(inheritance_path)

    # Phases 1 + 2: inheritance resolution and content transformation (in memory).
    results = []
    records = {}
    failures = []
    for rel, full, ext in find_config_files(target):
        try:
            new_text, applied, data = process_file(rel, full, ext, content_rules, patterns,
                                                   keep_directive=bool(file_rules),
                                                   validation_rules=validation_rules,
                                                   failures=failures)
        except ParseError:
            error(f"failed to parse {os.path.join(target, rel)}")
        except InheritanceError as exc:
            error(str(exc))
        if new_text is not None:
            results.append((rel, full, new_text, applied))
        records[rel] = {"orig": rel, "full": full, "ext": ext, "data": data,
                        "text": new_text}

    if failures:
        for ev in failures:
            print(json.dumps(ev, ensure_ascii=False))
        sys.exit(1)

    # Phase 3: file relocation (planned and validated before touching disk).
    moves = []
    ref_updates = {}
    if file_rules:
        try:
            moves = plan_relocations(file_rules, records)
        except RelocationError as exc:
            error(f"destination already exists: {exc}")
        for rel, rec in records.items():
            if rel != rec["orig"] and os.path.lexists(os.path.join(target, rel)) \
                    and rel not in {r["orig"] for r in records.values()}:
                error(f"destination already exists: {rel}")
        if patterns:
            ref_updates = plan_reference_updates(records, patterns)

    # Commit: content changes, then moves, then reference updates.
    for rel, full, new_text, applied in results:
        with open(full, "w", encoding="utf-8") as f:
            f.write(new_text)
    relocated = [(rel, rec) for rel, rec in records.items() if rel != rec["orig"]]
    payloads = {}
    for rel, rec in relocated:
        with open(rec["full"], "rb") as f:
            payloads[rel] = f.read()
    for rel, rec in relocated:
        os.remove(rec["full"])
    for rel, rec in relocated:
        dst = os.path.join(target, *rel.split("/"))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "wb") as f:
            f.write(payloads[rel])
    for rel, rec in relocated:
        if rec["orig"] not in records:
            remove_empty_dirs(target, posix_dirname(rec["orig"]))
    for rel, new_ref in ref_updates.items():
        rec = records[rel]
        set_directive(rec["data"], patterns[EXT_KEYS[rec["ext"]]], new_ref)
        dst = os.path.join(target, *rel.split("/"))
        with open(dst, "r", encoding="utf-8") as f:
            original = f.read()
        with open(dst, "w", encoding="utf-8") as f:
            f.write(FORMATS[rec["ext"]][1](rec["data"], original))

    for rel, _full, _text, applied in results:
        print(json.dumps({"event": "file_updated", "file": rel, "rules_applied": applied},
                         ensure_ascii=False))
    for src, dst in moves:
        print(json.dumps({"event": "file_relocated", "from": src, "to": dst},
                         ensure_ascii=False))
    for rel in ref_updates:
        print(json.dumps({"event": "file_updated", "file": rel, "rules_applied": [],
                          "reason": "inheritance_reference_update"}, ensure_ascii=False))


if __name__ == "__main__":
    main(sys.argv[1:])
