#!/usr/bin/env python3
"""Apply transformation rules from a rules.json file to a tree of config files."""

import configparser
import copy
import io
import json
import os
import re
import sys
from collections.abc import Mapping, MutableMapping, MutableSequence

import tomlkit
from ruamel.yaml import YAML
from ruamel.yaml.nodes import ScalarNode
from ruamel.yaml.resolver import VersionedResolver
from ruamel.yaml.scalarstring import SingleQuotedScalarString

_YAML11_RESOLVER = VersionedResolver(version=(1, 1))


class ParseError(Exception):
    pass


# ---------------------------------------------------------------------------
# Format handlers
# ---------------------------------------------------------------------------


class JsonHandler:
    def load(self, text):
        self.text = text
        try:
            return json.loads(text)
        except ValueError as e:
            raise ParseError(str(e))

    def _detect_indent(self):
        lines = self.text.splitlines()
        if len(lines) <= 1:
            return None
        for line in lines[1:]:
            stripped = line.lstrip(" \t")
            if stripped and len(stripped) != len(line):
                ws = line[: len(line) - len(stripped)]
                return "\t" if ws.startswith("\t") else len(ws)
        return None

    def dump(self, data):
        indent = self._detect_indent()
        if indent is None:
            out = json.dumps(data, ensure_ascii=False)
        else:
            out = json.dumps(data, indent=indent, ensure_ascii=False)
        if self.text.endswith("\n"):
            out += "\n"
        return out


class YamlHandler:
    def __init__(self):
        self.yaml = YAML(typ="rt")
        self.yaml.preserve_quotes = True

    def _configure_indent(self, text):
        lines = [l for l in text.splitlines() if l.strip() and not l.lstrip().startswith("#")]
        mapping = None
        seq_offset = None
        for prev, cur in zip(lines, lines[1:]):
            prev_ind = len(prev) - len(prev.lstrip(" "))
            cur_ind = len(cur) - len(cur.lstrip(" "))
            if not prev.rstrip().endswith(":") or cur_ind < prev_ind:
                continue
            if cur.lstrip().startswith("- "):
                if seq_offset is None:
                    seq_offset = cur_ind - prev_ind
            elif cur_ind > prev_ind and mapping is None:
                mapping = cur_ind - prev_ind
        mapping = mapping or 2
        seq_offset = seq_offset if seq_offset is not None else 0
        self.yaml.indent(mapping=mapping, sequence=seq_offset + 2 if seq_offset else mapping,
                         offset=seq_offset)

    def load(self, text):
        self.text = text
        try:
            data = self.yaml.load(text)
        except Exception as e:
            raise ParseError(str(e))
        self._configure_indent(text)
        return data

    def prepare(self, value):
        """Quote strings that YAML 1.1 readers would resolve to another type."""
        if isinstance(value, str):
            tag = _YAML11_RESOLVER.resolve(ScalarNode, value, (True, False))
            if tag != "tag:yaml.org,2002:str":
                return SingleQuotedScalarString(value)
            return value
        if isinstance(value, Mapping):
            return {k: self.prepare(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.prepare(v) for v in value]
        return value

    def dump(self, data):
        buf = io.StringIO()
        self.yaml.dump(data, buf)
        return buf.getvalue()


class TomlHandler:
    def load(self, text):
        try:
            return tomlkit.parse(text)
        except Exception as e:
            raise ParseError(str(e))

    def dump(self, data):
        return tomlkit.dumps(data)


_INI_SECTION = re.compile(r"^\s*\[(?P<name>[^\]]+)\]")
_INI_ENTRY = re.compile(r"^(?P<key>[^=:\s][^=:]*?)\s*(?P<sep>\s*[=:]\s*)(?P<value>.*)$")


class IniHandler:
    """INI handler that keeps original lines for untouched entries."""

    def load(self, text):
        cp = configparser.ConfigParser(interpolation=None, strict=False)
        cp.optionxform = str
        try:
            cp.read_string(text)
        except configparser.Error as e:
            raise ParseError(str(e))
        self.cp = cp
        self.text = text
        self._index_lines(text)
        data = {}
        if cp.defaults():
            data[cp.default_section] = dict(cp.defaults())
        for s in cp.sections():
            # Only the section's own options (not inherited DEFAULT values).
            data[s] = dict(cp._sections.get(s, {}))
        self.original = copy.deepcopy(data)
        return data

    def _index_lines(self, text):
        # section -> {"header": [lines], "entries": {key: [lines]}, "trailer": [lines]}
        self.sections = {}
        current = None
        pending = []
        last_key = None
        for line in text.splitlines():
            m = _INI_SECTION.match(line)
            if m:
                if current is not None:
                    self.sections[current]["trailer"] = pending
                current = m.group("name").strip()
                self.sections[current] = {"header": [line], "entries": {}, "trailer": []}
                pending = []
                last_key = None
                continue
            if current is None:
                continue
            stripped = line.strip()
            if not stripped or stripped[0] in "#;":
                pending.append(line)
                continue
            if line[0] in " \t" and last_key is not None:
                # continuation line
                self.sections[current]["entries"][last_key].append(line)
                continue
            m = _INI_ENTRY.match(line)
            key = m.group("key").strip() if m else stripped
            self.sections[current]["entries"][key] = pending + [line]
            pending = []
            last_key = key
        if current is not None:
            self.sections[current]["trailer"] = pending
        self.preamble = []
        for line in text.splitlines():
            if _INI_SECTION.match(line):
                break
            self.preamble.append(line)

    @staticmethod
    def _fmt(value):
        if isinstance(value, bool):
            return "true" if value else "false"
        if value is None:
            return ""
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False)
        return str(value)

    def dump(self, data):
        out = list(self.preamble)
        scalars = {k: v for k, v in data.items() if not isinstance(v, Mapping)}
        sections = [(k, v) for k, v in data.items() if isinstance(v, Mapping)]
        if scalars:
            default = dict(data.get("DEFAULT", {})) if isinstance(data.get("DEFAULT"), Mapping) else {}
            default.update(scalars)
            sections = [(k, v) for k, v in sections if k != "DEFAULT"]
            sections.insert(0, ("DEFAULT", default))
        for name, entries in sections:
            orig_sec = self.sections.get(name)
            orig_vals = self.original.get(name, {})
            if orig_sec:
                out.extend(orig_sec["header"])
            else:
                if out and out[-1].strip():
                    out.append("")
                out.append("[%s]" % name)
            for key, value in entries.items():
                text_value = self._fmt(value)
                if orig_sec and key in orig_sec["entries"] and orig_vals.get(key) == text_value:
                    out.extend(orig_sec["entries"][key])
                else:
                    out.append("%s = %s" % (key, text_value))
            if orig_sec:
                out.extend(orig_sec["trailer"])
        result = "\n".join(out)
        if not result.endswith("\n"):
            result += "\n"
        return result


