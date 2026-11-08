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
    key = str(rule.get("key", ""))
    if has_selector(key):
        matches = find_literal(data, key)
        for parent, k in matches:
            parent[k] = copy.deepcopy(rule.get("value"))
        return bool(matches)
    parts = split_path(key)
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


def apply_rename_key_selectors(data, rule):
    old_t = parse_path(rule.get("old_key", ""))
    new_t = parse_path(rule.get("new_key", ""))
    if old_t[-1][0] != "key" or new_t[-1][0] != "key" or old_t[:-1] != new_t[:-1]:
        return False
    if old_t[-1] == new_t[-1]:
        return False
    if len(old_t) == 1:
        parents = [data]
    else:
        specs = [("sel", v) if k == "sel" else ("lit", v) for k, v in old_t[:-1]]
        parents = [p[k] for p, k, _ in find_all(data, specs)]
    changed = False
    for parent in parents:
        if isinstance(parent, Mapping) and old_t[-1][1] in parent:
            rename_in_place(parent, old_t[-1][1], new_t[-1][1])
            changed = True
    return changed


def apply_rename_key(data, rule):
    if has_selector(rule.get("old_key", "")) or has_selector(rule.get("new_key", "")):
        return apply_rename_key_selectors(data, rule)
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


# ---------------------------------------------------------------------------
# Path parsing with array selectors (checkpoint 3)
# ---------------------------------------------------------------------------

NUM_RE = re.compile(r"-?\d+(\.\d+)?([eE][-+]?\d+)?\Z")


def parse_path(path):
    """Split a key path into tokens: ("key", text) or ("sel", selector)."""
    path = str(path)
    tokens = []
    buf = []
    have_buf = False
    i, n = 0, len(path)
    while i < n:
        c = path[i]
        if c == ".":
            if have_buf or (tokens and tokens[-1][0] == "key") or not tokens:
                tokens.append(("key", "".join(buf)))
            buf, have_buf = [], False
            i += 1
            continue
        if c == "[":
            j = path.find("]", i + 1)
            if j != -1:
                if have_buf:
                    tokens.append(("key", "".join(buf)))
                    buf, have_buf = [], False
                tokens.append(("sel", parse_selector(path[i + 1:j])))
                i = j + 1
                continue
        buf.append(c)
        have_buf = True
        i += 1
    if have_buf or not tokens or tokens[-1][0] == "key" or path.endswith("."):
        tokens.append(("key", "".join(buf)))
    return tokens


def parse_scalar(raw):
    s = raw.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        return s[1:-1], True
    low = s.lower()
    if low == "true":
        return True, False
    if low == "false":
        return False, False
    if low in ("null", "none", "~"):
        return None, False
    if NUM_RE.match(s):
        try:
            return (float(s) if any(ch in s for ch in ".eE") else int(s)), False
        except ValueError:
            pass
    return s, False


def parse_selector(content):
    c = content.strip()
    if c == "*" or c == "":
        return ("all", None)
    if re.fullmatch(r"-?\d+", c):
        return ("index", int(c))
    if c.startswith("?"):
        conds = []
        for part in c[1:].split("&"):
            part = part.strip()
            if not part:
                continue
            neg = False
            if "!=" in part:
                k, v = part.split("!=", 1)
                neg = True
            elif "=" in part:
                k, v = part.split("=", 1)
                if k.endswith("="):
                    k = k[:-1]
                if v.startswith("="):
                    v = v[1:]
            else:
                conds.append((part, None, None, "exists"))
                continue
            value, quoted = parse_scalar(v)
            conds.append((k.strip(), (value, quoted, v.strip()), None, "ne" if neg else "eq"))
        return ("filter", conds)
    if len(c) >= 2 and c[0] == c[-1] and c[0] in "\"'":
        return ("key", c[1:-1])
    return ("key", c)


def filter_value_matches(actual, spec):
    value, quoted, raw = spec
    actual = to_plain(actual)
    if quoted:
        return isinstance(actual, str) and actual == value
    if values_equal(actual, value):
        return True
    if isinstance(actual, str) and actual == raw:
        return True
    return False


