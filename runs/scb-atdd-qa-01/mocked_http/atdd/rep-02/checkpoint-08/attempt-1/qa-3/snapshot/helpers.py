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


def _jsonpath_to_gjson(expr):
    """Translate a simple JSONPath (`$.a.b[0]['c']`) into a gjson path, or
    return None when it uses a descendant (`..`) step."""
    rest = expr[1:]
    if ".." in rest:
        return None
    parts = []
    for m in re.finditer(r"\.([^.\[]+)|\[\s*(-?\d+|\*)\s*\]|\[\s*['\"]([^'\"]*)['\"]\s*\]", rest):
        name = m.group(1) if m.group(1) is not None else (
            m.group(2) if m.group(2) is not None else m.group(3))
        parts.append("#" if name == "*" else re.sub(r"([.*?|#@\\])", r"\\\1", name)
                     if m.group(2) is None else name)
    return ".".join(parts)


def json_path(expr, data):
    data = _strval(data)
    if data.strip() == "":
        return ""
    try:
        value = json.loads(data)
    except ValueError:
        return ""  # an unparsable document has no matching node
    sexpr = _strval(expr).strip()
    if sexpr.startswith("$"):
        gpath = _jsonpath_to_gjson(sexpr)
        if gpath is None:
            sexpr = "//" + sexpr.split("..", 1)[1].replace(".", "/")
        elif gpath == "":
            return _gjson_text(json.loads(data, parse_float=_Raw, parse_int=_Raw))
        else:
            return gjson_path(gpath, data)
        expr = sexpr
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
    except Exception:
        return ""  # an unparsable document has no matching node
    try:
        return xpath.query_first_text(_strval(expr), tree)
    except xpath.XPathError as e:
        raise TemplateError("xmlPath: %s" % e)


# --------------------------------------------------------------------- gJsonPath


class _Raw(str):
    """A JSON number kept in its original textual form."""


_MISSING = object()


def _split_path(path):
    """Split a gjson path into [(separator, component)] pairs. Separators are
    '.' or '|'; dots inside #(...) queries and escaped characters are kept."""
    parts = []
    cur = []
    sep = "."
    depth = 0
    quote = False
    i = 0
    while i < len(path):
        c = path[i]
        if c == "\\" and i + 1 < len(path):
            if depth:
                cur.append(c)
            cur.append(path[i + 1])
            i += 2
            continue
        if depth:
            if quote:
                if c == '"':
                    quote = False
            elif c == '"':
                quote = True
            elif c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
            cur.append(c)
        elif c == "(" and cur == ["#"]:
            depth = 1
            cur.append(c)
        elif c in ".|":
            parts.append((sep, "".join(cur)))
            cur = []
            sep = c
        else:
            cur.append(c)
        i += 1
    parts.append((sep, "".join(cur)))
    return parts


def _wild_match(pattern, key):
    if "*" not in pattern and "?" not in pattern:
        return pattern == key
    rx = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern)
    return re.fullmatch(rx, key, re.S) is not None


_QUERY_OPS = ("==", "!=", "<=", ">=", "!%", "<", ">", "%", "=")


def _parse_query(q):
    """'#(path op value)' -> (path, op, value-or-None)."""
    quote = False
    depth = 0
    i = 0
    while i < len(q):
        c = q[i]
        if quote:
            if c == "\\":
                i += 2
                continue
            if c == '"':
                quote = False
        elif c == '"':
            quote = True
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif depth == 0:
            for op in _QUERY_OPS:
                if q.startswith(op, i):
                    lhs = q[:i].strip()
                    rhs = q[i + len(op):].strip()
                    try:
                        val = json.loads(rhs)
                    except ValueError:
                        val = rhs
                    return lhs, ("==" if op == "=" else op), val
        i += 1
    return q.strip(), None, None


def _num(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float, _Raw)):
        try:
            return float(v)
        except ValueError:
            return None
    return None


