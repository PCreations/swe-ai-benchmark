#!/usr/bin/env python3
"""Apply transformation rules from a rules.json file to a tree of config files."""

import copy
import io
import json
import os
import re
import sys
from collections.abc import Mapping, MutableMapping

SUPPORTED = {
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".ini": "ini",
}


class ParseError(Exception):
    pass


# --------------------------------------------------------------------------- utils


def to_plain(obj):
    """Convert library-specific containers into plain Python data for comparison."""
    if isinstance(obj, Mapping):
        return {str(k): to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_plain(v) for v in obj]
    if hasattr(obj, "unwrap"):
        try:
            return obj.unwrap()
        except Exception:  # pragma: no cover
            return obj
    return obj


def typed(obj):
    """Plain data tagged with scalar types, so True/1/1.0 compare as different."""
    obj = to_plain(obj)
    if isinstance(obj, dict):
        return ("dict", tuple((k, typed(v)) for k, v in obj.items()))
    if isinstance(obj, list):
        return ("list", tuple(typed(v) for v in obj))
    for base in (bool, int, float, str):
        if isinstance(obj, base):
            return (base.__name__, base(obj))
    return (type(obj).__name__, obj)


def glob_to_regex(pattern):
    """Translate a Unix shell-style glob (with ``**`` support) into a regex.

    ``*`` and ``?`` do not cross ``/``; ``**/`` matches zero or more directories,
    and a bare ``**`` matches anything.
    """
    i, n = 0, len(pattern)
    out = []
    while i < n:
        c = pattern[i]
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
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
                out.append("\\[")
            else:
                stuff = pattern[i + 1:j]
                if stuff and stuff[0] in "!^":
                    stuff = "^" + stuff[1:]
                stuff = stuff.replace("\\", "\\\\")
                out.append("[" + stuff + "]")
                i = j
        elif c == "{":
            j = pattern.find("}", i + 1)
            if j < 0:
                out.append("\\{")
            else:
                alts = pattern[i + 1:j].split(",")
                out.append("(?:" + "|".join(glob_to_regex(a).pattern[4:-3] for a in alts) + ")")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("(?s:" + "".join(out) + r")\Z")


def validate_glob(pattern):
    """Return True if a file glob is well formed (balanced braces/brackets)."""
    depth = 0
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "{":
            depth += 1
            if depth > 1:
                return False
        elif c == "}":
            if depth == 0:
                return False
            depth -= 1
        elif c == "[":
            j = pattern.find("]", i + 2 if i + 1 < n and pattern[i + 1] == "]" else i + 1)
            if j < 0:
                return False
            i = j
        i += 1
    if depth != 0:
        return False
    try:
        glob_to_regex(pattern)
    except re.error:
        return False
    return True


def glob_match(rel_path, pattern):
    pattern = pattern.lstrip("/")
    if pattern.startswith("./"):
        pattern = pattern[2:]
    return glob_to_regex(pattern).match(rel_path) is not None


def split_path(key):
    return [p for p in str(key).split(".")]


def resolve_parent(data, parts):
    """Return the mapping containing the last path segment, or None."""
    node = data
    for p in parts[:-1]:
        if not isinstance(node, Mapping) or p not in node:
            return None
        node = node[p]
    if not isinstance(node, MutableMapping):
        return None
    return node


def rename_in_place(mapping, old, new):
    """Rename a key in a mapping, preserving its position where possible."""
    value = mapping[old]
    if hasattr(mapping, "insert") and not hasattr(mapping, "as_string"):
        # ruamel CommentedMap
        keys = list(mapping.keys())
        pos = keys.index(old)
        del mapping[old]
        if new in mapping:
            del mapping[new]
            keys = list(mapping.keys())
            pos = min(pos, len(keys))
        mapping.insert(pos, new, value)
        return
    items = list(mapping.items())
    for k, _ in items:
        del mapping[k]
    for k, v in items:
        if k == old:
            mapping[new] = v
        elif k == new:
            continue
        else:
            mapping[k] = v


# --------------------------------------------------------------------------- rules


def apply_replace(data, rule):
    if has_brackets(rule["key"]):
        locs = find_all(data, rule["key"])
        for node, idx, _ in locs:
            node[idx] = copy.deepcopy(rule.get("value"))
        return bool(locs)
    parts = split_path(rule["key"])
    parent = resolve_parent(data, parts)
    if parent is None or parts[-1] not in parent:
        return False
    parent[parts[-1]] = copy.deepcopy(rule.get("value"))
    return True


def apply_rename(data, rule):
    if has_brackets(rule["old_key"]) or has_brackets(rule["new_key"]):
        return apply_rename_tokens(data, rule)
    old_parts = split_path(rule["old_key"])
    new_parts = split_path(rule["new_key"])
    parent = resolve_parent(data, old_parts)
    if parent is None or old_parts[-1] not in parent:
        return False
    if old_parts == new_parts:
        return False
    if old_parts[:-1] == new_parts[:-1]:
        rename_in_place(parent, old_parts[-1], new_parts[-1])
        return True
    # Move into a different parent: create intermediate mappings as needed.
    value = parent[old_parts[-1]]
    node = data
    for p in new_parts[:-1]:
        if p not in node or not isinstance(node[p], MutableMapping):
            node[p] = {}
        node = node[p]
    del parent[old_parts[-1]]
    node[new_parts[-1]] = value
    return True


def apply_rename_tokens(data, rule):
    old_t = tokenize(rule["old_key"])
    new_t = tokenize(rule["new_key"])
    if old_t == new_t or len(old_t) != len(new_t) or old_t[:-1] != new_t[:-1]:
        return False
    if old_t[-1][0] != "key" or new_t[-1][0] != "key":
        return False
    out = []
    match_tokens(data, old_t, {}, out, literal=True)
    done = False
    for node, idx, _ in out:
        if isinstance(node, MutableMapping):
            rename_in_place(node, idx, new_t[-1][1])
            done = True
    return done


def deep_merge(target, src):
    for k, v in src.items():
        if isinstance(v, Mapping) and k in target and isinstance(target[k], MutableMapping):
            deep_merge(target[k], v)
        else:
            target[k] = copy.deepcopy(v)


