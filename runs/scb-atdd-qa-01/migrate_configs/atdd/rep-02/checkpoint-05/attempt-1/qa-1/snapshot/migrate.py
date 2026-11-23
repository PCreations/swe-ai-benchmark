#!/usr/bin/env python3
"""Apply transformation rules from a rules.json file to a tree of config files.

Usage: python migrate.py RULES_FILE TARGET_DIR
"""

import copy
import json
import os
import re
import sys
from collections.abc import Mapping, MutableMapping, Sequence

import formats


class MigrateError(Exception):
    pass


# --------------------------------------------------------------------------
# glob matching
# --------------------------------------------------------------------------

def glob_to_regex(pattern):
    """Translate a Unix shell-style glob (with ``**`` support) to a regex.

    ``*`` and ``?`` never cross ``/``; ``**`` matches across directories and
    ``**/`` may match zero directories.
    """
    i, n = 0, len(pattern)
    out = []
    while i < n:
        c = pattern[i]
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                seg_start = i == 0 or pattern[i - 1] == "/"
                j = i + 2
                while j < n and pattern[j] == "*":
                    j += 1
                if seg_start and j < n and pattern[j] == "/":
                    out.append("(?:.*/)?")
                    i = j + 1
                elif seg_start and j == n:
                    out.append(".*")
                    i = j
                else:
                    out.append("[^/]*")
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
                body = pattern[i + 1:j]
                if body and body[0] in "!^":
                    body = "^" + body[1:]
                body = body.replace("\\", "\\\\")
                out.append("[" + body + "]")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile(r"\A" + "".join(out) + r"\Z", re.DOTALL)


def glob_match(pattern, rel_path):
    pattern = pattern.replace("\\", "/")
    while pattern.startswith("./"):
        pattern = pattern[2:]
    return glob_to_regex(pattern).match(rel_path) is not None


# --------------------------------------------------------------------------
# data helpers
# --------------------------------------------------------------------------

def is_mapping(x):
    return isinstance(x, Mapping)


def split_path(key):
    return [p for p in str(key).split(".")]


def get_parent(data, parts, create=False):
    """Return the mapping holding ``parts[-1]``, or None."""
    node = data
    for p in parts[:-1]:
        if not is_mapping(node):
            return None
        if p not in node:
            if not create:
                return None
            node[p] = {}
        node = node[p]
    return node if is_mapping(node) else None


def canonical(x, fmt):
    return json.dumps(formats.to_plain(fmt.canonical(x)), sort_keys=True, default=str)


def deep_merge(target, data):
    for k, v in data.items():
        if is_mapping(v) and k in target and is_mapping(target[k]):
            deep_merge(target[k], v)
        else:
            target[k] = copy.deepcopy(v)


def rename_in_mapping(mapping, old, new):
    """Rename ``old`` to ``new`` in ``mapping`` keeping its position."""
    value = mapping[old]
    if new in mapping:
        del mapping[new]
    keys = list(mapping.keys())
    pos = keys.index(old)
    if hasattr(mapping, "insert") and not isinstance(mapping, list):
        # ruamel CommentedMap
        try:
            del mapping[old]
            mapping.insert(pos, new, value)
            return
        except Exception:
            pass
    if formats.is_tomlkit(mapping):
        formats.tomlkit_rename(mapping, old, new)
        return
    # plain dict: rebuild preserving order
    items = [(k, mapping[k]) for k in keys]
    mapping.clear()
    for k, v in items:
        if k == old:
            mapping[new] = v
        else:
            mapping[k] = v


# --------------------------------------------------------------------------
# rules
# --------------------------------------------------------------------------

def apply_replace(data, rule, fmt):
    if has_selectors(rule.get("key", "")):
        matches = find_matches(data, rule["key"])
        for c, k, _ in reversed(matches):
            set_value(c, k, rule.get("value"), fmt)
        return bool(matches)
    parts = split_path(rule.get("key", ""))
    parent = get_parent(data, parts)
    if parent is None or parts[-1] not in parent:
        return False
    value = rule.get("value")
    if value is None and not fmt.supports_null:
        del parent[parts[-1]]
        return True
    parent[parts[-1]] = fmt.convert_value(copy.deepcopy(value))
    return True


def apply_rename(data, rule, fmt):
    old = split_path(rule.get("old_key", ""))
    new = split_path(rule.get("new_key", ""))
    old_parent = get_parent(data, old)
    if old_parent is None or old[-1] not in old_parent:
        return False
    if old == new:
        return False
    if old[:-1] == new[:-1]:
        rename_in_mapping(old_parent, old[-1], new[-1])
        return True
    new_parent = get_parent(data, new, create=True)
    if new_parent is None:
        return False
    value = old_parent[old[-1]]
    del old_parent[old[-1]]
    new_parent[new[-1]] = value
    return True


def apply_merge(data, rule, fmt, rel_path):
    pattern = rule.get("glob")
    if pattern is not None and not glob_match(pattern, rel_path):
        return False
    merge = rule.get("data")
    if not is_mapping(merge):
        return False
    deep_merge(data, fmt.convert_value(copy.deepcopy(merge)))
    return True


# --------------------------------------------------------------------------
# checkpoint 2 helpers
# --------------------------------------------------------------------------

_VAR_REF_RE = re.compile(r"\$\{([^}]*)\}")


def is_sequence(x):
    return isinstance(x, Sequence) and not isinstance(x, (str, bytes, bytearray))


def to_text(v):
    """Convert a config value to the string used in templates / regex tests."""
    v = formats.to_plain(v)
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return "null"
    if isinstance(v, (int, float)):
        return str(v)
    return json.dumps(v, default=str)