def _query_match(item, query):
    path, op, val = query
    if path:
        got = _gget(item, _split_path(path))
    else:
        got = item
    if got is _MISSING:
        return False
    if op is None:
        return got not in (None, False)
    if op in ("%", "!%"):
        if not isinstance(got, str) or isinstance(got, _Raw):
            return False
        m = _wild_match(_strval(val), got)
        return m if op == "%" else not m
    gn, vn = _num(got), _num(val)
    if gn is not None and vn is not None:
        a, b = gn, vn
    elif isinstance(got, str) and not isinstance(got, _Raw) and isinstance(val, str):
        a, b = got, val
    elif isinstance(got, bool) and isinstance(val, bool):
        a, b = got, val
    elif got is None and val is None:
        a, b = 0, 0
    else:
        return op == "!="
    try:
        return {"==": a == b, "!=": a != b, "<": a < b, "<=": a <= b,
                ">": a > b, ">=": a >= b}[op]
    except TypeError:
        return False


def _flatten(v, deep):
    out = []
    for x in v:
        if isinstance(x, list):
            out.extend(_flatten(x, deep) if deep else x)
        else:
            out.append(x)
    return out


def _pretty(v, indent=""):
    step = "  "
    if isinstance(v, list):
        if not v:
            return "[]"
        inner = indent + step
        return "[\n" + ",\n".join(inner + _pretty(x, inner) for x in v) + "\n" + indent + "]"
    if isinstance(v, dict):
        if not v:
            return "{}"
        inner = indent + step
        return "{\n" + ",\n".join(
            inner + json.dumps(k, ensure_ascii=False) + ": " + _pretty(x, inner)
            for k, x in v.items()) + "\n" + indent + "}"
    return _gjson_raw(v)


class _Pretty(str):
    """Already-formatted JSON text."""


def _modifier(value, comp):
    name, _, arg = comp[1:].partition(":")
    if name == "this" or name == "valid":
        return value
    if name == "reverse":
        if isinstance(value, list):
            return list(reversed(value))
        if isinstance(value, dict):
            return dict(reversed(list(value.items())))
        return value
    if name == "keys":
        return list(value.keys()) if isinstance(value, dict) else []
    if name == "values":
        return list(value.values()) if isinstance(value, dict) else []
    if name == "flatten":
        return _flatten(value, "deep" in arg) if isinstance(value, list) else value
    if name == "join":
        if not isinstance(value, list):
            return value
        out = {}
        for x in value:
            if isinstance(x, dict):
                out.update(x)
        return out
    if name == "ugly":
        return value
    if name == "pretty":
        return _Pretty(_pretty(value))
    if name == "tostr":
        return _gjson_raw(value)
    if name == "fromstr":
        if isinstance(value, str) and not isinstance(value, _Raw):
            try:
                return json.loads(value, parse_float=_Raw, parse_int=_Raw)
            except ValueError:
                return _MISSING
        return value
    return _MISSING


def _split_pipe(parts):
    for i, (sep, _) in enumerate(parts):
        if sep == "|":
            return parts[:i], [(".", parts[i][1])] + parts[i + 1:]
    return parts, []


def _gget(value, parts):
    if not parts:
        return value
    if value is _MISSING:
        return _MISSING
    (_, part), rest = parts[0], parts[1:]
    if rest and rest[0][0] == "|":
        r = _gget(value, [(".", part)])
        return _gget(r, [(".", rest[0][1])] + rest[1:])
    if part.startswith("@") and len(part) > 1:
        return _gget(_modifier(value, part), rest)
    if isinstance(value, list):
        if part == "#":
            if not rest:
                return len(value)
            inner, outer = _split_pipe(rest)
            out = []
            for item in value:
                r = _gget(item, inner)
                if r is not _MISSING:
                    out.append(r)
            return _gget(out, outer)
        if part.startswith("#(") and (part.endswith(")") or part.endswith(")#")):
            every = part.endswith(")#")
            query = _parse_query(part[2:-2] if every else part[2:-1])
            matches = [x for x in value if _query_match(x, query)]
            if not every:
                return _gget(matches[0], rest) if matches else _MISSING
            inner, outer = _split_pipe(rest)
            out = []
            for item in matches:
                r = _gget(item, inner)
                if r is not _MISSING:
                    out.append(r)
            return _gget(out, outer)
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
    if isinstance(v, (_Raw, _Pretty)):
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


def _reject_constant(name):
    # NaN / Infinity are not valid JSON (Python's json accepts them).
    raise ValueError("invalid json constant %s" % name)


