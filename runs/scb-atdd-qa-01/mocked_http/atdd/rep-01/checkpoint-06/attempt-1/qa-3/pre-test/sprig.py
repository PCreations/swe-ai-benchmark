"""A broad subset of the Sprig template function library."""
import base64
import hashlib
import json
import math
import random
import re
import string
import uuid
from datetime import datetime, timezone

import re2compat


def _g():
    import gotemplate
    return gotemplate


def _s(v):
    return _g().to_str(v)


def _i(v):
    return _g().to_int(v)


def _f(v):
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return 0.0


def _lst(v):
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return list(v)
    if isinstance(v, dict):
        return list(v.values())
    raise ValueError("cannot convert %s to list" % type(v).__name__)


# ---------------------------------------------------------------------------
# JSON (Go encoding/json style: compact, HTML-escaped)
# ---------------------------------------------------------------------------

def _jsonable(v):
    if isinstance(v, dict):
        return {_s(k): _jsonable(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_jsonable(x) for x in v]
    if isinstance(v, bytes):
        return base64.b64encode(v).decode("ascii")
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    return _s(v)


def _go_html_escape_json(s):
    return (s.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
            .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))


def _float_json(v):
    if isinstance(v, float) and v == int(v) and abs(v) < 1e21:
        return int(v)
    return v


def _prep(v):
    if isinstance(v, dict):
        return {k: _prep(x) for k, x in sorted(v.items())}
    if isinstance(v, list):
        return [_prep(x) for x in v]
    if isinstance(v, float):
        return _float_json(v)
    return v


def to_json(v):
    try:
        out = json.dumps(_prep(_jsonable(v)), separators=(",", ":"), ensure_ascii=False)
    except (TypeError, ValueError):
        return ""
    return _go_html_escape_json(out)


def to_pretty_json(v):
    try:
        out = json.dumps(_prep(_jsonable(v)), indent=2, ensure_ascii=False)
    except (TypeError, ValueError):
        return ""
    return _go_html_escape_json(out)


def to_raw_json(v):
    try:
        return json.dumps(_prep(_jsonable(v)), separators=(",", ":"), ensure_ascii=False)
    except (TypeError, ValueError):
        return ""


def from_json(s):
    try:
        return json.loads(_s(s))
    except ValueError:
        return {}


def must_from_json(s):
    return json.loads(_s(s))


# ---------------------------------------------------------------------------
# Strings
# ---------------------------------------------------------------------------

def _go_quote(s):
    out = ['"']
    for ch in s:
        o = ord(ch)
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif o < 0x20 or o == 0x7f:
            out.append("\\x%02x" % o)
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def quote(*args):
    return " ".join(_go_quote(_s(a)) for a in args if a is not None)


def squote(*args):
    return " ".join("'%s'" % _s(a) for a in args if a is not None)


def cat(*args):
    return " ".join(_s(a) for a in args if a is not None)


def substr(start, end, s):
    s = _s(s)
    start, end = _i(start), _i(end)
    if start < 0:
        return s[:end] if end >= 0 else s
    if end < 0 or end > len(s):
        return s[start:]
    return s[start:end]


def trunc(n, s):
    s = _s(s)
    n = _i(n)
    if n < 0:
        return s[max(0, len(s) + n):]
    return s[:n]


def abbrev(width, s):
    s, width = _s(s), _i(width)
    if width < 4 or len(s) <= width:
        return s
    return s[: width - 3] + "..."


def indent(n, s):
    pad = " " * _i(n)
    return pad + _s(s).replace("\n", "\n" + pad)


def nindent(n, s):
    return "\n" + indent(n, s)


def wrap(width, s):
    width = max(1, _i(width))
    lines, cur = [], ""
    for word in _s(s).split():
        if cur and len(cur) + 1 + len(word) > width:
            lines.append(cur)
            cur = word
        else:
            cur = word if not cur else cur + " " + word
    if cur:
        lines.append(cur)
    return "\n".join(lines)


def _camel(s):
    parts = re.split(r"[_\-\s]+", _s(s))
    return "".join(p[:1].upper() + p[1:] for p in parts if p)


def _snake(s):
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", _s(s))
    return re.sub(r"[\-\s]+", "_", s).lower()


def _kebab(s):
    return _snake(s).replace("_", "-")


def _rand(chars, n):
    rnd = random.SystemRandom()
    return "".join(rnd.choice(chars) for _ in range(max(0, _i(n))))


def splitn(sep, n, s):
    parts = _s(s).split(_s(sep), max(0, _i(n) - 1)) if _i(n) > 0 else []
    return {"_%d" % i: p for i, p in enumerate(parts)}