def substitute(template, variables):
    def repl(m):
        name = m.group(1)
        if name in variables:
            return variables[name]
        return m.group(0)
    return _VAR_REF_RE.sub(repl, template)


def substitute_deep(value, variables):
    if isinstance(value, str):
        return substitute(value, variables)
    if isinstance(value, dict):
        return {k: substitute_deep(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute_deep(v, variables) for v in value]
    return value


def lookup(data, key):
    """Return (found, value) for a dotted key path (mappings and list indices)."""
    if has_selectors(key):
        matches = find_matches(data, key)
        if not matches:
            return False, None
        container, k, _ = matches[0]
        return True, container[k]
    node = data
    for p in split_path(key):
        if is_mapping(node):
            if p not in node:
                return False, None
            node = node[p]
        elif is_sequence(node) and p.isdigit() and int(p) < len(node):
            node = node[int(p)]
        else:
            return False, None
    return True, node


def strict_equal(a, b):
    a = formats.to_plain(a)
    b = formats.to_plain(b)
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if type(a) is not type(b):
        if isinstance(a, dict) and isinstance(b, dict):
            pass
        elif isinstance(a, list) and isinstance(b, list):
            pass
        else:
            return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(strict_equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(strict_equal(x, y) for x, y in zip(a, b))
    return a == b


class PatternError(Exception):
    pass


def _parse_filter_value(raw):
    if raw == "true":
        return True
    if raw == "false":
        return False
    if raw == "null":
        return None
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        pass
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
        return raw[1:-1]
    return raw


def parse_path(path):
    """Parse a key path into segments.

    Segment kinds: ("key", name), ("wild",), ("index", n), ("filter", conds)
    where conds is a list of (key, raw, parsed).  ``[...]`` selectors are
    attached after the key they follow.
    """
    segs = []
    i, n = 0, len(path)
    buf = []
    pending_key = True  # whether we are at the start of a dotted segment

    def flush():
        segs.append(("key", "".join(buf)))
        buf.clear()

    while i < n:
        c = path[i]
        if c == "[":
            j = path.find("]", i)
            if j < 0:
                buf.append(path[i:])
                break
            if buf:
                flush()
            body = path[i + 1:j]
            if body == "*":
                segs.append(("wild",))
            elif body.isdigit():
                segs.append(("index", int(body)))
            elif body.startswith("?"):
                conds = []
                for part in body[1:].split("&"):
                    k, sep, v = part.partition("=")
                    if not sep:
                        raise PatternError(path)
                    k, v = k.strip(), v.strip()
                    conds.append((k, v, _parse_filter_value(v)))
                segs.append(("filter", conds))
            else:
                segs.append(("key", body))
            i = j + 1
            pending_key = False
            continue
        if c == ".":
            if buf or pending_key:
                flush()
            pending_key = True
            i += 1
            continue
        buf.append(c)
        pending_key = True
        i += 1
    if buf or pending_key:
        flush()
    return segs


def _filter_ok(elem, conds):
    if not is_mapping(elem):
        return False
    for k, raw, parsed in conds:
        if k not in elem:
            return False
        v = formats.to_plain(elem[k])
        if strict_equal(v, parsed):
            continue
        if isinstance(v, str) and v == raw:
            continue
        return False
    return True


def iter_matches(node, segs, captured=None, patterns=False):
    """Yield (container, key, captures) for every location matching ``segs``.

    With ``patterns`` true, plain ``*`` and ``$name`` segments act as
    wildcards (pattern_replace); otherwise plain segments are literal keys.
    """
    captured = captured or {}
    if not segs:
        return
    head, rest = segs[0], segs[1:]
    kind = head[0]
    children = []
    if kind == "key":
        name = head[1]
        if is_mapping(node):
            keys = list(node.keys())
        elif is_sequence(node):
            keys = list(range(len(node)))
        else:
            return
        for key in keys:
            text = str(key)
            caps = captured
            if patterns and name == "*":
                pass
            elif patterns and name.startswith("$") and len(name) > 1:
                var = name[1:]
                if var in captured and captured[var] != text:
                    continue
                caps = dict(captured)
                caps[var] = text
            elif name != text:
                continue
            children.append((key, caps))
    else:
        if not is_sequence(node):
            return
        if kind == "wild":
            children = [(i, captured) for i in range(len(node))]
        elif kind == "index":
            if head[1] < len(node):
                children = [(head[1], captured)]
        elif kind == "filter":
            children = [(i, captured) for i in range(len(node))
                        if _filter_ok(node[i], head[1])]
    for key, caps in children:
        if rest:
            yield from iter_matches(node[key], rest, caps, patterns)
        else:
            yield node, key, caps


def has_selectors(path):
    return "[" in str(path)


def find_matches(data, path, patterns=False):
    try:
        segs = parse_path(path)
    except PatternError:
        return []
    return list(iter_matches(data, segs, None, patterns))


def set_value(container, key, value, fmt):
    if value is None and not fmt.supports_null:
        del container[key]
        return
    container[key] = fmt.convert_value(copy.deepcopy(value))


def apply_pattern(data, rule, fmt):
    matches = find_matches(data, rule["key_pattern"], patterns=True)
    # Delete from sequences back to front so indices stay valid.
    matches.reverse()
    for container, key, caps in matches:
        set_value(container, key, substitute_deep(rule.get("value"), caps), fmt)
    return bool(matches)


def apply_template(data, rule, fmt):
    if has_selectors(rule.get("key", "")):
        targets = [(c, k) for c, k, _ in find_matches(data, rule["key"])
                   if isinstance(formats.to_plain(c[k]), str)]
        if not targets:
            return False
        values = {}
        for name, path in rule["variables"].items():
            found, v = lookup(data, path)
            if not found:
                return False
            values[name] = to_text(v)
        for c, k in targets:
            c[k] = fmt.convert_value(substitute(rule["template"], values))
        return True
    parts = split_path(rule.get("key", ""))
    parent = get_parent(data, parts)
    if parent is None or parts[-1] not in parent:
        return False
    if not isinstance(formats.to_plain(parent[parts[-1]]), str):
        return False
    values = {}
    for name, path in rule["variables"].items():
        found, v = lookup(data, path)
        if not found:
            return False
        values[name] = to_text(v)
    parent[parts[-1]] = fmt.convert_value(substitute(rule["template"], values))
    return True


def condition_holds(current, cond):
    if "current_value_equals" in cond and not strict_equal(current, cond["current_value_equals"]):
        return False
    if "current_value_not_equals" in cond and strict_equal(current, cond["current_value_not_equals"]):
        return False
    if "current_value_matches" in cond:
        if re.search(cond["current_value_matches"], to_text(current)) is None:
            return False
    return True


def apply_conditional(data, rule, fmt):
    if has_selectors(rule.get("key", "")):
        matches = [(c, k) for c, k, _ in find_matches(data, rule["key"])
                   if condition_holds(c[k], rule["condition"])]
        for c, k in reversed(matches):
            set_value(c, k, rule.get("value"), fmt)
        return bool(matches)
    parts = split_path(rule.get("key", ""))
    parent = get_parent(data, parts)
    if parent is None or parts[-1] not in parent:
        return False
    if not condition_holds(parent[parts[-1]], rule["condition"]):
        return False
    set_value(parent, parts[-1], rule.get("value"), fmt)
    return True


CONDITION_TYPES = ("current_value_equals", "current_value_not_equals", "current_value_matches")


VALIDATION_TYPES = ("require_keys", "validate_type", "validate_value",
                    "unique_array_values")
EXPECTED_TYPES = ("string", "number", "boolean", "array", "object", "null")
CONSTRAINT_KEYS = ("enum", "min", "max", "pattern", "length_min", "length_max")


def validate_validation_rule(rule, fail):
    rtype = rule.get("type")
    if rule.get("scope") != "validation":
        fail(f"{rtype} rule requires 'scope': 'validation'")
    if rtype not in VALIDATION_TYPES:
        fail(f"unknown validation rule type: {rtype}")

    def need_str(field):
        if not isinstance(rule.get(field), str) or not rule.get(field):
            fail(f"{rtype} requires a '{field}' field containing a string")

    if rtype == "require_keys":
        keys = rule.get("keys")
        if not isinstance(keys, list) or not keys or \
                not all(isinstance(k, str) and k for k in keys):
            fail("require_keys requires a non-empty 'keys' list of strings")
    elif rtype == "validate_type":
        need_str("key")
        if rule.get("expected_type") not in EXPECTED_TYPES:
            fail(f"invalid expected_type {rule.get('expected_type')!r}; must be one of "
                 + ", ".join(EXPECTED_TYPES))
    elif rtype == "validate_value":
        need_str("key")
        c = rule.get("constraint")
        if not isinstance(c, dict) or not any(k in c for k in CONSTRAINT_KEYS):
            fail("validate_value requires a 'constraint' object with at least one of "
                 + ", ".join(CONSTRAINT_KEYS))
        if "enum" in c and not isinstance(c["enum"], list):
            fail("'enum' constraint must be a list")
        for k in ("min", "max", "length_min", "length_max"):
            if k in c and not _is_number(c[k]):
                fail(f"'{k}' constraint must be a number")
        if "pattern" in c:
            if not isinstance(c["pattern"], str):
                fail("'pattern' constraint must be a string")
            try:
                re.compile(c["pattern"])
            except re.error as e:
                fail(f"invalid regex {c['pattern']!r} in 'pattern': {e}")
    elif rtype == "unique_array_values":
        need_str("array_path")
        need_str("field")


def validate_rule(name, rule):
    def fail(msg):
        raise MigrateError(f"invalid rule '{name}': {msg}")

    if not is_mapping(rule):
        return
    rtype = rule.get("type")
    if rtype in VALIDATION_TYPES or rule.get("scope") == "validation":
        validate_validation_rule(rule, fail)
        return
    if rtype == "pattern_replace":
        if "key_pattern" not in rule:
            fail("pattern_replace requires a 'key_pattern' field")
        if not isinstance(rule["key_pattern"], str):
            fail("'key_pattern' must be a string")
    elif rtype == "template_string":
        if not isinstance(rule.get("template"), str):
            fail("template_string requires a 'template' field containing a string")
        variables = rule.get("variables")
        if not isinstance(variables, dict):
            fail("template_string requires a 'variables' object")
        for var, path in variables.items():
            if not isinstance(path, str):
                fail(f"variable '{var}' must be a string key path")
    elif rtype == "conditional_replace":
        cond = rule.get("condition")
        if not isinstance(cond, dict):
            fail("conditional_replace requires a 'condition' block")
        if not any(c in cond for c in CONDITION_TYPES):
            fail("condition must contain at least one of " + ", ".join(CONDITION_TYPES))
        if "current_value_matches" in cond:
            pat = cond["current_value_matches"]
            if not isinstance(pat, str):
                fail("'current_value_matches' must be a regex string")
            try:
                re.compile(pat)
            except re.error as e:
                fail(f"invalid regex {pat!r} in 'current_value_matches': {e}")


def apply_rule(data, rule, fmt, rel_path):
    rtype = rule.get("type") if is_mapping(rule) else None
    if rtype == "pattern_replace":
        return apply_pattern(data, rule, fmt)
    if rtype == "template_string":
        return apply_template(data, rule, fmt)
    if rtype == "conditional_replace":
        return apply_conditional(data, rule, fmt)
    if rtype == "replace_value":
        return apply_replace(data, rule, fmt)
    if rtype == "rename_key":
        return apply_rename(data, rule, fmt)
    if rtype == "merge_data":
        return apply_merge(data, rule, fmt, rel_path)
    return False


# --------------------------------------------------------------------------
# validation rules (scope: "validation")
# --------------------------------------------------------------------------

def is_validation_rule(rule):
    return is_mapping(rule) and rule.get("scope") == "validation"


def _seg_text(seg):
    kind = seg[0]
    if kind == "key":
        return seg[1]
    if kind == "wild":
        return "[*]"
    if kind == "index":
        return f"[{seg[1]}]"
    return "[?" + "&".join(f"{k}={raw}" for k, raw, _ in seg[1]) + "]"


def _join_path(prefix, part, is_index):
    if is_index:
        return f"{prefix}[{part}]"
    return f"{prefix}.{part}" if prefix else str(part)


def iter_values(data, key):
    """Yield (concrete_path, value) for every location matching ``key``."""
    if not has_selectors(key):
        found, value = lookup(data, key)
        if found:
            yield key, value
        return
    try:
        segs = parse_path(key)
    except PatternError:
        return

    def walk(node, segs, prefix):
        if not segs:
            yield prefix, node
            return
        head, rest = segs[0], segs[1:]
        kind = head[0]
        if kind == "key":
            name = head[1]
            if is_mapping(node):
                if name in node:
                    yield from walk(node[name], rest, _join_path(prefix, name, False))
            elif is_sequence(node) and name.isdigit() and int(name) < len(node):
                yield from walk(node[int(name)], rest, _join_path(prefix, name, True))
            return
        if not is_sequence(node):
            return
        if kind == "wild":
            idxs = range(len(node))
        elif kind == "index":
            idxs = [head[1]] if head[1] < len(node) else []
        else:
            idxs = [i for i in range(len(node)) if _filter_ok(node[i], head[1])]
        for i in idxs:
            yield from walk(node[i], rest, _join_path(prefix, i, True))

    yield from walk(data, segs, "")


def type_name(value):
    v = formats.to_plain(value)
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, (list, tuple)):
        return "array"
    if isinstance(v, dict):
        return "object"
    return "string"


def _fmt_value(value):
    v = formats.to_plain(value)
    if isinstance(v, str):
        return f"'{v}'"
    return to_text(v)


def _fmt_num(n):
    return to_text(n)


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def check_value(path, value, constraint):
    errors = []
    v = formats.to_plain(value)
    if "enum" in constraint:
        allowed = constraint["enum"] if isinstance(constraint["enum"], list) else []
        if not any(strict_equal(v, a) for a in allowed):
            listing = ", ".join(to_text(a) for a in allowed)
            errors.append(f"value {_fmt_value(v)} at key '{path}' not in allowed "
                          f"values: [{listing}]")
    if _is_number(v):
        mn, mx = constraint.get("min"), constraint.get("max")
        if _is_number(mn) and v < mn:
            errors.append(f"value {_fmt_value(v)} at key '{path}' is less than min: "
                          f"{_fmt_num(mn)}")
        if _is_number(mx) and v > mx:
            errors.append(f"value {_fmt_value(v)} at key '{path}' exceeds max: "
                          f"{_fmt_num(mx)}")
    if isinstance(constraint.get("pattern"), str):
        text = to_text(v)
        try:
            ok = re.search(constraint["pattern"], text) is not None
        except re.error:
            ok = False
        if not ok:
            errors.append(f"value '{text}' at key '{path}' does not match pattern: "
                          f"{constraint['pattern']}")
    if isinstance(v, (str, list)):
        n = len(v)
        lmin, lmax = constraint.get("length_min"), constraint.get("length_max")
        if _is_number(lmin) and n < lmin:
            errors.append(f"value at key '{path}' length {n} is less than min length: "
                          f"{_fmt_num(lmin)}")
        if _is_number(lmax) and n > lmax:
            errors.append(f"value at key '{path}' length {n} is greater than max length: "
                          f"{_fmt_num(lmax)}")
    return errors


def run_validation_rule(data, rule):
    """Return the list of error messages produced by ``rule`` on ``data``."""
    if not is_mapping(data):
        data = {}
    rtype = rule.get("type")
    errors = []
    if rtype == "require_keys":
        keys = rule.get("keys") or []
        if isinstance(keys, str):
            keys = [keys]
        for key in keys:
            if not any(True for _ in iter_values(data, str(key))):
                errors.append(f"missing required key: {key}")
    elif rtype == "validate_type":
        expected = rule.get("expected_type")
        for path, value in iter_values(data, str(rule.get("key", ""))):
            got = type_name(value)
            if got != expected:
                errors.append(f"expected type {expected} at key '{path}', got {got}")
    elif rtype == "validate_value":
        constraint = rule.get("constraint")
        if is_mapping(constraint):
            for path, value in iter_values(data, str(rule.get("key", ""))):
                errors.extend(check_value(path, value, constraint))
    elif rtype == "unique_array_values":
        field = str(rule.get("field", ""))
        for path, arr in iter_values(data, str(rule.get("array_path", ""))):
            if not is_sequence(arr):
                continue
            seen, dups = [], []
            for elem in arr:
                found, val = lookup(elem, field) if is_mapping(elem) else (False, None)
                if not found:
                    continue
                val = formats.to_plain(val)
                if any(strict_equal(val, s) for s in seen):
                    if not any(strict_equal(val, d) for d in dups):
                        dups.append(val)
                else:
                    seen.append(val)
            if dups:
                errors.append(f"duplicate values for field '{field}' in array at "
                              f"'{path}': " + ", ".join(to_text(d) for d in dups))
    return errors


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def load_rules(path):
    if not os.path.isfile(path):
        raise MigrateError(f"rules file not found: {path}")
    try:
        with open(path, encoding="utf-8") as f:
            rules = json.load(f)
    except (OSError, ValueError):
        raise MigrateError(f"invalid rules file: {path}")
    if not isinstance(rules, dict):
        raise MigrateError(f"invalid rules file: {path}")
    return rules


# Real paths of the tool's own input files (rules / inheritance config).
# When they live inside the target directory they are not configs to migrate.
EXCLUDED_FILES = set()


def _excluded(full):
    return bool(EXCLUDED_FILES) and os.path.realpath(full) in EXCLUDED_FILES


def find_config_files(target):
    found = []
    for root, dirs, files in os.walk(target):
        dirs.sort()
        for name in files:
            full = os.path.join(root, name)
            if not os.path.isfile(full) or _excluded(full):
                continue
            if formats.format_for(name) is None:
                continue
            rel = os.path.relpath(full, target).replace(os.sep, "/")
            found.append(rel)
    return sorted(found)


def find_all_files(target):
    found = []
    for root, dirs, files in os.walk(target):
        dirs.sort()
        for name in files:
            full = os.path.join(root, name)
            if os.path.isfile(full) and not _excluded(full):
                found.append(os.path.relpath(full, target).replace(os.sep, "/"))
    return sorted(found)


# --------------------------------------------------------------------------
# inheritance
# --------------------------------------------------------------------------

def load_inheritance(path):
    def bad():
        return MigrateError(f"invalid inheritance config: {path}")
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        raise bad()
    if not isinstance(cfg, dict):
        raise bad()
    result = {}
    for ext, entry in cfg.items():
        if not isinstance(entry, dict):
            raise bad()
        pattern = entry.get("pattern")
        if not isinstance(pattern, str) or not pattern:
            raise bad()
        ext = str(ext).lower().lstrip(".")
        result[ext] = split_path(pattern)
        if ext == "yaml":
            result.setdefault("yml", result[ext])
        elif ext == "yml":
            result.setdefault("yaml", result[ext])
    return result


def directive_parts(inheritance, filename):
    ext = os.path.splitext(filename)[1].lower().lstrip(".")
    return inheritance.get(ext)


def get_directive(data, parts):
    parent = get_parent(data, parts)
    if parent is None or parts[-1] not in parent:
        return None
    value = formats.to_plain(parent[parts[-1]])
    return value if isinstance(value, str) else None


def get_directive_refs(data, parts):
    """Return the list of parent references (a string or a list of strings)."""
    parent = get_parent(data, parts)
    if parent is None or parts[-1] not in parent:
        return []
    value = formats.to_plain(parent[parts[-1]])
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and value and all(isinstance(v, str) for v in value):
        return list(value)
    return []


def remove_directive(data, parts):
    chain = [data]
    node = data
    for p in parts[:-1]:
        node = node[p]
        chain.append(node)
    del chain[-1][parts[-1]]
    for i in range(len(parts) - 1, 0, -1):
        if is_mapping(chain[i]) and len(chain[i]) == 0:
            del chain[i - 1][parts[i - 1]]
        else:
            break


def merge_parent(child, parent, fmt):
    """Add parent values into ``child`` where the child lacks them."""
    for k, v in parent.items():
        if k in child:
            if is_mapping(child[k]) and is_mapping(v):
                merge_parent(child[k], v, fmt)
        else:
            child[k] = fmt.convert_value(copy.deepcopy(v))


# real paths of every config loaded as a parent (at any depth of a chain)
RESOLVED_PARENTS = set()


def resolve_parent(full_path, display, inheritance, stack):
    """Load the parent config at ``full_path`` fully resolved, as plain data."""
    real = os.path.realpath(full_path)
    RESOLVED_PARENTS.add(real)
    names = [n for _, n in stack]
    if real in [r for r, _ in stack]:
        chain = " -> ".join(names + [display])
        raise MigrateError(f"circular dependency detected: {chain}")
    fmt = formats.format_for(os.path.basename(full_path))
    try:
        if fmt is None:
            raise ValueError
        with open(full_path, encoding="utf-8", newline="") as f:
            data = formats.to_plain(fmt.load(f.read()).data)
    except MigrateError:
        raise
    except Exception:
        raise MigrateError(f"failed to parse parent config: {display}")
    if data is None:
        data = {}
    if not is_mapping(data):
        raise MigrateError(f"failed to parse parent config: {display}")
    resolve_inheritance(data, full_path, inheritance,
                        stack + [(real, display)], plain=True)
    return data


class _PlainFmt:
    @staticmethod
    def convert_value(v):
        return v


def resolve_inheritance(data, full_path, inheritance, stack, fmt=None, plain=False,
                        keep_directive=False):
    """Resolve the inheritance directive of ``data`` in place.

    Returns True when a parent was merged in."""
    if not is_mapping(data):
        return False
    parts = directive_parts(inheritance, os.path.basename(full_path))
    if not parts:
        return False
    refs = get_directive_refs(data, parts)
    resolved = []
    for ref in refs:
        parent_path = os.path.join(os.path.dirname(full_path), ref)
        if os.path.isfile(parent_path):
            resolved.append(resolve_parent(parent_path, ref, inheritance, stack))
    if not resolved:
        return False
    if not keep_directive:
        remove_directive(data, parts)
    # later parents take precedence over earlier ones; the child over all
    for parent in reversed(resolved):
        merge_parent(data, parent, _PlainFmt if plain else fmt)
    return True


# --------------------------------------------------------------------------
# file relocation
# --------------------------------------------------------------------------

FILE_RULE_TYPES = ("path_rename", "content_rename", "relocate_files")
_PATH_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)|(\*)")


