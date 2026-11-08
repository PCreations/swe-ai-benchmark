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
# File relocation (checkpoint 4)
# ---------------------------------------------------------------------------

FILE_RULE_TYPES = ("path_rename", "content_rename", "relocate_files")
DEFAULT_REF_CFG = {"yaml": "extends", "json": "extends", "toml": "extends", "ini": "extends"}
NAME_RE = r"[A-Za-z_][A-Za-z0-9_]*"


def is_file_rule(rule):
    return isinstance(rule, Mapping) and rule.get("scope") == "file"


def pattern_is_valid(pattern):
    if not isinstance(pattern, str) or not pattern:
        return False
    depth = 0
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "{":
            depth += 1
        elif c == "}":
            if depth == 0:
                return False
            depth -= 1
        elif c == "[":
            j = pattern.find("]", i + 2 if i + 1 < n and pattern[i + 1] in "!^]" else i + 1)
            if j == -1:
                return False
            i = j
        i += 1
    return depth == 0


def expand_braces(pattern):
    m = re.search(r"\{([^{}]*)\}", pattern)
    if not m:
        return [pattern]
    out = []
    for alt in m.group(1).split(","):
        out.extend(expand_braces(pattern[:m.start()] + alt + pattern[m.end():]))
    return out


def file_glob_match(pattern, path):
    return any(glob_match(p, path) for p in expand_braces(pattern))


def validate_file_rules(rules):
    for name in sorted(rules):
        rule = rules[name]
        if not is_file_rule(rule):
            continue
        rtype = rule.get("type")
        field = {"path_rename": "path_pattern", "content_rename": "file_pattern",
                 "relocate_files": "source_pattern"}.get(rtype)
        if field is None:
            continue
        pat = rule.get(field)
        if not pattern_is_valid(pat):
            error("invalid file pattern in rule '%s': %s" % (name, pat if isinstance(pat, str) else json.dumps(pat)))


def compile_path_pattern(pattern):
    """Compile a path pattern ($var, ${var}, *, **) into (regex, star_groups)."""
    pattern = pattern.replace("\\", "/")
    while pattern.startswith("./"):
        pattern = pattern[2:]
    out = []
    seen = set()
    stars = []
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "$":
            m = re.match(r"\$(?:\{(%s)\}|(%s))" % (NAME_RE, NAME_RE), pattern[i:])
            if m:
                var = m.group(1) or m.group(2)
                if var in seen:
                    out.append("(?P=v_%s)" % var)
                else:
                    seen.add(var)
                    out.append("(?P<v_%s>[^/]+)" % var)
                i += m.end()
                continue
            out.append(re.escape(c))
            i += 1
        elif c == "*":
            g = "s%d" % len(stars)
            stars.append(g)
            if i + 1 < n and pattern[i + 1] == "*":
                at_start = i == 0 or pattern[i - 1] == "/"
                if at_start and i + 2 < n and pattern[i + 2] == "/":
                    out.append("(?P<%s>(?:[^/]+/)*)" % g)
                    i += 3
                    continue
                out.append("(?P<%s>.*)" % g)
                i += 2
                continue
            out.append("(?P<%s>[^/]*)" % g)
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(c))
            i += 1
    return re.compile("^" + "".join(out) + "$"), stars


def match_path_pattern(pattern, path):
    regex, stars = compile_path_pattern(pattern)
    m = regex.match(path)
    if not m:
        return None
    variables = {k[2:]: v for k, v in m.groupdict().items() if k.startswith("v_")}
    star_vals = [m.group(g) for g in stars]
    return variables, star_vals


def fill_template(template, variables, star_vals=()):
    star_iter = iter(star_vals)
    out = []
    i, n = 0, len(template)
    while i < n:
        c = template[i]
        if c == "$":
            m = re.match(r"\$(?:\{(%s)\}|(%s))" % (NAME_RE, NAME_RE), template[i:])
            if m:
                var = m.group(1) or m.group(2)
                if var in variables:
                    out.append(stringify(variables[var]))
                else:
                    out.append(m.group(0))
                i += m.end()
                continue
        if c == "*":
            j = i + 2 if template[i:i + 2] == "**" else i + 1
            val = next(star_iter, None)
            if val is not None:
                out.append(val)
                i = j
                continue
        out.append(c)
        i += 1
    return "".join(out)


