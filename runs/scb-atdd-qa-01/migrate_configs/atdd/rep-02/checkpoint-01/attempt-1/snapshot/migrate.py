#!/usr/bin/env python3
"""Apply transformation rules from a rules.json file to a tree of config files.

Usage: python migrate.py RULES_FILE TARGET_DIR
"""

import copy
import json
import os
import re
import sys
from collections.abc import Mapping, MutableMapping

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


def apply_rule(data, rule, fmt, rel_path):
    rtype = rule.get("type") if is_mapping(rule) else None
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