def is_file_rule(rule):
    return is_mapping(rule) and rule.get("scope") == "file"


def _split_braces(body):
    """Split a brace body on top-level commas."""
    parts, depth, cur = [], 0, ""
    for c in body:
        if c == "," and depth == 0:
            parts.append(cur)
            cur = ""
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        cur += c
    parts.append(cur)
    return parts


def expand_braces(pattern):
    """Expand ``{a,b}`` alternatives; raise ValueError when unbalanced."""
    depth = 0
    start = None
    for i, c in enumerate(pattern):
        if c == "{":
            if depth == 0:
                start = i
            depth += 1
        elif c == "}":
            depth -= 1
            if depth < 0:
                raise ValueError("unbalanced brace")
            if depth == 0:
                head, tail = pattern[:start], pattern[i + 1:]
                out = []
                for alt in _split_braces(pattern[start + 1:i]):
                    for rest in expand_braces(alt + tail):
                        out.append(head + rest)
                return out
    if depth != 0:
        raise ValueError("unbalanced brace")
    return [pattern]


def validate_glob(pattern):
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("empty pattern")
    for p in expand_braces(pattern):
        # unterminated character class
        i = 0
        while i < len(p):
            if p[i] == "[":
                j = i + 1
                if j < len(p) and p[j] in "!^":
                    j += 1
                if j < len(p) and p[j] == "]":
                    j += 1
                while j < len(p) and p[j] != "]":
                    j += 1
                if j >= len(p):
                    raise ValueError("unterminated character class")
                i = j
            i += 1
        glob_to_regex(p)


