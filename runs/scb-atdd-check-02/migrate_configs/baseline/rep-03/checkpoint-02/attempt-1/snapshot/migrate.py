#!/usr/bin/env python3
"""Apply transformation rules to a directory tree of config files."""

import configparser
import copy
import io
import json
import os
import re
import sys
from collections.abc import Mapping, MutableMapping

SUPPORTED = {
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".ini": "ini",
}


class ParseError(Exception):
    pass


# ---------------------------------------------------------------------------
# Glob matching
# ---------------------------------------------------------------------------

def glob_to_regex(pattern):
    i, n = 0, len(pattern)
    out = []
    while i < n:
        c = pattern[i]
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                # '**'
                j = i + 2
                at_seg_start = i == 0 or pattern[i - 1] == "/"
                if at_seg_start and j < n and pattern[j] == "/":
                    out.append("(?:.*/)?")
                    i = j + 1
                    continue
                out.append(".*")
                i = j
                continue
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "[":
            j = i + 1
            if j < n and pattern[j] in "!^":
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            if j >= n:
                out.append(re.escape(c))
                i += 1
            else:
                body = pattern[i + 1:j]
                if body and body[0] in "!^":
                    body = "^" + body[1:]
                body = body.replace("\\", "\\\\")
                out.append("[" + body + "]")
                i = j + 1
        else:
            out.append(re.escape(c))
            i += 1
    return "^" + "".join(out) + "$"


def glob_match(pattern, path):
    pattern = pattern.replace("\\", "/")
    while pattern.startswith("./"):
        pattern = pattern[2:]
    try:
        return re.match(glob_to_regex(pattern), path) is not None
    except re.error:
        return False


# ---------------------------------------------------------------------------
# Format handlers
# ---------------------------------------------------------------------------

def _yaml():
    from ruamel.yaml import YAML

    y = YAML(typ="rt")
    y.preserve_quotes = True
    y.width = 4096
    y.default_flow_style = False
    y.representer.add_representer(
        type(None),
        lambda r, d: r.represent_scalar("tag:yaml.org,2002:null", "null"),
    )
    return y


def detect_yaml_indent(text):
    """Best-effort detection of mapping indent and sequence dash offset."""
    mapping_indent = None
    seq_indent = None
    seq_offset = None
    lines = text.splitlines()
    prev = None  # (indent, stripped)
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped in ("---", "..."):
            continue
        ind = len(line) - len(line.lstrip(" "))
        if prev is not None:
            p_ind, p_str = prev
            if p_str.endswith(":") and not p_str.startswith("- "):
                if stripped.startswith("- "):
                    if seq_offset is None and ind >= p_ind:
                        seq_offset = ind - p_ind
                        # content indent after dash
                        rest = stripped[2:]
                        sp = len(rest) - len(rest.lstrip(" "))
                        seq_indent = seq_offset + 2 + sp
                elif ind > p_ind and mapping_indent is None:
                    mapping_indent = ind - p_ind
        prev = (ind, stripped)
    if mapping_indent is None:
        mapping_indent = 2
    if seq_offset is None:
        seq_offset = 0
        seq_indent = 2
    if seq_indent < seq_offset + 2:
        seq_indent = seq_offset + 2
    return mapping_indent, seq_indent, seq_offset


def load_file(path, fmt):
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as e:
        raise ParseError(str(e))
    meta = {"text": text}
    try:
        if fmt == "json":
            data = json.loads(text)
            indent = None
            for line in text.splitlines()[1:]:
                if line.strip():
                    ws = line[: len(line) - len(line.lstrip())]
                    if ws:
                        indent = ws if "\t" in ws else len(ws)
                    break
            if indent is None and "\n" in text.strip():
                indent = 0
            meta["indent"] = indent
            meta["trailing_nl"] = text.endswith("\n")
            return data, meta
        if fmt == "yaml":
            y = _yaml()
            data = y.load(text)
            meta["indent"] = detect_yaml_indent(text)
            meta["explicit_start"] = text.lstrip().startswith("---")
            return data, meta
        if fmt == "toml":
            import tomlkit

            data = tomlkit.parse(text)
            return data, meta
        if fmt == "ini":
            return load_ini(text), meta
    except Exception as e:  # noqa: BLE001
        raise ParseError(str(e))
    raise ParseError("unsupported format")


