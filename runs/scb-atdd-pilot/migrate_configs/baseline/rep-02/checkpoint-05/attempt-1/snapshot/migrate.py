#!/usr/bin/env python3
"""Apply transformation rules to a directory tree of config files."""
import configparser
import copy
import io
import json
import os
import re
import sys

from ruamel.yaml import YAML
import tomlkit
from tomlkit.items import Table as TomlTable, AoT as TomlAoT

EXTENSIONS = {
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".ini": "ini",
}


class ParseError(Exception):
    pass


def fail(msg):
    sys.stderr.write("Error: %s\n" % msg)
    sys.exit(1)


# --------------------------------------------------------------------------
# Glob matching
# --------------------------------------------------------------------------

def glob_to_regex(pattern):
    i, n = 0, len(pattern)
    out = []
    while i < n:
        c = pattern[i]
        if c == "*":
            if pattern[i:i + 2] == "**":
                j = i + 2
                at_start = i == 0 or pattern[i - 1] == "/"
                if at_start and j < n and pattern[j] == "/":
                    out.append("(?:.*/)?")
                    i = j + 1
                    continue
                out.append(".*")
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
                stuff = pattern[i + 1:j]
                if stuff and stuff[0] in "!^":
                    stuff = "^" + stuff[1:]
                stuff = stuff.replace("\\", "\\\\")
                out.append("[" + stuff + "]")
                i = j
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + "$")


def glob_match(pattern, path):
    pattern = pattern.replace("\\", "/")
    while pattern.startswith("./"):
        pattern = pattern[2:]
    return glob_to_regex(pattern).match(path) is not None


# --------------------------------------------------------------------------
# Generic tree helpers (work on dict, CommentedMap, tomlkit containers)
# --------------------------------------------------------------------------

def is_map(obj):
    return hasattr(obj, "keys") and hasattr(obj, "__getitem__") and \
        hasattr(obj, "__setitem__") and not isinstance(obj, (str, bytes))


def to_plain(obj):
    if is_map(obj):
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
    return obj


def values_equal(a, b):
    a, b = to_plain(a), to_plain(b)
    return _strict_eq(a, b)


def _strict_eq(a, b):
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_strict_eq(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_strict_eq(x, y) for x, y in zip(a, b))
    return type(a) is type(b) and a == b


def resolve_parent(root, path):
    """Return (parent_container, last_key) or (None, None) if not found."""
    parts = path.split(".")
    cur = root
    for p in parts[:-1]:
        if not is_map(cur) or p not in cur:
            return None, None
        cur = cur[p]
    if not is_map(cur):
        return None, None
    return cur, parts[-1]


def ensure_parent(root, path):
    parts = path.split(".")
    cur = root
    for p in parts[:-1]:
        if not is_map(cur):
            return None, None
        if p not in cur:
            cur[p] = {}
            cur = cur[p]
        else:
            cur = cur[p]
    if not is_map(cur):
        return None, None
    return cur, parts[-1]


def rename_in_place(container, old, new, value):
    """Rename key `old` to `new` in container, preserving position."""
    if hasattr(container, "insert") and not isinstance(container, (TomlTable,)) \
            and not isinstance(container, tomlkit.TOMLDocument):
        # ruamel CommentedMap
        keys = list(container.keys())
        pos = keys.index(old)
        del container[old]
        if new in container:
            del container[new]
            keys = list(container.keys())
            pos = min(pos, len(keys))
        container.insert(pos, new, value)
        return
    is_toml = isinstance(container, (TomlTable, tomlkit.TOMLDocument))
    if is_toml and not isinstance(value, (TomlTable, TomlAoT)) and new not in container:
        try:
            inner = container.value if isinstance(container, TomlTable) else container
            inner._replace(old, new, container[old])
            return
        except Exception:
            pass
    # Generic: rebuild ordering after the renamed key.
    keys = list(container.keys())
    idx = keys.index(old)
    tail = [(k, container[k]) for k in keys[idx + 1:] if k != new]
    if is_toml:
        tail = [(k, to_plain(v) if False else v) for k, v in tail]
    for k in keys[idx:]:
        if k in container:
            del container[k]
    container[new] = value
    for k, v in tail:
        container[k] = v


def apply_replace(root, rule):
    key = rule.get("key")
    if not isinstance(key, str):
        return False
    parent, last = resolve_parent(root, key)
    if parent is None or last not in parent:
        return False
    value = rule.get("value")
    if values_equal(parent[last], value):
        return False
    parent[last] = copy.deepcopy(value)
    return True


def apply_rename(root, rule):
    old_key, new_key = rule.get("old_key"), rule.get("new_key")
    if not isinstance(old_key, str) or not isinstance(new_key, str):
        return False
    if old_key == new_key:
        return False
    parent, last = resolve_parent(root, old_key)
    if parent is None or last not in parent:
        return False
    old_parts, new_parts = old_key.split("."), new_key.split(".")
    if old_parts[:-1] == new_parts[:-1]:
        rename_in_place(parent, last, new_parts[-1], parent[last])
        return True
    # Moving across parents.
    value = parent[last]
    if isinstance(value, (TomlTable,)):
        value = to_plain(value)
    del parent[last]
    nparent, nlast = ensure_parent(root, new_key)
    if nparent is None:
        # Cannot place; restore.
        parent[last] = value
        return False
    nparent[nlast] = value
    return True


def deep_merge(target, data):
    changed = False
    for k, v in data.items():
        if k in target and is_map(target[k]) and isinstance(v, dict):
            if deep_merge(target[k], v):
                changed = True
        else:
            if k in target and values_equal(target[k], v):
                continue
            target[k] = copy.deepcopy(v)
            changed = True
    return changed


def apply_merge(root, rule, relpath):
    pattern = rule.get("glob")
    if isinstance(pattern, str) and not glob_match(pattern, relpath):
        return False
    data = rule.get("data")
    if not isinstance(data, dict) or not is_map(root):
        return False
    return deep_merge(root, data)


# --------------------------------------------------------------------------
# Format handlers
# --------------------------------------------------------------------------

def detect_json_indent(text):
    for line in text.splitlines()[1:]:
        m = re.match(r"^([ \t]+)\S", line)
        if m:
            ws = m.group(1)
            if ws[0] == "\t":
                return "\t"
            return len(ws)
    return None