HANDLERS = {
    ".json": JsonHandler,
    ".yaml": YamlHandler,
    ".yml": YamlHandler,
    ".toml": TomlHandler,
    ".ini": IniHandler,
}


# ---------------------------------------------------------------------------
# Data helpers
# ---------------------------------------------------------------------------


def to_plain(obj):
    if isinstance(obj, Mapping):
        return {str(k): to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_plain(v) for v in obj]
    if hasattr(obj, "unwrap"):
        return to_plain(obj.unwrap())
    return obj


def snapshot(data):
    return json.dumps(to_plain(data), sort_keys=False, default=str)


def resolve_parent(data, path):
    """Return (parent_mapping, last_key) for a dotted path, or (None, None)."""
    parts = path.split(".")
    node = data
    for part in parts[:-1]:
        if not isinstance(node, Mapping) or part not in node:
            return None, None
        node = node[part]
    if not isinstance(node, MutableMapping):
        return None, None
    return node, parts[-1]


def rename_in_mapping(mapping, old, new):
    """Rename key old -> new in mapping, preserving position where possible."""
    if old == new:
        return
    if new in mapping:
        del mapping[new]
    # ruamel CommentedMap
    if hasattr(mapping, "insert") and hasattr(mapping, "ca"):
        pos = list(mapping.keys()).index(old)
        comment = mapping.ca.items.pop(old, None)
        value = mapping.pop(old)
        mapping.insert(pos, new, value)
        if comment is not None:
            mapping.ca.items[new] = comment
        return
    # tomlkit Table / Document
    container = None
    if isinstance(mapping, tomlkit.container.Container):
        container = mapping
    elif hasattr(mapping, "value") and isinstance(getattr(mapping, "value"), tomlkit.container.Container):
        container = mapping.value
    if container is not None:
        item = container.item(old)
        if not isinstance(item, (tomlkit.items.Table, tomlkit.items.AoT)):
            try:
                container._replace(old, new, item)
                return
            except Exception:
                pass
        value = mapping.pop(old)
        mapping[new] = value
        return
    # plain dict: rebuild preserving order
    items = list(mapping.items())
    mapping.clear()
    for k, v in items:
        mapping[new if k == old else k] = v


def apply_replace(data, rule, prepare):
    locs = find_locations(data, rule["key"])
    for container, key in locs:
        container[key] = prepare(copy.deepcopy(rule["value"]))
    return bool(locs)


def apply_rename(data, rule, prepare):
    if "[" in rule["old_key"] or "[" in rule["new_key"]:
        old_parts = split_path(rule["old_key"])
        new_parts = split_path(rule["new_key"])
        if old_parts[:-1] != new_parts[:-1]:
            return False
        locs = [(c, k) for c, k in find_locations(data, rule["old_key"]) if isinstance(c, MutableMapping)]
        for container, key in locs:
            rename_in_mapping(container, key, new_parts[-1])
        return bool(locs)
    old_parent, old_key = resolve_parent(data, rule["old_key"])
    if old_parent is None or old_key not in old_parent:
        return False
    new_path = rule["new_key"]
    new_parts = new_path.split(".")
    old_parts = rule["old_key"].split(".")
    if new_parts[:-1] == old_parts[:-1]:
        rename_in_mapping(old_parent, old_key, new_parts[-1])
        return True
    # Moving across parents: create intermediates as needed.
    node = data
    for part in new_parts[:-1]:
        if part not in node:
            node[part] = {}
        node = node[part]
        if not isinstance(node, MutableMapping):
            return False
    value = old_parent.pop(old_key)
    node[new_parts[-1]] = value
    return True


def deep_merge(target, source, prepare):
    for key, value in source.items():
        if isinstance(value, Mapping) and key in target and isinstance(target[key], MutableMapping):
            deep_merge(target[key], value, prepare)
        else:
            target[key] = prepare(copy.deepcopy(value))


def apply_merge(data, rule, prepare):
    if not isinstance(data, MutableMapping):
        return False
    deep_merge(data, rule.get("data", {}), prepare)
    return True


def _identity(value):
    return value


# ---------------------------------------------------------------------------
# Checkpoint 2 rule types
# ---------------------------------------------------------------------------

_TEMPLATE_VAR = re.compile(r"\$\{([^}]*)\}")


def _is_sequence(node):
    return isinstance(node, MutableSequence) and not isinstance(node, (str, bytes))


def stringify(value):
    """Convert a config value to the string used in templates and regex checks."""
    value = to_plain(value)
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def render_template(template, variables):
    def sub(m):
        name = m.group(1)
        if name in variables:
            return variables[name]
        return m.group(0)

    return _TEMPLATE_VAR.sub(sub, template)


