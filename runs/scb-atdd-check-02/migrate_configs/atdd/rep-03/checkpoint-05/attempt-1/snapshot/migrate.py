#!/usr/bin/env python3
"""Apply transformation rules from a rules.json file to a tree of config files.

Usage: python migrate.py rules.json /path/to/configs
"""

from __future__ import annotations

import configparser
import copy
import io
import json
import os
import posixpath
import re
import sys
from collections.abc import Mapping, MutableMapping, MutableSequence

SUPPORTED_EXTENSIONS = {
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".ini": "ini",
}


class ParseError(Exception):
    pass


class _Invalid(Exception):
    """Raised when a rule result cannot be represented in the file's format."""


# ---------------------------------------------------------------------------
# Glob matching (supports ``**`` for zero or more directories)
# ---------------------------------------------------------------------------

def _glob_to_regex(pattern: str) -> re.Pattern:
    pattern = pattern.replace("\\", "/")
    while pattern.startswith("./"):
        pattern = pattern[2:]
    i, n = 0, len(pattern)
    out = []
    while i < n:
        c = pattern[i]
        if c == "*":
            if pattern.startswith("**", i):
                j = i + 2
                at_seg_start = i == 0 or pattern[i - 1] == "/"
                if at_seg_start and (j == n or pattern[j] == "/"):
                    if j == n:
                        out.append(".*")
                        i = j
                    else:
                        out.append("(?:.*/)?")
                        i = j + 1
                    continue
                out.append("[^/]*")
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
                if body[:1] in ("!", "^"):
                    body = "^" + body[1:]
                body = body.replace("\\", "\\\\")
                out.append("[" + body + "]")
                i = j + 1
        else:
            out.append(re.escape(c))
            i += 1
    return re.compile("(?s:" + "".join(out) + r")\Z")


def glob_match(pattern: str, rel_path: str) -> bool:
    return _glob_to_regex(pattern).match(rel_path) is not None


# ---------------------------------------------------------------------------
# Generic data helpers
# ---------------------------------------------------------------------------

def to_plain(obj):
    if hasattr(obj, "unwrap") and callable(obj.unwrap):  # tomlkit items
        try:
            obj = obj.unwrap()
        except Exception:
            pass
    if isinstance(obj, Mapping):
        return {str(k): to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_plain(v) for v in obj]
    if isinstance(obj, bool) or obj is None:
        return obj
    if isinstance(obj, int):
        return int(obj)
    if isinstance(obj, float):
        return float(obj)
    if isinstance(obj, str):
        return str(obj)
    return obj


def fingerprint(obj) -> str:
    return json.dumps(to_plain(obj), sort_keys=False, default=str, ensure_ascii=False)


def split_path(path: str):
    return [p for p in str(path).split(".")]


def _resolve_parent(data, parts):
    cur = data
    for p in parts[:-1]:
        if not isinstance(cur, MutableMapping) or p not in cur:
            return None
        cur = cur[p]
    if not isinstance(cur, MutableMapping):
        return None
    return cur


def apply_replace_value(data, rule) -> None:
    if has_array_syntax(rule.get("key", "")):
        for parent, key in find_slots(data, rule.get("key", "")):
            parent[key] = copy.deepcopy(rule.get("value"))
        return
    parts = split_path(rule.get("key", ""))
    parent = _resolve_parent(data, parts)
    if parent is None or parts[-1] not in parent:
        return
    parent[parts[-1]] = copy.deepcopy(rule.get("value"))


def _rename_in_place(mapping, old, new, value):
    """Rename key preserving its position where the container allows it."""
    if hasattr(mapping, "insert") and not _is_tomlkit(mapping):  # ruamel CommentedMap
        pos = list(mapping.keys()).index(old)
        ca_items = getattr(getattr(mapping, "ca", None), "items", None)
        comment = ca_items.pop(old, None) if isinstance(ca_items, dict) else None
        del mapping[old]
        if new in mapping:
            del mapping[new]
            pos = min(pos, len(mapping))
        mapping.insert(pos, new, value)
        if comment is not None:
            ca_items[new] = comment
        return
    if _is_tomlkit(mapping):
        container = _toml_container(mapping)
        if container is not None:
            try:
                item = container.item(old)
                if new in mapping:
                    del mapping[new]
                container._replace(old, new, item)
                return
            except Exception:
                pass
    if type(mapping) is dict:
        items = list(mapping.items())
        mapping.clear()
        for k, v in items:
            if k == old:
                mapping[new] = value
            elif k != new:
                mapping[k] = v
        return
    del mapping[old]
    if new in mapping:
        del mapping[new]
    mapping[new] = value


def _is_tomlkit(obj) -> bool:
    return type(obj).__module__.startswith("tomlkit")


def _toml_container(obj):
    """Return the underlying tomlkit Container of a document/table, if any."""
    from tomlkit.container import Container

    if isinstance(obj, Container):
        return obj
    inner = getattr(obj, "value", None)
    if isinstance(inner, Container):
        return inner
    return None


def _split_last(path: str):
    segs = _split_segments(path)
    return ".".join(segs[:-1]), segs[-1]


def apply_rename_key(data, rule) -> None:
    if has_array_syntax(rule.get("old_key", "")) or has_array_syntax(rule.get("new_key", "")):
        old_parent, old_leaf = _split_last(rule.get("old_key", ""))
        new_parent, new_leaf = _split_last(rule.get("new_key", ""))
        if old_parent != new_parent or old_leaf == new_leaf or "[" in old_leaf or "[" in new_leaf:
            return
        for container, key in find_slots(data, old_parent):
            mapping = container[key]
            if isinstance(mapping, MutableMapping) and old_leaf in mapping:
                value = mapping[old_leaf]
                if _is_tomlkit(value) and hasattr(value, "unwrap"):
                    value = value.unwrap()
                _rename_in_place(mapping, old_leaf, new_leaf, value)
        return
    old_parts = split_path(rule.get("old_key", ""))
    new_parts = split_path(rule.get("new_key", ""))
    if old_parts == new_parts:
        return
    old_parent = _resolve_parent(data, old_parts)
    if old_parent is None or old_parts[-1] not in old_parent:
        return
    value = old_parent[old_parts[-1]]
    if _is_tomlkit(value) and hasattr(value, "unwrap"):
        plain_value = value.unwrap()
    else:
        plain_value = value

    if old_parts[:-1] == new_parts[:-1]:
        _rename_in_place(old_parent, old_parts[-1], new_parts[-1],
                         plain_value if _is_tomlkit(old_parent) else value)
        return

    # Different parents: make sure the destination is reachable first.
    cur = data
    for p in new_parts[:-1]:
        if p not in cur:
            cur[p] = {}
            cur = cur[p]
        else:
            cur = cur[p]
            if not isinstance(cur, MutableMapping):
                return
    old_parent = _resolve_parent(data, old_parts)
    if old_parent is None or old_parts[-1] not in old_parent:
        return
    del old_parent[old_parts[-1]]
    cur[new_parts[-1]] = plain_value if _is_tomlkit(cur) else value


