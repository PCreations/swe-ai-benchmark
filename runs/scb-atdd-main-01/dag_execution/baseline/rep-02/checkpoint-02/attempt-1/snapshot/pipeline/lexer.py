"""Tokenizer for params / success / requires expression blocks."""
import re

from .errors import SyntaxErr

ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'", "0": "\0"}

OPS = ["++", "--", "+=", "-=", "*=", "/=", "==", "!=", "<=", ">=", "&&", "||",
       "+", "-", "*", "/", "%", "<", ">", "=", "!", "(", ")", "{", "}", "[", "]",
       ",", ";", ":", "."]

NUM_RE = re.compile(r"(\d+\.\d*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?|\d+[eE][+-]?\d+|\d+)")
IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


class Token:
    __slots__ = ("kind", "value", "line")

    def __init__(self, kind, value, line):
        self.kind = kind  # NUM, STR, IDENT, REF, ENV, OP, EOF
        self.value = value
        self.line = line

    def __repr__(self):
        return "Token(%s,%r)" % (self.kind, self.value)


def unescape(s):
    out = []
    i = 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s):
            n = s[i + 1]
            if n in ESCAPES:
                out.append(ESCAPES[n])
            else:
                out.append("\\" + n)
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def tokenize(text, line=1):
    toks = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c == "\n":
            line += 1
            i += 1
            continue
        if c.isspace():
            i += 1
            continue
        if text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            if j < 0:
                raise SyntaxErr("unterminated comment at line %d" % line)
            line += text.count("\n", i, j)
            i = j + 2
            continue
        if c in "\"'":
            j = i + 1
            buf = []
            while j < n and text[j] != c:
                if text[j] == "\\" and j + 1 < n:
                    buf.append(text[j:j + 2])
                    j += 2
                    continue
                buf.append(text[j])
                j += 1
            if j >= n:
                raise SyntaxErr("unterminated string at line %d" % line)
            raw = "".join(buf)
            toks.append(Token("STR", unescape(raw), line))
            line += raw.count("\n")
            i = j + 1
            continue
        if c == "$":
            if i + 1 < n and text[i + 1] == "{":
                j = text.find("}", i + 2)
                if j < 0:
                    raise SyntaxErr("unterminated ${ at line %d" % line)
                inner = text[i + 2:j].strip()
                if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$", inner):
                    raise SyntaxErr("bad reference ${%s} at line %d" % (inner, line))
                toks.append(Token("REF", inner, line))
                i = j + 1
                continue
            m = IDENT_RE.match(text, i + 1)
            if not m:
                raise SyntaxErr("bad $ at line %d" % line)
            toks.append(Token("ENV", m.group(0), line))
            i = m.end()
            continue
        if c.isdigit() or (c == "." and i + 1 < n and text[i + 1].isdigit()):
            m = NUM_RE.match(text, i)
            s = m.group(0)
            if re.fullmatch(r"\d+", s):
                toks.append(Token("NUM", int(s), line))
            else:
                toks.append(Token("NUM", float(s), line))
            i = m.end()
            if i < n and (text[i].isalpha() or text[i] == "_"):
                raise SyntaxErr("bad number at line %d" % line)
            continue
        m = IDENT_RE.match(text, i)
        if m:
            toks.append(Token("IDENT", m.group(0), line))
            i = m.end()
            continue
        for op in OPS:
            if text.startswith(op, i):
                toks.append(Token("OP", op, line))
                i += len(op)
                break
        else:
            raise SyntaxErr("unexpected character %r at line %d" % (c, line))
    toks.append(Token("EOF", None, line))
    return toks