def substitute_value(value, variables):
    """Substitute ${var} references in every string inside value."""
    if isinstance(value, str):
        return render_template(value, variables)
    if isinstance(value, Mapping):
        return {k: substitute_value(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute_value(v, variables) for v in value]
    return value


_SEGMENT = re.compile(r"^(?P<name>[^\[\]]*)(?P<brackets>(?:\[[^\]]*\])*)$")
_BRACKET = re.compile(r"\[([^\]]*)\]")


def split_path(path):
    """Split a dotted path on '.' characters that are not inside brackets."""
    parts, buf, depth = [], [], 0
    for ch in path:
        if ch == "[":
            depth += 1
        elif ch == "]" and depth:
            depth -= 1
        if ch == "." and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    parts.append("".join(buf))
    return parts


def parse_filter_value(raw):
    if raw == "true":
        return True
    if raw == "false":
        return False
    if raw == "null":
        return None
    if re.fullmatch(r"-?\d+", raw):
        return int(raw)
    if re.fullmatch(r"-?(\d+\.\d*|\.\d+|\d+)([eE][-+]?\d+)?", raw):
        return float(raw)
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
        return raw[1:-1]
    return raw


def parse_steps(components):
    """Turn path components (strings, possibly with [..] selectors) into steps."""
    steps = []
    for comp in components:
        m = _SEGMENT.match(comp)
        if not m or not m.group("brackets"):
            steps.append(("name", comp))
            continue
        if m.group("name"):
            steps.append(("name", m.group("name")))
        for sel in _BRACKET.findall(m.group("brackets")):
            sel = sel.strip()
            if sel == "*":
                steps.append(("all", None))
            elif sel.isdigit():
                steps.append(("index", int(sel)))
            elif sel.startswith("?"):
                conds = []
                for cond in sel[1:].split("&"):
                    key, eq, raw = cond.partition("=")
                    key = key.strip()
                    if eq:
                        conds.append((key, True, raw.strip()))
                    else:
                        conds.append((key, False, None))
                steps.append(("filter", conds))
            else:
                steps.append(("name", sel))
    return steps


def element_matches(element, conds):
    if not isinstance(element, Mapping):
        return False
    for key, has_value, raw in conds:
        if key not in element:
            return False
        if not has_value:
            continue
        actual = element[key]
        if strict_equal(actual, parse_filter_value(raw)):
            continue
        if isinstance(to_plain(actual), str) and to_plain(actual) == raw:
            continue
        return False
    return True


def iter_pattern_matches(data, components, pattern=True):
    """Yield (container, key, captures) for every location matching components.

    With pattern=True, name components '*' and '$var' match any key/index.
    Bracket selectors ([*], [N], [?k=v&...]) are always honoured.
    """
    if isinstance(components, str):
        components = split_path(components)
    steps = parse_steps(components)
    if not steps:
        return

    def children(node, step):
        kind, arg = step
        if kind == "name":
            if isinstance(node, Mapping):
                keys = [(k, str(k)) for k in node.keys()]
            elif _is_sequence(node):
                keys = [(i, str(i)) for i in range(len(node))]
            else:
                return
            for key, key_str in keys:
                if pattern and arg == "*":
                    yield key, None
                elif pattern and arg.startswith("$") and len(arg) > 1:
                    yield key, (arg[1:], key_str)
                elif arg == key_str:
                    yield key, None
            return
        if not _is_sequence(node):
            return
        if kind == "all":
            for i in range(len(node)):
                yield i, None
        elif kind == "index":
            if arg < len(node):
                yield arg, None
        elif kind == "filter":
            for i in range(len(node)):
                if element_matches(node[i], arg):
                    yield i, None

    def walk(node, idx, captures):
        last = idx == len(steps) - 1
        for key, cap in list(children(node, steps[idx])):
            new_caps = captures
            if cap is not None:
                new_caps = dict(captures)
                new_caps[cap[0]] = cap[1]
            if last:
                yield node, key, new_caps
            else:
                yield from walk(node[key], idx + 1, new_caps)

    yield from walk(data, 0, {})


def find_locations(data, path):
    """Return [(container, key)] for every existing location of a literal key path."""
    return [(c, k) for c, k, _ in iter_pattern_matches(data, path, pattern=False)]


def get_path(data, path):
    """Return (True, value) for a key path into mappings/sequences, else (False, None)."""
    locs = find_locations(data, path)
    if not locs:
        return False, None
    container, key = locs[0]
    return True, container[key]


def apply_pattern_replace(data, rule, prepare):
    matches = list(iter_pattern_matches(data, rule["key_pattern"]))
    for container, key, captures in matches:
        value = substitute_value(copy.deepcopy(rule.get("value")), captures)
        container[key] = prepare(value)
    return bool(matches)


def apply_template_string(data, rule, prepare):
    key = rule.get("key")
    if not isinstance(key, str):
        return False
    locs = [(c, k) for c, k in find_locations(data, key) if isinstance(c[k], str)]
    if not locs:
        return False
    values = {}
    for name, path in rule["variables"].items():
        found, value = get_path(data, path)
        if not found:
            return False
        values[name] = stringify(value)
    rendered = render_template(rule["template"], values)
    for container, k in locs:
        container[k] = prepare(rendered)
    return True


def strict_equal(a, b):
    a, b = to_plain(a), to_plain(b)
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(strict_equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(strict_equal(x, y) for x, y in zip(a, b))
    return type(a) is type(b) and a == b


def condition_holds(current, condition):
    if "current_value_equals" in condition and not strict_equal(current, condition["current_value_equals"]):
        return False
    if "current_value_not_equals" in condition and strict_equal(current, condition["current_value_not_equals"]):
        return False
    if "current_value_matches" in condition:
        if not re.search(condition["current_value_matches"], stringify(current)):
            return False
    return True


def apply_conditional_replace(data, rule, prepare):
    key = rule.get("key")
    if not isinstance(key, str):
        return False
    locs = [(c, k) for c, k in find_locations(data, key) if condition_holds(c[k], rule["condition"])]
    for container, k in locs:
        container[k] = prepare(copy.deepcopy(rule.get("value")))
    return bool(locs)


CONDITION_TYPES = ("current_value_equals", "current_value_not_equals", "current_value_matches")


def validate_rule(name, rule):
    """Return an error message if the rule is invalid, else None."""
    if not isinstance(rule, dict):
        return None
    rtype = rule.get("type")
    if rtype == "pattern_replace":
        if "key_pattern" not in rule:
            return "rule '%s' (pattern_replace) is missing required field 'key_pattern'" % name
        if not isinstance(rule["key_pattern"], str) or not rule["key_pattern"]:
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
                return ("rule '%s' (template_string) variable '%s' must be a string key path"
                        % (name, var))
    elif rtype == "conditional_replace":
        condition = rule.get("condition")
        if not isinstance(condition, dict):
            return "rule '%s' (conditional_replace) is missing required 'condition' block" % name
        if not any(c in condition for c in CONDITION_TYPES):
            return ("rule '%s' (conditional_replace) condition must contain at least one of: %s"
                    % (name, ", ".join(CONDITION_TYPES)))
        if "current_value_matches" in condition:
            pattern = condition["current_value_matches"]
            if not isinstance(pattern, str):
                return "rule '%s' (conditional_replace) 'current_value_matches' must be a string" % name
            try:
                re.compile(pattern)
            except re.error as e:
                return ("rule '%s' (conditional_replace) has invalid regex %r: %s"
                        % (name, pattern, e))
    return None


APPLIERS = {
    "replace_value": apply_replace,
    "rename_key": apply_rename,
    "merge_data": apply_merge,
    "pattern_replace": apply_pattern_replace,
    "template_string": apply_template_string,
    "conditional_replace": apply_conditional_replace,
}


# ---------------------------------------------------------------------------
# Glob matching
# ---------------------------------------------------------------------------


def glob_to_regex(pattern):
    i, n = 0, len(pattern)
    out = []
    while i < n:
        c = pattern[i]
        if c == "*":
            if pattern[i : i + 2] == "**":
                if pattern[i + 2 : i + 3] == "/":
                    out.append("(?:.*/)?")
                    i += 3
                else:
                    out.append(".*")
                    i += 2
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
                out.append("\\[")
            else:
                stuff = pattern[i + 1 : j].replace("\\", "\\\\")
                if stuff and stuff[0] in "!^":
                    stuff = "^" + stuff[1:]
                out.append("[" + stuff + "]")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + "$")


def glob_matches(pattern, rel_path):
    return bool(glob_to_regex(pattern).match(rel_path))


class InvalidPattern(Exception):
    pass


def expand_braces(pattern):
    """Expand {a,b} alternatives; raise InvalidPattern on unbalanced braces/brackets."""
    depth = 0
    start = None
    in_bracket = False
    for i, c in enumerate(pattern):
        if in_bracket:
            if c == "]":
                in_bracket = False
            continue
        if c == "[":
            in_bracket = True
        elif c == "{":
            if depth == 0:
                start = i
            depth += 1
        elif c == "}":
            if depth == 0:
                raise InvalidPattern(pattern)
            depth -= 1
            if depth == 0:
                inner = pattern[start + 1 : i]
                alts, buf, d = [], [], 0
                for ch in inner:
                    if ch == "," and d == 0:
                        alts.append("".join(buf))
                        buf = []
                        continue
                    if ch == "{":
                        d += 1
                    elif ch == "}":
                        d -= 1
                    buf.append(ch)
                alts.append("".join(buf))
                out = []
                for alt in alts:
                    out.extend(expand_braces(pattern[:start] + alt + pattern[i + 1 :]))
                return out
    if depth or in_bracket:
        raise InvalidPattern(pattern)
    return [pattern]


def compile_file_glob(pattern):
    if not isinstance(pattern, str) or not pattern:
        raise InvalidPattern(pattern)
    try:
        return [glob_to_regex(p) for p in expand_braces(pattern)]
    except re.error:
        raise InvalidPattern(pattern)


# ---------------------------------------------------------------------------
# File relocation (checkpoint 4)
# ---------------------------------------------------------------------------

_PATH_VAR = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


def compile_path_pattern(pattern):
    """Compile a path pattern ($var, *, **) into (regex, star_group_names)."""
    if not isinstance(pattern, str) or not pattern:
        raise InvalidPattern(pattern)
    out = []
    stars = []
    seen = set()
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "$":
            m = _PATH_VAR.match(pattern, i)
            if m:
                name = m.group(1) or m.group(2)
                if name in seen:
                    out.append("(?P=v_%s)" % name)
                else:
                    seen.add(name)
                    out.append("(?P<v_%s>[^/]+)" % name)
                i = m.end()
                continue
            out.append(re.escape(c))
        elif c == "*":
            g = "s%d" % len(stars)
            stars.append(g)
            if pattern[i : i + 2] == "**":
                if pattern[i + 2 : i + 3] == "/":
                    out.append("(?P<%s>(?:[^/]+/)*)" % g)
                    i += 3
                else:
                    out.append("(?P<%s>.*)" % g)
                    i += 2
                continue
            out.append("(?P<%s>[^/]*)" % g)
        elif c == "?":
            out.append("[^/]")
        elif c in "{}[":
            raise InvalidPattern(pattern)
        else:
            out.append(re.escape(c))
        i += 1
    try:
        return re.compile("^" + "".join(out) + "$"), stars
    except re.error:
        raise InvalidPattern(pattern)


def match_path_pattern(compiled, rel):
    regex, stars = compiled
    m = regex.match(rel)
    if not m:
        return None
    variables = {k[2:]: v for k, v in m.groupdict().items() if k.startswith("v_")}
    return variables, [m.group(g) for g in stars]


_PATH_TOKEN = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}|\$[A-Za-z_][A-Za-z0-9_]*|\*\*?")


