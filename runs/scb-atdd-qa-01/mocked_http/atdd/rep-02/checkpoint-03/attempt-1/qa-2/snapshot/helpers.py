"""Extra template helpers (jsonPath, gJsonPath, xmlPath, uuidv5, ...).

Importing this module registers the helpers in gotemplate.BUILTINS.
"""
import hashlib
import hmac
import json
import re
import uuid

import gotemplate
import xpath
from gotemplate import TemplateError, _strval, _toint


# --------------------------------------------------------------------- jsonPath / xmlPath


def json_path(expr, data):
    data = _strval(data)
    if data.strip() == "":
        return ""
    try:
        value = json.loads(data)
    except ValueError as e:
        raise TemplateError("jsonPath: invalid JSON: %s" % e)
    try:
        return xpath.query_first_text(_strval(expr), xpath.json_tree(value))
    except xpath.XPathError as e:
        raise TemplateError("jsonPath: %s" % e)


def xml_path(expr, data):
    data = _strval(data)
    if data.strip() == "":
        return ""
    try:
        tree = xpath.xml_tree(data)
    except Exception as e:
        raise TemplateError("xmlPath: invalid XML: %s" % e)
    try:
        return xpath.query_first_text(_strval(expr), tree)
    except xpath.XPathError as e:
        raise TemplateError("xmlPath: %s" % e)


# --------------------------------------------------------------------- gJsonPath


class _Raw(str):
    """A JSON number kept in its original textual form."""


_MISSING = object()


def _split_path(path):
    parts = []
    cur = []
    i = 0
    while i < len(path):
        c = path[i]
        if c == "\\" and i + 1 < len(path):
            cur.append(path[i + 1])
            i += 2
            continue
        if c == ".":
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(c)
        i += 1
    parts.append("".join(cur))
    return parts


def _wild_match(pattern, key):
    if "*" not in pattern and "?" not in pattern:
        return pattern == key
    rx = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern)
    return re.fullmatch(rx, key, re.S) is not None


def _gget(value, parts):
    if not parts:
        return value
    part, rest = parts[0], parts[1:]
    if isinstance(value, list):
        if part == "#":
            if not rest:
                return len(value)
            out = []
            for item in value:
                r = _gget(item, rest)
                if r is not _MISSING:
                    out.append(r)
            return out
        if part.isdigit():
            idx = int(part)
            if idx < len(value):
                return _gget(value[idx], rest)
        return _MISSING
    if isinstance(value, dict):
        if part in value:
            return _gget(value[part], rest)
        for k, v in value.items():
            if _wild_match(part, k):
                return _gget(v, rest)
        return _MISSING
    return _MISSING


def _gjson_text(v):
    if v is None:
        return ""
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, (_Raw, int)) and not isinstance(v, bool):
        return str(v)
    if isinstance(v, str):
        return v
    return _gjson_raw(v)