class JsonHandler:
    def load(self, text):
        try:
            return json.loads(text)
        except Exception as e:
            raise ParseError(str(e))

    def dump(self, data, original):
        stripped = original.strip()
        if "\n" not in stripped:
            out = json.dumps(data, ensure_ascii=False)
        else:
            indent = detect_json_indent(original)
            if indent is None:
                indent = 2
            out = json.dumps(data, indent=indent, ensure_ascii=False)
        if original.endswith("\n"):
            out += "\n"
        return out


def detect_yaml_indents(text):
    map_indent = None
    seq_indent = None
    seq_offset = None
    lines = text.splitlines()
    for i, line in enumerate(lines):
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        m = re.match(r"^(\s*)[^\s#-][^:]*:\s*(#.*)?$", line)
        if not m:
            continue
        base = len(m.group(1))
        # find next non-empty line
        for nxt in lines[i + 1:]:
            ns = nxt.strip()
            if not ns or ns.startswith("#"):
                continue
            nind = len(nxt) - len(nxt.lstrip(" "))
            if ns.startswith("- "):
                if seq_indent is None and nind >= base:
                    off = nind - base
                    seq_offset = off
                    rest = ns[2:]
                    extra = len(rest) - len(rest.lstrip(" "))
                    seq_indent = off + 2 + extra
            elif nind > base and map_indent is None:
                map_indent = nind - base
            break
        if map_indent is not None and seq_indent is not None:
            break
    if map_indent is None:
        map_indent = 2
    if seq_indent is None:
        seq_indent, seq_offset = map_indent, 0
    if seq_indent < seq_offset + 2:
        seq_indent = seq_offset + 2
    return map_indent, seq_indent, seq_offset


class YamlHandler:
    def _yaml(self, text=""):
        y = YAML(typ="rt")
        y.preserve_quotes = True
        y.width = 4096
        m, s, o = detect_yaml_indents(text)
        y.indent(mapping=m, sequence=s, offset=o)
        return y

    def load(self, text):
        try:
            data = self._yaml(text).load(text)
        except Exception as e:
            raise ParseError(str(e))
        if data is None:
            from ruamel.yaml.comments import CommentedMap
            data = CommentedMap()
        return data

    def dump(self, data, original):
        buf = io.StringIO()
        self._yaml(original).dump(data, buf)
        out = buf.getvalue()
        if original.startswith("---") and not out.startswith("---"):
            out = "---\n" + out
        return out


class TomlHandler:
    def load(self, text):
        try:
            return tomlkit.parse(text)
        except Exception as e:
            raise ParseError(str(e))

    def dump(self, data, original):
        return tomlkit.dumps(data)


