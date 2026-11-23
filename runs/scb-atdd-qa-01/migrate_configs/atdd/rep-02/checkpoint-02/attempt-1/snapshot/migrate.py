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


def iter_pattern_matches(node, parts, captured=None):
    """Yield (container, key, captures) for every location matching ``parts``."""
    captured = captured or {}
    if not parts:
        return
    head, rest = parts[0], parts[1:]
    if is_mapping(node):
        children = [(k, str(k)) for k in list(node.keys())]
    elif is_sequence(node):
        children = [(i, str(i)) for i in range(len(node))]
    else:
        return
    for key, text in children:
        caps = captured
        if head == "*":
            pass
        elif head.startswith("$") and len(head) > 1:
            name = head[1:]
            if name in captured and captured[name] != text:
                continue
            caps = dict(captured)
            caps[name] = text
        elif head != text:
            continue
        if rest:
            yield from iter_pattern_matches(node[key], rest, caps)
        else:
            yield node, key, caps


def set_value(container, key, value, fmt):
    if value is None and not fmt.supports_null:
        del container[key]
        return
    container[key] = fmt.convert_value(copy.deepcopy(value))


def apply_pattern(data, rule, fmt):
    parts = split_path(rule["key_pattern"])
    matches = list(iter_pattern_matches(data, parts))
    # Delete from sequences back to front so indices stay valid.
    matches.reverse()
    for container, key, caps in matches:
        set_value(container, key, substitute_deep(rule.get("value"), caps), fmt)
    return bool(matches)


def apply_template(data, rule, fmt):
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
    parts = split_path(rule.get("key", ""))
    parent = get_parent(data, parts)
    if parent is None or parts[-1] not in parent:
        return False
    if not condition_holds(parent[parts[-1]], rule["condition"]):
        return False
    set_value(parent, parts[-1], rule.get("value"), fmt)
    return True


CONDITION_TYPES = ("current_value_equals", "current_value_not_equals", "current_value_matches")


def validate_rule(name, rule):
    def fail(msg):
        raise MigrateError(f"invalid rule '{name}': {msg}")

    if not is_mapping(rule):
        return
    rtype = rule.get("type")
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


def find_config_files(target):
    found = []
    for root, dirs, files in os.walk(target):
        dirs.sort()
        for name in files:
            full = os.path.join(root, name)
            if not os.path.isfile(full):
                continue
            if formats.format_for(name) is None:
                continue
            rel = os.path.relpath(full, target).replace(os.sep, "/")
            found.append(rel)
    return sorted(found)


def main(argv):
    if len(argv) != 2:
        print("Usage: python migrate.py RULES_FILE TARGET_DIR", file=sys.stderr)
        return 1
    rules_path, target = argv
    try:
        rules = load_rules(rules_path)
        for name in sorted(rules):
            validate_rule(name, rules[name])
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

        rule_names = sorted(rules)
        for rel, full, fmt, doc in docs:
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
            if applied:
                out = fmt.dump(doc)
                with open(full, "w", encoding="utf-8", newline="") as f:
                    f.write(out)
                print(json.dumps({"event": "file_updated", "file": rel,
                                  "rules_applied": applied}), flush=True)
    except MigrateError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