def _gjson_raw(v):
    if isinstance(v, _Raw):
        return str(v)
    if isinstance(v, bool) or v is None:
        return json.dumps(v)
    if isinstance(v, int):
        return str(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, list):
        return "[" + ",".join(_gjson_raw(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ",".join(json.dumps(k, ensure_ascii=False) + ":" + _gjson_raw(x)
                              for k, x in v.items()) + "}"
    return json.dumps(v)


def gjson_path(expr, data):
    data = _strval(data)
    if data.strip() == "":
        return ""
    try:
        value = json.loads(data, parse_float=_Raw, parse_int=_Raw)
    except ValueError as e:
        raise TemplateError("gJsonPath: invalid JSON: %s" % e)
    path = _strval(expr)
    if path == "":
        return ""
    r = _gget(value, _split_path(path))
    if r is _MISSING:
        return ""
    return _gjson_text(r)


# --------------------------------------------------------------------- misc


def uuidv5(data):
    return str(uuid.uuid5(uuid.NAMESPACE_OID, _strval(data)))


_POSIX_CLASSES = {
    "alnum": "0-9A-Za-z", "alpha": "A-Za-z", "ascii": "\\x00-\\x7F",
    "blank": "\\t ", "cntrl": "\\x00-\\x1F\\x7F", "digit": "0-9",
    "graph": "!-~", "lower": "a-z", "print": " -~",
    "punct": "!-/:-@\\[-`{-~", "space": "\\t\\n\\v\\f\\r ",
    "upper": "A-Z", "word": "0-9A-Za-z_", "xdigit": "0-9A-Fa-f",
}


def _posix_negated(name):
    """Character-class body matching every code point not in [:name:]."""
    body = _POSIX_CLASSES[name]
    chars = set()
    for c in range(128):
        if re.match("[" + body + "]", chr(c)):
            chars.add(c)
    ranges = []
    start = None
    for c in range(129):
        inside = c < 128 and c not in chars
        if inside and start is None:
            start = c
        elif not inside and start is not None:
            ranges.append((start, c - 1))
            start = None
    out = ["\\x%02x-\\x%02x" % (a, b) if a != b else "\\x%02x" % a for a, b in ranges]
    out.append("\\x80-\\U0010ffff")
    return "".join(out)


_SCRIPT_PREFIXES = {
    "han": ("CJK UNIFIED IDEOGRAPH", "CJK COMPATIBILITY IDEOGRAPH"),
    "common": None,
}
_uclass_cache = {}


def _ranges_to_class(points):
    out = []
    start = prev = None
    for c in points:
        if start is None:
            start = prev = c
        elif c == prev + 1:
            prev = c
        else:
            out.append((start, prev))
            start = prev = c
    if start is not None:
        out.append((start, prev))
    return out


def _fmt_ranges(ranges):
    if not ranges:
        return ""
    return "".join("\\U%08x" % a if a == b else "\\U%08x-\\U%08x" % (a, b)
                   for a, b in ranges)


def _unicode_points(name):
    import unicodedata
    if name == "Any":
        return range(0x110000)
    if 1 <= len(name) <= 2 and name[0].isupper() and (len(name) == 1 or name[1].islower()):
        test = (lambda c: unicodedata.category(c).startswith(name)) if len(name) == 1 \
            else (lambda c: unicodedata.category(c) == name)
        if len(name) == 1 and name == "C":
            test = lambda c: unicodedata.category(c)[0] == "C"  # noqa: E731
    else:
        key = name.replace("_", " ").lower()
        prefixes = _SCRIPT_PREFIXES.get(key, (key.upper() + " ",))
        if prefixes is None:
            raise re.error("unsupported Unicode script %s" % name)

        def test(c):
            nm = unicodedata.name(c, "")
            return any(nm.startswith(px) for px in prefixes)
    return [cp for cp in range(0x110000)
            if not (0xD800 <= cp <= 0xDFFF) and test(chr(cp))]


def _unicode_class(name, negate):
    key = (name, negate)
    cached = _uclass_cache.get(key)
    if cached is not None:
        return cached
    pts = set(_unicode_points(name))
    if not pts and name not in ("Any",):
        raise re.error("invalid character class range: \\p{%s}" % name)
    if negate:
        pts = [c for c in range(0x110000) if c not in pts]
    else:
        pts = sorted(pts)
    body = _fmt_ranges(_ranges_to_class(pts))
    _uclass_cache[key] = body
    return body


class _Implicit(str):
    """Marker for a group opened to scope inline flags like (?i)."""


_QUANT_RE = re.compile(r"\{\d+(?:,\d*)?\}")


def _go_regex_to_py(p):
    """Translate the RE2 syntax that Python's re does not understand."""
    out = []
    i = 0
    n = len(p)
    in_class = False
    ungreedy = False
    stack = []  # saved `ungreedy` state per open group

    def quantifier(text, j):
        # emit quantifier `text`; RE2 (?U) swaps greedy and lazy forms
        lazy = j < n and p[j] == "?"
        if lazy:
            j += 1
        if lazy != ungreedy:
            text += "?"
        out.append(text)
        return j

    while i < n:
        c = p[i]
        if c == "\\" and i + 1 < n:
            nx = p[i + 1]
            if nx == "z":
                out.append("\\Z")
            elif nx in "pP":
                # \pL, \p{Greek}, \P{Lu}, \p{^L} ... Unicode classes/scripts
                j = i + 2
                if j < n and p[j] == "{":
                    k = p.find("}", j)
                    name = p[j + 1:k] if k != -1 else ""
                    j = k + 1 if k != -1 else n
                else:
                    name = p[j:j + 1]
                    j += 1
                neg = nx == "P"
                if name.startswith("^"):
                    neg = not neg
                    name = name[1:]
                cls = _unicode_class(name, neg)
                out.append(cls if in_class else "[" + cls + "]")
                i = j
                continue
            elif nx == "x" and i + 2 < n and p[i + 2] == "{":
                k = p.find("}", i + 3)
                if k == -1:
                    raise re.error("missing closing } in \\x{")
                cp = int(p[i + 3:k] or "0", 16)
                out.append("\\U%08x" % cp)
                i = k + 1
                continue
            elif nx == "Q":
                k = p.find("\\E", i + 2)
                lit = p[i + 2:] if k == -1 else p[i + 2:k]
                out.append(re.escape(lit))
                i = n if k == -1 else k + 2
                continue
            else:
                out.append(p[i:i + 2])
            i += 2
            continue
        if in_class:
            if c == "[" and p.startswith("[:", i):
                k = p.find(":]", i + 2)
                if k != -1:
                    name = p[i + 2:k]
                    neg = name.startswith("^")
                    name = name[1:] if neg else name
                    if name in _POSIX_CLASSES:
                        out.append(_posix_negated(name) if neg else _POSIX_CLASSES[name])
                        i = k + 2
                        continue
            if c == "[":
                out.append("\\[")
                i += 1
                continue
            if c == "]":
                in_class = False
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
            if i < n and p[i] == "]":
                out.append("\\]")
                i += 1
            continue
        if c in "*+?":
            i = quantifier(c, i + 1)
            continue
        if c == "{":
            m = _QUANT_RE.match(p, i)
            if m:
                i = quantifier(m.group(0), m.end())
                continue
            out.append("\\{")
            i += 1
            continue
        if c == ")":
            while stack and isinstance(stack[-1], _Implicit):
                stack.pop()
                out.append(")")
            if stack:
                ungreedy = stack.pop()
            out.append(c)
            i += 1
            continue
        if c == "(" and p.startswith("(?P<", i):
            stack.append(ungreedy)
            out.append("(?P<")
            i += 4
            continue
        if c == "(" and p.startswith("(?<", i) and not p.startswith("(?<=", i) \
                and not p.startswith("(?<!", i):
            stack.append(ungreedy)
            out.append("(?P<")
            i += 3
            continue
        if c == "(" and p.startswith("(?", i):
            # flags group such as (?i) or (?U:...); the RE2-only U flag is
            # applied by swapping quantifier greediness while translating
            m = re.match(r"\(\?([imsU]*)(-[imsU]*)?([:)])", p[i:])
            if m:
                on_raw = m.group(1)
                off_raw = m.group(2) or ""
                end = m.group(3)
                new_ug = ungreedy
                if "U" in on_raw:
                    new_ug = True
                if "U" in off_raw:
                    new_ug = False
                on = on_raw.replace("U", "")
                off = off_raw.replace("U", "")
                if off == "-":
                    off = ""
                if end == ":":
                    stack.append(ungreedy)
                    ungreedy = new_ug
                    out.append("(?%s%s:" % (on, off) if (on or off) else "(?:")
                else:
                    ungreedy = new_ug
                    if on or off:
                        # Python only accepts global inline flags at the
                        # start; scope the rest of the group instead
                        flags = "(?%s%s:" % (on, off)
                        out.append(flags)
                        stack.append(_Implicit(flags))
                i += m.end()
                continue
            stack.append(ungreedy)
            out.append("(?")
            i += 2
            continue
        if c == "(":
            stack.append(ungreedy)
            out.append(c)
            i += 1
            continue
        if c == "|":
            # flags set by (?i) apply to the following alternatives too,
            # without changing alternation precedence
            k = len(stack)
            while k > 0 and isinstance(stack[k - 1], _Implicit):
                k -= 1
            opened = stack[k:]
            out.append(")" * len(opened) + "|" + "".join(opened))
            i += 1
            continue
        out.append(c)
        i += 1
    out.extend(")" for s in stack if isinstance(s, _Implicit))
    return "".join(out)


_regex_cache = {}


def _compile(pattern):
    pattern = _strval(pattern)
    rx = _regex_cache.get(pattern)
    if rx is not None:
        return rx
    try:
        rx = re.compile(_go_regex_to_py(pattern))
    except re.error:
        try:
            rx = re.compile(pattern)
        except re.error as e:
            raise TemplateError("invalid regex: %s" % e)
    if len(_regex_cache) < 512:
        _regex_cache[pattern] = rx
    return rx


class StrList(list):
    """A Go []string."""
    go_type = "[]string"


class StrListList(list):
    """A Go [][]string."""
    go_type = "[][]string"


def _int_like(v):
    if isinstance(v, bool):
        return False
    if isinstance(v, int):
        return True
    try:
        int(str(v).strip())
        return True
    except (TypeError, ValueError):
        return False


def regex_find_all_submatch(pattern, s, *rest):
    """Two-argument form: the first match and its groups ([]string).
    Go-style form `regexFindAllSubmatch regex s n`: every match (up to n,
    n < 0 meaning all) as a [][]string, like FindAllStringSubmatch."""
    if not rest:
        m = _compile(pattern).search(_strval(s))
        if not m:
            return StrList()
        return StrList([m.group(0)] + [g if g is not None else "" for g in m.groups()])
    n = rest[0]
    if not _int_like(n) and _int_like(s):
        s, n = n, s
    n = _toint(n)
    out = StrListList()
    if n == 0:
        return out
    for m in _compile(pattern).finditer(_strval(s)):
        out.append(StrList([m.group(0)] + [g if g is not None else "" for g in m.groups()]))
        if 0 < n <= len(out):
            break
    return out


def _kind_of(v):
    if v is None:
        return "invalid"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, int):
        return "int"
    if isinstance(v, float):
        return "float64"
    if isinstance(v, str):
        return "string"
    if isinstance(v, (list, tuple)):
        return "slice"
    if isinstance(v, dict):
        return "map"
    if callable(v):
        return "func"
    return "struct"


def _type_of(v):
    if v is None:
        return "<nil>"
    return getattr(v, "go_type", None) or gotemplate._typename(v)


def regex_find_first_submatch(pattern, s):
    m = _compile(pattern).search(_strval(s))
    if not m or not m.groups():
        return ""
    g = m.group(1)
    return g if g is not None else ""


def hmac_sha256(secret, data):
    return hmac.new(_strval(secret).encode("utf-8"), _strval(data).encode("utf-8"),
                    hashlib.sha256).hexdigest()


def is_last_index(index, array):
    try:
        n = len(array)
    except TypeError:
        return False
    return _toint(index) == n - 1


def html_escape_string(s):
    s = _strval(s)
    return (s.replace("&", "&amp;").replace("'", "&#39;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&#34;"))


# --------------------------------------------------------------------- sprig extras


def _as_list(v):
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return list(v)
    if isinstance(v, str):
        return list(v)
    try:
        return list(v)
    except TypeError:
        raise TemplateError("cannot use %s as a list" % type(v).__name__)


def _first(v):
    lst = _as_list(v)
    return lst[0] if lst else None


def _last(v):
    lst = _as_list(v)
    return lst[-1] if lst else None


def _rest(v):
    return _as_list(v)[1:]


def _initial(v):
    return _as_list(v)[:-1]


def _uniq(v):
    out = []
    for x in _as_list(v):
        if x not in out:
            out.append(x)
    return out


def _has(needle, v):
    return needle in _as_list(v)


def _without(v, *omit):
    return [x for x in _as_list(v) if x not in omit]


def _append(v, x):
    return _as_list(v) + [x]


def _prepend(v, x):
    return [x] + _as_list(v)


def _concat(*lists):
    out = []
    for lst in lists:
        out.extend(_as_list(lst))
    return out


def _regex_find(pattern, s):
    m = _compile(pattern).search(_strval(s))
    return m.group(0) if m else ""


def _regex_find_all(pattern, s, n=-1):
    n = _toint(n)
    found = [m.group(0) for m in _compile(pattern).finditer(_strval(s))]
    return found if n < 0 else found[:n]


def _go_repl(repl):
    # Go expands $1 / ${1} / ${name}; translate to Python's \g<...>
    repl = _strval(repl).replace("\\", "\\\\")

    def sub(m):
        if m.group(0) == "$$":
            return "$"
        name = m.group(1) or m.group(2)
        return "\\g<%s>" % name
    return re.sub(r"\$\$|\$\{(\w+)\}|\$(\w+)", sub, repl)


def _regex_replace_all(pattern, s, repl):
    try:
        return _compile(pattern).sub(_go_repl(repl), _strval(s))
    except (re.error, IndexError) as e:
        raise TemplateError("regexReplaceAll: %s" % e)


def _regex_replace_all_literal(pattern, s, repl):
    repl = _strval(repl)
    return _compile(pattern).sub(lambda m: repl, _strval(s))


def _regex_split(pattern, s, n=-1):
    n = _toint(n)
    if n == 0:
        return []
    parts = _compile(pattern).split(_strval(s), maxsplit=0 if n < 0 else n - 1)
    return parts


def _regex_match(pattern, s):
    return _compile(pattern).search(_strval(s)) is not None


def _indent(n, s):
    pad = " " * _toint(n)
    return pad + _strval(s).replace("\n", "\n" + pad)


def _cat(*args):
    return " ".join(_strval(a) for a in args if a is not None)


def _kebab(s):
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1-\2", _strval(s))
    return re.sub(r"[\s_]+", "-", s).lower()


def _snake(s):
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", _strval(s))
    return re.sub(r"[\s-]+", "_", s).lower()


SPRIG_EXTRAS = {
    "first": _first, "last": _last, "rest": _rest, "initial": _initial,
    "reverse": lambda v: list(reversed(_as_list(v))),
    "uniq": _uniq, "has": _has, "without": _without,
    "append": _append, "push": _append, "prepend": _prepend, "concat": _concat,
    "compact": lambda v: [x for x in _as_list(v) if gotemplate.truthy(x)],
    "regexMatch": _regex_match,
    "regexFind": _regex_find,
    "regexFindAll": _regex_find_all,
    "regexReplaceAll": _regex_replace_all,
    "regexReplaceAllLiteral": _regex_replace_all_literal,
    "regexSplit": _regex_split,
    "regexQuoteMeta": lambda s: re.escape(_strval(s)),
    "sha256sum": lambda s: hashlib.sha256(_strval(s).encode("utf-8")).hexdigest(),
    "sha1sum": lambda s: hashlib.sha1(_strval(s).encode("utf-8")).hexdigest(),
    "adler32sum": lambda s: str(__import__("zlib").adler32(_strval(s).encode("utf-8"))),
    "cat": _cat,
    "indent": _indent,
    "nindent": lambda n, s: "\n" + _indent(n, s),
    "kebabcase": _kebab, "snakecase": _snake,
    "camelcase": lambda s: "".join(w[:1].upper() + w[1:] for w in re.split(r"[\s_-]+", _strval(s))),
    "trimall": lambda c, s: _strval(s).strip(_strval(c)),
    "untitle": lambda s: " ".join(w[:1].lower() + w[1:] for w in _strval(s).split(" ")),
    "plural": lambda one, many, n: _strval(one) if _toint(n) == 1 else _strval(many),
    "abbrev": lambda n, s: _strval(s) if len(_strval(s)) <= _toint(n)
    else _strval(s)[:max(_toint(n) - 3, 0)] + "...",
    "toStrings": lambda v: [_strval(x) for x in _as_list(v)],
    "sortAlpha": lambda v: sorted(_strval(x) for x in _as_list(v)),
    "until": lambda n: list(range(_toint(n))),
    "seq": lambda *a: " ".join(str(x) for x in range(1, _toint(a[0]) + 1)) if len(a) == 1
    else " ".join(str(x) for x in range(_toint(a[0]), _toint(a[-1]) + 1)),
    "toPrettyJson": lambda v: json.dumps(v, indent=2, ensure_ascii=False, default=str),
    "toRawJson": lambda v: json.dumps(v, ensure_ascii=False, default=str),
    "upper": lambda s: _strval(s).upper(),
}

# Only add functions that are not provided by the core engine already
# (regexMatch is replaced so it understands RE2-only syntax too).
for _name, _fn in SPRIG_EXTRAS.items():
    if _name not in gotemplate.BUILTINS or _name == "regexMatch":
        gotemplate.BUILTINS[_name] = _fn


HELPERS = {
    "jsonPath": json_path,
    "gJsonPath": gjson_path,
    "xmlPath": xml_path,
    "uuidv5": uuidv5,
    "regexFindAllSubmatch": regex_find_all_submatch,
    "regexFindFirstSubmatch": regex_find_first_submatch,
    "hmacSHA256": hmac_sha256,
    "isLastIndex": is_last_index,
    "kindOf": _kind_of,
    "typeOf": _type_of,
    "kindIs": lambda k, v: _strval(k) == _kind_of(v),
    "typeIs": lambda t, v: _strval(t) == _type_of(v),
    "htmlEscapeString": html_escape_string,
}

gotemplate.BUILTINS.update(HELPERS)


import sprigextra  # noqa: E402

sprigextra.register()