def apply_merge(data, rule):
    src = rule.get("data") or {}
    if not isinstance(src, Mapping) or not isinstance(data, MutableMapping):
        return False
    deep_merge(data, src)
    return True


# ----------------------------------------------------------------- checkpoint 2

VAR_RE = re.compile(r"\$\{([^}]*)\}")
_MISSING = object()


def children(node):
    """Yield (component, value) pairs for mappings and sequences."""
    if isinstance(node, Mapping):
        for k in list(node.keys()):
            yield str(k), k, node[k]
    elif isinstance(node, list):
        for i in range(len(node)):
            yield str(i), i, node[i]


def lookup_child(node, comp):
    if isinstance(node, Mapping):
        if comp in node:
            return comp
        return _MISSING
    if isinstance(node, list):
        if re.fullmatch(r"\d+", comp) and int(comp) < len(node):
            return int(comp)
    return _MISSING


def get_path(data, key):
    """Return (container, index) for the key path, or None."""
    parts = split_path(key)
    node = data
    for p in parts[:-1]:
        idx = lookup_child(node, p)
        if idx is _MISSING:
            return None
        node = node[idx]
    idx = lookup_child(node, parts[-1])
    if idx is _MISSING:
        return None
    return node, idx


def match_pattern(node, parts, captures, out):
    if not parts:
        return
    head, rest = parts[0], parts[1:]
    if head == "*" or (head.startswith("$") and len(head) > 1):
        for comp, idx, child in children(node):
            caps = dict(captures)
            if head != "*":
                caps[head[1:]] = comp
            if rest:
                match_pattern(child, rest, caps, out)
            else:
                out.append((node, idx, caps))
    else:
        idx = lookup_child(node, head)
        if idx is _MISSING:
            return
        if rest:
            match_pattern(node[idx], rest, captures, out)
        else:
            out.append((node, idx, captures))


# ----------------------------------------------------------------- checkpoint 3: paths

_NUM_RE = re.compile(r"-?\d+(\.\d+)?([eE][-+]?\d+)?")


def has_brackets(key):
    return "[" in str(key)


def tokenize(key):
    """Split a key path into tokens: ("key", name) or ("br", content)."""
    key = str(key)
    tokens = []
    buf = ""
    depth = 0
    segments = []
    for ch in key:
        if ch == "[":
            depth += 1
        elif ch == "]" and depth:
            depth -= 1
        if ch == "." and depth == 0:
            segments.append(buf)
            buf = ""
        else:
            buf += ch
    segments.append(buf)
    for seg in segments:
        i = seg.find("[")
        if i < 0 or not seg.endswith("]"):
            tokens.append(("key", seg))
            continue
        name, rest = seg[:i], seg[i:]
        brackets = []
        ok = True
        while rest:
            if not rest.startswith("["):
                ok = False
                break
            j = rest.find("]")
            if j < 0:
                ok = False
                break
            brackets.append(rest[1:j])
            rest = rest[j + 1:]
        if not ok:
            tokens.append(("key", seg))
            continue
        if name:
            tokens.append(("key", name))
        tokens.extend(("br", b) for b in brackets)
    return tokens


def parse_filter_value(raw):
    if raw == "true":
        return True
    if raw == "false":
        return False
    if raw == "null":
        return None
    if _NUM_RE.fullmatch(raw):
        try:
            return int(raw)
        except ValueError:
            return float(raw)
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        return raw[1:-1]
    return raw


def filter_matches(element, content):
    if not isinstance(element, Mapping):
        return False
    for cond in content.split("&"):
        if "=" not in cond:
            return False
        k, raw = cond.split("=", 1)
        k = k.strip()
        raw = raw.strip()
        if k not in element:
            return False
        actual = element[k]
        expected = parse_filter_value(raw)
        if typed(actual) == typed(expected):
            continue
        plain = to_plain(actual)
        if isinstance(plain, str) and plain == raw:
            continue
        if isinstance(plain, (int, float)) and not isinstance(plain, bool) \
                and isinstance(expected, (int, float)) and not isinstance(expected, bool) \
                and plain == expected:
            continue
        return False
    return True


def bracket_children(node, content):
    """Yield (comp, idx, child) for list elements selected by a bracket token."""
    if not isinstance(node, list):
        return
    content = content.strip()
    if content == "*":
        for i in range(len(node)):
            yield str(i), i, node[i]
    elif re.fullmatch(r"-?\d+", content):
        i = int(content)
        if -len(node) <= i < len(node):
            i = i % len(node)
            yield str(i), i, node[i]
    elif content.startswith("?"):
        for i in range(len(node)):
            if filter_matches(node[i], content[1:]):
                yield str(i), i, node[i]


def match_tokens(node, tokens, captures, out, literal=False):
    """Collect (container, index, captures) for every location matching tokens."""
    if not tokens:
        return
    (kind, head), rest = tokens[0], tokens[1:]
    if kind == "br":
        options = list(bracket_children(node, head))
    elif not literal and (head == "*" or (head.startswith("$") and len(head) > 1)):
        options = list(children(node))
    else:
        idx = lookup_child(node, head)
        options = [] if idx is _MISSING else [(head, idx, node[idx])]
    for comp, idx, child in options:
        caps = captures
        if kind == "key" and not literal and head.startswith("$") and len(head) > 1:
            caps = dict(captures)
            caps[head[1:]] = comp
        if rest:
            match_tokens(child, rest, caps, out, literal)
        else:
            out.append((node, idx, caps))


def find_all(data, key, literal=True):
    out = []
    match_tokens(data, tokenize(key), {}, out, literal)
    return out


def substitute(template, variables):
    return VAR_RE.sub(lambda m: variables.get(m.group(1), m.group(0)), template)


