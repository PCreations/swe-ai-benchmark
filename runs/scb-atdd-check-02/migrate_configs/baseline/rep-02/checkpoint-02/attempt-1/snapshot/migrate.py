#!/usr/bin/env python3
"""Apply transformation rules to a directory tree of config files."""
import configparser
import copy
import io
import json
import os
import re
import sys
from collections.abc import Mapping

try:
    from ruamel.yaml import YAML
except ImportError:  # pragma: no cover
    YAML = None
try:
    import tomlkit
except ImportError:  # pragma: no cover
    tomlkit = None


FORMATS = {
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
                else:
                    out.append(".*")
                    i = j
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
                out.append(re.escape(c))
            else:
                stuff = pattern[i + 1:j]
                if stuff and stuff[0] in "!^":
                    stuff = "^" + stuff[1:]
                stuff = stuff.replace("\\", "\\\\")
                out.append("[" + stuff + "]")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("".join(out) + r"\Z", re.DOTALL)


def glob_match(pattern, path):
    if pattern.startswith("./"):
        pattern = pattern[2:]
    return glob_to_regex(pattern).match(path) is not None


# ---------------------------------------------------------------------------
# Generic data helpers
# ---------------------------------------------------------------------------

def to_plain(obj):
    if hasattr(obj, "unwrap") and tomlkit is not None:
        try:
            obj = obj.unwrap()
        except Exception:
            pass
    if isinstance(obj, Mapping):
        return {str(k): to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_plain(v) for v in obj]
    return obj


def snapshot(data):
    return json.dumps(to_plain(data), default=str)


def split_path(key):
    return str(key).split(".")


def resolve_parent(data, parts, create=False):
    cur = data
    for p in parts[:-1]:
        if not isinstance(cur, Mapping):
            return None
        if p not in cur:
            if not create:
                return None
            cur[p] = {}
        cur = cur[p]
    if not isinstance(cur, Mapping):
        return None
    return cur


def apply_replace_value(data, rule):
    parts = split_path(rule.get("key", ""))
    parent = resolve_parent(data, parts)
    if parent is None or parts[-1] not in parent:
        return False
    parent[parts[-1]] = copy.deepcopy(rule.get("value"))
    return True


def rename_in_place(mapping, old, new):
    """Rename key keeping its position in the mapping."""
    items = list(mapping.items())
    try:
        # Try ordered-dict style insert (ruamel CommentedMap supports insert)
        if hasattr(mapping, "insert") and not hasattr(mapping, "unwrap"):
            idx = [k for k, _ in items].index(old)
            ca = getattr(mapping, "ca", None)
            comment = ca.items.pop(old, None) if ca is not None else None
            value = mapping.pop(old)
            if comment is not None:
                ca.items[new] = comment
            if new in mapping:
                del mapping[new]
                idx = min(idx, len(mapping))
            mapping.insert(idx, new, value)
            return
    except Exception:
        pass
    if hasattr(mapping, "unwrap"):
        # tomlkit container: rebuild preserving order
        value = mapping[old]
        keys = [k for k, _ in items]
        rebuilt = []
        for k in keys:
            if k == old:
                rebuilt.append((new, value))
            elif k == new:
                continue
            else:
                rebuilt.append((k, mapping[k]))
        for k in keys:
            del mapping[k]
        for k, v in rebuilt:
            mapping[k] = v
        return
    value = mapping[old]
    rebuilt = []
    for k, v in items:
        if k == old:
            rebuilt.append((new, value))
        elif k == new:
            continue
        else:
            rebuilt.append((k, v))
    mapping.clear()
    for k, v in rebuilt:
        mapping[k] = v


def apply_rename_key(data, rule):
    old_parts = split_path(rule.get("old_key", ""))
    new_parts = split_path(rule.get("new_key", ""))
    if old_parts == new_parts:
        return False
    parent = resolve_parent(data, old_parts)
    if parent is None or old_parts[-1] not in parent:
        return False
    if old_parts[:-1] == new_parts[:-1]:
        rename_in_place(parent, old_parts[-1], new_parts[-1])
        return True
    # Moving across parents: check the destination is reachable first.
    cur = data
    for p in new_parts[:-1]:
        if not isinstance(cur, Mapping):
            return False
        if p not in cur:
            break
        cur = cur[p]
    else:
        if not isinstance(cur, Mapping):
            return False
    value = parent[old_parts[-1]]
    if hasattr(value, "unwrap"):
        value = value.unwrap()
    del parent[old_parts[-1]]
    new_parent = resolve_parent(data, new_parts, create=True)
    if new_parent is None:
        return False
    new_parent[new_parts[-1]] = value
    return True


def deep_merge(target, source):
    for k, v in source.items():
        if isinstance(v, Mapping) and k in target and isinstance(target[k], Mapping):
            deep_merge(target[k], v)
        else:
            target[k] = copy.deepcopy(v)


def apply_merge_data(data, rule):
    src = rule.get("data")
    if not isinstance(src, Mapping) or not isinstance(data, Mapping):
        return False
    deep_merge(data, src)
    return True


# ---------------------------------------------------------------------------
# Checkpoint 2 rules
# ---------------------------------------------------------------------------

VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
PATTERN_TOKEN_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)|\*")


