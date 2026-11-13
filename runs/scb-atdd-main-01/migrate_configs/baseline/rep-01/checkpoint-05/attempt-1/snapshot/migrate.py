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
from ruamel.yaml.comments import CommentedMap
import tomlkit
from tomlkit.container import Container
from tomlkit.items import Table, InlineTable

FORMATS = {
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
    i, n = 0, len(pattern)
    out = []
    while i < n:
        c = pattern[i]
        if c == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                # '**'
                j = i + 2
                at_seg_start = i == 0 or pattern[i - 1] == "/"
                if at_seg_start and j < n and pattern[j] == "/":
                    out.append("(?:.*/)?")
                    i = j + 1
                else:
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
                out.append("\\[")
            else:
                stuff = pattern[i + 1:j]
                if stuff and stuff[0] in "!^":
                    stuff = "^" + stuff[1:]
                stuff = stuff.replace("\\", "\\\\")
                out.append("[" + stuff + "]")
                i = j
        elif c == "{" and _brace_end(pattern, i) is not None:
            j = _brace_end(pattern, i)
            alts = _split_alts(pattern[i + 1:j])
            out.append("(?:" + "|".join(
                glob_to_regex(a).pattern[1:-1] for a in alts) + ")")
            i = j
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + "$", re.DOTALL)


def _brace_end(pattern, i):
    depth = 0
    for j in range(i, len(pattern)):
        if pattern[j] == "{":
            depth += 1
        elif pattern[j] == "}":
            depth -= 1
            if depth == 0:
                return j
    return None


def _split_alts(body):
    alts, depth, cur = [], 0, []
    for c in body:
        if c == "," and depth == 0:
            alts.append("".join(cur))
            cur = []
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
        cur.append(c)
    alts.append("".join(cur))
    return alts


def glob_is_valid(pattern):
    if not isinstance(pattern, str) or not pattern:
        return False
    depth = 0
    in_bracket = False
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if in_bracket:
            if c == "]":
                in_bracket = False
        elif c == "[":
            in_bracket = True
            if i + 1 < len(pattern) and pattern[i + 1] in "!^":
                i += 1
            if i + 1 < len(pattern) and pattern[i + 1] == "]":
                i += 1
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth < 0:
                return False
        i += 1
    if in_bracket or depth != 0:
        return False
    try:
        glob_to_regex(pattern)
    except re.error:
        return False
    return True


def glob_match(pattern, path):
    if pattern.startswith("./"):
        pattern = pattern[2:]
    return glob_to_regex(pattern).match(path) is not None


# --------------------------------------------------------------------------
# Generic tree operations
# --------------------------------------------------------------------------

def is_map(obj):
    if isinstance(obj, (Container, Table, InlineTable)):
        return True
    return isinstance(obj, dict)


def split_path(path):
    return [p for p in str(path).split(".")]


def to_plain(obj):
    """Convert a document (any backend) into plain Python data for comparison."""
    if is_map(obj):
        return {str(k): to_plain(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_plain(v) for v in obj]
    if hasattr(obj, "unwrap"):
        try:
            return obj.unwrap()
        except Exception:
            pass
    if isinstance(obj, bool) or obj is None:
        return obj
    if isinstance(obj, int):
        return int(obj)
    if isinstance(obj, float):
        return float(obj)
    if isinstance(obj, str):
        return str(obj)
    return obj


def get_parent(doc, parts, create=False, factory=dict):
    cur = doc
    for p in parts[:-1]:
        if not is_map(cur):
            return None
        if p not in cur:
            if not create:
                return None
            cur[p] = factory()
        cur = cur[p]
    if not is_map(cur):
        return None
    return cur


def op_replace(doc, key, value, fmt):
    parts = split_path(key)
    parent = get_parent(doc, parts)
    if parent is None or parts[-1] not in parent:
        return False
    if fmt == "toml" and value is None:
        return False
    parent[parts[-1]] = copy.deepcopy(value)
    return True


def rename_in_place(m, old, new):
    """Rename key old -> new in mapping m, preserving position when possible."""
    if new in m:
        # target exists: overwrite it, drop the old key
        val = m[old]
        del m[old]
        m[new] = val
        return
    if isinstance(m, CommentedMap):
        keys = list(m.keys())
        pos = keys.index(old)
        comment = m.ca.items.pop(old, None)
        val = m.pop(old)
        m.insert(pos, new, val)
        if comment is not None:
            m.ca.items[new] = comment
        return
    if isinstance(m, (Table, InlineTable)):
        container = m.value
    else:
        container = m
    if isinstance(container, Container):
        val = container.item(old)
        simple = not isinstance(val, (Table, InlineTable)) and not isinstance(
            val, tomlkit.items.AoT) and not isinstance(container._map.get(
                tomlkit.items.SingleKey(old)), tuple)
        if simple:
            try:
                order = [new if k2 == old else k2 for k2 in dict.keys(container)]
                container._replace(old, new, val)
                # tomlkit does not keep its dict caches in sync on _replace
                items = {k2: container.item(k2) for k2 in order}
                dict.clear(container)
                for k2 in order:
                    dict.__setitem__(container, k2, items[k2].value)
                if container is not m:
                    dict.clear(m)
                    for k2 in order:
                        dict.__setitem__(m, k2, items[k2])
                return
            except Exception:
                pass
        v = to_plain(m[old])
        del m[old]
        m[new] = v
        return
        v = m[old]
        del m[old]
        m[new] = v
        return
    if isinstance(m, dict):
        items = list(m.items())
        m.clear()
        for k, v in items:
            if k == old:
                m[new] = v
            else:
                m[k] = v
        return
    v = m[old]
    del m[old]
    m[new] = v


def op_rename(doc, old_key, new_key, factory):
    old_parts = split_path(old_key)
    new_parts = split_path(new_key)
    if old_parts == new_parts:
        return False
    parent = get_parent(doc, old_parts)
    if parent is None or old_parts[-1] not in parent:
        return False
    if old_parts[:-1] == new_parts[:-1]:
        rename_in_place(parent, old_parts[-1], new_parts[-1])
        return True
    # Moving to a different parent: ensure destination is reachable first.
    cur = doc
    for p in new_parts[:-1]:
        if not is_map(cur):
            return False
        if p not in cur:
            break
        cur = cur[p]
    else:
        if not is_map(cur):
            return False
    value = parent[old_parts[-1]]
    if hasattr(value, "unwrap") and not isinstance(value, (Container, Table, InlineTable)):
        value = value.unwrap()
    elif isinstance(value, (Table, InlineTable)):
        value = to_plain(value) if isinstance(value, InlineTable) else value
    del parent[old_parts[-1]]
    dest = get_parent(doc, new_parts, create=True, factory=factory)
    if dest is None:
        return False
    dest[new_parts[-1]] = value
    return True


def deep_merge(target, data, fmt):
    for k, v in data.items():
        if is_map(v) and k in target and is_map(target[k]):
            deep_merge(target[k], v, fmt)
        else:
            if fmt == "toml" and v is None:
                continue
            target[k] = copy.deepcopy(v)


def op_merge(doc, data, fmt):
    if not is_map(doc) or not isinstance(data, dict):
        return False
    deep_merge(doc, data, fmt)
    return True


# --------------------------------------------------------------------------
# JSON
# --------------------------------------------------------------------------

class JsonHandler:
    fmt = "json"

    def load(self, text):
        try:
            data = json.loads(text)
        except Exception as e:
            raise ParseError(str(e))
        self.trailing_nl = text.endswith("\n")
        self.indent = self._detect_indent(text)
        return data

    @staticmethod
    def _detect_indent(text):
        lines = text.splitlines()
        if len([l for l in lines if l.strip()]) <= 1:
            return None
        for line in lines[1:]:
            if line.strip():
                m = re.match(r"^([ \t]+)", line)
                if m:
                    return m.group(1)
                return None
        return None

    def dump(self, data):
        if self.indent is None:
            out = json.dumps(data, ensure_ascii=False)
        else:
            out = json.dumps(data, ensure_ascii=False, indent=self.indent)
        if self.trailing_nl:
            out += "\n"
        return out

    def new_map(self):
        return {}


# --------------------------------------------------------------------------
# YAML
# --------------------------------------------------------------------------

class YamlHandler:
    fmt = "yaml"

    @staticmethod
    def _guess_indent(text):
        lines = [l for l in text.splitlines()
                 if l.strip() and not l.strip().startswith("#")]
        mapping = seq_off = seq_ind = None
        for i in range(len(lines) - 1):
            cur, nxt = lines[i], lines[i + 1]
            body = cur.strip()
            if body.startswith("- "):
                body = body[2:].strip()
            if not re.match(r"^[^#]*:$", body.split(" #")[0].rstrip()):
                continue
            ci = len(cur) - len(cur.lstrip())
            if cur.strip().startswith("- "):
                ci += 2 + (len(cur.strip()[2:]) - len(cur.strip()[2:].lstrip()))
            ni = len(nxt) - len(nxt.lstrip())
            ns = nxt.lstrip()
            if ns.startswith("-") and (len(ns) == 1 or ns[1] == " "):
                if seq_off is None and ni >= ci:
                    seq_off = ni - ci
                    after = ns[1:]
                    seq_ind = seq_off + 1 + (len(after) - len(after.lstrip()) if after.strip() else 1)
            elif mapping is None and ni > ci:
                mapping = ni - ci
            if mapping is not None and seq_off is not None:
                break
        mapping = mapping or 2
        if seq_off is None:
            seq_off, seq_ind = 0, 2
        return mapping, max(seq_ind, seq_off + 2), seq_off

    def load(self, text):
        self.yaml = YAML(typ="rt")
        self.yaml.preserve_quotes = True
        self.yaml.width = 4096
        mapping, seq, off = self._guess_indent(text)
        self.yaml.indent(mapping=mapping, sequence=seq, offset=off)
        self.explicit_start = text.lstrip().startswith("---")
        if self.explicit_start:
            self.yaml.explicit_start = True
        try:
            data = self.yaml.load(text)
        except Exception as e:
            raise ParseError(str(e))
        if data is None:
            data = CommentedMap()
        return data

    def dump(self, data):
        buf = io.StringIO()
        self.yaml.dump(data, buf)
        return buf.getvalue()

    def new_map(self):
        return CommentedMap()


# --------------------------------------------------------------------------
# TOML
# --------------------------------------------------------------------------

class TomlHandler:
    fmt = "toml"

    def load(self, text):
        try:
            return tomlkit.parse(text)
        except Exception as e:
            raise ParseError(str(e))

    def dump(self, data):
        out = tomlkit.dumps(data)
        plain = to_plain(data)
        try:
            ok = to_plain(tomlkit.parse(out)) == plain
        except Exception:
            ok = False
        if not ok:
            out = tomlkit.dumps(plain)
        return out

    def new_map(self):
        return tomlkit.table()


# --------------------------------------------------------------------------
# INI (line-based, formatting preserving)
# --------------------------------------------------------------------------

SECTION_RE = re.compile(r"^\s*\[(?P<name>[^\]]+)\]")
ENTRY_RE = re.compile(r"^(?P<key>[^=:\s][^=:]*?)(?P<sep>\s*[=:]\s*)(?P<value>.*)$")


def ini_format_value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return ""
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str):
        return v
    return json.dumps(to_plain(v), ensure_ascii=False)