def substitute_value(value, variables):
    if isinstance(value, str):
        return substitute(value, variables)
    if isinstance(value, Mapping):
        return {k: substitute_value(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute_value(v, variables) for v in value]
    return value


def scalar_str(value):
    return str(to_plain(value))


def apply_pattern(data, rule):
    matches = []
    match_tokens(data, tokenize(rule["key_pattern"]), {}, matches)
    for node, idx, caps in matches:
        node[idx] = substitute_value(copy.deepcopy(rule.get("value")), caps)
    return bool(matches)


def apply_template(data, rule):
    if "key" not in rule:
        return False
    targets = [(n, i) for n, i, _ in find_all(data, rule["key"]) if isinstance(to_plain(n[i]), str)]
    if not targets:
        return False
    values = {}
    for var, path in rule["variables"].items():
        locs = find_all(data, path)
        if not locs:
            return False
        node, idx, _ = locs[0]
        values[var] = scalar_str(node[idx])
    result = substitute(rule["template"], values)
    for node, idx in targets:
        node[idx] = result
    return True


CONDITIONS = ("current_value_equals", "current_value_not_equals", "current_value_matches")


def condition_holds(current, cond):
    if "current_value_equals" in cond and typed(current) != typed(cond["current_value_equals"]):
        return False
    if "current_value_not_equals" in cond and typed(current) == typed(cond["current_value_not_equals"]):
        return False
    if "current_value_matches" in cond:
        if re.search(str(cond["current_value_matches"]), scalar_str(current)) is None:
            return False
    return True


def apply_conditional(data, rule):
    if "key" not in rule:
        return False
    done = False
    for node, idx, _ in find_all(data, rule["key"]):
        if condition_holds(node[idx], rule["condition"]):
            node[idx] = copy.deepcopy(rule.get("value"))
            done = True
    return done


def validate_rule(name, rule):
    """Return an error message for an invalid rule, or None."""
    if not isinstance(rule, Mapping):
        return None
    t = rule.get("type")
    if t == "pattern_replace":
        if not isinstance(rule.get("key_pattern"), str):
            return "pattern_replace requires a 'key_pattern' string field"
    elif t == "template_string":
        if not isinstance(rule.get("template"), str):
            return "template_string requires a 'template' field containing a string"
        variables = rule.get("variables")
        if not isinstance(variables, Mapping):
            return "template_string requires a 'variables' object"
        for var, path in variables.items():
            if not isinstance(path, str):
                return f"template_string variable '{var}' must be a string key path"
    elif t == "conditional_replace":
        cond = rule.get("condition")
        if not isinstance(cond, Mapping) or not any(c in cond for c in CONDITIONS):
            return ("conditional_replace requires a 'condition' block with at least one of "
                    + ", ".join(CONDITIONS))
        if "current_value_matches" in cond:
            pat = cond["current_value_matches"]
            if not isinstance(pat, str):
                return "current_value_matches must be a regex string"
            try:
                re.compile(pat)
            except re.error as e:
                return f"invalid regex in current_value_matches: {e}"
    return None


RULES = {
    "replace_value": apply_replace,
    "rename_key": apply_rename,
    "merge_data": apply_merge,
    "pattern_replace": apply_pattern,
    "template_string": apply_template,
    "conditional_replace": apply_conditional,
}


# --------------------------------------------------------------------------- JSON


class JsonHandler:
    def load(self, text):
        try:
            data = json.loads(text)
        except ValueError as e:
            raise ParseError(str(e))
        return data, {"text": text}

    def dump(self, data, ctx):
        text = ctx["text"]
        indent = None
        m = re.search(r"\n([ \t]+)\S", text)
        if m:
            ws = m.group(1)
            indent = "\t" if ws.startswith("\t") else len(ws)
        out = json.dumps(data, indent=indent, ensure_ascii=False)
        if text.endswith("\n"):
            out += "\n"
        return out

    def normalize(self, data):
        return data


# --------------------------------------------------------------------------- YAML


class YamlHandler:
    def _yaml(self):
        from ruamel.yaml import YAML

        y = YAML(typ="rt")
        y.preserve_quotes = True
        y.width = 4096
        return y

    def load(self, text):
        y = self._yaml()
        try:
            data = y.load(text)
        except Exception as e:
            raise ParseError(str(e))
        if data is None:
            from ruamel.yaml.comments import CommentedMap

            data = CommentedMap()
        return data, {"yaml": y, "text": text}

    def dump(self, data, ctx):
        y = ctx["yaml"]
        text = ctx["text"]
        mapping, sequence, offset = detect_yaml_indent(text)
        y.indent(mapping=mapping, sequence=sequence, offset=offset)
        buf = io.StringIO()
        y.dump(data, buf)
        out = buf.getvalue()
        if text.startswith("---") and not out.startswith("---"):
            out = "---\n" + out
        return out

    def normalize(self, data):
        return data


def detect_yaml_indent(text):
    mapping = None
    seq_offset = None
    prev_indent = None
    prev_was_key = False
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("---"):
            continue
        ind = len(line) - len(line.lstrip(" "))
        if stripped.startswith("- "):
            if prev_was_key and prev_indent is not None and seq_offset is None:
                seq_offset = max(0, ind - prev_indent)
            prev_was_key = False
        else:
            if prev_was_key and prev_indent is not None and ind > prev_indent and mapping is None:
                mapping = ind - prev_indent
            prev_was_key = stripped.endswith(":")
        prev_indent = ind
    mapping = mapping or 2
    offset = seq_offset or 0
    sequence = mapping + offset if offset else mapping
    return mapping, sequence, offset


# --------------------------------------------------------------------------- TOML


class TomlHandler:
    def load(self, text):
        import tomlkit

        try:
            data = tomlkit.parse(text)
        except Exception as e:
            raise ParseError(str(e))
        return data, {}

    def dump(self, data, ctx):
        import tomlkit

        return tomlkit.dumps(data)

    def normalize(self, data):
        return data


# --------------------------------------------------------------------------- INI


def ini_str(value):
    if isinstance(value, str):
        return value
    return str(to_plain(value))


SECTION_RE = re.compile(r"^\s*\[([^\]]+)\]\s*$")
KEY_RE = re.compile(r"^(?P<key>[^=:\s][^=:]*?)(?P<sep>\s*[=:]\s*)(?P<val>.*)$")


class IniHandler:
    """Line-preserving INI reader/writer.

    Data model: {section: {key: value}}. Keys before any section header are
    not allowed (as in configparser); the DEFAULT section is treated as a
    normal section.
    """

    def load(self, text):
        import configparser

        cp = configparser.ConfigParser(interpolation=None, strict=True)
        cp.optionxform = str
        try:
            cp.read_string(text)
        except configparser.Error as e:
            raise ParseError(str(e))

        sections = []  # list of [name, header_line, entries, trailer]
        preamble = []
        current = None
        pending = []
        last_entry = None
        for line in text.splitlines():
            m = SECTION_RE.match(line)
            if m:
                if current is not None:
                    current[3].extend(pending)
                else:
                    preamble.extend(pending)
                pending = []
                current = [m.group(1).strip(), line, [], []]
                sections.append(current)
                last_entry = None
                continue
            stripped = line.strip()
            if current is None:
                pending.append(line)
                continue
            if not stripped or stripped[0] in "#;":
                pending.append(line)
                if not stripped:
                    last_entry = None
                continue
            if line[:1] in " \t" and last_entry is not None and not pending:
                last_entry["cont"].append(line)
                continue
            km = KEY_RE.match(line)
            if km:
                entry = {
                    "key": km.group("key").strip(),
                    "sep": km.group("sep"),
                    "prefix": pending,
                    "line": line,
                    "cont": [],
                }
            else:
                entry = {"key": stripped, "sep": None, "prefix": pending, "line": line, "cont": []}
            pending = []
            current[2].append(entry)
            last_entry = entry
        if current is not None:
            current[3].extend(pending)
        else:
            preamble.extend(pending)

        data = {}
        if cp.defaults():
            data["DEFAULT"] = dict(cp.defaults())
        for s in cp.sections():
            data[s] = {k: v for k, v in cp.items(s, raw=True) if k not in cp.defaults() or k in cp._sections[s]}
        ctx = {
            "sections": sections,
            "preamble": preamble,
            "orig": copy.deepcopy(data),
            "trailing_nl": text.endswith("\n"),
        }
        return data, ctx

    def normalize(self, data):
        for s, body in list(data.items()):
            if isinstance(body, Mapping):
                for k in list(body.keys()):
                    body[k] = ini_str(body[k])
            else:
                data.setdefault("DEFAULT", {})
                del data[s]
                data["DEFAULT"][s] = ini_str(body)
        return data

    def dump(self, data, ctx):
        orig = ctx["orig"]
        sections = {s[0]: s for s in ctx["sections"]}
        sep_default = " = "
        for s in ctx["sections"]:
            for e in s[2]:
                if e["sep"]:
                    sep_default = e["sep"]
                    break
            else:
                continue
            break

        lines = list(ctx["preamble"])
        for name, body in data.items():
            info = sections.get(name)
            if info is None:
                if lines and lines[-1].strip():
                    lines.append("")
                lines.append(f"[{name}]")
                for k, v in body.items():
                    lines.append(f"{k}{sep_default}{v}")
                continue
            lines.append(info[1])
            entries = {e["key"]: e for e in info[2]}
            local_seps = [e["sep"] for e in info[2] if e["sep"]]
            sec_sep = local_seps[0] if local_seps else sep_default
            orig_body = orig.get(name, {})
            for k, v in body.items():
                e = entries.get(k)
                if e is None:
                    lines.append(f"{k}{sec_sep}{v}")
                    continue
                lines.extend(e["prefix"])
                if orig_body.get(k) == v:
                    lines.append(e["line"])
                    lines.extend(e["cont"])
                else:
                    km = KEY_RE.match(e["line"])
                    key_text = km.group("key") if km else k
                    sep = e["sep"] or sep_default
                    vlines = str(v).split("\n")
                    lines.append(f"{key_text}{sep}{vlines[0]}")
                    lines.extend("    " + vl for vl in vlines[1:])
            # Keep comments attached to removed keys? Drop them along with the key.
            lines.extend(info[3])
        out = "\n".join(lines)
        if ctx["trailing_nl"] or not out:
            out += "\n"
        return out


HANDLERS = {
    "json": JsonHandler(),
    "yaml": YamlHandler(),
    "toml": TomlHandler(),
    "ini": IniHandler(),
}


# --------------------------------------------------------------------------- main


def error(msg):
    print(f"Error: {msg}", file=sys.stderr)
    sys.exit(1)


# Real paths of tool inputs (inheritance config) that are never configs to migrate.
EXCLUDED = set()


def find_files(target):
    found = []
    for root, dirs, files in os.walk(target):
        dirs.sort()
        for f in files:
            ext = os.path.splitext(f)[1].lower()
            if ext in SUPPORTED:
                full = os.path.join(root, f)
                if os.path.realpath(full) in EXCLUDED:
                    continue
                rel = os.path.relpath(full, target).replace(os.sep, "/")
                found.append((rel, full, SUPPORTED[ext]))
    found.sort(key=lambda t: t[0])
    return found


def find_all_files(target):
    found = []
    for root, dirs, files in os.walk(target):
        for f in files:
            full = os.path.join(root, f)
            if os.path.realpath(full) in EXCLUDED:
                continue
            found.append(os.path.relpath(full, target).replace(os.sep, "/"))
    return sorted(found)


INHERIT_EXT = {"yaml": "yaml", "yml": "yaml", "json": "json", "toml": "toml", "ini": "ini"}


def load_inheritance(path):
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except (ValueError, OSError, UnicodeDecodeError):
        error(f"invalid inheritance config: {path}")
    if not isinstance(cfg, dict):
        error(f"invalid inheritance config: {path}")
    patterns = {}
    for ext, spec in cfg.items():
        if not isinstance(spec, dict):
            error(f"invalid inheritance config: {path}")
        pattern = spec.get("pattern")
        if not isinstance(pattern, str) or not pattern.strip():
            error(f"invalid inheritance config: {path}")
        fmt = INHERIT_EXT.get(str(ext).lower().lstrip("."))
        if fmt is None:
            continue
        patterns.setdefault(fmt, pattern)
    return patterns


def directive_value(data, pattern):
    node = data
    for p in split_path(pattern):
        if not isinstance(node, Mapping) or p not in node:
            return None
        node = node[p]
    return node


def remove_directive(data, pattern):
    parts = split_path(pattern)
    chain = [data]
    node = data
    for p in parts[:-1]:
        node = node[p]
        chain.append(node)
    del chain[-1][parts[-1]]
    for i in range(len(parts) - 1, 0, -1):
        if len(chain[i]) == 0:
            del chain[i - 1][parts[i - 1]]
        else:
            break


def merge_parent(child, parent):
    """Fill in keys from parent that child lacks; child values win."""
    for k, v in parent.items():
        if k in child:
            if isinstance(child[k], MutableMapping) and isinstance(v, Mapping):
                merge_parent(child[k], v)
        else:
            child[k] = to_plain(v)


# Contents of config files as they were before this run; parents are always
# resolved against these, so a parent migrated earlier in the run is merged
# into its children in its original form.
ORIGINAL_TEXTS = {}

# When file relocation rules are present the inheritance directive is kept in
# resolved configs so the reference can be updated after files move.
KEEP_DIRECTIVE = [False]


TARGET_ROOT = [None]
# (config rel path, reference) -> parent rel path, computed before files move.
RESOLVED_REFS = {}


def find_parent(full, ref):
    """Locate the parent config named by ref for the config at full.

    Tried in order: relative to the referencing file's directory, then
    relative to the target root; each as given and, when ref has no
    extension, with the referencing file's extension added."""
    if not ref.strip():
        return None
    ext = os.path.splitext(full)[1]
    bases = [os.path.dirname(full)]
    if TARGET_ROOT[0] is not None and not os.path.isabs(ref):
        bases.append(TARGET_ROOT[0])
    names = [ref]
    if not os.path.splitext(ref)[1]:
        names.append(ref + ext)
    for base in bases:
        for name in names:
            cand = os.path.normpath(os.path.join(base, name.lstrip("/") if base is not bases[0] else name))
            if os.path.isfile(cand):
                return cand
    return None


def resolve_inheritance(data, full, fmt, name, patterns, chain, names, used=None):
    """Resolve the inheritance directive of data in place. Returns True if changed."""
    pattern = patterns.get(fmt)
    if pattern is None or not isinstance(data, MutableMapping):
        return False
    ref = directive_value(data, pattern)
    if not isinstance(ref, str):
        return False
    parent_full = find_parent(full, ref)
    if parent_full is None:
        return False
    key = os.path.realpath(parent_full)
    if key in chain:
        error("circular dependency detected: " + " -> ".join(names + [ref]))
    ext = os.path.splitext(parent_full)[1].lower()
    pfmt = SUPPORTED.get(ext, fmt)
    try:
        text = ORIGINAL_TEXTS.get(key)
        if text is None:
            with open(parent_full, encoding="utf-8") as f:
                text = f.read()
            ORIGINAL_TEXTS[key] = text
        pdata, _ = HANDLERS[pfmt].load(text)
    except (ParseError, UnicodeDecodeError, OSError):
        error(f"failed to parse parent config: {ref}")
    if not isinstance(pdata, Mapping):
        error(f"failed to parse parent config: {ref}")
    if used is not None:
        used.add(key)
    resolve_inheritance(pdata, parent_full, pfmt, ref, patterns, chain | {key}, names + [ref],
                        used)
    merge_parent(data, pdata)
    if directive_value(data, pattern) is not None and not KEEP_DIRECTIVE[0]:
        remove_directive(data, pattern)
    return True


# --------------------------------------------------------------------------- file relocation

FILE_RULE_TYPES = ("path_rename", "content_rename", "relocate_files")
PATH_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)|(\*\*)|(\*)")