def ini_str(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


class IniDoc(dict):
    """Ordered section -> {key: value} mapping plus the original text."""


SECTION_RE = re.compile(r"^\s*\[(?P<name>[^\]]+)\]")
KEY_RE = re.compile(r"^(?P<indent>\s*)(?P<key>[^=:\s;#][^=:]*?)(?P<sep>\s*[=:]\s*)(?P<val>.*)$")
KEY_NOVAL_RE = re.compile(r"^(?P<indent>\s*)(?P<key>[^=:\s;#][^=:]*?)\s*$")


class IniHandler:
    def load(self, text):
        cp = configparser.ConfigParser(interpolation=None, strict=False,
                                       allow_no_value=True,
                                       default_section="\x00__none__")
        cp.optionxform = str
        try:
            cp.read_string(text)
        except Exception as e:
            raise ParseError(str(e))
        doc = {}
        for sec in cp.sections():
            doc[sec] = {}
            for k in cp[sec]:
                v = cp[sec].get(k)
                doc[sec][k] = v
        return doc

    def _format_value(self, v):
        return ini_str(v)

    def dump(self, data, original):
        # Parse original into blocks: preamble + sections with lines.
        lines = original.splitlines(keepends=True)
        if lines and not lines[-1].endswith(("\n", "\r")):
            lines[-1] += "\n"
            trailing_nl = False
        else:
            trailing_nl = True
        preamble = []
        sections = []  # list of [name, header_line, body_lines]
        cur = None
        for line in lines:
            m = SECTION_RE.match(line)
            if m:
                cur = [m.group("name").strip(), line, []]
                sections.append(cur)
            elif cur is None:
                preamble.append(line)
            else:
                cur[2].append(line)

        out = list(preamble)
        orig_names = [s[0] for s in sections]
        new_names = [n for n in data.keys()]
        # Map original sections to new sections positionally (handles renames).
        emitted = set()
        new_iter_idx = 0
        for idx, (name, header, body) in enumerate(sections):
            if name in data:
                target = name
            else:
                # renamed section: take the next new name not in originals
                target = None
                while new_iter_idx < len(new_names):
                    cand = new_names[new_iter_idx]
                    new_iter_idx += 1
                    if cand not in orig_names and cand not in emitted:
                        target = cand
                        break
                if target is None:
                    continue
                header = header.replace("[" + name + "]", "[" + target + "]", 1)
            if target in emitted:
                continue
            emitted.add(target)
            out.append(header)
            out.extend(self._render_body(body, data[target]))
        for name in new_names:
            if name in emitted:
                continue
            sec = data[name]
            if out and out[-1].strip() != "":
                out.append("\n")
            out.append("[%s]\n" % name)
            if is_map(sec):
                for k, v in sec.items():
                    out.append(self._kv_line(k, v))
        text = "".join(out)
        if not trailing_nl and text.endswith("\n"):
            text = text[:-1]
        return text

    def _kv_line(self, k, v, indent="", sep=" = "):
        if v is None:
            return "%s%s\n" % (indent, k)
        return "%s%s%s%s\n" % (indent, k, sep, ini_str(v))

    def _render_body(self, body, sec):
        if not is_map(sec):
            sec = {}
        new_keys = list(sec.keys())
        result = []
        key_idx = 0
        last_key_pos = None
        default_sep = " = "
        prev_was_key = False
        for line in body:
            m = KEY_RE.match(line)
            m2 = None if m else KEY_NOVAL_RE.match(line)
            stripped = line.strip()
            is_comment = stripped.startswith(("#", ";"))
            if (m or m2) and not is_comment:
                mm = m or m2
                okey = mm.group("key").strip()
                oval = m.group("val").strip() if m else None
                if m:
                    default_sep = m.group("sep")
                if key_idx < len(new_keys):
                    nk = new_keys[key_idx]
                    key_idx += 1
                    nv = sec[nk]
                    if nk == okey and (ini_str(nv) == oval if nv is not None else oval is None):
                        result.append(line)
                    else:
                        sep = m.group("sep") if m else default_sep
                        result.append(self._kv_line(nk, nv, mm.group("indent"), sep))
                    last_key_pos = len(result)
                prev_was_key = True
            elif line[:1] in (" ", "\t") and stripped and prev_was_key and not is_comment:
                # continuation line of a multi-line value; keep only if key kept
                if last_key_pos == len(result) and result and result[-1] is not None:
                    # Only keep if the preceding original line was preserved verbatim
                    result.append(line)
                    last_key_pos = len(result)
            else:
                prev_was_key = False
                result.append(line)
        extra = [self._kv_line(k, sec[k], "", default_sep) for k in new_keys[key_idx:]]
        if extra:
            insert_at = last_key_pos if last_key_pos is not None else 0
            if last_key_pos is None:
                # put after leading comments/blank lines? place at start of body
                insert_at = 0
                while insert_at < len(result) and result[insert_at].strip().startswith(("#", ";")):
                    insert_at += 1
            result[insert_at:insert_at] = extra
        return result


HANDLERS = {
    "json": JsonHandler(),
    "yaml": YamlHandler(),
    "toml": TomlHandler(),
    "ini": IniHandler(),
}


# --------------------------------------------------------------------------
# Checkpoint 2 rules: pattern_replace, template_string, conditional_replace
# --------------------------------------------------------------------------

VAR_REF_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
CONDITION_TYPES = ("current_value_equals", "current_value_not_equals",
                   "current_value_matches")


def is_seq(obj):
    return isinstance(obj, (list, tuple)) and not isinstance(obj, (str, bytes))


def children(node):
    if is_map(node):
        return [(str(k), k) for k in list(node.keys())]
    if is_seq(node):
        return [(str(i), i) for i in range(len(node))]
    return []


def stringify(value):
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


def substitute(template, variables):
    def rep(m):
        name = m.group(1)
        if name in variables:
            return stringify(variables[name])
        return m.group(0)
    return VAR_REF_RE.sub(rep, template)


def substitute_value(value, variables):
    if isinstance(value, str):
        return substitute(value, variables)
    if isinstance(value, dict):
        return {k: substitute_value(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute_value(v, variables) for v in value]
    return value


class PatternError(Exception):
    pass


def _parse_filter_value(raw):
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        return raw[1:-1], True
    if raw == "true":
        return True, False
    if raw == "false":
        return False, False
    if raw == "null":
        return None, False
    if re.fullmatch(r"-?\d+", raw):
        return int(raw), False
    if re.fullmatch(r"-?(\d+\.\d*|\.\d+|\d+)([eE][-+]?\d+)?", raw):
        try:
            return float(raw), False
        except ValueError:
            pass
    return raw, True


def _parse_bracket(inner):
    inner = inner.strip()
    if inner == "*":
        return ("all",)
    if re.fullmatch(r"-?\d+", inner):
        return ("idx", int(inner))
    if inner.startswith("?"):
        conds = []
        for part in inner[1:].split("&"):
            if "=" not in part:
                raise PatternError(inner)
            k, v = part.split("=", 1)
            k = k.strip()
            if not k:
                raise PatternError(inner)
            val, is_str = _parse_filter_value(v)
            conds.append((k, val, v.strip(), is_str))
        return ("filter", conds)
    raise PatternError(inner)


def parse_path(path):
    """Tokenize a dotted path with optional [..] array selectors."""
    tokens = []
    i, n = 0, len(path)
    name = []
    seg_has_content = False

    def flush_name():
        if name:
            tokens.append(("name", "".join(name)))
            name.clear()

    while i < n:
        c = path[i]
        if c == "[":
            j = path.find("]", i)
            if j < 0:
                name.append(c)
                i += 1
                seg_has_content = True
                continue
            flush_name()
            tokens.append(_parse_bracket(path[i + 1:j]))
            seg_has_content = True
            i = j + 1
        elif c == ".":
            if not seg_has_content and not name:
                tokens.append(("name", ""))
            flush_name()
            seg_has_content = False
            i += 1
        else:
            name.append(c)
            seg_has_content = True
            i += 1
    if not seg_has_content or name:
        if name:
            flush_name()
        else:
            tokens.append(("name", ""))
    return tokens


def _filter_matches(elem, conds):
    if not is_map(elem):
        return False
    for key, val, raw, is_str in conds:
        if key not in elem:
            return False
        cur = elem[key]
        if values_equal(cur, val):
            continue
        plain = to_plain(cur)
        if isinstance(plain, str) and plain == raw:
            continue
        if not is_str and isinstance(plain, (int, float)) and not isinstance(plain, bool) \
                and isinstance(val, (int, float)) and not isinstance(val, bool) \
                and plain == val:
            continue
        return False
    return True


def match_pattern(node, tokens, captures, container=None, key=None, literal=False):
    """Yield (container, key, captures) for every path matching tokens."""
    if not tokens:
        if container is not None:
            yield container, key, captures
        return
    head, rest = tokens[0], tokens[1:]
    kind = head[0]
    if kind == "name":
        h = head[1]
        for name, real_key in children(node):
            if not literal and h == "*":
                caps = captures
            elif not literal and h.startswith("$") and len(h) > 1:
                var = h[1:]
                if var in captures and captures[var] != name:
                    continue
                caps = dict(captures)
                caps[var] = name
            elif h == name:
                caps = captures
            else:
                continue
            yield from match_pattern(node[real_key], rest, caps, node, real_key, literal)
        return
    if not is_seq(node):
        return
    if kind == "all":
        for i in range(len(node)):
            yield from match_pattern(node[i], rest, captures, node, i, literal)
    elif kind == "idx":
        i = head[1]
        if i < 0:
            i += len(node)
        if 0 <= i < len(node):
            yield from match_pattern(node[i], rest, captures, node, i, literal)
    elif kind == "filter":
        for i in range(len(node)):
            if _filter_matches(node[i], head[1]):
                yield from match_pattern(node[i], rest, captures, node, i, literal)


def find_slots(root, path, literal=True):
    try:
        tokens = parse_path(path)
    except PatternError:
        return []
    return list(match_pattern(root, tokens, {}, literal=literal))


def get_path(root, path):
    """Resolve a path (supports array selectors). Returns (found, value)."""
    slots = find_slots(root, path)
    if not slots:
        return False, None
    c, k, _ = slots[0]
    return True, c[k]


def get_parent_slot(root, path):
    """Return (container, key) for the first existing path, or (None, None)."""
    slots = find_slots(root, path)
    if not slots:
        return None, None
    return slots[0][0], slots[0][1]


def apply_pattern_replace(root, rule):
    pattern = rule.get("key_pattern")
    if not isinstance(pattern, str) or "value" not in rule:
        return False
    matches = find_slots(root, pattern, literal=False)
    changed = False
    for container, key, caps in matches:
        new_value = substitute_value(copy.deepcopy(rule["value"]), caps)
        if values_equal(container[key], new_value):
            continue
        container[key] = new_value
        changed = True
    return changed


def apply_template_string(root, rule):
    key = rule.get("key")
    if not isinstance(key, str):
        return False
    slots = find_slots(root, key)
    if not slots:
        return False
    values = {}
    for var, path in rule.get("variables", {}).items():
        found, val = get_path(root, path)
        if not found:
            return False
        values[var] = val
    new_value = substitute(rule["template"], values)
    changed = False
    for container, last, _ in slots:
        current = container[last]
        if not isinstance(current, str):
            continue
        if str(current) == new_value:
            continue
        container[last] = new_value
        changed = True
    return changed


def condition_holds(current, cond):
    if "current_value_equals" in cond:
        if not values_equal(current, cond["current_value_equals"]):
            return False
    if "current_value_not_equals" in cond:
        if values_equal(current, cond["current_value_not_equals"]):
            return False
    if "current_value_matches" in cond:
        if re.search(cond["current_value_matches"], stringify(current)) is None:
            return False
    return True


def apply_conditional_replace(root, rule):
    key = rule.get("key")
    if not isinstance(key, str) or "value" not in rule:
        return False
    value = rule["value"]
    changed = False
    for container, last, _ in find_slots(root, key):
        current = container[last]
        if not condition_holds(current, rule["condition"]):
            continue
        if values_equal(current, value):
            continue
        container[last] = copy.deepcopy(value)
        changed = True
    return changed


def validate_rules(rules):
    for name in sorted(rules.keys()):
        rule = rules[name]
        if not isinstance(rule, dict):
            continue
        rtype = rule.get("type")
        if rtype == "pattern_replace":
            if "key_pattern" not in rule:
                fail("rule '%s': pattern_replace requires a 'key_pattern' field" % name)
            if not isinstance(rule["key_pattern"], str) or not rule["key_pattern"]:
                fail("rule '%s': 'key_pattern' must be a non-empty string" % name)
        elif rtype == "template_string":
            if "template" not in rule:
                fail("rule '%s': template_string requires a 'template' field" % name)
            if not isinstance(rule["template"], str):
                fail("rule '%s': 'template' must be a string" % name)
            if "variables" not in rule:
                fail("rule '%s': template_string requires a 'variables' field" % name)
            variables = rule["variables"]
            if not isinstance(variables, dict):
                fail("rule '%s': 'variables' must be an object" % name)
            for var, path in variables.items():
                if not isinstance(path, str):
                    fail("rule '%s': variable '%s' must be a string key path"
                         % (name, var))
        elif rtype == "conditional_replace":
            if "condition" not in rule:
                fail("rule '%s': conditional_replace requires a 'condition' block" % name)
            cond = rule["condition"]
            if not isinstance(cond, dict):
                fail("rule '%s': 'condition' must be an object" % name)
            if not any(c in cond for c in CONDITION_TYPES):
                fail("rule '%s': 'condition' must contain at least one of %s"
                     % (name, ", ".join(CONDITION_TYPES)))
            if "current_value_matches" in cond:
                pat = cond["current_value_matches"]
                if not isinstance(pat, str):
                    fail("rule '%s': 'current_value_matches' must be a regex string"
                         % name)
                try:
                    re.compile(pat)
                except re.error as e:
                    fail("rule '%s': invalid regex in 'current_value_matches': %s"
                         % (name, e))


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def collect_files(root):
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for fn in filenames:
            ext = os.path.splitext(fn)[1].lower()
            if ext in EXTENSIONS:
                full = os.path.join(dirpath, fn)
                rel = os.path.relpath(full, root).replace(os.sep, "/")
                found.append((rel, full, EXTENSIONS[ext]))
    found.sort(key=lambda t: t[0])
    return found


def apply_rule(root, name, rule, relpath, fmt):
    rtype = rule.get("type") if isinstance(rule, dict) else None
    try:
        if rtype == "replace_value":
            if fmt == "ini" and len(rule.get("key", "").split(".")) != 2:
                return False
            return apply_replace(root, rule)
        if rtype == "rename_key":
            if fmt == "ini":
                ok = rule.get("old_key", "").split(".")
                nk = rule.get("new_key", "").split(".")
                if len(ok) != len(nk) or len(ok) not in (1, 2):
                    return False
                if len(ok) == 1:
                    # section rename
                    if ok[0] not in root or nk[0] in root:
                        return False
                    rename_in_place(root, ok[0], nk[0], root[ok[0]])
                    return True
            return apply_rename(root, rule)
        if rtype == "merge_data":
            if fmt == "ini":
                data = rule.get("data")
                if isinstance(data, dict):
                    data = {k: v for k, v in data.items() if isinstance(v, dict)}
                    rule = dict(rule, data=data)
            return apply_merge(root, rule, relpath)
        if rtype == "pattern_replace":
            return apply_pattern_replace(root, rule)
        if rtype == "template_string":
            return apply_template_string(root, rule)
        if rtype == "conditional_replace":
            return apply_conditional_replace(root, rule)
    except Exception:
        return False
    return False


# --------------------------------------------------------------------------
# Inheritance
# --------------------------------------------------------------------------

def load_inheritance_config(path):
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except Exception:
        fail("invalid inheritance config: %s" % path)
    if not isinstance(cfg, dict):
        fail("invalid inheritance config: %s" % path)
    result = {}
    for ext, spec in cfg.items():
        if not isinstance(spec, dict):
            fail("invalid inheritance config: %s" % path)
        pattern = spec.get("pattern")
        if not isinstance(pattern, str) or not pattern or \
                any(p == "" for p in pattern.split(".")):
            fail("invalid inheritance config: %s" % path)
        result[str(ext).lower().lstrip(".")] = pattern.split(".")
    return result


def inheritance_pattern(cfg, filename, fmt):
    ext = os.path.splitext(filename)[1].lower().lstrip(".")
    if ext in cfg:
        return cfg[ext]
    if fmt in cfg:
        return cfg[fmt]
    return None


def get_directive(data, parts):
    cur = data
    for p in parts:
        if not is_map(cur) or p not in cur:
            return None
        cur = cur[p]
    return cur


def remove_directive(data, parts):
    chain = [data]
    cur = data
    for p in parts[:-1]:
        if not is_map(cur) or p not in cur:
            return
        cur = cur[p]
        chain.append(cur)
    if not is_map(cur) or parts[-1] not in cur:
        return
    del cur[parts[-1]]
    for i in range(len(parts) - 1, 0, -1):
        node = chain[i]
        if is_map(node) and len(node) == 0:
            del chain[i - 1][parts[i - 1]]
        else:
            break


def inherit_merge(child, parent, same_fmt):
    for k, v in parent.items():
        if k in child:
            if is_map(child[k]) and is_map(v):
                inherit_merge(child[k], v, same_fmt)
            continue
        child[k] = copy.deepcopy(v) if same_fmt else to_plain(v)


class Inheritance:
    def __init__(self, cfg, target, keep_directive=False):
        self.cfg = cfg
        self.target = target
        self.keep_directive = keep_directive
        self.parents = set()

    def display(self, full):
        return os.path.relpath(full, self.target).replace(os.sep, "/")

    def resolve(self, data, full, fmt, stack):
        """Resolve inheritance for data loaded from `full`.

        Returns True if inheritance was applied."""
        parts = inheritance_pattern(self.cfg, full, fmt)
        if parts is None or not is_map(data):
            return False
        ref = get_directive(data, parts)
        if not isinstance(ref, str) or not ref:
            return False
        parent_full = os.path.normpath(
            os.path.join(os.path.dirname(os.path.abspath(full)), ref))
        key = os.path.realpath(parent_full)
        if key in [k for k, _ in stack]:
            names = [name for _, name in stack] + [self.display(parent_full)]
            fail("circular dependency detected: %s" % " -> ".join(names))
        if not os.path.isfile(parent_full):
            return False
        self.parents.add(key)
        pext = os.path.splitext(parent_full)[1].lower()
        pfmt = EXTENSIONS.get(pext, fmt)
        try:
            with open(parent_full, encoding="utf-8") as f:
                ptext = f.read()
            pdata = HANDLERS[pfmt].load(ptext)
        except (ParseError, UnicodeDecodeError, OSError):
            fail("failed to parse parent config: %s" % self.display(parent_full))
        self.resolve(pdata, parent_full, pfmt,
                     stack + [(key, self.display(parent_full))])
        if is_map(pdata):
            inherit_merge(data, pdata, pfmt == fmt)
        if not self.keep_directive:
            remove_directive(data, parts)
        return True


def fix_toml_spacing(text):
    """Ensure a blank line separates top-level values from the first table."""
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if line.lstrip().startswith("["):
            if i > 0 and lines[i - 1].strip() and \
                    not lines[i - 1].lstrip().startswith("#"):
                lines.insert(i, "")
            break
    return "\n".join(lines)


def main(argv):
    args = argv[1:]
    inheritance_path = None
    positional = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--inheritance":
            if i + 1 >= len(args):
                sys.stderr.write("Usage: python migrate.py RULES_FILE TARGET_DIR "
                                 "[--inheritance FILE]\n")
                return 1
            inheritance_path = args[i + 1]
            i += 2
            continue
        if a.startswith("--inheritance="):
            inheritance_path = a.split("=", 1)[1]
            i += 1
            continue
        positional.append(a)
        i += 1
    if len(positional) != 2:
        sys.stderr.write("Usage: python migrate.py RULES_FILE TARGET_DIR "
                         "[--inheritance FILE]\n")
        return 1
    rules_path, target = positional
    if not os.path.isfile(rules_path):
        fail("rules file not found: %s" % rules_path)
    try:
        with open(rules_path, encoding="utf-8") as f:
            rules = json.load(f)
    except Exception:
        fail("invalid rules file: %s" % rules_path)
    if not isinstance(rules, dict):
        fail("invalid rules file: %s" % rules_path)
    validate_rules(rules)
    validate_file_rules(rules, sorted(n for n in rules if is_file_rule(rules[n])))
    inh_cfg = None
    if inheritance_path is not None:
        inh_cfg = load_inheritance_config(inheritance_path)
    if not os.path.isdir(target):
        fail("target directory not found: %s" % target)

    files = collect_files(target)
    loaded = []
    for rel, full, fmt in files:
        try:
            with open(full, encoding="utf-8") as f:
                text = f.read()
            data = HANDLERS[fmt].load(text)
        except (ParseError, UnicodeDecodeError, OSError):
            fail("failed to parse %s" % os.path.join(target, rel))
        loaded.append([rel, full, fmt, text, data, False])

    file_rule_names = sorted(n for n in rules if is_file_rule(rules[n]))
    validation_rule_names = sorted(n for n in rules if is_validation_rule(rules[n]))
    content_rule_names = sorted(n for n in rules if not is_file_rule(rules[n])
                                and not is_validation_rule(rules[n]))
    file_mode = bool(file_rule_names)

    if inh_cfg:
        inh = Inheritance(inh_cfg, target, keep_directive=file_mode)
        for entry in loaded:
            rel, full, fmt, text, data, _ = entry
            stack = [(os.path.realpath(full), rel)]
            entry[5] = inh.resolve(data, full, fmt, stack)
        parents = inh.parents
    else:
        parents = set()

    # Validation phase (after inheritance, before transformations).
    if validation_rule_names:
        failures = run_validation(rules, validation_rule_names, loaded)
        if failures:
            for ev in failures:
                sys.stdout.write(json.dumps(ev) + "\n")
            sys.stdout.flush()
            return 1

    # Phase 2: content transformations (in memory).
    content_events = []
    pending_writes = []
    states = []  # per file: dict(orig, cur, fmt, text, data)
    for rel, full, fmt, text, data, inherited in loaded:
        applied = []
        skip = file_mode and os.path.realpath(full) in parents
        if not skip:
            for name in content_rule_names:
                if apply_rule(data, name, rules[name], rel, fmt):
                    applied.append(name)
        final_text = text
        write = bool(applied) or (inherited and not file_mode)
        if write:
            new_text = HANDLERS[fmt].dump(data, text)
            if inherited and fmt == "toml":
                new_text = fix_toml_spacing(new_text)
            if new_text != text:
                final_text = new_text
                pending_writes.append((full, new_text))
                content_events.append({"event": "file_updated", "file": rel,
                                       "rules_applied": applied})
        states.append({"orig": rel, "cur": rel, "fmt": fmt, "text": final_text,
                       "data": data})

    # Phase 3: plan file relocations.
    moves = plan_relocations(rules, file_rule_names, states, target)

    # Inheritance reference updates (planned).
    ref_updates = []
    if moves:
        ref_updates = plan_reference_updates(states, inh_cfg, target)

    # Execute.
    for full, new_text in pending_writes:
        with open(full, "w", encoding="utf-8", newline="") as f:
            f.write(new_text)
    for ev in content_events:
        sys.stdout.write(json.dumps(ev) + "\n")
    for src, dst in moves:
        src_full = os.path.join(target, src)
        dst_full = os.path.join(target, dst)
        d = os.path.dirname(dst_full)
        if d:
            os.makedirs(d, exist_ok=True)
        os.rename(src_full, dst_full)
        remove_empty_dirs(os.path.dirname(src_full), target)
        sys.stdout.write(json.dumps({"event": "file_relocated", "from": src,
                                     "to": dst}) + "\n")
    for rel, new_text in ref_updates:
        with open(os.path.join(target, rel), "w", encoding="utf-8", newline="") as f:
            f.write(new_text)
        sys.stdout.write(json.dumps({"event": "file_updated", "file": rel,
                                     "rules_applied": [],
                                     "reason": "inheritance_reference_update"}) + "\n")
    sys.stdout.flush()
    return 0


# --------------------------------------------------------------------------
# File relocation
# --------------------------------------------------------------------------

FILE_RULE_TYPES = ("path_rename", "content_rename", "relocate_files")


def is_file_rule(rule):
    return isinstance(rule, dict) and rule.get("scope") == "file"


def expand_braces(pattern):
    """Expand {a,b} alternatives. Raises ValueError on unbalanced braces."""
    depth = 0
    start = None
    for i, c in enumerate(pattern):
        if c == "{":
            if depth == 0:
                start = i
            depth += 1
        elif c == "}":
            depth -= 1
            if depth < 0:
                raise ValueError(pattern)
            if depth == 0:
                inner = pattern[start + 1:i]
                alts, d, cur = [], 0, []
                for ch in inner:
                    if ch == "," and d == 0:
                        alts.append("".join(cur))
                        cur = []
                        continue
                    if ch == "{":
                        d += 1
                    elif ch == "}":
                        d -= 1
                    cur.append(ch)
                alts.append("".join(cur))
                result = []
                for alt in alts:
                    for rest in expand_braces(pattern[i + 1:]):
                        for pre in expand_braces(alt):
                            result.append(pattern[:start] + pre + rest)
                return result
    if depth != 0:
        raise ValueError(pattern)
    return [pattern]


def validate_glob(pattern):
    if not isinstance(pattern, str) or not pattern:
        return False
    try:
        pats = expand_braces(pattern)
    except ValueError:
        return False
    for p in pats:
        i = 0
        while i < len(p):
            if p[i] == "[":
                j = i + 1
                if j < len(p) and p[j] in "!^":
                    j += 1
                if j < len(p) and p[j] == "]":
                    j += 1
                k = p.find("]", j)
                if k < 0:
                    return False
                i = k
            i += 1
        try:
            glob_to_regex(p)
        except re.error:
            return False
    return True


def multi_glob_match(pattern, path):
    return any(glob_match(p, path) for p in expand_braces(pattern))


PATH_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


def compile_path_pattern(pattern):
    """Compile a checkpoint-2 style path pattern into a regex.

    `$var` / `${var}` capture (part of) a path component, `*` matches
    within a component (captured positionally), `**` matches any depth."""
    pattern = pattern.replace("\\", "/")
    while pattern.startswith("./"):
        pattern = pattern[2:]
    out = []
    seen = set()
    star_idx = 0
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "$":
            m = PATH_VAR_RE.match(pattern, i)
            if m:
                var = m.group(1) or m.group(2)
                if var in seen:
                    out.append("(?P=v_%s)" % var)
                else:
                    seen.add(var)
                    out.append("(?P<v_%s>[^/]+?)" % var)
                i = m.end()
                continue
            out.append(re.escape(c))
        elif c == "*":
            if pattern[i:i + 2] == "**":
                j = i + 2
                if (i == 0 or pattern[i - 1] == "/") and j < n and pattern[j] == "/":
                    out.append("(?P<s%d>(?:.*/)?)" % star_idx)
                    star_idx += 1
                    i = j + 1
                    continue
                out.append("(?P<s%d>.*)" % star_idx)
                star_idx += 1
                i = j
                continue
            out.append("(?P<s%d>[^/]*)" % star_idx)
            star_idx += 1
        elif c == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + "$")


def match_path_pattern(regex, path):
    m = regex.match(path)
    if not m:
        return None
    variables, stars = {}, []
    for k, v in m.groupdict().items():
        if k.startswith("v_"):
            variables[k[2:]] = v
    idx = 0
    while ("s%d" % idx) in m.groupdict():
        stars.append(m.group("s%d" % idx))
        idx += 1
    return variables, stars


def fill_path_template(template, variables, stars):
    out = []
    i, n = 0, len(template)
    star_i = 0
    while i < n:
        c = template[i]
        if c == "$":
            m = PATH_VAR_RE.match(template, i)
            if m:
                var = m.group(1) or m.group(2)
                if var in variables:
                    out.append(stringify(variables[var]))
                else:
                    out.append(m.group(0))
                i = m.end()
                continue
        if c == "*" and stars:
            if template[i:i + 2] == "**":
                i += 2
            else:
                i += 1
            if star_i < len(stars):
                out.append(stars[star_i])
                star_i += 1
            else:
                out.append(stars[-1])
            # "**/" captured value already contains trailing slash
            if out[-1].endswith("/") and template[i:i + 1] == "/":
                i += 1
            continue
        out.append(c)
        i += 1
    return "".join(out)


def norm_rel(path):
    p = os.path.normpath(path.replace("\\", "/")).replace(os.sep, "/")
    if p == ".":
        return ""
    return p


def all_existing_files(target):
    result = set()
    for dirpath, dirnames, filenames in os.walk(target):
        for fn in filenames + dirnames:
            full = os.path.join(dirpath, fn)
            result.add(os.path.relpath(full, target).replace(os.sep, "/"))
    return result


def validate_file_rules(rules, names):
    for name in names:
        rule = rules[name]
        rtype = rule.get("type")
        if rtype == "content_rename":
            if not validate_glob(rule.get("file_pattern")):
                fail("invalid file pattern in rule '%s': %s"
                     % (name, rule.get("file_pattern")))
        elif rtype == "path_rename":
            if not validate_glob(rule.get("path_pattern")):
                fail("invalid file pattern in rule '%s': %s"
                     % (name, rule.get("path_pattern")))
        elif rtype == "relocate_files":
            if not validate_glob(rule.get("source_pattern")):
                fail("invalid file pattern in rule '%s': %s"
                     % (name, rule.get("source_pattern")))


def compute_destination(rule, state):
    rtype = rule.get("type")
    cur = state["cur"]
    if rtype == "path_rename":
        new_path = rule.get("new_path")
        if not isinstance(new_path, str):
            return None
        for pat in expand_braces(rule["path_pattern"]):
            res = match_path_pattern(compile_path_pattern(pat), cur)
            if res is not None:
                return fill_path_template(new_path, res[0], res[1])
        return None
    if rtype == "relocate_files":
        dest = rule.get("destination")
        if not isinstance(dest, str):
            return None
        for pat in expand_braces(rule["source_pattern"]):
            res = match_path_pattern(compile_path_pattern(pat), cur)
            if res is None:
                continue
            filled = fill_path_template(dest, res[0], res[1])
            base = cur.rsplit("/", 1)[-1]
            if filled.endswith("/") or filled == "":
                return filled + base
            ext = os.path.splitext(filled)[1].lower()
            if ext in EXTENSIONS and filled != dest:
                return filled
            return filled + "/" + base
        return None
    if rtype == "content_rename":
        new_path = rule.get("new_path")
        variables = rule.get("variables")
        if not isinstance(new_path, str) or not isinstance(variables, dict):
            return None
        if not multi_glob_match(rule["file_pattern"], cur):
            return None
        values = {}
        for var, path in variables.items():
            if not isinstance(path, str):
                return None
            try:
                found, val = get_path(state["data"], path)
            except Exception:
                found = False
            if not found or val is None or is_map(val) or is_seq(val):
                return None
            values[var] = val
        filled = substitute(new_path, values)
        d = os.path.dirname(cur)
        return d + "/" + filled if d else filled
    return None


def plan_relocations(rules, names, states, target):
    if not names:
        return []
    validate_file_rules(rules, names)
    existing = all_existing_files(target)
    moves = []
    collisions = []
    for name in names:
        rule = rules[name]
        if rule.get("type") not in FILE_RULE_TYPES:
            continue
        for state in sorted(states, key=lambda s: s["cur"]):
            dst = compute_destination(rule, state)
            if dst is None:
                continue
            dst = norm_rel(dst)
            if not dst or dst == state["cur"]:
                continue
            if dst in existing:
                collisions.append(dst)
                continue
            # Destination parents must not be existing files.
            parts = dst.split("/")
            bad = None
            for k in range(1, len(parts)):
                prefix = "/".join(parts[:k])
                if prefix in existing and prefix in {s["cur"] for s in states}:
                    bad = prefix
            if bad is not None:
                collisions.append(bad)
                continue
            existing.discard(state["cur"])
            existing.add(dst)
            for k in range(1, len(parts)):
                existing.add("/".join(parts[:k]))
            moves.append((state["cur"], dst))
            state["cur"] = dst
    if collisions:
        fail("destination already exists: %s" % collisions[-1])
    return moves


def remove_empty_dirs(path, target):
    root = os.path.abspath(target)
    path = os.path.abspath(path)
    while path != root and path.startswith(root + os.sep):
        try:
            os.rmdir(path)
        except OSError:
            break
        path = os.path.dirname(path)


def plan_reference_updates(states, inh_cfg, target):
    by_orig = {s["orig"]: s for s in states}
    updates = []
    for state in sorted(states, key=lambda s: s["cur"]):
        fmt = state["fmt"]
        if fmt == "ini":
            continue
        if inh_cfg:
            parts = inheritance_pattern(inh_cfg, state["cur"], fmt)
        else:
            parts = ["extends"]
        if parts is None:
            continue
        try:
            data = HANDLERS[fmt].load(state["text"])
        except ParseError:
            continue
        ref = get_directive(data, parts)
        if not isinstance(ref, str) or not ref or os.path.isabs(ref):
            continue
        orig_dir = os.path.dirname(state["orig"])
        ref_target = os.path.normpath(os.path.join(orig_dir, ref)).replace(os.sep, "/")
        if ref_target == ".." or ref_target.startswith("../"):
            continue
        moved = by_orig.get(ref_target)
        new_target = moved["cur"] if moved else ref_target
        new_dir = os.path.dirname(state["cur"])
        new_ref = os.path.relpath(new_target, new_dir or ".").replace(os.sep, "/")
        if norm_rel(new_ref) == norm_rel(ref):
            continue
        parent, last = data, parts[-1]
        for p in parts[:-1]:
            parent = parent[p]
        parent[last] = new_ref
        new_text = HANDLERS[fmt].dump(data, state["text"])
        if new_text == state["text"]:
            continue
        state["text"] = new_text
        updates.append((state["cur"], new_text))
    return updates


# --------------------------------------------------------------------------
# Validation rules
# --------------------------------------------------------------------------

def is_validation_rule(rule):
    return isinstance(rule, dict) and rule.get("scope") == "validation"


def _match_with_paths(node, tokens, path):
    """Yield (concrete_path, value) for every literal match of tokens."""
    if not tokens:
        yield path, node
        return
    head, rest = tokens[0], tokens[1:]
    kind = head[0]
    if kind == "name":
        if not is_map(node):
            return
        for name, real_key in children(node):
            if name == head[1]:
                sub = name if not path else path + "." + name
                yield from _match_with_paths(node[real_key], rest, sub)
        return
    if not is_seq(node):
        return
    if kind == "all":
        idxs = range(len(node))
    elif kind == "idx":
        i = head[1]
        if i < 0:
            i += len(node)
        idxs = [i] if 0 <= i < len(node) else []
    else:
        idxs = [i for i in range(len(node)) if _filter_matches(node[i], head[1])]
    for i in idxs:
        yield from _match_with_paths(node[i], rest, "%s[%d]" % (path, i))


def find_values(root, path):
    try:
        tokens = parse_path(path)
    except PatternError:
        return []
    if not tokens:
        return []
    return list(_match_with_paths(root, tokens, ""))


def type_name(value):
    v = to_plain(value)
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "boolean"
    if isinstance(v, (int, float)):
        return "number"
    if isinstance(v, str):
        return "string"
    if isinstance(v, list):
        return "array"
    if isinstance(v, dict):
        return "object"
    return type(v).__name__


def fmt_value(value):
    v = to_plain(value)
    if isinstance(v, str):
        return "'%s'" % v
    return stringify(v)


def fmt_num(n):
    return stringify(n)


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def check_constraints(path, value, constraint):
    errors = []
    v = to_plain(value)
    if not isinstance(constraint, dict):
        return errors
    if "enum" in constraint and isinstance(constraint["enum"], list):
        allowed = constraint["enum"]
        if not any(values_equal(v, a) for a in allowed):
            errors.append("value %s at key '%s' not in allowed values: [%s]"
                          % (fmt_value(v), path,
                             ", ".join(stringify(a) for a in allowed)))
    if "min" in constraint and is_number(v) and is_number(constraint["min"]):
        if v < constraint["min"]:
            errors.append("value %s at key '%s' is less than min: %s"
                          % (fmt_num(v), path, fmt_num(constraint["min"])))
    if "max" in constraint and is_number(v) and is_number(constraint["max"]):
        if v > constraint["max"]:
            errors.append("value %s at key '%s' exceeds max: %s"
                          % (fmt_num(v), path, fmt_num(constraint["max"])))
    if "pattern" in constraint and isinstance(constraint["pattern"], str):
        s = stringify(v)
        try:
            ok = re.search(constraint["pattern"], s) is not None
        except re.error:
            ok = True
        if not ok:
            errors.append("value '%s' at key '%s' does not match pattern: %s"
                          % (s, path, constraint["pattern"]))
    if isinstance(v, (str, list)):
        n = len(v)
        lmin, lmax = constraint.get("length_min"), constraint.get("length_max")
        if is_number(lmin) and n < lmin:
            errors.append("value at key '%s' length %d is less than min length: %s"
                          % (path, n, fmt_num(lmin)))
        if is_number(lmax) and n > lmax:
            errors.append("value at key '%s' length %d exceeds max length: %s"
                          % (path, n, fmt_num(lmax)))
    return errors


def _hashable(v):
    v = to_plain(v)
    if isinstance(v, (dict, list)):
        return ("json", json.dumps(v, sort_keys=True))
    return (type(v).__name__ if not is_number(v) else "num", v)


def run_validation_rule(data, rule):
    rtype = rule.get("type")
    errors = []
    if rtype == "require_keys":
        keys = rule.get("keys")
        if isinstance(keys, str):
            keys = [keys]
        for key in keys or []:
            if isinstance(key, str) and not find_values(data, key):
                errors.append("missing required key: %s" % key)
    elif rtype == "validate_type":
        key, expected = rule.get("key"), rule.get("expected_type")
        if isinstance(key, str):
            for path, value in find_values(data, key):
                got = type_name(value)
                if got != expected:
                    errors.append("expected type %s at key '%s', got %s"
                                  % (expected, path, got))
    elif rtype == "validate_value":
        key = rule.get("key")
        if isinstance(key, str):
            for path, value in find_values(data, key):
                errors.extend(check_constraints(path, value, rule.get("constraint")))
    elif rtype == "unique_array_values":
        apath, field = rule.get("array_path"), rule.get("field")
        if isinstance(apath, str) and isinstance(field, str):
            for path, arr in find_values(data, apath):
                if not is_seq(arr):
                    continue
                seen, dups = set(), []
                dup_keys = set()
                for elem in arr:
                    found = find_values(elem, field)
                    if not found:
                        continue
                    val = found[0][1]
                    h = _hashable(val)
                    if h in seen:
                        if h not in dup_keys:
                            dup_keys.add(h)
                            dups.append(stringify(val))
                    else:
                        seen.add(h)
                if dups:
                    errors.append("duplicate values for field '%s' in array at '%s': %s"
                                  % (field, path, ", ".join(dups)))
    return errors


def run_validation(rules, names, loaded):
    events = []
    for entry in loaded:
        rel, data = entry[0], entry[4]
        for name in names:
            try:
                errs = run_validation_rule(data, rules[name])
            except Exception:
                errs = []
            for err in errs:
                events.append({"event": "validation_failed", "file": rel,
                               "rule": name, "error": err})
    return events


if __name__ == "__main__":
    sys.exit(main(sys.argv))