def ini_normalize(value, depth):
    """INI holds sections (depth 1) of string values (depth 2)."""
    if isinstance(value, dict) and depth < 2:
        return {k: ini_normalize(v, depth + 1) for k, v in value.items()}
    if value is None:
        return value
    return ini_format_value(value)


class IniHandler:
    fmt = "ini"

    def load(self, text):
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        parser.optionxform = str
        try:
            parser.read_string(text)
        except Exception as e:
            raise ParseError(str(e))
        self.newline = "\r\n" if "\r\n" in text else "\n"
        self.trailing_nl = text.endswith("\n") or text == ""
        lines = text.splitlines()
        # blocks: list of {"name": section or None, "header": line, "items": [...]}
        # items: ("raw", line) or ("entry", key, sep, value, [lines])
        blocks = [{"name": None, "header": None, "items": []}]
        last_entry = None
        for line in lines:
            m = SECTION_RE.match(line)
            stripped = line.strip()
            if m and not stripped.startswith(("#", ";")):
                blocks.append({"name": m.group("name").strip(), "header": line, "items": []})
                last_entry = None
                continue
            cur = blocks[-1]["items"]
            if not stripped or stripped.startswith(("#", ";")):
                cur.append(["raw", line])
                if not stripped:
                    last_entry = None
                continue
            if line[:1].isspace() and last_entry is not None:
                last_entry[4].append(line)
                last_entry[3] = last_entry[3] + "\n" + stripped
                continue
            em = ENTRY_RE.match(line.lstrip())
            if em:
                indent = line[: len(line) - len(line.lstrip())]
                entry = ["entry", em.group("key").strip(), em.group("sep"),
                         em.group("value").strip(), [line], indent]
                cur.append(entry)
                last_entry = entry
            else:
                # key without value
                entry = ["entry", stripped, None, None, [line], ""]
                cur.append(entry)
                last_entry = entry
        self.blocks = blocks
        data = {}
        for b in blocks:
            target = data if b["name"] is None else data.setdefault(b["name"], {})
            for it in b["items"]:
                if it[0] == "entry":
                    target[it[1]] = it[3]
        return data

    def _entry_lines(self, key, value, sep=" = ", indent=""):
        sval = ini_format_value(value)
        parts = sval.split("\n")
        out = [indent + key + sep + parts[0]]
        for p in parts[1:]:
            out.append("    " + p)
        return out

    def _render_block(self, items, newmap):
        """Render the items of a block given the new mapping of key -> value."""
        orig_keys = [it[1] for it in items if it[0] == "entry"]
        new_keys = list(newmap.keys())
        orig_set = set(orig_keys)
        # determine insertion points for new keys
        after = {}  # predecessor key -> list of new keys
        leading = []
        prev = None
        for k in new_keys:
            if k in orig_set:
                prev = k
            else:
                if prev is None:
                    leading.append(k)
                else:
                    after.setdefault(prev, []).append(k)
                    prev_tmp = prev
                    prev = prev_tmp
        default_sep = " = "
        for it in items:
            if it[0] == "entry" and it[2] is not None:
                default_sep = it[2]
                break

        def new_lines(keys):
            res = []
            for k in keys:
                res.extend(self._entry_lines(k, newmap[k], default_sep))
            return res

        out = []
        pending_leading = list(leading)
        if pending_leading and not any(it[0] == "entry" for it in items):
            # no original entries: put leading keys at end of content lines
            content = [it[1] for it in items]
            # strip trailing blank lines to place entries before them
            tail = []
            while content and not content[-1].strip():
                tail.insert(0, content.pop())
            return content + new_lines(pending_leading) + tail
        for it in items:
            if it[0] == "raw":
                out.append(it[1])
                continue
            if pending_leading:
                out.extend(new_lines(pending_leading))
                pending_leading = []
            key = it[1]
            if key in newmap:
                newv = newmap[key]
                if isinstance(newv, str) and newv == it[3]:
                    out.extend(it[4])
                elif newv is None and it[3] is None:
                    out.extend(it[4])
                else:
                    sep = it[2] if it[2] is not None else default_sep
                    out.extend(self._entry_lines(key, newv, sep, it[5]))
            # extra keys after this one
            if key in after:
                # if one of the inserted keys follows chained new keys, they are in order
                out.extend(new_lines(after[key]))
        return out

    def dump(self, data):
        out = []
        root_vals = {k: v for k, v in data.items() if not is_map(v)}
        sections = {k: v for k, v in data.items() if is_map(v)}
        # root block
        root_items = self.blocks[0]["items"]
        out.extend(self._render_block(root_items, root_vals))
        seen = set()
        for b in self.blocks[1:]:
            name = b["name"]
            if name not in sections or name in seen:
                if name in seen and name in sections:
                    continue
                continue
            seen.add(name)
            out.append(b["header"])
            # merge all blocks with the same name (duplicate sections)
            items = []
            for b2 in self.blocks[1:]:
                if b2["name"] == name:
                    items.extend(b2["items"])
            out.extend(self._render_block(items, sections[name]))
        for name, sec in sections.items():
            if name in seen:
                continue
            while out and not out[-1].strip():
                out.pop()
            if out:
                out.append("")
            out.append("[%s]" % name)
            for k, v in sec.items():
                out.extend(self._entry_lines(k, v))
        text = self.newline.join(out)
        if self.trailing_nl and out:
            text += self.newline
        return text

    def new_map(self):
        return {}


