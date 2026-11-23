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


def resolve_inheritance(data, full_path, inheritance, stack, fmt=None, plain=False):
    """Resolve the inheritance directive of ``data`` in place.

    Returns True when a parent was merged in."""
    if not is_mapping(data):
        return False
    parts = directive_parts(inheritance, os.path.basename(full_path))
    if not parts:
        return False
    ref = get_directive(data, parts)
    if ref is None:
        return False
    parent_path = os.path.join(os.path.dirname(full_path), ref)
    if not os.path.isfile(parent_path):
        return False
    parent = resolve_parent(parent_path, ref, inheritance, stack)
    remove_directive(data, parts)
    merge_parent(data, parent, _PlainFmt if plain else fmt)
    return True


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
    try:
        rules = load_rules(rules_path)
        for name in sorted(rules):
            validate_rule(name, rules[name])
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
                    ref = get_directive(doc.data, parts)
                    if ref is not None:
                        pp = os.path.join(os.path.dirname(full), ref)
                        if os.path.isfile(pp):
                            parents.add(os.path.realpath(pp))
            for rel, full, fmt, doc in docs:
                stack = [(os.path.realpath(full), os.path.basename(full))]
                if resolve_inheritance(doc.data, full, inheritance, stack, fmt=fmt):
                    inherited.add(rel)
            parents |= RESOLVED_PARENTS
        rule_names = sorted(rules)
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
            if applied or rel in inherited:
                out = fmt.dump(doc)
                if rel in inherited and fmt is formats.TomlFormat:
                    # keep a blank line between merged top-level keys and tables
                    out = re.sub(r"(?m)^([^\[\s#][^\n]*\n)(\[)", r"\1\n\2", out)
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
