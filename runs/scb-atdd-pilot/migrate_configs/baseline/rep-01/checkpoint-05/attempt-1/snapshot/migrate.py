#!/usr/bin/env python3
"""Config migration tool: apply transformation rules to a tree of config files."""

import configparser
import io
import json
import os
import re
import sys
from collections.abc import Mapping, MutableMapping

EXTENSIONS = {
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".ini": "ini",
}


class ParseError(Exception):
    pass


class SkipRule(Exception):
    pass


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def to_plain(obj):
    """Convert format-specific containers/scalars into plain Python values."""
    if hasattr(obj, "unwrap") and callable(obj.unwrap):
        try:
            return to_plain(obj.unwrap())
        except Exception:
            pass
    if isinstance(obj, Mapping):
        return {str(k): to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_plain(v) for v in obj]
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


def same(a, b):
    try:
        return json.dumps(to_plain(a), sort_keys=True) == json.dumps(
            to_plain(b), sort_keys=True
        )
    except (TypeError, ValueError):
        return False


def split_path(key):
    return [p for p in str(key).split(".")]


def glob_to_regex(pattern, strict=False, braces=True):
    i, n = 0, len(pattern)
    out = []
    depth = 0
    while i < n:
        c = pattern[i]
        if c == "{" and braces:
            depth += 1
            out.append("(?:")
        elif c == "}" and depth > 0:
            depth -= 1
            out.append(")")
        elif c == "," and depth > 0:
            out.append("|")
        elif c == "}" and strict and braces:
            raise ValueError("unbalanced brace")
        elif c == "*":
            if pattern[i:i + 2] == "**":
                # '**/' matches zero or more directories
                if pattern[i:i + 3] == "**/":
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
                if strict:
                    raise ValueError("unbalanced bracket")
                out.append(re.escape(c))
            else:
                stuff = pattern[i + 1:j]
                if stuff and stuff[0] in "!^":
                    stuff = "^" + stuff[1:]
                stuff = stuff.replace("\\", "\\\\")
                out.append("[" + stuff + "]")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    if depth:
        if strict:
            raise ValueError("unbalanced brace")
        return glob_to_regex(pattern, strict, braces=False)
    try:
        return re.compile("^" + "".join(out) + "$")
    except re.error:
        if strict:
            raise ValueError("invalid pattern")
        return re.compile("^" + re.escape(pattern) + "$")


def glob_match(pattern, path):
    pattern = pattern.replace("\\", "/")
    while pattern.startswith("./"):
        pattern = pattern[2:]
    return bool(glob_to_regex(pattern).match(path))


# ---------------------------------------------------------------------------
# Format handlers
# ---------------------------------------------------------------------------

class Handler:
    def __init__(self, text):
        self.text = text
        self.data = self.load(text)

    def convert(self, value):
        return value

    def can_set(self, value):
        return True


class JsonHandler(Handler):
    def load(self, text):
        try:
            return json.loads(text)
        except ValueError as e:
            raise ParseError(str(e))

    def dump(self):
        text = self.text
        indent = None
        stripped = text.strip()
        if "\n" in stripped:
            for line in stripped.splitlines()[1:]:
                m = re.match(r"^([ \t]+)\S", line)
                if m:
                    ws = m.group(1)
                    indent = ws if "\t" in ws else len(ws)
                    break
            if indent is None:
                indent = 2
        if indent is None:
            # Single-line JSON: detect spacing style
            seps = (", ", ": ")
            if stripped and not re.search(r'[,:]\s', stripped):
                seps = (",", ":")
            out = json.dumps(self.data, ensure_ascii=False, separators=seps)
        else:
            out = json.dumps(self.data, ensure_ascii=False, indent=indent)
        if text.endswith("\n") or not text:
            out += "\n"
        return out


class YamlHandler(Handler):
    def load(self, text):
        from ruamel.yaml import YAML

        self.yaml = YAML(typ="rt")
        self.yaml.preserve_quotes = True
        self.yaml.width = 4096
        self._detect_indent(text)
        try:
            data = self.yaml.load(text)
        except Exception as e:
            raise ParseError(str(e))
        if data is None:
            from ruamel.yaml.comments import CommentedMap

            data = CommentedMap()
        return data

    def _detect_indent(self, text):
        mapping = None
        seq_indent = None
        seq_offset = None
        lines = text.splitlines()
        for idx, line in enumerate(lines):
            m = re.match(r"^(\s*)(\S.*)$", line)
            if not m or m.group(2).startswith("#"):
                continue
            cur = len(m.group(1))
            content = m.group(2)
            if content.endswith(":") or re.match(r"^[^#'\"]*:\s*(#.*)?$", content):
                # find next meaningful line
                for nxt in lines[idx + 1:]:
                    mm = re.match(r"^(\s*)(\S.*)$", nxt)
                    if not mm or mm.group(2).startswith("#"):
                        continue
                    ncur = len(mm.group(1))
                    if mm.group(2).startswith("- ") or mm.group(2) == "-":
                        if seq_offset is None:
                            seq_offset = ncur - cur
                            # find content indent after dash
                            dm = re.match(r"^-(\s+)", mm.group(2))
                            seq_indent = seq_offset + (len(dm.group(1)) + 1 if dm else 2)
                    elif ncur > cur and mapping is None:
                        mapping = ncur - cur
                    break
        mapping = mapping or 2
        if seq_offset is None:
            seq_offset = 0
            seq_indent = 2
        if seq_indent < seq_offset + 2:
            seq_indent = seq_offset + 2
        try:
            self.yaml.indent(mapping=mapping, sequence=seq_indent, offset=seq_offset)
        except Exception:
            pass

    def dump(self):
        buf = io.StringIO()
        self.yaml.dump(self.data, buf)
        return buf.getvalue()