def element_matches(elem, conds):
    if not isinstance(elem, Mapping):
        return False
    for key, spec, _unused, op in conds:
        found = False
        actual = None
        cur = elem
        ok = True
        for p in key.split("."):
            if isinstance(cur, Mapping) and p in cur:
                cur = cur[p]
            else:
                ok = False
                break
        if ok:
            found, actual = True, cur
        if op == "exists":
            if not found:
                return False
            continue
        if op == "eq":
            if not found or not filter_value_matches(actual, spec):
                return False
        else:
            if found and filter_value_matches(actual, spec):
                return False
    return True


def select_keys(node, sel):
    kind, payload = sel
    if kind == "key":
        if isinstance(node, Mapping) and payload in node:
            return [payload]
        return []
    if not isinstance(node, list):
        return []
    if kind == "all":
        return list(range(len(node)))
    if kind == "index":
        i = payload
        if i < 0:
            i += len(node)
        return [i] if 0 <= i < len(node) else []
    return [i for i, el in enumerate(node) if element_matches(el, payload)]


def compile_tokens(path, pattern=True):
    specs = []
    for kind, val in parse_path(path):
        if kind == "sel":
            specs.append(("sel", val))
        elif pattern:
            specs.append(("cmp", compile_component(val)))
        else:
            specs.append(("lit", val))
    return specs


def find_all(data, specs):
    """Return list of (parent, key, bindings) for every match of specs."""
    results = []

    def keys_for(node, spec, bindings):
        kind, payload = spec
        if kind == "sel":
            return [(k, bindings) for k in select_keys(node, payload)]
        if kind == "lit":
            if isinstance(node, Mapping):
                return [(payload, bindings)] if payload in node else []
            if isinstance(node, list):
                try:
                    i = int(payload)
                except ValueError:
                    return []
                return [(i, bindings)] if 0 <= i < len(node) else []
            return []
        out = []
        for key in children(node):
            nb = match_component(payload, key, bindings)
            if nb is not None:
                out.append((key, nb))
        return out

    def walk(node, idx, bindings):
        for key, nb in keys_for(node, specs[idx], bindings):
            if idx == len(specs) - 1:
                results.append((node, key, nb))
            else:
                walk(node[key], idx + 1, nb)

    if specs:
        walk(data, 0, {})
    return results


def has_selector(path):
    return any(k == "sel" for k, _ in parse_path(path))


def apply_pattern_replace(data, rule):
    specs = compile_tokens(rule["key_pattern"], pattern=True)
    matches = find_all(data, specs)
    if not matches:
        return False
    value = rule.get("value")
    for parent, key, bindings in matches:
        parent[key] = substitute_deep(value, bindings)
    return True


def find_literal(data, path):
    return [(p, k) for p, k, _ in find_all(data, compile_tokens(path, pattern=False))]


def get_path(data, path):
    """Return (found, parent, key, value) for the first match."""
    matches = find_literal(data, path)
    if not matches:
        return False, None, None, None
    parent, key = matches[0]
    return True, parent, key, parent[key]


def apply_template_string(data, rule):
    targets = [(p, k) for p, k in find_literal(data, str(rule.get("key", "")))
               if isinstance(p[k], str)]
    if not targets:
        return False
    values = {}
    for name, path in rule["variables"].items():
        ok, _, _, v = get_path(data, path)
        if not ok:
            return False
        values[name] = v
    text = substitute(rule["template"], values)
    for parent, key in targets:
        parent[key] = text
    return True


CONDITION_TYPES = ("current_value_equals", "current_value_not_equals", "current_value_matches")


def condition_holds(current, cond):
    if "current_value_equals" in cond and not values_equal(current, cond["current_value_equals"]):
        return False
    if "current_value_not_equals" in cond and values_equal(current, cond["current_value_not_equals"]):
        return False
    if "current_value_matches" in cond:
        if re.search(cond["current_value_matches"], scalar_to_str(current)) is None:
            return False
    return True


def apply_conditional_replace(data, rule):
    cond = rule["condition"]
    changed = False
    for parent, key in find_literal(data, str(rule.get("key", ""))):
        if condition_holds(parent[key], cond):
            parent[key] = copy.deepcopy(rule.get("value"))
            changed = True
    return changed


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
    out = tomlkit.dumps(data)
    if meta.get("inherited"):
        # Values inserted by inheritance may sit directly against a table header.
        lines = out.split("\n")
        fixed = []
        for line in lines:
            if (re.match(r"\[\[?[^\]\[=]+\]\]?\s*(#.*)?$", line) and fixed and fixed[-1].strip() != ""
                    and not fixed[-1].lstrip().startswith("#")):
                fixed.append("")
            fixed.append(line)
        out = "\n".join(fixed)
    return out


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
# Inheritance (checkpoint 3)
# ---------------------------------------------------------------------------

