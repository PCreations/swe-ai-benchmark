#!/usr/bin/env python3
"""Apply transformation rules to a directory tree of config files."""

import configparser
import copy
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


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------

def to_plain(obj):
    if hasattr(obj, "unwrap"):
        try:
            obj = obj.unwrap()
        except Exception:
            pass
    if isinstance(obj, Mapping):
        return {str(k): to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_plain(v) for v in obj]
    return obj


def fingerprint(doc):
    return json.dumps(to_plain(doc), default=repr, ensure_ascii=False)


def glob_to_regex(pattern):
    i, n = 0, len(pattern)
    out = []
    while i < n:
        c = pattern[i]
        if c == "*":
            if pattern[i:i + 2] == "**":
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
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + "$", re.DOTALL)


def glob_match(pattern, relpath):
    pattern = pattern.replace("\\", "/")
    while pattern.startswith("./"):
        pattern = pattern[2:]
    return glob_to_regex(pattern).match(relpath) is not None


# ---------------------------------------------------------------------------
# Rule operations (operate on mapping-like documents)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Path parsing / resolution (supports array selectors)
# ---------------------------------------------------------------------------

_MISSING = object()
_INDEX_RE = re.compile(r"-?\d+")
_VAR_RE = re.compile(r"^\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?$")
_NUM_RE = re.compile(r"-?\d+(\.\d+)?([eE][-+]?\d+)?")


def _split_dots(path):
    parts, buf, depth = [], [], 0
    for c in str(path):
        if c == "[":
            depth += 1
        elif c == "]" and depth:
            depth -= 1
        if c == "." and depth == 0:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(c)
    parts.append("".join(buf))
    return parts


def _parse_filter_value(raw):
    s = raw.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "'\"":
        return s[1:-1], True
    low = s.lower()
    if low == "true":
        return True, False
    if low == "false":
        return False, False
    if low in ("null", "none", "~"):
        return None, False
    if _NUM_RE.fullmatch(s):
        try:
            return (float(s) if any(ch in s for ch in ".eE") else int(s)), False
        except ValueError:
            pass
    return s, True


def _parse_selector(body):
    body = body.strip()
    if body == "*":
        return ("all",)
    if _INDEX_RE.fullmatch(body):
        return ("index", int(body))
    if body.startswith("?"):
        conds = []
        for c in body[1:].split("&"):
            if "=" not in c:
                return None
            k, v = c.split("=", 1)
            k = k.strip()
            if not k:
                return None
            val, is_str = _parse_filter_value(v)
            conds.append((k, val, is_str, v.strip()))
        if not conds:
            return None
        return ("filter", tuple(conds))
    return None


def _parse_part(part):
    """Parse a dot-separated part into a list of segments."""
    i = part.find("[")
    if i < 0 or not part.endswith("]"):
        return [("key", part)]
    name = part[:i]
    rest = part[i:]
    sels = []
    while rest:
        if not rest.startswith("["):
            return [("key", part)]
        j = rest.find("]")
        if j < 0:
            return [("key", part)]
        sel = _parse_selector(rest[1:j])
        if sel is None:
            return [("key", part)]
        sels.append(sel)
        rest = rest[j + 1:]
    segs = [("key", name)] if name else []
    return segs + sels


def parse_path(path):
    segs = []
    for part in _split_dots(path):
        segs.extend(_parse_part(part))
    return segs


def split_path(path):
    return [p for p in str(path).split(".")]


def _children(node):
    if isinstance(node, Mapping):
        return [(str(k), k) for k in list(node.keys())]
    if isinstance(node, list):
        return [(str(i), i) for i in range(len(node))]
    return []


def _loose_equal(actual, expected, is_str, raw):
    actual = to_plain(actual)
    if _strict_equal(actual, expected):
        return True
    if isinstance(actual, str) and actual == raw:
        return True
    if not is_str and isinstance(actual, str) and isinstance(expected, bool):
        return actual.lower() == raw.lower()
    return False


def _filter_ok(elem, conds):
    if not isinstance(elem, Mapping):
        return False
    for k, val, is_str, raw in conds:
        if k in elem:
            actual = elem[k]
        else:
            actual = get_path(elem, k) if "." in k else _MISSING
        if actual is _MISSING:
            return False
        if not _loose_equal(actual, val, is_str, raw):
            return False
    return True


def _step(node, seg, caps, patterns):
    """Yield (key, new_caps) of children of node matching seg."""
    kind = seg[0]
    if kind == "key":
        part = seg[1]
        if patterns:
            m = _VAR_RE.match(part)
            for name, key in _children(node):
                if part == "*":
                    yield key, caps
                elif m:
                    var = m.group(1)
                    if var in caps and caps[var] != name:
                        continue
                    nc = dict(caps)
                    nc[var] = name
                    yield key, nc
                elif part == name:
                    yield key, caps
            return
        if isinstance(node, Mapping):
            if part in node:
                yield part, caps
        elif isinstance(node, list):
            if _INDEX_RE.fullmatch(part):
                i = int(part)
                if 0 <= i < len(node):
                    yield i, caps
        return
    if not isinstance(node, list):
        return
    if kind == "all":
        for i in range(len(node)):
            yield i, caps
    elif kind == "index":
        i = seg[1]
        if i < 0:
            i += len(node)
        if 0 <= i < len(node):
            yield i, caps
    elif kind == "filter":
        for i, elem in enumerate(node):
            if _filter_ok(elem, seg[1]):
                yield i, caps


def locate(doc, segs, patterns=False):
    """Return list of (container, key, captures) for existing locations."""
    results = []
    if not segs:
        return results

    def rec(node, idx, caps):
        last = idx == len(segs) - 1
        for key, nc in list(_step(node, segs[idx], caps, patterns)):
            if last:
                results.append((node, key, nc))
            else:
                rec(node[key], idx + 1, nc)

    rec(doc, 0, {})
    return results


def locate_nodes(doc, segs):
    """Return list of nodes reached by following segs (empty segs -> [doc])."""
    if not segs:
        return [doc]
    return [c[k] for c, k, _ in locate(doc, segs)]


def get_path(doc, path):
    found = locate(doc, parse_path(path))
    if not found:
        return _MISSING
    c, k, _ = found[0]
    return c[k]


def _is_selector(seg):
    return seg[0] != "key"


def op_replace_value(doc, key, value):
    for container, k, _ in locate(doc, parse_path(key)):
        container[k] = copy.deepcopy(value)