def render_path(template, variables, stars=()):
    """Substitute $var / ${var} and, positionally, '*' wildcards captured by a pattern."""
    stars = list(stars)
    out = []
    pos = 0
    for m in _PATH_TOKEN.finditer(template):
        out.append(template[pos : m.start()])
        tok = m.group(0)
        if tok.startswith("$"):
            vm = _PATH_VAR.match(tok)
            name = vm.group(1) or vm.group(2)
            out.append(variables.get(name, tok))
        elif stars:
            out.append(stars.pop(0))
        else:
            out.append(tok)
        pos = m.end()
    out.append(template[pos:])
    return "".join(out)


def norm_rel(path):
    """Normalise a '/'-separated relative path; return None if it escapes the root."""
    if not path or path.startswith("/"):
        return None
    norm = os.path.normpath(path).replace(os.sep, "/")
    if norm in (".", "..") or norm.startswith("../"):
        return None
    return norm


def rel_dir(rel):
    return rel.rsplit("/", 1)[0] if "/" in rel else ""


def is_file_rule(rule):
    return isinstance(rule, dict) and rule.get("scope") == "file"


FILE_RULE_FIELDS = {
    "path_rename": ("path_pattern", "new_path"),
    "content_rename": ("file_pattern", "variables", "new_path"),
    "relocate_files": ("source_pattern", "destination"),
}