HANDLERS = {
    "json": JsonHandler,
    "yaml": YamlHandler,
    "toml": TomlHandler,
    "ini": IniHandler,
}


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def error(msg):
    sys.stderr.write("Error: %s\n" % msg)
    sys.exit(1)


def collect_files(target, exclude):
    result = []
    for root, dirs, files in os.walk(target):
        dirs.sort()
        for f in files:
            ext = os.path.splitext(f)[1].lower()
            if ext not in FORMATS:
                continue
            full = os.path.join(root, f)
            if exclude and os.path.abspath(full) in exclude:
                continue
            rel = os.path.relpath(full, target).replace(os.sep, "/")
            result.append((rel, full, FORMATS[ext]))
    result.sort(key=lambda t: t[0])
    return result


# --------------------------------------------------------------------------
# Checkpoint 2: patterns, templates, conditions
# --------------------------------------------------------------------------

VAR_RE = re.compile(r"\$\{([^}]*)\}")


def is_seq(obj):
    return isinstance(obj, (list, tuple, tomlkit.items.Array, tomlkit.items.AoT))


def child_items(node):
    if is_map(node):
        return [(str(k), k) for k in list(node.keys())]
    if is_seq(node):
        return [(str(i), i) for i in range(len(node))]
    return []


def tokenize_path(path):
    """Split a path on dots outside brackets -> [(name, [bracket contents])]."""
    path = str(path)
    segments = []
    name = []
    brackets = []
    i, n = 0, len(path)
    while i < n:
        c = path[i]
        if c == "[":
            j = path.find("]", i + 1)
            if j < 0:
                name.append(path[i:])
                break
            brackets.append(path[i + 1:j])
            i = j + 1
            continue
        if c == ".":
            segments.append(("".join(name), brackets))
            name, brackets = [], []
            i += 1
            continue
        name.append(c)
        i += 1
    segments.append(("".join(name), brackets))
    return segments


def parse_filter_value(raw):
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "'\"":
        return raw[1:-1], raw[1:-1]
    if raw == "true":
        return True, raw
    if raw == "false":
        return False, raw
    if raw == "null":
        return None, raw
    if re.fullmatch(r"-?\d+", raw):
        return int(raw), raw
    if re.fullmatch(r"-?(\d+\.\d*|\.\d+|\d+)([eE][-+]?\d+)?", raw):
        return float(raw), raw
    return raw, raw


def parse_bracket(content):
    c = content.strip()
    if c == "*":
        return ("all", None)
    if re.fullmatch(r"-?\d+", c):
        return ("idx", int(c))
    if c.startswith("?"):
        conds = []
        for part in c[1:].split("&"):
            if not part.strip():
                continue
            if "=" not in part:
                conds.append((part.strip(), "exists", None, None))
                continue
            k, v = part.split("=", 1)
            neg = False
            if k.endswith("!"):
                neg, k = True, k[:-1]
            if v.startswith("="):
                v = v[1:]
            typed, raw = parse_filter_value(v)
            conds.append((k.strip(), "ne" if neg else "eq", typed, raw))
        return ("filter", conds)
    if len(c) >= 2 and c[0] == c[-1] and c[0] in "'\"":
        return ("lit", c[1:-1])
    return ("lit", content)


def parse_pattern(pattern, allow_vars=True):
    comps = []
    for name, brackets in tokenize_path(pattern):
        if name or not brackets:
            m = re.fullmatch(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)", name)
            if name == "*":
                comps.append(("wild", None))
            elif m and allow_vars:
                comps.append(("var", m.group(1) or m.group(2)))
            else:
                comps.append(("lit", name))
        for b in brackets:
            comps.append(parse_bracket(b))
    return comps


def values_equal(actual, expected, raw):
    actual = to_plain(actual)
    if strict_equal(actual, expected):
        return True
    if isinstance(actual, str) and raw is not None and actual == raw:
        return True
    return False


def element_matches(elem, conds):
    if not is_map(elem):
        return False
    for key, op, typed, raw in conds:
        ok, val = lookup(elem, key)
        if op == "exists":
            if not ok:
                return False
            continue
        if op == "eq":
            if not ok or not values_equal(val, typed, raw):
                return False
        else:
            if ok and values_equal(val, typed, raw):
                return False
    return True