def file_glob_match(pattern, rel):
    return any(glob_match(p, rel) for p in expand_braces(pattern))


_PP_TOKEN_RE = re.compile(
    r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)|(\*\*+/?)|(\*)|(\?)|(\[[^\]/]+\])")


def _compile_one_path_pattern(pattern):
    out, names, pos = [], [], 0
    for m in _PP_TOKEN_RE.finditer(pattern):
        out.append(re.escape(pattern[pos:m.start()]))
        name = m.group(1) or m.group(2)
        idx = len(names)
        seg_start = m.start() == 0 or pattern[m.start() - 1] == "/"
        if name:
            if name in names:
                out.append(f"(?P={'v_' + name})")
                names.append(("ref", name))
            else:
                out.append(f"(?P<v_{name}>[^/]+?)")
                names.append(name)
        elif m.group(3) and seg_start and (m.group(3).endswith("/")
                                           or m.end() == len(pattern)):
            if m.group(3).endswith("/"):
                out.append(f"(?P<d{idx}>(?:[^/]+/)*?)")
            else:
                out.append(f"(?P<d{idx}>.*?)")
            names.append(("**",))
        elif m.group(3) or m.group(4):
            out.append(f"(?P<w{idx}>[^/]*?)")
            if m.group(3) and m.group(3).endswith("/"):
                out.append("/")
            names.append(None)
        elif m.group(5):
            out.append("[^/]")
            names.append(("lit",))
        else:
            body = m.group(6)[1:-1]
            if body[0] in "!^":
                body = "^" + body[1:]
            out.append("[" + body.replace("\\", "\\\\") + "]")
            names.append(("lit",))
        pos = m.end()
    out.append(re.escape(pattern[pos:]))
    return re.compile(r"\A" + "".join(out) + r"\Z", re.DOTALL), names


