"""Minimal YAML subset parser used when PyYAML is unavailable.

Supports block mappings, block sequences (including sequences of mappings),
plain/quoted scalars, simple flow collections and comments. Scalar typing
follows YAML 1.1 as implemented by PyYAML's safe loader for common cases.
"""
import json
import re


class YAMLError(Exception):
    pass


_INT = re.compile(r"^[-+]?(0|[1-9][0-9_]*)$")
_FLOAT = re.compile(r"^[-+]?(\.[0-9]+|[0-9][0-9_]*(\.[0-9_]*)?)([eE][-+]?[0-9]+)?$")
_BOOL = {"yes": True, "true": True, "on": True, "no": False, "false": False, "off": False}
_KEY = re.compile(r"""^("(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^\s#'"\[\]{},:-][^#]*?|-[^\s#][^#]*?)\s*:(\s+|$)(.*)$""")


def _strip_comment(line):
    out = []
    quote = None
    i = 0
    while i < len(line):
        c = line[i]
        if quote:
            if c == quote:
                if quote == "'" and line[i + 1:i + 2] == "'":
                    out.append("''")
                    i += 2
                    continue
                quote = None
            elif c == "\\" and quote == '"':
                out.append(line[i:i + 2])
                i += 2
                continue
        elif c in "\"'" and (i == 0 or line[i - 1] in " \t:-[{,"):
            quote = c
        elif c == "#" and (i == 0 or line[i - 1] in " \t"):
            break
        out.append(c)
        i += 1
    if quote:
        raise YAMLError("unterminated quoted scalar")
    return "".join(out).rstrip()


def _plain(text):
    t = text.strip()
    if t in ("", "~", "null", "Null", "NULL"):
        return None
    if t.lower() in _BOOL:
        return _BOOL[t.lower()]
    if _INT.match(t):
        return int(t.replace("_", ""))
    if _FLOAT.match(t) and any(ch.isdigit() for ch in t):
        try:
            return float(t.replace("_", ""))
        except ValueError:
            pass
    if t[0] in "@`|>%&*!":
        raise YAMLError("unsupported scalar %r" % t)
    return t


def _quoted(t):
    if t[0] == '"':
        try:
            return json.loads(t)
        except ValueError:
            raise YAMLError("invalid double-quoted scalar %r" % t)
    if len(t) < 2 or t[-1] != "'":
        raise YAMLError("invalid single-quoted scalar %r" % t)
    return t[1:-1].replace("''", "'")


class _Flow:
    def __init__(self, text):
        self.s = text
        self.i = 0

    def ws(self):
        while self.i < len(self.s) and self.s[self.i] in " \t":
            self.i += 1

    def value(self, stop=",]}"):
        self.ws()
        if self.i >= len(self.s):
            raise YAMLError("unexpected end of flow collection")
        c = self.s[self.i]
        if c == "[":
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
                if c == ",":
                    self.i += 1
                elif c == "]":
                    self.i += 1
                    return items
                else:
                    raise YAMLError("expected ',' or ']' in flow sequence")
        if c == "{":
            self.i += 1
            d = {}
            self.ws()
            if self.s[self.i:self.i + 1] == "}":
                self.i += 1
                return d
            while True:
                k = self.value(stop=",]}:")
                self.ws()
                if self.s[self.i:self.i + 1] != ":":
                    raise YAMLError("expected ':' in flow mapping")
                self.i += 1
                d[k] = self.value()
                self.ws()
                c = self.s[self.i:self.i + 1]
                if c == ",":
                    self.i += 1
                elif c == "}":
                    self.i += 1
                    return d
                else:
                    raise YAMLError("expected ',' or '}' in flow mapping")
        return self.scalar(stop)

    def scalar(self, stop=",]}"):
        c = self.s[self.i]
        if c in "\"'":
            j = self.i + 1
            while j < len(self.s):
                if self.s[j] == "\\" and c == '"':
                    j += 2
                    continue
                if self.s[j] == c:
                    if c == "'" and self.s[j + 1:j + 2] == "'":
                        j += 2
                        continue
                    break
                j += 1
            if j >= len(self.s):
                raise YAMLError("unterminated quoted scalar")
            tok = self.s[self.i:j + 1]
            self.i = j + 1
            return _quoted(tok)
        j = self.i
        while j < len(self.s) and self.s[j] not in stop + "[{":
            if self.s[j] == ":" and (j + 1 >= len(self.s) or self.s[j + 1] in " ,]}"):
                break
            j += 1
        tok = self.s[self.i:j]
        self.i = j
        return _plain(tok)