def match_pattern(node, comps, bindings, out, parent=None, key=None):
    if not comps:
        out.append((parent, key, dict(bindings)))
        return
    kind, arg = comps[0]
    if kind == "idx":
        if is_seq(node):
            i = arg
            if i < 0:
                i += len(node)
            if 0 <= i < len(node):
                match_pattern(node[i], comps[1:], bindings, out, node, i)
        return
    if kind == "all":
        if is_seq(node):
            for i in range(len(node)):
                match_pattern(node[i], comps[1:], bindings, out, node, i)
        return
    if kind == "filter":
        if is_seq(node):
            for i in range(len(node)):
                if element_matches(node[i], arg):
                    match_pattern(node[i], comps[1:], bindings, out, node, i)
        return
    for name, real in child_items(node):
        if kind == "lit" and name != arg:
            continue
        b = bindings
        if kind == "var":
            if arg in bindings and bindings[arg] != name:
                continue
            b = dict(bindings)
            b[arg] = name
        match_pattern(node[real], comps[1:], b, out, node, real)


def find_all(doc, path, allow_vars=False):
    comps = parse_pattern(path, allow_vars=allow_vars)
    out = []
    match_pattern(doc, comps, {}, out)
    return [(p, k) for p, k, _ in out if p is not None], len(comps)


def lookup(doc, path):
    """Resolve a path (supports indices / filters). Returns (found, value)."""
    matches, _ = find_all(doc, path)
    if not matches:
        return False, None
    p, k = matches[0]
    return True, p[k]


def lookup_parent(doc, path):
    matches, _ = find_all(doc, path)
    if not matches:
        return None, None
    return matches[0]


def has_array_syntax(path):
    return "[" in str(path)


def value_to_str(v):
    v = to_plain(v)
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return "true" if v else "false"
    if v is None:
        return "null"
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False)
    return str(v)


def substitute(template, variables):
    def rep(m):
        name = m.group(1)
        if name in variables:
            return value_to_str(variables[name])
        return m.group(0)
    return VAR_RE.sub(rep, template)


def substitute_value(value, variables):
    if isinstance(value, str):
        return substitute(value, variables)
    if isinstance(value, dict):
        return {k: substitute_value(v, variables) for k, v in value.items()}
    if isinstance(value, list):
        return [substitute_value(v, variables) for v in value]
    return value


def set_at(parent, key, value, fmt, depth):
    if fmt == "toml" and value is None:
        return False
    if fmt == "ini":
        value = ini_normalize(value, depth)
    parent[key] = copy.deepcopy(value)
    return True


def op_pattern_replace(doc, rule, fmt):
    comps = parse_pattern(rule["key_pattern"])
    matches = []
    match_pattern(doc, comps, {}, matches)
    changed = False
    for parent, key, binds in matches:
        value = substitute_value(rule.get("value"), binds)
        if set_at(parent, key, value, fmt, len(comps)):
            changed = True
    return changed


def op_template(doc, rule, fmt):
    key = rule.get("key")
    if not isinstance(key, str):
        return False
    targets, depth = find_all(doc, key)
    targets = [(p, k) for p, k in targets if isinstance(to_plain(p[k]), str)]
    if not targets:
        return False
    values = {}
    for var, path in (rule.get("variables") or {}).items():
        ok, v = lookup(doc, path)
        if not ok:
            return False
        values[var] = v
    new = substitute(rule["template"], values)
    changed = False
    for parent, last in targets:
        if set_at(parent, last, new, fmt, depth):
            changed = True
    return changed


def strict_equal(a, b):
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    if isinstance(a, (dict, list)) or isinstance(b, (dict, list)):
        return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    return a == b


CONDITION_TYPES = ("current_value_equals", "current_value_not_equals",
                   "current_value_matches")


def condition_holds(current, cond):
    if "current_value_equals" in cond and not strict_equal(
            current, cond["current_value_equals"]):
        return False
    if "current_value_not_equals" in cond and strict_equal(
            current, cond["current_value_not_equals"]):
        return False
    if "current_value_matches" in cond:
        if re.search(cond["current_value_matches"], value_to_str(current)) is None:
            return False
    return True


def op_conditional(doc, rule, fmt):
    key = rule.get("key")
    if not isinstance(key, str):
        return False
    targets, depth = find_all(doc, key)
    cond = rule["condition"]
    changed = False
    for parent, last in targets:
        if not condition_holds(to_plain(parent[last]), cond):
            continue
        if set_at(parent, last, rule.get("value"), fmt, depth):
            changed = True
    return changed


def validate_rules(rules):
    for name in sorted(rules.keys()):
        rule = rules[name]
        if not isinstance(rule, dict):
            continue
        rtype = rule.get("type")
        if rtype == "pattern_replace":
            if not isinstance(rule.get("key_pattern"), str):
                return name, "pattern_replace rule requires a 'key_pattern' string field"
        elif rtype == "template_string":
            if not isinstance(rule.get("template"), str):
                return name, "template_string rule requires a 'template' string field"
            variables = rule.get("variables")
            if not isinstance(variables, dict):
                return name, "template_string rule requires a 'variables' object"
            for var, path in variables.items():
                if not isinstance(path, str):
                    return name, ("template_string variable '%s' must be a string key path"
                                  % var)
        elif rtype == "conditional_replace":
            cond = rule.get("condition")
            if not isinstance(cond, dict):
                return name, "conditional_replace rule requires a 'condition' object"
            if not any(c in cond for c in CONDITION_TYPES):
                return name, ("conditional_replace condition must contain at least one of: "
                              + ", ".join(CONDITION_TYPES))
            if "current_value_matches" in cond:
                pat = cond["current_value_matches"]
                if not isinstance(pat, str):
                    return name, "current_value_matches must be a regex string"
                try:
                    re.compile(pat)
                except re.error as e:
                    return name, "invalid regex in current_value_matches: %s" % e
    return None


def op_rename_array(doc, old_key, new_key):
    old_s, new_s = str(old_key), str(new_key)
    oi, ni = old_s.rfind("."), new_s.rfind(".")
    old_prefix, old_last = (old_s[:oi], old_s[oi + 1:]) if oi >= 0 else ("", old_s)
    new_prefix, new_last = (new_s[:ni], new_s[ni + 1:]) if ni >= 0 else ("", new_s)
    if old_prefix != new_prefix or "[" in old_last or "[" in new_last:
        return False
    if old_last == new_last:
        return False
    if old_prefix:
        parents, _ = find_all(doc, old_prefix)
        nodes = [p[k] for p, k in parents]
    else:
        nodes = [doc]
    changed = False
    for node in nodes:
        if is_map(node) and old_last in node:
            rename_in_place(node, old_last, new_last)
            changed = True
    return changed