def is_file_rule(rule):
    return isinstance(rule, Mapping) and rule.get("scope") == "file"


def compile_path_pattern(pattern):
    """Compile a checkpoint-2 style path pattern ($var, ${var}, *, **) to a regex.

    Returns (regex, wildcard_group_names)."""
    pattern = pattern.strip().lstrip("/")
    if pattern.startswith("./"):
        pattern = pattern[2:]
    out = []
    wild = []
    seen = set()
    pos = 0
    for m in PATH_VAR_RE.finditer(pattern):
        out.append(re.escape(pattern[pos:m.start()]))
        pos = m.end()
        var = m.group(1) or m.group(2)
        if var:
            if var in seen:
                out.append(f"(?P={var})")
            else:
                seen.add(var)
                out.append(f"(?P<{var}>[^/]+?)")
        elif m.group(3):
            g = f"_w{len(wild)}"
            wild.append(g)
            out.append(f"(?P<{g}>.*?)")
        else:
            g = f"_w{len(wild)}"
            wild.append(g)
            out.append(f"(?P<{g}>[^/]*?)")
    out.append(re.escape(pattern[pos:]))
    return re.compile("".join(out) + r"\Z"), wild


def fill_path_template(template, variables, wildcards):
    wild = iter(wildcards)

    def rep(m):
        var = m.group(1) or m.group(2)
        if var:
            return variables.get(var, m.group(0))
        return next(wild, m.group(0))

    return PATH_VAR_RE.sub(rep, template)


