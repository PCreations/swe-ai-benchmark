#!/usr/bin/env python3
"""Apply transformation rules to a directory tree of config files."""
import copy
import io
import json
import os
import re
import sys
from collections.abc import Mapping

SUPPORTED_EXTS = {
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".ini": "ini",
}


class ParseError(Exception):
    pass


# --------------------------------------------------------------------------
# Glob matching
# --------------------------------------------------------------------------

def glob_to_regex(pattern):
    """Translate a Unix shell-style glob (with ** support) into a regex."""
    i, n = 0, len(pattern)
    out = []
    while i < n:
        c = pattern[i]
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                # '**'
                at_seg_start = i == 0 or pattern[i - 1] == "/"
                j = i + 2
                if at_seg_start and j < n and pattern[j] == "/":
                    out.append("(?:.*/)?")
                    i = j + 1
                    continue
                if at_seg_start and j == n:
                    out.append(".*")
                    i = j
                    continue
                out.append("[^/]*")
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
    return re.compile("^" + "".join(out) + "$", re.DOTALL)


def glob_match(pattern, rel_path):
    pattern = pattern.replace("\\", "/")
    while pattern.startswith("./"):
        pattern = pattern[2:]
    return glob_to_regex(pattern).match(rel_path) is not None


# --------------------------------------------------------------------------
# Generic data helpers
# --------------------------------------------------------------------------

def to_plain(obj):
    if isinstance(obj, Mapping):
        return {str(k): to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_plain(v) for v in obj]
    if hasattr(obj, "unwrap"):
        try:
            return to_plain(obj.unwrap())
        except Exception:
            pass
    if isinstance(obj, bool):
        return bool(obj)
    if isinstance(obj, int):
        return int(obj)
    if isinstance(obj, float):
        return float(obj)
    if isinstance(obj, str):
        return str(obj)
    return obj