def compile_path_pattern(pattern):
    """Compile a checkpoint-2 style path pattern (``$var``, ``*``, ``**``)
    into a list of (regex, names) alternatives (one per brace expansion)."""
    pattern = pattern.replace("\\", "/")
    while pattern.startswith("./"):
        pattern = pattern[2:]
    return [_compile_one_path_pattern(p) for p in expand_braces(pattern)]


def match_path_pattern(compiled, rel):
    """Return (variables, stars, rest) or None.

    ``rest`` is the part of ``rel`` matched from the first ``**`` onwards
    (None when the pattern has no ``**``)."""
    for regex, names in compiled:
        m = regex.match(rel)
        if not m:
            continue
        variables, stars, rest = {}, [], None
        for i, name in enumerate(names):
            if name is None:
                stars.append(m.group(f"w{i}"))
            elif isinstance(name, str):
                variables[name] = m.group("v_" + name)
            elif name == ("**",) and rest is None:
                rest = rel[m.start(f"d{i}"):]
        return variables, stars, rest
    return None


def fill_path(template, variables, stars=()):
    stars = list(stars)

    def repl(m):
        name = m.group(1) or m.group(2)
        if name:
            return variables.get(name, m.group(0))
        return stars.pop(0) if stars else m.group(0)
    return _PATH_VAR_RE.sub(repl, template)


