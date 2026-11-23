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
    for container, acc, _caps in match_path(data, parse_path(rule["key"])):
        try:
            container[acc] = ctx.convert(copy.deepcopy(rule.get("value")))
        except _SkipRule:
            continue


def apply_rename(data, rule, ctx):
    old_toks = parse_path(rule["old_key"])
    new_toks = parse_path(rule["new_key"])
    if not old_toks or not new_toks or old_toks == new_toks:
        return
    if old_toks[:-1] == new_toks[:-1] and old_toks[-1][0] == "lit" and new_toks[-1][0] == "lit":
        new_name = new_toks[-1][1]
        for container, acc, _caps in match_path(data, old_toks):
            if is_map(container) and acc in container:
                rename_in_place(container, acc, new_name)
        return
    if any(t[0] != "lit" for t in new_toks):
        return
    matches = [m for m in match_path(data, old_toks) if is_map(m[0])]
    if not matches:
        return
    parent, old_name, _ = matches[0]
    new_parts = [t[1] for t in new_toks]
    # Moving to a different parent: ensure the destination path exists.
    value = parent[old_name]
    cur = data
    for p in new_parts[:-1]:
        if not is_map(cur):
            return
        if p in cur and is_map(cur[p]):
            if cur[p] is value:
                return  # moving a node into itself
            cur = cur[p]
            continue
        if p in cur:
            return
        cur[p] = ctx.convert({})
        cur = cur[p]
    if not is_map(cur):
        return
    if cur is parent and new_parts[-1] == old_name:
        return
    del parent[old_name]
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


def split_segments(key):
    """Split a dotted path on '.' characters that are not inside brackets."""
    segs, buf, depth = [], [], 0
    for ch in str(key):
        if ch == "[":
            depth += 1
        elif ch == "]" and depth:
            depth -= 1
        if ch == "." and depth == 0:
            segs.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    segs.append("".join(buf))
    return segs


def parse_filter_value(raw):
    s = raw.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        return s[1:-1], s[1:-1], True
    if s == "true":
        return True, s, False
    if s == "false":
        return False, s, False
    if s == "null":
        return None, s, False
    if re.fullmatch(r"-?\d+", s):
        return int(s), s, False
    if re.fullmatch(r"-?(\d+\.\d*|\.\d+)([eE][-+]?\d+)?|-?\d+[eE][-+]?\d+", s):
        return float(s), s, False
    return s, s, True


def parse_filter(body):
    conds = []
    for part in body.split("&"):
        if not part.strip():
            continue
        if "!=" in part:
            k, v = part.split("!=", 1)
            neg = True
        elif "=" in part:
            k, v = part.split("=", 1)
            neg = False
        else:
            conds.append((part.strip(), None, None, False, "exists"))
            continue
        val, raw, is_str = parse_filter_value(v)
        conds.append((k.strip(), val, raw, is_str, "ne" if neg else "eq"))
    return tuple(conds)


def filter_value_matches(actual, val, raw, is_str):
    if is_str:
        return isinstance(actual, str) and str(actual) == val
    if values_equal(actual, val):
        return True
    return isinstance(actual, str) and not isinstance(actual, bool) and str(actual) == raw


def element_matches(elem, conds):
    if not is_map(elem):
        return False
    for key, val, raw, is_str, op in conds:
        present = key in elem
        if op == "exists":
            if not present:
                return False
            continue
        ok = present and filter_value_matches(elem[key], val, raw, is_str)
        if op == "eq" and not ok:
            return False
        if op == "ne" and ok:
            return False
    return True


def parse_path(key, pattern=False):
    """Parse a key path into tokens.

    Tokens: ("lit", name) ("any",) ("var", name) ("idx", n) ("all",) ("filter", conds)
    """
    toks = []
    for seg in split_segments(key):
        brackets = []
        i = seg.find("[")
        if i != -1 and seg.endswith("]"):
            name, rest = seg[:i], seg[i:]
            ok = True
            while rest:
                if not rest.startswith("["):
                    ok = False
                    break
                depth, j = 0, 0
                while j < len(rest):
                    if rest[j] == "[":
                        depth += 1
                    elif rest[j] == "]":
                        depth -= 1
                        if depth == 0:
                            break
                    j += 1
                if j >= len(rest):
                    ok = False
                    break
                brackets.append(rest[1:j])
                rest = rest[j + 1:]
            if not ok:
                name, brackets = seg, []
        else:
            name = seg
        if name or not brackets:
            m = re.fullmatch(r"\$\{([^}]+)\}|\$(.+)", name) if pattern else None
            if m:
                toks.append(("var", m.group(1) or m.group(2)))
            elif pattern and name == "*":
                toks.append(("any",))
            else:
                toks.append(("lit", name))
        for b in brackets:
            bs = b.strip()
            if bs == "*":
                toks.append(("all",))
            elif re.fullmatch(r"-?\d+", bs):
                toks.append(("idx", int(bs)))
            elif bs.startswith("?"):
                toks.append(("filter", parse_filter(bs[1:])))
            elif len(bs) >= 2 and bs[0] == bs[-1] and bs[0] in "\"'":
                toks.append(("lit", bs[1:-1]))
            else:
                toks.append(("lit", bs))
    return toks