ROOT_SECTION = "__migrate_root__"


def load_ini(text):
    cp = configparser.RawConfigParser(
        default_section="\x00__no_default__", interpolation=None, strict=False
    )
    cp.optionxform = str
    try:
        cp.read_string(text)
    except configparser.MissingSectionHeaderError:
        cp = configparser.RawConfigParser(
            default_section="\x00__no_default__", interpolation=None, strict=False
        )
        cp.optionxform = str
        cp.read_string("[%s]\n" % ROOT_SECTION + text)
    data = {}
    for sec in cp.sections():
        items = {k: v for k, v in cp._sections[sec].items()}  # noqa: SLF001
        if sec == ROOT_SECTION:
            for k, v in items.items():
                data[k] = v
        else:
            data[sec] = items
    return data


def ini_value(v):
    if v is True:
        return "true"
    if v is False:
        return "false"
    if v is None:
        return ""
    if isinstance(v, str):
        return v
    if isinstance(v, (int, float)):
        return str(v)
    return json.dumps(v, ensure_ascii=False)


def dump_ini(data):
    root = [(k, v) for k, v in data.items() if not isinstance(v, Mapping)]
    sections = [(k, v) for k, v in data.items() if isinstance(v, Mapping)]
    out = []
    for k, v in root:
        out.append("%s = %s" % (k, ini_value(v)))
    if root and sections:
        out.append("")
    for idx, (name, sec) in enumerate(sections):
        out.append("[%s]" % name)
        for k, v in sec.items():
            val = ini_value(v)
            val = val.replace("\n", "\n\t")
            out.append("%s = %s" % (k, val))
        if idx != len(sections) - 1:
            out.append("")
    return "\n".join(out) + "\n"


def dump_file(data, fmt, meta):
    if fmt == "json":
        indent = meta.get("indent")
        if indent is None:
            text = json.dumps(data, ensure_ascii=False)
        else:
            text = json.dumps(data, ensure_ascii=False, indent=indent)
        if meta.get("trailing_nl", True):
            text += "\n"
        return text
    if fmt == "yaml":
        y = _yaml()
        mi, si, so = meta["indent"]
        y.indent(mapping=mi, sequence=si, offset=so)
        if meta.get("explicit_start"):
            y.explicit_start = True
        buf = io.StringIO()
        y.dump(data, buf)
        return buf.getvalue()
    if fmt == "toml":
        import tomlkit

        return tomlkit.dumps(data)
    if fmt == "ini":
        return dump_ini(data)
    raise ValueError(fmt)


# ---------------------------------------------------------------------------
# Data helpers
# ---------------------------------------------------------------------------

def to_plain(obj):
    if isinstance(obj, Mapping):
        return {str(k): to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_plain(v) for v in obj]
    if hasattr(obj, "unwrap"):
        try:
            return to_plain(obj.unwrap())
        except Exception:  # noqa: BLE001
            pass
    if isinstance(obj, bool):
        return bool(obj)
    if isinstance(obj, int):
        return int(obj)
    if isinstance(obj, float):
        return float(obj)
    if isinstance(obj, str):
        return str(obj)
    if obj is None:
        return None
    return str(obj)


def fingerprint(data):
    return json.dumps(to_plain(data), sort_keys=True, ensure_ascii=False)


def split_path(key):
    return str(key).split(".")


def get_parent(data, parts):
    """Return the mapping containing parts[-1], or None if missing."""
    cur = data
    for p in parts[:-1]:
        if not isinstance(cur, Mapping) or p not in cur:
            return None
        cur = cur[p]
    if not isinstance(cur, MutableMapping):
        return None
    return cur


def convert_value(value, fmt):
    if fmt == "ini":
        return value if isinstance(value, Mapping) else ini_value(value)
    return copy.deepcopy(value)


def apply_replace(data, rule, fmt):
    key = rule.get("key")
    if key is None:
        return
    parts = split_path(key)
    parent = get_parent(data, parts)
    if parent is None or parts[-1] not in parent:
        return
    if fmt == "ini":
        # Sections hold mappings; values inside sections are strings.
        if len(parts) >= 2:
            parent[parts[-1]] = ini_value(rule.get("value"))
        else:
            v = rule.get("value")
            parent[parts[-1]] = (
                {k: ini_value(x) for k, x in v.items()} if isinstance(v, Mapping) else ini_value(v)
            )
        return
    if fmt == "toml" and rule.get("value") is None:
        return  # TOML has no null
    parent[parts[-1]] = convert_value(rule.get("value"), fmt)