def clean_rel(path):
    path = path.replace("\\", "/")
    norm = os.path.normpath(path).replace(os.sep, "/")
    if norm in (".", "") or norm.startswith("../") or norm == ".." or os.path.isabs(norm):
        return None
    return norm


def validate_file_rule(name, rule):
    t = rule.get("type")
    if t == "path_rename":
        if not isinstance(rule.get("path_pattern"), str):
            return "path_rename requires a 'path_pattern' string field"
        if not isinstance(rule.get("new_path"), str):
            return "path_rename requires a 'new_path' string field"
        if not validate_glob(rule["path_pattern"]):
            error(f"invalid file pattern in rule '{name}': {rule['path_pattern']}")
        try:
            compile_path_pattern(rule["path_pattern"])
        except re.error:
            error(f"invalid file pattern in rule '{name}': {rule['path_pattern']}")
    elif t == "content_rename":
        fp = rule.get("file_pattern")
        if not isinstance(fp, str) or not validate_glob(fp):
            error(f"invalid file pattern in rule '{name}': {fp}")
        variables = rule.get("variables", {})
        if not isinstance(variables, Mapping) or not all(
                isinstance(v, str) for v in variables.values()):
            return "content_rename requires a 'variables' object of key paths"
        if not isinstance(rule.get("new_path"), str):
            return "content_rename requires a 'new_path' string field"
    elif t == "relocate_files":
        if not isinstance(rule.get("source_pattern"), str):
            return "relocate_files requires a 'source_pattern' string field"
        if not isinstance(rule.get("destination"), str):
            return "relocate_files requires a 'destination' string field"
        if not validate_glob(rule["source_pattern"]):
            error(f"invalid file pattern in rule '{name}': {rule['source_pattern']}")
        try:
            compile_path_pattern(rule["source_pattern"])
        except re.error:
            error(f"invalid file pattern in rule '{name}': {rule['source_pattern']}")
    return None