def _rename_in_place(m, old, new):
    if old == new:
        return
    if new in m:
        del m[new]
    if hasattr(m, "insert") and hasattr(m, "ca"):  # ruamel CommentedMap
        keys = list(m.keys())
        pos = keys.index(old)
        val = m.pop(old)
        m.insert(pos, new, val)
        return
    keys = list(m.keys())
    pos = keys.index(old)
    tail = [(k, m[k]) for k in keys[pos:]]
    for k, _ in tail:
        del m[k]
    for k, v in tail:
        m[new if k == old else k] = v


def _rename_simple(doc, old_parts, new_parts):
    """Rename using plain key parts relative to doc (a mapping)."""
    cur = doc
    for p in old_parts[:-1]:
        if not isinstance(cur, Mapping) or p not in cur:
            return
        cur = cur[p]
    parent = cur
    if not isinstance(parent, MutableMapping) or old_parts[-1] not in parent:
        return
    if old_parts == new_parts:
        return
    if new_parts[:len(old_parts)] == old_parts:
        return
    if old_parts[:-1] == new_parts[:-1]:
        _rename_in_place(parent, old_parts[-1], new_parts[-1])
        return
    cur = doc
    for p in new_parts[:-1]:
        if p in cur:
            if not isinstance(cur[p], MutableMapping):
                return
            cur = cur[p]
        else:
            break
    value = parent[old_parts[-1]]
    del parent[old_parts[-1]]
    cur = doc
    for p in new_parts[:-1]:
        if p not in cur:
            cur[p] = {}
        cur = cur[p]
    cur[new_parts[-1]] = value


def op_rename_key(doc, old_key, new_key):
    old = parse_path(old_key)
    new = parse_path(new_key)
    if not old or not new or old == new:
        return
    # Common prefix (must leave at least one segment on each side).
    n = 0
    lim = min(len(old), len(new)) - 1
    while n < lim and old[n] == new[n]:
        n += 1
    rest_old, rest_new = old[n:], new[n:]
    if any(_is_selector(s) for s in rest_old + rest_new):
        return
    for node in locate_nodes(doc, old[:n]):
        if isinstance(node, MutableMapping):
            _rename_simple(node, [s[1] for s in rest_old], [s[1] for s in rest_new])


def deep_merge(target, data):
    for k, v in data.items():
        if (isinstance(v, Mapping) and k in target
                and isinstance(target[k], MutableMapping)):
            deep_merge(target[k], v)
        else:
            target[k] = copy.deepcopy(v)


def op_merge_data(doc, data):
    if isinstance(data, Mapping):
        deep_merge(doc, data)


def find_pattern_matches(doc, pattern):
    """Return list of (container, key, captures) for keys matching pattern."""
    return locate(doc, parse_path(pattern), patterns=True)


_SUB_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def stringify(v):
    v = to_plain(v)
    if isinstance(v, bool) or v is None:
        return json.dumps(v)
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    return str(v)


def substitute(template, variables):
    def repl(m):
        name = m.group(1)
        if name in variables:
            return stringify(variables[name])
        return m.group(0)
    return _SUB_RE.sub(repl, template)


def substitute_value(value, caps):
    if isinstance(value, str):
        return substitute(value, caps)
    if isinstance(value, Mapping):
        return {substitute(str(k), caps): substitute_value(v, caps)
                for k, v in value.items()}
    if isinstance(value, list):
        return [substitute_value(v, caps) for v in value]
    return copy.deepcopy(value)


def op_pattern_replace(doc, pattern, value):
    for container, key, caps in find_pattern_matches(doc, pattern):
        container[key] = substitute_value(value, caps)


def op_template_string(doc, key, variables, template):
    targets = [(c, k) for c, k, _ in locate(doc, parse_path(key))
               if isinstance(c[k], str)]
    if not targets:
        return
    vals = {}
    for name, path in variables.items():
        v = get_path(doc, path)
        if v is _MISSING:
            return
        vals[name] = v
    result = substitute(template, vals)
    for c, k in targets:
        c[k] = result


def _strict_equal(a, b):
    a, b = to_plain(a), to_plain(b)
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    if isinstance(a, (dict, list)) or isinstance(b, (dict, list)):
        return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    if isinstance(a, str) != isinstance(b, str):
        return False
    return a == b


def _condition_ok(cur, condition):
    if "current_value_equals" in condition:
        if not _strict_equal(cur, condition["current_value_equals"]):
            return False
    if "current_value_not_equals" in condition:
        if _strict_equal(cur, condition["current_value_not_equals"]):
            return False
    if "current_value_matches" in condition:
        plain = to_plain(cur)
        text = plain if isinstance(plain, str) else str(plain)
        if re.search(condition["current_value_matches"], text) is None:
            return False
    return True


def op_conditional_replace(doc, key, value, condition):
    for c, k, _ in locate(doc, parse_path(key)):
        if _condition_ok(c[k], condition):
            c[k] = copy.deepcopy(value)


CONDITION_TYPES = ("current_value_equals", "current_value_not_equals",
                   "current_value_matches")


def validate_rules(rules):
    for name in sorted(rules.keys()):
        rule = rules[name]
        if not isinstance(rule, Mapping):
            continue
        rtype = rule.get("type")
        prefix = "rule '%s' (%s): " % (name, rtype)
        if rtype == "pattern_replace":
            if "key_pattern" not in rule:
                fail(prefix + "missing required field 'key_pattern'")
            if not isinstance(rule["key_pattern"], str):
                fail(prefix + "'key_pattern' must be a string")
        elif rtype == "template_string":
            if "template" not in rule:
                fail(prefix + "missing required field 'template'")
            if not isinstance(rule["template"], str):
                fail(prefix + "'template' must be a string")
            if "variables" not in rule:
                fail(prefix + "missing required field 'variables'")
            variables = rule["variables"]
            if not isinstance(variables, Mapping):
                fail(prefix + "'variables' must be an object")
            for vname, vpath in variables.items():
                if not isinstance(vpath, str):
                    fail(prefix + "variable '%s' must be a string key path" % vname)
        elif rtype == "conditional_replace":
            cond = rule.get("condition")
            if not isinstance(cond, Mapping):
                fail(prefix + "missing required 'condition' block")
            if not any(c in cond for c in CONDITION_TYPES):
                fail(prefix + "'condition' must contain at least one of "
                     + ", ".join(CONDITION_TYPES))
            if "current_value_matches" in cond:
                pat = cond["current_value_matches"]
                if not isinstance(pat, str):
                    fail(prefix + "'current_value_matches' must be a string regex")
                try:
                    re.compile(pat)
                except re.error as e:
                    fail(prefix + "invalid regex in 'current_value_matches': %s" % e)