def validate_file_rule(name, rule):
    """Return a full error message (without 'Error: ') for an invalid file rule."""
    rtype = rule.get("type")
    fields = FILE_RULE_FIELDS.get(rtype)
    if fields is None:
        return None
    for field in fields:
        if field not in rule:
            return "invalid rule: rule '%s' (%s) is missing required field '%s'" % (name, rtype, field)
    if rtype == "content_rename":
        if not isinstance(rule["variables"], dict) or not all(
            isinstance(v, str) for v in rule["variables"].values()
        ):
            return ("invalid rule: rule '%s' (content_rename) field 'variables' must be an object "
                    "of key paths" % name)
        if not isinstance(rule["new_path"], str):
            return "invalid rule: rule '%s' (content_rename) field 'new_path' must be a string" % name
        try:
            compile_file_glob(rule["file_pattern"])
        except InvalidPattern:
            return "invalid file pattern in rule '%s': %s" % (name, rule["file_pattern"])
    else:
        pat_field, target_field = fields
        try:
            compile_path_pattern(rule[pat_field])
        except InvalidPattern:
            return "invalid file pattern in rule '%s': %s" % (name, rule[pat_field])
        if not isinstance(rule[target_field], str):
            return "invalid rule: rule '%s' (%s) field '%s' must be a string" % (name, rtype, target_field)
    return None


def plan_rule_moves(rule, entries):
    """Return [(entry, destination_rel_unnormalised)] for one file-scope rule."""
    rtype = rule.get("type")
    moves = []
    if rtype == "path_rename":
        compiled = compile_path_pattern(rule["path_pattern"])
        for e in entries:
            m = match_path_pattern(compiled, e["cur"])
            if m is not None:
                moves.append((e, render_path(rule["new_path"], m[0], m[1])))
    elif rtype == "relocate_files":
        compiled = compile_path_pattern(rule["source_pattern"])
        for e in entries:
            m = match_path_pattern(compiled, e["cur"])
            if m is None:
                continue
            dest = render_path(rule["destination"], m[0], m[1])
            base = e["cur"].rsplit("/", 1)[-1]
            if dest.endswith("/") or os.path.splitext(dest)[1].lower() not in HANDLERS:
                dest = dest.rstrip("/")
                dest = dest + "/" + base if dest else base
            moves.append((e, dest))
    elif rtype == "content_rename":
        regexes = compile_file_glob(rule["file_pattern"])
        for e in entries:
            if not any(r.match(e["cur"]) for r in regexes):
                continue
            values = {}
            for var, path in rule["variables"].items():
                found, value = (False, None)
                if e["data"] is not None:
                    try:
                        found, value = get_path(e["data"], path)
                    except Exception:
                        found = False
                if not found:
                    values = None
                    break
                values[var] = stringify(value)
            if values is None:
                continue
            directory = rel_dir(e["cur"])
            new = render_path(rule["new_path"], values)
            moves.append((e, directory + "/" + new if directory else new))
    return moves


def set_directive(data, pattern, value):
    node = data
    parts = split_path(pattern)
    for part in parts[:-1]:
        node = node[part]
    node[parts[-1]] = value


# ---------------------------------------------------------------------------
# Validation rules (checkpoint 5)
# ---------------------------------------------------------------------------


def is_validation_rule(rule):
    return isinstance(rule, dict) and rule.get("scope") == "validation"


VALIDATION_TYPES = ("string", "number", "boolean", "array", "object", "null")
VALUE_CONSTRAINTS = ("enum", "min", "max", "pattern", "length_min", "length_max")


def parse_raw_steps(path):
    """Like parse_steps, but each step carries its textual rendering."""
    steps = []
    for comp in split_path(path):
        m = _SEGMENT.match(comp)
        if not m or not m.group("brackets"):
            steps.append((parse_steps([comp])[0], comp, False))
            continue
        if m.group("name"):
            steps.append((("name", m.group("name")), m.group("name"), False))
        for sel in _BRACKET.findall(m.group("brackets")):
            steps.append((parse_steps(["[%s]" % sel])[0], "[%s]" % sel, True))
    return steps


def _join(prefix, text, bracket):
    if bracket or not prefix:
        return prefix + text
    return prefix + "." + text


def resolve_validation_path(data, path):
    """Return (found, missing) lists for a key path that may contain array selectors.

    found: [(concrete_path, value)] for every existing location.
    missing: [concrete_path] for every branch where a named key is absent.
    """
    steps = parse_raw_steps(path)
    found, missing = [], []

    def rest_text(prefix, idx):
        out = prefix
        for _, text, bracket in steps[idx:]:
            out = _join(out, text, bracket)
        return out

    def walk(node, idx, prefix):
        if idx == len(steps):
            found.append((prefix, node))
            return
        (kind, arg), text, bracket = steps[idx]
        if kind == "name":
            if isinstance(node, Mapping):
                if arg in node:
                    walk(node[arg], idx + 1, _join(prefix, text, bracket))
                    return
                for k in node.keys():
                    if str(k) == arg:
                        walk(node[k], idx + 1, _join(prefix, text, bracket))
                        return
                missing.append(rest_text(prefix, idx))
            elif _is_sequence(node) and arg.isdigit() and int(arg) < len(node):
                walk(node[int(arg)], idx + 1, _join(prefix, text, bracket))
            else:
                missing.append(rest_text(prefix, idx))
            return
        if not _is_sequence(node):
            missing.append(rest_text(prefix, idx))
            return
        if kind == "index":
            if arg < len(node):
                walk(node[arg], idx + 1, prefix + "[%d]" % arg)
            else:
                missing.append(rest_text(prefix, idx))
            return
        for i in range(len(node)):
            if kind == "filter" and not element_matches(node[i], arg):
                continue
            walk(node[i], idx + 1, prefix + "[%d]" % i)

    if steps:
        walk(data, 0, "")
    return found, missing