def norm_rel(path):
    p = os.path.normpath(path.replace("\\", "/")).replace(os.sep, "/")
    return "" if p == "." else p


def validate_file_rule(name, rule):
    def fail(msg):
        raise MigrateError(f"invalid rule '{name}': {msg}")

    def check_pattern(pat):
        try:
            validate_glob(pat)
            compile_path_pattern(pat)
        except (ValueError, re.error):
            raise MigrateError(f"invalid file pattern in rule '{name}': {pat}")

    rtype = rule.get("type")
    if rtype == "path_rename":
        for f in ("path_pattern", "new_path"):
            if not isinstance(rule.get(f), str) or not rule.get(f):
                fail(f"path_rename requires a '{f}' string")
        check_pattern(rule["path_pattern"])
    elif rtype == "content_rename":
        pat = rule.get("file_pattern")
        try:
            validate_glob(pat)
        except (ValueError, re.error):
            raise MigrateError(f"invalid file pattern in rule '{name}': {pat}")
        if not isinstance(rule.get("variables"), dict):
            fail("content_rename requires a 'variables' object")
        for var, path in rule["variables"].items():
            if not isinstance(path, str):
                fail(f"variable '{var}' must be a string key path")
        if not isinstance(rule.get("new_path"), str) or not rule.get("new_path"):
            fail("content_rename requires a 'new_path' string")
    elif rtype == "relocate_files":
        for f in ("source_pattern", "destination"):
            if not isinstance(rule.get(f), str) or not rule.get(f):
                fail(f"relocate_files requires a '{f}' string")
        check_pattern(rule["source_pattern"])