def plural(one, many, n):
    return one if _i(n) == 1 else many


# ---------------------------------------------------------------------------
# Lists
# ---------------------------------------------------------------------------

def first(v):
    l = _lst(v)
    return l[0] if l else None


def last(v):
    l = _lst(v)
    return l[-1] if l else None


def rest(v):
    return _lst(v)[1:]


def initial(v):
    return _lst(v)[:-1]


def append(v, x):
    return _lst(v) + [x]


def prepend(v, x):
    return [x] + _lst(v)


def concat(*lists):
    out = []
    for l in lists:
        out.extend(_lst(l))
    return out


def reverse(v):
    return list(reversed(_lst(v)))


def uniq(v):
    out = []
    for x in _lst(v):
        if x not in out:
            out.append(x)
    return out


def without(v, *items):
    return [x for x in _lst(v) if x not in items]


def has(needle, v):
    return needle in _lst(v)


def compact(v):
    return [x for x in _lst(v) if _g().truth(x)]


def slice_(v, *idx):
    l = _lst(v)
    if not idx:
        return l
    if len(idx) == 1:
        return l[_i(idx[0]):]
    return l[_i(idx[0]):_i(idx[1])]


def sort_alpha(v):
    return sorted(_s(x) for x in _lst(v))


def until(n):
    n = _i(n)
    return list(range(n)) if n >= 0 else list(range(0, n, -1))


def until_step(start, stop, step):
    step = _i(step)
    if step == 0:
        return []
    return list(range(_i(start), _i(stop), step))


def seq(*args):
    a = [_i(x) for x in args]
    if len(a) == 1:
        end = a[0]
        r = range(1, end + 1) if end >= 1 else range(1, end - 1, -1)
    elif len(a) == 2:
        s, e = a
        r = range(s, e + 1) if e >= s else range(s, e - 1, -1)
    elif len(a) == 3:
        s, st, e = a
        if st == 0:
            return ""
        r = range(s, e + (1 if st > 0 else -1), st)
    else:
        return ""
    return " ".join(str(x) for x in r)


# ---------------------------------------------------------------------------
# Dicts
# ---------------------------------------------------------------------------

def dict_(*args):
    d = {}
    for i in range(0, len(args), 2):
        d[_s(args[i])] = args[i + 1] if i + 1 < len(args) else ""
    return d


def get(d, k):
    return d.get(_s(k), "") if isinstance(d, dict) else ""


def set_(d, k, v):
    d[_s(k)] = v
    return d


def unset(d, k):
    d.pop(_s(k), None)
    return d


def has_key(d, k):
    return isinstance(d, dict) and _s(k) in d


def keys(*ds):
    out = []
    for d in ds:
        out.extend(d.keys())
    return out


def values(d):
    return list(d.values())


def pick(d, *ks):
    return {k: d[k] for k in ks if k in d}


def omit(d, *ks):
    return {k: v for k, v in d.items() if k not in ks}


def pluck(k, *ds):
    return [d[k] for d in ds if isinstance(d, dict) and k in d]


def merge(dst, *srcs):
    for s in srcs:
        for k, v in s.items():
            dst.setdefault(k, v)
    return dst


def merge_overwrite(dst, *srcs):
    for s in srcs:
        dst.update(s)
    return dst


def dig(*args):
    *path, default, d = args
    cur = d
    for k in path:
        if isinstance(cur, dict) and k in cur:
            cur = cur[k]
        else:
            return default
    return cur


# ---------------------------------------------------------------------------
# Regex (Go RE2 syntax)
# ---------------------------------------------------------------------------

def _rx(p):
    return re2compat.compile(_s(p))


def regex_match(p, s):
    return _rx(p).search(_s(s)) is not None


def regex_find(p, s):
    m = _rx(p).search(_s(s))
    return m.group(0) if m else ""


def regex_find_all(p, s, n):
    n = _i(n)
    out = [m.group(0) for m in _rx(p).finditer(_s(s))]
    return out if n < 0 else out[:n]


def _go_repl(repl):
    # Go expansion: $1, ${1}, ${name}; $$ is a literal dollar.
    out, i = [], 0
    repl = _s(repl)
    while i < len(repl):
        c = repl[i]
        if c == "$" and i + 1 < len(repl):
            if repl[i + 1] == "$":
                out.append("$")
                i += 2
                continue
            m = re.match(r"\{(\w+)\}|(\w+)", repl[i + 1:])
            if m:
                name = m.group(1) or m.group(2)
                out.append(("g", name))
                i += 1 + m.end()
                continue
        out.append(c)
        i += 1
    return out