def type_name(value):
    value = to_plain(value)
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if value is None:
        return "null"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "string"


def format_value(value):
    value = to_plain(value)
    if isinstance(value, str):
        return "'%s'" % value
    return stringify(value)


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def check_value(path, value, constraint):
    errors = []
    plain = to_plain(value)
    for name, limit in constraint.items():
        if name == "enum":
            if not any(strict_equal(plain, v) for v in limit):
                errors.append("value %s at key '%s' not in allowed values: [%s]"
                              % (format_value(plain), path, ", ".join(stringify(v) for v in limit)))
        elif name in ("min", "max"):
            if not _is_number(plain):
                continue
            if name == "min" and plain < limit:
                errors.append("value %s at key '%s' is less than min: %s"
                              % (format_value(plain), path, stringify(limit)))
            elif name == "max" and plain > limit:
                errors.append("value %s at key '%s' exceeds max: %s"
                              % (format_value(plain), path, stringify(limit)))
        elif name == "pattern":
            if not re.search(limit, stringify(plain)):
                errors.append("value %s at key '%s' does not match pattern: %s"
                              % (format_value(plain), path, limit))
        elif name in ("length_min", "length_max"):
            if not isinstance(plain, (str, list)):
                continue
            n = len(plain)
            if name == "length_min" and n < limit:
                errors.append("value at key '%s' length %d is less than min length: %s"
                              % (path, n, stringify(limit)))
            elif name == "length_max" and n > limit:
                errors.append("value at key '%s' length %d exceeds max length: %s"
                              % (path, n, stringify(limit)))
    return errors


def run_validation_rule(data, rule):
    """Return a list of error messages for one validation rule against one config."""
    rtype = rule.get("type")
    errors = []
    if rtype == "require_keys":
        for key in rule["keys"]:
            _, missing = resolve_validation_path(data, key)
            errors.extend("missing required key: %s" % m for m in missing)
    elif rtype == "validate_type":
        expected = rule["expected_type"]
        found, _ = resolve_validation_path(data, rule["key"])
        for path, value in found:
            actual = type_name(value)
            if actual != expected:
                errors.append("expected type %s at key '%s', got %s" % (expected, path, actual))
    elif rtype == "validate_value":
        found, _ = resolve_validation_path(data, rule["key"])
        for path, value in found:
            errors.extend(check_value(path, value, rule["constraint"]))
    elif rtype == "unique_array_values":
        found, _ = resolve_validation_path(data, rule["array_path"])
        for path, array in found:
            if not _is_sequence(array):
                continue
            seen, dups = set(), []
            for element in array:
                ok, value = get_path(element, rule["field"]) if isinstance(element, Mapping) else (False, None)
                if not ok:
                    continue
                ident = json.dumps(to_plain(value), sort_keys=True, default=str)
                if ident in seen:
                    text = stringify(value)
                    if text not in dups:
                        dups.append(text)
                seen.add(ident)
            if dups:
                errors.append("duplicate values for field '%s' in array at '%s': %s"
                              % (rule["field"], path, ", ".join(dups)))
    return errors


def check_validation_rule(name, rule):
    """Return an error message (without 'invalid rule: ') for a malformed validation rule."""
    rtype = rule.get("type")
    required = {
        "require_keys": ("keys",),
        "validate_type": ("key", "expected_type"),
        "validate_value": ("key", "constraint"),
        "unique_array_values": ("array_path", "field"),
    }.get(rtype)
    if required is None:
        return "rule '%s' has unknown validation type '%s'" % (name, rtype)
    for field in required:
        if field not in rule:
            return "rule '%s' (%s) is missing required field '%s'" % (name, rtype, field)
    if rtype == "require_keys":
        if not isinstance(rule["keys"], list) or not all(isinstance(k, str) and k for k in rule["keys"]):
            return "rule '%s' (require_keys) field 'keys' must be a list of key paths" % name
    elif rtype == "validate_type":
        if not isinstance(rule["key"], str) or not rule["key"]:
            return "rule '%s' (validate_type) field 'key' must be a non-empty string" % name
        if rule["expected_type"] not in VALIDATION_TYPES:
            return ("rule '%s' (validate_type) has unsupported expected_type %r"
                    % (name, rule["expected_type"]))
    elif rtype == "validate_value":
        if not isinstance(rule["key"], str) or not rule["key"]:
            return "rule '%s' (validate_value) field 'key' must be a non-empty string" % name
        c = rule["constraint"]
        if not isinstance(c, dict) or not c:
            return "rule '%s' (validate_value) field 'constraint' must be a non-empty object" % name
        for k, v in c.items():
            if k not in VALUE_CONSTRAINTS:
                return "rule '%s' (validate_value) has unknown constraint '%s'" % (name, k)
            if k == "enum" and not isinstance(v, list):
                return "rule '%s' (validate_value) constraint 'enum' must be a list" % name
            if k in ("min", "max", "length_min", "length_max") and not _is_number(v):
                return "rule '%s' (validate_value) constraint '%s' must be a number" % (name, k)
            if k == "pattern":
                if not isinstance(v, str):
                    return "rule '%s' (validate_value) constraint 'pattern' must be a string" % name
                try:
                    re.compile(v)
                except re.error as e:
                    return "rule '%s' (validate_value) has invalid regex %r: %s" % (name, v, e)
    elif rtype == "unique_array_values":
        if not isinstance(rule["array_path"], str) or not rule["array_path"]:
            return "rule '%s' (unique_array_values) field 'array_path' must be a non-empty string" % name
        if not isinstance(rule["field"], str) or not rule["field"]:
            return "rule '%s' (unique_array_values) field 'field' must be a non-empty string" % name
    return None


def run_validation(loaded, validation_rules):
    events = []
    for rel, _full, _handler, data in loaded:
        target = {} if data is None else data
        for name, rule in validation_rules:
            for error in run_validation_rule(target, rule):
                events.append({"event": "validation_failed", "file": rel, "rule": name, "error": error})
    return events


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def fail(msg):
    sys.stderr.write("Error: %s\n" % msg)
    sys.exit(1)