INHERIT_EXT = {"yaml": "yaml", "yml": "yaml", "json": "json", "toml": "toml", "ini": "ini"}


def load_inheritance_config(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except (ValueError, UnicodeDecodeError, OSError):
        error("invalid inheritance config: %s" % path)
    if not isinstance(cfg, dict):
        error("invalid inheritance config: %s" % path)
    patterns = {}
    for ext, entry in cfg.items():
        if not isinstance(entry, dict):
            error("invalid inheritance config: %s" % path)
        pat = entry.get("pattern")
        if not isinstance(pat, str) or not pat or any(p == "" for p in pat.split(".")):
            error("invalid inheritance config: %s" % path)
        fmt = INHERIT_EXT.get(str(ext).lower().lstrip("."))
        if fmt is None:
            continue
        patterns.setdefault(fmt, pat)
    return patterns


def get_directive(data, pattern):
    cur = data
    for p in pattern.split("."):
        if not isinstance(cur, Mapping) or p not in cur:
            return False, None
        cur = cur[p]
    return True, cur


def remove_directive(data, pattern):
    parts = pattern.split(".")
    chain = [data]
    cur = data
    for p in parts[:-1]:
        cur = cur[p]
        chain.append(cur)
    del chain[-1][parts[-1]]
    for i in range(len(parts) - 2, -1, -1):
        parent, key = chain[i], parts[i]
        if isinstance(parent[key], Mapping) and len(parent[key]) == 0:
            del parent[key]
        else:
            break


def merge_parent(child, parent):
    """Fill child with parent values; child values take precedence."""
    for k, v in parent.items():
        if k in child:
            if isinstance(child[k], Mapping) and isinstance(v, Mapping):
                merge_parent(child[k], v)
        else:
            child[k] = copy.deepcopy(v)


def resolve_inheritance(data, fmt, full, label, patterns, chain, names, keep_directive=False):
    """Resolve inheritance for data loaded from `full`. Returns True if changed."""
    pattern = patterns.get(fmt)
    if pattern is None or not isinstance(data, Mapping):
        return False
    found, ref = get_directive(data, pattern)
    if not found or not isinstance(ref, str) or not ref:
        return False
    parent_full = os.path.normpath(os.path.join(os.path.dirname(full), ref))
    key = os.path.realpath(parent_full)
    if key in chain:
        error("circular dependency detected: %s" % " -> ".join(names + [ref]))
    if not os.path.isfile(parent_full):
        return False
    pext = os.path.splitext(parent_full)[1].lower()
    pfmt = FORMATS.get(pext, fmt)
    try:
        with open(parent_full, "r", encoding="utf-8") as f:
            text = f.read()
        pdata, _ = LOADERS[pfmt](text)
    except Exception:
        error("failed to parse parent config: %s" % ref)
    if not isinstance(pdata, Mapping):
        error("failed to parse parent config: %s" % ref)
    resolve_inheritance(pdata, pfmt, parent_full, ref, patterns,
                        chain + [key], names + [ref])
    if not keep_directive:
        remove_directive(data, pattern)
    merge_parent(data, to_plain(pdata))
    return True


# ---------------------------------------------------------------------------
# File relocation (checkpoint 4)
# ---------------------------------------------------------------------------

FILE_RULE_TYPES = ("path_rename", "content_rename", "relocate_files")
IDENT = r"[A-Za-z_][A-Za-z0-9_]*"
PATH_TOKEN_RE = re.compile(r"\*\*|\*|\$\{(%s)\}|\$(%s)" % (IDENT, IDENT))


def is_file_rule(rule):
    return isinstance(rule, Mapping) and rule.get("scope") == "file"


def check_brackets(pattern):
    """Return True if bracket / brace usage in a glob pattern is balanced."""
    depth_brace = 0
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "\\":
            i += 2
            continue
        if c == "[":
            j = i + 1
            if j < n and pattern[j] in "!^":
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            if j >= n:
                return False
            i = j + 1
            continue
        if c == "{":
            depth_brace += 1
        elif c == "}":
            depth_brace -= 1
            if depth_brace < 0:
                return False
        i += 1
    return depth_brace == 0


def file_glob_regex(pattern):
    """Compile a glob supporting *, **, ?, [..] and {a,b}."""
    if pattern.startswith("./"):
        pattern = pattern[2:]
    out = []
    i, n = 0, len(pattern)
    brace = 0
    while i < n:
        c = pattern[i]
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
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
            stuff = pattern[i + 1:j]
            if stuff and stuff[0] in "!^":
                stuff = "^" + stuff[1:]
            stuff = stuff.replace("\\", "\\\\")
            out.append("[" + stuff + "]")
            i = j
        elif c == "{":
            brace += 1
            out.append("(?:")
        elif c == "}" and brace:
            brace -= 1
            out.append(")")
        elif c == "," and brace:
            out.append("|")
        elif c == "\\" and i + 1 < n:
            out.append(re.escape(pattern[i + 1]))
            i += 1
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("".join(out) + r"\Z", re.DOTALL)


def compile_path_pattern(pattern):
    """Compile a path pattern with $var / ${var} captures and * wildcards.

    Returns (regex, wildcard_group_names)."""
    pattern = str(pattern)
    if pattern.startswith("./"):
        pattern = pattern[2:]
    out, wild, seen, pos = [], [], set(), 0
    for m in PATH_TOKEN_RE.finditer(pattern):
        out.append(re.escape(pattern[pos:m.start()]))
        tok = m.group(0)
        if tok == "**":
            g = "w%d" % len(wild)
            wild.append(g)
            out.append("(?P<%s>.*)" % g)
        elif tok == "*":
            g = "w%d" % len(wild)
            wild.append(g)
            out.append("(?P<%s>[^/]*)" % g)
        else:
            name = m.group(1) or m.group(2)
            if name in seen:
                out.append("(?P=v_%s)" % name)
            else:
                seen.add(name)
                out.append("(?P<v_%s>[^/]+?)" % name)
        pos = m.end()
    out.append(re.escape(pattern[pos:]))
    return re.compile("".join(out) + r"\Z", re.DOTALL), wild


def match_path_pattern(compiled, path):
    rx, wild = compiled
    m = rx.match(path)
    if not m:
        return None
    variables = {k[2:]: v for k, v in m.groupdict().items() if k.startswith("v_")}
    wildcards = [m.group(g) for g in wild]
    return variables, wildcards


def fill_template(template, variables, wildcards=()):
    wild = list(wildcards)

    def repl(m):
        tok = m.group(0)
        if tok in ("*", "**"):
            return wild.pop(0) if wild else tok
        name = m.group(1) or m.group(2)
        if name in variables:
            return variables[name]
        return tok
    return PATH_TOKEN_RE.sub(repl, str(template))


def norm_rel(path):
    """Normalise a relative path; return None if it escapes the root."""
    path = str(path).replace("\\", "/")
    if not path or path.startswith("/"):
        return None
    p = os.path.normpath(path).replace(os.sep, "/")
    if p == "." or p == ".." or p.startswith("../"):
        return None
    return p


def validate_file_rules(rules):
    for name in sorted(rules.keys()):
        rule = rules[name]
        if not is_file_rule(rule):
            continue
        rtype = rule.get("type")
        if rtype == "path_rename":
            for f in ("path_pattern", "new_path"):
                if not isinstance(rule.get(f), str) or not rule.get(f):
                    return "invalid rule '%s': path_rename rule requires a '%s' field" % (name, f)
            if not check_brackets(rule["path_pattern"]):
                return "invalid file pattern in rule '%s': %s" % (name, rule["path_pattern"])
        elif rtype == "content_rename":
            fp = rule.get("file_pattern")
            if not isinstance(fp, str) or not fp:
                return "invalid rule '%s': content_rename rule requires a 'file_pattern' field" % name
            if not check_brackets(fp):
                return "invalid file pattern in rule '%s': %s" % (name, fp)
            try:
                file_glob_regex(fp)
            except re.error:
                return "invalid file pattern in rule '%s': %s" % (name, fp)
            variables = rule.get("variables", {})
            if not isinstance(variables, Mapping):
                return "invalid rule '%s': 'variables' must be an object mapping names to key paths" % name
            for vname, vpath in variables.items():
                if not isinstance(vpath, str):
                    return "invalid rule '%s': variable '%s' must be a string key path" % (name, vname)
            if not isinstance(rule.get("new_path"), str) or not rule.get("new_path"):
                return "invalid rule '%s': content_rename rule requires a 'new_path' field" % name
        elif rtype == "relocate_files":
            sp = rule.get("source_pattern")
            if not isinstance(sp, str) or not sp:
                return "invalid rule '%s': relocate_files rule requires a 'source_pattern' field" % name
            if not check_brackets(sp):
                return "invalid file pattern in rule '%s': %s" % (name, sp)
            if not isinstance(rule.get("destination"), str):
                return "invalid rule '%s': relocate_files rule requires a 'destination' field" % name
    return None


def plan_rule_moves(rule, current, datas):
    """Compute [(src, dst)] for one file rule over the current file paths."""
    rtype = rule.get("type")
    moves = []
    if rtype == "path_rename":
        compiled = compile_path_pattern(rule["path_pattern"])
        for path in sorted(current):
            res = match_path_pattern(compiled, path)
            if res is None:
                continue
            dst = norm_rel(fill_template(rule["new_path"], res[0], res[1]))
            if dst is not None:
                moves.append((path, dst))
    elif rtype == "relocate_files":
        compiled = compile_path_pattern(rule["source_pattern"])
        dest_t = rule["destination"]
        for path in sorted(current):
            res = match_path_pattern(compiled, path)
            if res is None:
                continue
            filled = fill_template(dest_t, res[0], res[1])
            base = path.rsplit("/", 1)[-1]
            if filled.endswith("/") or filled in ("", "."):
                dst = filled + base
            elif os.path.splitext(filled)[1].lower() in FORMATS:
                dst = filled
            else:
                dst = filled + "/" + base
            dst = norm_rel(dst)
            if dst is not None:
                moves.append((path, dst))
    elif rtype == "content_rename":
        rx = file_glob_regex(rule["file_pattern"])
        variables = rule.get("variables", {}) or {}
        for path in sorted(current):
            if not rx.match(path):
                continue
            data = datas.get(current[path])
            if not isinstance(data, Mapping):
                continue
            values = {}
            ok = True
            for vname, vpath in variables.items():
                found, _, _, v = get_path(data, vpath)
                v = to_plain(v) if found else None
                if not found or isinstance(v, (dict, list)):
                    ok = False
                    break
                values[vname] = scalar_to_str(v)
            if not ok:
                continue
            filled = fill_template(rule["new_path"], values)
            d = path.rsplit("/", 1)[0] if "/" in path else ""
            dst = norm_rel((d + "/" if d else "") + filled)
            if dst is not None:
                moves.append((path, dst))
    return [(s, d) for s, d in moves if s != d]


def set_directive(data, pattern, value):
    parts = pattern.split(".")
    cur = data
    for p in parts[:-1]:
        cur = cur[p]
    cur[parts[-1]] = value


# ---------------------------------------------------------------------------
# Validation rules (checkpoint 5)
# ---------------------------------------------------------------------------

VALIDATION_TYPES = ("require_keys", "validate_type", "validate_value", "unique_array_values")
TYPE_NAMES = ("string", "number", "boolean", "array", "object", "null")


def is_validation_rule(rule):
    return isinstance(rule, Mapping) and rule.get("scope") == "validation"


def type_name(value):
    v = to_plain(value)
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, dict):
        return "object"
    if isinstance(v, list):
        return "array"
    return "string"


