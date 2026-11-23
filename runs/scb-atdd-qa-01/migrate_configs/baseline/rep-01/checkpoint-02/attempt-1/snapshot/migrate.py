#!/usr/bin/env python3
"""Config migration tool: apply transformation rules to a tree of config files."""

import copy
import io
import json
import os
import re
import sys
from collections.abc import Mapping, MutableMapping

CONFIG_EXTS = {".json": "json", ".yaml": "yaml", ".yml": "yaml", ".toml": "toml", ".ini": "ini"}


class ParseError(Exception):
    pass


# --------------------------------------------------------------------------
# Glob matching
# --------------------------------------------------------------------------

def glob_to_regex(pattern):
    i, n = 0, len(pattern)
    out = []
    while i < n:
        c = pattern[i]
        if c == "*":
            if pattern.startswith("**", i):
                j = i + 2
                while j < n and pattern[j] == "*":
                    j += 1
                at_start = i == 0 or pattern[i - 1] == "/"
                if at_start and j < n and pattern[j] == "/":
                    out.append("(?:.*/)?")
                    i = j + 1
                    continue
                if at_start and j == n:
                    out.append(".*")
                    i = j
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
                out.append("\\[")
                i += 1
            else:
                stuff = pattern[i + 1:j]
                if stuff and stuff[0] in "!^":
                    stuff = "^" + stuff[1:]
                stuff = stuff.replace("\\", "\\\\")
                out.append("[" + stuff + "]")
                i = j + 1
        elif c == "{":
            j = pattern.find("}", i)
            if j == -1:
                out.append(re.escape(c))
                i += 1
            else:
                alts = pattern[i + 1:j].split(",")
                out.append("(?:" + "|".join(glob_to_regex(a) for a in alts) + ")")
                i = j + 1
        else:
            out.append(re.escape(c))
            i += 1
    return "".join(out)


def glob_match(pattern, path):
    if pattern.startswith("./"):
        pattern = pattern[2:]
    return re.fullmatch(glob_to_regex(pattern), path, re.DOTALL) is not None


# --------------------------------------------------------------------------
# Generic data helpers
# --------------------------------------------------------------------------

def is_map(x):
    return isinstance(x, MutableMapping)


def to_plain(x):
    if isinstance(x, Mapping):
        return {"__map__": [[str(k), to_plain(v)] for k, v in x.items()]}
    if isinstance(x, (list, tuple)):
        return [to_plain(v) for v in x]
    if isinstance(x, bool):
        return bool(x)
    if isinstance(x, int):
        return int(x)
    if isinstance(x, float):
        return ["__float__", float(x)]
    if isinstance(x, str):
        return str(x)
    if x is None:
        return None
    return repr(x)


def fingerprint(data):
    return json.dumps(to_plain(data), sort_keys=False, default=repr)


def split_path(key):
    return str(key).split(".")


def lookup_parent(data, parts):
    """Return the mapping containing parts[-1], or None if the path doesn't exist."""
    cur = data
    for p in parts[:-1]:
        if not is_map(cur) or p not in cur:
            return None
        cur = cur[p]
    if not is_map(cur) or parts[-1] not in cur:
        return None
    return cur


def rename_in_place(mapping, old, new):
    """Rename key old->new in mapping, preserving position."""
    if hasattr(mapping, "insert") and hasattr(mapping, "pop") and not hasattr(mapping, "unwrap"):
        # ruamel CommentedMap
        keys = list(mapping.keys())
        pos = keys.index(old)
        value = mapping[old]
        if new in mapping:
            if keys.index(new) < pos:
                pos -= 1
            del mapping[new]
        del mapping[old]
        mapping.insert(pos, new, value)
        return
    items = list(mapping.items())
    # Only rebuild from the first affected position onwards to minimise churn.
    keys = [k for k, _ in items]
    start = min(keys.index(old), keys.index(new) if new in keys else len(keys))
    items = items[start:]
    new_items = []
    for k, v in items:
        if k == new:
            continue
        if k == old:
            new_items.append((new, v))
        else:
            new_items.append((k, v))
    for k, _ in items:
        del mapping[k]
    for k, v in new_items:
        mapping[k] = v


def apply_replace(data, rule, ctx):
    parts = split_path(rule["key"])
    parent = lookup_parent(data, parts)
    if parent is None:
        return
    parent[parts[-1]] = ctx.convert(copy.deepcopy(rule.get("value")))


