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
        else:
            out.append(re.escape(c))
        i += 1
    return re.compile("^" + "".join(out) + "$", re.DOTALL)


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
            if exclude is not None and os.path.abspath(full) == exclude:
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


def lookup(doc, path):
    """Resolve a dotted path (supports list indices). Returns (found, value)."""
    cur = doc
    for p in split_path(path):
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


def lookup_parent(doc, path):
    parts = split_path(path)
    if len(parts) > 1:
        ok, parent = lookup(doc, ".".join(parts[:-1]))
    else:
        ok, parent = True, doc
    if not ok:
        return None, None
    last = parts[-1]
    if is_map(parent):
        if last not in parent:
            return None, None
        return parent, last
    if is_seq(parent):
        if re.fullmatch(r"\d+", last) and int(last) < len(parent):
            return parent, int(last)
    return None, None


def parse_pattern(pattern):
    comps = []
    for c in split_path(pattern):
        m = re.fullmatch(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)", c)
        if c == "*":
            comps.append(("wild", None))
        elif m:
            comps.append(("var", m.group(1) or m.group(2)))
        else:
            comps.append(("lit", c))
    return comps


def match_pattern(node, comps, bindings, out, parent=None, key=None):
    if not comps:
        out.append((parent, key, dict(bindings)))
        return
    kind, arg = comps[0]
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
    parent, last = lookup_parent(doc, key)
    if parent is None:
        return False
    current = to_plain(parent[last])
    if not isinstance(current, str):
        return False
    values = {}
    for var, path in (rule.get("variables") or {}).items():
        ok, v = lookup(doc, path)
        if not ok:
            return False
        values[var] = v
    new = substitute(rule["template"], values)
    return set_at(parent, last, new, fmt, len(split_path(key)))


def strict_equal(a, b):
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    if isinstance(a, (dict, list)) or isinstance(b, (dict, list)):
        return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)
    return a == b


CONDITION_TYPES = ("current_value_equals", "current_value_not_equals",
                   "current_value_matches")


def op_conditional(doc, rule, fmt):
    key = rule.get("key")
    if not isinstance(key, str):
        return False
    parent, last = lookup_parent(doc, key)
    if parent is None:
        return False
    current = to_plain(parent[last])
    cond = rule["condition"]
    if "current_value_equals" in cond and not strict_equal(
            current, cond["current_value_equals"]):
        return False
    if "current_value_not_equals" in cond and strict_equal(
            current, cond["current_value_not_equals"]):
        return False
    if "current_value_matches" in cond:
        if re.search(cond["current_value_matches"], value_to_str(current)) is None:
            return False
    return set_at(parent, last, rule.get("value"), fmt, len(split_path(key)))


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


def apply_rule(rule, doc, rel, handler):
    rtype = rule.get("type")
    glob = rule.get("glob")
    if glob is not None and not glob_match(glob, rel):
        return False
    if rtype == "replace_value":
        if "key" not in rule:
            return False
        value = rule.get("value")
        if handler.fmt == "ini":
            depth = len(split_path(rule["key"]))
            value = ini_normalize(value, depth)
        return op_replace(doc, rule["key"], value, handler.fmt)
    if rtype == "rename_key":
        if "old_key" not in rule or "new_key" not in rule:
            return False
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


def main(argv):
    if len(argv) != 3:
        sys.stderr.write("Usage: python migrate.py rules.json /path/to/configs\n")
        return 1
    rules_path, target = argv[1], argv[2]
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
    if not os.path.isdir(target):
        error("target directory not found: %s" % target)

    files = collect_files(target, os.path.abspath(rules_path))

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

    rule_names = sorted(rules.keys())
    for rel, full, handler, doc, text in loaded:
        applied = []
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
        if not applied:
            continue
        new_text = handler.dump(doc)
        if new_text != text:
            with open(full, "w", encoding="utf-8", newline="") as fh:
                fh.write(new_text)
        sys.stdout.write(json.dumps({"event": "file_updated", "file": rel,
                                     "rules_applied": applied}) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