def format_value(value):
    v = to_plain(value)
    if isinstance(v, str):
        return "'%s'" % v
    return scalar_to_str(v)


def walk_concrete(data, tokens):
    """Yield (parent, key, concrete_path) for each match of tokens."""
    results = []

    def keys_for(node, token):
        kind, val = token
        if kind == "sel":
            return select_keys(node, val)
        if isinstance(node, Mapping):
            return [val] if val in node else []
        if isinstance(node, list):
            try:
                i = int(val)
            except ValueError:
                return []
            return [i] if 0 <= i < len(node) else []
        return []

    def walk(node, idx, prefix):
        token = tokens[idx]
        for key in keys_for(node, token):
            if token[0] == "sel":
                path = "%s[%s]" % (prefix, key) if token[1][0] != "key" else \
                    (str(key) if prefix == "" else "%s.%s" % (prefix, key))
            else:
                path = token[1] if prefix == "" else "%s.%s" % (prefix, token[1])
            if idx == len(tokens) - 1:
                results.append((node, key, path))
            else:
                walk(node[key], idx + 1, path)

    if tokens:
        walk(data, 0, "")
    return results


def concrete_values(data, key):
    return [(p[k], path) for p, k, path in walk_concrete(data, parse_path(key))]


def check_require_keys(data, rule):
    errors = []
    keys = rule.get("keys") or []
    if isinstance(keys, str):
        keys = [keys]
    for key in keys:
        key = str(key)
        tokens = parse_path(key)
        if has_selector(key) and len(tokens) > 1 and tokens[-1][0] == "key":
            parents = [(p[k], path) for p, k, path in walk_concrete(data, tokens[:-1])]
            if not parents:
                errors.append("missing required key: %s" % key)
                continue
            last = tokens[-1][1]
            for node, path in parents:
                if not (isinstance(node, Mapping) and last in node):
                    errors.append("missing required key: %s.%s" % (path, last))
        elif not walk_concrete(data, tokens):
            errors.append("missing required key: %s" % key)
    return errors


