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
    if "[" in str(key):
        steps = parse_path(key)
        for container, k, _ in match_steps(data, steps, literal=True):
            set_value(container, k, rule.get("value"), fmt, len(steps))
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
    if "[" in str(old_key) or "[" in str(new_key):
        old_steps = parse_path(old_key)
        new_steps = parse_path(new_key)
        if old_steps == new_steps or old_steps[:-1] != new_steps[:-1]:
            return
        if old_steps[-1][0] != "name" or new_steps[-1][0] != "name":
            return
        old_k, new_k = old_steps[-1][1], new_steps[-1][1]
        for node in resolve_nodes(data, old_steps[:-1]):
            if isinstance(node, MutableMapping) and old_k in node:
                rename_in_place(node, old_k, new_k)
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


def _parse_filter_value(raw):
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        return raw[1:-1], True
    if raw == "true":
        return True, False
    if raw == "false":
        return False, False
    if raw == "null":
        return None, False
    if re.fullmatch(r"[-+]?\d+", raw):
        return int(raw), False
    if re.fullmatch(r"[-+]?(\d+\.\d*|\.\d+|\d+)([eE][-+]?\d+)?", raw):
        try:
            return float(raw), False
        except ValueError:
            pass
    return raw, False


def parse_selector(body):
    body = body.strip()
    if body == "*":
        return ("wild",)
    if re.fullmatch(r"-?\d+", body):
        return ("index", int(body))
    if body.startswith("?"):
        conds = []
        for part in body[1:].split("&"):
            if "=" not in part:
                return None
            k, raw = part.split("=", 1)
            k = k.strip()
            raw = raw.strip()
            if not k:
                return None
            parsed, quoted = _parse_filter_value(raw)
            if quoted:
                raw = parsed
            conds.append((k, raw, parsed, quoted))
        return ("filter", conds)
    return None


def parse_path(s):
    """Parse a key path into steps: ('name', comp) or selector tuples."""
    s = str(s)
    steps = []
    buf = ""
    after_sel = False
    i, n = 0, len(s)
    while i < n:
        c = s[i]
        if c == "[":
            j = s.find("]", i)
            sel = parse_selector(s[i + 1:j]) if j != -1 else None
            if sel is None:
                buf += c
                after_sel = False
                i += 1
                continue
            if buf:
                steps.append(("name", buf))
            steps.append(sel)
            buf = ""
            after_sel = True
            i = j + 1
            continue
        if c == ".":
            if not (after_sel and buf == ""):
                steps.append(("name", buf))
            buf = ""
            after_sel = False
            i += 1
            continue
        buf += c
        after_sel = False
        i += 1
    if buf or not after_sel:
        steps.append(("name", buf))
    return steps


def _filter_value_matches(val, raw, parsed, quoted):
    v = to_plain(val)
    if quoted:
        return isinstance(v, str) and v == parsed
    if isinstance(parsed, bool) or parsed is None:
        if v is parsed:
            return True
        return isinstance(v, str) and v == raw
    if isinstance(parsed, (int, float)):
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v == parsed:
            return True
        return isinstance(v, str) and v == raw
    if isinstance(v, (dict, list)):
        return False
    return stringify(v) == raw


def _element_matches(elem, conds):
    if not isinstance(elem, Mapping):
        return False
    for k, raw, parsed, quoted in conds:
        found = False
        for ek in elem.keys():
            if str(ek) == k:
                found = True
                if not _filter_value_matches(elem[ek], raw, parsed, quoted):
                    return False
                break
        if not found:
            return False
    return True


def _select(node, sel):
    if not isinstance(node, list):
        return []
    kind = sel[0]
    if kind == "wild":
        return list(range(len(node)))
    if kind == "index":
        i = sel[1]
        if i < 0:
            i += len(node)
        return [i] if 0 <= i < len(node) else []
    if kind == "filter":
        return [i for i, e in enumerate(node) if _element_matches(e, sel[1])]
    return []


def match_steps(data, steps, literal=False):
    """Return (container, key, captures) for every path matching steps."""
    results = []
    if not steps:
        return results

    def walk(node, idx, caps):
        step = steps[idx]
        last = idx == len(steps) - 1
        cands = []
        if step[0] == "name":
            comp = step[1]
            if literal:
                if isinstance(node, Mapping):
                    for k in node.keys():
                        if str(k) == comp:
                            cands.append((k, caps))
                            break
                elif isinstance(node, list) and re.fullmatch(r"\d+", comp) and int(comp) < len(node):
                    cands.append((int(comp), caps))
            else:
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
                    cands.append((key, new_caps))
        else:
            cands = [(i, caps) for i in _select(node, step)]
        for key, c in cands:
            if last:
                results.append((node, key, c))
            else:
                walk(node[key], idx + 1, c)

    walk(data, 0, {})
    return results


