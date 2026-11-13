"""Minimal YAML subset loader used only when PyYAML is unavailable.

Supports block mappings/sequences, flow collections, quoted and plain scalars,
literal (|) and folded (>) block scalars, and comments.
"""

import re


class YAMLError(Exception):
    pass


def _strip_comment(line):
    out = []
    quote = None
    i = 0
    while i < len(line):
        c = line[i]
        if quote:
            if quote == "'" and c == "'" and i + 1 < len(line) and line[i + 1] == "'":
                out.append("''")
                i += 2
                continue
            if quote == '"' and c == "\\":
                out.append(line[i:i + 2])
                i += 2
                continue
            if c == quote:
                quote = None
        else:
            if c in "'\"" and (i == 0 or line[i - 1] in " \t:-[{,"):
                quote = c
            elif c == "#" and (i == 0 or line[i - 1] in " \t"):
                break
        out.append(c)
        i += 1
    return "".join(out).rstrip()


_INT_RE = re.compile(r"^[-+]?(0|[1-9][0-9_]*)$")
_FLOAT_RE = re.compile(r"^[-+]?(\.[0-9]+|[0-9][0-9_]*(\.[0-9_]*)?)([eE][-+]?[0-9]+)?$")


def _scalar(s):
    s = s.strip()
    if s in ("", "~", "null", "Null", "NULL"):
        return None
    if s in ("true", "True", "TRUE"):
        return True
    if s in ("false", "False", "FALSE"):
        return False
    if _INT_RE.match(s):
        return int(s.replace("_", ""))
    if re.match(r"^0x[0-9a-fA-F]+$", s):
        return int(s, 16)
    if _FLOAT_RE.match(s) and any(ch.isdigit() for ch in s):
        return float(s.replace("_", ""))
    return s


def _unquote_double(body):
    out = []
    i = 0
    esc = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", '"': '"', "\\": "\\", "/": "/",
           "b": "\b", "f": "\f", " ": " ", "e": "\x1b", "a": "\a", "v": "\v"}
    while i < len(body):
        c = body[i]
        if c == "\\" and i + 1 < len(body):
            n = body[i + 1]
            if n in esc:
                out.append(esc[n])
                i += 2
                continue
            if n in "xuU":
                ln = {"x": 2, "u": 4, "U": 8}[n]
                out.append(chr(int(body[i + 2:i + 2 + ln], 16)))
                i += 2 + ln
                continue
        out.append(c)
        i += 1
    return "".join(out)


class _Flow:
    def __init__(self, s):
        self.s = s
        self.i = 0

    def ws(self):
        while self.i < len(self.s) and self.s[self.i] in " \t":
            self.i += 1

    def value(self, in_flow):
        self.ws()
        if self.i >= len(self.s):
            return None
        c = self.s[self.i]
        if c == "{":
            return self.mapping()
        if c == "[":
            return self.seq()
        if c == '"':
            return self.dq()
        if c == "'":
            return self.sq()
        return self.plain(in_flow)

    def dq(self):
        j = self.i + 1
        while j < len(self.s):
            if self.s[j] == "\\":
                j += 2
                continue
            if self.s[j] == '"':
                break
            j += 1
        else:
            raise YAMLError("unterminated double-quoted string")
        v = _unquote_double(self.s[self.i + 1:j])
        self.i = j + 1
        return v

    def sq(self):
        j = self.i + 1
        out = []
        while j < len(self.s):
            if self.s[j] == "'":
                if j + 1 < len(self.s) and self.s[j + 1] == "'":
                    out.append("'")
                    j += 2
                    continue
                break
            out.append(self.s[j])
            j += 1
        else:
            raise YAMLError("unterminated single-quoted string")
        self.i = j + 1
        return "".join(out)

    def plain(self, in_flow):
        j = self.i
        stops = ",]}" if in_flow else ""
        while j < len(self.s):
            c = self.s[j]
            if c in stops:
                break
            if in_flow and c == ":" and (j + 1 >= len(self.s) or self.s[j + 1] in " ,]}"):
                break
            j += 1
        raw = self.s[self.i:j]
        self.i = j
        return _scalar(raw)

    def seq(self):
        self.i += 1
        out = []
        while True:
            self.ws()
            if self.i >= len(self.s):
                raise YAMLError("unterminated flow sequence")
            if self.s[self.i] == "]":
                self.i += 1
                return out
            out.append(self.value(True))
            self.ws()
            if self.i < len(self.s) and self.s[self.i] == ",":
                self.i += 1

    def mapping(self):
        self.i += 1
        out = {}
        while True:
            self.ws()
            if self.i >= len(self.s):
                raise YAMLError("unterminated flow mapping")
            if self.s[self.i] == "}":
                self.i += 1
                return out
            k = self.value(True)
            self.ws()
            v = None
            if self.i < len(self.s) and self.s[self.i] == ":":
                self.i += 1
                v = self.value(True)
            out[k] = v
            self.ws()
            if self.i < len(self.s) and self.s[self.i] == ",":
                self.i += 1


def _inline(s):
    s = s.strip()
    f = _Flow(s)
    v = f.value(False)
    f.ws()
    if s and s[0] in "{[\"'" and f.i < len(s):
        raise YAMLError(f"unexpected content after value: {s[f.i:]!r}")
    return v