def _expand(tokens, m):
    parts = []
    for t in tokens:
        if isinstance(t, tuple):
            name = t[1]
            try:
                v = m.group(int(name)) if name.isdigit() else m.group(name)
            except (IndexError, re.error):
                v = ""
            parts.append(v or "")
        else:
            parts.append(t)
    return "".join(parts)


def regex_replace_all(p, s, repl):
    tokens = _go_repl(repl)
    return _rx(p).sub(lambda m: _expand(tokens, m), _s(s))


def regex_replace_all_literal(p, s, repl):
    r = _s(repl)
    return _rx(p).sub(lambda m: r, _s(s))


def regex_split(p, s, n):
    n = _i(n)
    parts = _rx(p).split(_s(s)) if n != 0 else []
    return parts if n < 0 else parts[:n]


def regex_quote_meta(s):
    return re.sub(r"([\\.+*?()|\[\]{}^$])", r"\\\1", _s(s))


# ---------------------------------------------------------------------------
# Dates (Go layout)
# ---------------------------------------------------------------------------

_GO_LAYOUT = [
    ("2006", "%Y"), ("January", "%B"), ("Jan", "%b"), ("Monday", "%A"), ("Mon", "%a"),
    ("MST", "%Z"), ("-07:00", "%:z"), ("-0700", "%z"), ("Z07:00", "%:z"),
    ("01", "%m"), ("02", "%d"), ("15", "%H"), ("03", "%I"), ("04", "%M"), ("05", "%S"),
    ("06", "%y"), ("PM", "%p"), (".000000000", ".%f000"), (".000000", ".%f"), (".000", ".%3f"),
]