# ---------------------------------------------------------------------------
# Inheritance
# ---------------------------------------------------------------------------


class CircularDependency(Exception):
    def __init__(self, chain):
        super().__init__(" -> ".join(chain))
        self.chain = chain


class ParentParseError(Exception):
    pass


def load_inheritance_config(path):
    """Return {extension_without_dot: dotted_pattern} or exit with an error."""
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except (ValueError, OSError, UnicodeDecodeError):
        fail("invalid inheritance config: %s" % path)
    if not isinstance(cfg, dict):
        fail("invalid inheritance config: %s" % path)
    patterns = {}
    for ext, entry in cfg.items():
        if not isinstance(entry, dict) or not isinstance(entry.get("pattern"), str) or not entry["pattern"]:
            fail("invalid inheritance config: %s" % path)
        patterns[str(ext).lower().lstrip(".")] = entry["pattern"]
    return patterns


def inheritance_pattern(patterns, ext):
    ext = ext.lower().lstrip(".")
    if ext in patterns:
        return patterns[ext]
    if ext == "yml":
        return patterns.get("yaml")
    if ext == "yaml":
        return patterns.get("yml")
    return None


def remove_directive(data, pattern):
    """Delete the directive key and any mappings left empty by its removal."""
    parts = split_path(pattern)
    chain = [data]
    node = data
    for part in parts[:-1]:
        node = node[part]
        chain.append(node)
    del chain[-1][parts[-1]]
    for i in range(len(parts) - 2, -1, -1):
        if len(chain[i + 1]) == 0:
            del chain[i][parts[i]]
        else:
            break


def get_directive(data, pattern):
    node = data
    for part in split_path(pattern):
        if not isinstance(node, Mapping) or part not in node:
            return None
        node = node[part]
    return node if isinstance(node, str) else None


def merge_parent(child, parent, prepare):
    """Merge parent into child in place; child values win, arrays are replaced wholesale."""
    for key, value in parent.items():
        if key not in child:
            child[key] = prepare(copy.deepcopy(value))
        elif isinstance(child[key], MutableMapping) and isinstance(value, Mapping):
            merge_parent(child[key], value, prepare)


def resolve_inheritance(data, path, display, patterns, prepare, stack=(), keep_directive=False):
    """Resolve the inheritance chain of `data` (loaded from `path`) in place.

    Returns True if any inheritance was applied.
    """
    if not isinstance(data, MutableMapping):
        return False
    ext = os.path.splitext(path)[1]
    pattern = inheritance_pattern(patterns, ext)
    if pattern is None:
        return False
    ref = get_directive(data, pattern)
    if ref is None:
        return False
    real = os.path.realpath(path)
    stack = stack + ((real, display),)
    parent_path = os.path.join(os.path.dirname(path), ref)
    parent_real = os.path.realpath(parent_path)
    for i, (seen, _) in enumerate(stack):
        if seen == parent_real:
            raise CircularDependency([d for _, d in stack] + [ref])
    if not os.path.isfile(parent_path):
        return False
    parent_ext = os.path.splitext(parent_path)[1].lower()
    handler_cls = HANDLERS.get(parent_ext)
    if handler_cls is None:
        raise ParentParseError(ref)
    try:
        with open(parent_path, encoding="utf-8") as f:
            parent_data = handler_cls().load(f.read())
    except (ParseError, OSError, UnicodeDecodeError):
        raise ParentParseError(ref)
    if parent_data is None:
        parent_data = {}
    if not isinstance(parent_data, Mapping):
        raise ParentParseError(ref)
    resolve_inheritance(parent_data, parent_path, ref, patterns, _identity, stack)
    if not keep_directive:
        remove_directive(data, pattern)
    parent_plain = to_plain(parent_data)
    if keep_directive and get_directive(parent_plain, pattern) is not None:
        # The parent's own directive must not leak into the child.
        remove_directive(parent_plain, pattern)
    merge_parent(data, parent_plain, prepare)
    return True


def find_config_files(root):
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            ext = os.path.splitext(name)[1].lower()
            if ext in HANDLERS:
                full = os.path.join(dirpath, name)
                rel = os.path.relpath(full, root).replace(os.sep, "/")
                found.append((rel, full, ext))
    found.sort(key=lambda t: t[0])
    return found