def check_validate_type(data, rule):
    errors = []
    expected = rule.get("expected_type")
    for value, path in concrete_values(data, str(rule.get("key", ""))):
        got = type_name(value)
        if got != expected:
            errors.append("expected type %s at key '%s', got %s" % (expected, path, got))
    return errors


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def fmt_num(n):
    return scalar_to_str(n)


def check_validate_value(data, rule):
    errors = []
    constraint = rule.get("constraint") or {}
    for raw, path in concrete_values(data, str(rule.get("key", ""))):
        value = to_plain(raw)
        for cname, cval in constraint.items():
            if cname == "enum":
                allowed = cval if isinstance(cval, list) else [cval]
                if not any(values_equal(value, a) for a in allowed):
                    errors.append("value %s at key '%s' not in allowed values: [%s]" % (
                        format_value(value), path, ", ".join(scalar_to_str(a) for a in allowed)))
            elif cname == "min":
                if is_number(value) and is_number(cval) and value < cval:
                    errors.append("value %s at key '%s' is less than min: %s" % (
                        fmt_num(value), path, fmt_num(cval)))
            elif cname == "max":
                if is_number(value) and is_number(cval) and value > cval:
                    errors.append("value %s at key '%s' exceeds max: %s" % (
                        fmt_num(value), path, fmt_num(cval)))
            elif cname == "pattern":
                if re.search(str(cval), scalar_to_str(value)) is None:
                    errors.append("value %s at key '%s' does not match pattern: %s" % (
                        format_value(value), path, cval))
            elif cname in ("length_min", "length_max"):
                if not isinstance(value, (str, list)) or not is_number(cval):
                    continue
                n = len(value)
                if cname == "length_min" and n < cval:
                    errors.append("value at key '%s' length %d is less than min length: %s" % (
                        path, n, fmt_num(cval)))
                elif cname == "length_max" and n > cval:
                    errors.append("value at key '%s' length %d exceeds max length: %s" % (
                        path, n, fmt_num(cval)))
    return errors


