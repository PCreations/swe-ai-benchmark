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

def glob_to_regex(pattern, braces=False):
    """Translate a Unix shell-style glob (with ** support) into a regex."""
    i, n = 0, len(pattern)
    out = []
    depth = 0
    while i < n:
        c = pattern[i]
        if braces and c == "{":
            out.append("(?:")
            depth += 1
        elif braces and c == "}" and depth:
            out.append(")")
            depth -= 1
        elif braces and c == "," and depth:
            out.append("|")
        elif c == "*":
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


def glob_is_valid(pattern):
    """Return False for globs with unbalanced braces or brackets."""
    if not isinstance(pattern, str) or not pattern:
        return False
    depth = 0
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "\\":
            i += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            if depth == 0:
                return False
            depth -= 1
        elif c == "[":
            j = i + 1
            if j < n and pattern[j] in "!^":
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            if j >= n:
                return False
            i = j
        elif c == "]":
            return False
        i += 1
    if depth != 0:
        return False
    try:
        glob_to_regex(pattern, braces=True)
    except re.error:
        return False
    return True


def file_glob_match(pattern, rel_path):
    pattern = pattern.replace("\\", "/")
    while pattern.startswith("./"):
        pattern = pattern[2:]
    return glob_to_regex(pattern, braces=True).match(rel_path) is not None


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
    if "[" in str(rule.get("key", "")):
        for parent, key in resolve_path(data, rule.get("key", "")):
            parent[key] = handler.convert(rule.get("value"))
        return
    parts = split_path(rule.get("key", ""))
    parent = navigate(data, parts)
    if parent is None or parts[-1] not in parent:
        return
    parent[parts[-1]] = handler.convert(rule.get("value"))


def _rename_in_place(parent, old_last, new_last):
    value = parent[old_last]
    if hasattr(parent, "insert") and new_last not in parent:
        keys = list(parent.keys())
        pos = keys.index(old_last)
        del parent[old_last]
        parent.insert(pos, new_last, value)
        return
    if type(parent) is dict:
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
    parent[new_last] = value


def apply_rename_key(data, rule, handler):
    ok, nk = str(rule.get("old_key", "")), str(rule.get("new_key", ""))
    if "[" in ok or "[" in nk:
        if ok == nk:
            return
        op, np_ = split_pattern(ok), split_pattern(nk)
        if len(op) != len(np_) or op[:-1] != np_[:-1] or op[-1][1] or np_[-1][1]:
            return
        old_last, new_last = op[-1][0], np_[-1][0]
        for parent, key in resolve_path(data, ok):
            if isinstance(parent, Mapping) and key == old_last:
                _rename_in_place(parent, old_last, new_last)
        return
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


def split_pattern(pattern):
    """Split a pattern into dot-separated parts, honoring [...] brackets.

    Returns a list of (name, [selectors]) where name may be None (bare
    selector at the start) and selectors are raw bracket contents.
    """
    pattern = str(pattern)
    parts = []
    name, sels = [], []
    i, n = 0, len(pattern)
    started = False
    while i < n:
        c = pattern[i]
        if c == "[":
            j = pattern.find("]", i + 1)
            if j < 0:
                name.append(pattern[i:])
                break
            sels.append(pattern[i + 1:j])
            i = j + 1
            started = True
            continue
        if c == ".":
            parts.append(("".join(name) if (name or not sels) else None, sels))
            name, sels = [], []
            i += 1
            continue
        if sels:
            # text after a bracket without a dot: treat literally
            name.append("[" + "][".join(sels) + "]")
            sels = []
        name.append(c)
        i += 1
    parts.append(("".join(name) if (name or not sels) else None, sels))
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


def compile_selector(sel):
    s = sel.strip()
    if s == "*":
        return ("all",)
    if re.fullmatch(r"-?\d+", s):
        return ("idx", int(s))
    if s.startswith("?"):
        conds = []
        for c in s[1:].split("&"):
            if "=" not in c:
                return ("none",)
            k, v = c.split("=", 1)
            k, v = k.strip(), v.strip()
            conds.append((k, v, parse_filter_value(v)))
        return ("filter", conds)
    return ("none",)


def filter_matches(elem, conds):
    if not isinstance(elem, Mapping):
        return False
    for key, raw, val in conds:
        if key not in elem:
            return False
        cur = elem[key]
        if values_equal(cur, val):
            continue
        pc = to_plain(cur)
        if isinstance(pc, str) and pc == raw:
            continue
        return False
    return True