def _children(node, tok, caps):
    kind = tok[0]
    if kind == "lit":
        name = tok[1]
        if is_map(node):
            if name in node:
                yield name, caps
        elif is_seq(node) and _INDEX.fullmatch(name) and int(name) < len(node):
            yield int(name), caps
    elif kind in ("any", "var"):
        if is_map(node):
            items = [(k, str(k)) for k in list(node.keys())]
        elif is_seq(node):
            items = [(i, str(i)) for i in range(len(node))]
        else:
            items = []
        for acc, name in items:
            if kind == "var":
                var = tok[1]
                if var in caps and caps[var] != name:
                    continue
                new_caps = dict(caps)
                new_caps[var] = name
                yield acc, new_caps
            else:
                yield acc, caps
    elif kind == "idx":
        if is_seq(node):
            n = tok[1]
            if n < 0:
                n += len(node)
            if 0 <= n < len(node):
                yield n, caps
    elif kind == "all":
        if is_seq(node):
            for i in range(len(node)):
                yield i, caps
    elif kind == "filter":
        if is_seq(node):
            for i, elem in enumerate(list(node)):
                if element_matches(elem, tok[1]):
                    yield i, caps


def match_path(data, toks):
    """Return a list of (container, accessor, captures) for every match."""
    results = []

    def walk(node, idx, caps):
        last = idx == len(toks) - 1
        for acc, new_caps in list(_children(node, toks[idx], caps)):
            if last:
                results.append((node, acc, new_caps))
            else:
                walk(node[acc], idx + 1, new_caps)

    if toks:
        walk(data, 0, {})
    return results


def get_value(data, key):
    matches = match_path(data, parse_path(key))
    if not matches:
        return _MISSING
    container, acc, _ = matches[0]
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


def apply_pattern_replace(data, rule, ctx):
    pattern = rule.get("key_pattern")
    if not isinstance(pattern, str) or pattern == "":
        return
    matches = match_path(data, parse_path(pattern, pattern=True))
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
    targets = [(c, a) for c, a, _ in match_path(data, parse_path(key)) if isinstance(c[a], str)]
    if not targets:
        return
    values = {}
    for name, path in (rule.get("variables") or {}).items():
        v = get_value(data, path)
        if v is _MISSING:
            return
        values[name] = v
    result = substitute(rule["template"], values)
    for container, acc in targets:
        container[acc] = ctx.convert(result)


