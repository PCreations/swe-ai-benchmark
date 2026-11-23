"""Tokenizer for the expression / parameter mini-language."""
from dataclasses import dataclass

from .errors import SyntaxErr

OPERATORS = [
    "++", "--", "+=", "-=", "*=", "/=", "==", "!=", "<=", ">=", "&&", "||",
    "!", "<", ">", "+", "-", "*", "/", "%", "=", "(", ")", "{", "}", "[", "]",
    ",", ";", ":", ".",
]

ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", "\\": "\\", '"': '"', "'": "'"}


@dataclass
class Token:
    kind: str  # NUM, STR, IDENT, REF, ENV, OP, EOF
    value: object
    pos: int

    def is_op(self, *ops):
        return self.kind == "OP" and self.value in ops

    def __repr__(self):
        return f"{self.kind}:{self.value!r}"


def unescape(raw):
    out = []
    i = 0
    while i < len(raw):
        c = raw[i]
        if c == "\\" and i + 1 < len(raw):
            n = raw[i + 1]
            if n in ESCAPES:
                out.append(ESCAPES[n])
            else:
                # Unknown escape: keep it verbatim (useful for regex patterns).
                out.append("\\" + n)
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def tokenize(text):
    toks = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c.isspace():
            i += 1
            continue
        if text.startswith("//", i) or c == "#":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end < 0:
                raise SyntaxErr("unterminated comment")
            i = end + 2
            continue
        start = i
        if c in "\"'":
            q = c
            i += 1
            buf = []
            while i < n and text[i] != q:
                if text[i] == "\\" and i + 1 < n:
                    buf.append(text[i:i + 2])
                    i += 2
                    continue
                buf.append(text[i])
                i += 1
            if i >= n:
                raise SyntaxErr("unterminated string literal")
            i += 1
            toks.append(Token("STR", unescape("".join(buf)), start))
            continue
        if c.isdigit() or (c == "." and i + 1 < n and text[i + 1].isdigit()):
            while i < n and (text[i].isdigit() or text[i] == "."):
                i += 1
            if i < n and text[i] in "eE":
                j = i + 1
                if j < n and text[j] in "+-":
                    j += 1
                if j < n and text[j].isdigit():
                    i = j
                    while i < n and text[i].isdigit():
                        i += 1
            s = text[start:i]
            try:
                val = int(s) if ("." not in s and "e" not in s.lower()) else float(s)
            except ValueError:
                raise SyntaxErr(f"bad number {s!r}")
            toks.append(Token("NUM", val, start))
            continue
        if c.isalpha() or c == "_":
            while i < n and (text[i].isalnum() or text[i] == "_"):
                i += 1
            toks.append(Token("IDENT", text[start:i], start))
            continue
        if c == "$":
            if i + 1 < n and text[i + 1] == "{":
                end = text.find("}", i + 2)
                if end < 0:
                    raise SyntaxErr("unterminated ${...} reference")
                toks.append(Token("REF", text[i + 2:end].strip(), start))
                i = end + 1
                continue
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] == "_"):
                j += 1
            if j == i + 1:
                raise SyntaxErr("bad '$' reference")
            toks.append(Token("ENV", text[i + 1:j], start))
            i = j
            continue
        for op in OPERATORS:
            if text.startswith(op, i):
                toks.append(Token("OP", op, start))
                i += len(op)
                break
        else:
            raise SyntaxErr(f"unexpected character {c!r}")
    toks.append(Token("EOF", None, n))
    return toks
