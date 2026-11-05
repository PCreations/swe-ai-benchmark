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


def get_path(root, path):
    """Resolve a dotted path (supports list indices). Returns (found, value)."""
    cur = root
    for p in path.split("."):
        if is_map(cur):
            if p not in cur:
                return False, None
            cur = cur[p]
        elif is_seq(cur):
            if not re.fullmatch(r"\d+", p) or int(p) >= len(cur):
                return False, None
            cur = cur[int(p)]
        else:
            return False, None
    return True, cur


def get_parent_slot(root, path):
    """Return (container, key) for an existing path, or (None, None)."""
    parts = path.split(".")
    if len(parts) > 1:
        found, parent = get_path(root, ".".join(parts[:-1]))
        if not found:
            return None, None
    else:
        parent = root
    last = parts[-1]
    if is_map(parent):
        if last in parent:
            return parent, last
    elif is_seq(parent):
        if re.fullmatch(r"\d+", last) and int(last) < len(parent):
            return parent, int(last)
    return None, None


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


def match_pattern(node, parts, captures, container=None, key=None):
    """Yield (container, key, captures) for every path matching parts."""
    if not parts:
        if container is not None:
            yield container, key, captures
        return
    head, rest = parts[0], parts[1:]
    for name, real_key in children(node):
        if head == "*":
            caps = captures
        elif head.startswith("$") and len(head) > 1:
            var = head[1:]
            if var in captures and captures[var] != name:
                continue
            caps = dict(captures)
            caps[var] = name
        elif head == name:
            caps = captures
        else:
            continue
        yield from match_pattern(node[real_key], rest, caps, node, real_key)


def apply_pattern_replace(root, rule):
    pattern = rule.get("key_pattern")
    if not isinstance(pattern, str) or "value" not in rule:
        return False
    matches = list(match_pattern(root, pattern.split("."), {}))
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
    container, last = get_parent_slot(root, key)
    if container is None:
        return False
    current = container[last]
    if not isinstance(current, str):
        return False
    values = {}
    for var, path in rule.get("variables", {}).items():
        found, val = get_path(root, path)
        if not found:
            return False
        values[var] = val
    new_value = substitute(rule["template"], values)
    if str(current) == new_value:
        return False
    container[last] = new_value
    return True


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
    container, last = get_parent_slot(root, key)
    if container is None:
        return False
    current = container[last]
    if not condition_holds(current, rule["condition"]):
        return False
    value = rule["value"]
    if values_equal(current, value):
        return False
    container[last] = copy.deepcopy(value)
    return True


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


def main(argv):
    if len(argv) != 3:
        sys.stderr.write("Usage: python migrate.py RULES_FILE TARGET_DIR\n")
        return 1
    rules_path, target = argv[1], argv[2]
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
        loaded.append((rel, full, fmt, text, data))

    rule_names = sorted(rules.keys())
    for rel, full, fmt, text, data in loaded:
        applied = []
        for name in rule_names:
            if apply_rule(data, name, rules[name], rel, fmt):
                applied.append(name)
        if not applied:
            continue
        new_text = HANDLERS[fmt].dump(data, text)
        if new_text == text:
            continue
        with open(full, "w", encoding="utf-8", newline="") as f:
            f.write(new_text)
        sys.stdout.write(json.dumps({"event": "file_updated", "file": rel,
                                     "rules_applied": applied}) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