def selector_children(node, sel):
    """Yield list indices of node selected by sel."""
    if not isinstance(node, list):
        return []
    if sel[0] == "all":
        return list(range(len(node)))
    if sel[0] == "idx":
        i = sel[1]
        if i < 0:
            i += len(node)
        return [i] if 0 <= i < len(node) else []
    if sel[0] == "filter":
        return [i for i, e in enumerate(node) if filter_matches(e, sel[1])]
    return []


def compile_pattern(pattern, literal=False):
    steps = []
    for name, sels in split_pattern(pattern):
        if name is not None:
            steps.append(("key", ("lit", name) if literal else compile_component(name)))
        for s in sels:
            steps.append(("sel", compile_selector(s)))
    return steps


def find_pattern_matches(data, pattern, literal=False):
    steps = compile_pattern(pattern, literal)
    results = []

    def walk(node, idx, bindings):
        kind, comp = steps[idx]
        last = idx == len(steps) - 1
        if kind == "sel":
            for i in selector_children(node, comp):
                if last:
                    results.append((node, i, bindings))
                else:
                    walk(node[i], idx + 1, bindings)
            return
        if literal and comp[0] == "lit":
            # strict path: mapping key, or numeric index into a list
            label = comp[1]
            if isinstance(node, Mapping):
                if label not in node:
                    return
                key = label
            elif isinstance(node, list):
                if not label.isdigit() or int(label) >= len(node):
                    return
                key = int(label)
            else:
                return
            if last:
                results.append((node, key, bindings))
            else:
                walk(node[key], idx + 1, bindings)
            return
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

    if steps:
        walk(data, 0, {})
    return results


def resolve_path(data, path):
    """Return list of (parent, key) matching a concrete (non-glob) path."""
    return [(p, k) for p, k, _ in find_pattern_matches(data, path, literal=True)]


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
    targets = [(p, k) for p, k in resolve_path(data, rule.get("key", ""))
               if isinstance(to_plain(p[k]), str)]
    if not targets:
        return
    values = {}
    for name, path in rule.get("variables", {}).items():
        found = resolve_path(data, path)
        if not found:
            return
        p, k = found[0]
        values[name] = scalar_to_str(p[k])
    rendered = render_template(rule["template"], values)
    for parent, key in targets:
        parent[key] = handler.convert(rendered)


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
    cond = rule["condition"]
    for parent, key in resolve_path(data, rule.get("key", "")):
        current = parent[key]
        if "current_value_equals" in cond and not values_equal(current, cond["current_value_equals"]):
            continue
        if "current_value_not_equals" in cond and values_equal(current, cond["current_value_not_equals"]):
            continue
        if "current_value_matches" in cond:
            if not re.search(cond["current_value_matches"], scalar_to_str(current)):
                continue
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
# Inheritance
# --------------------------------------------------------------------------

INHERIT_EXTS = {"yaml": "yaml", "yml": "yaml", "json": "json", "toml": "toml", "ini": "ini"}


def load_inheritance_config(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError, UnicodeDecodeError):
        fail("invalid inheritance config: " + path)
    if not isinstance(cfg, dict):
        fail("invalid inheritance config: " + path)
    result = {}
    for ext, spec in cfg.items():
        key = str(ext).lower().lstrip(".")
        if key not in INHERIT_EXTS:
            fail("invalid inheritance config: " + path)
        if not isinstance(spec, dict):
            fail("invalid inheritance config: " + path)
        pat = spec.get("pattern")
        if not isinstance(pat, str) or not pat or any(p == "" for p in pat.split(".")):
            fail("invalid inheritance config: " + path)
        result[key] = pat
    return result


def inheritance_pattern(inh, fmt, ext):
    if ext in inh:
        return inh[ext]
    if fmt == "yaml":
        for k in ("yaml", "yml"):
            if k in inh:
                return inh[k]
    if fmt in inh:
        return inh[fmt]
    return None


def get_directive(data, pattern):
    parts = pattern.split(".")
    parent = navigate(data, parts)
    if parent is None or parts[-1] not in parent:
        return None
    return parent[parts[-1]]


def remove_directive(data, pattern):
    parts = pattern.split(".")
    chain = [data]
    cur = data
    for p in parts[:-1]:
        if not isinstance(cur, Mapping) or p not in cur:
            return
        cur = cur[p]
        chain.append(cur)
    if not isinstance(cur, Mapping) or parts[-1] not in cur:
        return
    del cur[parts[-1]]
    # remove empty parents
    for i in range(len(parts) - 1, 0, -1):
        node = chain[i]
        if isinstance(node, Mapping) and len(node) == 0:
            del chain[i - 1][parts[i - 1]]
        else:
            break