# ---------------------------------------------------------------------------
# INI handling (line-preserving)
# ---------------------------------------------------------------------------

SECTION_RE = re.compile(r"^\s*\[(?P<name>[^\]]+)\]\s*$")
OPTION_RE = re.compile(r"^(?P<lead>\s*)(?P<key>[^=:\s][^=:]*?)(?P<sep>\s*[=:]\s*)(?P<val>.*)$")


def ini_value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return ""
    if isinstance(v, (int, float, str)):
        return str(v)
    return json.dumps(to_plain(v), ensure_ascii=False)


class IniDoc:
    def __init__(self, text):
        cp = configparser.ConfigParser(interpolation=None)
        cp.optionxform = str
        try:
            cp.read_string(text)
        except configparser.Error as e:
            raise ParseError(str(e))
        self.lines = text.splitlines(keepends=True)
        self.newline = "\r\n" if "\r\n" in text else "\n"
        # Parse structure ourselves: list of sections with line info.
        self.sections = []  # list of dict(name, header, body=[entries])
        cur = None
        last_opt = None
        for line in self.lines:
            stripped = line.strip()
            m = SECTION_RE.match(line)
            if m:
                cur = {"name": m.group("name").strip(), "header": line, "body": []}
                self.sections.append(cur)
                last_opt = None
                continue
            if cur is None:
                # Preamble (comments/blank lines only, configparser validated)
                self.sections.append({"name": None, "header": None, "body": [("raw", line)]})
                continue
            if not stripped or stripped[0] in "#;":
                cur["body"].append(("raw", line))
                last_opt = None if not stripped else last_opt
                continue
            if line[0] in " \t" and last_opt is not None:
                last_opt["cont"].append(line)
                last_opt["value"] += "\n" + stripped
                continue
            om = OPTION_RE.match(line)
            if om:
                entry = {
                    "lead": om.group("lead"),
                    "key": om.group("key").strip(),
                    "sep": om.group("sep"),
                    "value": om.group("val").strip(),
                    "line": line,
                    "cont": [],
                }
                cur["body"].append(("opt", entry))
                last_opt = entry
            else:
                cur["body"].append(("raw", line))
        self.data = {}
        for s in self.sections:
            if s["name"] is None:
                continue
            sec = self.data.setdefault(s["name"], {})
            for kind, e in s["body"]:
                if kind == "opt":
                    sec[e["key"]] = e["value"]
        self.original = copy.deepcopy(self.data)

    def drop_removed_sections(self):
        """Forget layout of sections no longer present (no rename pairing)."""
        self.sections = [s for s in self.sections
                         if s["name"] is None or s["name"] in self.data]

    def normalize(self):
        """Coerce data into section -> {key: str} shape."""
        new = {}
        for sname, sec in self.data.items():
            if not isinstance(sec, Mapping):
                continue
            new[sname] = {str(k): ini_value(v) for k, v in sec.items()}
        self.data = new

    def _opt_line(self, key, value, template=None):
        nl = self.newline
        sep = template["sep"] if template else " = "
        lead = template["lead"] if template else ""
        vlines = value.split("\n")
        out = lead + key + (sep if value != "" or template else " =") + vlines[0]
        if value == "" and not template:
            out = lead + key + " ="
        out = out.rstrip() if value == "" else out
        res = [out + nl]
        for extra in vlines[1:]:
            res.append("    " + extra + nl)
        return res

    def dump(self):
        self.normalize()
        nl = self.newline
        new = self.data
        out = []
        old_section_names = [s["name"] for s in self.sections if s["name"] is not None]
        new_names = list(new.keys())
        added_sections = [n for n in new_names if n not in old_section_names]
        removed_sections = [n for n in old_section_names if n not in new]
        # Map removed section positions to added sections (rename heuristic).
        sec_replace = {}
        for r, a in zip(removed_sections, list(added_sections)):
            sec_replace[r] = a
        used_added = set(sec_replace.values())
        for s in self.sections:
            name = s["name"]
            if name is None:
                out.extend(l for _, l in s["body"])
                continue
            header = s["header"]
            target = name
            if name not in new:
                if name in sec_replace:
                    target = sec_replace[name]
                    header = header.replace("[" + name + "]", "[" + target + "]", 1)
                    if target not in header:
                        header = "[" + target + "]" + nl
                else:
                    continue
            out.append(header)
            out.extend(self._dump_body(s["body"], new[target]))
        for a in added_sections:
            if a in used_added:
                continue
            if out and out[-1].strip() != "":
                if not out[-1].endswith(("\n", "\r")):
                    out[-1] += nl
                out.append(nl)
            out.append("[" + a + "]" + nl)
            for k, v in new[a].items():
                out.extend(self._opt_line(k, v))
        return "".join(out)

    def _dump_body(self, body, sec):
        old_keys = [e["key"] for kind, e in body if kind == "opt"]
        new_keys = list(sec.keys())
        added = [k for k in new_keys if k not in old_keys]
        removed = [k for k in old_keys if k not in sec]
        replace = dict(zip(removed, added))
        remaining = [k for k in added if k not in replace.values()]
        out = []
        last_opt_idx = None
        for kind, e in body:
            if kind == "raw":
                out.append(e["line"] if isinstance(e, dict) else e)
                continue
            key = e["key"]
            if key in sec:
                if sec[key] == e["value"]:
                    out.append(e["line"])
                    out.extend(e["cont"])
                else:
                    out.extend(self._opt_line(key, sec[key], e))
            elif key in replace:
                nk = replace[key]
                out.extend(self._opt_line(nk, sec[nk], e))
            else:
                continue
            last_opt_idx = len(out)
        if remaining:
            extra = []
            for k in remaining:
                extra.extend(self._opt_line(k, sec[k]))
            if last_opt_idx is None:
                # insert after leading comments? put at start of body
                last_opt_idx = 0
                for i, l in enumerate(out):
                    if l.strip() == "":
                        break
                    last_opt_idx = i + 1
            if last_opt_idx > 0 and not out[last_opt_idx - 1].endswith(("\n", "\r")):
                out[last_opt_idx - 1] += self.newline
            out[last_opt_idx:last_opt_idx] = extra
        return out


# ---------------------------------------------------------------------------
# Format handlers
# ---------------------------------------------------------------------------