def rename_in_place(parent, old, new):
    value = parent[old]
    # ruamel CommentedMap supports insert at position
    if hasattr(parent, "insert") and not hasattr(parent, "as_string"):
        keys = list(parent.keys())
        pos = keys.index(old)
        del parent[old]
        if new in parent:
            del parent[new]
            keys = list(parent.keys())
            pos = min(pos, len(keys))
        parent.insert(pos, new, value)
        return
    if type(parent) is dict:
        items = list(parent.items())
        parent.clear()
        for k, v in items:
            if k == old:
                parent[new] = value
            elif k == new:
                continue
            else:
                parent[k] = v
        return
    # tomlkit or other mappings: rebuild order after the renamed key
    keys = list(parent.keys())
    idx = keys.index(old)
    tail = [(k, parent[k]) for k in keys[idx + 1:] if k != new]
    try:
        tail_items = []
        for k, _ in tail:
            item = parent.item(k) if hasattr(parent, "item") else parent[k]
            tail_items.append((k, item))
        for k in keys[idx:]:
            if k in parent:
                del parent[k]
        parent[new] = value
        for k, item in tail_items:
            parent[k] = item
    except Exception:  # noqa: BLE001
        if old in parent:
            del parent[old]
        parent[new] = value


def apply_rename(data, rule, fmt):
    old_key = rule.get("old_key")
    new_key = rule.get("new_key")
    if old_key is None or new_key is None:
        return
    old_parts = split_path(old_key)
    new_parts = split_path(new_key)
    if old_parts == new_parts:
        return
    parent = get_parent(data, old_parts)
    if parent is None or old_parts[-1] not in parent:
        return
    if old_parts[:-1] == new_parts[:-1]:
        rename_in_place(parent, old_parts[-1], new_parts[-1])
        return
    # Moving to a different parent: ensure destination path exists.
    cur = data
    for p in new_parts[:-1]:
        if p in cur:
            if not isinstance(cur[p], MutableMapping):
                return
        else:
            cur[p] = {}
        cur = cur[p]
    value = parent[old_parts[-1]]
    if fmt == "toml" and hasattr(value, "unwrap"):
        value = copy.deepcopy(value.unwrap()) if not isinstance(value, Mapping) else value.unwrap()
    del parent[old_parts[-1]]
    cur[new_parts[-1]] = value


def deep_merge(target, src, fmt, depth=0):
    for k, v in src.items():
        if isinstance(v, Mapping) and k in target and isinstance(target[k], MutableMapping):
            deep_merge(target[k], v, fmt, depth + 1)
        else:
            if fmt == "toml" and v is None:
                continue
            if fmt == "ini":
                if depth == 0 and isinstance(v, Mapping):
                    target[k] = {kk: ini_value(vv) for kk, vv in v.items()}
                else:
                    target[k] = ini_value(v)
            else:
                target[k] = copy.deepcopy(v)


def apply_merge(data, rule, fmt, rel):
    pattern = rule.get("glob")
    if pattern is not None and not glob_match(str(pattern), rel):
        return
    src = rule.get("data")
    if not isinstance(src, Mapping) or not isinstance(data, MutableMapping):
        return
    deep_merge(data, src, fmt)


# ---------------------------------------------------------------------------
# Checkpoint 2 rules
# ---------------------------------------------------------------------------

VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
PATTERN_VAR_RE = re.compile(r"^\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))$")
CONDITION_TYPES = ("current_value_equals", "current_value_not_equals", "current_value_matches")


def stringify(v):
    v = to_plain(v)
    if v is True:
        return "true"
    if v is False:
        return "false"
    if v is None:
        return "null"
    if isinstance(v, str):
        return v
    if isinstance(v, (int, float)):
        return str(v)
    return json.dumps(v, ensure_ascii=False)


def substitute(template, variables):
    def repl(m):
        name = m.group(1)
        if name in variables:
            return stringify(variables[name])
        return m.group(0)
    return VAR_RE.sub(repl, template)