def match_pattern(data, pattern):
    return match_steps(data, parse_path(pattern), literal=False)


def match_key(data, key):
    return match_steps(data, parse_path(key), literal=True)


def resolve_nodes(data, steps):
    if not steps:
        return [data]
    return [c[k] for c, k, _ in match_steps(data, steps, literal=True)]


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
    steps = parse_path(pattern)
    for container, key, caps in match_steps(data, steps, literal=False):
        value = substitute_value(rule.get("value"), caps)
        set_value(container, key, value, fmt, len(steps))


def lookup(data, key):
    matches = match_key(data, key)
    if not matches:
        return False, None
    c, k, _ = matches[0]
    return True, c[k]


def apply_template(data, rule, fmt):
    key = rule.get("key")
    if not isinstance(key, str):
        return
    targets = [(c, k) for c, k, _ in match_key(data, key) if isinstance(c[k], str)]
    if not targets:
        return
    values = {}
    for name, path in rule.get("variables", {}).items():
        ok, v = lookup(data, path)
        if not ok:
            return
        values[name] = v
    result = substitute(rule["template"], values)
    for c, k in targets:
        c[k] = result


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
    steps = parse_path(key)
    for parent, k, _ in match_steps(data, steps, literal=True):
        if condition_holds(parent[k], rule["condition"], fmt):
            set_value(parent, k, rule.get("value"), fmt, len(steps))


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
# Inheritance
# ---------------------------------------------------------------------------

INHERIT_TYPES = {"yaml": "yaml", "yml": "yaml", "json": "json", "toml": "toml", "ini": "ini"}


def load_inheritance_config(path):
    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError, UnicodeDecodeError):
        error("invalid inheritance config: %s" % path)
    if not isinstance(cfg, dict):
        error("invalid inheritance config: %s" % path)
    result = {}
    for ext, spec in cfg.items():
        if ext not in INHERIT_TYPES or not isinstance(spec, dict):
            error("invalid inheritance config: %s" % path)
        pattern = spec.get("pattern")
        if not isinstance(pattern, str) or not pattern.strip():
            error("invalid inheritance config: %s" % path)
        result[ext] = pattern
    return result


def inheritance_pattern(cfg, path, fmt):
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    if ext in cfg:
        return cfg[ext]
    if fmt in cfg:
        return cfg[fmt]
    return None


def get_literal(data, parts):
    cur = data
    for p in parts:
        if not isinstance(cur, Mapping):
            return False, None
        for k in cur.keys():
            if str(k) == p:
                cur = cur[k]
                break
        else:
            return False, None
    return True, cur


def remove_directive(data, parts):
    chain = [data]
    cur = data
    for p in parts[:-1]:
        if not isinstance(cur, MutableMapping) or p not in cur:
            return
        cur = cur[p]
        chain.append(cur)
    if not isinstance(cur, MutableMapping) or parts[-1] not in cur:
        return
    del cur[parts[-1]]
    # Remove now-empty parent objects (never the root).
    for i in range(len(parts) - 1, 0, -1):
        node = chain[i]
        if isinstance(node, Mapping) and len(node) == 0:
            del chain[i - 1][parts[i - 1]]
        else:
            break


def convert_for_format(value, fmt, depth):
    if fmt == "ini":
        if isinstance(value, Mapping):
            if depth == 0:
                return {str(k): ini_value(to_plain(v)) for k, v in value.items()}
            return ini_value(to_plain(value))
        return ini_value(to_plain(value))
    if fmt == "toml":
        return to_plain(value)
    if fmt == "json":
        return to_plain(value)
    return copy.deepcopy(value)