def detect_json_indent(text):
    lines = text.splitlines()
    for line in lines[1:]:
        stripped = line.lstrip(" \t")
        if stripped and len(stripped) != len(line):
            return line[: len(line) - len(stripped)]
    return None


class JsonHandler:
    def load(self, text):
        try:
            return json.loads(text)
        except ValueError as e:
            raise ParseError(str(e))

    def dump(self, doc, text):
        multiline = "\n" in text.strip()
        if multiline:
            indent = detect_json_indent(text) or "  "
            out = json.dumps(doc, indent=indent, ensure_ascii=False)
        else:
            out = json.dumps(doc, ensure_ascii=False)
        if text.endswith("\n") or multiline and not text:
            out += "\n"
        return out


class YamlHandler:
    def _yaml(self, text=""):
        from ruamel.yaml import YAML
        y = YAML()
        y.preserve_quotes = True
        y.width = 4096
        mapping_indent, seq_offset = 2, 0
        lines = text.splitlines()
        # mapping indentation
        for i, line in enumerate(lines):
            s = line.lstrip(" ")
            if s and not s.startswith(("#", "-")) and len(s) != len(line):
                mapping_indent = len(line) - len(s)
                break
        # sequence offset under mapping key
        for i in range(len(lines) - 1):
            a, b = lines[i], lines[i + 1]
            sa = a.lstrip(" ")
            sb = b.lstrip(" ")
            if sa.rstrip().endswith(":") and not sa.startswith("#") and sb.startswith("- "):
                off = (len(b) - len(sb)) - (len(a) - len(sa))
                if off >= 0:
                    seq_offset = off
                break
        y.indent(mapping=mapping_indent, sequence=seq_offset + 2, offset=seq_offset)
        if text.lstrip().startswith("---"):
            y.explicit_start = True
        return y

    def load(self, text):
        try:
            doc = self._yaml(text).load(text)
        except Exception as e:
            raise ParseError(str(e))
        return doc

    def dump(self, doc, text):
        buf = io.StringIO()
        self._yaml(text).dump(doc, buf)
        return buf.getvalue()


class TomlHandler:
    def load(self, text):
        import tomlkit
        try:
            return tomlkit.parse(text)
        except Exception as e:
            raise ParseError(str(e))

    def dump(self, doc, text):
        import tomlkit
        return tomlkit.dumps(doc)


class IniHandler:
    def load(self, text):
        return IniDoc(text)

    def dump(self, doc, text):
        return doc.dump()


HANDLERS = {
    "json": JsonHandler(),
    "yaml": YamlHandler(),
    "toml": TomlHandler(),
    "ini": IniHandler(),
}


def fail(msg):
    sys.stderr.write("Error: " + msg + "\n")
    sys.exit(1)


def find_files(root):
    result = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for fn in filenames:
            ext = os.path.splitext(fn)[1].lower()
            if ext in EXTENSIONS:
                full = os.path.join(dirpath, fn)
                if not os.path.isfile(full):
                    continue
                rel = os.path.relpath(full, root).replace(os.sep, "/")
                result.append((rel, full, EXTENSIONS[ext]))
    result.sort(key=lambda t: t[0])
    return result


def apply_rule(rule, data_root, relpath):
    rtype = rule.get("type")
    if rtype == "replace_value":
        op_replace_value(data_root, rule.get("key", ""), rule.get("value"))
    elif rtype == "rename_key":
        op_rename_key(data_root, rule.get("old_key", ""), rule.get("new_key", ""))
    elif rtype == "merge_data":
        pattern = rule.get("glob")
        if pattern is not None and not glob_match(pattern, relpath):
            return
        op_merge_data(data_root, rule.get("data", {}))
    elif rtype == "pattern_replace":
        op_pattern_replace(data_root, rule["key_pattern"], rule.get("value"))
    elif rtype == "template_string":
        key = rule.get("key")
        if isinstance(key, str):
            op_template_string(data_root, key, rule["variables"], rule["template"])
    elif rtype == "conditional_replace":
        key = rule.get("key")
        if isinstance(key, str):
            op_conditional_replace(data_root, key, rule.get("value"), rule["condition"])


# ---------------------------------------------------------------------------
# Inheritance
# ---------------------------------------------------------------------------

INHERIT_TYPES = {"yaml": "yaml", "yml": "yaml", "json": "json",
                 "toml": "toml", "ini": "ini"}


def load_inheritance_config(path):
    err = "invalid inheritance config: " + path
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except (ValueError, OSError):
        fail(err)
    if not isinstance(cfg, dict):
        fail(err)
    result = {}
    for ext, spec in cfg.items():
        fmt = INHERIT_TYPES.get(str(ext).lower().lstrip("."))
        if fmt is None or not isinstance(spec, Mapping):
            fail(err)
        pattern = spec.get("pattern")
        if not isinstance(pattern, str) or not pattern.strip():
            fail(err)
        parts = split_path(pattern)
        if any(p == "" for p in parts):
            fail(err)
        result[fmt] = parts
    return result


def _data_root(doc, fmt):
    return doc.data if fmt == "ini" else doc


def _get_directive(root, parts):
    cur = root
    for p in parts:
        if not isinstance(cur, Mapping) or p not in cur:
            return _MISSING
        cur = cur[p]
    return cur


def _remove_directive(root, parts):
    chain = [root]
    cur = root
    for p in parts[:-1]:
        cur = cur[p]
        chain.append(cur)
    del chain[-1][parts[-1]]
    for i in range(len(parts) - 1, 0, -1):
        node = chain[i]
        if isinstance(node, Mapping) and len(node) == 0:
            del chain[i - 1][parts[i - 1]]
        else:
            break


def _fill_defaults(target, parent):
    """Merge parent into target; target values take precedence."""
    for k, v in parent.items():
        if k in target:
            tv = target[k]
            if isinstance(tv, MutableMapping) and isinstance(v, Mapping):
                _fill_defaults(tv, v)
        else:
            target[k] = copy.deepcopy(v)