def _content_vars(data, variables):
    values = {}
    for var, key in variables.items():
        found, value = lookup(data, key) if is_mapping(data) else (False, None)
        if not found:
            return None
        values[var] = to_text(value)
    return values


def plan_rule_moves(rule, paths, origin, data_by_rel):
    """Return the sorted list of (src, dst) moves for one rule."""
    rtype = rule.get("type")
    moves = []
    if rtype in ("path_rename", "relocate_files"):
        key = "path_pattern" if rtype == "path_rename" else "source_pattern"
        compiled = compile_path_pattern(rule[key])
        for rel in sorted(paths):
            m = match_path_pattern(compiled, rel)
            if m is None:
                continue
            variables, stars, rest = m
            if rtype == "path_rename":
                dst = fill_path(rule["new_path"], variables, stars)
                if rest is not None and "**" in dst:
                    dst = dst.replace("**", rest.rsplit("/", 1)[0] if "/" in rest else "", 1)
            else:
                dest = fill_path(rule["destination"], variables)
                base = rest if rest else os.path.basename(rel)
                if dest.endswith("/") or formats.format_for(os.path.basename(dest)) is None:
                    dst = dest.rstrip("/") + "/" + base
                else:
                    dst = dest
            moves.append((rel, norm_rel(dst)))
    elif rtype == "content_rename":
        for rel in sorted(paths):
            if not file_glob_match(rule["file_pattern"], rel):
                continue
            if origin[rel] not in data_by_rel:
                continue
            values = _content_vars(data_by_rel.get(origin[rel]), rule["variables"])
            if values is None:
                continue
            dst = substitute(rule["new_path"], values)
            moves.append((rel, norm_rel(os.path.join(os.path.dirname(rel), dst))))
    return [(s, d) for s, d in moves if s != d]


def plan_relocations(file_rules, config_files, target, data_by_rel):
    """Simulate all file rules; returns the ordered list of moves.

    Raises MigrateError on any destination collision before anything moves."""
    origin = {rel: rel for rel in config_files}  # current path -> on-disk path
    on_disk = set(config_files)
    steps = []
    for name, rule in file_rules:
        moves = plan_rule_moves(rule, set(origin), origin, data_by_rel)
        if not moves:
            continue
        sources = {s for s, _ in moves}
        remaining = set(origin) - sources
        seen, collisions = set(), set()
        for _, dst in moves:
            if dst in seen or dst in remaining or dst == "" or (
                    dst not in origin and dst not in on_disk
                    and os.path.lexists(os.path.join(target, dst))):
                collisions.add(dst)
            else:
                # a path occupied on disk by an unmoved file is a collision too
                for prefix in _parents(dst):
                    if prefix in remaining or prefix in seen:
                        collisions.add(dst)
            seen.add(dst)
        if collisions:
            raise MigrateError(f"destination already exists: {max(collisions)}")
        new_origin = {k: v for k, v in origin.items() if k not in sources}
        for src, dst in moves:
            new_origin[dst] = origin[src]
            steps.append((src, dst))
        origin = new_origin
    return steps


def _parents(rel):
    parts = rel.split("/")
    return ["/".join(parts[:i]) for i in range(1, len(parts))]


def _remove_empty_dirs(target, rel_dir):
    root = os.path.realpath(target)
    while rel_dir:
        d = os.path.join(target, rel_dir)
        if os.path.realpath(d) == root:
            break
        try:
            os.rmdir(d)
        except OSError:
            break
        rel_dir = os.path.dirname(rel_dir)


def perform_relocations(steps, target):
    for src, dst in steps:
        full_dst = os.path.join(target, dst)
        os.makedirs(os.path.dirname(full_dst) or target, exist_ok=True)
        os.rename(os.path.join(target, src), full_dst)
        _remove_empty_dirs(target, os.path.dirname(src))
        print(json.dumps({"event": "file_relocated", "from": src, "to": dst}), flush=True)


def update_inheritance_refs(steps, target, inheritance):
    """Rewrite inheritance directives broken by relocations."""
    if not steps or not inheritance:
        return
    # final location of every moved file (by original path)
    final = {}
    current_to_orig = {}
    for src, dst in steps:
        orig = current_to_orig.pop(src, src)
        current_to_orig[dst] = orig
    for cur, orig in current_to_orig.items():
        final[orig] = cur
    for rel in find_config_files(target):
        parts = directive_parts(inheritance, os.path.basename(rel))
        if not parts:
            continue
        full = os.path.join(target, rel)
        fmt = formats.format_for(os.path.basename(rel))
        try:
            with open(full, encoding="utf-8", newline="") as f:
                doc = fmt.load(f.read())
        except Exception:
            continue
        if not is_mapping(doc.data):
            continue
        refs = get_directive_refs(doc.data, parts)
        if not refs:
            continue
        orig_self = current_to_orig.get(rel, rel)
        new_refs = []
        for ref in refs:
            referenced = norm_rel(os.path.join(os.path.dirname(orig_self), ref))
            if referenced.startswith("../") or referenced == "..":
                new_target = referenced
            else:
                new_target = final.get(referenced, referenced)
            if orig_self == rel and new_target == referenced:
                new_refs.append(ref)
                continue
            new_refs.append(os.path.relpath(new_target, os.path.dirname(rel) or ".")
                            .replace(os.sep, "/"))
        if new_refs == refs:
            continue
        container = get_parent(doc.data, parts)
        if is_sequence(container[parts[-1]]):
            seq = container[parts[-1]]
            for i, r in enumerate(new_refs):
                if seq[i] != r:
                    seq[i] = r
        else:
            set_value(container, parts[-1], new_refs[0], fmt)
        with open(full, "w", encoding="utf-8", newline="") as f:
            f.write(fmt.dump(doc))
        print(json.dumps({"event": "file_updated", "file": rel, "rules_applied": [],
                          "reason": "inheritance_reference_update"}), flush=True)