def check_unique_array_values(data, rule):
    errors = []
    field = str(rule.get("field", ""))
    for arr, path in concrete_values(data, str(rule.get("array_path", ""))):
        if not isinstance(arr, list) or not arr:
            continue
        seen = set()
        dups = []
        for elem in arr:
            found, _, _, v = get_path(elem, field) if isinstance(elem, (Mapping, list)) else (False, None, None, None)
            if not found:
                continue
            v = to_plain(v)
            if isinstance(v, bool):
                sig = "b:" + json.dumps(v)
            elif is_number(v):
                sig = "n:" + repr(float(v))
            else:
                sig = json.dumps(v, sort_keys=True, default=str)
            if sig in seen:
                text = scalar_to_str(v)
                if text not in dups:
                    dups.append(text)
            else:
                seen.add(sig)
        if dups:
            errors.append("duplicate values for field '%s' in array at '%s': %s" % (
                field, path, ", ".join(dups)))
    return errors


VALIDATION_HANDLERS = {
    "require_keys": check_require_keys,
    "validate_type": check_validate_type,
    "validate_value": check_validate_value,
    "unique_array_values": check_unique_array_values,
}


def validate_validation_rules(rules):
    for name in sorted(rules.keys()):
        rule = rules[name]
        if not is_validation_rule(rule):
            continue
        rtype = rule.get("type")
        if rtype == "require_keys":
            keys = rule.get("keys")
            if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
                return name, "require_keys rule requires a 'keys' list of strings"
        elif rtype == "validate_type":
            if not isinstance(rule.get("key"), str):
                return name, "validate_type rule requires a 'key' field"
            if rule.get("expected_type") not in TYPE_NAMES:
                return name, "'expected_type' must be one of: %s" % ", ".join(TYPE_NAMES)
        elif rtype == "validate_value":
            if not isinstance(rule.get("key"), str):
                return name, "validate_value rule requires a 'key' field"
            c = rule.get("constraint")
            if not isinstance(c, Mapping):
                return name, "validate_value rule requires a 'constraint' object"
            if "pattern" in c:
                try:
                    re.compile(str(c["pattern"]))
                except re.error as e:
                    return name, "invalid regex in 'pattern': %s" % e
        elif rtype == "unique_array_values":
            if not isinstance(rule.get("array_path"), str):
                return name, "unique_array_values rule requires an 'array_path' field"
            if not isinstance(rule.get("field"), str):
                return name, "unique_array_values rule requires a 'field' field"
    return None