def _find_colon(content):
    """Return index of mapping colon in content, or -1."""
    quote = None
    depth = 0
    i = 0
    if content[:1] in "[{":
        return -1
    while i < len(content):
        c = content[i]
        if quote:
            if c == quote:
                quote = None
        elif c in "'\"" and i == 0:
            quote = c
        elif c == ":" and (i + 1 == len(content) or content[i + 1] in " \t"):
            if depth == 0:
                return i
        i += 1
    return -1


class _Loader:
    def __init__(self, text):
        self.raw = text.replace("\t", "    ").split("\n")
        self.lines = []  # (indent, content, raw_index)
        for idx, ln in enumerate(self.raw):
            c = _strip_comment(ln)
            if not c.strip() or c.strip() in ("---", "..."):
                continue
            ind = len(c) - len(c.lstrip(" "))
            self.lines.append([ind, c.strip(), idx])
        self.i = 0

    def load(self):
        if not self.lines:
            return None
        v = self.node(self.lines[0][0])
        if self.i < len(self.lines):
            raise YAMLError(f"unexpected content at line {self.lines[self.i][2] + 1}")
        return v

    def node(self, ind):
        ln = self.lines[self.i]
        content = ln[1]
        if content == "-" or content.startswith("- "):
            return self.seq(ln[0])
        if _find_colon(content) >= 0:
            return self.mapping(ln[0])
        self.i += 1
        # multi-line plain scalar
        parts = [content]
        while self.i < len(self.lines) and self.lines[self.i][0] > ind - 1 and self.lines[self.i][0] >= ln[0] \
                and _find_colon(self.lines[self.i][1]) < 0 and not self.lines[self.i][1].startswith("- "):
            parts.append(self.lines[self.i][1])
            self.i += 1
        return _inline(" ".join(parts))

    def seq(self, ind):
        out = []
        while self.i < len(self.lines):
            ln = self.lines[self.i]
            if ln[0] != ind or not (ln[1] == "-" or ln[1].startswith("- ")):
                break
            rest = ln[1][1:]
            stripped = rest.lstrip(" ")
            if not stripped:
                self.i += 1
                if self.i < len(self.lines) and self.lines[self.i][0] > ind:
                    out.append(self.node(self.lines[self.i][0]))
                else:
                    out.append(None)
                continue
            # rewrite current line as nested content
            ln[0] = ind + 1 + (len(rest) - len(stripped))
            ln[1] = stripped
            out.append(self.node(ln[0]))
        return out

    def mapping(self, ind):
        out = {}
        while self.i < len(self.lines):
            ln = self.lines[self.i]
            if ln[0] != ind:
                if ln[0] > ind:
                    raise YAMLError(f"bad indentation at line {ln[2] + 1}")
                break
            content = ln[1]
            if content.startswith("- "):
                break
            ci = _find_colon(content)
            if ci < 0:
                raise YAMLError(f"expected mapping key at line {ln[2] + 1}")
            key = _inline(content[:ci]) if content[:1] in "'\"" else content[:ci].strip()
            val = content[ci + 1:].strip()
            self.i += 1
            if val in ("|", "|-", "|+", ">", ">-", ">+"):
                out[key] = self.block_scalar(ind, val, ln[2])
            elif val == "":
                if self.i < len(self.lines) and (self.lines[self.i][0] > ind or (
                        self.lines[self.i][0] == ind and (self.lines[self.i][1].startswith("- ") or self.lines[self.i][1] == "-"))):
                    out[key] = self.node(self.lines[self.i][0])
                else:
                    out[key] = None
            else:
                if val[0] in "\"'" and not _closed(val):
                    # multi-line quoted scalar
                    parts = [val]
                    while self.i < len(self.lines) and not _closed(" ".join(parts)):
                        parts.append(self.lines[self.i][1])
                        self.i += 1
                    val = " ".join(parts)
                out[key] = _inline(val)
        return out

    def block_scalar(self, ind, indicator, raw_idx):
        # consume raw lines after raw_idx with indentation > ind
        lines = []
        j = raw_idx + 1
        block_ind = None
        while j < len(self.raw):
            r = self.raw[j].replace("\t", "    ")
            if r.strip() == "":
                lines.append("")
                j += 1
                continue
            ri = len(r) - len(r.lstrip(" "))
            if ri <= ind:
                break
            if block_ind is None:
                block_ind = ri
            if ri < block_ind:
                break
            lines.append(r[block_ind:])
            j += 1
        # skip parsed lines
        while self.i < len(self.lines) and self.lines[self.i][2] < j:
            self.i += 1
        while lines and lines[-1] == "":
            lines.pop()
        if indicator.startswith(">"):
            text = ""
            for k, l in enumerate(lines):
                if k == 0:
                    text = l
                elif l == "":
                    text += "\n"
                else:
                    text += ("" if text.endswith("\n") else " ") + l
        else:
            text = "\n".join(lines)
        if not indicator.endswith("-"):
            text += "\n"
        return text


def _closed(val):
    try:
        f = _Flow(val)
        f.value(False)
        return True
    except YAMLError:
        return False


def safe_load(text):
    return _Loader(text).load()