def apply_rename(data, rule, ctx):
    old_parts = split_path(rule["old_key"])
    new_parts = split_path(rule["new_key"])
    parent = lookup_parent(data, old_parts)
    if parent is None or old_parts == new_parts:
        return
    if old_parts[:-1] == new_parts[:-1]:
        rename_in_place(parent, old_parts[-1], new_parts[-1])
        return
    # Moving to a different parent: ensure the destination path exists.
    cur = data
    for p in new_parts[:-1]:
        if p not in cur or not is_map(cur[p]):
            if p in cur and not is_map(cur[p]):
                return
            cur[p] = ctx.convert({})
        cur = cur[p]
    value = parent[old_parts[-1]]
    # Guard against moving a node into itself.
    if new_parts[:len(old_parts)] == old_parts:
        return
    del parent[old_parts[-1]]
    cur[new_parts[-1]] = value


def deep_merge(target, src, ctx):
    for k, v in src.items():
        if k in target and is_map(target[k]) and isinstance(v, Mapping):
            deep_merge(target[k], v, ctx)
        else:
            try:
                target[k] = ctx.convert(copy.deepcopy(v))
            except _SkipRule:
                pass


def apply_merge(data, rule, ctx):
    pattern = rule.get("glob")
    if pattern is not None and not glob_match(pattern, ctx.relpath):
        return
    src = rule.get("data")
    if not isinstance(src, Mapping) or not is_map(data):
        return
    deep_merge(data, src, ctx)


# --------------------------------------------------------------------------
# Checkpoint 2: pattern / template / conditional rules
# --------------------------------------------------------------------------

_MISSING = object()
_TEMPLATE_VAR = re.compile(r"\$\{([^}]*)\}")
_INDEX = re.compile(r"\d+")


def is_seq(x):
    return isinstance(x, list)


def get_child(container, part):
    if is_map(container):
        return container[part] if part in container else _MISSING
    if is_seq(container) and _INDEX.fullmatch(part):
        idx = int(part)
        if idx < len(container):
            return container[idx]
    return _MISSING


def resolve_path(data, parts):
    """Return (container, accessor) for the path, or None if missing."""
    cur = data
    for p in parts[:-1]:
        cur = get_child(cur, p)
        if cur is _MISSING:
            return None
    last = parts[-1]
    if is_map(cur):
        return (cur, last) if last in cur else None
    if is_seq(cur) and _INDEX.fullmatch(last) and int(last) < len(cur):
        return (cur, int(last))
    return None


def get_value(data, key):
    loc = resolve_path(data, split_path(key))
    if loc is None:
        return _MISSING
    container, acc = loc
    return container[acc]