class Inheritance:
    def __init__(self, cfg, target):
        self.cfg = cfg
        self.target = target

    def display(self, full):
        rel = os.path.relpath(full, self.target)
        return rel.replace(os.sep, "/")

    def resolve(self, root, fmt, full, stack, keep=False):
        """Resolve inheritance for root (in place). stack: list of realpaths."""
        parts = self.cfg.get(fmt)
        if parts is None or not isinstance(root, MutableMapping):
            return
        ref = _get_directive(root, parts)
        if ref is _MISSING or not isinstance(ref, str) or not ref:
            return
        parent_full = os.path.normpath(
            os.path.join(os.path.dirname(full), ref))
        real = os.path.realpath(parent_full)
        if real in stack:
            names = [self.display(p) for p in self._stack_paths + [parent_full]]
            fail("circular dependency detected: " + " -> ".join(names))
        if not os.path.isfile(parent_full):
            return
        pext = os.path.splitext(parent_full)[1].lower()
        pfmt = EXTENSIONS.get(pext, fmt)
        try:
            with open(parent_full, encoding="utf-8", newline="") as f:
                ptext = f.read()
            pdoc = HANDLERS[pfmt].load(ptext)
        except (ParseError, OSError, UnicodeDecodeError):
            fail("failed to parse parent config: " + self.display(parent_full))
        proot = _data_root(pdoc, pfmt)
        if not isinstance(proot, Mapping):
            fail("failed to parse parent config: " + self.display(parent_full))
        self._stack_paths.append(parent_full)
        stack.append(real)
        self.resolve(proot, pfmt, parent_full, stack)
        stack.pop()
        self._stack_paths.pop()
        pparts = self.cfg.get(pfmt)
        if pparts is not None and _get_directive(proot, pparts) is not _MISSING:
            _remove_directive(proot, pparts)
        plain = to_plain(proot)
        if fmt == "ini":
            plain = {s: {str(k): ini_value(v) for k, v in sec.items()}
                     for s, sec in plain.items() if isinstance(sec, Mapping)}
        if not keep:
            _remove_directive(root, parts)
        _fill_defaults(root, plain)

    def resolve_file(self, doc, fmt, full, keep=False):
        self._stack_paths = [full]
        root = _data_root(doc, fmt)
        self.resolve(root, fmt, full, [os.path.realpath(full)], keep)
        if fmt == "ini":
            doc.normalize()
            doc.drop_removed_sections()


_TOML_HEADER_RE = re.compile(r"^\[")


def toml_space_tables(text):
    """Ensure a blank line precedes each top-level table header."""
    lines = text.split("\n")
    out = []
    for line in lines:
        if (_TOML_HEADER_RE.match(line) and out and out[-1].strip() != ""):
            out.append("")
        out.append(line)
    return "\n".join(out)


# ---------------------------------------------------------------------------
# File relocation
# ---------------------------------------------------------------------------

FILE_RULE_TYPES = ("path_rename", "content_rename", "relocate_files")
_PVAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


def is_file_rule(rule):
    return isinstance(rule, Mapping) and (
        rule.get("scope") == "file"
        or (rule.get("scope") is None and rule.get("type") in FILE_RULE_TYPES))


def _check_brackets(pattern):
    """Return True if braces/brackets in a glob pattern are balanced."""
    depth = 0
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "\\":
            i += 2
            continue
        if c == "[":
            j = pattern.find("]", i + 2 if pattern[i + 1:i + 2] in ("]", "!", "^") else i + 1)
            if j < 0:
                return False
            i = j + 1
            continue
        if c == "]":
            return False
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth < 0:
                return False
        i += 1
    return depth == 0


def _expand_braces(pattern):
    m = None
    depth = 0
    start = None
    for i, c in enumerate(pattern):
        if c == "{":
            if depth == 0:
                start = i
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                m = (start, i)
                break
    if m is None:
        return [pattern]
    s, e = m
    body = pattern[s + 1:e]
    alts, buf, d = [], [], 0
    for c in body:
        if c == "," and d == 0:
            alts.append("".join(buf))
            buf = []
            continue
        if c == "{":
            d += 1
        elif c == "}":
            d -= 1
        buf.append(c)
    alts.append("".join(buf))
    out = []
    for a in alts:
        out.extend(_expand_braces(pattern[:s] + a + pattern[e + 1:]))
    return out


def _clean_pattern(pattern):
    pattern = pattern.replace("\\", "/")
    while pattern.startswith("./"):
        pattern = pattern[2:]
    return pattern


def file_glob_match(pattern, relpath):
    for p in _expand_braces(_clean_pattern(pattern)):
        if glob_to_regex(p).match(relpath):
            return True
    return False


def compile_path_pattern(pattern):
    """Compile a $var / * path pattern. Returns (regex, wildcard_count)."""
    pattern = _clean_pattern(pattern)
    out = []
    seen = set()
    wild = 0
    i, n = 0, len(pattern)
    while i < n:
        c = pattern[i]
        if c == "$":
            m = _PVAR_RE.match(pattern, i)
            if m:
                name = m.group(1) or m.group(2)
                if name in seen:
                    out.append("(?P=%s)" % name)
                else:
                    seen.add(name)
                    out.append("(?P<%s>[^/]+?)" % name)
                i = m.end()
                continue
            out.append(re.escape(c))
        elif c == "*":
            if pattern[i:i + 2] == "**":
                i += 2
                if i < n and pattern[i] == "/":
                    i += 1
                    out.append("(?P<_w%d>(?:.*/)?)" % wild)
                else:
                    out.append("(?P<_w%d>.*)" % wild)
                wild += 1
                continue
            out.append("(?P<_w%d>[^/]*)" % wild)
            wild += 1
        elif c == "?":
            out.append("[^/]")
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + "$", re.DOTALL)


def path_pattern_match(pattern, relpath):
    """Return (named captures, wildcard captures) or None."""
    m = compile_path_pattern(pattern).match(relpath)
    if not m:
        return None
    caps, wilds = {}, []
    for k, v in m.groupdict().items():
        if k.startswith("_w"):
            continue
        caps[k] = v
    i = 0
    while ("_w%d" % i) in m.groupdict():
        wilds.append(m.group("_w%d" % i))
        i += 1
    return caps, wilds


def fill_path_template(template, caps, wilds=()):
    wilds = list(wilds)

    def var(m):
        name = m.group(1) or m.group(2)
        if name in caps:
            return stringify(caps[name])
        return m.group(0)
    out = []
    i, n = 0, len(template)
    while i < n:
        c = template[i]
        if c == "$":
            m = _PVAR_RE.match(template, i)
            if m:
                out.append(var(m))
                i = m.end()
                continue
        elif c == "*" and wilds:
            if template[i:i + 2] == "**":
                i += 1
            out.append(wilds.pop(0))
            i += 1
            continue
        out.append(c)
        i += 1
    return "".join(out)


def norm_rel(path):
    path = path.replace("\\", "/")
    p = os.path.normpath(path).replace(os.sep, "/")
    if p == ".":
        return ""
    return p