def apply_rule(rule, doc, rel, handler):
    rtype = rule.get("type")
    glob = rule.get("glob")
    if glob is not None and not glob_match(glob, rel):
        return False
    if rtype == "replace_value":
        if "key" not in rule:
            return False
        value = rule.get("value")
        if has_array_syntax(rule["key"]):
            targets, depth = find_all(doc, rule["key"])
            changed = False
            for parent, last in targets:
                if set_at(parent, last, value, handler.fmt, depth):
                    changed = True
            return changed
        if handler.fmt == "ini":
            depth = len(split_path(rule["key"]))
            value = ini_normalize(value, depth)
        return op_replace(doc, rule["key"], value, handler.fmt)
    if rtype == "rename_key":
        if "old_key" not in rule or "new_key" not in rule:
            return False
        if has_array_syntax(rule["old_key"]) or has_array_syntax(rule["new_key"]):
            return op_rename_array(doc, rule["old_key"], rule["new_key"])
        return op_rename(doc, rule["old_key"], rule["new_key"], handler.new_map)
    if rtype == "merge_data":
        data = rule.get("data") or {}
        if handler.fmt == "ini" and isinstance(data, dict):
            data = {k: ini_normalize(v, 1) for k, v in data.items()}
        return op_merge(doc, data, handler.fmt)
    if rtype == "pattern_replace":
        return op_pattern_replace(doc, rule, handler.fmt)
    if rtype == "template_string":
        return op_template(doc, rule, handler.fmt)
    if rtype == "conditional_replace":
        return op_conditional(doc, rule, handler.fmt)
    return False


# --------------------------------------------------------------------------
# Checkpoint 3: inheritance
# --------------------------------------------------------------------------

INHERIT_FORMATS = {"yaml": "yaml", "yml": "yaml", "json": "json",
                   "toml": "toml", "ini": "ini"}


def load_inheritance_config(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:
        error("invalid inheritance config: %s" % path)
    if not isinstance(data, dict):
        error("invalid inheritance config: %s" % path)
    result = {}
    for ext, conf in data.items():
        key = str(ext).lower().lstrip(".")
        if key not in INHERIT_FORMATS:
            error("invalid inheritance config: %s" % path)
        if not isinstance(conf, dict):
            error("invalid inheritance config: %s" % path)
        pattern = conf.get("pattern")
        if not isinstance(pattern, str) or not pattern.strip():
            error("invalid inheritance config: %s" % path)
        result[key] = pattern
    return result


def inherit_pattern_for(path, fmt, inherit):
    ext = os.path.splitext(path)[1].lower().lstrip(".")
    if ext in inherit:
        return inherit[ext]
    if fmt in inherit:
        return inherit[fmt]
    if fmt == "yaml":
        for k in ("yaml", "yml"):
            if k in inherit:
                return inherit[k]
    return None


def get_directive(doc, pattern):
    parts = split_path(pattern)
    cur = doc
    for p in parts:
        if not is_map(cur) or p not in cur:
            return None
        cur = cur[p]
    return cur


def remove_directive(doc, pattern):
    parts = split_path(pattern)
    chain = [doc]
    cur = doc
    for p in parts[:-1]:
        cur = cur[p]
        chain.append(cur)
    del chain[-1][parts[-1]]
    for i in range(len(parts) - 1, 0, -1):
        node = chain[i]
        if is_map(node) and len(node) == 0:
            del chain[i - 1][parts[i - 1]]
        else:
            break


def merge_parent(child, parent, fmt, native):
    """Merge parent values into child; child wins. Parent-only keys appended."""
    for k, v in list(parent.items()):
        if k in child:
            if is_map(child[k]) and is_map(v):
                merge_parent(child[k], v, fmt, native)
            continue
        if fmt == "toml" and to_plain(v) is None:
            continue
        if native:
            val = copy.deepcopy(v)
        else:
            val = to_plain(v)
            if fmt == "ini":
                val = ini_normalize(val, 1)
        child[k] = val


def load_any(full, fallback_fmt):
    ext = os.path.splitext(full)[1].lower()
    fmt = FORMATS.get(ext, fallback_fmt)
    with open(full, "r", encoding="utf-8") as fh:
        text = fh.read()
    handler = HANDLERS[fmt]()
    return handler.load(text), fmt


def resolve_inheritance(doc, fmt, full, label, inherit, stack, keep_directive=False):
    """Resolve inheritance in-place. Returns True if doc was modified."""
    pattern = inherit_pattern_for(full, fmt, inherit)
    if pattern is None:
        return False
    target = get_directive(doc, pattern)
    if target is None:
        return False
    target = to_plain(target)
    if not isinstance(target, str) or not target:
        return False
    parent_full = os.path.normpath(os.path.join(os.path.dirname(full), target))
    if not os.path.isfile(parent_full):
        return False
    real = os.path.realpath(parent_full)
    labels = [lbl for _, lbl in stack] + [target]
    if real in [r for r, _ in stack]:
        error("circular dependency detected: %s" % " -> ".join(labels))
    try:
        parent_doc, parent_fmt = load_any(parent_full, fmt)
    except (ParseError, UnicodeDecodeError, OSError):
        error("failed to parse parent config: %s" % target)
    if not is_map(parent_doc):
        error("failed to parse parent config: %s" % target)
    resolve_inheritance(parent_doc, parent_fmt, parent_full, target, inherit,
                        stack + [(real, target)])
    if not keep_directive:
        remove_directive(doc, pattern)
    merge_parent(doc, parent_doc, fmt, native=(parent_fmt == fmt and fmt != "ini"))
    if fmt == "toml":
        fix_toml_spacing(doc)
    return True


def fix_toml_spacing(doc):
    """Ensure a blank line separates root key/values from the first table."""
    try:
        body = doc.body
        for i in range(1, len(body)):
            key, item = body[i]
            if not isinstance(item, (Table, tomlkit.items.AoT)):
                continue
            j = i - 1
            while j >= 0 and isinstance(body[j][1], tomlkit.items.Null):
                j -= 1
            if j < 0:
                break
            pkey, prev = body[j]
            if pkey is not None and not isinstance(prev, (Table, tomlkit.items.AoT)):
                trail = prev.trivia.trail
                if not trail.endswith("\n\n"):
                    prev.trivia.trail = (trail if trail.endswith("\n") else trail + "\n") + "\n"
            break
    except Exception:
        pass


# --------------------------------------------------------------------------
# Checkpoint 4: file relocation
# --------------------------------------------------------------------------

FILE_RULE_TYPES = ("path_rename", "content_rename", "relocate_files")
PATH_VAR_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)")


def is_file_rule(rule):
    return isinstance(rule, dict) and rule.get("scope") == "file"


def norm_rel(path):
    path = str(path).replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    path = path.strip("/")
    norm = os.path.normpath(path).replace(os.sep, "/") if path else ""
    return "" if norm == "." else norm


def compile_path_pattern(pattern):
    """Compile a path pattern ($var, ${var}, *, **) into a regex.

    Returns (regex, wildcard_group_names)."""
    pattern = norm_rel(pattern)
    out = []
    wild = []
    seen_vars = set()
    counter = [0]

    def comp_regex(comp):
        res = []
        pos = 0
        for m in re.finditer(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}|\$[A-Za-z_][A-Za-z0-9_]*|\*", comp):
            res.append(re.escape(comp[pos:m.start()]))
            tok = m.group(0)
            if tok == "*":
                g = "_w%d" % counter[0]
                counter[0] += 1
                wild.append(g)
                res.append("(?P<%s>[^/]*?)" % g)
            else:
                name = tok[2:-1] if tok.startswith("${") else tok[1:]
                if name in seen_vars:
                    res.append("(?P=%s)" % name)
                else:
                    seen_vars.add(name)
                    res.append("(?P<%s>[^/]+?)" % name)
            pos = m.end()
        res.append(re.escape(comp[pos:]))
        return "".join(res)

    comps = pattern.split("/") if pattern else []
    for idx, comp in enumerate(comps):
        last = idx == len(comps) - 1
        if comp == "**":
            if last:
                out.append(".*")
            else:
                out.append("(?:[^/]+/)*")
            continue
        out.append(comp_regex(comp) + ("" if last else "/"))
    return re.compile("^" + "".join(out) + "$", re.DOTALL), wild