def content_value(data, key):
    node = data
    for p in split_path(key):
        idx = lookup_child(node, p)
        if idx is _MISSING:
            return _MISSING
        node = node[idx]
    if node is None or isinstance(node, (Mapping, list)):
        return _MISSING
    v = to_plain(node)
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def plan_rule_moves(rule, current, datas):
    """Return a list of (src, dst) for one rule over the current file paths."""
    t = rule.get("type")
    moves = []
    for path in sorted(current):
        dst = None
        if t == "path_rename":
            regex, wild = compile_path_pattern(rule["path_pattern"])
            m = regex.match(path)
            if not m:
                continue
            gd = m.groupdict()
            dst = fill_path_template(rule["new_path"],
                                     {k: v for k, v in gd.items() if not k.startswith("_w")},
                                     [gd[w] for w in wild])
        elif t == "relocate_files":
            regex, wild = compile_path_pattern(rule["source_pattern"])
            m = regex.match(path)
            if not m:
                continue
            gd = m.groupdict()
            dest = fill_path_template(rule["destination"],
                                      {k: v for k, v in gd.items() if not k.startswith("_w")},
                                      [gd[w] for w in wild])
            last = dest.rstrip("/").rsplit("/", 1)[-1]
            if dest.endswith("/") or not dest.strip() or \
                    os.path.splitext(last)[1].lower() not in SUPPORTED:
                dst = (dest.rstrip("/") + "/" if dest.strip().rstrip("/") else "") + \
                    path.rsplit("/", 1)[-1]
            else:
                dst = dest
        elif t == "content_rename":
            if not glob_match(path, rule["file_pattern"]):
                continue
            data = datas.get(path)
            if not isinstance(data, Mapping):
                continue
            values = {}
            missing = False
            for var, key in rule.get("variables", {}).items():
                v = content_value(data, key)
                if v is _MISSING:
                    missing = True
                    break
                values[var] = v
            if missing:
                continue
            new = substitute(rule["new_path"], values)
            d = path.rsplit("/", 1)[0] if "/" in path else ""
            dst = f"{d}/{new}" if d else new
        else:
            continue
        dst = clean_rel(dst)
        if dst is None or dst == path:
            continue
        moves.append((path, dst))
    return moves


def plan_relocations(file_rules, files, target):
    """files: dict original_rel -> data.  Returns (ordered moves, final mapping)."""
    location = {rel: rel for rel in files}          # original -> current
    all_moves = []
    for name, rule in file_rules:
        current = {loc: orig for orig, loc in location.items()}
        datas = {loc: files[orig] for loc, orig in current.items()}
        moves = plan_rule_moves(rule, current, datas)
        claimed = set()
        for src, dst in moves:
            occupied = dst in claimed or dst in current
            if not occupied and dst not in files:
                # untracked file (or directory) on disk; original locations of
                # tracked files that already moved away are free.
                if os.path.lexists(os.path.join(target, dst)):
                    occupied = True
            if occupied:
                error(f"destination already exists: {dst}")
            claimed.add(dst)
        for src, dst in moves:
            location[current[src]] = dst
        all_moves.extend(moves)
    return all_moves, location


def update_reference(data, pattern, old_rel, new_rel, location):
    """Rewrite the inheritance reference of a relocated config. Returns True if changed."""
    if not isinstance(data, MutableMapping):
        return False
    ref = directive_value(data, pattern)
    if not isinstance(ref, str) or not ref.strip():
        return False
    old_dir = os.path.dirname(old_rel)
    target_old = RESOLVED_REFS.get((old_rel, ref))
    if target_old is None:
        target_old = clean_rel(os.path.join(old_dir, ref))
    if target_old is None:
        return False  # reference points outside the target directory
    target_new = location.get(target_old, target_old)
    if target_new == target_old and os.path.dirname(old_rel) == os.path.dirname(new_rel):
        return False
    new_ref = os.path.relpath(target_new, os.path.dirname(new_rel) or ".").replace(os.sep, "/")
    if new_ref == ref:
        return False
    parts = split_path(pattern)
    node = data
    for p in parts[:-1]:
        node = node[p]
    node[parts[-1]] = new_ref
    return True


# --------------------------------------------------------------------------- validation

VALIDATION_TYPES = ("require_keys", "validate_type", "validate_value", "unique_array_values")
TYPE_NAMES = ("string", "number", "boolean", "array", "object", "null")


def is_validation_rule(rule):
    return isinstance(rule, Mapping) and rule.get("scope") == "validation"


def validate_validation_rule(name, rule):
    t = rule.get("type")
    if t not in VALIDATION_TYPES:
        return f"unknown validation rule type: {t}"
    if t == "require_keys":
        keys = rule.get("keys")
        if (not isinstance(keys, list) or not keys
                or not all(isinstance(k, str) and k for k in keys)):
            return "require_keys requires a 'keys' list of strings"
    elif t == "validate_type":
        if not isinstance(rule.get("key"), str):
            return "validate_type requires a 'key' string field"
        if rule.get("expected_type") not in TYPE_NAMES:
            return "validate_type 'expected_type' must be one of: " + ", ".join(TYPE_NAMES)
    elif t == "validate_value":
        if not isinstance(rule.get("key"), str):
            return "validate_value requires a 'key' string field"
        c = rule.get("constraint")
        if not isinstance(c, Mapping):
            return "validate_value requires a 'constraint' object"
        if "enum" in c and not isinstance(c["enum"], list):
            return "enum constraint must be a list"
        if "pattern" in c:
            if not isinstance(c["pattern"], str):
                return "pattern constraint must be a regex string"
            try:
                re.compile(c["pattern"])
            except re.error as e:
                return f"invalid regex in pattern constraint: {e}"
        for k in ("min", "max", "length_min", "length_max"):
            if k in c and (isinstance(c[k], bool) or not isinstance(c[k], (int, float))):
                return f"{k} constraint must be a number"
    elif t == "unique_array_values":
        if not isinstance(rule.get("array_path"), str) or not isinstance(rule.get("field"), str):
            return "unique_array_values requires 'array_path' and 'field' string fields"
    return None