def validate_file_rules(rules):
    for name in sorted(rules.keys()):
        rule = rules[name]
        if not is_file_rule(rule):
            continue
        rtype = rule.get("type")
        prefix = "rule '%s' (%s): " % (name, rtype)
        if rtype == "path_rename":
            fields = ("path_pattern", "new_path")
            pat_fields = ("path_pattern",)
        elif rtype == "content_rename":
            fields = ("file_pattern", "new_path")
            pat_fields = ("file_pattern",)
        elif rtype == "relocate_files":
            fields = ("source_pattern", "destination")
            pat_fields = ("source_pattern",)
        else:
            fail(prefix + "unknown file rule type")
        for f in fields:
            if f not in rule:
                fail(prefix + "missing required field '%s'" % f)
            if not isinstance(rule[f], str):
                fail(prefix + "'%s' must be a string" % f)
        for f in pat_fields:
            pat = rule[f]
            if not pat or not _check_brackets(pat):
                fail("invalid file pattern in rule '%s': %s" % (name, pat))
            try:
                if f == "file_pattern":
                    for p in _expand_braces(_clean_pattern(pat)):
                        glob_to_regex(p)
                else:
                    compile_path_pattern(pat)
            except re.error:
                fail("invalid file pattern in rule '%s': %s" % (name, pat))
        if rtype == "content_rename":
            variables = rule.get("variables", {})
            if not isinstance(variables, Mapping):
                fail(prefix + "'variables' must be an object")
            for vname, vpath in variables.items():
                if not isinstance(vpath, str):
                    fail(prefix + "variable '%s' must be a string key path" % vname)


def compute_destination(rule, entry):
    rtype = rule.get("type")
    cur = entry["cur"]
    if rtype == "path_rename":
        res = path_pattern_match(rule["path_pattern"], cur)
        if res is None:
            return None
        return norm_rel(fill_path_template(rule["new_path"], *res))
    if rtype == "content_rename":
        if not file_glob_match(rule["file_pattern"], cur):
            return None
        root = _data_root(entry["doc"], entry["fmt"])
        if not isinstance(root, Mapping):
            return None
        vals = {}
        for vname, vpath in (rule.get("variables") or {}).items():
            v = get_path(root, vpath)
            if v is _MISSING:
                return None
            vals[vname] = v
        new = fill_path_template(rule["new_path"], vals)
        return norm_rel(os.path.join(os.path.dirname(cur), new))
    if rtype == "relocate_files":
        res = path_pattern_match(rule["source_pattern"], cur)
        if res is None:
            return None
        dest = fill_path_template(rule["destination"], *res).replace("\\", "/")
        last = dest.rsplit("/", 1)[-1]
        if (dest.endswith("/") or not dest
                or os.path.splitext(last)[1].lower() not in EXTENSIONS):
            dest = dest.rstrip("/") + "/" + os.path.basename(cur) if dest.strip("/") \
                else os.path.basename(cur)
        return norm_rel(dest)
    return None


def plan_relocations(file_rule_names, rules, entries, existing, target):
    """Simulate moves; fail on collision. Returns list of (rule_moves)."""
    batches = []
    for name in file_rule_names:
        rule = rules[name]
        planned = []
        for entry in sorted(entries, key=lambda e: e["cur"]):
            dest = compute_destination(rule, entry)
            if not dest or dest == entry["cur"]:
                continue
            planned.append((entry, dest))
        if not planned:
            continue
        moving = {e["cur"] for e, _ in planned}
        seen = set()
        for entry, dest in planned:
            collide = (dest in seen
                       or (dest in existing and dest not in moving)
                       or os.path.isdir(os.path.join(target, dest)))
            if collide:
                fail("destination already exists: " + dest)
            seen.add(dest)
        batch = []
        for entry, dest in planned:
            existing.discard(entry["cur"])
        for entry, dest in planned:
            existing.add(dest)
            batch.append((entry, entry["cur"], dest))
            entry["cur"] = dest
        batches.append(batch)
    return batches


def execute_relocations(batches, target):
    src_dirs = set()
    counter = 0
    for batch in batches:
        staged = []
        for entry, src, dest in batch:
            counter += 1
            s_full = os.path.join(target, src)
            tmp = s_full + ".__migrate_tmp_%d__" % counter
            os.replace(s_full, tmp)
            staged.append((tmp, dest))
            src_dirs.add(os.path.dirname(s_full))
        for tmp, dest in staged:
            d_full = os.path.join(target, dest)
            ddir = os.path.dirname(d_full)
            if ddir:
                os.makedirs(ddir, exist_ok=True)
            os.replace(tmp, d_full)
        for entry, src, dest in batch:
            print(json.dumps({"event": "file_relocated", "from": src, "to": dest}))
            sys.stdout.flush()
    root = os.path.abspath(target)
    for d in sorted(src_dirs, key=len, reverse=True):
        d = os.path.abspath(d)
        while d != root and d.startswith(root + os.sep):
            try:
                os.rmdir(d)
            except OSError:
                break
            d = os.path.dirname(d)


def _set_directive(root, parts, value):
    cur = root
    for p in parts[:-1]:
        cur = cur[p]
    cur[parts[-1]] = value


def update_inheritance_refs(entries, inherit_cfg, target):
    orig_to_final = {e["orig"]: e["cur"] for e in entries}
    updates = []
    for e in sorted(entries, key=lambda x: x["cur"]):
        fmt = e["fmt"]
        if inherit_cfg is not None:
            parts = inherit_cfg.get(fmt)
        else:
            parts = None if fmt == "ini" else ["extends"]
        if not parts:
            continue
        root = _data_root(e["doc"], fmt)
        if not isinstance(root, MutableMapping):
            continue
        ref = _get_directive(root, parts)
        if not isinstance(ref, str) or not ref or os.path.isabs(ref):
            continue
        ref_orig = norm_rel(os.path.join(os.path.dirname(e["orig"]), ref))
        if not ref_orig or ref_orig == ".." or ref_orig.startswith("../"):
            continue
        final_ref_target = orig_to_final.get(ref_orig, ref_orig)
        if e["orig"] == e["cur"] and final_ref_target == ref_orig:
            continue
        cur_dir = os.path.dirname(e["cur"]) or "."
        new_ref = os.path.relpath(final_ref_target, cur_dir).replace(os.sep, "/")
        if new_ref == ref:
            continue
        _set_directive(root, parts, new_ref)
        if fmt == "ini":
            e["doc"].normalize()
        out = HANDLERS[fmt].dump(e["doc"], e["text"])
        with open(os.path.join(target, e["cur"]), "w", encoding="utf-8",
                  newline="") as f:
            f.write(out)
        updates.append(e["cur"])
    for rel in updates:
        print(json.dumps({"event": "file_updated", "file": rel,
                          "rules_applied": [],
                          "reason": "inheritance_reference_update"}))
        sys.stdout.flush()


