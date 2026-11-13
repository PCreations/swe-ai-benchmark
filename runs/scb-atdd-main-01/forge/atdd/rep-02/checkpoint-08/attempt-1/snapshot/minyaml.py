"""Minimal YAML-subset parser (stdlib only).

Supports block mappings, block sequences, flow collections ([..], {..}),
quoted and plain scalars, comments, and JSON documents.
"""

import json
import re


class YAMLError(ValueError):
    pass


_INT_RE = re.compile(r"[-+]?[0-9]+")
_FLOAT_RE = re.compile(r"[-+]?([0-9]+\.[0-9]*|\.[0-9]+)([eE][-+]?[0-9]+)?")


def _scalar(text):
    t = text.strip()
    if t == "" or t in ("~", "null", "Null", "NULL"):
        return None
    if t in ("true", "True", "TRUE"):
        return True
    if t in ("false", "False", "FALSE"):
        return False
    if _INT_RE.fullmatch(t):
        return int(t)
    if _FLOAT_RE.fullmatch(t):
        return float(t)
    if t[0] == '"':
        try:
            value = json.loads(t)
        except ValueError as exc:
            raise YAMLError(f"invalid double-quoted scalar: {t}") from exc
        if not isinstance(value, str):
            raise YAMLError(f"invalid double-quoted scalar: {t}")
        return value
    if t[0] == "'":
        if len(t) < 2 or t[-1] != "'":
            raise YAMLError(f"invalid single-quoted scalar: {t}")
        return t[1:-1].replace("''", "'")
    if t[0] in "[{":
        return _Flow(t).parse_all()
    if t[0] in "]},&*!|>%@`":
        raise YAMLError(f"unsupported scalar: {t}")
    return t


def _strip_comment(line):
    out = []
    quote = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "\"'" and (i == 0 or line[i - 1] in " \t[{,:"):
            quote = ch
        elif ch == "#" and (i == 0 or line[i - 1] in " \t"):
            break
        out.append(ch)
    return "".join(out).rstrip()


def _split_key(text):
    """Split 'key: value' at the first ': ' (or trailing ':') outside quotes."""
    quote = None
    for i, ch in enumerate(text):
        if quote:
            if ch == quote:
                quote = None
            continue
        if ch in "\"'" and i == 0:
            quote = ch
            continue
        if ch == ":" and (i + 1 == len(text) or text[i + 1] in " \t"):
            key = text[:i].strip()
            if key[:1] in "\"'":
                key = _scalar(key)
            return key, text[i + 1:].strip()
    return None


class _Flow:
    def __init__(self, text):
        self.s = text
        self.i = 0

    def ws(self):
        while self.i < len(self.s) and self.s[self.i] in " \t\r\n":
            self.i += 1

    def parse_all(self):
        v = self.value()
        self.ws()
        if self.i != len(self.s):
            raise YAMLError(f"trailing content in flow collection: {self.s}")
        return v

    def value(self):
        self.ws()
        if self.i >= len(self.s):
            raise YAMLError("unexpected end of flow collection")
        ch = self.s[self.i]
        if ch == "[":
            self.i += 1
            items = []
            self.ws()
            if self.s[self.i:self.i + 1] == "]":
                self.i += 1
                return items
            while True:
                items.append(self.value())
                self.ws()
                c = self.s[self.i:self.i + 1]
                self.i += 1
                if c == "]":
                    return items
                if c != ",":
                    raise YAMLError("expected ',' or ']'")
        if ch == "{":
            self.i += 1
            obj = {}
            self.ws()
            if self.s[self.i:self.i + 1] == "}":
                self.i += 1
                return obj
            while True:
                key = self.atom(stop=",}:")
                self.ws()
                if self.s[self.i:self.i + 1] == ":":
                    self.i += 1
                    val = self.value()
                else:
                    val = None
                obj[key] = val
                self.ws()
                c = self.s[self.i:self.i + 1]
                self.i += 1
                if c == "}":
                    return obj
                if c != ",":
                    raise YAMLError("expected ',' or '}'")
        return self.atom(stop=",]}")

    def atom(self, stop):
        self.ws()
        start = self.i
        if self.i < len(self.s) and self.s[self.i] in "\"'":
            q = self.s[self.i]
            self.i += 1
            while self.i < len(self.s):
                if self.s[self.i] == "\\" and q == '"':
                    self.i += 2
                    continue
                if self.s[self.i] == q:
                    if q == "'" and self.s[self.i + 1:self.i + 2] == "'":
                        self.i += 2
                        continue
                    self.i += 1
                    return _scalar(self.s[start:self.i])
                self.i += 1
            raise YAMLError("unterminated quoted scalar")
        while self.i < len(self.s):
            ch = self.s[self.i]
            if ch in stop and (ch != ":" or self.s[self.i + 1:self.i + 2] in ("", " ", ",", "}", "\t")):
                break
            if ch in "[{":
                raise YAMLError("unexpected flow indicator")
            self.i += 1
        return _scalar(self.s[start:self.i])