def _flow(text):
    f = _Flow(text)
    v = f.value()
    f.ws()
    if f.i != len(f.s):
        raise YAMLError("unexpected content after flow collection")
    return v


def _scalar(text):
    t = text.strip()
    if not t:
        return None
    if t[0] in "[{":
        return _flow(t)
    if t[0] in "\"'":
        return _quoted(t)
    if t[0] in "]}":
        raise YAMLError("unexpected %r" % t[0])
    return _plain(t)


def _tokenize(text):
    lines = []
    for n, raw in enumerate(text.splitlines(), 1):
        if "\t" in raw[:len(raw) - len(raw.lstrip())]:
            raise YAMLError("tab indentation on line %d" % n)
        stripped = _strip_comment(raw)
        if not stripped.strip():
            continue
        if stripped.strip() in ("---", "..."):
            continue
        if stripped.startswith("%"):
            continue
        indent = len(stripped) - len(stripped.lstrip(" "))
        lines.append([indent, stripped.strip(), n])
    return lines


class _Parser:
    def __init__(self, lines):
        self.lines = lines
        self.i = 0

    def peek(self):
        return self.lines[self.i] if self.i < len(self.lines) else None

    def block(self, indent):
        line = self.peek()
        if line is None or line[0] < indent:
            return None
        ind, content, _ = line
        if content == "-" or content.startswith("- "):
            return self.seq(ind)
        if _KEY.match(content):
            return self.mapping(ind)
        self.i += 1
        nxt = self.peek()
        if nxt is not None and nxt[0] >= ind:
            raise YAMLError("unexpected content on line %d" % nxt[2])
        return _scalar(content)

    def seq(self, ind):
        items = []
        while True:
            line = self.peek()
            if line is None or line[0] < ind:
                break
            if line[0] > ind:
                raise YAMLError("bad indentation on line %d" % line[2])
            content = line[1]
            if not (content == "-" or content.startswith("- ")):
                if line[0] == ind:
                    break
                raise YAMLError("expected '-' on line %d" % line[2])
            rest = content[1:].lstrip(" ")
            if not rest:
                self.i += 1
                items.append(self.block(ind + 1))
                continue
            offset = len(content) - len(rest)
            # rewrite the line as nested content at a deeper indentation
            line[0] = ind + offset
            line[1] = rest
            items.append(self.block(ind + offset))
        return items

    def mapping(self, ind):
        d = {}
        while True:
            line = self.peek()
            if line is None or line[0] < ind:
                break
            if line[0] > ind:
                raise YAMLError("bad indentation on line %d" % line[2])
            m = _KEY.match(line[1])
            if not m:
                if line[1] == "-" or line[1].startswith("- "):
                    break
                raise YAMLError("could not find expected ':' on line %d" % line[2])
            key = _scalar(m.group(1))
            rest = m.group(3)
            self.i += 1
            if rest.strip():
                d[key] = _scalar(rest)
                continue
            nxt = self.peek()
            if nxt is not None and nxt[0] > ind:
                d[key] = self.block(nxt[0])
            elif nxt is not None and nxt[0] == ind and (nxt[1] == "-" or nxt[1].startswith("- ")):
                d[key] = self.seq(ind)
            else:
                d[key] = None
        return d


def loads(text):
    lines = _tokenize(text)
    if not lines:
        return None
    p = _Parser(lines)
    value = p.block(lines[0][0])
    if p.peek() is not None:
        raise YAMLError("unexpected content on line %d" % p.peek()[2])
    return value