def all_files(root):
    result = set()
    for dirpath, dirnames, filenames in os.walk(root):
        for fn in filenames:
            full = os.path.join(dirpath, fn)
            result.add(os.path.relpath(full, root).replace(os.sep, "/"))
    return result


# ---------------------------------------------------------------------------
# Validation rules
# ---------------------------------------------------------------------------

VALIDATION_RULE_TYPES = ("require_keys", "validate_type", "validate_value",
                         "unique_array_values")
VALID_TYPES = ("string", "number", "boolean", "array", "object", "null")


def is_validation_rule(rule):
    return isinstance(rule, Mapping) and (
        rule.get("scope") == "validation"
        or (rule.get("scope") is None
            and rule.get("type") in VALIDATION_RULE_TYPES))


def _render_seg(seg, first):
    kind = seg[0]
    if kind == "key":
        return seg[1] if first else "." + seg[1]
    if kind == "all":
        return "[*]"
    if kind == "index":
        return "[%d]" % seg[1]
    return "[?" + "&".join("%s=%s" % (k, raw) for k, _, _, raw in seg[1]) + "]"


def _render(prefix, segs):
    out = prefix
    for s in segs:
        out += _render_seg(s, out == "")
    return out


def resolve_concrete(doc, segs):
    """Return (found [(path, value)], missing [path])."""
    found, missing = [], []

    def rec(node, idx, prefix):
        if idx == len(segs):
            found.append((prefix, node))
            return
        seg = segs[idx]
        kind = seg[0]
        if kind == "key":
            part = seg[1]
            nxt = prefix + _render_seg(seg, prefix == "")
            if isinstance(node, Mapping) and part in node:
                rec(node[part], idx + 1, nxt)
            elif (isinstance(node, list) and _INDEX_RE.fullmatch(part)
                  and 0 <= int(part) < len(node)):
                rec(node[int(part)], idx + 1, nxt)
            else:
                missing.append(_render(prefix, segs[idx:]))
            return
        if not isinstance(node, list):
            missing.append(_render(prefix, segs[idx:]))
            return
        if kind == "all":
            for i in range(len(node)):
                rec(node[i], idx + 1, prefix + "[%d]" % i)
        elif kind == "index":
            i = seg[1]
            if i < 0:
                i += len(node)
            if 0 <= i < len(node):
                rec(node[i], idx + 1, prefix + "[%d]" % i)
            else:
                missing.append(_render(prefix, segs[idx:]))
        elif kind == "filter":
            hit = False
            for i, elem in enumerate(node):
                if _filter_ok(elem, seg[1]):
                    hit = True
                    rec(elem, idx + 1, prefix + "[%d]" % i)
            if not hit:
                missing.append(_render(prefix, segs[idx:]))

    if segs:
        rec(doc, 0, "")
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
    if isinstance(v, Mapping):
        return "object"
    return "string"


def fmt_value(v):
    v = to_plain(v)
    if isinstance(v, str):
        return "'%s'" % v
    return stringify(v)


def _as_number(v):
    v = to_plain(v)
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, str) and _NUM_RE.fullmatch(v.strip()):
        try:
            s = v.strip()
            return float(s) if any(c in s for c in ".eE") else int(s)
        except ValueError:
            return None
    return None


def check_constraints(value, path, constraint):
    errors = []
    plain = to_plain(value)
    if "enum" in constraint:
        allowed = constraint["enum"]
        if not any(_strict_equal(plain, a) for a in allowed):
            errors.append("value %s at key '%s' not in allowed values: [%s]" % (
                fmt_value(plain), path, ", ".join(stringify(a) for a in allowed)))
    num = _as_number(plain)
    if "min" in constraint and num is not None and num < constraint["min"]:
        errors.append("value %s at key '%s' is less than min: %s" % (
            stringify(plain), path, stringify(constraint["min"])))
    if "max" in constraint and num is not None and num > constraint["max"]:
        errors.append("value %s at key '%s' exceeds max: %s" % (
            stringify(plain), path, stringify(constraint["max"])))
    if "pattern" in constraint:
        text = plain if isinstance(plain, str) else stringify(plain)
        if re.search(constraint["pattern"], text) is None:
            errors.append("value %s at key '%s' does not match pattern: %s" % (
                fmt_value(plain), path, constraint["pattern"]))
    if isinstance(plain, (str, list, dict)):
        n = len(plain)
        if "length_min" in constraint and n < constraint["length_min"]:
            errors.append("value at key '%s' length %d is less than min length: %s"
                          % (path, n, stringify(constraint["length_min"])))
        if "length_max" in constraint and n > constraint["length_max"]:
            errors.append("value at key '%s' length %d exceeds max length: %s"
                          % (path, n, stringify(constraint["length_max"])))
    return errors


def run_validation_rule(rule, root):
    rtype = rule.get("type")
    errors = []
    if rtype == "require_keys":
        for key in rule.get("keys", []):
            _, missing = resolve_concrete(root, parse_path(key))
            for m in missing:
                errors.append("missing required key: %s" % m)
    elif rtype == "validate_type":
        expected = rule["expected_type"]
        found, _ = resolve_concrete(root, parse_path(rule["key"]))
        for path, value in found:
            got = type_name(value)
            if got != expected:
                errors.append("expected type %s at key '%s', got %s"
                              % (expected, path, got))
    elif rtype == "validate_value":
        found, _ = resolve_concrete(root, parse_path(rule["key"]))
        for path, value in found:
            errors.extend(check_constraints(value, path, rule["constraint"]))
    elif rtype == "unique_array_values":
        field = rule["field"]
        found, _ = resolve_concrete(root, parse_path(rule["array_path"]))
        for path, arr in found:
            if not isinstance(arr, list):
                continue
            seen, dups = set(), []
            for elem in arr:
                if not isinstance(elem, Mapping):
                    continue
                if field in elem:
                    v = elem[field]
                else:
                    v = get_path(elem, field)
                if v is _MISSING:
                    continue
                fp = fingerprint(v)
                if fp in seen:
                    if fp not in [d[0] for d in dups]:
                        dups.append((fp, v))
                else:
                    seen.add(fp)
            if dups:
                errors.append("duplicate values for field '%s' in array at '%s': %s"
                              % (field, path,
                                 ", ".join(stringify(v) for _, v in dups)))
    return errors