def plain_equal(a, b):
    # type-aware equality (so True != 1, 1 != 1.0 is treated as equal)
    if isinstance(a, dict) and isinstance(b, dict):
        if list(a.keys()) != list(b.keys()):
            return False
        return all(plain_equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(plain_equal(x, y) for x, y in zip(a, b))
    return type(a) is type(b) and a == b


def split_path(key):
    return str(key).split(".")


def navigate(data, parts):
    """Return the mapping containing parts[-1], or None."""
    cur = data
    for p in parts[:-1]:
        if not isinstance(cur, Mapping) or p not in cur:
            return None
        cur = cur[p]
    if not isinstance(cur, Mapping):
        return None
    return cur


# --------------------------------------------------------------------------
# Format handlers
# --------------------------------------------------------------------------

class Handler(object):
    def __init__(self, text):
        self.text = text

    def convert(self, value):
        """Convert a plain python value for insertion into the document."""
        return copy.deepcopy(value)

    def new_mapping(self):
        return {}


# ---- JSON ----------------------------------------------------------------

class JsonHandler(Handler):
    def load(self):
        try:
            self.data = json.loads(self.text)
        except ValueError:
            raise ParseError()
        return self.data

    def _detect_indent(self):
        text = self.text
        stripped = text.strip()
        if "\n" not in stripped:
            return None
        for line in text.splitlines()[1:]:
            if line.strip():
                lead = line[: len(line) - len(line.lstrip())]
                if not lead:
                    continue
                if lead[0] == "\t":
                    return "\t" * len(lead)
                return len(lead)
        return 2

    def dump(self, data):
        indent = self._detect_indent()
        ascii_only = not any(ord(ch) > 127 for ch in self.text) and "\\u" in self.text
        if indent is None:
            sep = (",", ":") if re.search(r'[,:]\S', self.text) and not re.search(r'[,:] ', self.text) else (", ", ": ")
            out = json.dumps(data, ensure_ascii=ascii_only, separators=sep)
        else:
            out = json.dumps(data, indent=indent, ensure_ascii=ascii_only)
        if self.text.endswith("\n"):
            out += "\n"
        return out


# ---- YAML ----------------------------------------------------------------

class YamlHandler(Handler):
    def _make_yaml(self):
        from ruamel.yaml import YAML
        y = YAML(typ="rt")
        y.preserve_quotes = True
        y.width = 4096
        mapping_indent, seq_indent, offset = self._detect_indent()
        y.indent(mapping=mapping_indent, sequence=seq_indent, offset=offset)
        return y

    def _detect_indent(self):
        lines = self.text.splitlines()
        mapping_indent = None
        seq_info = None

        def lead(s):
            return len(s) - len(s.lstrip(" "))

        for idx, line in enumerate(lines):
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            if s.endswith(":") and not s.startswith("-"):
                # find next meaningful line
                base = lead(line)
                for nxt in lines[idx + 1:]:
                    ns = nxt.strip()
                    if not ns or ns.startswith("#"):
                        continue
                    nl = lead(nxt)
                    if ns.startswith("- ") or ns == "-":
                        if seq_info is None:
                            off = nl - base
                            # content indentation after dash
                            rest = ns[1:]
                            dash_pad = 1 + (len(rest) - len(rest.lstrip(" ")))
                            seq_info = (off, off + dash_pad)
                    elif nl > base and mapping_indent is None:
                        mapping_indent = nl - base
                    break
        if mapping_indent is None or mapping_indent <= 0:
            mapping_indent = 2
        if seq_info is None:
            offset, seq = 0, mapping_indent
        else:
            offset, seq = seq_info
            if offset < 0:
                offset = 0
            if seq < offset + 2:
                seq = offset + 2
        return mapping_indent, seq, offset

    def load(self):
        try:
            self.yaml = self._make_yaml()
            data = self.yaml.load(self.text)
        except Exception:
            raise ParseError()
        if data is None:
            from ruamel.yaml.comments import CommentedMap
            data = CommentedMap()
        self.data = data
        return data

    def new_mapping(self):
        from ruamel.yaml.comments import CommentedMap
        return CommentedMap()

    def convert(self, value):
        from ruamel.yaml.comments import CommentedMap, CommentedSeq
        if isinstance(value, Mapping):
            m = CommentedMap()
            for k, v in value.items():
                m[k] = self.convert(v)
            return m
        if isinstance(value, list):
            s = CommentedSeq()
            for v in value:
                s.append(self.convert(v))
            return s
        return value

    def dump(self, data):
        buf = io.StringIO()
        self.yaml.dump(data, buf)
        out = buf.getvalue()
        if not self.text.endswith("\n") and out.endswith("\n"):
            out = out[:-1]
        return out


# ---- TOML ----------------------------------------------------------------

class TomlHandler(Handler):
    def load(self):
        import tomlkit
        try:
            self.data = tomlkit.parse(self.text)
        except Exception:
            raise ParseError()
        return self.data

    def new_mapping(self):
        import tomlkit
        return tomlkit.table()

    def convert(self, value):
        if value is None:
            return None
        return copy.deepcopy(value)

    def dump(self, data):
        import tomlkit
        return tomlkit.dumps(data)


def _strip_none(obj):
    if isinstance(obj, Mapping):
        for k in list(obj.keys()):
            if obj[k] is None:
                del obj[k]
            else:
                _strip_none(obj[k])
    elif isinstance(obj, list):
        for v in obj:
            _strip_none(v)


# ---- INI -----------------------------------------------------------------

_SECTION_RE = re.compile(r"^\s*\[(?P<name>[^\]]*)\]\s*(?:[;#].*)?$")
_KV_RE = re.compile(r"^(?P<indent>\s*)(?P<key>[^=:\s][^=:]*?)(?P<sep>\s*[=:]\s*)(?P<value>.*)$")


def ini_value_to_str(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return json.dumps(v)
    return str(v)


class IniHandler(Handler):
    """Line-preserving INI handler.

    Data model: {section: {key: value}}; keys before any section header are
    stored as top-level scalar keys.
    """

    def load(self):
        self.lines = self.text.splitlines()
        # structure: list of entries
        # each section: {"name": str|None, "header": idx|None, "items": [(key, line_idx)]}
        data = {}
        self.sections = []
        current = {"name": None, "header": None, "keys": {}, "end": 0}
        self.sections.append(current)
        top = {}
        last_key_line = None
        for idx, line in enumerate(self.lines):
            s = line.strip()
            if not s or s[0] in "#;":
                continue
            m = _SECTION_RE.match(line)
            if m:
                name = m.group("name").strip()
                current = {"name": name, "header": idx, "keys": {}, "end": idx}
                self.sections.append(current)
                if name in data:
                    raise ParseError()
                data[name] = {}
                last_key_line = None
                continue
            m = _KV_RE.match(line)
            if m and not (line[:1].isspace() and last_key_line is not None):
                key = m.group("key").strip()
                value = m.group("value").strip()
                target = top if current["name"] is None else data[current["name"]]
                if key in target:
                    raise ParseError()
                target[key] = value
                current["keys"][key] = idx
                last_key_line = idx
                continue
            if line[:1].isspace() and last_key_line is not None:
                # continuation line (multi-line value)
                target = top if current["name"] is None else data[current["name"]]
                key = [k for k, i in current["keys"].items() if i == last_key_line][0]
                target[key] = target[key] + "\n" + s
                continue
            raise ParseError()
        result = dict(top)
        for k, v in data.items():
            if k in result:
                raise ParseError()
            result[k] = v
        self.top_keys = list(top.keys())
        self.original = copy.deepcopy(result)
        self.data = result
        return result

    def dump(self, data):
        lines = list(self.lines)
        # detect separator style
        sep = " = "
        for sec in self.sections:
            for _, li in sec["keys"].items():
                m = _KV_RE.match(lines[li])
                if m:
                    sep = m.group("sep")
                    break
            else:
                continue
            break

        orig = self.original
        new_top = {k: v for k, v in data.items() if not isinstance(v, Mapping)}
        new_secs = {k: v for k, v in data.items() if isinstance(v, Mapping)}

        replace = {}  # line idx -> list of replacement lines (None = delete)
        deleted = set()

        def kv_line(idx, key, value):
            m = _KV_RE.match(lines[idx])
            return m.group("indent") + key + m.group("sep") + ini_value_to_str(value)

        def handle_block(sec, old_vals, new_vals):
            # update/remove existing keys
            for key, li in sec["keys"].items():
                if key not in new_vals or isinstance(new_vals.get(key), Mapping) and sec["name"] is None:
                    deleted.add(li)
                elif not plain_equal(to_plain(new_vals[key]), old_vals.get(key)):
                    replace[li] = [kv_line(li, key, new_vals[key])]
            added = []
            for key, v in new_vals.items():
                if key not in sec["keys"]:
                    added.append((key + sep + ini_value_to_str(v)).rstrip())
            return added

        sec_by_name = {s["name"]: s for s in self.sections}
        appended_after = {}  # line idx -> lines to insert after

        top_sec = sec_by_name[None]
        top_old = {k: orig[k] for k in self.top_keys}
        added = handle_block(top_sec, top_old, new_top)
        first_header = None
        for s in self.sections:
            if s["header"] is not None:
                first_header = s["header"]
                break

        prefix_lines = []
        if added:
            if top_sec["keys"]:
                last = max(top_sec["keys"].values())
                appended_after.setdefault(last, []).extend(added)
            else:
                prefix_lines = added + ([""] if first_header is not None else [])

        for s in self.sections:
            if s["name"] is None:
                continue
            name = s["name"]
            if name not in new_secs:
                # delete the whole section block
                start = s["header"]
                end = self._section_end(s)
                for i in range(start, end + 1):
                    deleted.add(i)
                continue
            added = handle_block(s, orig.get(name, {}), new_secs[name])
            if added:
                anchor = max(s["keys"].values()) if s["keys"] else s["header"]
                appended_after.setdefault(anchor, []).extend(added)

        out = list(prefix_lines)
        for i, line in enumerate(lines):
            if i in deleted:
                pass
            elif i in replace:
                out.extend(replace[i])
            else:
                out.append(line)
            if i in appended_after:
                out.extend(appended_after[i])

        for name, vals in new_secs.items():
            if name in sec_by_name:
                continue
            if out and out[-1].strip():
                out.append("")
            out.append("[" + name + "]")
            for k, v in vals.items():
                out.append((k + sep + ini_value_to_str(v)).rstrip())

        text = "\n".join(out)
        if self.text.endswith("\n") or not self.text:
            text += "\n"
        return text

    def _section_end(self, sec):
        idx = self.sections.index(sec)
        if idx + 1 < len(self.sections):
            end = self.sections[idx + 1]["header"] - 1
        else:
            end = len(self.lines) - 1
        # keep trailing blank/comment lines that precede the next section
        while end > sec["header"] and not self.lines[end].strip():
            end -= 1
        return end


HANDLERS = {
    "json": JsonHandler,
    "yaml": YamlHandler,
    "toml": TomlHandler,
    "ini": IniHandler,
}


# --------------------------------------------------------------------------
# Rules
# --------------------------------------------------------------------------

def apply_replace_value(data, rule, handler):
    parts = split_path(rule.get("key", ""))
    parent = navigate(data, parts)
    if parent is None or parts[-1] not in parent:
        return
    parent[parts[-1]] = handler.convert(rule.get("value"))


def apply_rename_key(data, rule, handler):
    old_parts = split_path(rule.get("old_key", ""))
    new_parts = split_path(rule.get("new_key", ""))
    if old_parts == new_parts:
        return
    parent = navigate(data, old_parts)
    if parent is None or old_parts[-1] not in parent:
        return
    # find/create destination parent
    cur = data
    for p in new_parts[:-1]:
        if p in cur:
            nxt = cur[p]
            if not isinstance(nxt, Mapping):
                return
            cur = nxt
        else:
            cur[p] = handler.new_mapping()
            cur = cur[p]
    old_last, new_last = old_parts[-1], new_parts[-1]
    value = parent[old_last]
    if cur is parent and hasattr(parent, "insert") and new_last not in parent:
        # rename in place, keeping position (ruamel CommentedMap)
        keys = list(parent.keys())
        pos = keys.index(old_last)
        del parent[old_last]
        parent.insert(pos, new_last, value)
        return
    if cur is parent and isinstance(parent, dict) and type(parent) is dict:
        items = list(parent.items())
        parent.clear()
        for k, v in items:
            if k == old_last:
                parent[new_last] = v
            elif k == new_last:
                continue
            else:
                parent[k] = v
        return
    del parent[old_last]
    cur[new_last] = value


def deep_merge(target, source, handler):
    for k, v in source.items():
        if isinstance(v, Mapping) and k in target and isinstance(target[k], Mapping):
            deep_merge(target[k], v, handler)
        else:
            target[k] = handler.convert(v)


def apply_merge_data(data, rule, handler, rel_path):
    pattern = rule.get("glob")
    if pattern is not None and not glob_match(pattern, rel_path):
        return
    src = rule.get("data")
    if not isinstance(src, Mapping):
        return
    deep_merge(data, src, handler)


# --------------------------------------------------------------------------
# Checkpoint 2 rules
# --------------------------------------------------------------------------

_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")
_TPL_RE = re.compile(r"\$\{([^}]*)\}")


def scalar_to_str(v):
    v = to_plain(v)
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return "null"
    if isinstance(v, (dict, list)):
        return json.dumps(v)
    return str(v)


def render_template(text, variables):
    def sub(m):
        name = m.group(1)
        if name in variables:
            return variables[name]
        return m.group(0)
    return _TPL_RE.sub(sub, text)


def substitute_value(value, variables):
    if isinstance(value, str):
        return render_template(value, variables)
    if isinstance(value, Mapping):
        return {k: substitute_value(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute_value(v, variables) for v in value]
    return value


def compile_component(comp):
    """Return ('any',), ('var', name), ('lit', text) or ('re', regex, names)."""
    if comp == "*":
        return ("any",)
    m = _VAR_RE.fullmatch(comp)
    if m:
        return ("var", m.group(1) or m.group(2))
    if "$" not in comp and "*" not in comp:
        return ("lit", comp)
    out, names, pos = [], [], 0
    for m in re.finditer(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)|\*", comp):
        out.append(re.escape(comp[pos:m.start()]))
        if m.group(0) == "*":
            out.append(".*?")
        else:
            name = m.group(1) or m.group(2)
            names.append(name)
            out.append("(.+?)")
        pos = m.end()
    out.append(re.escape(comp[pos:]))
    return ("re", re.compile("".join(out), re.DOTALL), names)


def _children(node):
    if isinstance(node, Mapping):
        return [(str(k), k) for k in list(node.keys())]
    if isinstance(node, list):
        return [(str(i), i) for i in range(len(node))]
    return []


def _bind(bindings, name, value):
    if name in bindings and bindings[name] != value:
        return None
    nb = dict(bindings)
    nb[name] = value
    return nb


def find_pattern_matches(data, pattern):
    comps = [compile_component(c) for c in str(pattern).split(".")]
    results = []

    def walk(node, idx, bindings):
        comp = comps[idx]
        last = idx == len(comps) - 1
        for label, key in _children(node):
            nb = None
            if comp[0] == "any":
                nb = bindings
            elif comp[0] == "var":
                nb = _bind(bindings, comp[1], label)
            elif comp[0] == "lit":
                nb = bindings if label == comp[1] else None
            else:
                m = comp[1].fullmatch(label)
                if m:
                    nb = bindings
                    for n, v in zip(comp[2], m.groups()):
                        nb = _bind(nb, n, v)
                        if nb is None:
                            break
            if nb is None:
                continue
            if last:
                results.append((node, key, nb))
            else:
                walk(node[key], idx + 1, nb)

    walk(data, 0, {})
    return results


def apply_pattern_replace(data, rule, handler):
    matches = find_pattern_matches(data, rule.get("key_pattern"))
    value = rule.get("value")
    for parent, key, bindings in matches:
        parent[key] = handler.convert(substitute_value(value, bindings))


def lookup(data, path):
    """Return (found, parent, key, value) for a dotted path (supports list indices)."""
    parts = split_path(path)
    cur = data
    parent, key = None, None
    for p in parts:
        if isinstance(cur, Mapping):
            if p not in cur:
                return False, None, None, None
            parent, key = cur, p
            cur = cur[p]
        elif isinstance(cur, list):
            if not p.isdigit() or int(p) >= len(cur):
                return False, None, None, None
            parent, key = cur, int(p)
            cur = cur[key]
        else:
            return False, None, None, None
    return True, parent, key, cur


def apply_template_string(data, rule, handler):
    found, parent, key, current = lookup(data, rule.get("key", ""))
    if not found or not isinstance(to_plain(current), str):
        return
    values = {}
    for name, path in rule.get("variables", {}).items():
        ok, _, _, v = lookup(data, path)
        if not ok:
            return
        values[name] = scalar_to_str(v)
    parent[key] = handler.convert(render_template(rule["template"], values))


def values_equal(a, b):
    a, b = to_plain(a), to_plain(b)
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(values_equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(values_equal(x, y) for x, y in zip(a, b))
    return type(a) is type(b) and a == b


CONDITION_TYPES = ("current_value_equals", "current_value_not_equals", "current_value_matches")


def apply_conditional_replace(data, rule, handler):
    found, parent, key, current = lookup(data, rule.get("key", ""))
    if not found:
        return
    cond = rule["condition"]
    if "current_value_equals" in cond and not values_equal(current, cond["current_value_equals"]):
        return
    if "current_value_not_equals" in cond and values_equal(current, cond["current_value_not_equals"]):
        return
    if "current_value_matches" in cond:
        if not re.search(cond["current_value_matches"], scalar_to_str(current)):
            return
    parent[key] = handler.convert(rule.get("value"))


def validate_rules(rules):
    for name in sorted(rules.keys()):
        rule = rules[name]
        if not isinstance(rule, Mapping):
            continue
        rtype = rule.get("type")
        prefix = "rule '%s' (%s): " % (name, rtype)
        if rtype == "pattern_replace":
            kp = rule.get("key_pattern")
            if "key_pattern" not in rule:
                fail(prefix + "missing required field 'key_pattern'")
            if not isinstance(kp, str) or not kp:
                fail(prefix + "'key_pattern' must be a non-empty string")
        elif rtype == "template_string":
            if "template" not in rule:
                fail(prefix + "missing required field 'template'")
            if not isinstance(rule["template"], str):
                fail(prefix + "'template' must be a string")
            if "variables" not in rule:
                fail(prefix + "missing required field 'variables'")
            variables = rule["variables"]
            if not isinstance(variables, Mapping):
                fail(prefix + "'variables' must be an object mapping names to key paths")
            for vname, vpath in variables.items():
                if not isinstance(vpath, str):
                    fail(prefix + "variable '%s' must be a string key path" % vname)
        elif rtype == "conditional_replace":
            cond = rule.get("condition")
            if "condition" not in rule:
                fail(prefix + "missing required field 'condition'")
            if not isinstance(cond, Mapping):
                fail(prefix + "'condition' must be an object")
            if not any(c in cond for c in CONDITION_TYPES):
                fail(prefix + "'condition' must contain at least one of " + ", ".join(CONDITION_TYPES))
            if "current_value_matches" in cond:
                pat = cond["current_value_matches"]
                if not isinstance(pat, str):
                    fail(prefix + "'current_value_matches' must be a regex string")
                try:
                    re.compile(pat)
                except re.error as e:
                    fail(prefix + "invalid regex in 'current_value_matches': %s" % e)


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def fail(msg):
    sys.stderr.write("Error: " + msg + "\n")
    sys.exit(1)


def collect_files(target):
    result = []
    for root, dirs, files in os.walk(target):
        dirs.sort()
        for f in files:
            ext = os.path.splitext(f)[1].lower()
            if ext not in SUPPORTED_EXTS:
                continue
            full = os.path.join(root, f)
            if not os.path.isfile(full):
                continue
            rel = os.path.relpath(full, target).replace(os.sep, "/")
            result.append((rel, full, SUPPORTED_EXTS[ext]))
    result.sort(key=lambda t: t[0])
    return result


def main(argv):
    if len(argv) != 2:
        sys.stderr.write("Usage: python migrate.py rules.json /path/to/configs\n")
        sys.exit(1)
    rules_path, target = argv
    if not os.path.isfile(rules_path):
        fail("rules file not found: " + rules_path)
    try:
        with open(rules_path, "r", encoding="utf-8") as fh:
            rules = json.load(fh)
    except (ValueError, UnicodeDecodeError):
        fail("invalid JSON in rules file: " + rules_path)
    except OSError:
        fail("rules file not found: " + rules_path)
    if not isinstance(rules, dict):
        fail("invalid rules file: " + rules_path)
    validate_rules(rules)
    if not os.path.isdir(target):
        fail("target directory not found: " + target)

    # Parse every file first so we fail before modifying anything.
    loaded = []
    for rel, full, fmt in collect_files(target):
        display = os.path.join(target, rel)
        try:
            with open(full, "r", encoding="utf-8") as fh:
                text = fh.read()
        except (OSError, UnicodeDecodeError):
            fail("failed to parse " + display)
        handler = HANDLERS[fmt](text)
        try:
            data = handler.load()
        except ParseError:
            fail("failed to parse " + display)
        except Exception:
            fail("failed to parse " + display)
        loaded.append((rel, full, fmt, handler, data))

    rule_names = sorted(rules.keys())
    for rel, full, fmt, handler, data in loaded:
        if not isinstance(data, Mapping):
            continue
        applied = []
        for name in rule_names:
            rule = rules[name]
            if not isinstance(rule, Mapping):
                continue
            rtype = rule.get("type")
            before = to_plain(data)
            if rtype == "replace_value":
                apply_replace_value(data, rule, handler)
            elif rtype == "rename_key":
                apply_rename_key(data, rule, handler)
            elif rtype == "merge_data":
                apply_merge_data(data, rule, handler, rel)
            elif rtype == "pattern_replace":
                apply_pattern_replace(data, rule, handler)
            elif rtype == "template_string":
                apply_template_string(data, rule, handler)
            elif rtype == "conditional_replace":
                apply_conditional_replace(data, rule, handler)
            else:
                continue
            if fmt == "toml":
                _strip_none(data)
            after = to_plain(data)
            if not plain_equal(before, after):
                applied.append(name)
        if applied:
            out = handler.dump(data)
            with open(full, "w", encoding="utf-8", newline="") as fh:
                fh.write(out)
            sys.stdout.write(json.dumps(
                {"event": "file_updated", "file": rel, "rules_applied": applied}
            ) + "\n")
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