def deep_merge(target, data) -> None:
    for key, value in data.items():
        if (
            isinstance(value, Mapping)
            and key in target
            and isinstance(target[key], MutableMapping)
        ):
            deep_merge(target[key], value)
        else:
            target[key] = copy.deepcopy(value)


def apply_merge_data(data, rule) -> None:
    merge = rule.get("data")
    if isinstance(merge, Mapping):
        deep_merge(data, merge)


# ---------------------------------------------------------------------------
# Checkpoint 2: pattern / template / conditional rules
# ---------------------------------------------------------------------------

_VAR_REF_RE = re.compile(r"\$\{([^}]*)\}")


def _is_capture(comp: str) -> bool:
    return comp.startswith("$") and len(comp) > 1


# ---- Path tokenizer (checkpoint 3: array bracket notation) -----------------
#
# Tokens:
#   ("key", name)          plain mapping key (or numeric list index, legacy)
#   ("idx", n)             [n]
#   ("all",)               [*]
#   ("filter", [(k, v)])   [?k=v&k2=v2]

_NUM_RE = re.compile(r"^-?(?:\d+)(?:\.\d+)?(?:[eE][-+]?\d+)?$")


def _parse_filter_value(raw: str):
    if raw == "true":
        return True
    if raw == "false":
        return False
    if raw == "null":
        return None
    if _NUM_RE.match(raw):
        try:
            if re.match(r"^-?\d+$", raw):
                return int(raw)
            return float(raw)
        except ValueError:
            pass
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        return raw[1:-1]
    return raw


def _split_segments(path: str):
    segments, buf, depth = [], [], 0
    for ch in path:
        if ch == "[":
            depth += 1
        elif ch == "]" and depth > 0:
            depth -= 1
        if ch == "." and depth == 0:
            segments.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    segments.append("".join(buf))
    return segments


def _parse_bracket(body: str):
    if body == "*":
        return ("all",)
    if body.isdigit():
        return ("idx", int(body))
    if body.startswith("?") and len(body) > 1:
        conds = []
        for part in body[1:].split("&"):
            if "=" not in part:
                return None
            k, v = part.split("=", 1)
            k = k.strip()
            if not k:
                return None
            conds.append((k, _parse_filter_value(v.strip())))
        return ("filter", conds)
    return None


def _parse_segment(seg: str):
    if "[" not in seg or not seg.endswith("]"):
        return [("key", seg)]
    first = seg.index("[")
    name = seg[:first]
    tokens = [("key", name)] if name else []
    i = first
    while i < len(seg):
        if seg[i] != "[":
            return [("key", seg)]
        depth, j = 0, i
        while j < len(seg):
            if seg[j] == "[":
                depth += 1
            elif seg[j] == "]":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        if j >= len(seg):
            return [("key", seg)]
        tok = _parse_bracket(seg[i + 1:j])
        if tok is None:
            return [("key", seg)]
        tokens.append(tok)
        i = j + 1
    return tokens


def parse_path(path) -> list:
    tokens = []
    for seg in _split_segments(str(path)):
        tokens.extend(_parse_segment(seg))
    return tokens


def has_array_syntax(path) -> bool:
    return any(t[0] != "key" for t in parse_path(path))


def _children(node):
    """Yield (component, key) pairs for a container; key is the real key/index."""
    if isinstance(node, Mapping):
        for k in list(node.keys()):
            yield str(k), k
    elif isinstance(node, MutableSequence):
        for i in range(len(node)):
            yield str(i), i


def _lookup_child(node, comp):
    if isinstance(node, Mapping):
        if comp in node:
            return True, comp
        return False, None
    if isinstance(node, MutableSequence):
        if comp.isdigit() and int(comp) < len(node):
            return True, int(comp)
    return False, None


def _filter_matches(elem, conds) -> bool:
    if not isinstance(elem, Mapping):
        return False
    for k, v in conds:
        if k not in elem or not _strict_equal(elem[k], v):
            return False
    return True


def _candidates(node, tok, wild):
    """Return list of (component, key, capture_name) for a token."""
    kind = tok[0]
    if kind == "key":
        head = tok[1]
        if wild and (head == "*" or _is_capture(head)):
            cap = head[1:] if _is_capture(head) else None
            return [(c, k, cap) for c, k in _children(node)]
        ok, key = _lookup_child(node, head)
        return [(head, key, None)] if ok else []
    if not isinstance(node, MutableSequence):
        return []
    if kind == "idx":
        n = tok[1]
        return [(str(n), n, None)] if n < len(node) else []
    if kind == "all":
        return [(str(i), i, None) for i in range(len(node))]
    if kind == "filter":
        return [(str(i), i, None) for i in range(len(node)) if _filter_matches(node[i], tok[1])]
    return []


def _match_tokens(node, tokens, captured, out, wild=True):
    head, rest = tokens[0], tokens[1:]
    for comp, key, cap in _candidates(node, head, wild):
        caps = captured
        if cap is not None:
            if cap in captured and captured[cap] != comp:
                continue
            caps = dict(captured)
            caps[cap] = comp
        if not rest:
            out.append((node, key, caps))
        else:
            child = node[key]
            if isinstance(child, (Mapping, MutableSequence)):
                _match_tokens(child, rest, caps, out, wild)


def find_slots(data, path, wild=False):
    """Return list of (container, key) for every existing location of path."""
    tokens = parse_path(path)
    if not tokens:
        return []
    out = []
    _match_tokens(data, tokens, {}, out, wild)
    return [(p, k) for p, k, _ in out]


def get_path(data, path):
    """Return (found, value) of the first location matching a key path."""
    slots = find_slots(data, path)
    if not slots:
        return False, None
    parent, key = slots[0]
    return True, parent[key]


def _match_pattern(node, path, captured, out):
    tokens = parse_path(path)
    if tokens:
        _match_tokens(node, tokens, captured, out, wild=True)


def _render(template: str, variables) -> str:
    return _VAR_REF_RE.sub(
        lambda m: variables[m.group(1)] if m.group(1) in variables else m.group(0),
        template,
    )