def norm_rel(path):
    path = path.replace("\\", "/")
    p = os.path.normpath(path).replace(os.sep, "/")
    if p == ".":
        return ""
    return p


def compute_destination(rule, rel, entry):
    rtype = rule.get("type")
    if rtype == "path_rename":
        pat, new = rule.get("path_pattern"), rule.get("new_path")
        if not isinstance(pat, str) or not isinstance(new, str):
            return None
        m = match_path_pattern(pat, rel)
        if m is None:
            return None
        return norm_rel(fill_template(new, m[0], m[1]))
    if rtype == "relocate_files":
        pat, dest = rule.get("source_pattern"), rule.get("destination")
        if not isinstance(pat, str) or not isinstance(dest, str):
            return None
        m = match_path_pattern(pat, rel)
        if m is None:
            return None
        filled = fill_template(dest, m[0], m[1])
        base = rel.rsplit("/", 1)[-1]
        if filled.endswith("/") or filled == "" or os.path.splitext(filled)[1].lower() not in SUPPORTED:
            return norm_rel(os.path.join(filled, base))
        return norm_rel(filled)
    if rtype == "content_rename":
        pat, new = rule.get("file_pattern"), rule.get("new_path")
        variables = rule.get("variables") or {}
        if not isinstance(pat, str) or not isinstance(new, str) or not isinstance(variables, Mapping):
            return None
        if not file_glob_match(pat, rel):
            return None
        data = entry["data"]
        if not isinstance(data, Mapping):
            return None
        values = {}
        for var, keypath in variables.items():
            if not isinstance(keypath, str):
                return None
            ok, v = get_literal(data, split_path(keypath))
            if not ok:
                ok, v = lookup(data, keypath)
            if not ok or v is None or isinstance(v, (Mapping, list)):
                return None
            values[var] = v
        filled = fill_template(new, values)
        directory = rel.rsplit("/", 1)[0] if "/" in rel else ""
        return norm_rel(os.path.join(directory, filled))
    return None


def simulate_relocation(entries, file_rules, target):
    """Return (moves, final_map) after validating all destinations."""
    current = {e["orig"]: e for e in entries}  # current rel path -> entry
    tracked_orig = set(current)
    moves = []
    for name, rule in file_rules:
        planned = []
        for rel in sorted(current):
            dst = compute_destination(rule, rel, current[rel])
            if dst is None or dst == rel:
                continue
            if dst.startswith("../") or dst == ".." or os.path.isabs(dst):
                continue
            planned.append((rel, dst))
        if not planned:
            continue
        seen = set()
        for rel, dst in planned:
            disk = os.path.join(target, dst)
            if dst in seen or dst in current or (
                    os.path.lexists(disk) and dst not in tracked_orig):
                error("destination already exists: %s" % dst)
            # A parent directory component cannot be an existing file.
            parts = dst.split("/")
            for k in range(1, len(parts)):
                prefix = "/".join(parts[:k])
                if prefix in current or (os.path.isfile(os.path.join(target, prefix))
                                         and prefix not in tracked_orig):
                    error("destination already exists: %s" % dst)
            seen.add(dst)
        moved = {rel: current.pop(rel) for rel, _ in planned}
        for rel, dst in planned:
            current[dst] = moved[rel]
            moves.append((rel, dst))
    final = {e["orig"]: rel for rel, e in current.items()}
    return moves, final