def gjson_path(expr, data):
    data = _strval(data)
    if data.strip() == "":
        return ""
    try:
        value = json.loads(data, parse_float=_Raw, parse_int=_Raw,
                           parse_constant=_reject_constant)
    except ValueError:
        # Any document that is not valid JSON is a render error.
        raise TemplateError("gJsonPath: invalid json document")
    path = _strval(expr)
    if path == "":
        return ""
    r = _gget(value, _split_path(path))
    if r is _MISSING:
        return ""
    return _gjson_text(r)


# --------------------------------------------------------------------- misc


_UUID_NAMESPACES = {"dns": uuid.NAMESPACE_DNS, "url": uuid.NAMESPACE_URL,
                    "oid": uuid.NAMESPACE_OID, "x500": uuid.NAMESPACE_X500}


def uuidv5(*args):
    """`uuidv5 name` (OID namespace) or `uuidv5 namespace name`."""
    if len(args) == 1:
        return str(uuid.uuid5(uuid.NAMESPACE_OID, _strval(args[0])))
    if len(args) != 2:
        raise TemplateError("uuidv5 expects 1 or 2 arguments")
    ns, name = _strval(args[0]), _strval(args[1])
    nsu = _UUID_NAMESPACES.get(ns.strip().lower())
    if nsu is None:
        try:
            nsu = uuid.UUID(ns)
        except ValueError:
            raise TemplateError("uuidv5: invalid namespace %r" % ns)
    return str(uuid.uuid5(nsu, name))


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


def _regex_args(pattern, s):
    """Accept both `helper regex s` and `helper s regex`: when the first
    argument cannot be a regex (or has no group while the second does),
    use the second one as the pattern."""
    try:
        a = _compile(pattern)
    except TemplateError:
        a = None
    if a is not None and a.groups:
        return a, s
    try:
        b = _compile(s)
    except TemplateError:
        b = None
    if b is not None and b.groups and (a is None or not a.search(_strval(s))):
        return b, pattern
    if a is None:
        _compile(pattern)  # re-raise the original error
    return a, s


def regex_find_all_submatch(pattern, s, *rest):
    """Two-argument form: the first match and its groups ([]string).
    Go-style form `regexFindAllSubmatch regex s n`: every match (up to n,
    n < 0 meaning all) as a [][]string, like FindAllStringSubmatch."""
    if not rest:
        rx, s = _regex_args(pattern, s)
        m = rx.search(_strval(s))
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
    rx, s = _regex_args(pattern, s)
    m = rx.search(_strval(s))
    if not m or not m.groups():
        return ""
    g = m.group(1)
    return g if g is not None else ""


def hmac_sha256(secret, data):
    return hmac.new(_strval(secret).encode("utf-8"), _strval(data).encode("utf-8"),
                    hashlib.sha256).hexdigest()


def hmac_sha1(secret, data):
    return hmac.new(_strval(secret).encode("utf-8"), _strval(data).encode("utf-8"),
                    hashlib.sha1).hexdigest()


def hmac_sha512(secret, data):
    return hmac.new(_strval(secret).encode("utf-8"), _strval(data).encode("utf-8"),
                    hashlib.sha512).hexdigest()


def regex_find_all_submatch_index(pattern, s, *rest):
    """Like Go's FindAllStringSubmatchIndex: for each match (up to n, n < 0
    meaning all) the byte offsets [start, end, g1start, g1end, ...];
    unmatched groups are -1."""
    n = -1
    if rest:
        n = rest[0]
        if not _int_like(n) and _int_like(s):
            s, n = n, s
        n = _toint(n)
    text = _strval(s)
    out = []
    if n == 0:
        return out

    def boff(i):
        return i if i < 0 else len(text[:i].encode("utf-8"))

    for m in _compile(pattern).finditer(text):
        idx = []
        for g in range(0, (m.re.groups or 0) + 1):
            a, b = m.span(g)
            idx.extend([boff(a), boff(b)])
        out.append(idx)
        if 0 < n <= len(out):
            break
    return out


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
    "toPrettyJson": lambda v: json.dumps(v, indent=2, ensure_ascii=False, default=str,
                                         sort_keys=gotemplate._sortable(v)),
    "toRawJson": lambda v: json.dumps(v, separators=(",", ":"), ensure_ascii=False,
                                      default=str, sort_keys=gotemplate._sortable(v)),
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
    "hmacSHA1": hmac_sha1,
    "hmacSHA512": hmac_sha512,
    "regexFindAllSubmatchIndex": regex_find_all_submatch_index,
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
