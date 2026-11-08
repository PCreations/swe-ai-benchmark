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


def apply_rename_key(data, rule) -> None:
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


def get_path(data, parts):
    """Return (found, value) for path components (supports list indices)."""
    cur = data
    for comp in parts:
        ok, key = _lookup_child(cur, comp)
        if not ok:
            return False, None
        cur = cur[key]
    return True, cur


def _resolve_slot(data, path):
    """Return (container, key) for an existing dotted path, or None."""
    parts = split_path(path)
    found, parent = get_path(data, parts[:-1])
    if not found:
        return None
    ok, key = _lookup_child(parent, parts[-1])
    if not ok:
        return None
    return parent, key


def _match_pattern(node, parts, captured, out):
    head, rest = parts[0], parts[1:]
    if head == "*" or _is_capture(head):
        candidates = list(_children(node))
    else:
        ok, key = _lookup_child(node, head)
        candidates = [(head, key)] if ok else []
    for comp, key in candidates:
        caps = captured
        if _is_capture(head):
            name = head[1:]
            if name in captured and captured[name] != comp:
                continue
            caps = dict(captured)
            caps[name] = comp
        if not rest:
            out.append((node, key, caps))
        else:
            child = node[key]
            if isinstance(child, (Mapping, MutableSequence)):
                _match_pattern(child, rest, caps, out)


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
    _match_pattern(data, split_path(rule["key_pattern"]), {}, matches)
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
    slot = _resolve_slot(data, rule.get("key", ""))
    if slot is None:
        return
    parent, key = slot
    if not isinstance(parent[key], str):
        return
    values = {}
    for name, path in rule["variables"].items():
        found, val = get_path(data, split_path(path))
        if not found:
            return
        values[name] = _stringify(val)
    result = _render(rule["template"], values)
    if result != str(parent[key]):
        parent[key] = result


def _strict_equal(a, b) -> bool:
    a, b = to_plain(a), to_plain(b)
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    if isinstance(a, str) != isinstance(b, str):
        return False
    return a == b


def apply_conditional_replace(data, rule) -> None:
    slot = _resolve_slot(data, rule.get("key", ""))
    if slot is None:
        return
    parent, key = slot
    current = parent[key]
    cond = rule["condition"]
    if "current_value_equals" in cond and not _strict_equal(current, cond["current_value_equals"]):
        return
    if "current_value_not_equals" in cond and _strict_equal(current, cond["current_value_not_equals"]):
        return
    if "current_value_matches" in cond:
        if re.search(cond["current_value_matches"], _stringify(current)) is None:
            return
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
# Main logic
# ---------------------------------------------------------------------------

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
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 2:
        fail("usage: python migrate.py RULES_FILE TARGET_DIR")
    rules_path, target = argv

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

    rules = sorted(rules_obj.items(), key=lambda kv: kv[0])
    for name, rule in rules:
        err = validate_rule(rule)
        if err:
            fail(f"invalid rule '{name}': {err}")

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

    for cf in files:
        applied = apply_rules(cf, rules)
        if not applied:
            continue
        new_text = DUMPERS[cf.fmt](cf)
        if new_text != cf.text:
            with open(cf.path, "w", encoding="utf-8", newline="") as fh:
                fh.write(new_text)
        print(json.dumps({"event": "file_updated", "file": cf.rel, "rules_applied": applied}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