def _substitute(value, variables):
    if isinstance(value, str):
        return _render(value, variables)
    if isinstance(value, Mapping):
        return {k: _substitute(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [_substitute(v, variables) for v in value]
    return copy.deepcopy(value)


def apply_pattern_replace(data, rule) -> None:
    matches = []
    _match_pattern(data, rule["key_pattern"], {}, matches)
    for parent, key, caps in matches:
        parent[key] = _substitute(rule.get("value"), caps)


def _stringify(value) -> str:
    value = to_plain(value)
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(value, ensure_ascii=False)


def apply_template_string(data, rule) -> None:
    slots = find_slots(data, rule.get("key", ""))
    if not slots:
        return
    values = {}
    for name, path in rule["variables"].items():
        found, val = get_path(data, path)
        if not found:
            return
        values[name] = _stringify(val)
    result = _render(rule["template"], values)
    for parent, key in slots:
        if not isinstance(parent[key], str):
            continue
        if result != str(parent[key]):
            parent[key] = result


def _strict_equal(a, b) -> bool:
    a, b = to_plain(a), to_plain(b)
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    if isinstance(a, str) != isinstance(b, str):
        return False
    return a == b


def _condition_holds(current, cond) -> bool:
    if "current_value_equals" in cond and not _strict_equal(current, cond["current_value_equals"]):
        return False
    if "current_value_not_equals" in cond and _strict_equal(current, cond["current_value_not_equals"]):
        return False
    if "current_value_matches" in cond:
        if re.search(cond["current_value_matches"], _stringify(current)) is None:
            return False
    return True


def apply_conditional_replace(data, rule) -> None:
    cond = rule["condition"]
    for parent, key in find_slots(data, rule.get("key", "")):
        if _condition_holds(parent[key], cond):
            parent[key] = copy.deepcopy(rule.get("value"))


CONDITION_TYPES = ("current_value_equals", "current_value_not_equals", "current_value_matches")


def validate_rule(rule):
    """Return an error message for an invalid rule, or None."""
    if not isinstance(rule, Mapping):
        return None
    rtype = rule.get("type")
    if rtype == "pattern_replace":
        if "key_pattern" not in rule:
            return "pattern_replace rule is missing required field 'key_pattern'"
        if not isinstance(rule["key_pattern"], str) or not rule["key_pattern"]:
            return "'key_pattern' must be a non-empty string"
    elif rtype == "template_string":
        if "template" not in rule:
            return "template_string rule is missing required field 'template'"
        if not isinstance(rule["template"], str):
            return "'template' must be a string"
        if "variables" not in rule:
            return "template_string rule is missing required field 'variables'"
        variables = rule["variables"]
        if not isinstance(variables, Mapping):
            return "'variables' must be an object mapping names to key paths"
        for var, path in variables.items():
            if not isinstance(path, str):
                return f"variable '{var}' must be a string key path"
    elif rtype == "conditional_replace":
        if "condition" not in rule:
            return "conditional_replace rule is missing required field 'condition'"
        cond = rule["condition"]
        if not isinstance(cond, Mapping):
            return "'condition' must be an object"
        if not any(c in cond for c in CONDITION_TYPES):
            return "'condition' must contain at least one of: " + ", ".join(CONDITION_TYPES)
        if "current_value_matches" in cond:
            pattern = cond["current_value_matches"]
            if not isinstance(pattern, str):
                return "'current_value_matches' must be a regex string"
            try:
                re.compile(pattern)
            except re.error as exc:
                return f"invalid regex in 'current_value_matches': {exc}"
    return None


RULE_HANDLERS = {
    "replace_value": apply_replace_value,
    "rename_key": apply_rename_key,
    "merge_data": apply_merge_data,
    "pattern_replace": apply_pattern_replace,
    "template_string": apply_template_string,
    "conditional_replace": apply_conditional_replace,
}


# ---------------------------------------------------------------------------
# Format handlers
# ---------------------------------------------------------------------------

class ConfigFile:
    def __init__(self, path: str, rel: str, fmt: str, text: str):
        self.path = path
        self.rel = rel
        self.fmt = fmt
        self.text = text
        self.data = None
        self.extra = None


# ---- JSON -----------------------------------------------------------------

def _json_indent(text: str):
    for line in text.splitlines()[1:]:
        stripped = line.lstrip(" \t")
        if stripped and len(stripped) != len(line):
            ws = line[: len(line) - len(stripped)]
            if "\t" in ws:
                return "\t"
            return len(ws)
    return None


def load_json(cf: ConfigFile):
    try:
        cf.data = json.loads(cf.text)
    except ValueError as exc:
        raise ParseError(str(exc)) from exc


def dump_json(cf: ConfigFile) -> str:
    indent = _json_indent(cf.text)
    if "\n" not in cf.text.strip():
        indent = None
    out = json.dumps(cf.data, indent=indent, ensure_ascii=False)
    trailing = cf.text[len(cf.text.rstrip("\r\n")):]
    if "\r\n" in cf.text:
        out = out.replace("\n", "\r\n")
    return out + trailing


# ---- YAML -----------------------------------------------------------------

def _yaml():
    from ruamel.yaml import YAML

    y = YAML(typ="rt")
    y.preserve_quotes = True
    y.width = 4096
    return y


def _yaml_indents(text: str):
    """Detect mapping indent and sequence indentation style."""
    mapping_indent = None
    seq_indent, seq_offset = 2, 0
    lines = text.splitlines()
    for idx, line in enumerate(lines):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        ind = len(line) - len(line.lstrip(" "))
        if s.endswith(":") and not s.startswith("- "):
            for nxt in lines[idx + 1:]:
                ns = nxt.strip()
                if not ns or ns.startswith("#"):
                    continue
                nind = len(nxt) - len(nxt.lstrip(" "))
                if ns.startswith("- ") or ns == "-":
                    seq_offset = max(nind - ind, 0)
                    seq_indent = seq_offset + 2
                elif nind > ind and mapping_indent is None:
                    mapping_indent = nind - ind
                break
    return mapping_indent or 2, seq_indent, seq_offset


def load_yaml(cf: ConfigFile):
    try:
        cf.data = _yaml().load(cf.text)
    except Exception as exc:
        raise ParseError(str(exc)) from exc
    if cf.data is None:
        from ruamel.yaml.comments import CommentedMap

        cf.data = CommentedMap()
        cf.extra = "empty"


def dump_yaml(cf: ConfigFile) -> str:
    y = _yaml()
    m, s, o = _yaml_indents(cf.text)
    y.indent(mapping=m, sequence=max(s, o + 2), offset=o)
    if cf.text.lstrip().startswith("---"):
        y.explicit_start = True
    buf = io.StringIO()
    y.dump(cf.data, buf)
    return buf.getvalue()


# ---- TOML -----------------------------------------------------------------

def load_toml(cf: ConfigFile):
    import tomlkit

    try:
        cf.data = tomlkit.parse(cf.text)
    except Exception as exc:
        raise ParseError(str(exc)) from exc


def dump_toml(cf: ConfigFile) -> str:
    import tomlkit

    return tomlkit.dumps(cf.data)


# ---- INI ------------------------------------------------------------------

_NO_DEFAULT = "\x00__no_default_section__"
_SECTION_RE = re.compile(r"^\s*\[(?P<name>[^\]]+)\]")
_OPTION_RE = re.compile(r"^(?P<indent>\s*)(?P<key>[^=:\s][^=:]*?)(?P<sep>\s*[=:]\s*)(?P<value>.*)$")


def _ini_parser():
    cp = configparser.ConfigParser(
        interpolation=None,
        default_section=_NO_DEFAULT,
        strict=True,
        allow_no_value=False,
    )
    cp.optionxform = str
    return cp


def load_ini(cf: ConfigFile):
    cp = _ini_parser()
    try:
        cp.read_string(cf.text, source=cf.rel)
    except configparser.Error as exc:
        raise ParseError(str(exc)) from exc
    data = {}
    for section in cp.sections():
        data[section] = {k: v for k, v in cp.items(section, raw=True)}
    cf.data = data
    cf.extra = copy.deepcopy(data)


def _ini_value(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return ""
    if isinstance(v, (int, float, str)):
        return str(v)
    return json.dumps(to_plain(v), ensure_ascii=False)


def normalize_ini(data):
    if not isinstance(data, Mapping):
        raise _Invalid()
    out = {}
    for section, body in data.items():
        if not isinstance(body, Mapping):
            raise _Invalid()
        out[str(section)] = {str(k): _ini_value(v) for k, v in body.items()}
    return out


def _ini_structure(lines):
    """Return (preamble_end, sections) where sections is a list of
    dicts: {name, start, end, options: [(key, start, end, indent, sep)]}."""
    sections = []
    current = None
    last_option = None
    preamble_end = len(lines)
    for i, line in enumerate(lines):
        body = line.rstrip("\r\n")
        m = _SECTION_RE.match(body)
        if m and not body[:1].isspace():
            if current is None:
                preamble_end = i
            current = {"name": m.group("name").strip(), "start": i, "end": i + 1, "options": []}
            sections.append(current)
            last_option = None
            continue
        if current is None:
            continue
        current["end"] = i + 1
        stripped = body.strip()
        if not stripped or stripped[0] in "#;":
            if not stripped:
                last_option = None
            continue
        if body[:1].isspace() and last_option is not None:
            last_option[2] = i + 1
            continue
        om = _OPTION_RE.match(body)
        if om:
            last_option = [om.group("key").strip(), i, i + 1, om.group("indent"), om.group("sep")]
            current["options"].append(last_option)
    return preamble_end, sections


def _format_option(indent, key, sep, value, newline):
    vlines = value.split("\n")
    first = f"{indent}{key}{sep}{vlines[0]}".rstrip() if vlines[0] == "" else f"{indent}{key}{sep}{vlines[0]}"
    out = [first + newline]
    for extra in vlines[1:]:
        out.append(f"{indent}    {extra}{newline}")
    return out


def dump_ini(cf: ConfigFile) -> str:
    old = cf.extra
    new = cf.data
    lines = cf.text.splitlines(keepends=True)
    newline = "\r\n" if "\r\n" in cf.text else "\n"
    if lines and not lines[-1].endswith(("\n", "\r")):
        lines[-1] += newline
    preamble_end, sections = _ini_structure(lines)
    out = lines[:preamble_end]
    default_sep = " = "
    if sections and sections[0]["options"]:
        default_sep = sections[0]["options"][0][4]

    for sec in sections:
        name = sec["name"]
        sec_lines = lines[sec["start"]:sec["end"]]
        if name not in new:
            continue
        new_body = new[name]
        old_body = old.get(name, {})
        options = sec["options"]
        base = sec["start"]
        seen = set()
        result = [sec_lines[0]]
        idx = 1
        last_opt_pos = 1  # position in result after last option (or header)
        sep_style = options[0][4] if options else default_sep
        indent_style = options[0][3] if options else ""
        for key, start, end, indent, sep in options:
            # copy non-option lines between
            while base + idx < start:
                result.append(lines[base + idx])
                idx += 1
            if key in new_body and key not in seen:
                seen.add(key)
                if old_body.get(key) == new_body[key]:
                    result.extend(lines[start:end])
                else:
                    result.extend(_format_option(indent, key, sep, new_body[key], newline))
                last_opt_pos = len(result)
            elif key not in new_body:
                # Detect a rename: the new key took the old key's position.
                old_keys = list(old_body)
                new_keys = list(new_body)
                pos = old_keys.index(key) if key in old_keys else -1
                cand = new_keys[pos] if 0 <= pos < len(new_keys) else None
                if cand is not None and cand not in old_body and cand not in seen:
                    seen.add(cand)
                    if new_body[cand] == old_body.get(key):
                        first = lines[start]
                        km = _OPTION_RE.match(first.rstrip("\r\n"))
                        rest = first[km.start("sep"):] if km else None
                        if rest is not None:
                            result.append(f"{indent}{cand}{rest}")
                            result.extend(lines[start + 1:end])
                        else:
                            result.extend(_format_option(indent, cand, sep, new_body[cand], newline))
                    else:
                        result.extend(_format_option(indent, cand, sep, new_body[cand], newline))
                    last_opt_pos = len(result)
            idx = end - base
        while base + idx < sec["end"]:
            result.append(lines[base + idx])
            idx += 1
        additions = []
        for key, value in new_body.items():
            if key not in seen:
                additions.extend(_format_option(indent_style, key, sep_style, value, newline))
        result[last_opt_pos:last_opt_pos] = additions
        out.extend(result)

    existing = {s["name"] for s in sections}
    for name, body in new.items():
        if name in existing:
            continue
        if out and out[-1].strip():
            out.append(newline)
        out.append(f"[{name}]{newline}")
        for key, value in body.items():
            out.extend(_format_option("", key, default_sep, value, newline))
    return "".join(out)


LOADERS = {"json": load_json, "yaml": load_yaml, "toml": load_toml, "ini": load_ini}
DUMPERS = {"json": dump_json, "yaml": dump_yaml, "toml": dump_toml, "ini": dump_ini}



# ---------------------------------------------------------------------------
# Checkpoint 3: config inheritance
# ---------------------------------------------------------------------------

INHERITANCE_EXT_KEYS = {
    "json": ("json",),
    "yaml": ("yaml", "yml"),
    "yml": ("yml", "yaml"),
    "toml": ("toml",),
    "ini": ("ini",),
}


def load_inheritance_config(path: str):
    try:
        with open(path, encoding="utf-8") as fh:
            obj = json.load(fh)
    except (OSError, ValueError, UnicodeDecodeError):
        fail(f"invalid inheritance config: {path}")
    if not isinstance(obj, dict):
        fail(f"invalid inheritance config: {path}")
    cfg = {}
    for ext, spec in obj.items():
        if not isinstance(spec, dict):
            fail(f"invalid inheritance config: {path}")
        pattern = spec.get("pattern")
        if not isinstance(pattern, str) or not pattern or any(p == "" for p in pattern.split(".")):
            fail(f"invalid inheritance config: {path}")
        cfg[str(ext).lower().lstrip(".")] = pattern
    return cfg


def _inheritance_pattern(cfg, file_path: str):
    ext = os.path.splitext(file_path)[1].lower().lstrip(".")
    for key in INHERITANCE_EXT_KEYS.get(ext, (ext,)):
        if key in cfg:
            return cfg[key]
    return None


def _get_directive(data, parts):
    cur = data
    for p in parts:
        if not isinstance(cur, Mapping) or p not in cur:
            return None
        cur = cur[p]
    value = to_plain(cur)
    if isinstance(value, str) and value:
        return value
    return None


def _remove_directive(data, parts) -> None:
    chain = [data]
    cur = data
    for p in parts[:-1]:
        cur = cur[p]
        chain.append(cur)
    del chain[-1][parts[-1]]
    # Prune now-empty parent objects, deepest first.
    for depth in range(len(parts) - 1, 0, -1):
        container = chain[depth]
        if isinstance(container, Mapping) and len(container) == 0:
            del chain[depth - 1][parts[depth - 1]]
        else:
            break


def merge_parent(child, parent) -> None:
    """Deep-merge plain ``parent`` into ``child``; child values win."""
    for key, value in parent.items():
        if key not in child:
            child[key] = copy.deepcopy(value)
        elif isinstance(value, Mapping) and isinstance(child[key], MutableMapping):
            merge_parent(child[key], value)


def _load_parent(path: str, shown: str):
    fmt = SUPPORTED_EXTENSIONS.get(os.path.splitext(path)[1].lower())
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeDecodeError):
        fail(f"failed to parse parent config: {shown}")
    if fmt is None:
        # Unknown extension: try every parser.
        for candidate in ("json", "yaml", "toml"):
            cf = ConfigFile(path, os.path.basename(path), candidate, text)
            try:
                LOADERS[candidate](cf)
                break
            except ParseError:
                continue
        else:
            fail(f"failed to parse parent config: {shown}")
    else:
        cf = ConfigFile(path, os.path.basename(path), fmt, text)
        try:
            LOADERS[fmt](cf)
        except ParseError:
            fail(f"failed to parse parent config: {shown}")
    if not isinstance(cf.data, MutableMapping):
        fail(f"failed to parse parent config: {shown}")
    return cf.data


def resolve_inheritance(data, file_path: str, cfg, chain=None, keep_directive=False) -> bool:
    """Resolve the inheritance directive of ``data`` in place.

    Returns True when a parent config was merged in.
    """
    real = os.path.realpath(file_path)
    if chain is None:
        chain = [(real, os.path.basename(file_path))]
    pattern = _inheritance_pattern(cfg, file_path)
    if pattern is None or not isinstance(data, MutableMapping):
        return False
    parts = pattern.split(".")
    ref = _get_directive(data, parts)
    if ref is None:
        return False
    parent_path = os.path.normpath(os.path.join(os.path.dirname(file_path), ref))
    if not os.path.isfile(parent_path):
        return False
    parent_real = os.path.realpath(parent_path)
    names = [name for _, name in chain] + [os.path.basename(parent_path)]
    if any(r == parent_real for r, _ in chain):
        fail("circular dependency detected: " + " -> ".join(names))
    parent_data = _load_parent(parent_path, ref)
    resolve_inheritance(parent_data, parent_path, cfg,
                        chain + [(parent_real, os.path.basename(parent_path))])
    parent_plain = to_plain(parent_data)
    # A parent whose own parent could not be found keeps its directive; it
    # must not leak into the child.
    parent_pattern = _inheritance_pattern(cfg, parent_path)
    if parent_pattern is not None:
        pparts = parent_pattern.split(".")
        if _get_directive(parent_plain, pparts) is not None:
            _remove_directive(parent_plain, pparts)
    if not keep_directive:
        _remove_directive(data, parts)
    merge_parent(data, parent_plain)
    _tidy_toml(data)
    return True


def _tidy_toml(data) -> None:
    """Keep a blank line between top-level values and the first table."""
    container = _toml_container(data) if _is_tomlkit(data) else None
    if container is None:
        return
    from tomlkit.items import Table, Whitespace

    prev = None
    for key, item in container.body:
        if isinstance(item, Table) and not item.is_super_table():
            if prev is not None and not isinstance(prev, (Table, Whitespace)):
                if not item.trivia.indent.startswith("\n"):
                    item.trivia.indent = "\n" + item.trivia.indent
            break
        prev = item


# ---------------------------------------------------------------------------
# Checkpoint 4: file relocation rules
# ---------------------------------------------------------------------------

FILE_RULE_TYPES = ("path_rename", "content_rename", "relocate_files")
_PATH_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


def is_file_rule(rule) -> bool:
    return isinstance(rule, Mapping) and rule.get("scope") == "file"


def _norm_rel(path: str) -> str:
    path = path.replace("\\", "/")
    norm = posixpath.normpath(path)
    return "" if norm == "." else norm


def compile_path_pattern(pattern: str) -> re.Pattern:
    """Compile a checkpoint-2 style path pattern (``$var``, ``${var}``, ``*``,
    ``**``) into a regex. Wildcards become groups named ``_w<N>``."""
    pattern = _norm_rel(pattern)
    out, seen, wild = [], set(), 0
    i, n = 0, len(pattern)
    while i < n:
        m = _PATH_VAR_RE.match(pattern, i)
        if m:
            name = m.group(1) or m.group(2)
            if name in seen:
                out.append(f"(?P={name})")
            else:
                seen.add(name)
                out.append(f"(?P<{name}>[^/]+)")
            i = m.end()
            continue
        c = pattern[i]
        if c == "*":
            if pattern.startswith("**", i):
                out.append(f"(?P<_w{wild}>.*)")
                i += 2
            else:
                out.append(f"(?P<_w{wild}>[^/]*)")
                i += 1
            wild += 1
            continue
        if c == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("".join(out) + r"\Z")


def _match_path_pattern(regex: re.Pattern, rel: str):
    m = regex.match(rel)
    if m is None:
        return None
    caps = {k: v for k, v in m.groupdict().items() if not k.startswith("_w")}
    wilds = [m.group(f"_w{i}") for i in range(len(m.groupdict()) - len(caps))]
    return caps, wilds


def render_path(template: str, caps, wilds=()) -> str:
    rendered = _PATH_VAR_RE.sub(
        lambda m: caps.get(m.group(1) or m.group(2), m.group(0)), template)
    if wilds:
        it = iter(wilds)
        rendered = re.sub(r"\*\*|\*", lambda m: next(it, m.group(0)), rendered)
    return rendered


def _expand_braces(pattern: str):
    """Expand ``{a,b}`` alternations; raise ValueError when unbalanced."""
    depth = 0
    start = None
    for i, c in enumerate(pattern):
        if c == "{":
            if depth == 0:
                start = i
            depth += 1
        elif c == "}":
            if depth == 0:
                raise ValueError("unbalanced brace")
            depth -= 1
            if depth == 0:
                body = pattern[start + 1:i]
                alts, buf, d = [], [], 0
                for ch in body:
                    if ch == "{":
                        d += 1
                    elif ch == "}":
                        d -= 1
                    if ch == "," and d == 0:
                        alts.append("".join(buf))
                        buf = []
                    else:
                        buf.append(ch)
                alts.append("".join(buf))
                result = []
                for alt in alts:
                    for tail in _expand_braces(pattern[i + 1:]):
                        result.extend(_expand_braces(pattern[:start] + alt + tail)
                                      if "{" in alt else [pattern[:start] + alt + tail])
                return result
    if depth != 0:
        raise ValueError("unbalanced brace")
    return [pattern]


def compile_file_glob(pattern: str):
    """Return a list of regexes for a file glob; raise ValueError if invalid."""
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("empty pattern")
    regexes = []
    for alt in _expand_braces(pattern):
        depth = 0
        for c in alt:
            if c == "[":
                depth += 1
            elif c == "]" and depth:
                depth -= 1
        if depth:
            raise ValueError("unbalanced bracket")
        regexes.append(_glob_to_regex(alt))
    return regexes


def validate_file_rule(name, rule):
    rtype = rule.get("type")
    if rtype == "path_rename":
        for field in ("path_pattern", "new_path"):
            if not isinstance(rule.get(field), str) or not rule.get(field):
                return f"invalid rule '{name}': path_rename rule requires string field '{field}'"
    elif rtype == "content_rename":
        try:
            compile_file_glob(rule.get("file_pattern"))
        except ValueError:
            return f"invalid file pattern in rule '{name}': {rule.get('file_pattern')}"
        variables = rule.get("variables", {})
        if not isinstance(variables, Mapping) or not all(isinstance(v, str) for v in variables.values()):
            return f"invalid rule '{name}': 'variables' must map names to key paths"
        if not isinstance(rule.get("new_path"), str) or not rule.get("new_path"):
            return f"invalid rule '{name}': content_rename rule requires string field 'new_path'"
    elif rtype == "relocate_files":
        for field in ("source_pattern", "destination"):
            if not isinstance(rule.get(field), str) or not rule.get(field):
                return f"invalid rule '{name}': relocate_files rule requires string field '{field}'"
    return None


def _rule_targets(rule, cf, current: str):
    """Return the new relative path for ``cf`` (currently at ``current``)
    under ``rule``, or None when the rule does not apply."""
    rtype = rule.get("type")
    if rtype == "path_rename":
        res = _match_path_pattern(compile_path_pattern(rule["path_pattern"]), current)
        if res is None:
            return None
        return render_path(rule["new_path"], *res)
    if rtype == "content_rename":
        if not any(r.match(current) for r in compile_file_glob(rule["file_pattern"])):
            return None
        if not isinstance(cf.data, Mapping):
            return None
        values = {}
        for var, path in rule.get("variables", {}).items():
            found, val = get_path(cf.data, path)
            if not found or val is None:
                return None
            values[var] = _stringify(val)
        new = render_path(rule["new_path"], values)
        return posixpath.join(posixpath.dirname(current), new)
    if rtype == "relocate_files":
        res = _match_path_pattern(compile_path_pattern(rule["source_pattern"]), current)
        if res is None:
            return None
        dest = render_path(rule["destination"], *res)
        base = posixpath.basename(current)
        if dest.endswith("/") or not os.path.splitext(dest)[1].lower() in SUPPORTED_EXTENSIONS:
            return posixpath.join(dest, base)
        return dest
    return None


def plan_relocations(file_rules, files, all_paths):
    """Simulate file rules in order. Returns (moves, final) where moves is a
    list of (from, to) events and final maps id(cf) -> final rel path."""
    current = {id(cf): cf.rel for cf in files}
    existing = set(all_paths)
    moves = []
    for name, rule in file_rules:
        if rule.get("type") not in FILE_RULE_TYPES:
            continue
        planned = []
        for cf in sorted(files, key=lambda c: current[id(c)]):
            src = current[id(cf)]
            dest = _rule_targets(rule, cf, src)
            if dest is None:
                continue
            dest = _norm_rel(dest)
            if not dest or dest == src:
                continue
            planned.append((cf, src, dest))
        sources = {src for _, src, _ in planned}
        taken = set()
        for cf, src, dest in planned:
            if dest in taken or (dest in existing and dest not in sources):
                fail(f"destination already exists: {dest}")
            taken.add(dest)
        for cf, src, dest in planned:
            existing.discard(src)
        for cf, src, dest in planned:
            existing.add(dest)
            current[id(cf)] = dest
            moves.append((src, dest))
    return moves, current


def _set_directive(data, parts, value) -> None:
    cur = data
    for p in parts[:-1]:
        cur = cur[p]
    cur[parts[-1]] = value


def reference_updates(files, final, moved_map, cfg):
    """Yield (cf, new_rel) for files whose inheritance reference changed."""
    if not cfg:
        return []
    out = []
    for cf in files:
        new_rel = final[id(cf)]
        pattern = _inheritance_pattern(cfg, cf.rel)
        if pattern is None or not isinstance(cf.data, MutableMapping):
            continue
        parts = pattern.split(".")
        ref = _get_directive(cf.data, parts)
        if ref is None or os.path.isabs(ref):
            continue
        old_target = _norm_rel(posixpath.join(posixpath.dirname(cf.rel), ref))
        new_target = moved_map.get(old_target, old_target)
        if new_rel == cf.rel and new_target == old_target:
            continue
        new_ref = posixpath.relpath(new_target or ".", posixpath.dirname(new_rel) or ".")
        if _norm_rel(new_ref) == _norm_rel(ref):
            continue
        _set_directive(cf.data, parts, new_ref)
        out.append((cf, new_rel))
    return out


# ---------------------------------------------------------------------------
# Main logic
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Validation rules (scope: "validation")
# ---------------------------------------------------------------------------

VALIDATION_TYPES = ("require_keys", "validate_type", "validate_value", "unique_array_values")
VALUE_TYPES = ("string", "number", "boolean", "array", "object", "null")
CONSTRAINT_KEYS = ("enum", "min", "max", "pattern", "length_min", "length_max")


def is_validation_rule(rule) -> bool:
    return isinstance(rule, Mapping) and rule.get("scope") == "validation"


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def validate_validation_rule(name, rule):
    """Return an error message for a malformed validation rule, or None."""
    def bad(msg):
        return f"invalid rule '{name}': {msg}"
    rtype = rule.get("type")
    if rtype not in VALIDATION_TYPES:
        return bad(f"unknown validation rule type: {rtype}")
    if rtype == "require_keys":
        keys = rule.get("keys")
        if not isinstance(keys, list) or not all(isinstance(k, str) and k for k in keys):
            return bad("'keys' must be a list of non-empty strings")
    elif rtype in ("validate_type", "validate_value"):
        if not isinstance(rule.get("key"), str) or not rule.get("key"):
            return bad("'key' must be a non-empty string")
        if rtype == "validate_type":
            if rule.get("expected_type") not in VALUE_TYPES:
                return bad("'expected_type' must be one of: " + ", ".join(VALUE_TYPES))
        else:
            cons = rule.get("constraint")
            if not isinstance(cons, Mapping):
                return bad("'constraint' must be an object")
            if not any(c in cons for c in CONSTRAINT_KEYS):
                return bad("'constraint' must contain at least one of: " + ", ".join(CONSTRAINT_KEYS))
            if "enum" in cons and not isinstance(cons["enum"], list):
                return bad("'enum' must be a list")
            for c in ("min", "max"):
                if c in cons and not _is_number(cons[c]):
                    return bad(f"'{c}' must be a number")
            for c in ("length_min", "length_max"):
                if c in cons and not (isinstance(cons[c], int) and not isinstance(cons[c], bool)):
                    return bad(f"'{c}' must be an integer")
            if "pattern" in cons:
                if not isinstance(cons["pattern"], str):
                    return bad("'pattern' must be a regex string")
                try:
                    re.compile(cons["pattern"])
                except re.error as exc:
                    return bad(f"invalid regex in 'pattern': {exc}")
    else:
        if not isinstance(rule.get("array_path"), str) or not rule.get("array_path"):
            return bad("'array_path' must be a non-empty string")
        if not isinstance(rule.get("field"), str) or not rule.get("field"):
            return bad("'field' must be a non-empty string")
    return None


def _fmt_path(parts) -> str:
    out = ""
    for p in parts:
        if isinstance(p, int):
            out += f"[{p}]"
        else:
            out += ("." if out else "") + p
    return out


def resolve_values(data, path):
    """Return [(display_path, value)] for every location matching path."""
    tokens = parse_path(path)
    if not tokens:
        return []
    concrete = has_array_syntax(path)
    results = []

    def walk(node, toks, parts):
        head, rest = toks[0], toks[1:]
        for comp, key, _cap in _candidates(node, head, False):
            if isinstance(node, MutableSequence):
                np = parts + [int(key)]
            else:
                np = parts + [str(key)]
            child = node[key]
            if not rest:
                results.append((_fmt_path(np) if concrete else path, child))
            elif isinstance(child, (Mapping, MutableSequence)):
                walk(child, rest, np)

    walk(data, tokens, [])
    return results


def type_name(value) -> str:
    value = to_plain(value)
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if _is_number(value):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, (list, tuple)):
        return "array"
    if isinstance(value, Mapping):
        return "object"
    return "string"


def _fmt_value(value) -> str:
    value = to_plain(value)
    if isinstance(value, str):
        return f"'{value}'"
    return _stringify(value)


def _check_constraints(path, value, cons):
    errors = []
    plain = to_plain(value)
    shown = _fmt_value(plain)
    if "enum" in cons:
        allowed = [to_plain(v) for v in cons["enum"]]
        if not any(_strict_equal(plain, a) for a in allowed):
            listing = ", ".join(_stringify(a) for a in allowed)
            errors.append(f"value {shown} at key '{path}' not in allowed values: [{listing}]")
    for c in ("min", "max"):
        if c not in cons:
            continue
        bound = cons[c]
        if not _is_number(plain):
            errors.append(f"value {shown} at key '{path}' is not a number, cannot check {c}: {_stringify(bound)}")
        elif c == "min" and plain < bound:
            errors.append(f"value {shown} at key '{path}' is less than min: {_stringify(bound)}")
        elif c == "max" and plain > bound:
            errors.append(f"value {shown} at key '{path}' exceeds max: {_stringify(bound)}")
    if "pattern" in cons:
        if re.search(cons["pattern"], _stringify(plain)) is None:
            errors.append(f"value {shown} at key '{path}' does not match pattern: {cons['pattern']}")
    for c in ("length_min", "length_max"):
        if c not in cons:
            continue
        bound = cons[c]
        if not isinstance(plain, (str, list)):
            errors.append(f"value {shown} at key '{path}' has no length, cannot check {c}: {bound}")
            continue
        n = len(plain)
        if c == "length_min" and n < bound:
            errors.append(f"value at key '{path}' length {n} is less than min length: {bound}")
        elif c == "length_max" and n > bound:
            errors.append(f"value at key '{path}' length {n} exceeds max length: {bound}")
    return errors


def run_validation_rule(data, rule):
    """Return a list of error messages for one rule against one config."""
    rtype = rule.get("type")
    errors = []
    if rtype == "require_keys":
        for key in rule["keys"]:
            if not resolve_values(data, key):
                errors.append(f"missing required key: {key}")
    elif rtype == "validate_type":
        expected = rule["expected_type"]
        for path, value in resolve_values(data, rule["key"]):
            got = type_name(value)
            if got != expected:
                errors.append(f"expected type {expected} at key '{path}', got {got}")
    elif rtype == "validate_value":
        for path, value in resolve_values(data, rule["key"]):
            errors.extend(_check_constraints(path, value, rule["constraint"]))
    elif rtype == "unique_array_values":
        field = rule["field"]
        for path, arr in resolve_values(data, rule["array_path"]):
            if not isinstance(arr, MutableSequence) or not arr:
                continue
            seen, dups = [], []
            for elem in arr:
                found = resolve_values(elem, field) if isinstance(elem, (Mapping, MutableSequence)) else []
                if not found:
                    continue
                val = to_plain(found[0][1])
                if any(_strict_equal(val, s) for s in seen):
                    if not any(_strict_equal(val, d) for d in dups):
                        dups.append(val)
                else:
                    seen.append(val)
            if dups:
                listing = ", ".join(_stringify(d) for d in dups)
                errors.append(f"duplicate values for field '{field}' in array at '{path}': {listing}")
    return errors


def validate_configs(files, rules):
    """Return validation_failed events for all files and validation rules."""
    vrules = [(n, r) for n, r in rules if is_validation_rule(r)]
    events = []
    if not vrules:
        return events
    for cf in files:
        for name, rule in vrules:
            data = cf.data if isinstance(cf.data, Mapping) else {}
            for err in run_validation_rule(data, rule):
                events.append({"event": "validation_failed", "file": cf.rel, "rule": name, "error": err})
    return events


def discover_files(root: str):
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for fname in filenames:
            ext = os.path.splitext(fname)[1].lower()
            fmt = SUPPORTED_EXTENSIONS.get(ext)
            if fmt is None:
                continue
            full = os.path.join(dirpath, fname)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, root).replace(os.sep, "/")
            found.append((rel, full, fmt))
    found.sort(key=lambda t: t[0])
    return found


