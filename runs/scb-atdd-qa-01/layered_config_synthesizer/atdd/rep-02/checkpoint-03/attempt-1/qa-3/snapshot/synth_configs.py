#!/usr/bin/env python3
"""synth_configs: merge layered YAML/JSON inputs into a canonical experiment spec."""

import copy
import csv
import io
import json
import os
import re
import sys


# --------------------------------------------------------------------------- errors


class AppError(Exception):
    def __init__(self, code, message, path=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.path = path


class YamlError(Exception):
    pass


# --------------------------------------------------------------------------- YAML subset parser

_INT_RE = re.compile(r"^[-+]?[0-9]+$")
_HEX_RE = re.compile(r"^0x[0-9a-fA-F]+$")
_OCT_RE = re.compile(r"^0o[0-7]+$")
_FLOAT_RE = re.compile(r"^[-+]?(\.[0-9]+|[0-9]+(\.[0-9]*)?)([eE][-+]?[0-9]+)?$")


def resolve_scalar(text):
    t = text.strip()
    if t in ("", "~", "null", "Null", "NULL"):
        return None
    if t in ("true", "True", "TRUE"):
        return True
    if t in ("false", "False", "FALSE"):
        return False
    if _INT_RE.match(t):
        return int(t)
    if _HEX_RE.match(t):
        return int(t[2:], 16)
    if _OCT_RE.match(t):
        return int(t[2:], 8)
    if _FLOAT_RE.match(t):
        return float(t)
    if t in (".inf", ".Inf", ".INF", "+.inf", "+.Inf", "+.INF"):
        return float("inf")
    if t in ("-.inf", "-.Inf", "-.INF"):
        return float("-inf")
    if t in (".nan", ".NaN", ".NAN"):
        return float("nan")
    return t


_ESCAPES = {
    "0": "\0", "a": "\a", "b": "\b", "t": "\t", "\t": "\t", "n": "\n", "v": "\v",
    "f": "\f", "r": "\r", "e": "\x1b", " ": " ", '"': '"', "/": "/", "\\": "\\",
    "N": "\x85", "_": "\xa0", "L": " ", "P": " ",
}


def parse_quoted(s, i):
    """Parse a quoted scalar starting at s[i]; return (value, index after closing quote)."""
    q = s[i]
    i += 1
    out = []
    n = len(s)
    if q == "'":
        while i < n:
            ch = s[i]
            if ch == "'":
                if i + 1 < n and s[i + 1] == "'":
                    out.append("'")
                    i += 2
                    continue
                return "".join(out), i + 1
            out.append(ch)
            i += 1
        raise YamlError("unterminated single-quoted string")
    while i < n:
        ch = s[i]
        if ch == '"':
            return "".join(out), i + 1
        if ch == "\\":
            if i + 1 >= n:
                break
            e = s[i + 1]
            if e in _ESCAPES:
                out.append(_ESCAPES[e])
                i += 2
                continue
            width = {"x": 2, "u": 4, "U": 8}.get(e)
            if width is None:
                raise YamlError("invalid escape sequence \\%s" % e)
            hexpart = s[i + 2:i + 2 + width]
            if len(hexpart) != width or not re.match(r"^[0-9a-fA-F]+$", hexpart):
                raise YamlError("invalid escape sequence")
            out.append(chr(int(hexpart, 16)))
            i += 2 + width
            continue
        out.append(ch)
        i += 1
    raise YamlError("unterminated double-quoted string")


def strip_comment(s):
    in_s = in_d = False
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if in_d:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_d = False
        elif in_s:
            if ch == "'":
                in_s = False
        else:
            if ch == '"':
                in_d = True
            elif ch == "'":
                in_s = True
            elif ch == "#" and (i == 0 or s[i - 1] in " \t"):
                return s[:i]
        i += 1
    return s


def flow_balanced(s):
    depth = 0
    in_s = in_d = False
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if in_d:
            if ch == "\\":
                i += 2
                continue
            if ch == '"':
                in_d = False
        elif in_s:
            if ch == "'":
                in_s = False
        else:
            if ch == '"':
                in_d = True
            elif ch == "'":
                in_s = True
            elif ch in "[{":
                depth += 1
            elif ch in "]}":
                depth -= 1
        i += 1
    return depth <= 0 and not in_s and not in_d


class FlowParser:
    def __init__(self, text, anchors):
        self.s = text
        self.i = 0
        self.anchors = anchors

    def ws(self):
        while self.i < len(self.s) and self.s[self.i] in " \t\r\n":
            self.i += 1

    def peek(self):
        self.ws()
        return self.s[self.i] if self.i < len(self.s) else ""

    def parse_all(self):
        v = self.value()
        if self.peek() != "":
            raise YamlError("unexpected trailing content in flow value")
        return v

    def plain(self, is_key=False):
        start = self.i
        s = self.s
        while self.i < len(s):
            ch = s[self.i]
            if ch in ",[]{}":
                break
            if ch == ":" and (self.i + 1 >= len(s) or s[self.i + 1] in " \t,[]{}"):
                break
            self.i += 1
        return s[start:self.i].strip()

    def value(self):
        ch = self.peek()
        if ch == "":
            raise YamlError("unexpected end of flow value")
        anchor = None
        while ch in ("&", "!"):
            start = self.i
            while self.i < len(self.s) and self.s[self.i] not in " \t,[]{}":
                self.i += 1
            if ch == "&":
                anchor = self.s[start + 1:self.i]
            ch = self.peek()
        if ch == "{":
            v = self.mapping()
        elif ch == "[":
            v = self.sequence()
        elif ch in "\"'":
            v, self.i = parse_quoted(self.s, self.i)
        elif ch == "*":
            start = self.i + 1
            while self.i < len(self.s) and self.s[self.i] not in " \t,[]{}":
                self.i += 1
            name = self.s[start:self.i]
            if name not in self.anchors:
                raise YamlError("unknown alias *%s" % name)
            v = copy.deepcopy(self.anchors[name])
        elif ch in "]},":
            v = None
        else:
            v = resolve_scalar(self.plain())
        if anchor:
            self.anchors[anchor] = v
        return v

    def mapping(self):
        self.i += 1
        result = {}
        while True:
            ch = self.peek()
            if ch == "}":
                self.i += 1
                return result
            if ch == "":
                raise YamlError("unterminated flow mapping")
            if ch in "\"'":
                key, self.i = parse_quoted(self.s, self.i)
            else:
                key = self.plain(is_key=True)
                if key == "":
                    raise YamlError("empty key in flow mapping")
            ch = self.peek()
            if ch == ":":
                self.i += 1
                nxt = self.peek()
                val = None if nxt in (",", "}") else self.value()
            elif ch in (",", "}"):
                val = None
            else:
                raise YamlError("expected ':' in flow mapping")
            key = str(key)
            if key in result:
                raise YamlError("duplicate key '%s'" % key)
            result[key] = val
            ch = self.peek()
            if ch == ",":
                self.i += 1
            elif ch != "}":
                raise YamlError("expected ',' or '}' in flow mapping")

    def sequence(self):
        self.i += 1
        result = []
        while True:
            ch = self.peek()
            if ch == "]":
                self.i += 1
                return result
            if ch == "":
                raise YamlError("unterminated flow sequence")
            if ch == ",":
                raise YamlError("empty entry in flow sequence")
            result.append(self.value())
            ch = self.peek()
            if ch == ",":
                self.i += 1
            elif ch != "]":
                raise YamlError("expected ',' or ']' in flow sequence")


def _indent(line):
    return len(line) - len(line.lstrip(" "))


def _is_blank(line):
    s = line.strip()
    return s == "" or s.startswith("#")


def _is_seq_entry(c):
    return c == "-" or c.startswith("- ") or c.startswith("-\t")


def split_key(c):
    """Return (key, rest) if c is a block mapping entry, else None."""
    if not c or c[0] in "[{#" or _is_seq_entry(c):
        return None
    if c[0] in "\"'":
        try:
            key, j = parse_quoted(c, 0)
        except YamlError:
            return None
        after = c[j:].lstrip(" \t")
        if after.startswith(":"):
            return key, after[1:]
        return None
    for idx, ch in enumerate(c):
        if ch == "#" and idx > 0 and c[idx - 1] in " \t":
            return None
        if ch == ":" and (idx + 1 == len(c) or c[idx + 1] in " \t"):
            key = c[:idx].rstrip()
            if key == "":
                return None
            return key, c[idx + 1:]
    return None


class BlockParser:
    def __init__(self, text):
        self.anchors = {}
        self.lines = self._preprocess(text)
        self.pos = 0

    @staticmethod
    def _preprocess(text):
        if text.startswith("﻿"):
            text = text[1:]
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        out = []
        content_seen = False
        doc_started = False
        for line in text.split("\n"):
            if not content_seen and not doc_started and line.startswith("%"):
                out.append("")
                continue
            if line == "---" or line.startswith("--- ") or line.startswith("---\t"):
                if content_seen or doc_started:
                    raise YamlError("multiple YAML documents are not supported")
                doc_started = True
                rest = line[3:].strip()
                if rest and not rest.startswith("#"):
                    out.append(rest)
                    content_seen = True
                else:
                    out.append("")
                continue
            if line == "..." or line.startswith("... "):
                break
            out.append(line)
            if not _is_blank(line):
                content_seen = True
        return out

    def skip(self):
        while self.pos < len(self.lines):
            line = self.lines[self.pos]
            if not _is_blank(line):
                lead = line[: len(line) - len(line.lstrip(" \t"))]
                if "\t" in lead:
                    raise YamlError("tab indentation at line %d" % (self.pos + 1))
                return self.pos
            self.pos += 1
        return None

    def parse_document(self):
        i = self.skip()
        if i is None:
            return None
        node = self.parse_node(_indent(self.lines[i]))
        j = self.skip()
        if j is not None:
            raise YamlError("unexpected content at line %d" % (j + 1))
        return node

    def parse_node(self, min_indent):
        i = self.skip()
        if i is None:
            return None
        line = self.lines[i]
        ind = _indent(line)
        if ind < min_indent:
            return None
        c = line.strip()
        if _is_seq_entry(c):
            return self.parse_seq(ind)
        if split_key(c) is not None:
            return self.parse_map(ind)
        self.pos = i + 1
        return self.parse_value(c, ind - 1, map_ctx=False)

    def parse_seq(self, ind):
        result = []
        while True:
            i = self.skip()
            if i is None:
                break
            line = self.lines[i]
            li = _indent(line)
            c = line.strip()
            if li < ind:
                break
            if li > ind:
                raise YamlError("bad indentation at line %d" % (i + 1))
            if not _is_seq_entry(c):
                break
            rest = c[1:]
            stripped = rest.lstrip(" \t")
            if stripped == "" or stripped.startswith("#"):
                self.pos = i + 1
                result.append(self.parse_value("", ind, map_ctx=False))
                continue
            newind = li + 1 + (len(rest) - len(stripped))
            if _is_seq_entry(stripped) or split_key(stripped) is not None:
                self.lines[i] = " " * newind + stripped
                self.pos = i
                result.append(self.parse_node(newind))
            else:
                self.pos = i + 1
                result.append(self.parse_value(stripped, ind, map_ctx=False))
        return result

    def parse_map(self, ind):
        result = {}
        merges = []
        while True:
            i = self.skip()
            if i is None:
                break
            line = self.lines[i]
            li = _indent(line)
            c = line.strip()
            if li < ind:
                break
            if li > ind:
                raise YamlError("bad indentation at line %d" % (i + 1))
            kv = split_key(c)
            if kv is None:
                raise YamlError("expected a mapping entry at line %d" % (i + 1))
            key, rest = kv
            self.pos = i + 1
            value = self.parse_value(rest, ind, map_ctx=True)
            if key == "<<" and not c.startswith(("'", '"')):
                merges.append(value)
                continue
            if key in result:
                raise YamlError("duplicate key '%s' at line %d" % (key, i + 1))
            result[key] = value
        for m in merges:
            sources = m if isinstance(m, list) else [m]
            for src in sources:
                if not isinstance(src, dict):
                    raise YamlError("merge key value must be a mapping")
                for k, v in src.items():
                    if k not in result:
                        result[k] = copy.deepcopy(v)
        return result

    def parse_value(self, rest, ind, map_ctx):
        text = strip_comment(rest).strip()
        anchor = None
        while text and text[0] in "&!":
            tok, _, remainder = text.partition(" ")
            if tok.startswith("&"):
                anchor = tok[1:]
            text = remainder.strip()
        if text == "":
            val = None
            j = self.skip()
            if j is not None:
                line = self.lines[j]
                lj = _indent(line)
                c = line.strip()
                if lj > ind:
                    val = self.parse_node(lj)
                elif lj == ind and map_ctx and _is_seq_entry(c):
                    val = self.parse_seq(ind)
        elif text[0] in "|>":
            val = self.parse_block_scalar(text, ind)
        else:
            val = self.parse_inline(text)
        if anchor:
            self.anchors[anchor] = val
        return val

    def parse_inline(self, text):
        if text[0] in "[{":
            buf = text
            while not flow_balanced(buf):
                if self.pos >= len(self.lines):
                    raise YamlError("unterminated flow collection")
                buf += " " + strip_comment(self.lines[self.pos]).strip()
                self.pos += 1
            return FlowParser(buf, self.anchors).parse_all()
        if text[0] == "*":
            name = text[1:].strip()
            if name not in self.anchors:
                raise YamlError("unknown alias *%s" % name)
            return copy.deepcopy(self.anchors[name])
        if text[0] in "\"'":
            val, end = parse_quoted(text, 0)
            if text[end:].strip():
                raise YamlError("unexpected content after quoted scalar")
            return val
        if text[0] in "@`":
            raise YamlError("reserved indicator '%s'" % text[0])
        return resolve_scalar(text)

    def parse_block_scalar(self, header, ind):
        style = header[0]
        chomp = "clip"
        explicit = None
        for ch in header[1:]:
            if ch == "-":
                chomp = "strip"
            elif ch == "+":
                chomp = "keep"
            elif ch.isdigit():
                explicit = int(ch)
            elif ch in " \t":
                continue
            else:
                raise YamlError("invalid block scalar header")
        raw = []
        content_ind = None
        if explicit is not None:
            content_ind = max(ind, 0) + explicit
        while self.pos < len(self.lines):
            line = self.lines[self.pos]
            if line.strip() == "":
                raw.append("")
                self.pos += 1
                continue
            li = _indent(line)
            if content_ind is None:
                if li <= ind:
                    break
                content_ind = li
            if li < content_ind:
                break
            raw.append(line[content_ind:])
            self.pos += 1
        # trailing blank lines
        trailing = 0
        while raw and raw[-1] == "":
            raw.pop()
            trailing += 1
        if style == "|":
            body = "\n".join(raw)
        else:
            parts = []
            prev_blank = True
            for ln in raw:
                if ln == "":
                    parts.append("\n")
                    prev_blank = True
                elif ln.startswith(" "):
                    if parts and not parts[-1].endswith("\n"):
                        parts.append("\n")
                    parts.append(ln)
                    prev_blank = True
                else:
                    if parts and not prev_blank:
                        parts.append(" ")
                    parts.append(ln)
                    prev_blank = False
            body = "".join(parts)
        if not raw:
            return "" if chomp != "keep" else "\n" * trailing
        if chomp == "strip":
            return body
        if chomp == "keep":
            return body + "\n" + "\n" * trailing
        return body + "\n"


def _json_pairs_hook(pairs):
    result = {}
    for k, v in pairs:
        if k in result:
            raise ValueError("duplicate key '%s'" % k)
        result[k] = v
    return result


def _reject_constant(name):
    raise ValueError("invalid JSON constant %s" % name)


def load_json_text(text):
    return json.loads(text, object_pairs_hook=_json_pairs_hook, parse_constant=_reject_constant)


def load_yaml_text(text):
    stripped = text.strip()
    if stripped.startswith(("{", "[")):
        try:
            return load_json_text(stripped)
        except json.JSONDecodeError:
            pass
    return BlockParser(text).parse_document()


# --------------------------------------------------------------------------- CLI

REQUIRED_FLAGS = ("--base", "--overrides", "--flags", "--env", "--out")
OPTIONAL_FLAGS = ("--fragments", "--manifest")
FLAG_NAMES = REQUIRED_FLAGS + OPTIONAL_FLAGS


def parse_args(argv):
    values = {}
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg.startswith("--") and "=" in arg:
            name, value = arg.split("=", 1)
            i += 1
        else:
            name = arg
            if name not in FLAG_NAMES:
                kind = "flag" if name.startswith("-") else "argument/subcommand"
                raise AppError("INVALID_INPUT", "unknown %s: %s" % (kind, name))
            if i + 1 >= len(argv):
                raise AppError("INVALID_INPUT", "missing value for %s" % name)
            value = argv[i + 1]
            i += 2
        if name not in FLAG_NAMES:
            raise AppError("INVALID_INPUT", "unknown flag: %s" % name)
        if name == "--out" and name in values:
            raise AppError("INVALID_INPUT", "duplicate --out flag")
        values[name] = value
    for name in FLAG_NAMES:
        if name not in values:
            if name in OPTIONAL_FLAGS:
                continue
            raise AppError("INVALID_INPUT", "missing required flag %s" % name)
        if values[name] == "":
            raise AppError("INVALID_INPUT", "empty value for %s" % name)
    return values


# --------------------------------------------------------------------------- loading


def read_text(path, label, missing_code="MISSING_FILE"):
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError as exc:
        raise AppError(missing_code, "%s could not be read: %s" % (label, exc.strerror or exc))
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise AppError("PARSE_ERROR", "%s is not valid UTF-8" % label)


def parse_yaml_file(path, label):
    text = read_text(path, label)
    try:
        return load_yaml_text(text)
    except (YamlError, ValueError, RecursionError) as exc:
        raise AppError("PARSE_ERROR", "failed to parse %s: %s" % (label, exc))


def parse_flags_file(path):
    if not os.path.isfile(path):
        return None
    text = read_text(path, "flags.json")
    if text.strip() == "":
        return None
    try:
        return load_json_text(text.lstrip("﻿"))
    except (ValueError, RecursionError) as exc:
        raise AppError("PARSE_ERROR", "failed to parse flags.json: %s" % exc)


def parse_env_file(path):
    env = {}
    if not os.path.isfile(path):
        return env
    try:
        with open(path, "rb") as fh:
            text = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return env
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        env[key.strip()] = _parse_env_value(value)
    return env


_ENV_INLINE_COMMENT_RE = re.compile(r"\s#")


def _parse_env_value(raw):
    value = raw.strip()
    # Quoted value: take the content up to the matching closing quote (anything
    # after it, e.g. an inline comment, is dropped) and trim it.
    if value[:1] in ("'", '"'):
        end = value.find(value[0], 1)
        if end != -1:
            rest = value[end + 1:].strip()
            if rest == "" or rest.startswith("#"):
                return value[1:end].strip()
    # Unquoted value: an inline comment starts at whitespace followed by '#'.
    m = _ENV_INLINE_COMMENT_RE.search(raw)
    if m:
        raw = raw[:m.start()]
    return raw.strip()


# --------------------------------------------------------------------------- fragments

_PLACEHOLDER_RE = re.compile(r"^\{\{\s*fragment:(.*?)\s*\}\}$", re.S)
_FRAGMENT_NAME_RE = re.compile(r"^[a-z0-9_]+$")
OBJECT_REQUIRED_POINTERS = ("", "/training", "/resources")
_ACCELERATOR_ENTRY_RE = re.compile(r"^/resources/accelerators/[0-9]+$")


class FragmentResolver:
    def __init__(self, directory, run_id=None):
        self.directory = directory
        self.run_id = run_id
        self.warning_pointers = []
        self.cache = {}
        self.deprecations = {}
        self.warnings = []
        self.warned = set()
        self._load_meta()

    def _load_meta(self):
        if not self.directory:
            return
        path = os.path.join(self.directory, "meta.yaml")
        if not os.path.isfile(path):
            return
        meta = parse_yaml_file(path, "fragments/meta.yaml")
        if meta is None:
            return
        if not isinstance(meta, dict):
            raise AppError("INVALID_STRUCTURE", "fragments/meta.yaml must contain an object")
        for name, entry in meta.items():
            if isinstance(entry, dict) and entry.get("deprecated_reason") is not None:
                reason = entry["deprecated_reason"]
                if not isinstance(reason, str):
                    reason = json.dumps(reason, ensure_ascii=False)
                self.deprecations[str(name)] = reason

    def _load(self, name):
        if name in self.cache:
            return self.cache[name]
        path = os.path.join(self.directory, name + ".yaml") if self.directory else None
        if not path or not os.path.isfile(path):
            raise AppError("UNKNOWN_FRAGMENT", "fragment '%s' not found (expected fragments/%s.yaml)" % (name, name))
        content = parse_yaml_file(path, "fragments/%s.yaml" % name)
        if isinstance(content, dict) and "_meta" in content:
            content = {k: v for k, v in content.items() if k != "_meta"}
        self.cache[name] = content
        return content

    def _note_use(self, name, pointer=""):
        if name in self.deprecations and name not in self.warned:
            self.warned.add(name)
            prefix = "FRAGMENT_DEPRECATED " + (self.run_id + " " if self.run_id else "")
            self.warnings.append("%s%s %s" % (prefix, name, self.deprecations[name]))
            self.warning_pointers.append(pointer)

    def expand(self, value, pointer="", stack=()):
        if isinstance(value, dict):
            return {k: self.expand(v, pointer + "/" + escape_pointer_token(k), stack)
                    for k, v in value.items()}
        if isinstance(value, list):
            return [self.expand(v, pointer + "/" + str(i), stack) for i, v in enumerate(value)]
        if isinstance(value, str):
            m = _PLACEHOLDER_RE.match(value.strip())
            if not m:
                return value
            name = m.group(1)
            if not _FRAGMENT_NAME_RE.match(name):
                raise AppError("INVALID_TEMPLATE",
                               "invalid fragment name '%s' at %s (allowed: lowercase letters, digits, underscores)"
                               % (name, pointer or "/"))
            if name in stack:
                cycle = list(stack[stack.index(name):]) + [name]
                raise AppError("FRAGMENT_CYCLE", "fragment cycle detected: %s" % " -> ".join(cycle))
            content = self._load(name)
            self._note_use(name, pointer)
            result = self.expand(copy.deepcopy(content), pointer, stack + (name,))
            if ((pointer in OBJECT_REQUIRED_POINTERS or _ACCELERATOR_ENTRY_RE.match(pointer))
                    and not isinstance(result, dict)):
                raise AppError("INVALID_TEMPLATE",
                               "fragment '%s' evaluates to %s where an object is required at %s"
                               % (name, json_type(result), pointer or "/"))
            return result
        return value


# --------------------------------------------------------------------------- env interpolation

_ENV_TOKEN_RE = re.compile(r"\$\{\s*([^}]*?)\s*\}")


def interpolate(value, env, pointer=""):
    if isinstance(value, dict):
        return {k: interpolate(v, env, pointer + "/" + escape_pointer_token(k)) for k, v in value.items()}
    if isinstance(value, list):
        return [interpolate(v, env, pointer + "/" + str(i)) for i, v in enumerate(value)]
    if isinstance(value, str):
        if not _ENV_TOKEN_RE.search(value):
            return value

        def repl(m):
            key = m.group(1)
            if key not in env:
                raise AppError("UNKNOWN_ENV_VAR", "%s is not defined" % key, pointer)
            return env[key]
        return _ENV_TOKEN_RE.sub(repl, value).strip()
    return value


# --------------------------------------------------------------------------- merge


def json_type(v):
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


def escape_pointer_token(token):
    return str(token).replace("~", "~0").replace("/", "~1")


class Merger:
    def __init__(self, run_id=None):
        self.run_id = run_id
        self.warning_pointers = []
        self.doc = None
        self.have_doc = False
        self.provenance = {}
        self.warnings = []

    def _mark(self, pointer, value, source):
        self.provenance[pointer] = source
        if isinstance(value, dict):
            for k, v in value.items():
                self._mark(pointer + "/" + escape_pointer_token(k), v, source)

    def _conflict(self, pointer, old, new, source):
        if json_type(old) != json_type(new):
            loser = self.provenance.get(pointer, "base.yaml")
            prefix = "CONFLICT " + (self.run_id + " " if self.run_id else "")
            self.warnings.append("%s%s %s -> %s" % (prefix, pointer, loser, source))
            self.warning_pointers.append(pointer)

    def apply(self, layer, source):
        if layer is None:
            return
        layer = copy.deepcopy(layer)
        if not self.have_doc:
            self.doc = layer
            self.have_doc = True
            self._mark("", layer, source)
            return
        if isinstance(self.doc, dict) and isinstance(layer, dict):
            self._merge_into(self.doc, layer, "", source)
        else:
            self._conflict("", self.doc, layer, source)
            self.doc = layer
            self._mark("", layer, source)

    def _merge_into(self, target, layer, pointer, source):
        for key in sorted(layer.keys()):
            value = layer[key]
            child = pointer + "/" + escape_pointer_token(key)
            if key in target:
                old = target[key]
                if isinstance(old, dict) and isinstance(value, dict):
                    self.provenance[child] = source
                    self._merge_into(old, value, child, source)
                    continue
                self._conflict(child, old, value, source)
            target[key] = value
            self._mark(child, value, source)


# --------------------------------------------------------------------------- validation

REQUIRED_SECTIONS = ("experiment_name", "training", "resources")


def is_positive_int(v):
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def validate(doc):
    if not isinstance(doc, dict):
        raise AppError("INVALID_STRUCTURE", "merged configuration must be an object, got %s" % json_type(doc))
    for key in REQUIRED_SECTIONS:
        if key not in doc:
            raise AppError("MISSING_KEY", "%s is required" % key, "/" + key)
    name = doc["experiment_name"]
    if not isinstance(name, str):
        raise AppError("INVALID_VALUE", "experiment_name must be a non-empty string", "/experiment_name")
    if name.strip() == "":
        raise AppError("MISSING_KEY", "experiment_name is required and must contain at least one non-whitespace character", "/experiment_name")
    if not isinstance(doc["training"], dict):
        raise AppError("INVALID_VALUE", "training must be an object", "/training")
    res = doc["resources"]
    if not isinstance(res, dict):
        raise AppError("INVALID_VALUE", "resources must be an object", "/resources")
    if "accelerators" not in res and "profile" not in res:
        raise AppError("MISSING_KEY", "resources must include accelerators or profile", "/resources")
    if "accelerators" in res:
        accs = res["accelerators"]
        if not isinstance(accs, list):
            raise AppError("INVALID_VALUE", "resources.accelerators must be an array", "/resources/accelerators")
        for idx, acc in enumerate(accs):
            where = "resources.accelerators[%d]" % idx
            if not isinstance(acc, dict):
                raise AppError("INVALID_VALUE", "%s must be an object" % where,
                               "/resources/accelerators/%d" % idx)
            if not isinstance(acc.get("type"), str):
                raise AppError("INVALID_VALUE", "%s.type must be a string" % where,
                               "/resources/accelerators/%d/type" % idx)
            if not is_positive_int(acc.get("count")):
                raise AppError("INVALID_VALUE", "%s.count must be a positive integer" % where,
                               "/resources/accelerators/%d/count" % idx)
    elif not isinstance(res["profile"], str):
        raise AppError("INVALID_VALUE", "resources.profile must be a string", "/resources/profile")
    if "profile" in res and not isinstance(res["profile"], str):
        raise AppError("INVALID_VALUE", "resources.profile must be a string", "/resources/profile")
    if "world_size" in res and not is_positive_int(res["world_size"]):
        raise AppError("INVALID_VALUE", "resources.world_size must be a positive integer", "/resources/world_size")


# --------------------------------------------------------------------------- main


def run(argv):
    args = parse_args(argv)
    if "--manifest" in args:
        return run_manifest(args)
    base_path = args["--base"]
    overrides_dir = args["--overrides"]
    defaults_path = os.path.join(overrides_dir, "defaults.yaml")
    run_path = os.path.join(overrides_dir, "run.yaml")
    out_dir = args["--out"]

    if not os.path.isfile(base_path):
        raise AppError("MISSING_FILE", "base file not found: %s" % base_path)
    if not os.path.isfile(defaults_path):
        raise AppError("MISSING_FILE", "overrides/defaults.yaml not found in %s" % overrides_dir)

    base = parse_yaml_file(base_path, "base.yaml")
    defaults = parse_yaml_file(defaults_path, "overrides/defaults.yaml")
    run_layer = parse_yaml_file(run_path, "overrides/run.yaml") if os.path.isfile(run_path) else None
    flags = parse_flags_file(args["--flags"])
    part2 = "--fragments" in args
    if part2 and not os.path.isfile(args["--env"]):
        raise AppError("MISSING_FILE", "env file not found: %s" % args["--env"])
    env = parse_env_file(args["--env"])

    fragment_warnings = []
    if part2:
        resolver = FragmentResolver(args["--fragments"])
        base, defaults, run_layer, flags = (
            resolver.expand(layer) if layer is not None else None
            for layer in (base, defaults, run_layer, flags))
        fragment_warnings = resolver.warnings

    for layer, label in ((base, "base.yaml"), (defaults, "overrides/defaults.yaml"),
                         (run_layer, "overrides/run.yaml"), (flags, "flags.json")):
        if layer is not None and not isinstance(layer, dict):
            raise AppError("INVALID_STRUCTURE",
                           "%s must contain an object, got %s" % (label, json_type(layer)))

    merger = Merger()
    merger.apply(base, "base.yaml")
    merger.apply(defaults, "defaults.yaml")
    merger.apply(run_layer, "run.yaml")
    merger.apply(flags, "flags.json")
    doc = merger.doc if merger.have_doc else {}

    if not isinstance(doc, dict):
        raise AppError("INVALID_STRUCTURE", "merged configuration must be an object, got %s" % json_type(doc))

    # Defaults injection: fill only missing required top-level sections.
    for key in REQUIRED_SECTIONS:
        if key not in doc and defaults and key in defaults:
            doc[key] = copy.deepcopy(defaults[key])

    if part2:
        doc = interpolate(doc, env)

    validate(doc)

    try:
        spec_text = json.dumps(doc, sort_keys=True, ensure_ascii=False, allow_nan=False,
                               separators=(",", ":")) + "\n"
        spec_bytes = spec_text.encode("utf-8")
    except (ValueError, UnicodeEncodeError) as exc:
        raise AppError("INVALID_VALUE", "configuration contains a non-representable value: %s" % exc)
    all_warnings = fragment_warnings + merger.warnings
    warnings_text = format_warnings(all_warnings)
    warnings_bytes = warnings_text.encode("utf-8")

    try:
        os.makedirs(out_dir, exist_ok=True)
        with open(os.path.join(out_dir, "final_spec.json"), "wb") as fh:
            fh.write(spec_bytes)
        with open(os.path.join(out_dir, "warnings.txt"), "wb") as fh:
            fh.write(warnings_bytes)
    except OSError as exc:
        raise AppError("INVALID_INPUT", "cannot write outputs to %s: %s" % (out_dir, exc))


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    try:
        run(argv)
    except AppError as err:
        sys.stderr.write(json.dumps({"error": {"code": err.code, "message": err.message}}) + "\n")
        return 1
    return 0


# --------------------------------------------------------------------------- Part 3: manifest

_RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
MANIFEST_COLUMNS = ("run_id", "override_path", "flags_path", "notes")


def parse_manifest(path):
    """Return a list of {run_id, override_path, flags_path, notes} dicts (raw strings)."""
    if not os.path.isfile(path):
        raise AppError("INVALID_MANIFEST", "manifest not found: %s" % path, path)
    try:
        with open(path, "rb") as fh:
            text = fh.read().decode("utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise AppError("INVALID_MANIFEST", "manifest could not be read: %s" % exc, path)
    kept = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        kept.append(line)
    try:
        rows = list(csv.reader(io.StringIO("\n".join(kept)), strict=True))
    except csv.Error as exc:
        raise AppError("INVALID_MANIFEST", "malformed manifest CSV: %s" % exc, path)
    rows = [r for r in rows if any(cell.strip() for cell in r)]
    if not rows:
        raise AppError("INVALID_MANIFEST", "manifest is missing a header row", path)
    header = [h.strip() for h in rows[0]]
    for col in ("run_id", "override_path"):
        if col not in header:
            raise AppError("INVALID_MANIFEST", "manifest header is missing required column %s" % col, path)
    if len(set(header)) != len(header):
        raise AppError("INVALID_MANIFEST", "manifest header contains duplicate columns", path)
    index = {name: header.index(name) for name in MANIFEST_COLUMNS if name in header}
    runs = []
    seen = set()
    for lineno, row in enumerate(rows[1:], start=2):
        if len(row) > len(header):
            raise AppError("INVALID_MANIFEST", "manifest row %d has too many fields" % lineno, path)

        def cell(name):
            i = index.get(name)
            if i is None or i >= len(row):
                return ""
            return row[i]

        run_id = cell("run_id").strip()
        if run_id == "":
            raise AppError("INVALID_MANIFEST", "manifest row %d has an empty run_id" % lineno, path)
        if not _RUN_ID_RE.match(run_id):
            raise AppError("INVALID_MANIFEST", "run_id %r contains invalid characters" % run_id, path)
        if run_id in seen:
            raise AppError("INVALID_MANIFEST", "duplicate run_id %s" % run_id, path)
        seen.add(run_id)
        override_path = cell("override_path").strip()
        if override_path == "":
            raise AppError("INVALID_MANIFEST", "run %s has an empty override_path" % run_id, path)
        flags_path = cell("flags_path").strip()
        notes = cell("notes")
        runs.append({
            "run_id": run_id,
            "override_path": override_path,
            "flags_path": flags_path or None,
            "notes": notes if notes != "" else None,
        })
    return runs


def _resolve(manifest_dir, rel):
    return rel if os.path.isabs(rel) else os.path.join(manifest_dir, rel)


def _read_labeled(path, label):
    try:
        return read_text(path, label)
    except AppError as err:
        if err.path is None:
            err.path = label
        raise


def _load_run_flags(path, label):
    text = _read_labeled(path, label)
    if text.strip() == "":
        return None
    try:
        return load_json_text(text.lstrip("\ufeff"))
    except (ValueError, RecursionError) as exc:
        raise AppError("PARSE_ERROR", "%s is invalid" % label, label)


def _parse_yaml_labeled(path, label):
    text = _read_labeled(path, label)
    try:
        return load_yaml_text(text)
    except (YamlError, ValueError, RecursionError):
        raise AppError("PARSE_ERROR", "%s is invalid" % label, label)


def process_run(entry, ctx):
    run_id = entry["run_id"]
    manifest_dir = ctx["manifest_dir"]
    ov_label = entry["override_path"]
    ov_path = _resolve(manifest_dir, ov_label)
    if not os.path.isfile(ov_path):
        raise AppError("MISSING_FILE", "%s not found" % ov_label, ov_label)
    fl_label = entry["flags_path"]
    fl_path = None
    if fl_label is not None:
        fl_path = _resolve(manifest_dir, fl_label)
        if not os.path.isfile(fl_path):
            raise AppError("MISSING_FILE", "%s not found" % fl_label, fl_label)

    run_layer = _parse_yaml_labeled(ov_path, ov_label)
    run_flags = _load_run_flags(fl_path, fl_label) if fl_path else None
    if ctx["global_flags_error"] is not None:
        raise ctx["global_flags_error"]

    layers = [
        (copy.deepcopy(ctx["base"]), "base.yaml"),
        (copy.deepcopy(ctx["defaults"]), "overrides/defaults.yaml"),
        (run_layer, ov_label),
        (run_flags, fl_label),
        (copy.deepcopy(ctx["global_flags"]), ctx["global_flags_label"]),
    ]
    resolver = FragmentResolver(ctx["fragments_dir"], run_id)
    expanded = []
    for layer, label in layers:
        if layer is None:
            expanded.append((None, label))
            continue
        try:
            layer = resolver.expand(layer)
        except AppError as err:
            if err.path is None:
                err.path = label
            raise
        if not isinstance(layer, dict):
            raise AppError("INVALID_STRUCTURE",
                           "%s must contain an object, got %s" % (label, json_type(layer)), label)
        expanded.append((layer, label))

    merger = Merger(run_id)
    for layer, label in expanded:
        merger.apply(layer, label)
    doc = merger.doc if merger.have_doc else {}
    defaults = expanded[1][0]
    for key in REQUIRED_SECTIONS:
        if key not in doc and defaults and key in defaults:
            doc[key] = copy.deepcopy(defaults[key])
    try:
        doc = interpolate(doc, ctx["env"])
    except AppError as err:
        if err.path is None:
            err.path = ctx["env_label"]
        raise
    validate(doc)
    try:
        spec_text = json.dumps(doc, sort_keys=True, ensure_ascii=False, allow_nan=False,
                               separators=(",", ":")) + "\n"
        spec_bytes = spec_text.encode("utf-8")
    except (ValueError, UnicodeEncodeError) as exc:
        raise AppError("INVALID_VALUE", "configuration contains a non-representable value: %s" % exc, "")

    # Deprecation notices carry no JSON Pointer: they sort first (root pointer ""),
    # followed by CONFLICT lines ordered lexicographically by pointer.
    tagged = [("", i, w) for i, w in enumerate(resolver.warnings)]
    base_i = len(tagged)
    tagged += [(p, base_i + i, w) for i, (p, w) in
               enumerate(zip(merger.warning_pointers, merger.warnings))]
    tagged.sort(key=lambda t: (t[0], t[1]))
    warnings = [w for _, _, w in tagged]
    return spec_bytes, warnings, len(merger.warnings)


def format_warnings(lines):
    """Every warning line is newline-terminated; no warnings -> a single newline."""
    if not lines:
        return "\n"
    return "".join(line + "\n" for line in lines)


def _write(path, data):
    with open(path, "wb") as fh:
        fh.write(data)


def run_manifest(args):
    out_dir = args["--out"]
    base_path = args["--base"]
    overrides_dir = args["--overrides"]
    defaults_path = os.path.join(overrides_dir, "defaults.yaml")
    manifest_path = args["--manifest"]

    try:
        entries = parse_manifest(manifest_path)
    except AppError as err:
        try:
            os.makedirs(out_dir, exist_ok=True)
            line = json.dumps({"run_id": None, "code": err.code, "message": err.message,
                               "path": err.path if err.path is not None else manifest_path},
                              ensure_ascii=False, sort_keys=False)
            _write(os.path.join(out_dir, "violations.ndjson"), (line + "\n").encode("utf-8"))
        except OSError:
            pass
        raise

    if not os.path.isfile(base_path):
        raise AppError("MISSING_FILE", "base file not found: %s" % base_path)
    if not os.path.isfile(defaults_path):
        raise AppError("MISSING_FILE", "overrides/defaults.yaml not found in %s" % overrides_dir)
    base = parse_yaml_file(base_path, "base.yaml")
    defaults = parse_yaml_file(defaults_path, "overrides/defaults.yaml")

    global_label = os.path.basename(args["--flags"]) or "flags.json"
    global_flags, global_err = None, None
    try:
        global_flags = parse_flags_file(args["--flags"])
    except AppError as err:
        err.path = global_label
        global_err = err

    env = parse_env_file(args["--env"]) if os.path.isfile(args["--env"]) else {}
    ctx = {
        "manifest_dir": os.path.dirname(os.path.abspath(manifest_path)),
        "base": base,
        "defaults": defaults,
        "global_flags": global_flags,
        "global_flags_error": global_err,
        "global_flags_label": global_label,
        "fragments_dir": args.get("--fragments"),
        "env": env,
        "env_label": os.path.basename(args["--env"]) or "env.list",
    }

    results = []
    for entry in entries:
        try:
            spec_bytes, warnings, conflicts = process_run(entry, ctx)
            results.append((entry, "ok", spec_bytes, warnings, conflicts, None))
        except AppError as err:
            results.append((entry, "error", None, [], 0, err))

    try:
        spec_dir = os.path.join(out_dir, "out")
        os.makedirs(spec_dir, exist_ok=True)
        summary_runs, warning_lines, violation_lines = [], [], []
        for entry, status, spec_bytes, warnings, conflicts, err in results:
            run_id = entry["run_id"]
            target = os.path.join(spec_dir, run_id + ".json")
            if status == "ok":
                _write(target, spec_bytes)
            else:
                if os.path.isfile(target):
                    os.remove(target)
                violation_lines.append(json.dumps({
                    "run_id": run_id, "code": err.code, "message": err.message,
                    "path": err.path if err.path is not None else entry["override_path"],
                }, ensure_ascii=False))
            warning_lines.extend(warnings)
            summary_runs.append({
                "run_id": run_id, "status": status, "warnings": len(warnings),
                "conflicts": conflicts, "notes": entry["notes"],
            })
        succeeded = sum(1 for r in summary_runs if r["status"] == "ok")
        summary = {
            "total_runs": len(summary_runs),
            "succeeded": succeeded,
            "failed": len(summary_runs) - succeeded,
            "runs": summary_runs,
        }
        _write(os.path.join(out_dir, "summary.json"),
               (json.dumps(summary, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
        if succeeded == 0:
            # Every run failed: log the manifest-wide RUN_FAILURE (run_id null) last.
            violation_lines.append(json.dumps({
                "run_id": None, "code": "RUN_FAILURE",
                "message": "all %d runs failed" % len(summary_runs),
                "path": manifest_path,
            }, ensure_ascii=False))
        _write(os.path.join(out_dir, "warnings.txt"),
               format_warnings(warning_lines).encode("utf-8"))
        _write(os.path.join(out_dir, "violations.ndjson"),
               "".join(v + "\n" for v in violation_lines).encode("utf-8"))
    except OSError as exc:
        raise AppError("INVALID_INPUT", "cannot write outputs to %s: %s" % (out_dir, exc))

    if succeeded == 0:
        raise AppError("RUN_FAILURE", "all %d runs failed" % len(summary_runs))


if __name__ == "__main__":
    sys.exit(main())
