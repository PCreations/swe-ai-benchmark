#!/usr/bin/env python3
"""Apply transformation rules from a rules.json file to a tree of config files.

Usage: python migrate.py rules.json /path/to/configs [--inheritance inheritance.json]
"""
import configparser
import io
import json
import os
import re
import sys
from collections.abc import MutableMapping

try:  # format-preserving YAML
    from ruamel.yaml import YAML as _RuamelYAML
except ImportError:  # pragma: no cover
    _RuamelYAML = None

try:  # format-preserving TOML
    import tomlkit
except ImportError:  # pragma: no cover
    tomlkit = None


class ParseError(Exception):
    pass


SUPPORTED_EXTENSIONS = {
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".ini": "ini",
}


# --------------------------------------------------------------------------- glob


def glob_to_regex(pattern):
    """Translate a Unix shell-style glob (with ``**`` support) into a regex.

    ``*`` and ``?`` do not cross ``/``; ``**`` matches across directories and
    ``**/`` may match zero directories.
    """
    i, n = 0, len(pattern)
    out = []
    depth = 0
    while i < n:
        c = pattern[i]
        if c == "{" and _glob_valid(pattern):
            depth += 1
            out.append("(?:")
        elif c == "}" and depth > 0:
            depth -= 1
            out.append(")")
        elif c == "," and depth > 0:
            out.append("|")
        elif c == "*":
            if pattern.startswith("**", i):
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
    return re.compile("^" + "".join(out) + r"\Z", re.S)


def _glob_valid(pattern):
    """Return False for globs with unbalanced braces or unterminated classes."""
    depth = 0
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth < 0:
                return False
        elif c == "[":
            j = i + 1
            if j < n and pattern[j] in "!^":
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            if j >= n:
                return False
            i = j
        i += 1
    return depth == 0


def validate_glob(pattern):
    return isinstance(pattern, str) and bool(pattern) and _glob_valid(pattern)


def glob_match(pattern, rel_path):
    return glob_to_regex(pattern).match(rel_path) is not None


# --------------------------------------------------------------------------- data ops


def _is_map(obj):
    return isinstance(obj, MutableMapping)


def _canon(value):
    """Canonical representation used to detect real changes."""
    try:
        return json.dumps(_to_plain(value), sort_keys=True, default=str)
    except Exception:  # pragma: no cover
        return repr(value)


def _to_plain(value):
    if _is_map(value):
        return {str(k): _to_plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_plain(v) for v in value]
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value)
    if isinstance(value, str):
        return str(value)
    return value


def _resolve_parent(data, path):
    """Return (parent_mapping, last_key) for a dotted path, or (None, None)."""
    parts = path.split(".")
    node = data
    for part in parts[:-1]:
        if not _is_map(node) or part not in node:
            return None, None
        node = node[part]
    if not _is_map(node):
        return None, None
    return node, parts[-1]


def replace_value(data, key, value, convert):
    if "[" in key:
        changed = False
        for container, k, _ in match_path(data, key):
            if _set_at(container, k, convert(value)):
                changed = True
        return changed
    parent, last = _resolve_parent(data, key)
    if parent is None or last not in parent:
        return False
    new = convert(value)
    if _canon(parent[last]) == _canon(new):
        return False
    parent[last] = new
    return True


def _rename_in_place(mapping, old, new):
    """Rename a key keeping its position where possible."""
    if hasattr(mapping, "insert") and not _is_tomlkit(mapping):
        # ruamel CommentedMap
        keys = list(mapping.keys())
        pos = keys.index(old)
        value = mapping.pop(old)
        if new in mapping:
            del mapping[new]
            keys = list(mapping.keys())
            pos = min(pos, len(keys))
        mapping.insert(pos, new, value)
        return
    if _is_tomlkit(mapping):
        value = mapping[old]
        items = list(mapping.items())
        # Only scalars can safely be re-ordered in tomlkit without moving tables.
        try:
            for k, _ in items:
                del mapping[k]
            for k, v in items:
                if k == old:
                    mapping[new] = v
                elif k != new:
                    mapping[k] = v
        except Exception:  # pragma: no cover - fall back to append
            mapping[new] = value
        return
    items = list(mapping.items())
    mapping.clear()
    for k, v in items:
        if k == old:
            mapping[new] = v
        elif k != new:
            mapping[k] = v


def _is_tomlkit(obj):
    return type(obj).__module__.startswith("tomlkit")


def rename_key(data, old_key, new_key, convert):
    if "[" in old_key or "[" in new_key:
        return _rename_key_array(data, old_key, new_key)
    parent, last = _resolve_parent(data, old_key)
    if parent is None or last not in parent:
        return False
    if old_key == new_key:
        return False
    new_parts = new_key.split(".")
    old_parts = old_key.split(".")
    if new_parts[:-1] == old_parts[:-1]:
        _rename_in_place(parent, last, new_parts[-1])
        return True
    # Different parent: make sure the destination parent is reachable/creatable.
    node = data
    for part in new_parts[:-1]:
        if part in node:
            if not _is_map(node[part]):
                return False
        node = node[part] if part in node else None
        if node is None:
            break
    value = parent.pop(last)
    node = data
    for part in new_parts[:-1]:
        if part not in node:
            node[part] = convert({})
        node = node[part]
    node[new_parts[-1]] = value
    return True


def _split_last(path):
    """Split a path into (prefix, last_key) at the last top-level dot."""
    depth = 0
    for i in range(len(path) - 1, -1, -1):
        c = path[i]
        if c == "]":
            depth += 1
        elif c == "[":
            depth -= 1
        elif c == "." and depth == 0:
            return path[:i], path[i + 1:]
    return "", path


def _rename_key_array(data, old_key, new_key):
    old_prefix, old_last = _split_last(old_key)
    new_prefix, new_last = _split_last(new_key)
    if old_prefix != new_prefix or "[" in old_last or "[" in new_last or old_last == new_last:
        return False
    containers = [c[k] for c, k, _ in match_path(data, old_prefix)] if old_prefix else [data]
    changed = False
    for node in containers:
        if _is_map(node) and old_last in node:
            _rename_in_place(node, old_last, new_last)
            changed = True
    return changed