def merge_parent(child, parent, handler):
    """Merge parent into child in place; child values win."""
    for k, v in parent.items():
        if k in child:
            cv = child[k]
            if isinstance(cv, Mapping) and isinstance(v, Mapping):
                merge_parent(cv, v, handler)
        else:
            child[k] = handler.convert(v)


class InheritanceResolver(object):
    def __init__(self, inh, keep_directive=False):
        self.inh = inh
        self.keep_directive = keep_directive

    def _pattern_for(self, path, default_fmt):
        ext = os.path.splitext(path)[1].lower().lstrip(".")
        fmt = SUPPORTED_EXTS.get("." + ext, default_fmt)
        return fmt, inheritance_pattern(self.inh, fmt, ext)

    def resolve(self, data, full, display, handler, fmt):
        """Resolve inheritance of an already-loaded file in place."""
        self._resolve(data, full, handler, fmt, [(os.path.realpath(full), os.path.basename(display))])

    def _resolve(self, data, full, handler, fmt, stack):
        _, pattern = self._pattern_for(full, fmt)
        if pattern is None or not isinstance(data, Mapping):
            return
        ref = get_directive(data, pattern)
        if ref is None or not isinstance(to_plain(ref), str):
            return
        ref = str(to_plain(ref))
        ppath = os.path.normpath(os.path.join(os.path.dirname(full), ref))
        if not os.path.isfile(ppath):
            return  # leave directive in place
        real = os.path.realpath(ppath)
        name = os.path.basename(ref)
        for i, (r, _) in enumerate(stack):
            if r == real:
                chain = [n for _, n in stack] + [name]
                fail("circular dependency detected: " + " -> ".join(chain))
        pfmt = SUPPORTED_EXTS.get(os.path.splitext(ppath)[1].lower(), fmt)
        try:
            with open(ppath, "r", encoding="utf-8") as fh:
                text = fh.read()
            phandler = HANDLERS[pfmt](text)
            pdata = phandler.load()
        except Exception:
            fail("failed to parse parent config: " + ref)
        if not isinstance(pdata, Mapping):
            fail("failed to parse parent config: " + ref)
        self._resolve(pdata, ppath, phandler, pfmt, stack + [(real, name)])
        if not self.keep_directive:
            remove_directive(data, pattern)
        merge_parent(data, to_plain(pdata), handler)


def toml_blank_before_tables(text):
    lines = text.split("\n")
    out = []
    for line in lines:
        if re.match(r"^\s*\[\[?[^\[\]=]+\]\]?\s*(#.*)?$", line) and out and out[-1].strip():
            out.append("")
        out.append(line)
    return "\n".join(out)

# --------------------------------------------------------------------------
# File relocation (checkpoint 4)
# --------------------------------------------------------------------------