def update_references(entries, final, cfg):
    events = []
    tracked = set(final)
    for e in entries:
        data = e["data"]
        if not isinstance(data, MutableMapping):
            continue
        orig = e["orig"]
        new_rel = final[orig]
        pattern = inheritance_pattern(cfg, orig, e["fmt"])
        if pattern is None:
            continue
        parts = split_path(pattern)
        found, ref = get_literal(data, parts)
        if not found or not isinstance(ref, str) or not ref.strip():
            continue
        if os.path.isabs(ref) or "://" in ref:
            continue
        old_dir = os.path.dirname(orig)
        target_old = norm_rel(os.path.join(old_dir, ref.replace("\\", "/")))
        if target_old == "" or target_old == ".." or target_old.startswith("../"):
            continue
        target_new = final.get(target_old, target_old) if target_old in tracked else target_old
        new_dir = os.path.dirname(new_rel)
        if target_new == target_old and new_dir == old_dir:
            continue
        new_ref = os.path.relpath(target_new, new_dir or ".").replace(os.sep, "/")
        if new_ref == ref:
            continue
        set_literal(data, parts, new_ref)
        e["ref_dirty"] = True
        events.append({"event": "file_updated", "file": new_rel, "rules_applied": [],
                       "reason": "inheritance_reference_update"})
    events.sort(key=lambda ev: ev["file"])
    return events


def set_literal(data, parts, value):
    cur = data
    for p in parts[:-1]:
        for k in cur.keys():
            if str(k) == p:
                cur = cur[k]
                break
    for k in list(cur.keys()):
        if str(k) == parts[-1]:
            cur[k] = value
            return


def perform_moves(entries, final, target):
    pending = [(e["orig"], final[e["orig"]]) for e in entries if final[e["orig"]] != e["orig"]]
    if not pending:
        return
    temps = []
    for idx, (src, dst) in enumerate(pending):
        tmp = os.path.join(target, ".__migrate_tmp_%d_%d" % (os.getpid(), idx))
        os.rename(os.path.join(target, src), tmp)
        temps.append((tmp, src, dst))
    for tmp, src, dst in temps:
        dst_full = os.path.join(target, dst)
        d = os.path.dirname(dst_full)
        if d:
            os.makedirs(d, exist_ok=True)
        os.rename(tmp, dst_full)
    root = os.path.abspath(target)
    for _, src, _ in temps:
        d = os.path.abspath(os.path.dirname(os.path.join(target, src)))
        while d != root and d.startswith(root + os.sep):
            try:
                os.rmdir(d)
            except OSError:
                break
            d = os.path.dirname(d)


# ---------------------------------------------------------------------------
# Validation rules (checkpoint 5)
# ---------------------------------------------------------------------------

VALIDATION_TYPES = ("require_keys", "validate_type", "validate_value", "unique_array_values")
TYPE_NAMES = ("string", "number", "boolean", "array", "object", "null")


def is_validation_rule(rule):
    return isinstance(rule, Mapping) and rule.get("scope") == "validation"


def check_validation_rules(rules):
    for name in sorted(rules):
        rule = rules[name]
        if not is_validation_rule(rule):
            continue
        rtype = rule.get("type")

        def fail(msg):
            error("invalid rule '%s' (%s): %s" % (name, rtype, msg))

        if rtype == "require_keys":
            keys = rule.get("keys")
            if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
                fail("'keys' must be a list of key paths")
        elif rtype == "validate_type":
            if not isinstance(rule.get("key"), str):
                fail("'key' must be a string")
            if rule.get("expected_type") not in TYPE_NAMES:
                fail("'expected_type' must be one of: %s" % ", ".join(TYPE_NAMES))
        elif rtype == "validate_value":
            if not isinstance(rule.get("key"), str):
                fail("'key' must be a string")
            cons = rule.get("constraint")
            if not isinstance(cons, Mapping):
                fail("'constraint' must be an object")
            if "enum" in cons and not isinstance(cons["enum"], list):
                fail("'enum' must be a list")
            if "pattern" in cons:
                if not isinstance(cons["pattern"], str):
                    fail("'pattern' must be a regex string")
                try:
                    re.compile(cons["pattern"])
                except re.error as e:
                    fail("invalid regex in 'pattern': %s" % e)
            for c in ("min", "max", "length_min", "length_max"):
                if c in cons and (not isinstance(cons[c], (int, float)) or isinstance(cons[c], bool)):
                    fail("'%s' must be a number" % c)
        elif rtype == "unique_array_values":
            if not isinstance(rule.get("array_path"), str):
                fail("'array_path' must be a string")
            if not isinstance(rule.get("field"), str):
                fail("'field' must be a string")