def fill_template(template, binds, wild_values):
    """Substitute ${var}/$var and positional '*' in a destination template."""
    wild_iter = iter(wild_values)

    def rep(m):
        tok = m.group(0)
        if tok == "*":
            try:
                return next(wild_iter)
            except StopIteration:
                return tok
        name = m.group(1) or m.group(2)
        if name in binds:
            return value_to_str(binds[name])
        return tok
    return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)|\*",
                  rep, template)


def match_path(pattern, rel):
    regex, wild = compile_path_pattern(pattern)
    m = regex.match(rel)
    if not m:
        return None
    gd = m.groupdict()
    binds = {k: v for k, v in gd.items() if not k.startswith("_w")}
    wild_values = [gd[g] for g in wild]
    return binds, wild_values


def validate_file_rules(rules):
    for name in sorted(rules.keys()):
        rule = rules[name]
        if not is_file_rule(rule):
            continue
        rtype = rule.get("type")
        if rtype == "path_rename":
            for f in ("path_pattern", "new_path"):
                if not isinstance(rule.get(f), str) or not rule.get(f):
                    error("invalid rule '%s': path_rename rule requires a '%s' string field"
                          % (name, f))
        elif rtype == "content_rename":
            pat = rule.get("file_pattern")
            if not isinstance(pat, str) or not glob_is_valid(pat):
                error("invalid file pattern in rule '%s': %s" % (name, pat))
            if not isinstance(rule.get("new_path"), str) or not rule.get("new_path"):
                error("invalid rule '%s': content_rename rule requires a 'new_path' string field"
                      % name)
            variables = rule.get("variables", {})
            if not isinstance(variables, dict) or not all(
                    isinstance(v, str) for v in variables.values()):
                error("invalid rule '%s': content_rename rule requires a 'variables' object"
                      % name)
        elif rtype == "relocate_files":
            for f in ("source_pattern", "destination"):
                if not isinstance(rule.get(f), str) or not rule.get(f):
                    error("invalid rule '%s': relocate_files rule requires a '%s' string field"
                          % (name, f))


def plan_rule_moves(rule, current, docs):
    """Return list of (src, dst) for a single rule given current paths."""
    rtype = rule.get("type")
    moves = []
    for rel in sorted(current):
        dst = None
        if rtype == "path_rename":
            res = match_path(rule["path_pattern"], rel)
            if res is None:
                continue
            dst = fill_template(rule["new_path"], res[0], res[1])
        elif rtype == "relocate_files":
            res = match_path(rule["source_pattern"], rel)
            if res is None:
                continue
            dest = fill_template(rule["destination"], res[0], res[1])
            base = rel.rsplit("/", 1)[-1]
            if dest.endswith("/") or os.path.splitext(dest)[1].lower() not in FORMATS:
                dst = dest.rstrip("/") + "/" + base if dest.strip("/") else base
            else:
                dst = dest
        elif rtype == "content_rename":
            pat = rule["file_pattern"]
            if not glob_match(pat, rel):
                continue
            doc = docs.get(rel)
            if doc is None or not is_map(doc):
                continue
            values = {}
            ok = True
            for var, path in (rule.get("variables") or {}).items():
                found, val = lookup(doc, path)
                if not found:
                    ok = False
                    break
                values[var] = val
            if not ok:
                continue
            new = fill_template(rule["new_path"], values, [])
            d = rel.rsplit("/", 1)[0] if "/" in rel else ""
            dst = (d + "/" + new) if d else new
        else:
            continue
        dst = norm_rel(dst)
        if not dst or dst.startswith("../") or dst == "..":
            continue
        if dst == rel:
            continue
        moves.append((rel, dst))
    return moves


def plan_relocations(file_rules, rels, docs, target):
    """Simulate all file rules. Returns (events, final_map orig->final)."""
    current = {r: r for r in rels}  # current path -> original path
    originals = set(rels)
    docs_cur = {r: docs[r] for r in rels}
    events = []
    for name, rule in file_rules:
        moves = plan_rule_moves(rule, list(current.keys()), docs_cur)
        if not moves:
            continue
        seen = set()
        for src, dst in moves:
            if dst in seen or dst in current:
                error("destination already exists: %s" % dst)
            if dst not in originals and os.path.lexists(os.path.join(target, dst)):
                error("destination already exists: %s" % dst)
            # A path prefix of dst being a file (or dst a prefix dir of a file)
            parts = dst.split("/")
            for k in range(1, len(parts)):
                pre = "/".join(parts[:k])
                if pre in current or pre in seen:
                    error("destination already exists: %s" % dst)
            seen.add(dst)
        for src, dst in moves:
            orig = current.pop(src)
            doc = docs_cur.pop(src)
            current[dst] = orig
            docs_cur[dst] = doc
            events.append((src, dst))
    final = {orig: cur for cur, orig in current.items()}
    return events, final


def set_directive(doc, pattern, value):
    parts = split_path(pattern)
    cur = doc
    for p in parts[:-1]:
        cur = cur[p]
    cur[parts[-1]] = value


def update_references(loaded_by_rel, final, inherit, target):
    """Recompute inheritance directives after relocation.

    Returns list of original rels whose directive changed."""
    changed = []
    orig_set = set(final.keys())
    for orig, (handler, doc) in loaded_by_rel.items():
        if not is_map(doc):
            continue
        if inherit:
            pattern = inherit_pattern_for(orig, handler.fmt, inherit)
        else:
            pattern = "extends"
        if pattern is None:
            continue
        ref = get_directive(doc, pattern)
        if ref is None:
            continue
        ref_plain = to_plain(ref)
        if not isinstance(ref_plain, str) or not ref_plain:
            continue
        if os.path.isabs(ref_plain):
            continue
        old_dir = os.path.dirname(orig)
        old_target = norm_rel(os.path.normpath(os.path.join(old_dir, ref_plain)))
        if not old_target or old_target.startswith(".."):
            continue
        if old_target not in orig_set:
            continue
        new_target = final[old_target]
        new_dir = os.path.dirname(final[orig])
        new_ref = os.path.relpath(new_target, new_dir or ".").replace(os.sep, "/")
        if new_ref == ref_plain:
            continue
        if os.path.normpath(new_ref) == os.path.normpath(ref_plain):
            continue
        set_directive(doc, pattern, new_ref)
        changed.append(orig)
    return changed


def parent_refs(loaded, inherit):
    """Original rels referenced as inheritance parents by other files."""
    parents = set()
    rels = {rel for rel, *_ in loaded}
    for rel, full, handler, doc, text in loaded:
        if not is_map(doc):
            continue
        pattern = inherit_pattern_for(rel, handler.fmt, inherit)
        if pattern is None:
            continue
        ref = to_plain(get_directive(doc, pattern))
        if not isinstance(ref, str) or not ref:
            continue
        t = norm_rel(os.path.normpath(os.path.join(os.path.dirname(rel), ref)))
        if t in rels and t != rel:
            parents.add(t)
    return parents