FILE_RULE_TYPES = ("path_rename", "content_rename", "relocate_files")
_PATH_TOKEN_RE = re.compile(r"\*\*|\*|\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


def is_file_rule(rule):
    return isinstance(rule, Mapping) and (
        rule.get("scope") == "file" or rule.get("type") in FILE_RULE_TYPES)


def clean_rel(path):
    path = str(path).replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    return path


def compile_path_pattern(pattern):
    """Compile a path pattern into (regex, [(kind, name)]) where kind is
    'var' or 'wild'."""
    pattern = clean_rel(pattern).strip("/")
    out, groups, pos = [], [], 0
    for m in _PATH_TOKEN_RE.finditer(pattern):
        out.append(re.escape(pattern[pos:m.start()]))
        tok = m.group(0)
        if tok == "**":
            # '**/' may match zero directories
            if pattern[m.end():m.end() + 1] == "/" and (m.start() == 0 or pattern[m.start() - 1] == "/"):
                out.append("((?:[^/]+/)*)")
                groups.append(("wild", None))
                pos = m.end() + 1
                continue
            out.append("(.*)")
            groups.append(("wild", None))
        elif tok == "*":
            out.append("([^/]*)")
            groups.append(("wild", None))
        else:
            out.append("([^/]+)")
            groups.append(("var", m.group(1) or m.group(2)))
        pos = m.end()
    out.append(re.escape(pattern[pos:]))
    return re.compile("^" + "".join(out) + "$", re.DOTALL), groups


def match_path_pattern(compiled, rel):
    regex, groups = compiled
    m = regex.match(rel)
    if not m:
        return None
    variables, wilds = {}, []
    for (kind, name), val in zip(groups, m.groups()):
        if kind == "wild":
            wilds.append(val)
        else:
            if name in variables and variables[name] != val:
                return None
            variables[name] = val
    return variables, wilds


def render_path(template, variables, wilds=()):
    wilds = list(wilds)

    def sub(m):
        tok = m.group(0)
        if tok in ("*", "**"):
            if wilds:
                return wilds.pop(0)
            return tok
        name = m.group(1) or m.group(2)
        if name in variables:
            return variables[name]
        return tok
    return _PATH_TOKEN_RE.sub(sub, str(template))


def norm_rel(path):
    """Normalise a target-relative path; return None if it escapes the root."""
    p = os.path.normpath(clean_rel(path)).replace(os.sep, "/")
    if p in (".", "") or p == ".." or p.startswith("../") or os.path.isabs(p):
        return None
    return p


def validate_file_rules(rules):
    for name in sorted(rules.keys()):
        rule = rules[name]
        if not is_file_rule(rule):
            continue
        rtype = rule.get("type")
        prefix = "rule '%s' (%s): " % (name, rtype)
        if rtype not in FILE_RULE_TYPES:
            continue
        required = {
            "path_rename": ("path_pattern", "new_path"),
            "content_rename": ("file_pattern", "variables", "new_path"),
            "relocate_files": ("source_pattern", "destination"),
        }[rtype]
        for field in required:
            if field not in rule:
                fail(prefix + "missing required field '%s'" % field)
        if rtype == "content_rename":
            if not glob_is_valid(rule["file_pattern"]):
                fail("invalid file pattern in rule '%s': %s" % (name, rule["file_pattern"]))
            if not isinstance(rule["variables"], Mapping):
                fail(prefix + "'variables' must be an object mapping names to key paths")
            for vname, vpath in rule["variables"].items():
                if not isinstance(vpath, str):
                    fail(prefix + "variable '%s' must be a string key path" % vname)
        for field in required:
            if field != "variables" and (not isinstance(rule[field], str) or not rule[field]):
                fail(prefix + "'%s' must be a non-empty string" % field)


def extract_content_vars(data, variables):
    values = {}
    for vname, vpath in variables.items():
        if not isinstance(data, Mapping):
            return None
        found = resolve_path(data, vpath)
        if not found:
            return None
        p, k = found[0]
        v = to_plain(p[k])
        if v is None or isinstance(v, (dict, list)):
            return None
        values[vname] = scalar_to_str(v)
    return values


def plan_relocations(rules, entries, target):
    """Compute file moves.

    entries: list of dicts with keys 'orig' (original rel path), 'cur'
    (current rel path, updated in place) and 'data'.
    Returns the list of (from, to) relocation events.  Fails on collision
    before anything is touched on disk.
    """
    events = []
    managed = set(e["orig"] for e in entries)
    for name in sorted(rules.keys()):
        rule = rules[name]
        if not is_file_rule(rule):
            continue
        rtype = rule.get("type")
        moves = []  # (entry, new_rel)
        if rtype == "path_rename":
            comp = compile_path_pattern(rule["path_pattern"])
            for e in entries:
                m = match_path_pattern(comp, e["cur"])
                if m is None:
                    continue
                new = norm_rel(render_path(rule["new_path"], m[0], m[1]))
                if new is not None:
                    moves.append((e, new))
        elif rtype == "relocate_files":
            comp = compile_path_pattern(rule["source_pattern"])
            dest = str(rule["destination"])
            for e in entries:
                m = match_path_pattern(comp, e["cur"])
                if m is None:
                    continue
                rendered = render_path(dest, m[0], m[1])
                last = clean_rel(rendered).rstrip("/").split("/")[-1]
                as_file = (not rendered.endswith("/") and _PATH_TOKEN_RE.search(dest)
                           and os.path.splitext(last)[1].lower() in SUPPORTED_EXTS)
                if as_file:
                    new = norm_rel(rendered)
                else:
                    base = clean_rel(rendered).rstrip("/")
                    fname = e["cur"].split("/")[-1]
                    new = norm_rel(base + "/" + fname if base else fname)
                if new is not None:
                    moves.append((e, new))
        elif rtype == "content_rename":
            pattern = rule["file_pattern"]
            for e in entries:
                if not file_glob_match(pattern, e["cur"]):
                    continue
                values = extract_content_vars(e["data"], rule["variables"])
                if values is None:
                    continue
                rendered = render_template(str(rule["new_path"]), values)
                d = os.path.dirname(e["cur"])
                new = norm_rel(d + "/" + rendered if d else rendered)
                if new is not None:
                    moves.append((e, new))
        else:
            continue
        moves = [(e, new) for e, new in moves if new != e["cur"]]
        if not moves:
            continue
        moving = set(e["cur"] for e, _ in moves)
        current = set(e["cur"] for e in entries)
        seen = set()
        for e, new in sorted(moves, key=lambda t: t[0]["cur"]):
            if new in seen:
                fail("destination already exists: " + new)
            seen.add(new)
            if new in current and new not in moving:
                fail("destination already exists: " + new)
            if new not in current:
                full = os.path.join(target, new)
                # files on disk that are not managed config files (or managed
                # files that already moved away) still count as collisions
                if os.path.lexists(full) and new not in managed:
                    fail("destination already exists: " + new)
                if os.path.lexists(full) and os.path.isdir(full):
                    fail("destination already exists: " + new)
        for e, new in sorted(moves, key=lambda t: t[0]["cur"]):
            events.append((e["cur"], new))
            e["cur"] = new
    # final collision safety: two entries ending at the same place
    finals = {}
    for e in entries:
        if e["cur"] in finals:
            fail("destination already exists: " + e["cur"])
        finals[e["cur"]] = e
    # a directory must not be needed where a file will remain (or vice versa)
    final_paths = set(finals)
    for p in final_paths:
        parts = p.split("/")
        for i in range(1, len(parts)):
            prefix = "/".join(parts[:i])
            if prefix in final_paths:
                fail("destination already exists: " + p)
            full = os.path.join(target, prefix)
            if os.path.isfile(full) and prefix not in managed:
                fail("destination already exists: " + p)
    return events


def set_directive(data, pattern, value):
    parts = pattern.split(".")
    parent = navigate(data, parts)
    if parent is not None and parts[-1] in parent:
        parent[parts[-1]] = value


def update_inheritance_refs(inh, entries, target):
    """Rewrite inheritance directives after relocation.  Returns the list of
    entries that changed."""
    by_orig = {e["orig"]: e for e in entries}
    changed = []
    for e in entries:
        data = e["data"]
        if not isinstance(data, Mapping):
            continue
        ext = os.path.splitext(e["orig"])[1].lower().lstrip(".")
        pattern = inheritance_pattern(inh, e["fmt"], ext)
        if pattern is None:
            continue
        ref = get_directive(data, pattern)
        if ref is None or not isinstance(to_plain(ref), str):
            continue
        ref = str(to_plain(ref))
        if not ref or os.path.isabs(ref):
            continue
        old_dir = os.path.dirname(e["orig"])
        old_target = norm_rel(os.path.join(old_dir, ref) if old_dir else ref)
        if old_target is None:
            continue  # outside the target directory
        if old_target in by_orig:
            new_target = by_orig[old_target]["cur"]
        elif os.path.isfile(os.path.join(target, old_target)):
            new_target = old_target
        else:
            continue
        if new_target == old_target and e["cur"] == e["orig"]:
            continue
        new_dir = os.path.dirname(e["cur"]) or "."
        new_ref = os.path.relpath(new_target, new_dir).replace(os.sep, "/")
        if new_ref == ref:
            continue
        set_directive(data, pattern, new_ref)
        changed.append(e)
    return changed


def reload_entry(entry):
    """Discard in-memory changes (e.g. inheritance merges) of an entry."""
    with open(entry["full"], "r", encoding="utf-8") as fh:
        text = fh.read()
    handler = HANDLERS[entry["fmt"]](text)
    entry["handler"] = handler
    entry["data"] = handler.load()


def find_parent_files(inh, loaded, target):
    """Return rel paths of files referenced as inheritance parents."""
    rels = set(rel for rel, _, _, _, _ in loaded)
    result = set()
    for rel, full, fmt, handler, data in loaded:
        try:
            with open(full, "r", encoding="utf-8") as fh:
                raw = HANDLERS[fmt](fh.read()).load()
        except Exception:
            continue
        if not isinstance(raw, Mapping):
            continue
        ext = os.path.splitext(rel)[1].lower().lstrip(".")
        pattern = inheritance_pattern(inh, fmt, ext)
        if pattern is None:
            continue
        ref = get_directive(raw, pattern)
        if ref is None or not isinstance(to_plain(ref), str):
            continue
        d = os.path.dirname(rel)
        tgt = norm_rel(os.path.join(d, str(to_plain(ref))) if d else str(to_plain(ref)))
        if tgt in rels and tgt != rel:
            result.add(tgt)
    return result


def remove_empty_dirs(target, rel_dirs):
    root = os.path.realpath(target)
    for d in sorted(rel_dirs, key=lambda x: -x.count("/")):
        cur = d
        while cur:
            full = os.path.join(target, cur)
            if os.path.realpath(full) == root:
                break
            try:
                if os.path.isdir(full) and not os.listdir(full):
                    os.rmdir(full)
                else:
                    break
            except OSError:
                break
            cur = os.path.dirname(cur)


# --------------------------------------------------------------------------
# Validation (checkpoint 5)
# --------------------------------------------------------------------------

VALIDATION_TYPES = ("require_keys", "validate_type", "validate_value", "unique_array_values")
SUPPORTED_TYPES = ("string", "number", "boolean", "array", "object", "null")


def is_validation_rule(rule):
    return isinstance(rule, Mapping) and rule.get("scope") == "validation"


def _fmt_part(name, sels):
    return (name or "") + "".join("[" + s + "]" for s in sels)


def _join_path(prefix, piece):
    if not prefix:
        return piece
    if piece.startswith("["):
        return prefix + piece
    return prefix + "." + piece


def walk_path(data, path):
    """Resolve a (possibly array-pattern) key path.

    Returns (found, missing): found is a list of (concrete_path, value),
    missing is a list of concrete paths that could not be resolved.
    """
    path = str(path)
    parts = split_pattern(path)
    has_sel = any(sels for _, sels in parts)
    found, missing = [], []

    def rest_str(pi, si):
        pieces = []
        for j in range(pi, len(parts)):
            name, sels = parts[j]
            if j == pi:
                pieces.append(("" if si > 0 else (name or "")) +
                              "".join("[" + s + "]" for s in sels[si:]))
            else:
                pieces.append(_fmt_part(name, sels))
        out = ""
        for p in pieces:
            out = _join_path(out, p) if out else p
        return out

    def walk(node, pi, prefix):
        if pi == len(parts):
            found.append((prefix, node))
            return
        name, sels = parts[pi]
        if name is not None:
            if isinstance(node, Mapping) and name in node:
                node = node[name]
            elif isinstance(node, list) and name.isdigit() and int(name) < len(node):
                node = node[int(name)]
            else:
                missing.append(_join_path(prefix, rest_str(pi, 0)))
                return
            prefix = _join_path(prefix, name)
        nodes = [(node, prefix)]
        for si, s in enumerate(sels):
            sel = compile_selector(s)
            nxt = []
            for n, pfx in nodes:
                if sel[0] == "idx":
                    idxs = selector_children(n, sel)
                    if not idxs:
                        missing.append(pfx + rest_str(pi, si))
                        continue
                else:
                    idxs = selector_children(n, sel)
                    if not isinstance(n, list):
                        missing.append(pfx + rest_str(pi, si))
                        continue
                for i in idxs:
                    nxt.append((n[i], "%s[%d]" % (pfx, i)))
            nodes = nxt
        for n, pfx in nodes:
            walk(n, pi + 1, pfx)

    walk(data, 0, "")
    if not has_sel:
        # plain path: report as written
        found = [(path, v) for _, v in found]
        missing = [path] if missing else []
    return found, missing


def type_name(v):
    v = to_plain(v)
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
    return "string"


def fmt_value(v):
    v = to_plain(v)
    if isinstance(v, str):
        return "'" + v + "'"
    return scalar_to_str(v)


def is_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def check_rule_definitions(rules):
    for name in sorted(rules.keys()):
        rule = rules[name]
        if not is_validation_rule(rule):
            continue
        rtype = rule.get("type")
        prefix = "rule '%s' (%s): " % (name, rtype)
        if rtype not in VALIDATION_TYPES:
            fail(prefix + "unknown validation rule type")
        if rtype == "require_keys":
            keys = rule.get("keys")
            if not isinstance(keys, list) or not all(isinstance(k, str) and k for k in keys):
                fail(prefix + "'keys' must be a list of non-empty strings")
        elif rtype == "validate_type":
            if not isinstance(rule.get("key"), str) or not rule.get("key"):
                fail(prefix + "'key' must be a non-empty string")
            if rule.get("expected_type") not in SUPPORTED_TYPES:
                fail(prefix + "'expected_type' must be one of " + ", ".join(SUPPORTED_TYPES))
        elif rtype == "validate_value":
            if not isinstance(rule.get("key"), str) or not rule.get("key"):
                fail(prefix + "'key' must be a non-empty string")
            c = rule.get("constraint")
            if not isinstance(c, Mapping):
                fail(prefix + "'constraint' must be an object")
            if "enum" in c and not isinstance(c["enum"], list):
                fail(prefix + "'enum' must be a list")
            for k in ("min", "max"):
                if k in c and not is_number(c[k]):
                    fail(prefix + "'%s' must be a number" % k)
            for k in ("length_min", "length_max"):
                if k in c and not is_number(c[k]):
                    fail(prefix + "'%s' must be a number" % k)
            if "pattern" in c:
                if not isinstance(c["pattern"], str):
                    fail(prefix + "'pattern' must be a regex string")
                try:
                    re.compile(c["pattern"])
                except re.error as e:
                    fail(prefix + "invalid regex in 'pattern': %s" % e)
        elif rtype == "unique_array_values":
            for k in ("array_path", "field"):
                if not isinstance(rule.get(k), str) or not rule.get(k):
                    fail(prefix + "'%s' must be a non-empty string" % k)


def _num_str(v):
    return scalar_to_str(v)


def run_validation_rule(data, rule):
    """Return list of error messages for one rule against one config."""
    rtype = rule.get("type")
    errors = []
    if rtype == "require_keys":
        for key in rule.get("keys", []):
            _, missing = walk_path(data, key)
            for m in missing:
                errors.append("missing required key: " + m)
    elif rtype == "validate_type":
        expected = rule["expected_type"]
        found, _ = walk_path(data, rule["key"])
        for path, v in found:
            got = type_name(v)
            if got != expected:
                errors.append("expected type %s at key '%s', got %s" % (expected, path, got))
    elif rtype == "validate_value":
        c = rule["constraint"]
        found, _ = walk_path(data, rule["key"])
        for path, raw in found:
            v = to_plain(raw)
            if "enum" in c and not any(values_equal(v, e) for e in c["enum"]):
                errors.append("value %s at key '%s' not in allowed values: [%s]" % (
                    fmt_value(v), path, ", ".join(scalar_to_str(e) for e in c["enum"])))
            if is_number(v):
                if "min" in c and v < c["min"]:
                    errors.append("value %s at key '%s' is less than min: %s" % (
                        _num_str(v), path, _num_str(c["min"])))
                if "max" in c and v > c["max"]:
                    errors.append("value %s at key '%s' exceeds max: %s" % (
                        _num_str(v), path, _num_str(c["max"])))
            if "pattern" in c:
                s = scalar_to_str(v)
                if not re.search(c["pattern"], s):
                    errors.append("value '%s' at key '%s' does not match pattern: %s" % (
                        s, path, c["pattern"]))
            if isinstance(v, (str, list)):
                n = len(v)
                if "length_min" in c and n < c["length_min"]:
                    errors.append("value at key '%s' length %d is less than min length: %s" % (
                        path, n, _num_str(c["length_min"])))
                if "length_max" in c and n > c["length_max"]:
                    errors.append("value at key '%s' length %d exceeds max length: %s" % (
                        path, n, _num_str(c["length_max"])))
    elif rtype == "unique_array_values":
        found, _ = walk_path(data, rule["array_path"])
        field = rule["field"]
        for path, arr in found:
            if not isinstance(arr, list):
                continue
            seen, dups = set(), []
            for elem in arr:
                vals, _ = walk_path(elem, field)
                if not vals:
                    continue
                v = to_plain(vals[0][1])
                key = (type_name(v), json.dumps(v, sort_keys=True))
                if key in seen:
                    if key not in [d[0] for d in dups]:
                        dups.append((key, v))
                else:
                    seen.add(key)
            if dups:
                errors.append("duplicate values for field '%s' in array at '%s': %s" % (
                    field, path, ", ".join(scalar_to_str(v) for _, v in dups)))
    return errors


def run_validation(validation_rules, loaded):
    events = []
    names = sorted(validation_rules.keys())
    for rel, full, fmt, handler, data in loaded:
        for name in names:
            for msg in run_validation_rule(data, validation_rules[name]):
                events.append({"event": "validation_failed", "file": rel,
                               "rule": name, "error": msg})
    return events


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
    positional = []
    inh_path = None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--inheritance":
            if i + 1 >= len(argv):
                sys.stderr.write("Usage: python migrate.py rules.json /path/to/configs [--inheritance inheritance.json]\n")
                sys.exit(1)
            inh_path = argv[i + 1]
            i += 2
            continue
        if a.startswith("--inheritance="):
            inh_path = a[len("--inheritance="):]
            i += 1
            continue
        positional.append(a)
        i += 1
    if len(positional) != 2:
        sys.stderr.write("Usage: python migrate.py rules.json /path/to/configs [--inheritance inheritance.json]\n")
        sys.exit(1)
    rules_path, target = positional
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
    validate_file_rules(rules)
    check_rule_definitions(rules)
    inh = load_inheritance_config(inh_path) if inh_path is not None else None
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

    validation_rules = {n: r for n, r in rules.items() if is_validation_rule(r)}
    file_rules = {n: r for n, r in rules.items()
                  if is_file_rule(r) and not is_validation_rule(r)}
    content_rules = {n: r for n, r in rules.items()
                     if not is_file_rule(r) and not is_validation_rule(r)}
    has_file_rules = bool(file_rules)

    # Phase 1: resolve inheritance for every file before writing anything.
    inherited = set()
    if inh:
        resolver = InheritanceResolver(inh, keep_directive=has_file_rules)
        for rel, full, fmt, handler, data in loaded:
            if not isinstance(data, Mapping):
                continue
            before = to_plain(data)
            resolver.resolve(data, full, rel, handler, fmt)
            if fmt == "toml":
                _strip_none(data)
            if not plain_equal(before, to_plain(data)):
                inherited.add(rel)
    # Validation phase: runs on merged configs, before any transformation.
    if validation_rules:
        failures = run_validation(validation_rules, loaded)
        if failures:
            for ev in failures:
                sys.stdout.write(json.dumps(ev) + "\n")
            sys.stdout.flush()
            return 1

    resolved_only = set()
    parents = set()
    if has_file_rules:
        # With file relocation the directive is kept; inheritance-only
        # changes are not written on their own.
        resolved_only = inherited
        inherited = set()
        if inh:
            parents = find_parent_files(inh, loaded, target)

    # Phase 2: content transformations (in memory).
    events = []
    entries = []
    rule_names = sorted(content_rules.keys())
    for rel, full, fmt, handler, data in loaded:
        entry = {"orig": rel, "cur": rel, "full": full, "fmt": fmt,
                 "handler": handler, "data": data, "dirty": False}
        entries.append(entry)
        if not isinstance(data, Mapping) or rel in parents:
            if rel in resolved_only:
                reload_entry(entry)
            continue
        applied = []
        for name in rule_names:
            rule = content_rules[name]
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
        if not applied and rel in resolved_only:
            reload_entry(entry)
        if applied or rel in inherited:
            entry["dirty"] = True
            events.append({"event": "file_updated", "file": rel, "rules_applied": applied})

    # Phase 3: plan relocations (validated before touching the disk).
    relocations = plan_relocations(file_rules, entries, target) if has_file_rules else []
    ref_updates = []
    if relocations and inh:
        ref_updates = update_inheritance_refs(inh, entries, target)
        for e in ref_updates:
            e["dirty"] = True

    def render(e):
        out = e["handler"].dump(e["data"])
        if e["fmt"] == "toml" and e["orig"] in inherited:
            out = toml_blank_before_tables(out)
        return out

    # Write content changes in place, then move files.
    for e in entries:
        if e["dirty"]:
            with open(e["full"], "w", encoding="utf-8", newline="") as fh:
                fh.write(render(e))
    moved = [e for e in entries if e["cur"] != e["orig"]]
    if moved:
        import shutil
        import uuid
        staged = []
        token = uuid.uuid4().hex
        for e in moved:
            tmp = e["full"] + ".migrate-" + token
            os.rename(e["full"], tmp)
            staged.append((e, tmp))
        for e, tmp in staged:
            dest = os.path.join(target, e["cur"])
            ddir = os.path.dirname(dest)
            if ddir:
                os.makedirs(ddir, exist_ok=True)
            shutil.move(tmp, dest)
        remove_empty_dirs(target, set(os.path.dirname(e["orig"]) for e in moved
                                      if os.path.dirname(e["orig"])))

    for frm, to in relocations:
        events.append({"event": "file_relocated", "from": frm, "to": to})
    for e in sorted(ref_updates, key=lambda x: x["cur"]):
        events.append({"event": "file_updated", "file": e["cur"], "rules_applied": [],
                       "reason": "inheritance_reference_update"})
    for ev in events:
        sys.stdout.write(json.dumps(ev) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