def _fmt_step(path, step):
    if step[0] == "name":
        return step[1] if not path else path + "." + step[1]
    return path + "[%d]" % step[1]


def resolve_concrete(data, key):
    """Return (found, missing): found = [(concrete_path, value)], missing = [concrete_path]."""
    steps = parse_path(key)
    found, missing = [], []

    def walk(node, idx, path):
        if idx == len(steps):
            found.append((path, node))
            return
        step = steps[idx]
        if step[0] == "name":
            comp = step[1]
            if isinstance(node, Mapping):
                for k in node.keys():
                    if str(k) == comp:
                        walk(node[k], idx + 1, _fmt_step(path, step))
                        return
            elif isinstance(node, list) and re.fullmatch(r"\d+", comp) and int(comp) < len(node):
                walk(node[int(comp)], idx + 1, path + "[%s]" % comp)
                return
            missing.append(_fmt_step(path, step))
            return
        if not isinstance(node, list):
            missing.append(path + "[" + ("*" if step[0] == "wild" else "?") + "]")
            return
        if step[0] == "index":
            i = step[1] + len(node) if step[1] < 0 else step[1]
            if not 0 <= i < len(node):
                missing.append(path + "[%d]" % step[1])
                return
        for i in _select(node, step):
            walk(node[i], idx + 1, path + "[%d]" % i)

    walk(data, 0, "")
    return found, missing


def type_name(v):
    v = to_plain(v)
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
    if isinstance(v, dict):
        return "object"
    return "string"


def fmt_value(v):
    v = to_plain(v)
    if isinstance(v, str):
        return "'%s'" % v
    return stringify(v)


def fmt_num(n):
    return stringify(n)


def as_number(v, fmt):
    v = to_plain(v)
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v
    if fmt == "ini" and isinstance(v, str):
        try:
            return int(v)
        except ValueError:
            try:
                return float(v)
            except ValueError:
                return None
    return None


def check_value(path, value, cons, fmt):
    errors = []
    v = to_plain(value)
    if "enum" in cons:
        allowed = cons["enum"]
        if not any(values_equal(v, a, fmt) for a in allowed):
            errors.append("value %s at key '%s' not in allowed values: [%s]" % (
                fmt_value(v), path, ", ".join(stringify(a) for a in allowed)))
    num = as_number(v, fmt)
    if "min" in cons and num is not None and num < cons["min"]:
        errors.append("value %s at key '%s' is less than min: %s" % (fmt_num(num), path, fmt_num(cons["min"])))
    if "max" in cons and num is not None and num > cons["max"]:
        errors.append("value %s at key '%s' exceeds max: %s" % (fmt_num(num), path, fmt_num(cons["max"])))
    if "pattern" in cons:
        s = stringify(v)
        if re.search(cons["pattern"], s) is None:
            errors.append("value '%s' at key '%s' does not match pattern: %s" % (s, path, cons["pattern"]))
    if isinstance(v, (str, list)):
        ln = len(v)
        if "length_min" in cons and ln < cons["length_min"]:
            errors.append("value at key '%s' length %d is less than min length: %s" % (
                path, ln, fmt_num(cons["length_min"])))
        if "length_max" in cons and ln > cons["length_max"]:
            errors.append("value at key '%s' length %d exceeds max length: %s" % (
                path, ln, fmt_num(cons["length_max"])))
    return errors