def scalar_to_str(v):
    v = to_plain(v)
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return "null"
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    return str(v)


def values_equal(a, b):
    a, b = to_plain(a), to_plain(b)
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if isinstance(a, str) and isinstance(b, str):
        return str(a) == str(b)
    if type(a) is not type(b):
        return False
    return a == b


def substitute(text, variables):
    def repl(m):
        name = m.group(1)
        if name in variables:
            return scalar_to_str(variables[name])
        return m.group(0)
    return VAR_RE.sub(repl, text)


def substitute_deep(value, variables):
    if isinstance(value, str):
        return substitute(value, variables)
    if isinstance(value, Mapping):
        return {k: substitute_deep(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute_deep(v, variables) for v in value]
    return copy.deepcopy(value)


def compile_component(comp):
    """Return (kind, payload) for a pattern path component."""
    if comp == "*":
        return ("any", None)
    m = re.fullmatch(r"\$([A-Za-z_][A-Za-z0-9_]*)|\$\{([A-Za-z_][A-Za-z0-9_]*)\}", comp)
    if m:
        return ("var", m.group(1) or m.group(2))
    if not PATTERN_TOKEN_RE.search(comp):
        return ("lit", comp)
    out, names, pos = [], [], 0
    for m in PATTERN_TOKEN_RE.finditer(comp):
        out.append(re.escape(comp[pos:m.start()]))
        if m.group(0) == "*":
            out.append(".*?")
        else:
            name = m.group(1) or m.group(2)
            gname = "g%d" % len(names)
            names.append((gname, name))
            out.append("(?P<%s>.+?)" % gname)
        pos = m.end()
    out.append(re.escape(comp[pos:]))
    return ("re", (re.compile("".join(out) + r"\Z", re.DOTALL), names))


def match_component(spec, key, bindings):
    kind, payload = spec
    skey = str(key)
    if kind == "any":
        return bindings
    if kind == "lit":
        return bindings if skey == payload else None
    if kind == "var":
        if payload in bindings and bindings[payload] != skey:
            return None
        nb = dict(bindings)
        nb[payload] = skey
        return nb
    rx, names = payload
    m = rx.match(skey)
    if not m:
        return None
    nb = dict(bindings)
    for gname, name in names:
        val = m.group(gname)
        if name in nb and nb[name] != val:
            return None
        nb[name] = val
    return nb


def children(node):
    if isinstance(node, Mapping):
        return list(node.keys())
    if isinstance(node, list):
        return list(range(len(node)))
    return []


def find_matches(data, specs):
    results = []

    def walk(node, idx, bindings):
        spec = specs[idx]
        for key in children(node):
            nb = match_component(spec, key, bindings)
            if nb is None:
                continue
            if idx == len(specs) - 1:
                results.append((node, key, nb))
            else:
                walk(node[key], idx + 1, nb)

    if specs:
        walk(data, 0, {})
    return results


def apply_pattern_replace(data, rule):
    specs = [compile_component(c) for c in split_path(rule["key_pattern"])]
    matches = find_matches(data, specs)
    if not matches:
        return False
    value = rule.get("value")
    for parent, key, bindings in matches:
        parent[key] = substitute_deep(value, bindings)
    return True


def get_path(data, path):
    """Return (found, parent, key, value)."""
    parts = split_path(path)
    cur = data
    parent, key = None, None
    for p in parts:
        if isinstance(cur, Mapping):
            if p not in cur:
                return False, None, None, None
            parent, key, cur = cur, p, cur[p]
        elif isinstance(cur, list):
            try:
                i = int(p)
            except ValueError:
                return False, None, None, None
            if i < 0 or i >= len(cur):
                return False, None, None, None
            parent, key, cur = cur, i, cur[i]
        else:
            return False, None, None, None
    return True, parent, key, cur


def apply_template_string(data, rule):
    found, parent, key, current = get_path(data, str(rule.get("key", "")))
    if not found or not isinstance(current, str):
        return False
    values = {}
    for name, path in rule["variables"].items():
        ok, _, _, v = get_path(data, path)
        if not ok:
            return False
        values[name] = v
    parent[key] = substitute(rule["template"], values)
    return True


CONDITION_TYPES = ("current_value_equals", "current_value_not_equals", "current_value_matches")


def apply_conditional_replace(data, rule):
    found, parent, key, current = get_path(data, str(rule.get("key", "")))
    if not found:
        return False
    cond = rule["condition"]
    if "current_value_equals" in cond and not values_equal(current, cond["current_value_equals"]):
        return False
    if "current_value_not_equals" in cond and values_equal(current, cond["current_value_not_equals"]):
        return False
    if "current_value_matches" in cond:
        if re.search(cond["current_value_matches"], scalar_to_str(current)) is None:
            return False
    parent[key] = copy.deepcopy(rule.get("value"))
    return True


def validate_rules(rules):
    for name in sorted(rules.keys()):
        rule = rules[name]
        if not isinstance(rule, Mapping):
            continue
        rtype = rule.get("type")
        if rtype == "pattern_replace":
            if "key_pattern" not in rule:
                return name, "pattern_replace rule requires a 'key_pattern' field"
            kp = rule["key_pattern"]
            if not isinstance(kp, str) or not kp:
                return name, "'key_pattern' must be a non-empty string"
        elif rtype == "template_string":
            if "template" not in rule:
                return name, "template_string rule requires a 'template' field"
            if not isinstance(rule["template"], str):
                return name, "'template' must be a string"
            if "variables" not in rule:
                return name, "template_string rule requires a 'variables' field"
            variables = rule["variables"]
            if not isinstance(variables, Mapping):
                return name, "'variables' must be an object mapping names to key paths"
            for vname, vpath in variables.items():
                if not isinstance(vpath, str):
                    return name, "variable '%s' must be a string key path" % vname
        elif rtype == "conditional_replace":
            if "condition" not in rule:
                return name, "conditional_replace rule requires a 'condition' block"
            cond = rule["condition"]
            if not isinstance(cond, Mapping):
                return name, "'condition' must be an object"
            if not any(c in cond for c in CONDITION_TYPES):
                return name, "'condition' must contain at least one of: %s" % ", ".join(CONDITION_TYPES)
            if "current_value_matches" in cond:
                pat = cond["current_value_matches"]
                if not isinstance(pat, str):
                    return name, "'current_value_matches' must be a string regex pattern"
                try:
                    re.compile(pat)
                except re.error as e:
                    return name, "invalid regex in 'current_value_matches': %s" % e
    return None


RULE_HANDLERS = {
    "replace_value": apply_replace_value,
    "rename_key": apply_rename_key,
    "merge_data": apply_merge_data,
    "pattern_replace": apply_pattern_replace,
    "template_string": apply_template_string,
    "conditional_replace": apply_conditional_replace,
}


# ---------------------------------------------------------------------------
# JSON
# ---------------------------------------------------------------------------

def json_load(text):
    data = json.loads(text)
    indent = None
    m = re.search(r"^[{\[][ \t]*\r?\n([ \t]+)\S", text.lstrip(), re.M)
    if m:
        ws = m.group(1)
        indent = "\t" * len(ws) if ws.startswith("\t") else len(ws)
    elif "\n" in text.strip():
        indent = 2
    meta = {"indent": indent, "trailing_newline": text.endswith("\n")}
    return data, meta


def json_dump(data, meta):
    indent = meta["indent"]
    if indent is None:
        out = json.dumps(data, ensure_ascii=False)
    else:
        out = json.dumps(data, ensure_ascii=False, indent=indent)
    if meta["trailing_newline"]:
        out += "\n"
    return out


# ---------------------------------------------------------------------------
# YAML
# ---------------------------------------------------------------------------

def make_yaml():
    y = YAML()
    y.preserve_quotes = True
    y.width = 4096
    return y


def detect_yaml_indent(text):
    mapping_indent = None
    seq_indent = None
    seq_offset = None
    lines = text.splitlines()
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.endswith(":") and not stripped.startswith("- "):
            base = len(line) - len(line.lstrip())
            for nxt in lines[idx + 1:]:
                ns = nxt.strip()
                if not ns or ns.startswith("#"):
                    continue
                ind = len(nxt) - len(nxt.lstrip())
                if ns.startswith("- ") or ns == "-":
                    if seq_offset is None and ind >= base:
                        seq_offset = ind - base
                        dash_body = len(ns) - len(ns[1:].lstrip()) if len(ns) > 1 else 2
                        seq_indent = seq_offset + dash_body
                elif ind > base and mapping_indent is None:
                    mapping_indent = ind - base
                break
    return mapping_indent or 2, seq_indent, seq_offset


def yaml_load(text):
    y = make_yaml()
    data = y.load(text)
    if data is None:
        data = {}
        from ruamel.yaml.comments import CommentedMap
        data = CommentedMap()
    m_ind, s_ind, s_off = detect_yaml_indent(text)
    if s_ind is None:
        s_ind, s_off = m_ind, 0
    meta = {"indent": (m_ind, s_ind, s_off), "explicit_start": text.lstrip().startswith("---")}
    return data, meta


def yaml_dump(data, meta):
    y = make_yaml()
    m_ind, s_ind, s_off = meta["indent"]
    if s_ind < s_off + 2:
        s_ind = s_off + 2
    y.indent(mapping=m_ind, sequence=s_ind, offset=s_off)
    if meta.get("explicit_start"):
        y.explicit_start = True
    buf = io.StringIO()
    y.dump(data, buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# TOML
# ---------------------------------------------------------------------------

def toml_load(text):
    return tomlkit.parse(text), {}


def strip_none(obj):
    if isinstance(obj, Mapping):
        for k in list(obj.keys()):
            if obj[k] is None:
                del obj[k]
            else:
                strip_none(obj[k])
    elif isinstance(obj, list):
        for v in obj:
            strip_none(v)


def toml_dump(data, meta):
    return tomlkit.dumps(data)


# ---------------------------------------------------------------------------
# INI
# ---------------------------------------------------------------------------

ROOT_SECTION = "__migrate_root__"


def ini_value_str(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return ""
    if isinstance(v, (int, float, str)):
        return str(v)
    return json.dumps(to_plain(v), ensure_ascii=False)


def ini_normalize(data):
    for k in list(data.keys()):
        v = data[k]
        if isinstance(v, Mapping):
            data[k] = {str(sk): ini_value_str(sv) for sk, sv in v.items()}
        else:
            data[k] = ini_value_str(v)


def ini_load(text):
    def make_parser():
        p = configparser.ConfigParser(interpolation=None, strict=False,
                                      default_section="\x00nodefault")
        p.optionxform = str
        return p

    parser = make_parser()
    has_root = False
    try:
        parser.read_string(text)
    except configparser.MissingSectionHeaderError:
        parser = make_parser()
        parser.read_string("[%s]\n" % ROOT_SECTION + text)
        has_root = True
    data = {}
    for sec in parser.sections():
        items = {k: (v if v is not None else "") for k, v in parser._sections[sec].items()}
        if sec == ROOT_SECTION and has_root:
            for k, v in items.items():
                data[k] = v
        else:
            data[sec] = items
    sep = " = "
    m = re.search(r"^[^\s#;\[][^=:\n]*?([ \t]*[=:][ \t]*)", text, re.M)
    if m:
        sep = m.group(1)
    meta = {
        "sep": sep,
        "blank_between": bool(re.search(r"\n[ \t]*\n[ \t]*\[", text)) or text.count("[") <= 1,
        "trailing_newline": text.endswith("\n") or text == "",
    }
    return data, meta


def ini_dump(data, meta):
    sep = meta["sep"]
    blocks = []
    root_lines = []
    for k, v in data.items():
        if not isinstance(v, Mapping):
            root_lines.append(k + sep + ini_value_str(v))
    if root_lines:
        blocks.append(root_lines)
    for k, v in data.items():
        if isinstance(v, Mapping):
            lines = ["[%s]" % k]
            for sk, sv in v.items():
                lines.append(sk + sep + ini_value_str(sv))
            blocks.append(lines)
    joiner = "\n\n" if meta["blank_between"] else "\n"
    out = joiner.join("\n".join(b) for b in blocks)
    if meta["trailing_newline"] and out:
        out += "\n"
    return out


LOADERS = {"json": json_load, "yaml": yaml_load, "toml": toml_load, "ini": ini_load}
DUMPERS = {"json": json_dump, "yaml": yaml_dump, "toml": toml_dump, "ini": ini_dump}


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def error(msg):
    sys.stderr.write("Error: %s\n" % msg)
    sys.exit(1)


def collect_files(target):
    result = []
    for root, dirs, files in os.walk(target):
        dirs.sort()
        for name in files:
            ext = os.path.splitext(name)[1].lower()
            if ext not in FORMATS:
                continue
            full = os.path.join(root, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, target).replace(os.sep, "/")
            result.append((rel, full, FORMATS[ext]))
    result.sort(key=lambda t: t[0])
    return result


def main(argv):
    if len(argv) != 2:
        sys.stderr.write("Usage: python migrate.py RULES_FILE TARGET_DIR\n")
        sys.exit(1)
    rules_path, target = argv

    if not os.path.isfile(rules_path):
        error("rules file not found: %s" % rules_path)
    try:
        with open(rules_path, "r", encoding="utf-8") as f:
            rules = json.load(f)
    except (ValueError, UnicodeDecodeError, OSError):
        error("invalid rules file: %s" % rules_path)
    if not isinstance(rules, dict):
        error("invalid rules file: %s" % rules_path)

    problem = validate_rules(rules)
    if problem is not None:
        error("invalid rule '%s': %s" % problem)

    if not os.path.isdir(target):
        error("target directory not found: %s" % target)

    files = collect_files(target)

    # Parse everything first so that a broken file aborts before any writes.
    parsed = []
    for rel, full, fmt in files:
        display = os.path.join(target, rel)
        try:
            with open(full, "r", encoding="utf-8") as f:
                text = f.read()
            data, meta = LOADERS[fmt](text)
        except Exception:
            error("failed to parse %s" % display)
        parsed.append((rel, full, fmt, data, meta))

    rule_names = sorted(rules.keys())
    for rel, full, fmt, data, meta in parsed:
        applied = []
        for name in rule_names:
            rule = rules[name]
            if not isinstance(rule, Mapping):
                continue
            rtype = rule.get("type")
            handler = RULE_HANDLERS.get(rtype)
            if handler is None:
                continue
            if rtype == "merge_data":
                pattern = rule.get("glob")
                if pattern is not None and not glob_match(str(pattern), rel):
                    continue
            if not isinstance(data, Mapping):
                continue
            before = snapshot(data)
            backup = copy.deepcopy(data) if fmt == "toml" else None
            try:
                ok = handler(data, rule)
                if ok and fmt == "ini":
                    ini_normalize(data)
                if ok and fmt == "toml":
                    strip_none(data)
            except Exception:
                if backup is not None:
                    data = backup
                ok = False
            if ok and snapshot(data) != before:
                applied.append(name)
        if applied:
            out = DUMPERS[fmt](data, meta)
            with open(full, "w", encoding="utf-8") as f:
                f.write(out)
            sys.stdout.write(json.dumps(
                {"event": "file_updated", "file": rel, "rules_applied": applied}) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main(sys.argv[1:])