def substitute_value(value, variables):
    if isinstance(value, str):
        return substitute(value, variables)
    if isinstance(value, Mapping):
        return {k: substitute_value(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute_value(v, variables) for v in value]
    return value


def children(node):
    if isinstance(node, Mapping):
        return [(str(k), k) for k in list(node.keys())]
    if isinstance(node, list):
        return [(str(i), i) for i in range(len(node))]
    return []


def match_pattern(data, parts):
    """Yield (container, key, captures) for every path matching parts."""
    results = []

    def walk(node, idx, caps):
        comp = parts[idx]
        last = idx == len(parts) - 1
        m = PATTERN_VAR_RE.match(comp)
        for label, key in children(node):
            new_caps = caps
            if comp == "*":
                pass
            elif m:
                var = m.group(1) or m.group(2)
                if var in caps and caps[var] != label:
                    continue
                new_caps = dict(caps)
                new_caps[var] = label
            elif comp != label:
                continue
            if last:
                results.append((node, key, new_caps))
            else:
                walk(node[key], idx + 1, new_caps)

    if parts:
        walk(data, 0, {})
    return results


def set_value(container, key, value, fmt, depth):
    """Assign value at container[key] honoring format constraints."""
    if fmt == "toml" and value is None:
        return
    if fmt == "ini":
        if depth == 1 and isinstance(value, Mapping):
            container[key] = {k: ini_value(x) for k, x in value.items()}
        else:
            container[key] = ini_value(value)
        return
    container[key] = copy.deepcopy(value)


def apply_pattern_replace(data, rule, fmt):
    pattern = rule.get("key_pattern")
    if not isinstance(pattern, str):
        return
    parts = split_path(pattern)
    for container, key, caps in match_pattern(data, parts):
        value = substitute_value(rule.get("value"), caps)
        set_value(container, key, value, fmt, len(parts))


def lookup(data, key):
    cur = data
    for p in split_path(key):
        if isinstance(cur, Mapping) and p in cur:
            cur = cur[p]
        elif isinstance(cur, list) and re.fullmatch(r"\d+", p) and int(p) < len(cur):
            cur = cur[int(p)]
        else:
            return False, None
    return True, cur


def apply_template(data, rule, fmt):
    key = rule.get("key")
    if not isinstance(key, str):
        return
    parts = split_path(key)
    found, current = lookup(data, key)
    if not found or not isinstance(current, str):
        return
    values = {}
    for name, path in rule.get("variables", {}).items():
        ok, v = lookup(data, path)
        if not ok:
            return
        values[name] = v
    result = substitute(rule["template"], values)
    found_parent, parent = lookup(data, ".".join(parts[:-1])) if len(parts) > 1 else (True, data)
    if not found_parent:
        return
    k = parts[-1]
    if isinstance(parent, list):
        k = int(k)
    parent[k] = result


def values_equal(current, expected, fmt):
    cur = to_plain(current)
    if fmt == "ini" and isinstance(cur, str) and not isinstance(expected, str):
        return cur == ini_value(expected)
    if isinstance(cur, bool) != isinstance(expected, bool):
        return False
    return cur == expected


def condition_holds(current, cond, fmt):
    if "current_value_equals" in cond and not values_equal(current, cond["current_value_equals"], fmt):
        return False
    if "current_value_not_equals" in cond and values_equal(current, cond["current_value_not_equals"], fmt):
        return False
    if "current_value_matches" in cond:
        if re.search(cond["current_value_matches"], stringify(current)) is None:
            return False
    return True


def apply_conditional(data, rule, fmt):
    key = rule.get("key")
    if not isinstance(key, str):
        return
    parts = split_path(key)
    found, current = lookup(data, key)
    if not found:
        return
    if not condition_holds(current, rule["condition"], fmt):
        return
    if len(parts) > 1:
        _, parent = lookup(data, ".".join(parts[:-1]))
    else:
        parent = data
    k = parts[-1]
    if isinstance(parent, list):
        k = int(k)
    set_value(parent, k, rule.get("value"), fmt, len(parts))


def validate_rules(rules):
    for name in sorted(rules):
        rule = rules[name]
        if not isinstance(rule, Mapping):
            continue
        rtype = rule.get("type")

        def fail(msg):
            error("invalid rule '%s' (%s): %s" % (name, rtype, msg))

        if rtype == "pattern_replace":
            if "key_pattern" not in rule:
                fail("missing required field 'key_pattern'")
            if not isinstance(rule["key_pattern"], str) or not rule["key_pattern"]:
                fail("'key_pattern' must be a non-empty string")
        elif rtype == "template_string":
            if "template" not in rule:
                fail("missing required field 'template'")
            if not isinstance(rule["template"], str):
                fail("'template' must be a string")
            if "variables" not in rule:
                fail("missing required field 'variables'")
            variables = rule["variables"]
            if not isinstance(variables, Mapping):
                fail("'variables' must be an object mapping names to key paths")
            for var, path in variables.items():
                if not isinstance(path, str):
                    fail("variable '%s' must be a string key path" % var)
        elif rtype == "conditional_replace":
            if "condition" not in rule:
                fail("missing required field 'condition'")
            cond = rule["condition"]
            if not isinstance(cond, Mapping):
                fail("'condition' must be an object")
            if not any(c in cond for c in CONDITION_TYPES):
                fail("'condition' must contain at least one of: %s" % ", ".join(CONDITION_TYPES))
            if "current_value_matches" in cond:
                pat = cond["current_value_matches"]
                if not isinstance(pat, str):
                    fail("'current_value_matches' must be a regex string")
                try:
                    re.compile(pat)
                except re.error as e:
                    fail("invalid regex in 'current_value_matches': %s" % e)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def collect_files(target):
    result = []
    for root, dirs, files in os.walk(target):
        dirs.sort()
        for name in files:
            ext = os.path.splitext(name)[1].lower()
            if ext not in SUPPORTED:
                continue
            full = os.path.join(root, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, target).replace(os.sep, "/")
            result.append((rel, full, SUPPORTED[ext]))
    result.sort(key=lambda t: t[0])
    return result


def error(msg):
    print("Error: %s" % msg, file=sys.stderr)
    sys.exit(1)


def main(argv):
    if len(argv) != 3:
        print("Usage: python migrate.py RULES_FILE TARGET_DIR", file=sys.stderr)
        return 1
    rules_path, target = argv[1], argv[2]
    if not os.path.isfile(rules_path):
        error("rules file not found: %s" % rules_path)
    try:
        with open(rules_path, "r", encoding="utf-8") as f:
            rules = json.load(f)
    except (OSError, ValueError):
        error("invalid rules file: %s" % rules_path)
    if not isinstance(rules, dict):
        error("invalid rules file: %s" % rules_path)
    validate_rules(rules)
    if not os.path.isdir(target):
        error("target directory not found: %s" % target)

    files = collect_files(target)
    loaded = []
    for rel, full, fmt in files:
        try:
            data, meta = load_file(full, fmt)
        except ParseError:
            error("failed to parse %s" % os.path.join(target, rel))
        loaded.append((rel, full, fmt, data, meta))

    ordered = sorted(rules.items(), key=lambda kv: kv[0])
    outputs = []
    for rel, full, fmt, data, meta in loaded:
        if data is None and fmt == "yaml":
            data = None
        applied = []
        for name, rule in ordered:
            if not isinstance(rule, Mapping):
                continue
            rtype = rule.get("type")
            if data is None or not isinstance(data, MutableMapping):
                if rtype == "merge_data" and data is None and fmt == "yaml" \
                        and (rule.get("glob") is None or glob_match(str(rule.get("glob")), rel)) \
                        and isinstance(rule.get("data"), Mapping) and rule.get("data"):
                    from ruamel.yaml.comments import CommentedMap
                    data = CommentedMap()
                else:
                    continue
            before = fingerprint(data)
            try:
                if rtype == "replace_value":
                    apply_replace(data, rule, fmt)
                elif rtype == "rename_key":
                    apply_rename(data, rule, fmt)
                elif rtype == "merge_data":
                    apply_merge(data, rule, fmt, rel)
                elif rtype == "pattern_replace":
                    apply_pattern_replace(data, rule, fmt)
                elif rtype == "template_string":
                    apply_template(data, rule, fmt)
                elif rtype == "conditional_replace":
                    apply_conditional(data, rule, fmt)
                else:
                    continue
            except Exception:  # noqa: BLE001
                continue
            if fingerprint(data) != before:
                applied.append(name)
        if applied:
            text = dump_file(data, fmt, meta)
            with open(full, "w", encoding="utf-8") as f:
                f.write(text)
            outputs.append({"event": "file_updated", "file": rel, "rules_applied": applied})

    for ev in outputs:
        sys.stdout.write(json.dumps(ev) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