def validate_validation_rules(rules):
    for name in sorted(rules.keys()):
        rule = rules[name]
        if not is_validation_rule(rule):
            continue
        rtype = rule.get("type")
        prefix = "rule '%s' (%s): " % (name, rtype)
        if rtype == "require_keys":
            keys = rule.get("keys")
            if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
                fail(prefix + "'keys' must be a list of strings")
        elif rtype == "validate_type":
            if not isinstance(rule.get("key"), str):
                fail(prefix + "missing required field 'key'")
            if rule.get("expected_type") not in VALID_TYPES:
                fail(prefix + "invalid 'expected_type'")
        elif rtype == "validate_value":
            if not isinstance(rule.get("key"), str):
                fail(prefix + "missing required field 'key'")
            c = rule.get("constraint")
            if not isinstance(c, Mapping):
                fail(prefix + "missing required 'constraint' block")
            if "enum" in c and not isinstance(c["enum"], list):
                fail(prefix + "'enum' must be a list")
            for f in ("min", "max", "length_min", "length_max"):
                if f in c and (isinstance(c[f], bool)
                               or not isinstance(c[f], (int, float))):
                    fail(prefix + "'%s' must be a number" % f)
            if "pattern" in c:
                if not isinstance(c["pattern"], str):
                    fail(prefix + "'pattern' must be a string regex")
                try:
                    re.compile(c["pattern"])
                except re.error as e:
                    fail(prefix + "invalid regex in 'pattern': %s" % e)
        elif rtype == "unique_array_values":
            for f in ("array_path", "field"):
                if not isinstance(rule.get(f), str):
                    fail(prefix + "missing required field '%s'" % f)
        else:
            fail(prefix + "unknown validation rule type")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

USAGE = ("Usage: python migrate.py RULES_FILE TARGET_DIR "
         "[--inheritance INHERITANCE_FILE]\n")


def parse_args(argv):
    positional = []
    inheritance = None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--inheritance":
            if i + 1 >= len(argv):
                sys.stderr.write(USAGE)
                sys.exit(1)
            inheritance = argv[i + 1]
            i += 2
            continue
        if a.startswith("--inheritance="):
            inheritance = a.split("=", 1)[1]
            i += 1
            continue
        positional.append(a)
        i += 1
    if len(positional) != 2:
        sys.stderr.write(USAGE)
        sys.exit(1)
    return positional[0], positional[1], inheritance


def main(argv):
    rules_path, target, inheritance_path = parse_args(argv)
    if not os.path.isfile(rules_path):
        fail("rules file not found: " + rules_path)
    try:
        with open(rules_path, encoding="utf-8") as f:
            rules = json.load(f)
    except (ValueError, OSError):
        fail("invalid rules file: " + rules_path)
    if not isinstance(rules, dict):
        fail("invalid rules file: " + rules_path)
    validate_rules(rules)
    validate_file_rules(rules)
    validate_validation_rules(rules)
    file_rule_names = sorted(n for n in rules if is_file_rule(rules[n]))
    validation_names = sorted(n for n in rules if is_validation_rule(rules[n]))
    inherit_cfg = None
    if inheritance_path is not None:
        inherit_cfg = load_inheritance_config(inheritance_path)
    if not os.path.isdir(target):
        fail("target directory not found: " + target)

    files = find_files(target)
    loaded = []
    for rel, full, fmt in files:
        display = os.path.join(target, rel)
        try:
            with open(full, encoding="utf-8", newline="") as f:
                text = f.read()
            doc = HANDLERS[fmt].load(text)
        except (ParseError, OSError, UnicodeDecodeError):
            fail("failed to parse " + display)
        loaded.append((rel, full, fmt, text, doc))

    # Resolve inheritance for every file before writing anything.
    inherited = set()
    if inherit_cfg:
        resolver = Inheritance(inherit_cfg, target)
        for rel, full, fmt, text, doc in loaded:
            if fmt not in inherit_cfg:
                continue
            if not isinstance(_data_root(doc, fmt), MutableMapping):
                continue
            before = fingerprint(_data_root(doc, fmt))
            resolver.resolve_file(doc, fmt, full, keep=bool(file_rule_names))
            if fingerprint(_data_root(doc, fmt)) != before:
                inherited.add(rel)

    # Validation phase (after inheritance, before transformations).
    if validation_names:
        failures = []
        for rel, full, fmt, text, doc in loaded:
            root = _data_root(doc, fmt)
            if root is None:
                root = {}
            for name in validation_names:
                for err in run_validation_rule(rules[name], root):
                    failures.append({"event": "validation_failed", "file": rel,
                                     "rule": name, "error": err})
        if failures:
            for ev in failures:
                print(json.dumps(ev))
            sys.stdout.flush()
            sys.exit(1)

    rule_names = sorted(n for n in rules.keys()
                        if not is_file_rule(rules[n])
                        and not is_validation_rule(rules[n]))
    pending = []
    for rel, full, fmt, text, doc in loaded:
        data_root = _data_root(doc, fmt)
        if not isinstance(data_root, MutableMapping):
            continue
        applied = []
        for name in rule_names:
            rule = rules[name]
            if not isinstance(rule, Mapping):
                continue
            before = fingerprint(data_root)
            apply_rule(rule, data_root, rel)
            if fmt == "ini":
                doc.normalize()
                data_root = doc.data
            if fingerprint(data_root) != before:
                applied.append(name)
        if not applied and rel not in inherited:
            continue
        pending.append((rel, full, fmt, text, doc, applied))

    entries = [{"orig": rel, "cur": rel, "fmt": fmt, "text": text, "doc": doc}
               for rel, full, fmt, text, doc in loaded]
    batches = []
    if file_rule_names:
        batches = plan_relocations(file_rule_names, rules, entries,
                                   all_files(target), target)

    for rel, full, fmt, text, doc, applied in pending:
        out = HANDLERS[fmt].dump(doc, text)
        if fmt == "toml" and rel in inherited:
            out = toml_space_tables(out)
        with open(full, "w", encoding="utf-8", newline="") as f:
            f.write(out)
        print(json.dumps({"event": "file_updated", "file": rel,
                          "rules_applied": applied}))
        sys.stdout.flush()

    if batches:
        execute_relocations(batches, target)
        update_inheritance_refs(entries, inherit_cfg, target)


if __name__ == "__main__":
    main(sys.argv[1:])