def values_equal(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and bool(a) == bool(b)
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    return to_json_plain(a) == to_json_plain(b)


CONDITION_TYPES = ("current_value_equals", "current_value_not_equals", "current_value_matches")


def condition_holds(current, cond):
    if "current_value_equals" in cond and not values_equal(current, cond["current_value_equals"]):
        return False
    if "current_value_not_equals" in cond and values_equal(current, cond["current_value_not_equals"]):
        return False
    if "current_value_matches" in cond:
        if re.search(cond["current_value_matches"], value_to_str(current)) is None:
            return False
    return True


def apply_conditional_replace(data, rule, ctx):
    key = rule.get("key")
    if not isinstance(key, str):
        return
    cond = rule["condition"]
    for container, acc, _ in match_path(data, parse_path(key)):
        if not condition_holds(container[acc], cond):
            continue
        try:
            container[acc] = ctx.convert(copy.deepcopy(rule.get("value")))
        except _SkipRule:
            continue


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
        if getattr(self, "inherited", False):
            out = re.sub(r"(?m)^([^\n\[#][^\n]*)\n(?=\[)", "\\1\n\n", out)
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


def collect_files(target, include_all=False):
    result = []
    for root, dirs, files in os.walk(target):
        dirs.sort()
        for name in files:
            ext = os.path.splitext(name)[1].lower()
            if include_all and ext not in CONFIG_EXTS:
                full = os.path.join(root, name)
                if name.startswith(".migrate-tmp-") or not os.path.isfile(full):
                    continue
                rel = os.path.relpath(full, target).replace(os.sep, "/")
                result.append((rel, full, None))
                continue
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


# --------------------------------------------------------------------------
# Checkpoint 3: inheritance
# --------------------------------------------------------------------------

INHERIT_FORMATS = {"yaml": "yaml", "yml": "yaml", "json": "json", "toml": "toml", "ini": "ini"}


class InheritanceError(Exception):
    pass


def load_inheritance_config(path):
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except (ValueError, OSError, UnicodeDecodeError):
        return None
    if not isinstance(cfg, dict):
        return None
    result = {}
    for ext, entry in cfg.items():
        fmt = INHERIT_FORMATS.get(str(ext).lower().lstrip("."))
        if fmt is None:
            return None
        if not isinstance(entry, dict):
            return None
        pattern = entry.get("pattern")
        if not isinstance(pattern, str) or not pattern or any(p == "" for p in pattern.split(".")):
            return None
        result.setdefault(fmt, pattern.split("."))
    return result


def native(v):
    """Convert format-specific containers/scalars into plain Python values."""
    if isinstance(v, Mapping):
        return {str(k): native(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [native(x) for x in v]
    if isinstance(v, bool):
        return bool(v)
    if isinstance(v, int):
        return int(v)
    if isinstance(v, float):
        return float(v)
    if isinstance(v, str):
        return str(v)
    if hasattr(v, "unwrap"):
        try:
            return v.unwrap()
        except Exception:
            return v
    return v


def inherit_merge(child, parent, convert):
    """Merge parent into child; child values take precedence."""
    for k, pv in parent.items():
        if k in child:
            cv = child[k]
            if is_map(cv) and isinstance(pv, Mapping):
                inherit_merge(cv, pv, convert)
            continue
        try:
            child[k] = convert(native(pv))
        except _SkipRule:
            pass


def remove_directive(data, parts):
    chain = [data]
    cur = data
    for p in parts[:-1]:
        cur = cur[p]
        chain.append(cur)
    del chain[-1][parts[-1]]
    for i in range(len(parts) - 2, -1, -1):
        node = chain[i + 1]
        if is_map(node) and len(node) == 0:
            del chain[i][parts[i]]
        else:
            break


def directive_value(data, parts):
    cur = data
    for p in parts:
        if not is_map(cur) or p not in cur:
            return _MISSING
        cur = cur[p]
    return cur


def file_format(path):
    return CONFIG_EXTS.get(os.path.splitext(path)[1].lower())


def resolve_inheritance(handler, full, fmt, name, inherit_cfg, stack, parents=None, keep_directive=False):
    """Resolve inheritance for handler.data in place. Returns True if modified.

    stack: list of (realpath, display_name) of files currently being resolved.
    """
    parts = inherit_cfg.get(fmt)
    if parts is None:
        return False
    ref = directive_value(handler.data, parts)
    if ref is _MISSING or not isinstance(ref, str) or ref == "":
        return False
    ref = str(ref)
    parent_full = os.path.normpath(os.path.join(os.path.dirname(full), ref))
    real = os.path.realpath(parent_full)
    chain = stack + [(os.path.realpath(full), name)]
    for rp, _ in chain:
        if rp == real:
            names = [n for _, n in chain] + [ref]
            raise InheritanceError("circular dependency detected: %s" % " -> ".join(names))
    if not os.path.isfile(parent_full):
        return False
    parent_fmt = file_format(parent_full) or fmt
    try:
        with open(parent_full, encoding="utf-8") as f:
            text = f.read()
        parent = HANDLERS[parent_fmt](text)
    except (ParseError, UnicodeDecodeError, OSError):
        raise InheritanceError("failed to parse parent config: %s" % ref)
    if not is_map(parent.data):
        raise InheritanceError("failed to parse parent config: %s" % ref)
    if parents is not None:
        parents.add(real)
    resolve_inheritance(parent, parent_full, parent_fmt, ref, inherit_cfg, chain, parents)
    if not keep_directive:
        remove_directive(handler.data, parts)
    if not is_map(handler.data):
        return True
    inherit_merge(handler.data, parent.data, handler.convert)
    if hasattr(handler, "normalize"):
        handler.normalize()
    handler.inherited = True
    return True


def parse_args(argv):
    args = argv[1:]
    positional = []
    inheritance = None
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--inheritance":
            if i + 1 >= len(args):
                return None
            inheritance = args[i + 1]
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


# --------------------------------------------------------------------------
# Checkpoint 4: file relocation
# --------------------------------------------------------------------------

FILE_RULE_TYPES = ("path_rename", "content_rename", "relocate_files")
_PATH_VAR = re.compile(r"\$\{([^}]+)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


class RelocationError(Exception):
    pass


def is_file_rule(rule):
    return isinstance(rule, dict) and rule.get("scope") == "file"


def glob_is_valid(pattern):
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
        if c == "]":
            return False
        if c == "{":
            depth_brace += 1
        elif c == "}":
            if depth_brace == 0:
                return False
            depth_brace -= 1
        i += 1
    return depth_brace == 0


def path_pattern_is_valid(pattern):
    if pattern.startswith("/") or not glob_is_valid(pattern):
        return False
    if any(seg == ".." for seg in pattern.split("/")):
        return False
    i = 0
    while True:
        i = pattern.find("$", i)
        if i == -1:
            return True
        m = _PATH_VAR.match(pattern, i)
        if not m or not (m.group(1) or m.group(2)).strip():
            return False
        if m.group(1) is not None and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", m.group(1)):
            return False
        i = m.end()


def validate_file_rules(rules):
    for name in sorted(rules):
        rule = rules[name]
        if not is_file_rule(rule):
            continue
        rtype = rule.get("type")
        if rtype == "path_rename":
            for field in ("path_pattern", "new_path"):
                if not isinstance(rule.get(field), str) or not rule.get(field):
                    return "invalid rule: rule '%s': path_rename requires a '%s' string" % (name, field)
            if not path_pattern_is_valid(rule["path_pattern"]):
                return "invalid file pattern in rule '%s': %s" % (name, rule["path_pattern"])
        elif rtype == "content_rename":
            fp = rule.get("file_pattern")
            if not isinstance(fp, str) or not fp:
                return "invalid rule: rule '%s': content_rename requires a 'file_pattern' string" % name
            if not glob_is_valid(fp):
                return "invalid file pattern in rule '%s': %s" % (name, fp)
            variables = rule.get("variables")
            if not isinstance(variables, dict):
                return "invalid rule: rule '%s': content_rename requires a 'variables' object" % name
            for vname, path in variables.items():
                if not isinstance(path, str):
                    return "invalid rule: rule '%s': variable '%s' must be a string key path" % (name, vname)
            if not isinstance(rule.get("new_path"), str) or not rule.get("new_path"):
                return "invalid rule: rule '%s': content_rename requires a 'new_path' string" % name
        elif rtype == "relocate_files":
            for field in ("source_pattern", "destination"):
                if not isinstance(rule.get(field), str) or not rule.get(field):
                    return "invalid rule: rule '%s': relocate_files requires a '%s' string" % (name, field)
            if not path_pattern_is_valid(rule["source_pattern"]):
                return "invalid file pattern in rule '%s': %s" % (name, rule["source_pattern"])
    return None


def compile_path_pattern(pattern):
    """Compile a path pattern ($var, ${var}, *, **, ?) into (regex, var_groups)."""
    if pattern.startswith("./"):
        pattern = pattern[2:]
    out, groups, seen = [], [], {}
    ds = []  # regex group indices of '**' wildcards
    gcount = 0
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "$":
            m = _PATH_VAR.match(pattern, i)
            if m:
                var = m.group(1) or m.group(2)
                if var in seen:
                    out.append("(?P=%s)" % seen[var])
                else:
                    g = "v%d" % len(seen)
                    seen[var] = g
                    groups.append((var, g))
                    out.append("(?P<%s>[^/]+?)" % g)
                    gcount += 1
                i = m.end()
                continue
        if c == "*":
            if pattern.startswith("**", i):
                j = i + 2
                gcount += 1
                ds.append(gcount)
                if j < n and pattern[j] == "/" and (i == 0 or pattern[i - 1] == "/"):
                    out.append("((?:[^/]+/)*)")
                    i = j + 1
                else:
                    out.append("(.*)")
                    i = j
                continue
            out.append("([^/]*)")
            gcount += 1
            i += 1
            continue
        if c == "?":
            out.append("[^/]")
            i += 1
            continue
        out.append(re.escape(c))
        i += 1
    return re.compile("".join(out), re.DOTALL), groups, ds


def match_path_pattern(compiled, path):
    regex, groups, _ds = compiled
    m = regex.fullmatch(path)
    if not m:
        return None
    caps = {var: m.group(g) for var, g in groups}
    named_idx = set(regex.groupindex.values())
    stars = [m.group(idx) or "" for idx in range(1, regex.groups + 1) if idx not in named_idx]
    return caps, stars


def fill_path_template(template, caps, stars=None):
    def repl(m):
        var = m.group(1) or m.group(2)
        if var in caps:
            return value_to_str(caps[var])
        return m.group(0)
    out = _PATH_VAR.sub(repl, template)
    if stars:
        it = iter(stars)
        parts = []
        i = 0
        while i < len(out):
            if out[i] == "*":
                j = i
                while j < len(out) and out[j] == "*":
                    j += 1
                parts.append(next(it, out[i:j]))
                i = j
            else:
                parts.append(out[i])
                i += 1
        out = "".join(parts)
    return out


def norm_rel(path):
    p = path.replace("\\", "/")
    while p.startswith("/"):
        p = p[1:]
    p = os.path.normpath(p).replace(os.sep, "/")
    return "" if p == "." else p


def plan_rule_moves(name, rule, entries):
    """Return list of (entry, new_rel) for a single file rule."""
    rtype = rule.get("type")
    moves = []
    ordered = sorted(entries, key=lambda e: e["cur"])
    if rtype == "path_rename":
        compiled = compile_path_pattern(rule["path_pattern"])
        for e in ordered:
            res = match_path_pattern(compiled, e["cur"])
            if res is None:
                continue
            caps, stars = res
            moves.append((e, norm_rel(fill_path_template(rule["new_path"], caps, stars))))
    elif rtype == "relocate_files":
        compiled = compile_path_pattern(rule["source_pattern"])
        dest_t = rule["destination"]
        for e in ordered:
            res = match_path_pattern(compiled, e["cur"])
            if res is None:
                continue
            caps, stars = res
            dest = fill_path_template(dest_t, caps, None)
            base = e["cur"].rsplit("/", 1)[-1]
            if compiled[2]:
                # Recursive pattern: keep the structure matched by '**'.
                m = compiled[0].fullmatch(e["cur"])
                base = e["cur"][m.start(compiled[2][0]):]
            last = dest.rstrip("/").rsplit("/", 1)[-1]
            if dest.endswith("/") or dest in ("", ".") or os.path.splitext(last)[1].lower() not in CONFIG_EXTS:
                new = posix_join(dest, base)
            else:
                new = dest
            moves.append((e, norm_rel(new)))
    elif rtype == "content_rename":
        pattern = rule["file_pattern"]
        variables = rule.get("variables") or {}
        for e in ordered:
            if not glob_match(pattern, e["cur"]):
                continue
            handler = e["handler"]
            if handler is None:
                continue
            values = {}
            ok = True
            for vname, path in variables.items():
                v = get_value(handler.data, path)
                if v is _MISSING:
                    ok = False
                    break
                values[vname] = v
            if not ok:
                continue
            new_name = fill_path_template(rule["new_path"], values)
            cur_dir = e["cur"].rsplit("/", 1)[0] if "/" in e["cur"] else ""
            moves.append((e, norm_rel(posix_join(cur_dir, new_name))))
    return [(e, new) for e, new in moves if new != e["cur"]]


def posix_join(a, b):
    if not a:
        return b
    return a.rstrip("/") + "/" + b


def plan_relocations(file_rules, entries, target):
    """Simulate all file rules; returns list of (from, to) events. Raises on collision."""
    events = []
    tracked_orig = set(e["orig"] for e in entries)
    for name, rule in file_rules:
        moves = plan_rule_moves(name, rule, entries)
        if not moves:
            continue
        moving = set(id(e) for e, _ in moves)
        staying = set(e["cur"] for e in entries if id(e) not in moving)
        assigned = set()
        for e, new in moves:
            if new in staying or new in assigned:
                raise RelocationError("destination already exists: %s" % new)
            if new not in tracked_orig and os.path.lexists(os.path.join(target, new)):
                raise RelocationError("destination already exists: %s" % new)
            assigned.add(new)
        for e, new in moves:
            events.append((e["cur"], new))
            e["cur"] = new
    return events


def execute_moves(entries, target):
    movers = [e for e in entries if e["cur"] != e["orig"]]
    temps = []
    for i, e in enumerate(movers):
        src = os.path.join(target, e["orig"])
        tmp = os.path.join(os.path.dirname(src), ".migrate-tmp-%d-%s" % (i, os.path.basename(src)))
        os.rename(src, tmp)
        temps.append((e, tmp))
    for e, tmp in temps:
        dst = os.path.join(target, e["cur"])
        d = os.path.dirname(dst)
        if d:
            os.makedirs(d, exist_ok=True)
        os.rename(tmp, dst)
    # Remove directories left empty by the moves.
    root = os.path.realpath(target)
    for e in movers:
        d = os.path.dirname(os.path.join(target, e["orig"]))
        while True:
            real = os.path.realpath(d)
            if real == root or not real.startswith(root + os.sep):
                break
            try:
                if os.listdir(d):
                    break
                os.rmdir(d)
            except OSError:
                break
            d = os.path.dirname(d)


def set_directive(data, parts, value):
    cur = data
    for p in parts[:-1]:
        cur = cur[p]
    cur[parts[-1]] = value


def update_inheritance_refs(entries, target, inherit_cfg):
    """After relocation, rewrite inheritance references. Returns list of updated rel paths."""
    moved = {e["orig"]: e["cur"] for e in entries if e["orig"] != e["cur"]}
    if not moved:
        return []
    updated = []
    for e in sorted(entries, key=lambda x: x["cur"]):
        fmt = file_format(e["cur"])
        parts = inherit_cfg.get(fmt)
        if parts is None:
            continue
        full = os.path.join(target, e["cur"])
        try:
            with open(full, encoding="utf-8") as f:
                text = f.read()
            handler = HANDLERS[fmt](text)
        except (ParseError, UnicodeDecodeError, OSError):
            continue
        ref = directive_value(handler.data, parts)
        if ref is _MISSING or not isinstance(ref, str) or ref == "":
            continue
        ref = str(ref)
        if os.path.isabs(ref):
            continue
        old_dir = e["orig"].rsplit("/", 1)[0] if "/" in e["orig"] else ""
        old_target = os.path.normpath(posix_join(old_dir, ref)).replace(os.sep, "/")
        if old_target == ".." or old_target.startswith("../"):
            continue  # outside the target directory
        new_target = moved.get(old_target, old_target)
        if new_target == old_target and e["orig"] == e["cur"]:
            continue
        new_dir = e["cur"].rsplit("/", 1)[0] if "/" in e["cur"] else ""
        new_ref = os.path.relpath(new_target, new_dir or ".").replace(os.sep, "/")
        if new_ref == ref:
            continue
        set_directive(handler.data, parts, new_ref)
        if hasattr(handler, "normalize"):
            handler.normalize()
        with open(full, "w", encoding="utf-8") as f:
            f.write(handler.dump())
        updated.append(e["cur"])
    return updated


# --------------------------------------------------------------------------
# Checkpoint 5: validation rules
# --------------------------------------------------------------------------

VALIDATION_TYPES = ("require_keys", "validate_type", "validate_value", "unique_array_values")
TYPE_NAMES = ("string", "number", "boolean", "array", "object", "null")
_WILDCARD_TOKS = ("any", "var", "all", "filter")


def is_validation_rule(rule):
    return isinstance(rule, dict) and rule.get("scope") == "validation"


def _is_int_like(v):
    return isinstance(v, int) and not isinstance(v, bool)


def validate_validation_rules(rules):
    for name in sorted(rules):
        rule = rules[name]
        if not isinstance(rule, dict):
            continue
        rtype = rule.get("type")
        if rtype in VALIDATION_TYPES and rule.get("scope") != "validation":
            return "rule '%s': %s requires scope 'validation'" % (name, rtype)
        if not is_validation_rule(rule):
            continue
        if rtype not in VALIDATION_TYPES:
            return "rule '%s': unknown validation rule type: %s" % (name, rtype)
        if rtype == "require_keys":
            keys = rule.get("keys")
            if isinstance(keys, str):
                keys = [keys]
            if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k for k in keys):
                return "rule '%s': require_keys requires a 'keys' list of strings" % name
        elif rtype == "validate_type":
            if not isinstance(rule.get("key"), str) or not rule.get("key"):
                return "rule '%s': validate_type requires a 'key' string" % name
            et = rule.get("expected_type")
            if et not in TYPE_NAMES:
                return "rule '%s': unsupported expected_type: %s" % (name, et)
        elif rtype == "validate_value":
            if not isinstance(rule.get("key"), str) or not rule.get("key"):
                return "rule '%s': validate_value requires a 'key' string" % name
            c = rule.get("constraint")
            if not isinstance(c, dict):
                return "rule '%s': validate_value requires a 'constraint' object" % name
            if "enum" in c and not isinstance(c["enum"], list):
                return "rule '%s': 'enum' must be a list" % name
            for f in ("min", "max", "length_min", "length_max"):
                if f in c and (not isinstance(c[f], (int, float)) or isinstance(c[f], bool)):
                    return "rule '%s': '%s' must be a number" % (name, f)
            if "pattern" in c:
                if not isinstance(c["pattern"], str):
                    return "rule '%s': 'pattern' must be a regex string" % name
                try:
                    re.compile(c["pattern"])
                except re.error as e:
                    return "rule '%s': invalid regex in 'pattern': %s" % (name, e)
        elif rtype == "unique_array_values":
            for f in ("array_path", "field"):
                if not isinstance(rule.get(f), str) or not rule.get(f):
                    return "rule '%s': unique_array_values requires a '%s' string" % (name, f)
    return None


def _fmt_path(parts):
    out = ""
    for p in parts:
        if isinstance(p, int):
            out += "[%d]" % p
        else:
            out += ("." if out else "") + str(p)
    return out


def walk_concrete(data, key):
    """Yield (concrete_path, value) for matches and (concrete_path, _MISSING) for
    paths that stop at a missing literal key."""
    toks = parse_path(key)
    found, missing = [], []

    def walk(node, idx, parts):
        tok = toks[idx]
        last = idx == len(toks) - 1
        children = list(_children(node, tok, {}))
        if not children and tok[0] in ("lit", "idx"):
            name = tok[1]
            missing.append(_fmt_path(parts + [name]) if tok[0] == "lit" else
                           _fmt_path(parts) + "[%d]" % name)
            return
        for acc, _caps in children:
            if last:
                found.append((_fmt_path(parts + [acc]), node[acc]))
            else:
                walk(node[acc], idx + 1, parts + [acc])

    if toks:
        walk(data, 0, [])
    return found, missing, any(t[0] in _WILDCARD_TOKS for t in toks)


def type_name(v):
    v = native(v)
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
    if isinstance(v, Mapping):
        return "object"
    return "string"


def show_value(v):
    v = native(v)
    if isinstance(v, str):
        return "'%s'" % v
    return value_to_str(v)


def _num(v):
    return ("%d" % v) if _is_int_like(v) else value_to_str(v)


def check_require_keys(data, rule):
    keys = rule.get("keys")
    if isinstance(keys, str):
        keys = [keys]
    errs = []
    for key in keys:
        found, missing, wild = walk_concrete(data, key)
        if not found and not missing:
            errs.append("missing required key: %s" % key)
        elif not wild:
            if not found:
                errs.append("missing required key: %s" % key)
        else:
            for m in missing:
                errs.append("missing required key: %s" % m)
    return errs


def check_type(data, rule):
    errs = []
    expected = rule["expected_type"]
    found, _missing, _wild = walk_concrete(data, rule["key"])
    for path, value in found:
        got = type_name(value)
        if got != expected:
            errs.append("expected type %s at key '%s', got %s" % (expected, path, got))
    return errs


def check_value(data, rule):
    errs = []
    c = rule["constraint"]
    found, _missing, _wild = walk_concrete(data, rule["key"])
    for path, raw in found:
        value = native(raw)
        if "enum" in c:
            if not any(values_equal(value, e) for e in c["enum"]):
                allowed = ", ".join(value_to_str(e) for e in c["enum"])
                errs.append("value %s at key '%s' not in allowed values: [%s]"
                            % (show_value(value), path, allowed))
        is_num = isinstance(value, (int, float)) and not isinstance(value, bool)
        if "min" in c and is_num and value < c["min"]:
            errs.append("value %s at key '%s' is less than min: %s" % (_num(value), path, _num(c["min"])))
        if "max" in c and is_num and value > c["max"]:
            errs.append("value %s at key '%s' exceeds max: %s" % (_num(value), path, _num(c["max"])))
        if "pattern" in c and re.search(c["pattern"], value_to_str(value)) is None:
            errs.append("value %s at key '%s' does not match pattern: %s"
                        % (show_value(value), path, c["pattern"]))
        if isinstance(value, (str, list)):
            n = len(value)
            if "length_min" in c and n < c["length_min"]:
                errs.append("value at key '%s' length %d is less than min length: %s"
                            % (path, n, _num(c["length_min"])))
            if "length_max" in c and n > c["length_max"]:
                errs.append("value at key '%s' length %d is greater than max length: %s"
                            % (path, n, _num(c["length_max"])))
    return errs


def check_unique(data, rule):
    errs = []
    found, _missing, wild = walk_concrete(data, rule["array_path"])
    for path, arr in found:
        if not is_seq(arr) or not arr:
            continue
        seen, dups = set(), []
        for elem in arr:
            v = get_value(elem, rule["field"]) if is_map(elem) else _MISSING
            if v is _MISSING:
                continue
            fp = json.dumps(to_plain(native(v)))
            if fp in seen:
                if not any(fp == d[0] for d in dups):
                    dups.append((fp, v))
            else:
                seen.add(fp)
        if dups:
            shown = ", ".join(value_to_str(native(v)) for _, v in dups)
            errs.append("duplicate values for field '%s' in array at '%s': %s"
                        % (rule["field"], path if wild else rule["array_path"], shown))
    return errs


VALIDATION_HANDLERS = {
    "require_keys": check_require_keys,
    "validate_type": check_type,
    "validate_value": check_value,
    "unique_array_values": check_unique,
}


def run_validation(validation_rules, loaded):
    events = []
    for rel, _full, _fmt, handler in loaded:
        for name, rule in validation_rules:
            fn = VALIDATION_HANDLERS.get(rule.get("type"))
            if fn is None:
                continue
            pattern = rule.get("glob", rule.get("file_pattern"))
            if isinstance(pattern, str) and pattern and not glob_match(pattern, rel):
                continue
            for msg in fn(handler.data, rule):
                events.append({"event": "validation_failed", "file": rel, "rule": name, "error": msg})
    return events


def emit(obj):
    print(json.dumps(obj))
    sys.stdout.flush()


def main(argv):
    parsed = parse_args(argv)
    if parsed is None:
        sys.stderr.write("Usage: python migrate.py RULES_FILE TARGET_DIR [--inheritance FILE]\n")
        return 1
    rules_path, target, inheritance_path = parsed
    if not os.path.isfile(rules_path):
        error("rules file not found: %s" % rules_path)
    try:
        with open(rules_path, encoding="utf-8") as f:
            rules = json.load(f)
    except (ValueError, OSError):
        error("invalid rules file: %s" % rules_path)
    if not isinstance(rules, dict):
        error("invalid rules file: %s" % rules_path)
    content_rules = {k: v for k, v in rules.items() if not is_file_rule(v) and not is_validation_rule(v)}
    validation_rules = sorted(((k, v) for k, v in rules.items()
                               if is_validation_rule(v) and v.get("type") in VALIDATION_TYPES),
                              key=lambda kv: kv[0])
    file_rules = sorted(((k, v) for k, v in rules.items()
                         if is_file_rule(v) and v.get("type") in FILE_RULE_TYPES),
                        key=lambda kv: kv[0])
    problem = validate_rules(content_rules)
    if problem:
        error("invalid rule: %s" % problem)
    problem = validate_file_rules(rules)
    if problem:
        error(problem)
    problem = validate_validation_rules(rules)
    if problem:
        error("invalid rule: %s" % problem)
    relocation_mode = bool(file_rules)
    inherit_cfg = None
    if inheritance_path is not None:
        inherit_cfg = load_inheritance_config(inheritance_path)
        if inherit_cfg is None:
            error("invalid inheritance config: %s" % inheritance_path)
    if not os.path.isdir(target):
        error("target directory not found: %s" % target)

    files = collect_files(target, include_all=relocation_mode)
    # The rules file and inheritance config are tool inputs, not migration targets.
    excluded = {os.path.realpath(rules_path)}
    if inheritance_path is not None:
        excluded.add(os.path.realpath(inheritance_path))
    files = [f for f in files if os.path.realpath(f[1]) not in excluded]
    other_files = [rel for rel, _full, fmt in files if fmt is None]
    files = [f for f in files if f[2] is not None]
    loaded = []
    for rel, full, fmt in files:
        display = os.path.join(target, rel)
        try:
            with open(full, encoding="utf-8") as f:
                text = f.read()
            handler = HANDLERS[fmt](text)
        except (ParseError, UnicodeDecodeError, OSError):
            error("failed to parse %s" % display)
        loaded.append((rel, full, fmt, handler))
    all_loaded = list(loaded)

    inherited = {}
    parents = set()
    if inherit_cfg:
        for rel, full, fmt, handler in loaded:
            try:
                inherited[rel] = resolve_inheritance(handler, full, fmt, rel, inherit_cfg, [], parents,
                                                     keep_directive=relocation_mode)
            except InheritanceError as e:
                error(str(e))
        # Files that serve as parent configs for other files are consumed by
        # inheritance resolution; they are not migrated as standalone targets.
        loaded = [item for item in loaded if os.path.realpath(item[1]) not in parents]

    if validation_rules:
        failures = run_validation(validation_rules, loaded)
        if failures:
            for ev in failures:
                emit(ev)
            return 1

    ordered = sorted(content_rules.items(), key=lambda kv: kv[0])
    writes = []
    for rel, full, fmt, handler in loaded:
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
        if applied or (inherited.get(rel) and not relocation_mode):
            writes.append((rel, full, handler, applied))

    # Plan relocations before touching anything on disk (atomic validation).
    entries = [{"orig": rel, "cur": rel, "handler": handler} for rel, _f, _fmt, handler in all_loaded]
    entries += [{"orig": rel, "cur": rel, "handler": None} for rel in other_files]
    relocations = []
    if file_rules:
        try:
            relocations = plan_relocations(file_rules, entries, target)
        except RelocationError as e:
            error(str(e))

    for rel, full, handler, applied in writes:
        new_text = handler.dump()
        with open(full, "w", encoding="utf-8") as f:
            f.write(new_text)
        emit({"event": "file_updated", "file": rel, "rules_applied": applied})

    if relocations:
        execute_moves(entries, target)
        for src, dst in relocations:
            emit({"event": "file_relocated", "from": src, "to": dst})
        if inherit_cfg:
            for rel in update_inheritance_refs(entries, target, inherit_cfg):
                emit({"event": "file_updated", "file": rel, "rules_applied": [],
                      "reason": "inheritance_reference_update"})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