def locate(data, key):
    """Return [(concrete_path, value)] for every location matching key."""
    out = []

    def walk(node, tokens, path):
        if not tokens:
            out.append((path, node))
            return
        (kind, head), rest = tokens[0], tokens[1:]
        if kind == "br":
            for comp, idx, child in bracket_children(node, head):
                walk(child, rest, f"{path}[{comp}]")
            return
        if head == "*":
            options = [(c, child) for c, idx, child in children(node)]
        else:
            idx = lookup_child(node, head)
            options = [] if idx is _MISSING else [(head, node[idx])]
        for comp, child in options:
            walk(child, rest, f"{path}.{comp}" if path else comp)

    walk(data, tokenize(key), "")
    return out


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
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, str):
        return value
    return json.dumps(value, default=str)


def fmt_value(value):
    if isinstance(value, str):
        return f"'{value}'"
    return fmt_scalar(value)


def as_number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str) and _NUM_RE.fullmatch(value.strip()):
        try:
            return int(value.strip())
        except ValueError:
            return float(value.strip())
    return None


def check_value(path, value, c):
    errors = []
    v = fmt_value(value)
    if "enum" in c:
        if not any(typed(value) == typed(e) for e in c["enum"]):
            allowed = ", ".join(fmt_scalar(e) for e in c["enum"])
            errors.append(f"value {v} at key '{path}' not in allowed values: [{allowed}]")
    if "min" in c or "max" in c:
        num = as_number(value)
        if num is None:
            errors.append(f"value {v} at key '{path}' is not a number")
        else:
            if "min" in c and num < c["min"]:
                errors.append(f"value {v} at key '{path}' is less than min: {fmt_scalar(c['min'])}")
            if "max" in c and num > c["max"]:
                errors.append(f"value {v} at key '{path}' exceeds max: {fmt_scalar(c['max'])}")
    if "pattern" in c:
        s = fmt_scalar(value)
        if re.search(c["pattern"], s) is None:
            errors.append(f"value '{s}' at key '{path}' does not match pattern: {c['pattern']}")
    if "length_min" in c or "length_max" in c:
        if isinstance(value, (str, list)):
            n = len(value)
            if "length_min" in c and n < c["length_min"]:
                errors.append(f"value at key '{path}' length {n} is less than min length: "
                              f"{fmt_scalar(c['length_min'])}")
            if "length_max" in c and n > c["length_max"]:
                errors.append(f"value at key '{path}' length {n} is greater than max length: "
                              f"{fmt_scalar(c['length_max'])}")
    return errors


def run_validation(data, rule):
    """Return a list of error messages for one rule against one (plain) config."""
    t = rule.get("type")
    errors = []
    if t == "require_keys":
        for key in rule["keys"]:
            if not locate(data, key):
                errors.append(f"missing required key: {key}")
    elif t == "validate_type":
        expected = rule["expected_type"]
        for path, value in locate(data, rule["key"]):
            got = type_name(value)
            if got != expected:
                errors.append(f"expected type {expected} at key '{path}', got {got}")
    elif t == "validate_value":
        for path, value in locate(data, rule["key"]):
            errors.extend(check_value(path, value, rule["constraint"]))
    elif t == "unique_array_values":
        field = rule["field"]
        for path, arr in locate(data, rule["array_path"]):
            if not isinstance(arr, list) or not arr:
                continue
            seen, dups = set(), []
            for el in arr:
                found = locate(el, field)
                if not found:
                    continue
                val = found[0][1]
                k = typed(val)
                if k in seen:
                    if k not in [typed(d) for d in dups]:
                        dups.append(val)
                else:
                    seen.add(k)
            if dups:
                errors.append(f"duplicate values for field '{field}' in array at '{path}': "
                              + ", ".join(fmt_scalar(d) for d in dups))
    return errors