def to_json_plain(v):
    if isinstance(v, Mapping):
        return {str(k): to_json_plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [to_json_plain(x) for x in v]
    if isinstance(v, bool):
        return bool(v)
    if isinstance(v, int):
        return int(v)
    if isinstance(v, float):
        return float(v)
    if isinstance(v, str):
        return str(v)
    if v is None:
        return None
    return str(v)


def value_to_str(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return "null"
    if isinstance(v, str):
        return str(v)
    if isinstance(v, int):
        return str(int(v))
    if isinstance(v, float):
        return repr(float(v))
    if isinstance(v, (Mapping, list, tuple)):
        return json.dumps(to_json_plain(v), ensure_ascii=False)
    return str(v)


def substitute(template, variables):
    def repl(m):
        name = m.group(1)
        if name in variables:
            return value_to_str(variables[name])
        return m.group(0)
    return _TEMPLATE_VAR.sub(repl, template)


def substitute_deep(value, variables):
    if isinstance(value, str):
        return substitute(value, variables)
    if isinstance(value, Mapping):
        return {(substitute(k, variables) if isinstance(k, str) else k): substitute_deep(v, variables)
                for k, v in value.items()}
    if isinstance(value, list):
        return [substitute_deep(v, variables) for v in value]
    return value


def parse_pattern(pattern):
    comps = []
    for part in split_path(pattern):
        m = re.fullmatch(r"\$\{([^}]+)\}|\$(.+)", part)
        if m:
            comps.append(("var", m.group(1) or m.group(2)))
        elif part == "*":
            comps.append(("any", None))
        else:
            comps.append(("lit", part))
    return comps


def match_pattern(data, comps):
    """Return a list of (container, accessor, captures) for every match."""
    results = []

    def children(node):
        if is_map(node):
            return [(k, str(k)) for k in list(node.keys())]
        if is_seq(node):
            return [(i, str(i)) for i in range(len(node))]
        return []

    def walk(node, idx, caps):
        kind, arg = comps[idx]
        last = idx == len(comps) - 1
        for acc, name in children(node):
            if kind == "lit" and name != arg:
                continue
            new_caps = caps
            if kind == "var":
                if arg in caps and caps[arg] != name:
                    continue
                new_caps = dict(caps)
                new_caps[arg] = name
            if last:
                results.append((node, acc, new_caps))
            else:
                walk(node[acc], idx + 1, new_caps)

    if comps:
        walk(data, 0, {})
    return results


def apply_pattern_replace(data, rule, ctx):
    pattern = rule.get("key_pattern")
    if not isinstance(pattern, str) or pattern == "":
        return
    matches = match_pattern(data, parse_pattern(pattern))
    value = rule.get("value")
    for container, acc, caps in matches:
        try:
            container[acc] = ctx.convert(substitute_deep(copy.deepcopy(value), caps))
        except _SkipRule:
            continue


def apply_template_string(data, rule, ctx):
    key = rule.get("key")
    if not isinstance(key, str):
        return
    loc = resolve_path(data, split_path(key))
    if loc is None:
        return
    container, acc = loc
    if not isinstance(container[acc], str):
        return
    values = {}
    for name, path in (rule.get("variables") or {}).items():
        v = get_value(data, path)
        if v is _MISSING:
            return
        values[name] = v
    container[acc] = ctx.convert(substitute(rule["template"], values))


def values_equal(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and bool(a) == bool(b)
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    return to_json_plain(a) == to_json_plain(b)


CONDITION_TYPES = ("current_value_equals", "current_value_not_equals", "current_value_matches")


def apply_conditional_replace(data, rule, ctx):
    key = rule.get("key")
    if not isinstance(key, str):
        return
    loc = resolve_path(data, split_path(key))
    if loc is None:
        return
    container, acc = loc
    current = container[acc]
    cond = rule["condition"]
    if "current_value_equals" in cond and not values_equal(current, cond["current_value_equals"]):
        return
    if "current_value_not_equals" in cond and values_equal(current, cond["current_value_not_equals"]):
        return
    if "current_value_matches" in cond:
        if re.search(cond["current_value_matches"], value_to_str(current)) is None:
            return
    container[acc] = ctx.convert(copy.deepcopy(rule.get("value")))


def validate_rules(rules):
    for name in sorted(rules):
        rule = rules[name]
        if not isinstance(rule, dict):
            continue
        rtype = rule.get("type")
        if rtype == "pattern_replace":
            if "key_pattern" not in rule:
                return "rule '%s': pattern_replace requires a 'key_pattern' field" % name
            if not isinstance(rule["key_pattern"], str):
                return "rule '%s': 'key_pattern' must be a string" % name
        elif rtype == "template_string":
            if not isinstance(rule.get("template"), str):
                return "rule '%s': template_string requires a 'template' field containing a string" % name
            variables = rule.get("variables")
            if not isinstance(variables, dict):
                return "rule '%s': template_string requires a 'variables' object" % name
            for vname, path in variables.items():
                if not isinstance(path, str):
                    return "rule '%s': variable '%s' must be a string key path" % (name, vname)
        elif rtype == "conditional_replace":
            cond = rule.get("condition")
            if not isinstance(cond, dict):
                return "rule '%s': conditional_replace requires a 'condition' block" % name
            if not any(c in cond for c in CONDITION_TYPES):
                return ("rule '%s': condition must contain at least one of %s"
                        % (name, ", ".join(CONDITION_TYPES)))
            if "current_value_matches" in cond:
                pat = cond["current_value_matches"]
                if not isinstance(pat, str):
                    return "rule '%s': 'current_value_matches' must be a regex string" % name
                try:
                    re.compile(pat)
                except re.error as e:
                    return "rule '%s': invalid regex in 'current_value_matches': %s" % (name, e)
    return None


RULE_HANDLERS = {
    "replace_value": apply_replace,
    "rename_key": apply_rename,
    "merge_data": apply_merge,
    "pattern_replace": apply_pattern_replace,
    "template_string": apply_template_string,
    "conditional_replace": apply_conditional_replace,
}


# --------------------------------------------------------------------------
# Format handlers
# --------------------------------------------------------------------------

class JsonHandler:
    def __init__(self, text):
        self.text = text
        try:
            self.data = json.loads(text)
        except ValueError as e:
            raise ParseError(str(e))
        self.indent = self._detect_indent(text)
        self.trailing_newline = text.endswith("\n")

    @staticmethod
    def _detect_indent(text):
        lines = text.splitlines()
        if len(lines) <= 1:
            return None
        for line in lines[1:]:
            stripped = line.lstrip(" \t")
            if stripped and len(stripped) != len(line):
                return line[: len(line) - len(stripped)]
        return None

    def convert(self, v):
        return v

    def dump(self):
        if self.indent is None and "\n" in self.text.strip():
            indent = 2
        else:
            indent = self.indent
        out = json.dumps(self.data, indent=indent, ensure_ascii=False)
        if self.trailing_newline:
            out += "\n"
        return out


class YamlHandler:
    def __init__(self, text):
        from ruamel.yaml import YAML
        from ruamel.yaml.comments import CommentedMap
        from ruamel.yaml.util import load_yaml_guess_indent

        self.text = text
        try:
            data, ind, bsi = load_yaml_guess_indent(text)
        except Exception as e:
            raise ParseError(str(e))
        yaml = YAML(typ="rt")
        yaml.preserve_quotes = True
        yaml.width = 4096
        mapping_ind = self._mapping_indent(text) or ind or 2
        if bsi is None:
            offset = max(mapping_ind - 2, 0)
            seq_ind = mapping_ind
        else:
            offset = bsi
            seq_ind = max(ind or 2, offset + 2)
        yaml.indent(mapping=mapping_ind, sequence=seq_ind, offset=offset)
        if text.lstrip().startswith("---"):
            yaml.explicit_start = True
        self.yaml = yaml
        try:
            data = yaml.load(text)
        except Exception as e:
            raise ParseError(str(e))
        if data is None:
            data = CommentedMap()
        self.data = data

    @staticmethod
    def _mapping_indent(text):
        prev = None
        for line in text.splitlines():
            stripped = line.lstrip(" ")
            if not stripped or stripped.startswith("#"):
                continue
            cur_ind = len(line) - len(stripped)
            if prev is not None:
                p_ind, p_text = prev
                if (p_text.rstrip().endswith(":") and not p_text.startswith("- ")
                        and not stripped.startswith("-") and cur_ind > p_ind):
                    return cur_ind - p_ind
            prev = (cur_ind, stripped)
        return None

    def convert(self, v):
        from ruamel.yaml.comments import CommentedMap, CommentedSeq

        if isinstance(v, Mapping):
            m = CommentedMap()
            for k, val in v.items():
                m[k] = self.convert(val)
            return m
        if isinstance(v, list):
            s = CommentedSeq()
            for val in v:
                s.append(self.convert(val))
            return s
        return v

    def dump(self):
        buf = io.StringIO()
        self.yaml.dump(self.data, buf)
        return buf.getvalue()


class TomlHandler:
    def __init__(self, text):
        import tomlkit

        self.text = text
        try:
            self.data = tomlkit.parse(text)
        except Exception as e:
            raise ParseError(str(e))

    def convert(self, v):
        if v is None:
            raise _SkipRule()
        if isinstance(v, Mapping):
            return {k: self.convert(val) for k, val in v.items()}
        if isinstance(v, list):
            return [self.convert(val) for val in v if val is not None]
        return v

    def dump(self):
        import tomlkit

        out = tomlkit.dumps(self.data)
        if not self.text[:1].isspace():
            out = out.lstrip("\n")
        return out


class _SkipRule(Exception):
    pass


_INI_SECTION = re.compile(r"^\s*\[([^\]]*)\]\s*(?:[;#].*)?$")
_INI_KV = re.compile(r"^(\s*)([^=:\s][^=:]*?)(\s*[=:]\s*)(.*?)(\s*)$")


class IniHandler:
    """Line-preserving INI handler.

    Data model: top-level (section-less) keys map to strings; sections map to dicts.
    """

    def __init__(self, text):
        self.text = text
        self.trailing_newline = text.endswith("\n") or text == ""
        # blocks: list of (section_name or None, header_line or None, list of line entries)
        # line entry: ("raw", text) | ("kv", key, prefix, value)
        self.blocks = [[None, None, []]]
        self.sep = " = "
        sep_found = False
        data = {}
        cur = data
        last_kv = None
        for lineno, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            block_lines = self.blocks[-1][2]
            if not stripped or stripped[0] in ";#":
                block_lines.append(["raw", line])
                last_kv = None if not stripped else last_kv
                continue
            m = _INI_SECTION.match(line)
            if m:
                name = m.group(1).strip()
                self.blocks.append([name, line, []])
                existing = data.get(name)
                if not isinstance(existing, dict):
                    data[name] = {}
                cur = data[name]
                last_kv = None
                continue
            if line[:1] in " \t" and last_kv is not None:
                # continuation line
                last_kv[3] += "\n" + stripped
                last_kv.append(True)  # mark as multi-line
                cur[last_kv[1]] = last_kv[3]
                continue
            m = _INI_KV.match(line)
            if not m:
                raise ParseError("invalid line %d: %r" % (lineno, line))
            lead, key, sep, value, _trail = m.groups()
            key = key.strip()
            if not sep_found:
                self.sep = sep
                sep_found = True
            entry = ["kv", key, lead + key + sep, value]
            block_lines.append(entry)
            cur[key] = value
            last_kv = entry
        self.data = data
        self.orig = copy.deepcopy(data)

    @staticmethod
    def stringify(v):
        if isinstance(v, bool):
            return "true" if v else "false"
        if v is None:
            return ""
        if isinstance(v, str):
            return v
        if isinstance(v, (int, float)):
            return json.dumps(v)
        return str(to_json(v))

    def convert(self, v):
        # Keep values raw here; normalize() stringifies the INI-representable levels.
        return v

    def normalize(self):
        """INI values are strings: stringify scalars at top level and in sections.

        Mappings nested inside a section are kept raw (rendered on dump)."""
        data = self.data
        for k, v in list(data.items()):
            if isinstance(v, Mapping):
                for sk, sv in list(v.items()):
                    if not isinstance(sv, Mapping):
                        v[sk] = self.stringify(sv)
            else:
                data[k] = self.stringify(v)

    def _kv_line(self, key, value, prefix=None):
        if prefix is None:
            prefix = key + self.sep
        sval = self.stringify(value)
        if "\n" in sval:
            first, *rest = sval.split("\n")
            return "\n".join([prefix + first] + ["    " + r for r in rest])
        return (prefix + sval).rstrip() if sval == "" else prefix + sval

    def _emit_entries(self, lines, orig_map, new_map):
        """Emit lines for a block given its original and new key/value maps."""
        out = []
        orig_keys = [k for k, v in orig_map.items() if not isinstance(v, dict)]
        new_keys = [k for k, v in new_map.items() if not isinstance(v, dict)]
        added = [k for k in new_keys if k not in orig_keys]
        # Pair removed keys with added keys at the same position (renames).
        substitutions = {}
        for idx, k in enumerate(orig_keys):
            if k not in new_keys and idx < len(new_keys) and new_keys[idx] in added \
                    and new_keys[idx] not in substitutions.values():
                substitutions[k] = new_keys[idx]
        remaining_added = [k for k in added if k not in substitutions.values()]
        emitted = set()
        for entry in lines:
            if entry[0] == "raw":
                out.append(entry[1])
                continue
            _, key, prefix, value = entry[:4]
            if key in emitted:
                continue
            if key in new_keys:
                nv = new_map[key]
                if isinstance(nv, str) and nv == orig_map.get(key) and len(entry) == 4:
                    out.append(prefix + value if value else prefix.rstrip())
                elif isinstance(nv, str) and nv == orig_map.get(key):
                    out.append(self._kv_line(key, nv, prefix))
                else:
                    out.append(self._kv_line(key, nv, prefix))
                emitted.add(key)
            elif key in substitutions:
                nk = substitutions[key]
                lead = prefix[: len(prefix) - len(prefix.lstrip())]
                sep = prefix[len(lead) + len(key):]
                out.append(self._kv_line(nk, new_map[nk], lead + nk + sep))
                emitted.add(nk)
        # Append new keys before trailing blank lines.
        if remaining_added:
            trailing = []
            while out and not out[-1].strip():
                trailing.insert(0, out.pop())
            for k in remaining_added:
                out.append(self._kv_line(k, new_map[k]))
            out.extend(trailing)
        return out

    def dump(self):
        out = []
        new = self.data
        # Preamble (section-less keys)
        top_new = {k: v for k, v in new.items() if not isinstance(v, Mapping)}
        top_orig = {k: v for k, v in self.orig.items() if not isinstance(v, dict)}
        out.extend(self._emit_entries(self.blocks[0][2], top_orig, top_new))
        if top_new and not self.blocks[0][2] and len(self.blocks) > 1:
            out.append("")
        seen_sections = set()
        for name, header, lines in self.blocks[1:]:
            sec_new = new.get(name)
            if not isinstance(sec_new, Mapping):
                continue
            first = name not in seen_sections
            seen_sections.add(name)
            orig_sec = self.orig.get(name, {})
            if first:
                # Collect all original lines for possibly duplicated sections.
                out.append(header)
                out.extend(self._emit_entries(lines, orig_sec, self._flatten(sec_new)))
            # duplicated section headers merged into the first occurrence
        new_sections = [k for k, v in new.items() if isinstance(v, Mapping) and k not in seen_sections]
        for name in new_sections:
            if out and out[-1].strip():
                out.append("")
            out.append("[%s]" % name)
            for k, v in self._flatten(new[name]).items():
                out.append(self._kv_line(k, v))
        text = "\n".join(out)
        if self.trailing_newline and text:
            text += "\n"
        return text

    @staticmethod
    def _flatten(section):
        # Nested mappings inside a section have no INI representation; store as JSON.
        res = {}
        for k, v in section.items():
            if isinstance(v, Mapping):
                res[k] = str(to_json(v))
            else:
                res[k] = v
        return res


def to_json(v):
    if isinstance(v, Mapping):
        return {k: to_json(x) for k, x in v.items()}
    if isinstance(v, list):
        return [to_json(x) for x in v]
    return v


HANDLERS = {"json": JsonHandler, "yaml": YamlHandler, "toml": TomlHandler, "ini": IniHandler}


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def error(msg):
    sys.stderr.write("Error: %s\n" % msg)
    sys.exit(1)


def collect_files(target):
    result = []
    for root, dirs, files in os.walk(target):
        dirs.sort()
        for name in files:
            ext = os.path.splitext(name)[1].lower()
            if ext in CONFIG_EXTS:
                full = os.path.join(root, name)
                if not os.path.isfile(full):
                    continue
                rel = os.path.relpath(full, target).replace(os.sep, "/")
                result.append((rel, full, CONFIG_EXTS[ext]))
    result.sort(key=lambda t: t[0])
    return result


class Context:
    def __init__(self, handler, relpath):
        self.handler = handler
        self.relpath = relpath

    def convert(self, v):
        return self.handler.convert(v)


def main(argv):
    if len(argv) != 3:
        sys.stderr.write("Usage: python migrate.py RULES_FILE TARGET_DIR\n")
        return 1
    rules_path, target = argv[1], argv[2]
    if not os.path.isfile(rules_path):
        error("rules file not found: %s" % rules_path)
    try:
        with open(rules_path, encoding="utf-8") as f:
            rules = json.load(f)
    except (ValueError, OSError):
        error("invalid rules file: %s" % rules_path)
    if not isinstance(rules, dict):
        error("invalid rules file: %s" % rules_path)
    problem = validate_rules(rules)
    if problem:
        error("invalid rule: %s" % problem)
    if not os.path.isdir(target):
        error("target directory not found: %s" % target)

    files = collect_files(target)
    loaded = []
    for rel, full, fmt in files:
        display = os.path.join(target, rel)
        try:
            with open(full, encoding="utf-8") as f:
                text = f.read()
            handler = HANDLERS[fmt](text)
        except (ParseError, UnicodeDecodeError, OSError):
            error("failed to parse %s" % display)
        loaded.append((rel, full, handler))

    ordered = sorted(rules.items(), key=lambda kv: kv[0])
    for rel, full, handler in loaded:
        ctx = Context(handler, rel)
        applied = []
        for name, rule in ordered:
            if not isinstance(rule, dict):
                continue
            fn = RULE_HANDLERS.get(rule.get("type"))
            if fn is None:
                continue
            before = fingerprint(handler.data)
            try:
                fn(handler.data, rule, ctx)
            except _SkipRule:
                continue
            if hasattr(handler, "normalize"):
                handler.normalize()
            if fingerprint(handler.data) != before:
                applied.append(name)
        if applied:
            new_text = handler.dump()
            with open(full, "w", encoding="utf-8") as f:
                f.write(new_text)
            print(json.dumps({"event": "file_updated", "file": rel, "rules_applied": applied}))
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