def run_validation(rules, resolved):
    names = [n for n in sorted(rules.keys()) if is_validation_rule(rules[n])
             and rules[n].get("type") in VALIDATION_HANDLERS]
    events = []
    if not names:
        return events
    for entry in resolved:
        rel, data = entry[0], entry[3]
        for name in names:
            rule = rules[name]
            try:
                errs = VALIDATION_HANDLERS[rule["type"]](data, rule)
            except Exception:
                errs = []
            for msg in errs:
                events.append({"event": "validation_failed", "file": rel, "rule": name, "error": msg})
    return events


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
    usage = "Usage: python migrate.py RULES_FILE TARGET_DIR [--inheritance FILE]\n"
    positional = []
    inheritance_path = None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--inheritance":
            if i + 1 >= len(argv):
                sys.stderr.write(usage)
                sys.exit(1)
            inheritance_path = argv[i + 1]
            i += 2
            continue
        if a.startswith("--inheritance="):
            inheritance_path = a.split("=", 1)[1]
            i += 1
            continue
        positional.append(a)
        i += 1
    if len(positional) != 2:
        sys.stderr.write(usage)
        sys.exit(1)
    rules_path, target = positional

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
    problem = validate_file_rules(rules)
    if problem is not None:
        error(problem)
    problem = validate_validation_rules(rules)
    if problem is not None:
        error("invalid rule '%s': %s" % problem)

    patterns = {}
    if inheritance_path is not None:
        patterns = load_inheritance_config(inheritance_path)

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
        parsed.append((rel, full, fmt, data, meta, text))

    # Resolve inheritance for every file before any writes happen.
    file_mode = any(is_file_rule(r) for r in rules.values())
    texts = {}
    resolved = []
    for rel, full, fmt, data, meta, text in parsed:
        texts[rel] = text
        inherited = False
        if patterns:
            before = snapshot(data)
            resolve_inheritance(data, fmt, full, rel, patterns,
                                [os.path.realpath(full)], [rel], keep_directive=file_mode)
            inherited = snapshot(data) != before
            if inherited:
                if fmt == "ini":
                    ini_normalize(data)
                elif fmt == "toml":
                    strip_none(data)
                    meta["inherited"] = True
        resolved.append((rel, full, fmt, data, meta, inherited))

    # Validation phase: runs on merged configs, before any transformation.
    failures = run_validation(rules, resolved)
    if failures:
        for ev in failures:
            sys.stdout.write(json.dumps(ev) + "\n")
        sys.stdout.flush()
        sys.exit(1)

    rule_names = sorted(rules.keys())
    content_names = [n for n in rule_names if not is_file_rule(rules[n])
                     and not is_validation_rule(rules[n])]
    file_names = [n for n in rule_names if is_file_rule(rules[n])
                  and rules[n].get("type") in FILE_RULE_TYPES]

    # Phase 2: content transformations (in memory).
    states = {}       # original rel -> dict(full, fmt, data, meta, dirty)
    events = []
    for rel, full, fmt, data, meta, inherited in resolved:
        applied = []
        for name in content_names:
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
        if file_mode and inherited and not applied:
            # With file relocation rules, inherited-only changes are not written.
            data, meta = LOADERS[fmt](texts[rel])
            inherited = False
        dirty = bool(applied or inherited)
        if dirty:
            events.append({"event": "file_updated", "file": rel, "rules_applied": applied})
        states[rel] = {"full": full, "fmt": fmt, "data": data, "meta": meta, "dirty": dirty}

    # Phase 3: plan file relocations (simulated; validated before touching disk).
    all_disk = set()
    for root, dirs, fnames in os.walk(target):
        for fn in fnames:
            all_disk.add(os.path.relpath(os.path.join(root, fn), target).replace(os.sep, "/"))
    current = {rel: rel for rel in states}           # current path -> original rel
    occupied = set(all_disk)                          # every path currently holding a file
    datas = {rel: st["data"] for rel, st in states.items()}
    for name in file_names:
        moves = plan_rule_moves(rules[name], current, datas)
        if not moves:
            continue
        sources = set(s for s, _ in moves)
        seen = set()
        for src, dst in moves:
            if dst in seen or (dst in occupied and dst not in sources):
                error("destination already exists: %s" % dst)
            if os.path.isdir(os.path.join(target, dst)):
                error("destination already exists: %s" % dst)
            # A parent component of dst must not be an existing file.
            parts = dst.split("/")
            for k in range(1, len(parts)):
                if "/".join(parts[:k]) in occupied - sources:
                    error("destination already exists: %s" % "/".join(parts[:k]))
            seen.add(dst)
        new_current = {p: o for p, o in current.items() if p not in sources}
        for src, dst in moves:
            new_current[dst] = current[src]
            events.append({"event": "file_relocated", "from": src, "to": dst})
        occupied = (occupied - sources) | seen
        current = new_current

    final_of = {orig: cur for cur, orig in current.items()}

    # Inheritance reference updates.
    ref_events = []
    if patterns:
        for orig in sorted(states, key=lambda o: final_of[o]):
            st = states[orig]
            pattern = patterns.get(st["fmt"])
            data = st["data"]
            if pattern is None or not isinstance(data, Mapping):
                continue
            found, ref = get_directive(data, pattern)
            if not found or not isinstance(ref, str) or not ref:
                continue
            if ref.startswith("/") or "://" in ref:
                continue
            orig_dir = os.path.dirname(orig)
            target_orig = norm_rel(os.path.join(orig_dir, ref) if orig_dir else ref)
            if target_orig is None:
                continue
            target_final = final_of.get(target_orig, target_orig)
            new_path = final_of[orig]
            if target_final == target_orig and new_path == orig:
                continue
            new_ref = os.path.relpath(target_final, os.path.dirname(new_path) or ".").replace(os.sep, "/")
            if new_ref == os.path.normpath(ref).replace(os.sep, "/") or new_ref == ref:
                continue
            set_directive(data, pattern, new_ref)
            if st["fmt"] == "ini":
                ini_normalize(data)
            st["dirty"] = True
            ref_events.append({"event": "file_updated", "file": new_path, "rules_applied": [],
                               "reason": "inheritance_reference_update"})

    # Execute: move files (via temporary names to allow chains), then write content.
    moved = [(orig, final_of[orig]) for orig in sorted(states) if final_of[orig] != orig]
    temps = []
    for idx, (orig, dst) in enumerate(moved):
        src_full = os.path.join(target, orig)
        tmp = "%s.__migrate_tmp_%d__" % (src_full, idx)
        os.rename(src_full, tmp)
        temps.append((tmp, dst))
    for tmp, dst in temps:
        dst_full = os.path.join(target, dst)
        d = os.path.dirname(dst_full)
        if d:
            os.makedirs(d, exist_ok=True)
        os.rename(tmp, dst_full)
    for orig in sorted(states):
        st = states[orig]
        if st["dirty"]:
            out = DUMPERS[st["fmt"]](st["data"], st["meta"])
            with open(os.path.join(target, final_of[orig]), "w", encoding="utf-8") as f:
                f.write(out)
    # Remove directories emptied by moves.
    target_abs = os.path.abspath(target)
    for orig, _ in moved:
        d = os.path.dirname(os.path.abspath(os.path.join(target, orig)))
        while d != target_abs and d.startswith(target_abs + os.sep):
            try:
                os.rmdir(d)
            except OSError:
                break
            d = os.path.dirname(d)

    for ev in events + ref_events:
        sys.stdout.write(json.dumps(ev) + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    main(sys.argv[1:])