# --------------------------------------------------------------------------
# Checkpoint 5: validation rules
# --------------------------------------------------------------------------

VALIDATION_TYPES = ("require_keys", "validate_type", "validate_value",
                    "unique_array_values")
TYPE_NAMES = ("string", "number", "boolean", "array", "object", "null")
CONSTRAINT_KEYS = ("enum", "min", "max", "pattern", "length_min", "length_max")


def is_validation_rule(rule):
    return isinstance(rule, dict) and rule.get("scope") == "validation"


def path_components(path):
    """Tokenize a key path into [(kind, arg, raw_text)]."""
    comps = []
    for name, brackets in tokenize_path(path):
        if name or not brackets:
            comps.append(("wild", None, name) if name == "*" else ("lit", name, name))
        for b in brackets:
            kind, arg = parse_bracket(b)
            comps.append((kind, arg, "[" + b + "]"))
    return comps


def _join(prefix, comp_kind, text):
    if comp_kind in ("lit", "wild"):
        return text if not prefix else prefix + "." + text
    return prefix + text


def _rest_text(prefix, comps):
    out = prefix
    for kind, _, raw in comps:
        out = _join(out, kind, raw)
    return out


def walk_concrete(node, comps, prefix, found, missing):
    """Resolve comps against node, recording concrete paths found / missing."""
    if not comps:
        found.append((prefix, node))
        return
    kind, arg, raw = comps[0]
    rest = comps[1:]
    if kind in ("idx", "all", "filter"):
        if not is_seq(node):
            missing.append(_rest_text(prefix, comps))
            return
        if kind == "idx":
            i = arg + len(node) if arg < 0 else arg
            if 0 <= i < len(node):
                walk_concrete(node[i], rest, "%s[%d]" % (prefix, i), found, missing)
            else:
                missing.append(_rest_text(prefix, comps))
            return
        for i in range(len(node)):
            if kind == "filter" and not element_matches(node[i], arg):
                continue
            walk_concrete(node[i], rest, "%s[%d]" % (prefix, i), found, missing)
        return
    if not is_map(node):
        missing.append(_rest_text(prefix, comps))
        return
    if kind == "wild":
        for name, real in child_items(node):
            walk_concrete(node[real], rest, _join(prefix, "lit", name), found, missing)
        return
    if arg in node:
        walk_concrete(node[arg], rest, _join(prefix, "lit", arg), found, missing)
    else:
        missing.append(_rest_text(prefix, comps))


def resolve_concrete(doc, path):
    found, missing = [], []
    walk_concrete(doc, path_components(path), "", found, missing)
    return found, missing


def json_type_name(v):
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


def fmt_scalar(v):
    if isinstance(v, float) and v.is_integer() and abs(v) < 1e16:
        return repr(v)
    return value_to_str(v)


def validate_validation_rules(rules):
    for name in sorted(rules.keys()):
        rule = rules[name]
        if not is_validation_rule(rule):
            continue
        rtype = rule.get("type")
        if rtype not in VALIDATION_TYPES:
            error("invalid rule '%s': unknown validation rule type: %s" % (name, rtype))
        if rtype == "require_keys":
            keys = rule.get("keys")
            if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
                error("invalid rule '%s': require_keys rule requires a 'keys' array of strings"
                      % name)
        elif rtype == "validate_type":
            if not isinstance(rule.get("key"), str):
                error("invalid rule '%s': validate_type rule requires a 'key' string field"
                      % name)
            if rule.get("expected_type") not in TYPE_NAMES:
                error("invalid rule '%s': unsupported expected_type: %s"
                      % (name, rule.get("expected_type")))
        elif rtype == "validate_value":
            if not isinstance(rule.get("key"), str):
                error("invalid rule '%s': validate_value rule requires a 'key' string field"
                      % name)
            c = rule.get("constraint")
            if not isinstance(c, dict):
                error("invalid rule '%s': validate_value rule requires a 'constraint' object"
                      % name)
            if "enum" in c and not isinstance(c["enum"], list):
                error("invalid rule '%s': enum constraint must be an array" % name)
            for k in ("min", "max"):
                if k in c and (isinstance(c[k], bool) or not isinstance(c[k], (int, float))):
                    error("invalid rule '%s': %s constraint must be a number" % (name, k))
            for k in ("length_min", "length_max"):
                if k in c and (isinstance(c[k], bool) or not isinstance(c[k], (int, float))):
                    error("invalid rule '%s': %s constraint must be a number" % (name, k))
            if "pattern" in c:
                if not isinstance(c["pattern"], str):
                    error("invalid rule '%s': pattern constraint must be a string" % name)
                try:
                    re.compile(c["pattern"])
                except re.error as e:
                    error("invalid rule '%s': invalid regex in pattern: %s" % (name, e))
        elif rtype == "unique_array_values":
            for f in ("array_path", "field"):
                if not isinstance(rule.get(f), str) or not rule.get(f):
                    error("invalid rule '%s': unique_array_values rule requires a '%s' "
                          "string field" % (name, f))


def check_constraints(path, value, c):
    errors = []
    if "enum" in c:
        allowed = [to_plain(a) for a in c["enum"]]
        if not any(strict_equal(value, a) for a in allowed):
            errors.append("value '%s' at key '%s' not in allowed values: [%s]" % (
                value_to_str(value), path, ", ".join(value_to_str(a) for a in allowed)))
    is_num = isinstance(value, (int, float)) and not isinstance(value, bool)
    if "min" in c and is_num and value < c["min"]:
        errors.append("value %s at key '%s' is less than min: %s" % (
            fmt_scalar(value), path, fmt_scalar(c["min"])))
    if "max" in c and is_num and value > c["max"]:
        errors.append("value %s at key '%s' exceeds max: %s" % (
            fmt_scalar(value), path, fmt_scalar(c["max"])))
    if "pattern" in c:
        s = value_to_str(value)
        if re.search(c["pattern"], s) is None:
            errors.append("value '%s' at key '%s' does not match pattern: %s" % (
                s, path, c["pattern"]))
    if isinstance(value, (str, list)):
        n = len(value)
        if "length_min" in c and n < c["length_min"]:
            errors.append("value at key '%s' length %d is less than min length: %s" % (
                path, n, fmt_scalar(c["length_min"])))
        if "length_max" in c and n > c["length_max"]:
            errors.append("value at key '%s' length %d exceeds max length: %s" % (
                path, n, fmt_scalar(c["length_max"])))
    return errors