def deep_merge(target, source, convert):
    changed = False
    for k, v in source.items():
        if k in target and _is_map(target[k]) and isinstance(v, dict):
            if deep_merge(target[k], v, convert):
                changed = True
        else:
            new = convert(v)
            if k in target and _canon(target[k]) == _canon(new):
                continue
            target[k] = new
            changed = True
    return changed


# --------------------------------------------------------------------------- cp2 ops

_PLACEHOLDER = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_MISSING = object()


def _is_seq(obj):
    return isinstance(obj, list)


def _stringify(value):
    value = _to_plain(value)
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def substitute(template, variables):
    def repl(m):
        name = m.group(1)
        if name in variables:
            return _stringify(variables[name])
        return m.group(0)

    return _PLACEHOLDER.sub(repl, template)


def _substitute_deep(value, variables):
    if isinstance(value, str):
        return substitute(value, variables)
    if isinstance(value, dict):
        return {k: _substitute_deep(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [_substitute_deep(v, variables) for v in value]
    return value


class PathError(Exception):
    pass


def tokenize_path(path):
    """Split a key path into tokens.

    Tokens: ("key", name), ("wild",), ("index", n), ("filter", [(key, value)]).
    Dots inside brackets do not split segments.
    """
    tokens = []
    buf = []
    i, n = 0, len(path)
    after_bracket = False
    while i < n:
        c = path[i]
        if c == ".":
            if buf or not after_bracket:
                tokens.append(("key", "".join(buf)))
            buf = []
            after_bracket = False
            i += 1
        elif c == "[":
            if buf:
                tokens.append(("key", "".join(buf)))
                buf = []
            j = path.find("]", i + 1)
            if j < 0:
                raise PathError("unterminated '[' in %r" % path)
            tokens.append(_bracket_token(path[i + 1:j]))
            after_bracket = True
            i = j + 1
        else:
            buf.append(c)
            after_bracket = False
            i += 1
    if buf or not after_bracket:
        tokens.append(("key", "".join(buf)))
    return tokens


def _bracket_token(body):
    body = body.strip()
    if body == "*":
        return ("wild",)
    if re.fullmatch(r"-?\d+", body):
        return ("index", int(body))
    if body.startswith("?"):
        conds = []
        for part in body[1:].split("&"):
            if "=" not in part:
                raise PathError("invalid filter condition %r" % part)
            k, v = part.split("=", 1)
            conds.append((k.strip(), _parse_filter_value(v.strip())))
        return ("filter", conds)
    if len(body) >= 2 and body[0] == body[-1] and body[0] in "'\"":
        body = body[1:-1]
    return ("key", body)


def _parse_filter_value(raw):
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
        return raw[1:-1]
    if raw == "true":
        return True
    if raw == "false":
        return False
    if raw == "null":
        return None
    if re.fullmatch(r"-?\d+", raw):
        return int(raw)
    try:
        if re.fullmatch(r"-?(\d+\.\d*|\.\d+|\d+)([eE][-+]?\d+)?", raw):
            return float(raw)
    except ValueError:  # pragma: no cover
        pass
    return raw


def _values_equal(actual, expected):
    actual = _to_plain(actual)
    if isinstance(actual, str):
        # String-typed values (e.g. INI) compare against the literal text.
        return actual == (expected if isinstance(expected, str) else _stringify(expected))
    if isinstance(expected, bool) or isinstance(actual, bool):
        return isinstance(actual, bool) and isinstance(expected, bool) and actual == expected
    if expected is None or actual is None:
        return actual is None and expected is None
    if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
        return actual == expected
    if isinstance(actual, str):
        return actual == (expected if isinstance(expected, str) else _stringify(expected))
    return False


def _filter_holds(elem, conds):
    if not _is_map(elem):
        return False
    for k, v in conds:
        if k not in elem or not _values_equal(elem[k], v):
            return False
    return True


def _children(node):
    if _is_map(node):
        return [(k, str(k), v) for k, v in node.items()]
    if _is_seq(node):
        return [(i, str(i), v) for i, v in enumerate(node)]
    return []


def match_path(data, path, patterns=False, with_paths=False):
    """Return [(container, key, captures)] for every location matching ``path``.

    With ``patterns`` true, key segments ``*`` and ``$name`` act as wildcards
    (``$name`` captures the matched key). Bracket segments are always active.
    """
    try:
        tokens = tokenize_path(path)
    except PathError:
        return []
    results = []

    def candidates(node, tok, captures):
        kind = tok[0]
        if kind == "key":
            name = tok[1]
            if patterns and name == "*":
                return [(k, v, captures) for k, _, v in _children(node)]
            if patterns and name.startswith("$") and len(name) > 1:
                out = []
                for k, ks, v in _children(node):
                    caps = dict(captures)
                    caps[name[1:]] = ks
                    out.append((k, v, caps))
                return out
            if _is_map(node):
                if name in node:
                    return [(name, node[name], captures)]
                return [(k, v, captures) for k, ks, v in _children(node) if ks == name]
            if _is_seq(node) and name.isdigit() and int(name) < len(node):
                return [(int(name), node[int(name)], captures)]
            return []
        if not _is_seq(node):
            return []
        if kind == "wild":
            return [(i, v, captures) for i, v in enumerate(node)]
        if kind == "index":
            idx = tok[1]
            if -len(node) <= idx < len(node):
                idx = idx % len(node)
                return [(idx, node[idx], captures)]
            return []
        if kind == "filter":
            return [(i, v, captures) for i, v in enumerate(node) if _filter_holds(v, tok[1])]
        return []  # pragma: no cover

    def step(prefix, tok, key):
        if tok[0] == "key" and not isinstance(key, int):
            return "%s.%s" % (prefix, key) if prefix else str(key)
        return "%s[%s]" % (prefix, key)

    def walk(node, i, captures, prefix):
        last = i == len(tokens) - 1
        for key, child, caps in candidates(node, tokens[i], captures):
            concrete = step(prefix, tokens[i], key) if with_paths else None
            if last:
                results.append((node, key, caps, concrete) if with_paths else (node, key, caps))
            else:
                walk(child, i + 1, caps, concrete)

    walk(data, 0, {}, "")
    return results


def find_pattern_matches(data, pattern):
    """Return (container, key, captures) for every path matching ``pattern``."""
    return match_path(data, pattern, patterns=True)


def _get_path(data, path):
    """Return the value at the first location matching ``path`` or _MISSING."""
    matches = match_path(data, path)
    if not matches:
        return _MISSING
    container, key, _ = matches[0]
    return container[key]


def _set_at(container, key, new):
    if _canon(container[key]) == _canon(new):
        return False
    container[key] = new
    return True


def pattern_replace(data, pattern, value, convert):
    changed = False
    for container, key, caps in find_pattern_matches(data, pattern):
        if _set_at(container, key, convert(_substitute_deep(value, caps))):
            changed = True
    return changed


def template_string(data, key, variables, template):
    if not isinstance(key, str):
        return False
    targets = [
        (c, k) for c, k, _ in match_path(data, key) if isinstance(c[k], str)
    ]
    if not targets:
        return False
    values = {}
    for name, path in variables.items():
        v = _get_path(data, path)
        if v is _MISSING:
            return False
        values[name] = v
    result = substitute(template, values)
    changed = False
    for c, k in targets:
        if _set_at(c, k, result):
            changed = True
    return changed


CONDITION_TYPES = ("current_value_equals", "current_value_not_equals", "current_value_matches")


def _condition_holds(current, condition):
    for ctype in CONDITION_TYPES:
        if ctype not in condition:
            continue
        expected = condition[ctype]
        if ctype == "current_value_equals":
            if _canon(current) != _canon(expected):
                return False
        elif ctype == "current_value_not_equals":
            if _canon(current) == _canon(expected):
                return False
        elif ctype == "current_value_matches":
            if re.search(expected, _stringify(current)) is None:
                return False
    return True


def conditional_replace(data, key, value, condition, convert):
    if not isinstance(key, str):
        return False
    changed = False
    for container, k, _ in match_path(data, key):
        if not _condition_holds(container[k], condition):
            continue
        if _set_at(container, k, convert(value)):
            changed = True
    return changed


def validate_rule(name, rule):
    """Return an error message for an invalid rule, or None."""
    if not isinstance(rule, dict):
        return "rule '%s' must be an object" % name
    rtype = rule.get("type")
    if rtype == "pattern_replace":
        kp = rule.get("key_pattern")
        if "key_pattern" not in rule:
            return "rule '%s' (pattern_replace) is missing required field 'key_pattern'" % name
        if not isinstance(kp, str) or not kp:
            return "rule '%s' (pattern_replace) field 'key_pattern' must be a non-empty string" % name
    elif rtype == "template_string":
        if "template" not in rule:
            return "rule '%s' (template_string) is missing required field 'template'" % name
        if not isinstance(rule["template"], str):
            return "rule '%s' (template_string) field 'template' must be a string" % name
        if "variables" not in rule:
            return "rule '%s' (template_string) is missing required field 'variables'" % name
        variables = rule["variables"]
        if not isinstance(variables, dict):
            return "rule '%s' (template_string) field 'variables' must be an object" % name
        for var, path in variables.items():
            if not isinstance(path, str):
                return (
                    "rule '%s' (template_string) variable '%s' must be a string key path"
                    % (name, var)
                )
    elif rtype == "conditional_replace":
        if "condition" not in rule:
            return "rule '%s' (conditional_replace) is missing required field 'condition'" % name
        cond = rule["condition"]
        if not isinstance(cond, dict):
            return "rule '%s' (conditional_replace) field 'condition' must be an object" % name
        if not any(c in cond for c in CONDITION_TYPES):
            return (
                "rule '%s' (conditional_replace) condition must contain at least one of: %s"
                % (name, ", ".join(CONDITION_TYPES))
            )
        if "current_value_matches" in cond:
            pat = cond["current_value_matches"]
            if not isinstance(pat, str):
                return (
                    "rule '%s' (conditional_replace) 'current_value_matches' must be a string"
                    % name
                )
            try:
                re.compile(pat)
            except re.error as exc:
                return (
                    "rule '%s' (conditional_replace) has invalid regex %r: %s"
                    % (name, pat, exc)
                )
    return None


# --------------------------------------------------------------------------- validation

VALIDATION_TYPES = ("require_keys", "validate_type", "validate_value", "unique_array_values")
VALUE_TYPES = ("string", "number", "boolean", "array", "object", "null")
CONSTRAINT_KEYS = ("enum", "min", "max", "pattern", "length_min", "length_max")


def is_validation_rule(rule):
    return isinstance(rule, dict) and rule.get("scope") == "validation"


def _nonempty_str(v):
    return isinstance(v, str) and bool(v)


def _is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def check_validation_rule(name, rule):
    """Return an error message for an invalid validation rule, or None."""
    rtype = rule.get("type")
    prefix = "rule '%s' (%s)" % (name, rtype)
    if rtype not in VALIDATION_TYPES:
        return "rule '%s' has unsupported validation rule type %r" % (name, rtype)
    if rtype == "require_keys":
        keys = rule.get("keys")
        if not isinstance(keys, list) or not all(_nonempty_str(k) for k in keys):
            return "%s field 'keys' must be a list of key paths" % prefix
    elif rtype == "validate_type":
        if not _nonempty_str(rule.get("key")):
            return "%s field 'key' must be a non-empty string" % prefix
        if rule.get("expected_type") not in VALUE_TYPES:
            return "%s field 'expected_type' must be one of: %s" % (prefix, ", ".join(VALUE_TYPES))
    elif rtype == "validate_value":
        if not _nonempty_str(rule.get("key")):
            return "%s field 'key' must be a non-empty string" % prefix
        cons = rule.get("constraint")
        if not isinstance(cons, dict):
            return "%s field 'constraint' must be an object" % prefix
        if "enum" in cons and not isinstance(cons["enum"], list):
            return "%s constraint 'enum' must be a list" % prefix
        for k in ("min", "max"):
            if k in cons and not _is_number(cons[k]):
                return "%s constraint '%s' must be a number" % (prefix, k)
        for k in ("length_min", "length_max"):
            if k in cons and (not isinstance(cons[k], int) or isinstance(cons[k], bool)):
                return "%s constraint '%s' must be an integer" % (prefix, k)
        if "pattern" in cons:
            if not isinstance(cons["pattern"], str):
                return "%s constraint 'pattern' must be a string" % prefix
            try:
                re.compile(cons["pattern"])
            except re.error as exc:
                return "%s has invalid regex %r: %s" % (prefix, cons["pattern"], exc)
    else:
        if not _nonempty_str(rule.get("array_path")):
            return "%s field 'array_path' must be a non-empty string" % prefix
        if not _nonempty_str(rule.get("field")):
            return "%s field 'field' must be a non-empty string" % prefix
    return None


def type_name(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if _is_map(value):
        return "object"
    if isinstance(value, (list, tuple)):
        return "array"
    return "string"


def _fmt_value(value):
    plain = _to_plain(value)
    if isinstance(plain, str):
        return "'%s'" % plain
    return _stringify(plain)


def _fmt_num(n):
    return _stringify(n)


def _locations(data, key):
    """Return [(value, concrete_key)] for every location matching ``key``."""
    concrete_ok = "[" in key
    return [
        (c[k], path if concrete_ok else key)
        for c, k, _, path in match_path(data, key, with_paths=True)
    ]


def _constraint_errors(value, where, cons):
    errors = []
    plain = _to_plain(value)
    if "enum" in cons:
        allowed = cons["enum"]
        if not any(_canon(plain) == _canon(a) for a in allowed):
            errors.append("value %s at key '%s' not in allowed values: [%s]" % (
                _fmt_value(plain), where, ", ".join(_stringify(a) for a in allowed)))
    if _is_number(plain):
        if "min" in cons and plain < cons["min"]:
            errors.append("value %s at key '%s' is less than min: %s" % (
                _fmt_num(plain), where, _fmt_num(cons["min"])))
        if "max" in cons and plain > cons["max"]:
            errors.append("value %s at key '%s' exceeds max: %s" % (
                _fmt_num(plain), where, _fmt_num(cons["max"])))
    if "pattern" in cons and re.search(cons["pattern"], _stringify(plain)) is None:
        errors.append("value %s at key '%s' does not match pattern: %s" % (
            _fmt_value(plain), where, cons["pattern"]))
    if isinstance(plain, (str, list)):
        length = len(plain)
        if "length_min" in cons and length < cons["length_min"]:
            errors.append("value at key '%s' length %d is less than min length: %d" % (
                where, length, cons["length_min"]))
        if "length_max" in cons and length > cons["length_max"]:
            errors.append("value at key '%s' length %d exceeds max length: %d" % (
                where, length, cons["length_max"]))
    return errors


def validate_data(data, rule):
    """Return a list of error messages for ``data`` under one validation rule."""
    rtype = rule["type"]
    errors = []
    if rtype == "require_keys":
        for key in rule["keys"]:
            if not match_path(data, key):
                errors.append("missing required key: %s" % key)
    elif rtype == "validate_type":
        expected = rule["expected_type"]
        for value, where in _locations(data, rule["key"]):
            actual = type_name(value)
            if actual != expected:
                errors.append("expected type %s at key '%s', got %s" % (expected, where, actual))
    elif rtype == "validate_value":
        for value, where in _locations(data, rule["key"]):
            errors.extend(_constraint_errors(value, where, rule["constraint"]))
    elif rtype == "unique_array_values":
        field = rule["field"]
        for array, where in _locations(data, rule["array_path"]):
            if not _is_seq(array):
                continue
            seen, dups = set(), []
            for elem in array:
                hits = match_path(elem, field) if _is_map(elem) else []
                if not hits:
                    continue
                c, k, _ = hits[0]
                canon = _canon(c[k])
                if canon in seen:
                    if canon not in [d[0] for d in dups]:
                        dups.append((canon, c[k]))
                else:
                    seen.add(canon)
            if dups:
                errors.append("duplicate values for field '%s' in array at '%s': %s" % (
                    field, where, ", ".join(_stringify(v) for _, v in dups)))
    return errors


# --------------------------------------------------------------------------- formats


class Handler:
    def load(self, text):
        raise NotImplementedError

    def dump(self, data):
        raise NotImplementedError

    def convert(self, value):
        return value

    def merge(self, data, source):
        return deep_merge(data, source, self.convert)


class JsonHandler(Handler):
    def load(self, text):
        self.text = text
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise ParseError(str(exc))
        if not isinstance(data, dict):
            raise ParseError("top-level value is not an object")
        return data

    def _indent(self):
        m = re.search(r"\n([ \t]+)\S", self.text)
        if m:
            ws = m.group(1)
            return "\t" if ws.startswith("\t") else len(ws)
        if "\n" in self.text.strip():
            return 2
        return None

    def dump(self, data):
        indent = self._indent()
        if indent is None:
            out = json.dumps(data, ensure_ascii=False)
        else:
            out = json.dumps(data, indent=indent, ensure_ascii=False)
        if self.text.endswith("\n"):
            out += "\n"
        return out


class RuamelYamlHandler(Handler):
    def __init__(self):
        self.yaml = _RuamelYAML()
        self.yaml.preserve_quotes = True
        self.yaml.width = 4096

    def _detect_indent(self, text):
        mapping, seq, offset = 2, 2, 0
        lines = text.splitlines()
        for idx, line in enumerate(lines):
            stripped = line.lstrip(" ")
            if not stripped or stripped.startswith("#"):
                continue
            if stripped.endswith(":") and idx + 1 < len(lines):
                cur = len(line) - len(stripped)
                nxt_line = lines[idx + 1]
                nxt_stripped = nxt_line.lstrip(" ")
                nxt = len(nxt_line) - len(nxt_stripped)
                if nxt_stripped.startswith("- "):
                    offset = nxt - cur
                    seq = offset + 2
                elif nxt > cur and nxt_stripped:
                    mapping = nxt - cur
        return mapping, max(seq, offset + 2), offset

    def load(self, text):
        try:
            data = self.yaml.load(text)
        except Exception as exc:
            raise ParseError(str(exc))
        if data is None:
            data = self.convert({})
        if not _is_map(data):
            raise ParseError("top-level value is not a mapping")
        mapping, seq, offset = self._detect_indent(text)
        self.yaml.indent(mapping=mapping, sequence=seq, offset=offset)
        return data

    def convert(self, value):
        from ruamel.yaml.comments import CommentedMap, CommentedSeq

        if isinstance(value, dict) and not isinstance(value, CommentedMap):
            m = CommentedMap()
            for k, v in value.items():
                m[k] = self.convert(v)
            return m
        if isinstance(value, list) and not isinstance(value, CommentedSeq):
            s = CommentedSeq()
            for v in value:
                s.append(self.convert(v))
            return s
        return value

    def dump(self, data):
        buf = io.StringIO()
        self.yaml.dump(data, buf)
        return buf.getvalue()


class PyYamlHandler(Handler):  # pragma: no cover - fallback only
    def load(self, text):
        import yaml

        try:
            data = yaml.safe_load(text)
        except Exception as exc:
            raise ParseError(str(exc))
        if data is None:
            data = {}
        if not isinstance(data, dict):
            raise ParseError("top-level value is not a mapping")
        return data

    def dump(self, data):
        import yaml

        return yaml.safe_dump(data, sort_keys=False, default_flow_style=False, allow_unicode=True)


class TomlkitHandler(Handler):
    def load(self, text):
        try:
            return tomlkit.parse(text)
        except Exception as exc:
            raise ParseError(str(exc))

    def convert(self, value):
        if value is None:
            # TOML has no null; represent it as an empty string.
            return ""
        if isinstance(value, dict):
            return {k: self.convert(v) for k, v in value.items() if v is not None}
        if isinstance(value, list):
            return [self.convert(v) for v in value]
        return value

    def dump(self, data):
        return tomlkit.dumps(data)


class TomlFallbackHandler(Handler):  # pragma: no cover - fallback only
    def load(self, text):
        try:
            import tomllib
        except ImportError:
            import tomli as tomllib
        try:
            return tomllib.loads(text)
        except Exception as exc:
            raise ParseError(str(exc))

    def convert(self, value):
        return TomlkitHandler.convert(self, value)

    @staticmethod
    def _val(v):
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, (int, float)):
            return repr(v)
        if isinstance(v, list):
            return "[" + ", ".join(TomlFallbackHandler._val(x) for x in v) + "]"
        if isinstance(v, dict):
            return "{" + ", ".join(
                "%s = %s" % (json.dumps(k), TomlFallbackHandler._val(x)) for k, x in v.items()
            ) + "}"
        return json.dumps(str(v), ensure_ascii=False)

    def dump(self, data):
        lines = []

        def emit(table, prefix):
            scalars = [(k, v) for k, v in table.items() if not isinstance(v, dict)]
            tables = [(k, v) for k, v in table.items() if isinstance(v, dict)]
            if prefix and (scalars or not tables):
                if lines:
                    lines.append("")
                lines.append("[%s]" % ".".join(prefix))
            for k, v in scalars:
                lines.append("%s = %s" % (k, self._val(v)))
            for k, v in tables:
                emit(v, prefix + [k])

        emit(data, [])
        return "\n".join(lines) + "\n"


class IniHandler(Handler):
    def load(self, text):
        cp = configparser.ConfigParser(interpolation=None)
        cp.optionxform = str
        try:
            cp.read_string(text)
        except configparser.Error as exc:
            raise ParseError(str(exc))
        self.cp = cp
        self.defaults_name = cp.default_section
        data = {}
        if cp.defaults():
            data[self.defaults_name] = dict(cp.defaults())
        for section in cp.sections():
            # Only the section's own options (exclude inherited DEFAULT values).
            data[section] = dict(cp._sections[section])
        return data

    def convert(self, value):
        if isinstance(value, dict):
            return {k: self.convert(v) for k, v in value.items()}
        if isinstance(value, bool):
            return "true" if value else "false"
        if value is None:
            return ""
        if isinstance(value, (list,)):
            return json.dumps(value)
        return str(value)

    def dump(self, data):
        cp = configparser.ConfigParser(interpolation=None)
        cp.optionxform = str
        top_scalars = {k: v for k, v in data.items() if not _is_map(v)}
        for name, section in data.items():
            if not _is_map(section):
                continue
            if name == self.defaults_name:
                for k, v in section.items():
                    cp[self.defaults_name][k] = self._scalar(v)
                continue
            cp.add_section(name)
            for k, v in section.items():
                cp[name][k] = self._scalar(v)
        for k, v in top_scalars.items():
            cp[self.defaults_name][k] = self._scalar(v)
        buf = io.StringIO()
        cp.write(buf)
        out = buf.getvalue().rstrip("\n") + "\n"
        return out

    def _scalar(self, v):
        if _is_map(v):
            return json.dumps(_to_plain(v))
        return v if isinstance(v, str) else self.convert(v)


def make_handler(fmt):
    if fmt == "json":
        return JsonHandler()
    if fmt == "yaml":
        return RuamelYamlHandler() if _RuamelYAML is not None else PyYamlHandler()
    if fmt == "toml":
        return TomlkitHandler() if tomlkit is not None else TomlFallbackHandler()
    if fmt == "ini":
        return IniHandler()
    raise ValueError(fmt)


def apply_rules(handler, data, rules, rel_path, is_inheritance_parent=False):
    """Apply content rules in order; return names of rules that changed data.

    An unscoped ``merge_data`` (no ``glob``) targets the configs themselves,
    not shared bases: it skips files other configs inherit from.
    """
    applied = []
    for name, rule in rules:
        rtype = rule.get("type")
        changed = False
        if rtype == "replace_value":
            changed = replace_value(data, rule["key"], rule.get("value"), handler.convert)
        elif rtype == "rename_key":
            changed = rename_key(data, rule["old_key"], rule["new_key"], handler.convert)
        elif rtype == "merge_data":
            if "glob" not in rule and is_inheritance_parent:
                continue
            pattern = rule.get("glob", "**/*")
            source = rule.get("data") or {}
            if glob_match(pattern, rel_path) and isinstance(source, dict):
                changed = handler.merge(data, source)
        elif rtype == "pattern_replace":
            changed = pattern_replace(
                data, rule["key_pattern"], rule.get("value"), handler.convert
            )
        elif rtype == "template_string":
            changed = template_string(
                data, rule.get("key"), rule["variables"], rule["template"]
            )
        elif rtype == "conditional_replace":
            changed = conditional_replace(
                data, rule.get("key"), rule.get("value"), rule["condition"], handler.convert
            )
        if changed:
            applied.append(name)
    return applied


def iter_config_files(root):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for fname in sorted(filenames):
            ext = os.path.splitext(fname)[1].lower()
            if ext in SUPPORTED_EXTENSIONS:
                full = os.path.join(dirpath, fname)
                rel = os.path.relpath(full, root).replace(os.sep, "/")
                yield full, rel, SUPPORTED_EXTENSIONS[ext]


def fail(msg):
    sys.stderr.write("Error: %s\n" % msg)
    sys.exit(1)


# --------------------------------------------------------------------------- inheritance


class InheritanceError(Exception):
    pass


def load_inheritance_config(path):
    try:
        with open(path, encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (ValueError, OSError, UnicodeDecodeError):
        raise InheritanceError(path)
    if not isinstance(cfg, dict):
        raise InheritanceError(path)
    patterns = {}
    for ext, spec in cfg.items():
        if not isinstance(spec, dict):
            raise InheritanceError(path)
        pattern = spec.get("pattern")
        if not isinstance(pattern, str) or not pattern or any(
            not part for part in pattern.split(".")
        ):
            raise InheritanceError(path)
        patterns[str(ext).lower().lstrip(".")] = pattern
    return patterns


def _file_format(path):
    ext = os.path.splitext(path)[1].lower()
    return ext.lstrip("."), SUPPORTED_EXTENSIONS.get(ext)


def _inheritance_pattern(patterns, path):
    ext, fmt = _file_format(path)
    if fmt is None:
        return None
    if ext in patterns:
        return patterns[ext]
    return patterns.get(fmt)


def _get_directive(data, pattern):
    node = data
    for part in pattern.split("."):
        if not _is_map(node) or part not in node:
            return _MISSING
        node = node[part]
    return node


def _remove_directive(data, pattern):
    """Delete the directive key and any parent mappings left empty."""
    parts = pattern.split(".")
    chain = [data]
    for part in parts[:-1]:
        chain.append(chain[-1][part])
    del chain[-1][parts[-1]]
    for depth in range(len(parts) - 1, 0, -1):
        node = chain[depth]
        if _is_map(node) and len(node) == 0:
            del chain[depth - 1][parts[depth - 1]]
        else:
            break


def merge_parent(child, parent, convert):
    """Deep-merge ``parent`` (plain data) into ``child``; child values win."""
    for k, v in parent.items():
        if k in child:
            if _is_map(child[k]) and isinstance(v, dict):
                merge_parent(child[k], v, convert)
        else:
            child[k] = convert(v)


class InheritanceResolver:
    def __init__(self, patterns):
        self.patterns = patterns
        self.parents = set()  # realpaths of files used as inheritance parents

    def resolve(self, data, path, convert, label, keep_directive=False):
        """Resolve inheritance for ``data`` loaded from ``path`` in place.

        Returns True if the data was modified. With ``keep_directive`` the
        top-level directive stays in place (needed when files may relocate).
        """
        return self._resolve(
            data, path, convert, [(os.path.realpath(path), label)], keep_directive
        )

    def _resolve(self, data, path, convert, chain, keep_directive=False):
        pattern = _inheritance_pattern(self.patterns, path)
        if pattern is None:
            return False
        ref = _get_directive(data, pattern)
        if ref is _MISSING or not isinstance(ref, str) or not ref:
            return False
        parent_path = os.path.normpath(os.path.join(os.path.dirname(path), ref))
        if not os.path.isfile(parent_path):
            return False
        real = os.path.realpath(parent_path)
        self.parents.add(real)
        labels = [lbl for _, lbl in chain] + [ref]
        if any(r == real for r, _ in chain):
            raise InheritanceError(
                "circular dependency detected: %s" % " -> ".join(labels)
            )
        _, fmt = _file_format(parent_path)
        if fmt is None:
            raise ParseError(ref)
        handler = make_handler(fmt)
        try:
            with open(parent_path, encoding="utf-8") as fh:
                parent = handler.load(fh.read())
        except (ParseError, UnicodeDecodeError, OSError):
            raise ParseError(ref)
        self._resolve(parent, parent_path, handler.convert, chain + [(real, ref)])
        parent_pattern = _inheritance_pattern(self.patterns, parent_path)
        if parent_pattern and _get_directive(parent, parent_pattern) is not _MISSING:
            # Unresolvable grandparent: do not leak its directive into the child.
            _remove_directive(parent, parent_pattern)
        if not keep_directive:
            _remove_directive(data, pattern)
            merge_parent(data, _to_plain(parent), convert)
            return True
        before = _canon(data)
        merge_parent(data, _to_plain(parent), convert)
        return _canon(data) != before


# --------------------------------------------------------------------------- relocation

FILE_RULE_TYPES = ("path_rename", "content_rename", "relocate_files")


class RelocationError(Exception):
    pass


def is_file_rule(rule):
    return isinstance(rule, dict) and rule.get("scope") == "file"


def validate_file_rule(name, rule):
    """Return a full error message (without 'Error: ') or None."""
    rtype = rule.get("type")
    if rtype not in FILE_RULE_TYPES:
        return "invalid rule: rule '%s' has unsupported file rule type %r" % (name, rtype)
    required = {
        "path_rename": ("path_pattern", "new_path"),
        "content_rename": ("file_pattern", "new_path"),
        "relocate_files": ("source_pattern", "destination"),
    }[rtype]
    for field in required:
        if not isinstance(rule.get(field), str) or not rule.get(field):
            return "invalid rule: rule '%s' (%s) field '%s' must be a non-empty string" % (
                name, rtype, field)
    if rtype == "content_rename":
        if not validate_glob(rule["file_pattern"]):
            return "invalid file pattern in rule '%s': %s" % (name, rule["file_pattern"])
        variables = rule.get("variables", {})
        if not isinstance(variables, dict) or not all(
            isinstance(v, str) for v in variables.values()
        ):
            return "invalid rule: rule '%s' (content_rename) field 'variables' must map names to key paths" % name
    else:
        pattern = rule["path_pattern" if rtype == "path_rename" else "source_pattern"]
        if not _glob_valid(pattern):
            return "invalid file pattern in rule '%s': %s" % (name, pattern)
    return None


_PATH_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


def compile_path_pattern(pattern):
    """Compile a checkpoint-2 style path pattern.

    ``$name``/``${name}`` capture (part of) a path component, ``*`` matches
    within one component (and is captured anonymously, in order), ``**``
    spans directories, other glob syntax behaves as in ``glob_to_regex``.
    """
    out = []
    i, n = 0, len(pattern)
    seen = set()
    star = 0
    while i < n:
        m = _PATH_VAR.match(pattern, i)
        if m:
            name = m.group(1) or m.group(2)
            if name in seen:
                out.append("(?P=v_%s)" % name)
            else:
                seen.add(name)
                out.append("(?P<v_%s>[^/]+?)" % name)
            i = m.end()
            continue
        c = pattern[i]
        if c == "*":
            if pattern.startswith("**", i):
                out.append("(?P<s%d>.*)" % star)
                i += 2
            else:
                out.append("(?P<s%d>[^/]*?)" % star)
                i += 1
            star += 1
            continue
        if c == "?":
            out.append("[^/]")
        elif c == "[":
            j = pattern.find("]", i + 2)
            if j < 0:
                out.append(re.escape(c))
            else:
                body = pattern[i + 1:j]
                if body[0] in "!^":
                    body = "^" + body[1:]
                out.append("[" + body.replace("\\", "\\\\") + "]")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + r"\Z", re.S)


def match_path_pattern(regex, rel):
    """Return (variables, stars) for a match, or None."""
    m = regex.match(rel)
    if not m:
        return None
    variables, stars = {}, []
    for key, val in m.groupdict().items():
        if key.startswith("v_"):
            variables[key[2:]] = val
    idx = 0
    while ("s%d" % idx) in m.groupdict():
        stars.append(m.group("s%d" % idx))
        idx += 1
    return variables, stars


def fill_template(template, variables, stars=()):
    stars = list(stars)

    def var_repl(m):
        name = m.group(1) or m.group(2)
        if name in variables:
            return variables[name]
        return m.group(0)

    out = _PATH_VAR.sub(var_repl, template)
    if stars and "*" in out:
        parts = re.split(r"(\*\*|\*)", out)
        res = []
        for part in parts:
            if part in ("*", "**") and stars:
                res.append(stars.pop(0))
            else:
                res.append(part)
        out = "".join(res)
    return out


def _norm_rel(path):
    path = path.replace("\\", "/")
    norm = os.path.normpath(path).replace(os.sep, "/")
    return "" if norm == "." else norm


def _inside(rel):
    return bool(rel) and not rel.startswith("../") and rel != ".." and not os.path.isabs(rel)


def plan_rule_moves(name, rule, entries):
    """Return [(src_rel, dst_rel)] for one file rule.

    ``entries`` maps current relative path -> job (sorted iteration).
    """
    rtype = rule["type"]
    moves = []
    if rtype == "content_rename":
        regex = glob_to_regex(rule["file_pattern"])
        for rel in sorted(entries):
            if not regex.match(rel):
                continue
            job = entries[rel]
            values = {}
            for var, key in (rule.get("variables") or {}).items():
                v = _get_path(job.data, key)
                if v is _MISSING:
                    values = None
                    break
                values[var] = _stringify(v)
            if values is None:
                continue
            new = fill_template(rule["new_path"], values)
            moves.append((rel, _norm_rel(os.path.join(os.path.dirname(rel), new))))
    elif rtype == "path_rename":
        regex = compile_path_pattern(rule["path_pattern"])
        for rel in sorted(entries):
            found = match_path_pattern(regex, rel)
            if found is None:
                continue
            moves.append((rel, _norm_rel(fill_template(rule["new_path"], *found))))
    else:  # relocate_files
        regex = compile_path_pattern(rule["source_pattern"])
        dest_t = rule["destination"]
        for rel in sorted(entries):
            found = match_path_pattern(regex, rel)
            if found is None:
                continue
            dest = fill_template(dest_t, *found)
            ext = os.path.splitext(dest.rstrip("/"))[1].lower()
            if dest.endswith("/") or ext not in SUPPORTED_EXTENSIONS:
                dest = os.path.join(dest, os.path.basename(rel))
            moves.append((rel, _norm_rel(dest)))
    return [(s, d) for s, d in moves if s != d]


def apply_file_rules(file_rules, jobs, target, original_paths):
    """Plan all relocations virtually. Returns ordered [(src, dst)] moves.

    Raises RelocationError on collisions before anything touches the disk.
    """
    entries = {job.rel: job for job in jobs}
    all_moves = []
    for name, rule in file_rules:
        moves = plan_rule_moves(name, rule, entries)
        sources = {s for s, _ in moves}
        seen = set()
        for src, dst in moves:
            if not _inside(dst):
                raise RelocationError("destination outside target directory: %s" % dst)
            if dst in seen:
                raise RelocationError("destination already exists: %s" % dst)
            seen.add(dst)
            if dst in entries and dst not in sources:
                raise RelocationError("destination already exists: %s" % dst)
            disk = os.path.join(target, dst)
            if dst not in original_paths and os.path.lexists(disk):
                raise RelocationError("destination already exists: %s" % dst)
            for other in entries:
                # A file cannot become a directory and vice versa.
                if other.startswith(dst + "/") or dst.startswith(other + "/"):
                    raise RelocationError("destination already exists: %s" % dst)
        moved_jobs = [(entries.pop(src), dst) for src, dst in moves]
        for job, dst in moved_jobs:
            job.rel = dst
            entries[dst] = job
        all_moves.extend(moves)
    return all_moves


def update_inheritance_refs(jobs, patterns, target):
    """Rewrite directives whose relative paths changed. Returns updated jobs."""
    by_orig = {job.orig_rel: job for job in jobs}
    updated = []
    for job in sorted(jobs, key=lambda j: j.rel):
        pattern = _inheritance_pattern(patterns, job.rel)
        if pattern is None:
            continue
        ref = _get_directive(job.data, pattern)
        if not isinstance(ref, str) or not ref or os.path.isabs(ref):
            continue
        old_target = _norm_rel(os.path.join(os.path.dirname(job.orig_rel), ref))
        parent = by_orig.get(old_target)
        new_target = parent.rel if parent is not None else old_target
        if parent is None and job.rel == job.orig_rel:
            continue
        new_dir = os.path.dirname(job.rel) or "."
        new_ref = os.path.relpath(new_target or ".", new_dir).replace(os.sep, "/")
        if new_ref == ref:
            continue
        container, key = _resolve_parent(job.data, pattern)
        container[key] = new_ref
        job.dirty = True
        updated.append(job)
    return updated


class Job:
    def __init__(self, full, rel, handler, data):
        self.full = full
        self.rel = rel
        self.orig_rel = rel
        self.handler = handler
        self.data = data
        self.dirty = False


def _remove_empty_dirs(target, rel_dir):
    while rel_dir:
        path = os.path.join(target, rel_dir)
        try:
            os.rmdir(path)
        except OSError:
            return
        rel_dir = os.path.dirname(rel_dir)


# --------------------------------------------------------------------------- main


def parse_args(argv):
    positional = []
    inheritance = None
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--inheritance":
            if i + 1 >= len(argv):
                fail("usage: migrate.py RULES_FILE TARGET_DIR [--inheritance FILE]")
            inheritance = argv[i + 1]
            i += 2
            continue
        if arg.startswith("--inheritance="):
            inheritance = arg.split("=", 1)[1]
        else:
            positional.append(arg)
        i += 1
    if len(positional) != 2:
        fail("usage: migrate.py RULES_FILE TARGET_DIR [--inheritance FILE]")
    return positional[0], positional[1], inheritance


def main(argv):
    rules_path, target, inheritance_path = parse_args(argv)
    if not os.path.isfile(rules_path):
        fail("rules file not found: %s" % rules_path)
    try:
        with open(rules_path, encoding="utf-8") as fh:
            rules = json.load(fh)
    except (ValueError, OSError) as exc:
        fail("invalid rules file: %s (%s)" % (rules_path, exc))
    if not isinstance(rules, dict):
        fail("invalid rules file: %s (expected a JSON object)" % rules_path)
    if not os.path.isdir(target):
        fail("target directory not found: %s" % target)

    ordered_all = sorted(rules.items(), key=lambda kv: kv[0])
    validation_rules = [(n, r) for n, r in ordered_all if is_validation_rule(r)]
    ordered = [
        (n, r) for n, r in ordered_all if not is_file_rule(r) and not is_validation_rule(r)
    ]
    file_rules = [(n, r) for n, r in ordered_all if is_file_rule(r)]
    for name, rule in validation_rules:
        err = check_validation_rule(name, rule)
        if err:
            fail("invalid rule: %s" % err)
    for name, rule in ordered:
        err = validate_rule(name, rule)
        if err:
            fail("invalid rule: %s" % err)
    for name, rule in file_rules:
        err = validate_file_rule(name, rule)
        if err:
            fail(err)

    resolver = None
    if inheritance_path is not None:
        try:
            resolver = InheritanceResolver(load_inheritance_config(inheritance_path))
        except InheritanceError:
            fail("invalid inheritance config: %s" % inheritance_path)

    # Parse everything first so a broken file aborts before any modification.
    jobs = []
    for full, rel, fmt in iter_config_files(target):
        handler = make_handler(fmt)
        try:
            with open(full, encoding="utf-8") as fh:
                text = fh.read()
            data = handler.load(text)
        except (ParseError, UnicodeDecodeError, OSError):
            fail("failed to parse %s" % os.path.join(target, rel))
        jobs.append(Job(full, rel, handler, data))

    # With file relocation rules, inheritance directives stay in place so
    # their relative paths can be maintained after files move.
    keep_directives = bool(file_rules)

    # Phase 1: resolve inheritance for every file before writing anything.
    inherited = {}
    if resolver is not None:
        for job in jobs:
            try:
                inherited[job.full] = resolver.resolve(
                    job.data, job.full, job.handler.convert, job.rel, keep_directives
                )
            except InheritanceError as exc:
                fail(str(exc))
            except ParseError as exc:
                fail("failed to parse parent config: %s" % exc)

    # Validation phase: runs on merged configs; any failure aborts untouched.
    if validation_rules:
        failures = []
        for job in jobs:
            for name, rule in validation_rules:
                for error in validate_data(job.data, rule):
                    failures.append({
                        "event": "validation_failed",
                        "file": job.rel,
                        "rule": name,
                        "error": error,
                    })
        if failures:
            for event in failures:
                sys.stdout.write(json.dumps(event) + "\n")
            sys.stdout.flush()
            sys.exit(1)

    # Phase 2: content transformations (planned in memory).
    events = []
    for job in jobs:
        is_parent = resolver is not None and os.path.realpath(job.full) in resolver.parents
        applied = apply_rules(job.handler, job.data, ordered, job.rel, is_parent)
        if applied or inherited.get(job.full):
            job.dirty = True
        if applied or (inherited.get(job.full) and not keep_directives):
            events.append({"event": "file_updated", "file": job.rel, "rules_applied": applied})

    # Phase 3: file relocation (validated atomically before any disk change).
    moves = []
    if file_rules:
        original_paths = {job.rel for job in jobs}
        try:
            moves = apply_file_rules(file_rules, jobs, target, original_paths)
        except RelocationError as exc:
            fail(str(exc))
        for src, dst in moves:
            events.append({"event": "file_relocated", "from": src, "to": dst})
        if resolver is not None and moves:
            for job in update_inheritance_refs(jobs, resolver.patterns, target):
                events.append({
                    "event": "file_updated",
                    "file": job.rel,
                    "rules_applied": [],
                    "reason": "inheritance_reference_update",
                })

    # Execute: moves first (in order), then write modified contents.
    for src, dst in moves:
        src_full = os.path.join(target, src)
        dst_full = os.path.join(target, dst)
        dst_dir = os.path.dirname(dst_full)
        if dst_dir:
            os.makedirs(dst_dir, exist_ok=True)
        os.rename(src_full, dst_full)
        _remove_empty_dirs(target, os.path.dirname(src))
    for job in jobs:
        if not job.dirty:
            continue
        out = job.handler.dump(job.data)
        with open(os.path.join(target, job.rel), "w", encoding="utf-8", newline="") as fh:
            fh.write(out)

    for event in events:
        sys.stdout.write(json.dumps(event) + "\n")
    sys.stdout.flush()


if __name__ == "__main__":
    main(sys.argv[1:])
