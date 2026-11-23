"""Translate Go (RE2) regular-expression syntax to Python's ``re`` dialect."""
import functools
import re

_POSIX = {
    "alnum": "0-9A-Za-z",
    "alpha": "A-Za-z",
    "ascii": "\\x00-\\x7F",
    "blank": "\\t ",
    "cntrl": "\\x00-\\x1F\\x7F",
    "digit": "0-9",
    "graph": "!-~",
    "lower": "a-z",
    "print": " -~",
    "punct": "!-/:-@\\[-`{-~",
    "space": "\\t\\n\\v\\f\\r ",
    "upper": "A-Z",
    "word": "0-9A-Za-z_",
    "xdigit": "0-9A-Fa-f",
}

# Unicode classes Python's re lacks; approximate the common ones.
_UNI = {
    "L": "[^\\W\\d_]", "Lu": "[A-Z]", "Ll": "[a-z]", "N": "\\d", "Nd": "\\d",
    "Greek": "[\\u0370-\\u03FF\\u1F00-\\u1FFF]", "Latin": "[A-Za-z\\u00C0-\\u024F]",
}
_UNI_IN_CLASS = {
    "L": "A-Za-z\\u00C0-\\u024F", "N": "\\d", "Nd": "\\d", "Lu": "A-Z", "Ll": "a-z",
}


def translate(p):
    out = []
    i, n = 0, len(p)
    in_class = False
    class_start = False
    while i < n:
        c = p[i]
        if c == "\\" and i + 1 < n:
            nx = p[i + 1]
            if nx == "Q":
                end = p.find("\\E", i + 2)
                lit = p[i + 2:] if end < 0 else p[i + 2:end]
                out.append(re.escape(lit) if not in_class else "".join("\\" + ch for ch in lit))
                i = n if end < 0 else end + 2
                continue
            if nx == "z" and not in_class:
                out.append("\\Z")
                i += 2
                continue
            if nx in "pP":
                neg = nx == "P"
                if i + 2 < n and p[i + 2] == "{":
                    end = p.find("}", i + 3)
                    name = p[i + 3:end] if end > 0 else ""
                    adv = (end + 1 - i) if end > 0 else 2
                else:
                    name = p[i + 2] if i + 2 < n else ""
                    adv = 3
                if name.startswith("^"):
                    neg, name = not neg, name[1:]
                if in_class and name in _UNI_IN_CLASS and not neg:
                    out.append(_UNI_IN_CLASS[name])
                    i += adv
                    continue
                if not in_class and name in _UNI:
                    cls = _UNI[name]
                    if neg:
                        cls = "(?:(?!%s)[\\s\\S])" % cls
                    out.append(cls)
                    i += adv
                    continue
            out.append(p[i:i + 2])
            i += 2
            continue
        if in_class:
            if c == "[" and p.startswith("[:", i):
                end = p.find(":]", i + 2)
                if end > 0:
                    name = p[i + 2:end]
                    neg = name.startswith("^")
                    key = name[1:] if neg else name
                    if key in _POSIX and not neg:
                        out.append(_POSIX[key])
                        i = end + 2
                        class_start = False
                        continue
            if c == "[":
                out.append("\\[")
                i += 1
                class_start = False
                continue
            if c == "]" and not class_start:
                in_class = False
                out.append(c)
                i += 1
                continue
            class_start = False
            out.append(c)
            i += 1
            continue
        if c == "[":
            in_class = True
            out.append(c)
            i += 1
            if i < n and p[i] == "^":
                out.append("^")
                i += 1
            # A leading "]" is a literal member of the class.
            if i < n and p[i] == "]":
                out.append("\\]")
                i += 1
            class_start = False
            continue
        if c == "(" and p.startswith("(?<", i) and not p.startswith("(?<=", i) and not p.startswith("(?<!", i):
            out.append("(?P<")
            i += 3
            continue
        out.append(c)
        i += 1
    return "".join(out)


@functools.lru_cache(maxsize=512)
def compile(pattern):  # noqa: A001 - mirrors re.compile
    try:
        return re.compile(translate(pattern))
    except re.error:
        return re.compile(pattern)