def main(argv):
    positional = []
    inheritance_path = None
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--inheritance":
            if i + 1 >= len(argv):
                positional = None
                break
            inheritance_path = argv[i + 1]
            i += 2
            continue
        if arg.startswith("--inheritance="):
            inheritance_path = arg.split("=", 1)[1]
        else:
            positional.append(arg)
        i += 1
    if positional is None or len(positional) != 2:
        sys.stderr.write("Usage: python migrate.py RULES_FILE TARGET_DIR [--inheritance FILE]\n")
        return 1
    rules_path, target = positional
    if not os.path.isfile(rules_path):
        fail("rules file not found: %s" % rules_path)
    try:
        with open(rules_path, encoding="utf-8") as f:
            rules = json.load(f)
    except (ValueError, OSError) as e:
        fail("invalid rules file %s: %s" % (rules_path, e))
    if not isinstance(rules, dict):
        fail("invalid rules file %s: expected a JSON object" % rules_path)
    if not os.path.isdir(target):
        fail("target directory not found: %s" % target)
    for name in sorted(rules):
        if is_validation_rule(rules[name]):
            error = check_validation_rule(name, rules[name])
            if error:
                fail("invalid rule: %s" % error)
            continue
        if is_file_rule(rules[name]):
            error = validate_file_rule(name, rules[name])
            if error:
                fail(error)
            continue
        error = validate_rule(name, rules[name])
        if error:
            fail("invalid rule: %s" % error)
    file_rules = [(n, r) for n, r in sorted(rules.items()) if is_file_rule(r)]
    patterns = load_inheritance_config(inheritance_path) if inheritance_path is not None else None

    # Parse everything first so a broken file aborts before any modification.
    loaded = []
    for rel, full, ext in find_config_files(target):
        handler = HANDLERS[ext]()
        try:
            with open(full, encoding="utf-8") as f:
                text = f.read()
            data = handler.load(text)
        except (ParseError, OSError, UnicodeDecodeError):
            fail("failed to parse %s" % os.path.join(target, rel))
        loaded.append((rel, full, handler, data))

    # Resolve inheritance (from the original on-disk content) before any rule runs.
    # When file relocation rules are present, directives are kept so that
    # references can be rewritten after files move, and in-tree parent configs
    # are left alone by content rules (they are bases, not deployable configs).
    keep_directive = bool(file_rules)
    inherited = set()
    parents = set()
    if patterns and keep_directive:
        for rel, full, handler, data in loaded:
            pattern = inheritance_pattern(patterns, os.path.splitext(rel)[1])
            ref = get_directive(data, pattern) if pattern and isinstance(data, Mapping) else None
            if ref is not None:
                target_rel = norm_rel(os.path.join(rel_dir(rel), ref).replace(os.sep, "/"))
                if target_rel is not None and target_rel != rel:
                    parents.add(target_rel)
    if patterns:
        for rel, full, handler, data in loaded:
            before = snapshot(data)
            try:
                resolve_inheritance(data, full, rel, patterns, getattr(handler, "prepare", _identity),
                                    keep_directive=keep_directive)
            except CircularDependency as e:
                fail("circular dependency detected: %s" % " -> ".join(e.chain))
            except ParentParseError as e:
                fail("failed to parse parent config: %s" % e.args[0])
            if snapshot(data) != before:
                inherited.add(rel)

    # Validation runs on merged configs, before any transformation; failures
    # abort the run without touching the disk.
    validation_rules = [(n, r) for n, r in sorted(rules.items()) if is_validation_rule(r)]
    if validation_rules:
        failures = run_validation(loaded, validation_rules)
        if failures:
            for ev in failures:
                sys.stdout.write(json.dumps(ev) + "\n")
            return 1

    ordered_rules = [(n, r) for n, r in sorted(rules.items(), key=lambda kv: kv[0])
                     if not is_validation_rule(r)]
    dirty = set()
    events = []
    for rel, full, handler, data in loaded:
        if data is None and isinstance(handler, YamlHandler):
            continue
        applied = []
        for name, rule in ordered_rules:
            if not isinstance(rule, dict) or is_file_rule(rule) or rel in parents:
                continue
            rtype = rule.get("type")
            applier = APPLIERS.get(rtype)
            if applier is None:
                continue
            if rtype == "merge_data" and not glob_matches(rule.get("glob", "**/*"), rel):
                continue
            before = snapshot(data)
            try:
                ok = applier(data, rule, getattr(handler, "prepare", _identity))
            except Exception:
                ok = False
            if ok and snapshot(data) != before:
                applied.append(name)
        if applied or rel in inherited:
            dirty.add(rel)
            events.append({"event": "file_updated", "file": rel, "rules_applied": applied})

    entries = [
        {"orig": rel, "cur": rel, "full": full, "handler": handler, "data": data}
        for rel, full, handler, data in loaded
    ]

    # Phase 3: plan file relocations (validated before touching the disk).
    for name, rule in file_rules:
        moves = plan_rule_moves(rule, sorted(entries, key=lambda e: e["cur"]))
        if not moves:
            continue
        occupied = {e["cur"] for e in entries}
        claimed = set()
        resolved = []
        for e, dest in moves:
            dest_rel = norm_rel(dest)
            if dest_rel is None:
                fail("invalid destination in rule '%s': %s" % (name, dest))
            if dest_rel == e["cur"]:
                continue
            on_disk = os.path.lexists(os.path.join(target, dest_rel)) and dest_rel not in occupied
            if dest_rel in occupied or dest_rel in claimed or on_disk:
                fail("destination already exists: %s" % dest_rel)
            claimed.add(dest_rel)
            resolved.append((e, dest_rel))
        for e, dest_rel in resolved:
            events.append({"event": "file_relocated", "from": e["cur"], "to": dest_rel})
            e["cur"] = dest_rel

    # Rewrite inheritance references affected by the moves.
    if patterns and file_rules:
        new_location = {e["orig"]: e["cur"] for e in entries}
        for e in sorted(entries, key=lambda e: e["cur"]):
            data = e["data"]
            pattern = inheritance_pattern(patterns, os.path.splitext(e["orig"])[1])
            if pattern is None or not isinstance(data, MutableMapping):
                continue
            ref = get_directive(data, pattern)
            if ref is None or os.path.isabs(ref):
                continue
            old_target = norm_rel(os.path.join(rel_dir(e["orig"]), ref).replace(os.sep, "/"))
            if old_target is None:
                continue
            new_target = new_location.get(old_target, old_target)
            new_ref = os.path.relpath(new_target, rel_dir(e["cur"]) or ".").replace(os.sep, "/")
            if new_ref == ref or (old_target == new_target and e["orig"] == e["cur"]):
                continue
            set_directive(data, pattern, getattr(e["handler"], "prepare", _identity)(new_ref))
            dirty.add(e["orig"])
            events.append({"event": "file_updated", "file": e["cur"], "rules_applied": [],
                           "reason": "inheritance_reference_update"})

    # Apply: read everything that moves, remove sources, then write destinations.
    outputs = []
    for e in entries:
        if e["orig"] in dirty:
            outputs.append((e, e["handler"].dump(e["data"]).encode("utf-8")))
        elif e["orig"] != e["cur"]:
            with open(e["full"], "rb") as f:
                outputs.append((e, f.read()))
    for e, _ in outputs:
        if e["orig"] != e["cur"]:
            os.remove(e["full"])
    for e, content in outputs:
        dest = os.path.join(target, *e["cur"].split("/"))
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as f:
            f.write(content)
    # Drop directories emptied by moves.
    root_real = os.path.realpath(target)
    for e in entries:
        if e["orig"] == e["cur"]:
            continue
        d = os.path.dirname(e["full"])
        while os.path.realpath(d) != root_real and os.path.isdir(d) and not os.listdir(d):
            os.rmdir(d)
            d = os.path.dirname(d)

    for ev in events:
        sys.stdout.write(json.dumps(ev) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