def run_validation(rule, data, fmt):
    rtype = rule.get("type")
    if data is None:
        data = {}
    errors = []
    if rtype == "require_keys":
        for key in rule.get("keys") or []:
            found, missing = resolve_concrete(data, key)
            if not found and not missing:
                continue  # wildcard over an empty array
            if "[" not in key:
                if missing:
                    errors.append("missing required key: %s" % key)
                continue
            for m in missing:
                errors.append("missing required key: %s" % m)
    elif rtype == "validate_type":
        expected = rule.get("expected_type")
        found, _ = resolve_concrete(data, rule["key"])
        for path, val in found:
            got = type_name(val)
            if got != expected:
                errors.append("expected type %s at key '%s', got %s" % (expected, path, got))
    elif rtype == "validate_value":
        found, _ = resolve_concrete(data, rule["key"])
        for path, val in found:
            errors.extend(check_value(path, val, rule.get("constraint") or {}, fmt))
    elif rtype == "unique_array_values":
        field = rule["field"]
        found, _ = resolve_concrete(data, rule["array_path"])
        for path, arr in found:
            if not isinstance(arr, list):
                continue
            seen, dups = [], []
            for elem in arr:
                ok, v = get_literal(elem, split_path(field))
                if not ok:
                    ok, v = lookup(elem, field) if isinstance(elem, (Mapping, list)) else (False, None)
                if not ok:
                    continue
                fp = json.dumps(to_plain(v), sort_keys=True)
                if fp in seen:
                    if fp not in [d[0] for d in dups]:
                        dups.append((fp, v))
                else:
                    seen.append(fp)
            if dups:
                errors.append("duplicate values for field '%s' in array at '%s': %s" % (
                    field, path, ", ".join(stringify(v) for _, v in dups)))
    return errors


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
    validate_file_rules(rules)
    check_validation_rules(rules)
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

    # Phase 2: validation (after inheritance, before transformations).
    validation_rules = [(n, r) for n, r in ordered if is_validation_rule(r)]
    if validation_rules:
        failures = []
        for entry in loaded:
            rel, fmt, data = entry[0], entry[2], entry[3]
            for name, rule in validation_rules:
                try:
                    errs = run_validation(rule, data, fmt)
                except Exception:  # noqa: BLE001
                    errs = []
                for msg in errs:
                    failures.append({"event": "validation_failed", "file": rel, "rule": name, "error": msg})
        if failures:
            for ev in failures:
                sys.stdout.write(json.dumps(ev) + "\n")
            sys.stdout.flush()
            return 1

    content_rules = [(n, r) for n, r in ordered if not is_file_rule(r) and not is_validation_rule(r)]
    file_rules = [(n, r) for n, r in ordered if is_file_rule(r)]
    outputs = []
    entries = []
    for rel, full, fmt, data, meta, inherited in loaded:
        applied = []
        for name, rule in content_rules:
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
        entry = {
            "orig": rel, "full": full, "fmt": fmt, "data": data, "meta": meta,
            "dirty": bool(applied or inherited), "inherited": inherited,
        }
        entries.append(entry)
        if applied or inherited:
            outputs.append({"event": "file_updated", "file": rel, "rules_applied": applied})

    # Phase 3: simulate file relocation (validates everything before writing).
    moves, final = simulate_relocation(entries, file_rules, target)
    for src_rel, dst_rel in moves:
        outputs.append({"event": "file_relocated", "from": src_rel, "to": dst_rel})

    ref_events = []
    if moves:
        ref_cfg = inherit_cfg if inherit_cfg else DEFAULT_REF_CFG
        ref_events = update_references(entries, final, ref_cfg)

    # Write content changes in place, then perform moves, then reference updates.
    for e in entries:
        if e["dirty"]:
            text = dump_file(e["data"], e["fmt"], e["meta"])
            if e["inherited"] and e["fmt"] == "toml":
                text = space_toml_tables(text)
            with open(e["full"], "w", encoding="utf-8") as f:
                f.write(text)
    perform_moves(entries, final, target)
    for e in entries:
        if e.get("ref_dirty"):
            text = dump_file(e["data"], e["fmt"], e["meta"])
            if e["fmt"] == "toml" and e["inherited"]:
                text = space_toml_tables(text)
            with open(os.path.join(target, final[e["orig"]]), "w", encoding="utf-8") as f:
                f.write(text)
    outputs.extend(ref_events)

    for ev in outputs:
        sys.stdout.write(json.dumps(ev) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