def apply_rules(cf: ConfigFile, rules):
    applied = []
    for name, rule in rules:
        if not isinstance(rule, Mapping):
            continue
        if is_file_rule(rule) or is_validation_rule(rule):
            continue
        rtype = rule.get("type")
        handler = RULE_HANDLERS.get(rtype)
        if handler is None:
            continue
        if rtype == "merge_data":
            pattern = rule.get("glob", "**/*")
            if not isinstance(pattern, str) or not glob_match(pattern, cf.rel):
                continue
        if not isinstance(cf.data, MutableMapping):
            continue
        before = fingerprint(cf.data)
        snapshot = copy.deepcopy(cf.data)
        try:
            handler(cf.data, rule)
            if cf.fmt == "ini":
                cf.data = normalize_ini(cf.data)
        except _Invalid:
            cf.data = snapshot
            continue
        except Exception:
            cf.data = snapshot
            continue
        if fingerprint(cf.data) != before:
            applied.append(name)
    return applied


def fail(msg: str) -> "None":
    print(f"Error: {msg}", file=sys.stderr)
    sys.exit(1)


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    inheritance_path = None
    positional = []
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--inheritance":
            if i + 1 >= len(argv):
                fail("usage: python migrate.py RULES_FILE TARGET_DIR [--inheritance FILE]")
            inheritance_path = argv[i + 1]
            i += 2
            continue
        if arg.startswith("--inheritance="):
            inheritance_path = arg.split("=", 1)[1]
            i += 1
            continue
        positional.append(arg)
        i += 1
    if len(positional) != 2:
        fail("usage: python migrate.py RULES_FILE TARGET_DIR [--inheritance FILE]")
    rules_path, target = positional

    if not os.path.isfile(rules_path):
        fail(f"rules file not found: {rules_path}")
    try:
        with open(rules_path, encoding="utf-8") as fh:
            rules_obj = json.load(fh)
    except (ValueError, UnicodeDecodeError) as exc:
        fail(f"invalid rules file {rules_path}: {exc}")
    except OSError as exc:
        fail(f"cannot read rules file {rules_path}: {exc}")
    if not isinstance(rules_obj, dict):
        fail(f"invalid rules file {rules_path}: expected a JSON object")

    if not os.path.isdir(target):
        fail(f"target directory not found: {target}")

    inheritance = None
    if inheritance_path is not None:
        inheritance = load_inheritance_config(inheritance_path)

    rules = sorted(rules_obj.items(), key=lambda kv: kv[0])
    for name, rule in rules:
        if is_file_rule(rule):
            err = validate_file_rule(name, rule)
            if err:
                fail(err)
            continue
        if is_validation_rule(rule):
            err = validate_validation_rule(name, rule)
            if err:
                fail(err)
            continue
        err = validate_rule(rule)
        if err:
            fail(f"invalid rule '{name}': {err}")
    file_rules = [(n, r) for n, r in rules if is_file_rule(r)]

    # Parse everything first so a broken file aborts before any write.
    files = []
    for rel, full, fmt in discover_files(target):
        display = os.path.join(target, rel)
        try:
            with open(full, encoding="utf-8") as fh:
                text = fh.read()
        except (OSError, UnicodeDecodeError):
            fail(f"failed to parse {display}")
        cf = ConfigFile(full, rel, fmt, text)
        try:
            LOADERS[fmt](cf)
        except ParseError:
            fail(f"failed to parse {display}")
        files.append(cf)

    # Resolve inheritance for every file before touching anything on disk so
    # that errors (e.g. circular dependencies) abort without partial writes.
    inherited = set()
    if inheritance:
        for cf in files:
            snapshot = copy.deepcopy(cf.data)
            try:
                # Keep the directive when files may move so that references
                # can be rewritten after relocation.
                changed = resolve_inheritance(cf.data, cf.path, inheritance,
                                              keep_directive=bool(file_rules))
                if changed and cf.fmt == "ini":
                    cf.data = normalize_ini(cf.data)
            except _Invalid:
                cf.data = snapshot
                changed = False
            if changed:
                inherited.add(cf.rel)

    # Validation phase: runs on merged configs, before any transformation.
    failures = validate_configs(files, rules)
    if failures:
        for ev in failures:
            print(json.dumps(ev), flush=True)
        return 1

    # Phase 2: content transformations (computed in memory first).
    content_updates = []
    for cf in files:
        applied = apply_rules(cf, rules)
        if not applied and cf.rel not in inherited:
            continue
        content_updates.append((cf, DUMPERS[cf.fmt](cf), applied))

    # Phase 3: plan relocations and validate collisions before any write.
    moves, final = [], {id(cf): cf.rel for cf in files}
    if file_rules:
        all_paths = []
        for dirpath, _dirs, fnames in os.walk(target):
            for fname in fnames:
                all_paths.append(os.path.relpath(os.path.join(dirpath, fname), target).replace(os.sep, "/"))
        moves, final = plan_relocations(file_rules, files, all_paths)

    for cf, new_text, applied in content_updates:
        if new_text != cf.text:
            with open(cf.path, "w", encoding="utf-8", newline="") as fh:
                fh.write(new_text)
        print(json.dumps({"event": "file_updated", "file": cf.rel, "rules_applied": applied}), flush=True)

    if not moves:
        return 0
    # Perform moves directly from original to final location.
    moved = [(cf, final[id(cf)]) for cf in files if final[id(cf)] != cf.rel]
    staged = []
    for cf, dest in moved:
        tmp = cf.path + ".__migrate_tmp__"
        os.replace(cf.path, tmp)
        staged.append((tmp, dest))
    for tmp, dest in staged:
        dest_full = os.path.join(target, *dest.split("/"))
        os.makedirs(os.path.dirname(dest_full) or target, exist_ok=True)
        os.replace(tmp, dest_full)
    _prune_empty_dirs(target, [os.path.dirname(cf.path) for cf, _ in moved])
    for src, dest in moves:
        print(json.dumps({"event": "file_relocated", "from": src, "to": dest}), flush=True)

    # Inheritance reference updates.
    moved_map = {cf.rel: dest for cf, dest in moved}
    for cf, new_rel in reference_updates(files, final, moved_map, inheritance):
        dest_full = os.path.join(target, *new_rel.split("/"))
        with open(dest_full, "w", encoding="utf-8", newline="") as fh:
            fh.write(DUMPERS[cf.fmt](cf))
        print(json.dumps({"event": "file_updated", "file": new_rel, "rules_applied": [],
                          "reason": "inheritance_reference_update"}), flush=True)
    return 0


def _prune_empty_dirs(root: str, dirs) -> None:
    root_real = os.path.realpath(root)
    for d in sorted(set(dirs), key=len, reverse=True):
        cur = d
        while os.path.realpath(cur) != root_real and cur.startswith(root):
            try:
                os.rmdir(cur)
            except OSError:
                break
            cur = os.path.dirname(cur)


if __name__ == "__main__":
    sys.exit(main())