def main(argv):
    argv = list(argv)
    inheritance_path = None
    positional = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--inheritance":
            if i + 1 >= len(argv):
                print("Usage: python migrate.py RULES_FILE TARGET_DIR [--inheritance FILE]",
                      file=sys.stderr)
                sys.exit(1)
            inheritance_path = argv[i + 1]
            i += 2
            continue
        if a.startswith("--inheritance="):
            inheritance_path = a.split("=", 1)[1]
            i += 1
            continue
        positional.append(a)
        i += 1
    if len(positional) != 2:
        print("Usage: python migrate.py RULES_FILE TARGET_DIR [--inheritance FILE]",
              file=sys.stderr)
        sys.exit(1)
    rules_path, target = positional

    if not os.path.isfile(rules_path):
        error(f"rules file not found: {rules_path}")
    try:
        with open(rules_path, encoding="utf-8") as f:
            rules = json.load(f)
    except (ValueError, OSError):
        error(f"invalid rules file: {rules_path}")
    if not isinstance(rules, dict):
        error(f"invalid rules file: {rules_path}")
    if not os.path.isdir(target):
        error(f"target directory not found: {target}")

    TARGET_ROOT[0] = os.path.normpath(target)
    patterns = load_inheritance(inheritance_path) if inheritance_path is not None else {}
    if inheritance_path is not None:
        EXCLUDED.add(os.path.realpath(inheritance_path))

    ordered = sorted(rules.items(), key=lambda kv: kv[0])
    for name, rule in ordered:
        if is_validation_rule(rule):
            problem = validate_validation_rule(name, rule)
        elif isinstance(rule, Mapping) and rule.get("type") in VALIDATION_TYPES:
            problem = "validation rules require scope: \"validation\""
        elif is_file_rule(rule):
            problem = validate_file_rule(name, rule)
        else:
            problem = validate_rule(name, rule)
        if problem:
            error(f"invalid rule '{name}': {problem}")

    ordered = sorted(rules.items(), key=lambda kv: kv[0])
    file_rules = [(n, r) for n, r in ordered if is_file_rule(r)]
    validation_rules = [(n, r) for n, r in ordered if is_validation_rule(r)]
    ordered = [(n, r) for n, r in ordered
               if not is_file_rule(r) and not is_validation_rule(r)]
    KEEP_DIRECTIVE[0] = bool(file_rules)

    # Parse everything first so a broken file aborts before any writes.
    parsed = []
    for rel, full, fmt in find_files(target):
        display = os.path.join(target, rel)
        handler = HANDLERS[fmt]
        try:
            with open(full, encoding="utf-8") as f:
                text = f.read()
            data, ctx = handler.load(text)
        except (ParseError, UnicodeDecodeError, OSError):
            error(f"failed to parse {display}")
        ORIGINAL_TEXTS[os.path.realpath(full)] = text
        parsed.append((rel, full, fmt, handler, data, ctx))

    # Dry run of inheritance resolution so circular dependencies and broken
    # parents abort before any file is written.
    # Every config that is (directly or transitively) an inheritance parent of
    # another config is a base: consumed for merging, never migrated itself.
    all_parents = set()
    for rel, full, fmt, handler, data, ctx in parsed:
        if isinstance(data, MutableMapping):
            resolve_inheritance(copy.deepcopy(data), full, fmt, rel, patterns,
                                {os.path.realpath(full)}, [rel], all_parents)

    # Validation phase: runs on merged configs, before any transformation.
    if validation_rules:
        failures = []
        for rel, full, fmt, handler, data, ctx in parsed:
            if not isinstance(data, MutableMapping):
                continue
            # Inheritance bases are consumed for merging, never migrated:
            # they are validated only through their children's merged configs.
            if os.path.realpath(full) in all_parents:
                continue
            merged = copy.deepcopy(data)
            resolve_inheritance(merged, full, fmt, rel, patterns,
                                {os.path.realpath(full)}, [rel], set())
            merged = to_plain(merged)
            for name, rule in validation_rules:
                for msg in run_validation(merged, rule):
                    failures.append({"event": "validation_failed", "file": rel,
                                     "rule": name, "error": msg})
        if failures:
            for ev in failures:
                print(json.dumps(ev), flush=True)
            sys.exit(1)

    # Files are processed one at a time in sorted order.  Parents are
    # resolved from their pre-run contents (even if migrated earlier); a file already consumed as a parent of an earlier
    # child is a base and is not migrated itself.
    used_parents = set(all_parents)
    pending = []
    final = {}
    for rel, full, fmt, handler, data, ctx in parsed:
        applied = []
        if not isinstance(data, MutableMapping):
            continue
        if os.path.realpath(full) in used_parents:
            continue
        original = copy.deepcopy(data)
        inherited = False
        before = typed(data)
        if resolve_inheritance(data, full, fmt, rel, patterns,
                               {os.path.realpath(full)}, [rel], used_parents):
            handler.normalize(data)
            inherited = typed(data) != before
        for name, rule in ordered:
            if not isinstance(rule, Mapping):
                continue
            fn = RULES.get(rule.get("type"))
            if fn is None:
                continue
            if rule.get("type") == "merge_data":
                pattern = rule.get("glob", "**")
                if not glob_match(rel, str(pattern)):
                    continue
            before = typed(data)
            if fn(data, rule):
                handler.normalize(data)
                if typed(data) != before:
                    applied.append(name)
        if applied or inherited:
            # With file relocation rules present, a change coming only from
            # inheritance resolution is written but not reported (spec Example 5).
            event = {"event": "file_updated", "file": rel, "rules_applied": applied}
            if not applied and file_rules:
                # Not reported and not rewritten: the file keeps its own
                # content; only its inheritance reference may be updated.
                final[rel] = original
                continue
            pending.append((full, handler.dump(data, ctx), event))

    # Plan every relocation (and detect collisions) before writing anything.
    moves, location = [], {}
    if file_rules:
        files = {rel: None for rel in find_all_files(target)}
        files.update({rel: final.get(rel, data) for rel, full, fmt, handler, data, ctx in parsed})
        moves, location = plan_relocations(file_rules, files, target)

    for rel, full, fmt, handler, data, ctx in parsed:
        pattern = (patterns or {f: "extends" for f in HANDLERS}).get(fmt)
        ref = directive_value(final.get(rel, data), pattern) if pattern else None
        if isinstance(ref, str):
            found = find_parent(full, ref)
            if found is not None:
                prel = clean_rel(os.path.relpath(found, target))
                if prel is not None:
                    RESOLVED_REFS[(rel, ref)] = prel

    for full, out, event in pending:
        with open(full, "w", encoding="utf-8", newline="") as f:
            f.write(out)
        if event is not None:
            print(json.dumps(event), flush=True)

    if not moves:
        return

    vacated = set()
    for src, dst in moves:
        src_full = os.path.join(target, src)
        dst_full = os.path.join(target, dst)
        os.makedirs(os.path.dirname(dst_full) or target, exist_ok=True)
        os.rename(src_full, dst_full)
        vacated.add(os.path.dirname(src_full))
        print(json.dumps({"event": "file_relocated", "from": src, "to": dst}), flush=True)
    remove_empty_dirs(vacated, target)

    ref_patterns = patterns or {fmt: "extends" for fmt in HANDLERS}
    updates = []
    for rel, full, fmt, handler, data, ctx in parsed:
        data = final.get(rel, data)
        pattern = ref_patterns.get(fmt)
        if pattern is None:
            continue
        new_rel = location.get(rel, rel)
        if update_reference(data, pattern, rel, new_rel, location):
            handler.normalize(data)
            updates.append((new_rel, handler.dump(data, ctx)))
    for new_rel, out in sorted(updates, key=lambda t: t[0]):
        with open(os.path.join(target, new_rel), "w", encoding="utf-8", newline="") as f:
            f.write(out)
        print(json.dumps({"event": "file_updated", "file": new_rel, "rules_applied": [],
                          "reason": "inheritance_reference_update"}), flush=True)


def remove_empty_dirs(dirs, target):
    root = os.path.realpath(target)
    for d in sorted(dirs, key=len, reverse=True):
        cur = d
        while os.path.realpath(cur) != root and os.path.realpath(cur).startswith(root + os.sep):
            try:
                os.rmdir(cur)
            except OSError:
                break
            cur = os.path.dirname(cur)

if __name__ == "__main__":
    main(sys.argv[1:])