def _strip_none(value):
    if isinstance(value, dict):
        return {k: _strip_none(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_strip_none(v) for v in value if v is not None]
    return value


def inherit_merge(child, parent, fmt, depth=0):
    """Add parent's keys into child where child doesn't define them."""
    for pk, pv in parent.items():
        ck = None
        for k in child.keys():
            if str(k) == str(pk):
                ck = k
                break
        if ck is not None:
            cv = child[ck]
            if isinstance(cv, MutableMapping) and isinstance(pv, Mapping):
                inherit_merge(cv, pv, fmt, depth + 1)
            continue
        if pv is None and fmt == "toml":
            continue
        val = convert_for_format(pv, fmt, depth)
        if fmt == "toml":
            val = _strip_none(val)
        child[pk] = val


TOML_HEADER_RE = re.compile(r"^\[\[?\s*[A-Za-z0-9_\-]+(\s*\.\s*[A-Za-z0-9_\-]+)*\s*\]\]?\s*(#.*)?$")


def space_toml_tables(text):
    """Ensure table headers are separated from preceding content by a blank line."""
    lines = text.split("\n")
    out = []
    for line in lines:
        if TOML_HEADER_RE.match(line) and out and out[-1].strip() != "":
            prev = out[-1].lstrip()
            if not prev.startswith("#"):
                out.append("")
        out.append(line)
    text = "\n".join(out)
    return text.lstrip("\n")


def resolve_inheritance(data, path, fmt, cfg, chain, names):
    """Resolve inheritance in-place. Returns (data, changed)."""
    pattern = inheritance_pattern(cfg, path, fmt)
    if pattern is None or not isinstance(data, MutableMapping):
        return data, False
    parts = split_path(pattern)
    found, ref = get_literal(data, parts)
    if not found or not isinstance(ref, str) or not ref:
        return data, False
    parent_path = os.path.normpath(os.path.join(os.path.dirname(path), ref))
    real = os.path.realpath(parent_path)
    if real in chain:
        error("circular dependency detected: %s" % " -> ".join(names + [os.path.basename(parent_path)]))
    if not os.path.isfile(parent_path):
        return data, False
    pext = os.path.splitext(parent_path)[1].lower()
    pfmt = SUPPORTED.get(pext, fmt)
    try:
        pdata, _ = load_file(parent_path, pfmt)
    except ParseError:
        error("failed to parse parent config: %s" % os.path.basename(parent_path))
    if pdata is None:
        pdata = {}
    if not isinstance(pdata, Mapping):
        error("failed to parse parent config: %s" % os.path.basename(parent_path))
    pdata, _ = resolve_inheritance(
        pdata, parent_path, pfmt, cfg, chain + [real], names + [os.path.basename(parent_path)]
    )
    inherit_merge(data, pdata, fmt)
    remove_directive(data, parts)
    return data, True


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
    positional = []
    inheritance_path = None
    args = list(argv[1:])
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--inheritance":
            if i + 1 >= len(args):
                print("Usage: python migrate.py RULES_FILE TARGET_DIR [--inheritance FILE]", file=sys.stderr)
                return 1
            inheritance_path = args[i + 1]
            i += 2
            continue
        if a.startswith("--inheritance="):
            inheritance_path = a.split("=", 1)[1]
            i += 1
            continue
        positional.append(a)
        i += 1
    if len(positional) != 2:
        print("Usage: python migrate.py RULES_FILE TARGET_DIR [--inheritance FILE]", file=sys.stderr)
        return 1
    rules_path, target = positional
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
    inherit_cfg = None
    if inheritance_path is not None:
        inherit_cfg = load_inheritance_config(inheritance_path)
    if not os.path.isdir(target):
        error("target directory not found: %s" % target)

    files = collect_files(target)
    loaded = []
    for rel, full, fmt in files:
        try:
            data, meta = load_file(full, fmt)
        except ParseError:
            error("failed to parse %s" % os.path.join(target, rel))
        loaded.append([rel, full, fmt, data, meta, False])

    if inherit_cfg:
        for entry in loaded:
            rel, full, fmt, data = entry[0], entry[1], entry[2], entry[3]
            data, changed = resolve_inheritance(
                data, full, fmt, inherit_cfg, [os.path.realpath(full)], [os.path.basename(full)]
            )
            entry[3] = data
            entry[5] = changed

    ordered = sorted(rules.items(), key=lambda kv: kv[0])
    outputs = []
    for rel, full, fmt, data, meta, inherited in loaded:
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
        if applied or inherited:
            text = dump_file(data, fmt, meta)
            if inherited and fmt == "toml":
                text = space_toml_tables(text)
            with open(full, "w", encoding="utf-8") as f:
                f.write(text)
            outputs.append({"event": "file_updated", "file": rel, "rules_applied": applied})

    for ev in outputs:
        sys.stdout.write(json.dumps(ev) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