def run_validation_rule(rule, doc):
    rtype = rule.get("type")
    errors = []
    if rtype == "require_keys":
        for key in rule.get("keys") or []:
            _, missing = resolve_concrete(doc, key)
            for m in missing:
                errors.append("missing required key: %s" % m)
    elif rtype == "validate_type":
        found, _ = resolve_concrete(doc, rule["key"])
        expected = rule["expected_type"]
        for path, val in found:
            got = json_type_name(to_plain(val))
            if got != expected:
                errors.append("expected type %s at key '%s', got %s" % (expected, path, got))
    elif rtype == "validate_value":
        found, _ = resolve_concrete(doc, rule["key"])
        for path, val in found:
            errors.extend(check_constraints(path, to_plain(val), rule["constraint"]))
    elif rtype == "unique_array_values":
        found, _ = resolve_concrete(doc, rule["array_path"])
        for path, arr in found:
            if not is_seq(arr):
                continue
            seen, dups = set(), []
            for elem in arr:
                ok, v = lookup(elem, rule["field"]) if is_map(elem) else (False, None)
                if not ok:
                    continue
                k = json.dumps(to_plain(v), sort_keys=True)
                if k in seen:
                    s = value_to_str(v)
                    if s not in dups:
                        dups.append(s)
                else:
                    seen.add(k)
            if dups:
                errors.append("duplicate values for field '%s' in array at '%s': %s" % (
                    rule["field"], path, ", ".join(dups)))
    return errors


def run_validation(rules, loaded):
    names = [n for n in sorted(rules.keys()) if is_validation_rule(rules[n])]
    events = []
    if not names:
        return events
    for rel, full, handler, doc, text in loaded:
        for name in names:
            rule = rules[name]
            glob = rule.get("glob")
            if glob is not None and not glob_match(glob, rel):
                continue
            for msg in run_validation_rule(rule, doc):
                events.append({"event": "validation_failed", "file": rel,
                               "rule": name, "error": msg})
    return events


def parse_args(argv):
    positional = []
    inheritance = None
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--inheritance":
            if i + 1 >= len(argv):
                return None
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
        return None
    return positional[0], positional[1], inheritance


def main(argv):
    parsed = parse_args(argv)
    if parsed is None:
        sys.stderr.write("Usage: python migrate.py rules.json /path/to/configs "
                         "[--inheritance inheritance.json]\n")
        return 1
    rules_path, target, inherit_path = parsed
    if not os.path.isfile(rules_path):
        error("rules file not found: %s" % rules_path)
    try:
        with open(rules_path, "r", encoding="utf-8") as fh:
            rules = json.load(fh)
    except Exception:
        error("invalid rules file: %s" % rules_path)
    if not isinstance(rules, dict):
        error("invalid rules file: %s" % rules_path)
    problem = validate_rules(rules)
    if problem is not None:
        error("invalid rule '%s': %s" % problem)
    inherit = None
    if inherit_path is not None:
        inherit = load_inheritance_config(inherit_path)
    if not os.path.isdir(target):
        error("target directory not found: %s" % target)

    file_rules = [(n, rules[n]) for n in sorted(rules.keys()) if is_file_rule(rules[n])]
    validate_file_rules(rules)
    validate_validation_rules(rules)

    excludes = {os.path.abspath(rules_path)}
    if inherit_path is not None:
        excludes.add(os.path.abspath(inherit_path))
    files = collect_files(target, excludes)

    # Parse everything first so that a broken file aborts before any write.
    loaded = []
    for rel, full, fmt in files:
        display = os.path.join(target, rel)
        try:
            with open(full, "r", encoding="utf-8") as fh:
                text = fh.read()
            handler = HANDLERS[fmt]()
            doc = handler.load(text)
        except (ParseError, UnicodeDecodeError, OSError):
            error("failed to parse %s" % display)
        loaded.append((rel, full, handler, doc, text))

    keep_directive = bool(file_rules)
    skip_content = set()
    if inherit and file_rules:
        skip_content = parent_refs(loaded, inherit)

    # Resolve inheritance for all files before applying any rule / writing.
    inherited = {}
    if inherit:
        for rel, full, handler, doc, text in loaded:
            if not is_map(doc):
                continue
            real = os.path.realpath(full)
            changed = resolve_inheritance(doc, handler.fmt, full, rel, inherit,
                                          [(real, rel)], keep_directive=keep_directive)
            inherited[rel] = changed

    # Validation phase: after inheritance, before any transformation.
    failures = run_validation(rules, loaded)
    if failures:
        for ev in failures:
            sys.stdout.write(json.dumps(ev) + "\n")
        sys.stdout.flush()
        return 1

    events = []
    dirty = set()
    rule_names = [n for n in sorted(rules.keys())
                  if not is_file_rule(rules[n]) and not is_validation_rule(rules[n])]
    for rel, full, handler, doc, text in loaded:
        applied = []
        if rel not in skip_content:
            for name in rule_names:
                rule = rules[name]
                if not isinstance(rule, dict):
                    continue
                before = to_plain(doc)
                try:
                    ok = apply_rule(rule, doc, rel, handler)
                except Exception:
                    ok = False
                if ok and to_plain(doc) != before:
                    applied.append(name)
        if not applied and not inherited.get(rel):
            continue
        dirty.add(rel)
        events.append({"event": "file_updated", "file": rel, "rules_applied": applied})

    final = {rel: rel for rel, *_ in loaded}
    moves = []
    ref_updates = []
    if file_rules:
        docs = {rel: doc for rel, full, handler, doc, text in loaded}
        moves, final = plan_relocations(file_rules, [r for r, *_ in loaded], docs, target)
        if moves:
            by_rel = {rel: (handler, doc) for rel, full, handler, doc, text in loaded}
            ref_updates = update_references(by_rel, final, inherit, target)
            dirty.update(ref_updates)

    # Write phase: content changes, then moves, then reference updates.
    for rel, full, handler, doc, text in loaded:
        if rel not in dirty:
            continue
        new_text = handler.dump(doc)
        if new_text != text:
            with open(full, "w", encoding="utf-8", newline="") as fh:
                fh.write(new_text)
    tmp_moves = []
    if moves:
        # Move every relocated file to a unique temp name first, then to final.
        for idx, (orig, dst) in enumerate(sorted(final.items())):
            if orig == dst:
                continue
            src_full = os.path.join(target, orig)
            tmp = src_full + ".__migrate_tmp_%d" % idx
            os.rename(src_full, tmp)
            tmp_moves.append((tmp, os.path.join(target, dst)))
        for tmp, dst_full in tmp_moves:
            d = os.path.dirname(dst_full)
            if d:
                os.makedirs(d, exist_ok=True)
            os.rename(tmp, dst_full)
        # Remove directories left empty by moves.
        for orig, dst in final.items():
            if orig == dst:
                continue
            d = os.path.dirname(os.path.join(target, orig))
            while d and os.path.abspath(d) != os.path.abspath(target):
                try:
                    os.rmdir(d)
                except OSError:
                    break
                d = os.path.dirname(d)

    out = sys.stdout
    for ev in events:
        out.write(json.dumps(ev) + "\n")
    for src, dst in moves:
        out.write(json.dumps({"event": "file_relocated", "from": src, "to": dst}) + "\n")
    for orig in sorted(ref_updates, key=lambda r: final[r]):
        out.write(json.dumps({"event": "file_updated", "file": final[orig],
                              "rules_applied": [],
                              "reason": "inheritance_reference_update"}) + "\n")
    out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