class TomlHandler(Handler):
    def load(self, text):
        import tomlkit

        try:
            return tomlkit.parse(text)
        except Exception as e:
            raise ParseError(str(e))

    def can_set(self, value):
        def ok(v):
            if v is None:
                return False
            if isinstance(v, Mapping):
                return all(ok(x) for x in v.values())
            if isinstance(v, list):
                return all(ok(x) for x in v)
            return True

        return ok(value)

    def dump(self):
        import tomlkit

        out = tomlkit.dumps(self.data)
        if getattr(self, "inherited", False):
            out = re.sub(r"(?m)^([^\s\[#][^\n]*)\n(\[)", r"\1\n\n\2", out)
        return out


def ini_str(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return ""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


class IniHandler(Handler):
    """INI files: sections are top-level mappings, options are string values."""

    def load(self, text):
        parser = configparser.ConfigParser(
            interpolation=None, default_section="\x00__no_default__", strict=False
        )
        parser.optionxform = str
        try:
            parser.read_string(text)
        except configparser.Error as e:
            raise ParseError(str(e))
        self._sep = " = "
        for line in text.splitlines():
            m = re.match(r"^[^\[#;\s][^=:]*?(\s*[=:]\s*)", line)
            if m:
                self._sep = m.group(1)
                break
        data = {}
        for sec in parser.sections():
            data[sec] = {k: v for k, v in parser._sections[sec].items()}
        return data

    def convert(self, value):
        if isinstance(value, Mapping):
            return {str(k): ini_str(v) for k, v in value.items()}
        return ini_str(value)

    def dump(self):
        chunks = []
        top = {k: v for k, v in self.data.items() if not isinstance(v, Mapping)}
        if top:
            chunks.append("\n".join(
                "%s%s%s" % (k, self._sep, ini_str(v)) for k, v in top.items()))
        for sec, opts in self.data.items():
            if not isinstance(opts, Mapping):
                continue
            lines = ["[%s]" % sec]
            for k, v in opts.items():
                v = ini_str(v) if not isinstance(v, Mapping) else json.dumps(to_plain(v))
                if v is None:
                    lines.append(k)
                else:
                    lines.append("%s%s%s" % (k, self._sep, v))
            chunks.append("\n".join(lines))
        return "\n\n".join(chunks) + "\n" if chunks else ""


HANDLERS = {
    "json": JsonHandler,
    "yaml": YamlHandler,
    "toml": TomlHandler,
    "ini": IniHandler,
}


# ---------------------------------------------------------------------------
# Rule operations
# ---------------------------------------------------------------------------

def resolve_parent(data, parts):
    node = data
    for p in parts[:-1]:
        if not isinstance(node, Mapping) or p not in node:
            raise SkipRule()
        node = node[p]
    if not isinstance(node, MutableMapping):
        raise SkipRule()
    return node


def apply_replace(handler, rule):
    if has_brackets(rule.get("key", "")):
        changed = False
        for c, k in lookup_all(handler.data, rule.get("key", "")):
            if set_child(handler, c, k, rule.get("value")):
                changed = True
        return changed
    parts = split_path(rule.get("key", ""))
    value = rule.get("value")
    parent = resolve_parent(handler.data, parts)
    last = parts[-1]
    if last not in parent:
        raise SkipRule()
    if isinstance(handler, IniHandler) and parent is handler.data and not isinstance(value, Mapping):
        raise SkipRule()
    if not handler.can_set(value):
        raise SkipRule()
    new = handler.convert(value)
    if same(parent[last], new):
        return False
    parent[last] = new
    return True


def rename_in_place(mapping, old, new):
    """Rename a key preserving its position where possible."""
    value = mapping[old]
    try:
        from ruamel.yaml.comments import CommentedMap

        if isinstance(mapping, CommentedMap):
            pos = list(mapping.keys()).index(old)
            if new in mapping:
                del mapping[new]
                pos = list(mapping.keys()).index(old)
            del mapping[old]
            mapping.insert(pos, new, value)
            return
    except ImportError:
        pass
    if type(mapping) is dict:
        items = [(k, v) for k, v in mapping.items() if k != new or k == old]
        mapping.clear()
        for k, v in items:
            if k == old:
                mapping[new] = value
            else:
                mapping[k] = v
        return
    # Generic (e.g. tomlkit): remove and re-add
    del mapping[old]
    if new in mapping:
        del mapping[new]
    mapping[new] = value


def apply_rename(handler, rule):
    if has_brackets(rule.get("old_key", "")) or has_brackets(rule.get("new_key", "")):
        ot, nt = parse_path(rule.get("old_key", "")), parse_path(rule.get("new_key", ""))
        if not ot or not nt or ot[:-1] != nt[:-1] or ot[-1][0] != "key" or nt[-1][0] != "key":
            raise SkipRule()
        if ot == nt:
            return False
        changed = False
        for c, k in lookup_all(handler.data, rule.get("old_key", "")):
            if isinstance(c, MutableMapping):
                rename_in_place(c, k, nt[-1][1])
                changed = True
        return changed
    old_parts = split_path(rule.get("old_key", ""))
    new_parts = split_path(rule.get("new_key", ""))
    if old_parts == new_parts:
        return False
    old_parent = resolve_parent(handler.data, old_parts)
    if old_parts[-1] not in old_parent:
        raise SkipRule()
    if old_parts[:-1] == new_parts[:-1]:
        rename_in_place(old_parent, old_parts[-1], new_parts[-1])
        return True
    # Move across parents: create intermediate mappings as needed
    node = handler.data
    for p in new_parts[:-1]:
        if p not in node:
            node[p] = {}
            node = node[p]
        else:
            node = node[p]
            if not isinstance(node, MutableMapping):
                raise SkipRule()
    if isinstance(handler, IniHandler) and node is handler.data and not isinstance(old_parent[old_parts[-1]], Mapping):
        raise SkipRule()
    value = old_parent[old_parts[-1]]
    del old_parent[old_parts[-1]]
    node[new_parts[-1]] = value
    return True


def deep_merge(target, data, handler, top=False):
    changed = False
    for k, v in data.items():
        k = str(k)
        if isinstance(v, Mapping) and k in target and isinstance(target[k], MutableMapping):
            if deep_merge(target[k], v, handler):
                changed = True
            continue
        if not handler.can_set(v):
            continue
        if isinstance(handler, IniHandler):
            if top and not isinstance(v, Mapping):
                continue
            new = handler.convert(v)
        else:
            new = v
        if k in target and same(target[k], new):
            continue
        target[k] = new
        changed = True
    return changed


def apply_merge(handler, rule, relpath):
    pattern = rule.get("glob")
    if pattern is not None and not glob_match(pattern, relpath):
        raise SkipRule()
    data = rule.get("data")
    if not isinstance(data, Mapping) or not isinstance(handler.data, MutableMapping):
        raise SkipRule()
    return deep_merge(handler.data, data, handler, top=True)


# ---------------------------------------------------------------------------
# Checkpoint 2 rule operations
# ---------------------------------------------------------------------------

VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
PATTERN_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


def is_seq(node):
    return isinstance(node, list)


def children(node):
    if isinstance(node, Mapping):
        return [(str(k), k) for k in list(node.keys())]
    if is_seq(node):
        return [(str(i), i) for i in range(len(node))]
    return []


def compile_component(comp):
    """Return (kind, payload): ('any', None), ('lit', text) or ('re', (regex, names))."""
    if comp == "*":
        return ("any", None)
    if "$" not in comp and "*" not in comp:
        return ("lit", comp)
    out = []
    names = []
    pos = 0
    for m in PATTERN_VAR_RE.finditer(comp):
        out.append(_lit_re(comp[pos:m.start()]))
        name = m.group(1) or m.group(2)
        names.append(name)
        out.append("(.+?)" if m.end() < len(comp) else "(.+)")
        pos = m.end()
    out.append(_lit_re(comp[pos:]))
    return ("re", (re.compile("^" + "".join(out) + "$", re.S), names))


def _lit_re(text):
    return ".*".join(re.escape(p) for p in text.split("*"))


def _parse_scalar(raw):
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
        return raw[1:-1], raw[1:-1], True
    low = raw.lower()
    if low == "true":
        return True, raw, False
    if low == "false":
        return False, raw, False
    if low in ("null", "none", "~"):
        return None, raw, False
    try:
        if re.match(r"^[+-]?\d+$", raw):
            return int(raw), raw, False
        if re.match(r"^[+-]?(\d+\.\d*|\.\d+|\d+)([eE][+-]?\d+)?$", raw):
            return float(raw), raw, False
    except ValueError:
        pass
    return raw, raw, True


def parse_path(path):
    """Tokenize a path into [('key', text) | ('all',) | ('idx', n) | ('filter', conds)]."""
    tokens = []
    s = str(path)
    i, n = 0, len(s)
    buf = []
    after_bracket = False
    while i < n:
        c = s[i]
        if c == ".":
            if not (after_bracket and not buf):
                tokens.append(("key", "".join(buf)))
                buf = []
            after_bracket = False
            i += 1
            continue
        if c == "[":
            j = s.find("]", i + 1)
            tok = _parse_bracket(s[i + 1:j]) if j >= 0 else None
            if tok is not None:
                if buf:
                    tokens.append(("key", "".join(buf)))
                    buf = []
                tokens.append(tok)
                after_bracket = True
                i = j + 1
                continue
        buf.append(c)
        after_bracket = False
        i += 1
    if buf or not after_bracket:
        tokens.append(("key", "".join(buf)))
    return tokens


def _parse_bracket(content):
    stripped = content.strip()
    if stripped == "*":
        return ("all",)
    if re.match(r"^-?\d+$", stripped):
        return ("idx", int(stripped))
    if stripped.startswith("?"):
        conds = []
        for part in stripped[1:].split("&"):
            if "=" not in part:
                return None
            k, v = part.split("=", 1)
            neg = k.endswith("!")
            if neg:
                k = k[:-1]
            val, rawv, is_str = _parse_scalar(v)
            conds.append((k.strip(), val, rawv, is_str, neg))
        return ("filter", conds) if conds else None
    if len(stripped) >= 2 and stripped[0] == stripped[-1] and stripped[0] in "'\"":
        return ("qkey", stripped[1:-1])
    return None


def has_brackets(path):
    return any(t[0] != "key" for t in parse_path(path))


def _filter_match(elem, conds):
    if not isinstance(elem, Mapping):
        return False
    for key, val, raw, is_str, neg in conds:
        if key not in elem:
            ok = False
        else:
            cur = to_plain(elem[key])
            ok = strict_equal(cur, val) or (isinstance(cur, str) and cur == raw) \
                or (not is_str and not isinstance(cur, (str, bool)) and cur is not None
                    and stringify(cur) == raw)
        if neg:
            ok = not ok
        if not ok:
            return False
    return True


def match_pattern(data, pattern, literal=False):
    """Return [(container, key, captures)] for every path matching the pattern."""
    toks = parse_path(pattern)
    comps = []
    for t in toks:
        if t[0] == "key":
            comps.append(("lit", t[1]) if literal else compile_component(t[1]))
        elif t[0] == "qkey":
            comps.append(("lit", t[1]))
        else:
            comps.append(t)
    results = []

    def walk(node, idx, caps):
        last = idx == len(comps) - 1
        kind = comps[idx][0]
        matched = []
        if kind in ("all", "idx", "filter"):
            if not is_seq(node):
                return
            if kind == "all":
                matched = [(i, caps) for i in range(len(node))]
            elif kind == "idx":
                k = comps[idx][1]
                if k < 0:
                    k += len(node)
                if 0 <= k < len(node):
                    matched = [(k, caps)]
            else:
                matched = [(i, caps) for i in range(len(node))
                           if _filter_match(node[i], comps[idx][1])]
        else:
            payload = comps[idx][1]
            for label, key in children(node):
                new_caps = caps
                if kind == "lit":
                    if label != payload:
                        continue
                elif kind == "re":
                    regex, names = payload
                    m = regex.match(label)
                    if not m:
                        continue
                    new_caps = dict(caps)
                    ok = True
                    for name, val in zip(names, m.groups()):
                        if name in new_caps and new_caps[name] != val:
                            ok = False
                            break
                        new_caps[name] = val
                    if not ok:
                        continue
                matched.append((key, new_caps))
        for key, new_caps in matched:
            if last:
                results.append((node, key, new_caps))
            else:
                walk(node[key], idx + 1, new_caps)

    if comps:
        walk(data, 0, {})
    return results


def substitute(value, variables):
    if isinstance(value, str):
        return VAR_RE.sub(
            lambda m: variables[m.group(1)] if m.group(1) in variables else m.group(0),
            value)
    if isinstance(value, Mapping):
        return {k: substitute(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute(v, variables) for v in value]
    return value


def set_child(handler, container, key, value):
    if isinstance(handler, IniHandler) and container is handler.data and not isinstance(value, Mapping):
        return False
    if not handler.can_set(value):
        return False
    new = handler.convert(value)
    if same(container[key], new):
        return False
    container[key] = new
    return True


def apply_pattern_replace(handler, rule):
    pattern = rule.get("key_pattern")
    changed = False
    for container, key, caps in match_pattern(handler.data, pattern):
        value = substitute(rule.get("value"), caps)
        if set_child(handler, container, key, value):
            changed = True
    return changed


def lookup_all(data, path):
    """Return [(container, key)] for a path (literal keys, array selectors)."""
    return [(c, k) for c, k, _ in match_pattern(data, path, literal=True)]


def lookup(data, path):
    """Return (container, key) of the first match, or raise SkipRule."""
    found = lookup_all(data, path)
    if not found:
        raise SkipRule()
    return found[0]


def stringify(value):
    v = to_plain(value)
    if isinstance(v, str):
        return v
    return str(v)


def apply_template(handler, rule):
    key = rule.get("key")
    if not isinstance(key, str):
        raise SkipRule()
    targets = [(c, k) for c, k in lookup_all(handler.data, key) if isinstance(c[k], str)]
    if not targets:
        raise SkipRule()
    values = {}
    for name, path in rule.get("variables", {}).items():
        c, kk = lookup(handler.data, path)
        values[name] = stringify(c[kk])
    result = substitute(rule["template"], values)
    changed = False
    for c, k in targets:
        if set_child(handler, c, k, result):
            changed = True
    return changed


def strict_equal(a, b):
    a, b = to_plain(a), to_plain(b)
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(strict_equal(a[x], b[x]) for x in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(strict_equal(x, y) for x, y in zip(a, b))
    return a == b


def _condition_ok(current, cond):
    if "current_value_equals" in cond and not strict_equal(current, cond["current_value_equals"]):
        return False
    if "current_value_not_equals" in cond and strict_equal(current, cond["current_value_not_equals"]):
        return False
    if "current_value_matches" in cond and not re.search(cond["current_value_matches"], stringify(current)):
        return False
    return True


def apply_conditional(handler, rule):
    key = rule.get("key")
    if not isinstance(key, str):
        raise SkipRule()
    cond = rule["condition"]
    changed = False
    for container, k in lookup_all(handler.data, key):
        if not _condition_ok(container[k], cond):
            continue
        if set_child(handler, container, k, rule.get("value")):
            changed = True
    return changed


CONDITION_TYPES = ("current_value_equals", "current_value_not_equals", "current_value_matches")


def validate_rule(name, rule):
    """Return an error message, or None if the rule is valid."""
    if not isinstance(rule, Mapping):
        return None
    rtype = rule.get("type")
    if rtype == "pattern_replace":
        if "key_pattern" not in rule:
            return "missing required field 'key_pattern'"
        if not isinstance(rule["key_pattern"], str) or not rule["key_pattern"]:
            return "'key_pattern' must be a non-empty string"
    elif rtype == "template_string":
        if "template" not in rule:
            return "missing required field 'template'"
        if not isinstance(rule["template"], str):
            return "'template' must be a string"
        if "variables" not in rule:
            return "missing required field 'variables'"
        variables = rule["variables"]
        if not isinstance(variables, Mapping):
            return "'variables' must be an object mapping names to key paths"
        for vname, path in variables.items():
            if not isinstance(path, str):
                return "variable '%s' must be a string key path" % vname
    elif rtype == "conditional_replace":
        if "condition" not in rule:
            return "missing required field 'condition'"
        cond = rule["condition"]
        if not isinstance(cond, Mapping):
            return "'condition' must be an object"
        if not any(c in cond for c in CONDITION_TYPES):
            return "'condition' must contain at least one of: %s" % ", ".join(CONDITION_TYPES)
        if "current_value_matches" in cond:
            pat = cond["current_value_matches"]
            if not isinstance(pat, str):
                return "'current_value_matches' must be a regex string"
            try:
                re.compile(pat)
            except re.error as e:
                return "invalid regex in 'current_value_matches': %s" % e
    return None


def apply_rule(handler, rule, relpath):
    rtype = rule.get("type") if isinstance(rule, Mapping) else None
    try:
        if rtype == "replace_value":
            return apply_replace(handler, rule)
        if rtype == "rename_key":
            return apply_rename(handler, rule)
        if rtype == "merge_data":
            return apply_merge(handler, rule, relpath)
        if rtype == "pattern_replace":
            return apply_pattern_replace(handler, rule)
        if rtype == "template_string":
            return apply_template(handler, rule)
        if rtype == "conditional_replace":
            return apply_conditional(handler, rule)
    except SkipRule:
        return False
    return False


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def fail(msg):
    sys.stderr.write("Error: %s\n" % msg)
    sys.exit(1)


def collect_files(root):
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in filenames:
            ext = os.path.splitext(name)[1].lower()
            if ext not in EXTENSIONS:
                continue
            full = os.path.join(dirpath, name)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            found.append((rel, full, EXTENSIONS[ext]))
    found.sort(key=lambda t: t[0])
    return found


# ---------------------------------------------------------------------------
# Inheritance
# ---------------------------------------------------------------------------

INHERIT_FORMATS = {"yaml": "yaml", "yml": "yaml", "json": "json", "toml": "toml", "ini": "ini"}


def load_inheritance(path):
    def bad():
        fail("invalid inheritance config: %s" % path)

    try:
        with open(path, "r", encoding="utf-8") as f:
            cfg = json.load(f)
    except (ValueError, OSError, UnicodeDecodeError):
        bad()
    if not isinstance(cfg, dict):
        bad()
    patterns = {}
    for ext, spec in cfg.items():
        fmt = INHERIT_FORMATS.get(str(ext).lower().lstrip("."))
        if fmt is None or not isinstance(spec, dict):
            bad()
        pat = spec.get("pattern")
        if not isinstance(pat, str) or not pat or any(p == "" for p in pat.split(".")):
            bad()
        patterns[fmt] = pat
    return patterns


class InheritanceResolver:
    def __init__(self, patterns, root):
        self.patterns = patterns
        self.root = os.path.realpath(root)
        self.keep_directive = False

    def display(self, real, written):
        try:
            rel = os.path.relpath(real, self.root)
        except ValueError:
            rel = None
        if rel is not None and not rel.startswith(".."):
            return rel.replace(os.sep, "/")
        return written

    def directive(self, data, pattern):
        node = data
        for p in pattern.split("."):
            if not isinstance(node, Mapping) or p not in node:
                return None
            node = node[p]
        return node if isinstance(node, str) else None

    def remove_directive(self, data, pattern):
        parts = pattern.split(".")
        chain = [data]
        node = data
        for p in parts[:-1]:
            node = node[p]
            chain.append(node)
        del chain[-1][parts[-1]]
        for i in range(len(parts) - 1, 0, -1):
            if isinstance(chain[i], Mapping) and len(chain[i]) == 0:
                del chain[i - 1][parts[i - 1]]
            else:
                break

    def resolve(self, handler, fmt, full, stack):
        """Resolve inheritance into handler.data in place. Returns True if changed."""
        pattern = self.patterns.get(fmt)
        if pattern is None or not isinstance(handler.data, MutableMapping):
            return False
        ref = self.directive(handler.data, pattern)
        if ref is None:
            return False
        base_dir = os.path.dirname(full)
        parent_full = os.path.realpath(os.path.join(base_dir, ref))
        names = [n for _, n in stack]
        reals = [r for r, _ in stack]
        if parent_full in reals:
            chain = names + [self.display(parent_full, ref)]
            fail("circular dependency detected: %s" % " -> ".join(chain))
        if not os.path.isfile(parent_full):
            return False
        ext = os.path.splitext(parent_full)[1].lower()
        pfmt = EXTENSIONS.get(ext, fmt)
        try:
            with open(parent_full, "r", encoding="utf-8") as f:
                ptext = f.read()
            phandler = HANDLERS[pfmt](ptext)
        except (ParseError, UnicodeDecodeError, OSError):
            fail("failed to parse parent config: %s" % ref)
        stack.append((parent_full, self.display(parent_full, ref)))
        self.resolve(phandler, pfmt, parent_full, stack)
        stack.pop()
        parent_data = to_plain(phandler.data)
        if not isinstance(parent_data, dict):
            parent_data = {}
        if not self.keep_directive:
            self.remove_directive(handler.data, pattern)
        merge_parent(handler.data, parent_data, handler, top=True)
        handler.inherited = True
        return True


def merge_parent(target, parent, handler, top=False):
    """Merge parent values into target; target (child) values take precedence."""
    for k, v in parent.items():
        if k in target:
            if isinstance(v, Mapping) and isinstance(target[k], MutableMapping):
                merge_parent(target[k], v, handler)
            continue
        if not handler.can_set(v):
            continue
        if isinstance(handler, IniHandler):
            if top and not isinstance(v, Mapping):
                continue
            v = handler.convert(v)
        target[k] = v


# ---------------------------------------------------------------------------
# File relocation (checkpoint 4)
# ---------------------------------------------------------------------------

FILE_RULE_TYPES = ("path_rename", "content_rename", "relocate_files")
PATH_TOKEN_RE = re.compile(
    r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)|(\*\*/?)|(\*)")


def is_file_rule(rule):
    return isinstance(rule, Mapping) and rule.get("scope") == "file"


def norm_rel(path):
    path = str(path).replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    out = os.path.normpath(path).replace(os.sep, "/") if path else ""
    return "" if out == "." else out


class PathPattern:
    """Path pattern with $var / ${var} captures and * / ** wildcards."""

    def __init__(self, pattern):
        pattern = norm_rel(pattern)
        out = []
        self.groups = []
        pos = 0
        for m in PATH_TOKEN_RE.finditer(pattern):
            out.append(_glob_lit(pattern[pos:m.start()]))
            name = m.group(1) or m.group(2)
            if name:
                self.groups.append(("var", name))
                out.append("([^/]+)")
            elif m.group(3):
                self.groups.append(("star", None))
                out.append("(?:(.*)/)?" if m.group(3).endswith("/") else "(.*)")
            else:
                self.groups.append(("star", None))
                out.append("([^/]*)")
            pos = m.end()
        out.append(_glob_lit(pattern[pos:]))
        self.regex = re.compile("^" + "".join(out) + "$", re.S)

    def match(self, path):
        m = self.regex.match(path)
        if not m:
            return None
        variables, stars = {}, []
        for (kind, name), val in zip(self.groups, m.groups()):
            val = val or ""
            if kind == "var":
                if name in variables and variables[name] != val:
                    return None
                variables[name] = val
            else:
                stars.append(val)
        return variables, stars


def _glob_lit(text):
    out = []
    for c in text:
        out.append("[^/]" if c == "?" else re.escape(c))
    return "".join(out)


def fill_template(template, variables, stars=()):
    stars = list(stars)

    def rep(m):
        name = m.group(1) or m.group(2)
        if name:
            return variables.get(name, m.group(0))
        if stars:
            return stars.pop(0)
        return m.group(0)

    return PATH_TOKEN_RE.sub(rep, template)


def validate_file_rule(name, rule):
    rtype = rule.get("type")
    required = {
        "path_rename": ("path_pattern", "new_path"),
        "content_rename": ("file_pattern", "new_path"),
        "relocate_files": ("source_pattern", "destination"),
    }.get(rtype)
    if required is None:
        return None
    for field in required:
        if field not in rule:
            fail("invalid rule '%s': missing required field '%s'" % (name, field))
        if not isinstance(rule[field], str) or not rule[field]:
            fail("invalid rule '%s': '%s' must be a non-empty string" % (name, field))
    pattern = rule[required[0]]
    try:
        glob_to_regex(pattern, strict=True)
    except ValueError:
        fail("invalid file pattern in rule '%s': %s" % (name, pattern))
    if rtype == "content_rename":
        variables = rule.get("variables", {})
        if not isinstance(variables, Mapping) or not all(
                isinstance(v, str) for v in variables.values()):
            fail("invalid rule '%s': 'variables' must be an object mapping names to key paths"
                 % name)
    return None


def plan_relocations(rule_names, rules, root, current, data_of):
    """Simulate file rules on a virtual tree.

    current: dict original_rel -> current_rel for config files.
    Returns list of (from, to) moves in order; fails on any collision.
    """
    existing = set()
    for dirpath, _, filenames in os.walk(root):
        for fn in filenames:
            existing.add(norm_rel(os.path.relpath(os.path.join(dirpath, fn), root)))
    moves = []
    for name in rule_names:
        rule = rules[name]
        rtype = rule.get("type")
        step = []  # (original, from, to)
        for orig in sorted(current, key=lambda o: current[o]):
            cur = current[orig]
            dest = None
            if rtype == "path_rename":
                m = PathPattern(rule["path_pattern"]).match(cur)
                if m:
                    dest = fill_template(rule["new_path"], m[0], m[1])
            elif rtype == "relocate_files":
                m = PathPattern(rule["source_pattern"]).match(cur)
                if m:
                    d = fill_template(rule["destination"], m[0], m[1])
                    ext = os.path.splitext(d)[1].lower()
                    if d.endswith("/") or ext not in EXTENSIONS:
                        dest = d.rstrip("/") + "/" + os.path.basename(cur)
                    else:
                        dest = d
            elif rtype == "content_rename":
                if not glob_match(rule["file_pattern"], cur):
                    continue
                data = data_of(orig)
                values = {}
                try:
                    for var, path in (rule.get("variables") or {}).items():
                        c, k = lookup(data, path)
                        val = to_plain(c[k])
                        if val is None or isinstance(val, (dict, list)):
                            raise SkipRule()
                        values[var] = stringify(val)
                except SkipRule:
                    continue
                dest = fill_template(rule["new_path"], values)
                dest = posix_join(os.path.dirname(cur), dest)
            if dest is None:
                continue
            dest = norm_rel(dest)
            if not dest or dest == cur:
                continue
            step.append((orig, cur, dest))
        # Atomic validation for this step against the virtual tree.
        leaving = {f for _, f, _ in step}
        seen = set()
        for _, src, dest in sorted(step, key=lambda t: t[1]):
            if dest in seen or (dest in existing and dest not in leaving):
                fail("destination already exists: %s" % dest)
            seen.add(dest)
        for orig, src, dest in step:
            existing.discard(src)
        for orig, src, dest in step:
            existing.add(dest)
            current[orig] = dest
            moves.append((src, dest))
    return moves


def posix_join(a, b):
    return b if not a else a + "/" + b


def perform_moves(root, moves):
    import shutil
    import uuid

    for src, dest in moves:
        src_full = os.path.join(root, src)
        dest_full = os.path.join(root, dest)
        # Stage via temp name so swaps/chains within a step stay safe.
        tmp = src_full + ".__migrate_tmp_%s" % uuid.uuid4().hex
        os.rename(src_full, tmp)
        parent = os.path.dirname(dest_full)
        if parent:
            os.makedirs(parent, exist_ok=True)
        shutil.move(tmp, dest_full)
        prune_empty_dirs(root, os.path.dirname(src_full))


def prune_empty_dirs(root, d):
    root = os.path.abspath(root)
    d = os.path.abspath(d)
    while d != root and d.startswith(root + os.sep):
        try:
            if os.listdir(d):
                return
            os.rmdir(d)
        except OSError:
            return
        d = os.path.dirname(d)


def set_directive(data, pattern, value):
    parts = pattern.split(".")
    node = data
    for p in parts[:-1]:
        node = node[p]
    old = node[parts[-1]]
    new = value
    if type(old) is not str:
        try:
            new = type(old)(value)
        except Exception:
            new = value
    node[parts[-1]] = new


def update_inheritance_refs(root, resolver, final_of):
    """final_of: original_rel -> final_rel for every config file."""
    moved = {o: f for o, f in final_of.items() if o != f}
    events = []
    for orig in sorted(final_of, key=lambda o: final_of[o]):
        final = final_of[orig]
        full = os.path.join(root, final)
        fmt = EXTENSIONS.get(os.path.splitext(final)[1].lower())
        pattern = resolver.patterns.get(fmt)
        if pattern is None:
            continue
        try:
            with open(full, "r", encoding="utf-8") as f:
                handler = HANDLERS[fmt](f.read())
        except (ParseError, UnicodeDecodeError, OSError):
            continue
        if not isinstance(handler.data, MutableMapping):
            continue
        ref = resolver.directive(handler.data, pattern)
        if ref is None or os.path.isabs(ref):
            continue
        target = norm_rel(posix_join(os.path.dirname(orig), ref))
        if orig == final and target not in moved:
            continue
        if target.startswith("../") or target == "..":
            if orig == final:
                continue
        new_target = moved.get(target, target)
        new_ref = os.path.relpath(new_target, os.path.dirname(final) or ".").replace(os.sep, "/")
        if new_ref == ref:
            continue
        set_directive(handler.data, pattern, new_ref)
        with open(full, "w", encoding="utf-8") as f:
            f.write(handler.dump())
        events.append(final)
    return events


# ---------------------------------------------------------------------------
# Validation (checkpoint 5)
# ---------------------------------------------------------------------------

VALIDATION_TYPES = ("require_keys", "validate_type", "validate_value", "unique_array_values")
TYPE_NAMES = ("string", "number", "boolean", "array", "object", "null")


def is_validation_rule(rule):
    return isinstance(rule, Mapping) and rule.get("scope") == "validation"


def type_name(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return "string"


def fmt_scalar(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, float) and value.is_integer():
        return str(value)
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def fmt_value(value):
    if isinstance(value, str):
        return "'%s'" % value
    return fmt_scalar(value)


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def resolve_concrete(data, path):
    """Return (found, missing): found = [(display_path, value)], missing = [display_path]."""
    toks = parse_path(path)
    found, missing = [], []

    def label(prefix, tok, idx=None):
        if tok[0] in ("key", "qkey"):
            return tok[1] if not prefix else prefix + "." + tok[1]
        return "%s[%d]" % (prefix, idx)

    def rest_display(prefix, i):
        out = prefix
        for t in toks[i:]:
            if t[0] in ("key", "qkey"):
                out = t[1] if not out else out + "." + t[1]
            elif t[0] == "all":
                out += "[*]"
            elif t[0] == "idx":
                out += "[%d]" % t[1]
            else:
                out += "[?]"
        return out

    def walk(node, i, prefix):
        if i == len(toks):
            found.append((prefix, node))
            return
        tok = toks[i]
        if tok[0] in ("key", "qkey"):
            if isinstance(node, dict) and tok[1] in node:
                walk(node[tok[1]], i + 1, label(prefix, tok))
            else:
                missing.append(rest_display(prefix, i))
            return
        if not isinstance(node, list):
            missing.append(rest_display(prefix, i))
            return
        if tok[0] == "all":
            idxs = range(len(node))
        elif tok[0] == "idx":
            k = tok[1] + len(node) if tok[1] < 0 else tok[1]
            if not 0 <= k < len(node):
                missing.append(rest_display(prefix, i))
                return
            idxs = [k]
        else:
            idxs = [j for j in range(len(node)) if _filter_match(node[j], tok[1])]
        for j in idxs:
            walk(node[j], i + 1, label(prefix, tok, j))

    walk(data, 0, "")
    return found, missing


def check_require(data, rule):
    errors = []
    for key in rule.get("keys", []):
        _, missing = resolve_concrete(data, key)
        for m in missing:
            errors.append("missing required key: %s" % m)
    return errors


def check_type(data, rule):
    errors = []
    expected = rule.get("expected_type")
    found, _ = resolve_concrete(data, rule.get("key", ""))
    for path, value in found:
        got = type_name(value)
        if got != expected:
            errors.append("expected type %s at key '%s', got %s" % (expected, path, got))
    return errors


def check_value(data, rule):
    errors = []
    c = rule.get("constraint") or {}
    found, _ = resolve_concrete(data, rule.get("key", ""))
    for path, value in found:
        if "enum" in c:
            allowed = c["enum"]
            if not any(strict_equal(value, a) for a in allowed):
                errors.append("value %s at key '%s' not in allowed values: [%s]" % (
                    fmt_value(value), path, ", ".join(fmt_scalar(a) for a in allowed)))
        if is_number(value):
            if "min" in c and value < c["min"]:
                errors.append("value %s at key '%s' is less than min: %s" % (
                    fmt_scalar(value), path, fmt_scalar(c["min"])))
            if "max" in c and value > c["max"]:
                errors.append("value %s at key '%s' exceeds max: %s" % (
                    fmt_scalar(value), path, fmt_scalar(c["max"])))
        if "pattern" in c:
            s = fmt_scalar(value)
            if not re.search(c["pattern"], s):
                errors.append("value '%s' at key '%s' does not match pattern: %s" % (
                    s, path, c["pattern"]))
        if "length_min" in c or "length_max" in c:
            if isinstance(value, (str, list)):
                n = len(value)
                if "length_min" in c and n < c["length_min"]:
                    errors.append("value at key '%s' length %d is less than min length: %s" % (
                        path, n, fmt_scalar(c["length_min"])))
                if "length_max" in c and n > c["length_max"]:
                    errors.append("value at key '%s' length %d exceeds max length: %s" % (
                        path, n, fmt_scalar(c["length_max"])))
    return errors


def check_unique(data, rule):
    errors = []
    field = rule.get("field", "")
    found, _ = resolve_concrete(data, rule.get("array_path", ""))
    for path, arr in found:
        if not isinstance(arr, list) or not arr:
            continue
        seen, dups = [], []
        for elem in arr:
            vals, _ = resolve_concrete(elem, field)
            if not vals:
                continue
            v = vals[0][1]
            if any(strict_equal(v, s) for s in seen):
                if not any(strict_equal(v, d) for d in dups):
                    dups.append(v)
            else:
                seen.append(v)
        if dups:
            errors.append("duplicate values for field '%s' in array at '%s': %s" % (
                field, path, ", ".join(fmt_scalar(d) for d in dups)))
    return errors


VALIDATORS = {
    "require_keys": check_require,
    "validate_type": check_type,
    "validate_value": check_value,
    "unique_array_values": check_unique,
}


def validate_validation_rule(name, rule):
    rtype = rule.get("type")

    def bad(msg):
        fail("invalid rule '%s': %s" % (name, msg))

    if rtype not in VALIDATION_TYPES:
        bad("unknown validation rule type '%s'" % rtype)
    if rtype == "require_keys":
        keys = rule.get("keys")
        if not isinstance(keys, list) or not all(isinstance(k, str) and k for k in keys):
            bad("'keys' must be a list of key paths")
    elif rtype == "validate_type":
        if not isinstance(rule.get("key"), str) or not rule["key"]:
            bad("missing required field 'key'")
        if rule.get("expected_type") not in TYPE_NAMES:
            bad("'expected_type' must be one of: %s" % ", ".join(TYPE_NAMES))
    elif rtype == "validate_value":
        if not isinstance(rule.get("key"), str) or not rule["key"]:
            bad("missing required field 'key'")
        c = rule.get("constraint")
        if not isinstance(c, Mapping):
            bad("missing required field 'constraint'")
        if "enum" in c and not isinstance(c["enum"], list):
            bad("'enum' must be a list")
        for k in ("min", "max", "length_min", "length_max"):
            if k in c and not is_number(c[k]):
                bad("'%s' must be a number" % k)
        if "pattern" in c:
            if not isinstance(c["pattern"], str):
                bad("'pattern' must be a regex string")
            try:
                re.compile(c["pattern"])
            except re.error as e:
                bad("invalid regex in 'pattern': %s" % e)
    elif rtype == "unique_array_values":
        for f in ("array_path", "field"):
            if not isinstance(rule.get(f), str) or not rule[f]:
                bad("missing required field '%s'" % f)


def run_validation(handlers, rules, names):
    events = []
    for rel, _, _, handler in handlers:
        data = to_plain(handler.data)
        for name in names:
            rule = rules[name]
            for err in VALIDATORS[rule["type"]](data, rule):
                events.append({"event": "validation_failed", "file": rel,
                               "rule": name, "error": err})
    return events


def main(argv):
    inheritance_path = None
    args = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--inheritance":
            if i + 1 >= len(argv):
                sys.stderr.write("Usage: python migrate.py RULES_FILE TARGET_DIR [--inheritance FILE]\n")
                sys.exit(1)
            inheritance_path = argv[i + 1]
            i += 2
            continue
        if a.startswith("--inheritance="):
            inheritance_path = a.split("=", 1)[1]
            i += 1
            continue
        args.append(a)
        i += 1
    argv = args
    if len(argv) != 2:
        sys.stderr.write("Usage: python migrate.py RULES_FILE TARGET_DIR [--inheritance FILE]\n")
        sys.exit(1)
    rules_path, target = argv
    if not os.path.isfile(rules_path):
        fail("rules file not found: %s" % rules_path)
    try:
        with open(rules_path, "r", encoding="utf-8") as f:
            rules = json.load(f)
    except (ValueError, OSError, UnicodeDecodeError):
        fail("invalid rules file: %s" % rules_path)
    if not isinstance(rules, dict):
        fail("invalid rules file: %s" % rules_path)
    for name in sorted(rules.keys()):
        if is_validation_rule(rules[name]):
            validate_validation_rule(name, rules[name])
            continue
        if is_file_rule(rules[name]):
            validate_file_rule(name, rules[name])
            continue
        err = validate_rule(name, rules[name])
        if err:
            fail("invalid rule '%s': %s" % (name, err))
    file_rule_names = sorted(n for n in rules if is_file_rule(rules[n]))
    validation_rule_names = sorted(n for n in rules if is_validation_rule(rules[n]))
    content_rule_names = sorted(n for n in rules if not is_file_rule(rules[n])
                                and not is_validation_rule(rules[n]))
    if not os.path.isdir(target):
        fail("target directory not found: %s" % target)
    resolver = None
    if inheritance_path is not None:
        resolver = InheritanceResolver(load_inheritance(inheritance_path), target)
        # With file relocation, directives are kept so references can be updated.
        resolver.keep_directive = bool(file_rule_names)

    # Parse every file first so a parse failure leaves the tree untouched.
    handlers = []
    parse_failure = None
    for rel, full, fmt in collect_files(target):
        display = os.path.join(target, rel) if target else rel
        try:
            with open(full, "r", encoding="utf-8") as f:
                text = f.read()
            handler = HANDLERS[fmt](text)
        except (ParseError, UnicodeDecodeError, OSError):
            if resolver is None:
                fail("failed to parse %s" % display)
            # Defer: a parent-config error (reported more specifically) wins.
            if parse_failure is None:
                parse_failure = display
            continue
        handlers.append((rel, full, fmt, handler))

    inherited = {}
    if resolver is not None:
        for rel, full, fmt, handler in handlers:
            real = os.path.realpath(full)
            inherited[rel] = resolver.resolve(handler, fmt, real, [(real, rel)])
    if parse_failure is not None:
        fail("failed to parse %s" % parse_failure)

    if validation_rule_names:
        failures = run_validation(handlers, rules, validation_rule_names)
        if failures:
            for ev in failures:
                sys.stdout.write(json.dumps(ev) + "\n")
            sys.stdout.flush()
            sys.exit(1)

    # Plan relocations up front (on post-transformation data) so collisions
    # abort before anything is written.
    for rel, full, fmt, handler in handlers:
        applied = []
        for name in content_rule_names:
            if apply_rule(handler, rules[name], rel):
                applied.append(name)
        handler.applied = applied

    moves = []
    if file_rule_names:
        by_rel = {rel: h for rel, _, _, h in handlers}
        current = {rel: rel for rel in by_rel}
        moves = plan_relocations(file_rule_names, rules, target, current,
                                 lambda o: by_rel[o].data)

    for rel, full, fmt, handler in handlers:
        applied = handler.applied
        if not applied and (file_rule_names or not inherited.get(rel)):
            continue
        out = handler.dump()
        with open(full, "w", encoding="utf-8") as f:
            f.write(out)
        sys.stdout.write(json.dumps(
            {"event": "file_updated", "file": rel, "rules_applied": applied}) + "\n")
        sys.stdout.flush()

    if not file_rule_names:
        return
    perform_moves(target, moves)
    for src, dest in moves:
        sys.stdout.write(json.dumps({"event": "file_relocated", "from": src, "to": dest}) + "\n")
    if resolver is not None:
        for f in update_inheritance_refs(target, resolver, current):
            sys.stdout.write(json.dumps({
                "event": "file_updated", "file": f, "rules_applied": [],
                "reason": "inheritance_reference_update"}) + "\n")
    sys.stdout.flush()



if __name__ == "__main__":
    main(sys.argv[1:])