def loads(text):
    stripped = text.strip()
    if stripped[:1] in "[{":
        try:
            return json.loads(stripped)
        except ValueError:
            pass
    lines = []
    for raw in text.splitlines():
        if raw.strip() in ("---", "..."):
            continue
        line = _strip_comment(raw.replace("\t", "    ") if raw.lstrip(" ").startswith("\t") else raw)
        if line.strip() == "":
            continue
        indent = len(line) - len(line.lstrip(" "))
        lines.append((indent, line.strip()))
    if not lines:
        return None
    value, pos = _block(lines, 0, lines[0][0])
    if pos != len(lines):
        raise YAMLError(f"unexpected content: {lines[pos][1]}")
    return value


def _block(lines, pos, indent):
    first = lines[pos][1]
    if first == "-" or first.startswith("- "):
        return _seq(lines, pos, indent)
    if _split_key(first) is not None:
        return _map(lines, pos, indent)
    if len(lines) > pos + 1 and lines[pos + 1][0] >= indent:
        # multi-line plain/flow scalar: join
        parts = [first]
        pos += 1
        while pos < len(lines) and lines[pos][0] >= indent:
            parts.append(lines[pos][1])
            pos += 1
        return _scalar(" ".join(parts)), pos
    return _scalar(first), pos + 1


def _child(lines, pos, indent, inline):
    """Value after 'key:' or '- ' given inline text and possible nested block."""
    if inline != "":
        return _scalar(inline), pos
    if pos < len(lines) and lines[pos][0] > indent:
        return _block(lines, pos, lines[pos][0])
    if pos < len(lines) and lines[pos][0] == indent and (
        lines[pos][1] == "-" or lines[pos][1].startswith("- ")
    ):
        return _seq(lines, pos, indent, nested_in_map=True)
    return None, pos


def _map(lines, pos, indent):
    result = {}
    while pos < len(lines):
        ind, text = lines[pos]
        if ind < indent:
            break
        if ind > indent:
            raise YAMLError(f"bad indentation: {text}")
        kv = _split_key(text)
        if kv is None:
            raise YAMLError(f"expected 'key: value': {text}")
        key, inline = kv
        value, pos = _child(lines, pos + 1, indent, inline)
        result[key] = value
    return result, pos


def _seq(lines, pos, indent, nested_in_map=False):
    result = []
    while pos < len(lines):
        ind, text = lines[pos]
        if ind < indent:
            break
        if ind > indent:
            raise YAMLError(f"bad indentation: {text}")
        if not (text == "-" or text.startswith("- ")):
            if nested_in_map:
                break
            raise YAMLError(f"expected sequence item: {text}")
        inline = text[1:].strip()
        if inline and (inline.startswith("- ") or _split_key(inline) is not None) and inline[0] not in "[{\"'":
            sub = [(indent + 2, inline)]
            j = pos + 1
            while j < len(lines) and lines[j][0] > indent:
                sub.append(lines[j])
                j += 1
            value, _ = _block(sub, 0, indent + 2)
            pos = j
        else:
            value, pos = _child(lines, pos + 1, indent, inline)
        result.append(value)
    return result, pos