def parse_args(argv):
    positional = []
    inheritance = None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--inheritance":
            if i + 1 >= len(argv):
                return None
            inheritance = argv[i + 1]
            i += 2
            continue
        if a.startswith("--inheritance="):
            inheritance = a.split("=", 1)[1]
            i += 1
            continue
        positional.append(a)
        i += 1
    if len(positional) != 2:
        return None
    return positional[0], positional[1], inheritance


def main(argv):
    parsed = parse_args(argv)
    if parsed is None:
        print("Usage: python migrate.py RULES_FILE TARGET_DIR [--inheritance FILE]",
              file=sys.stderr)
        return 1
    rules_path, target, inheritance_path = parsed
    for p in (rules_path, inheritance_path):
        if p and os.path.isfile(p):
            EXCLUDED_FILES.add(os.path.realpath(p))
    try:
        rules = load_rules(rules_path)
        for name in sorted(rules):
            if is_file_rule(rules[name]):
                validate_file_rule(name, rules[name])
            else:
                validate_rule(name, rules[name])
        file_rules = [(n, rules[n]) for n in sorted(rules) if is_file_rule(rules[n])]
        inheritance = load_inheritance(inheritance_path) if inheritance_path else {}
        if not os.path.isdir(target):
            raise MigrateError(f"target directory not found: {target}")

        # Parse everything first so a broken file aborts before any writes.
        docs = []
        for rel in find_config_files(target):
            fmt = formats.format_for(rel)
            full = os.path.join(target, rel)
            try:
                with open(full, encoding="utf-8", newline="") as f:
                    text = f.read()
                doc = fmt.load(text)
            except Exception:
                raise MigrateError(f"failed to parse {os.path.join(target, rel)}")
            docs.append((rel, full, fmt, doc))

        # Configs that another config in the target directory inherits from
        # are only inheritance sources: they are not migrated on their own.
        # All inheritance is resolved (from the original files on disk)
        # before anything is written, so errors abort without writes.
        inherited = set()
        parents = set()
        if inheritance:
            for rel, full, fmt, doc in docs:
                parts = directive_parts(inheritance, os.path.basename(full))
                if parts and is_mapping(doc.data):
                    for ref in get_directive_refs(doc.data, parts):
                        pp = os.path.join(os.path.dirname(full), ref)
                        if os.path.isfile(pp):
                            parents.add(os.path.realpath(pp))
            for rel, full, fmt, doc in docs:
                stack = [(os.path.realpath(full), os.path.basename(full))]
                if resolve_inheritance(doc.data, full, inheritance, stack, fmt=fmt,
                                       keep_directive=bool(file_rules)):
                    inherited.add(rel)
            parents |= RESOLVED_PARENTS
        # Validation phase: after inheritance, before any transformation.
        validation_names = [n for n in sorted(rules) if is_validation_rule(rules[n])]
        if validation_names:
            failures = []
            for rel, full, fmt, doc in docs:
                if os.path.realpath(full) in parents:
                    continue
                plain = formats.to_plain(doc.data)
                for name in validation_names:
                    for err in run_validation_rule(plain, rules[name]):
                        failures.append({"event": "validation_failed", "file": rel,
                                         "rule": name, "error": err})
            if failures:
                for ev in failures:
                    print(json.dumps(ev), flush=True)
                return 1

        rule_names = [n for n in sorted(rules)
                      if not is_file_rule(rules[n]) and not is_validation_rule(rules[n])]
        pending = []
        for rel, full, fmt, doc in docs:
            if os.path.realpath(full) in parents:
                continue
            applied = []
            for name in rule_names:
                data = doc.data
                if not is_mapping(data):
                    if is_mapping(rules[name]) and rules[name].get("type") == "merge_data" \
                            and data is None:
                        doc.data = fmt.empty()
                        data = doc.data
                    else:
                        continue
                before = canonical(data, fmt)
                if apply_rule(data, rules[name], fmt, rel) and canonical(data, fmt) != before:
                    applied.append(name)
            # With file relocation rules, a file is only rewritten when a
            # content rule changed it (spec Example 5 vs Example 9).
            if applied or (rel in inherited and not file_rules):
                out = fmt.dump(doc)
                if rel in inherited and fmt is formats.TomlFormat:
                    # keep a blank line between merged top-level keys and tables
                    out = re.sub(r"(?m)^([^\[\s#][^\n]*\n)(\[)", r"\1\n\2", out)
                pending.append((full, out, {"event": "file_updated", "file": rel,
                                            "rules_applied": applied}))

        steps = []
        if file_rules:
            data_by_rel = {rel: doc.data for rel, _, _, doc in docs}
            steps = plan_relocations(file_rules, find_all_files(target), target,
                                     data_by_rel)
        for full, out, event in pending:
            with open(full, "w", encoding="utf-8", newline="") as f:
                f.write(out)
            print(json.dumps(event), flush=True)
        if steps:
            perform_relocations(steps, target)
            update_inheritance_refs(steps, target, inheritance)
    except MigrateError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