def _go_format(t, layout):
    out, i = [], 0
    while i < len(layout):
        for go, py in _GO_LAYOUT:
            if layout.startswith(go, i):
                if py == "%:z":
                    z = t.strftime("%z")
                    out.append("Z" if go.startswith("Z") and z in ("+0000", "") else z[:3] + ":" + z[3:])
                elif py == ".%3f":
                    out.append(".%03d" % (t.microsecond // 1000))
                else:
                    out.append(t.strftime(py))
                i += len(go)
                break
        else:
            out.append(layout[i])
            i += 1
    return "".join(out)


def _to_time(v):
    if isinstance(v, datetime):
        return v
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v, timezone.utc)
    return datetime.now(timezone.utc)


def date(layout, t):
    return _go_format(_to_time(t), _s(layout))


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

SPRIG = {
    # strings
    "quote": quote,
    "squote": squote,
    "cat": cat,
    "trimAll": lambda c, s: _s(s).strip(_s(c)),
    "trimPrefix": lambda p, s: _s(s)[len(_s(p)):] if _s(s).startswith(_s(p)) else _s(s),
    "trimSuffix": lambda p, s: _s(s)[: len(_s(s)) - len(_s(p))] if _s(p) and _s(s).endswith(_s(p)) else _s(s),
    "untitle": lambda s: re.sub(r"(^|\s)(\w)", lambda m: m.group(1) + m.group(2).lower(), _s(s)),
    "substr": substr,
    "trunc": trunc,
    "abbrev": abbrev,
    "indent": indent,
    "nindent": nindent,
    "wrap": wrap,
    "camelcase": _camel,
    "snakecase": _snake,
    "kebabcase": _kebab,
    "swapcase": lambda s: _s(s).swapcase(),
    "initials": lambda s: "".join(w[0] for w in _s(s).split()),
    "randAlphaNum": lambda n: _rand(string.ascii_letters + string.digits, n),
    "randAlpha": lambda n: _rand(string.ascii_letters, n),
    "randNumeric": lambda n: _rand(string.digits, n),
    "randAscii": lambda n: _rand("".join(chr(c) for c in range(32, 127)), n),
    "splitn": splitn,
    "plural": plural,
    "trimall": lambda c, s: _s(s).strip(_s(c)),
    "shuffle": lambda s: "".join(random.sample(_s(s), len(_s(s)))),
    "toStrings": lambda v: [_s(x) for x in _lst(v)],
    "strval": _s,
    # conversion
    "int": _i,
    "int64": _i,
    "atoi": _i,
    "float64": _f,
    "toDecimal": lambda s: int(_s(s), 8) if re.fullmatch(r"[0-7]+", _s(s)) else 0,
    # math
    "add1": lambda a: _i(a) + 1,
    "floor": lambda a: float(math.floor(_f(a))),
    "ceil": lambda a: float(math.ceil(_f(a))),
    "round": lambda a, p=0, *r: round(_f(a), _i(p)),
    "addf": lambda *a: sum(_f(x) for x in a),
    "subf": lambda a, *b: _f(a) - sum(_f(x) for x in b),
    "mulf": lambda *a: math.prod(_f(x) for x in a),
    "divf": lambda a, *b: _f(a) / math.prod(_f(x) for x in b),
    "maxf": lambda *a: max(_f(x) for x in a),
    "minf": lambda *a: min(_f(x) for x in a),
    "biggest": lambda *a: max(_i(x) for x in a),
    # lists
    "list": lambda *a: list(a),
    "tuple": lambda *a: list(a),
    "first": first,
    "last": last,
    "rest": rest,
    "initial": initial,
    "append": append,
    "push": append,
    "prepend": prepend,
    "concat": concat,
    "reverse": reverse,
    "uniq": uniq,
    "without": without,
    "has": has,
    "compact": compact,
    "slice": slice_,
    "sortAlpha": sort_alpha,
    "until": until,
    "untilStep": until_step,
    "seq": seq,
    "mustFirst": first,
    "mustLast": last,
    "mustRest": rest,
    "mustInitial": initial,
    "mustAppend": append,
    "mustPush": append,
    "mustPrepend": prepend,
    "mustReverse": reverse,
    "mustUniq": uniq,
    "mustWithout": without,
    "mustHas": has,
    "mustCompact": compact,
    "mustSlice": slice_,
    # dicts
    "dict": dict_,
    "get": get,
    "set": set_,
    "unset": unset,
    "hasKey": has_key,
    "keys": keys,
    "values": values,
    "pick": pick,
    "omit": omit,
    "pluck": pluck,
    "merge": merge,
    "mergeOverwrite": merge_overwrite,
    "mustMerge": merge,
    "mustMergeOverwrite": merge_overwrite,
    "dig": dig,
    # json
    "toJson": to_json,
    "mustToJson": to_json,
    "toPrettyJson": to_pretty_json,
    "mustToPrettyJson": to_pretty_json,
    "toRawJson": to_raw_json,
    "mustToRawJson": to_raw_json,
    "fromJson": from_json,
    "mustFromJson": must_from_json,
    # encoding / hashing
    "b32enc": lambda s: base64.b32encode(_s(s).encode("utf-8")).decode("ascii"),
    "b32dec": lambda s: base64.b32decode(_s(s)).decode("utf-8", "replace"),
    "sha1sum": lambda s: hashlib.sha1(_s(s).encode("utf-8")).hexdigest(),
    "sha256sum": lambda s: hashlib.sha256(_s(s).encode("utf-8")).hexdigest(),
    "sha512sum": lambda s: hashlib.sha512(_s(s).encode("utf-8")).hexdigest(),
    "md5sum": lambda s: hashlib.md5(_s(s).encode("utf-8")).hexdigest(),
    "adler32sum": lambda s: str(__import__("zlib").adler32(_s(s).encode("utf-8"))),
    # regex
    "regexMatch": regex_match,
    "mustRegexMatch": regex_match,
    "regexFind": regex_find,
    "mustRegexFind": regex_find,
    "regexFindAll": regex_find_all,
    "mustRegexFindAll": regex_find_all,
    "regexReplaceAll": regex_replace_all,
    "mustRegexReplaceAll": regex_replace_all,
    "regexReplaceAllLiteral": regex_replace_all_literal,
    "mustRegexReplaceAllLiteral": regex_replace_all_literal,
    "regexSplit": regex_split,
    "mustRegexSplit": regex_split,
    "regexQuoteMeta": regex_quote_meta,
    # types / reflection
    "kindOf": lambda v: {bool: "bool", int: "int", float: "float64", str: "string",
                         list: "slice", dict: "map"}.get(type(v), "invalid" if v is None else "struct"),
    "typeOf": lambda v: {bool: "bool", int: "int", float: "float64", str: "string",
                         list: "[]interface {}", dict: "map[string]interface {}"}.get(type(v), "<nil>"),
    "kindIs": lambda k, v: SPRIG["kindOf"](v) == _s(k),
    "typeIs": lambda t, v: SPRIG["typeOf"](v) == _s(t),
    "deepEqual": lambda a, b: a == b,
    # misc
    "fail": lambda msg: (_ for _ in ()).throw(ValueError(_s(msg))),
    "uuidv4": lambda: str(uuid.uuid4()),
    "now": lambda: datetime.now(timezone.utc),
    "date": date,
    "unixEpoch": lambda t: str(int(_to_time(t).timestamp())),
}
