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


def split_path(path):
    return [p for p in str(path).split(".")]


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

def _walk(doc, parts):
    """Return the mapping containing the final part, or None."""
    cur = doc
    for p in parts[:-1]:
        if not isinstance(cur, Mapping) or p not in cur:
            return None
        cur = cur[p]
    if not isinstance(cur, MutableMapping):
        return None
    return cur


def op_replace_value(doc, key, value):
    parts = split_path(key)
    parent = _walk(doc, parts)
    if parent is None or parts[-1] not in parent:
        return
    parent[parts[-1]] = copy.deepcopy(value)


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


def op_rename_key(doc, old_key, new_key):
    old_parts = split_path(old_key)
    new_parts = split_path(new_key)
    parent = _walk(doc, old_parts)
    if parent is None or old_parts[-1] not in parent:
        return
    if old_parts == new_parts:
        return
    # Renaming a key into its own subtree is not meaningful.
    if new_parts[:len(old_parts)] == old_parts:
        return
    if old_parts[:-1] == new_parts[:-1]:
        _rename_in_place(parent, old_parts[-1], new_parts[-1])
        return
    # Validate / create destination parent.
    cur = doc
    for p in new_parts[:-1]:
        if p in cur:
            if not isinstance(cur[p], MutableMapping):
                return
        cur = cur[p] if p in cur else None
        if cur is None:
            break
    value = parent[old_parts[-1]]
    del parent[old_parts[-1]]
    cur = doc
    for p in new_parts[:-1]:
        if p not in cur:
            cur[p] = {}
        cur = cur[p]
    cur[new_parts[-1]] = value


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


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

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


def main(argv):
    if len(argv) != 2:
        sys.stderr.write("Usage: python migrate.py RULES_FILE TARGET_DIR\n")
        sys.exit(1)
    rules_path, target = argv
    if not os.path.isfile(rules_path):
        fail("rules file not found: " + rules_path)
    try:
        with open(rules_path, encoding="utf-8") as f:
            rules = json.load(f)
    except (ValueError, OSError):
        fail("invalid rules file: " + rules_path)
    if not isinstance(rules, dict):
        fail("invalid rules file: " + rules_path)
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

    rule_names = sorted(rules.keys())
    for rel, full, fmt, text, doc in loaded:
        handler = HANDLERS[fmt]
        data_root = doc.data if fmt == "ini" else doc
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
        if not applied:
            continue
        out = handler.dump(doc, text)
        with open(full, "w", encoding="utf-8", newline="") as f:
            f.write(out)
        print(json.dumps({"event": "file_updated", "file": rel,
                          "rules_applied": applied}))
        sys.stdout.flush()


if __name__ == "__main__":
    main(sys.argv[1:])
