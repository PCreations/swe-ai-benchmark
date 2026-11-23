"""Remaining sprig template functions (dict/list/math/path/date/random/...).

Importing this module registers every function below that the template
engine does not provide yet.
"""
import base64
import copy
import datetime
import math
import os
import posixpath
import random
import re
import socket
import string
import urllib.parse

import gotemplate
from gotemplate import TemplateError, _strval, _toint, _tofloat, truthy


# ------------------------------------------------------------------ helpers


def _as_list(v):
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return list(v)
    if isinstance(v, str):
        return [v]
    try:
        return list(v)
    except TypeError:
        return [v]


def _as_dict(v):
    if isinstance(v, dict):
        return v
    raise TemplateError("expected a dict, got %s" % gotemplate._typename(v))


# ------------------------------------------------------------------ dicts


def _get(d, k):
    if not isinstance(d, dict):
        return ""
    return d.get(_strval(k), "")


def _set(d, k, v):
    _as_dict(d)[_strval(k)] = v
    return d


def _unset(d, k):
    _as_dict(d).pop(_strval(k), None)
    return d


def _has_key(d, k):
    return isinstance(d, dict) and _strval(k) in d


def _keys(*ds):
    out = []
    for d in ds:
        if isinstance(d, dict):
            out.extend(d.keys())
    return sorted(out, key=_strval)


def _values(d):
    if not isinstance(d, dict):
        return []
    return [d[k] for k in sorted(d, key=_strval)]


def _pluck(k, *ds):
    k = _strval(k)
    return [d[k] for d in ds if isinstance(d, dict) and k in d]


def _pick(d, *ks):
    d = _as_dict(d)
    wanted = {_strval(k) for k in ks}
    return {k: v for k, v in d.items() if k in wanted}


def _omit(d, *ks):
    d = _as_dict(d)
    drop = {_strval(k) for k in ks}
    return {k: v for k, v in d.items() if k not in drop}


def _merge_into(dst, src, overwrite):
    for k, v in src.items():
        if k in dst and isinstance(dst[k], dict) and isinstance(v, dict):
            _merge_into(dst[k], v, overwrite)
        elif k not in dst or overwrite or not truthy(dst[k]):
            dst[k] = copy.deepcopy(v)
    return dst


def _merge(dst, *srcs):
    dst = _as_dict(dst)
    for s in srcs:
        if isinstance(s, dict):
            _merge_into(dst, s, False)
    return dst


def _merge_overwrite(dst, *srcs):
    dst = _as_dict(dst)
    for s in srcs:
        if isinstance(s, dict):
            _merge_into(dst, s, True)
    return dst


def _dig(*args):
    if len(args) < 2:
        raise TemplateError("dig requires at least a default and a dict")
    d = args[-1]
    default = args[-2]
    cur = d
    for k in args[:-2]:
        if isinstance(cur, dict) and _strval(k) in cur:
            cur = cur[_strval(k)]
        else:
            return default
    return cur


# ------------------------------------------------------------------ lists


def _chunk(size, v):
    size = _toint(size)
    lst = _as_list(v)
    if size <= 0:
        return [lst]
    return [lst[i:i + size] for i in range(0, len(lst), size)]


def _slice(v, *idx):
    lst = v if isinstance(v, str) else _as_list(v)
    start = _toint(idx[0]) if idx else 0
    end = _toint(idx[1]) if len(idx) > 1 else len(lst)
    return lst[start:end]


def _until_step(start, stop, step):
    start, stop, step = _toint(start), _toint(stop), _toint(step)
    if step == 0:
        return []
    return list(range(start, stop, step))


def _deep_equal(a, b):
    return a == b


def _all(*args):
    return all(truthy(a) for a in args)


def _any(*args):
    return any(truthy(a) for a in args)


# ------------------------------------------------------------------ strings


def _abbrevboth(left, right, s):
    s = _strval(s)
    left, right = _toint(left), _toint(right)
    if right < 4 or (left > 0 and right < 7):
        return s
    if len(s) <= right:
        return s
    if left <= 4:
        return s[:right - 3] + "..."
    if left > len(s):
        left = len(s)
    if len(s) - left < right - 3:
        left = len(s) - (right - 3)
    if left <= 4:
        return s[:right - 3] + "..."
    if right < 7:
        return s
    if left + right - 3 < len(s):
        inner = s[left:]
        return "..." + (inner[:right - 6] + "..." if len(inner) > right - 3 else inner)
    return "..." + s[len(s) - (right - 3):]


def _initials(s):
    return "".join(w[0] for w in _strval(s).split() if w)


def _swapcase(s):
    return _strval(s).swapcase()


def _wrap_with(n, sep, s):
    n = _toint(n)
    words = _strval(s).split(" ")
    lines = []
    cur = ""
    for w in words:
        if not cur:
            cur = w
        elif len(cur) + 1 + len(w) <= n:
            cur += " " + w
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    return _strval(sep).join(lines)


def _splitn(sep, n, s):
    parts = _strval(s).split(_strval(sep), max(_toint(n) - 1, 0)) if _toint(n) > 0 else []
    return {"_%d" % i: p for i, p in enumerate(parts)}


def _to_decimal(v):
    try:
        return int(_strval(v), 8)
    except ValueError:
        return 0


def _shuffle(s):
    chars = list(_strval(s))
    random.shuffle(chars)
    return "".join(chars)


def _rand(chars, n):
    return "".join(random.choice(chars) for _ in range(max(_toint(n), 0)))


# ------------------------------------------------------------------ math


def _round(v, places=0, round_on=0.5):
    v = _tofloat(v)
    places = _toint(places)
    round_on = _tofloat(round_on)
    pow10 = 10 ** places
    digit = pow10 * v
    _, frac = divmod(digit, 1)
    if v < 0:
        frac = abs(math.modf(digit)[0])
        base = math.ceil(digit)
        return (base - 1 if frac >= round_on else base) / pow10
    base = math.floor(digit)
    return (base + 1 if frac >= round_on else base) / pow10


def _fargs(a, rest):
    return [_tofloat(a)] + [_tofloat(x) for x in rest]


def _divf(a, *rest):
    out = _tofloat(a)
    for x in rest:
        x = _tofloat(x)
        if x == 0:
            raise TemplateError("division by zero")
        out /= x
    return out


def _mulf(a, *rest):
    out = _tofloat(a)
    for x in rest:
        out *= _tofloat(x)
    return out


# ------------------------------------------------------------------ dates

_GO_LAYOUT = [
    ("2006", "%Y"), ("January", "%B"), ("Jan", "%b"), ("Monday", "%A"), ("Mon", "%a"),
    ("MST", "%Z"), ("-07:00", "%:z"), ("-0700", "%z"), ("Z07:00", "%:zZ"),
    ("01", "%m"), ("02", "%d"), ("_2", "%e"), ("15", "%H"), ("03", "%I"),
    ("04", "%M"), ("05", "%S"), ("06", "%y"), ("PM", "%p"),
    ("1", "%-m"), ("2", "%-d"), ("3", "%-I"), ("4", "%-M"), ("5", "%-S"),
]


class GoTime(datetime.datetime):
    def __gostr__(self):
        off = self.utcoffset() or datetime.timedelta(0)
        tz = self.tzname() or "UTC"
        sign = "-" if off < datetime.timedelta(0) else "+"
        mins = abs(int(off.total_seconds())) // 60
        frac = (".%06d" % self.microsecond).rstrip("0").rstrip(".") \
            if self.microsecond else ""
        return "%s%s %s%02d%02d %s" % (self.strftime("%Y-%m-%d %H:%M:%S"), frac,
                                       sign, mins // 60, mins % 60, tz)

    def Unix(self):
        return int(self.timestamp())

    def Format(self, layout):
        return _go_format(self, layout)


def _gotime(dt):
    return GoTime(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second,
                  dt.microsecond, dt.tzinfo)


def _go_format(dt, layout):
    layout = _strval(layout)
    out = []
    i = 0
    while i < len(layout):
        if layout.startswith(".000000", i) or layout.startswith(".999999", i):
            out.append(".%06d" % dt.microsecond)
            i += 7
            continue
        if layout.startswith(".000", i) or layout.startswith(".999", i):
            out.append(".%03d" % (dt.microsecond // 1000))
            i += 4
            continue
        for tok, fmt in _GO_LAYOUT:
            if layout.startswith(tok, i):
                out.append(_strftime(dt, fmt))
                i += len(tok)
                break
        else:
            out.append(layout[i])
            i += 1
    return "".join(out)


def _strftime(dt, fmt):
    off = dt.utcoffset() or datetime.timedelta(0)
    mins = int(off.total_seconds()) // 60
    sign = "-" if mins < 0 else "+"
    mins = abs(mins)
    if fmt == "%z":
        return "%s%02d%02d" % (sign, mins // 60, mins % 60)
    if fmt == "%:z":
        return "%s%02d:%02d" % (sign, mins // 60, mins % 60)
    if fmt == "%:zZ":
        return "Z" if mins == 0 else "%s%02d:%02d" % (sign, mins // 60, mins % 60)
    if fmt == "%Z":
        return dt.tzname() or "UTC"
    if fmt == "%e":
        return "%2d" % dt.day
    if fmt.startswith("%-"):
        val = {"m": dt.month, "d": dt.day, "I": (dt.hour % 12) or 12,
               "M": dt.minute, "S": dt.second}[fmt[2]]
        return str(val)
    return dt.strftime(fmt)


def _to_time(v):
    if isinstance(v, datetime.datetime):
        return v if v.tzinfo else v.replace(tzinfo=datetime.timezone.utc)
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return datetime.datetime.fromtimestamp(v, datetime.timezone.utc)
    if isinstance(v, str):
        try:
            return datetime.datetime.fromtimestamp(int(v), datetime.timezone.utc)
        except ValueError:
            pass
    return datetime.datetime.now(datetime.timezone.utc)


def _now():
    return _gotime(datetime.datetime.now(datetime.timezone.utc))


def _date(layout, t):
    return _go_format(_to_time(t), layout)


def _date_in_zone(layout, t, zone):
    dt = _to_time(t)
    if _strval(zone).upper() in ("UTC", "Z", ""):
        dt = dt.astimezone(datetime.timezone.utc)
    else:
        try:
            from zoneinfo import ZoneInfo
            dt = dt.astimezone(ZoneInfo(_strval(zone)))
        except Exception:
            dt = dt.astimezone(datetime.timezone.utc)
    return _go_format(dt, layout)


def _layout_regex(layout):
    """Parse helper: map a Go layout to a strptime format."""
    fmt = []
    i = 0
    layout = _strval(layout)
    while i < len(layout):
        for tok, f in _GO_LAYOUT:
            if layout.startswith(tok, i):
                fmt.append({"%:z": "%z", "%:zZ": "%z", "%e": "%d", "%-m": "%m",
                            "%-d": "%d", "%-I": "%I", "%-M": "%M",
                            "%-S": "%S"}.get(f, f))
                i += len(tok)
                break
        else:
            fmt.append("%%" if layout[i] == "%" else layout[i])
            i += 1
    return "".join(fmt)


def _to_date(layout, value):
    s = _strval(value)
    fmt = _layout_regex(layout)
    try:
        if s.endswith("Z") and "%z" in fmt:
            s = s[:-1] + "+0000"
        dt = datetime.datetime.strptime(s, fmt)
    except ValueError as e:
        raise TemplateError("toDate: %s" % e)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=datetime.timezone.utc)
    return _gotime(dt)


def _go_duration(seconds):
    total_ns = int(round(seconds * 1e9))
    if total_ns == 0:
        return "0s"
    neg = total_ns < 0
    total_ns = abs(total_ns)
    if total_ns < 1000:
        out = "%dns" % total_ns
    elif total_ns < 1000000:
        out = gotemplate.fmt_value(total_ns / 1e3) + "µs"
    elif total_ns < 1000000000:
        out = gotemplate.fmt_value(total_ns / 1e6) + "ms"
    else:
        h, rem = divmod(total_ns, 3600 * 10 ** 9)
        m, rem = divmod(rem, 60 * 10 ** 9)
        sec = gotemplate.fmt_value(rem / 1e9) + "s"
        out = ("%dh%dm" % (h, m) if h else ("%dm" % m if m else "")) + sec
    return ("-" if neg else "") + out


def _duration(sec):
    return _go_duration(_tofloat(sec))


def _ago(t):
    delta = datetime.datetime.now(datetime.timezone.utc) - _to_time(t)
    return _go_duration(round(delta.total_seconds()))


def _date_modify(fmt, t):
    import hmock  # noqa: F401  (avoid circular import at module load)
    secs = hmock.parse_duration(_strval(fmt))
    return _gotime(_to_time(t) + datetime.timedelta(seconds=secs))


# ------------------------------------------------------------------ misc


def _b32dec(s):
    try:
        return base64.b32decode(_strval(s)).decode("utf-8", "replace")
    except Exception as e:
        return str(e)


def _url_parse(s):
    p = urllib.parse.urlsplit(_strval(s))
    userinfo = ""
    if p.username is not None:
        userinfo = p.username + (":" + p.password if p.password is not None else "")
    return {"scheme": p.scheme, "host": p.netloc.rsplit("@", 1)[-1],
            "hostname": p.hostname or "", "path": p.path, "query": p.query,
            "opaque": "", "fragment": p.fragment, "userinfo": userinfo}


def _url_join(d):
    d = d if isinstance(d, dict) else {}
    netloc = _strval(d.get("host", ""))
    if d.get("userinfo"):
        netloc = _strval(d["userinfo"]) + "@" + netloc
    return urllib.parse.urlunsplit((_strval(d.get("scheme", "")), netloc,
                                    _strval(d.get("path", "")), _strval(d.get("query", "")),
                                    _strval(d.get("fragment", ""))))


def _fail(msg):
    raise TemplateError(_strval(msg))


def _semver_parts(v):
    m = re.match(r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?", _strval(v).strip())
    if not m:
        raise TemplateError("invalid semantic version")
    return (int(m.group(1)), int(m.group(2) or 0), int(m.group(3) or 0), m.group(4) or "")


def _semver(v):
    major, minor, patch, pre = _semver_parts(v)
    return {"Major": major, "Minor": minor, "Patch": patch, "Prerelease": pre,
            "Metadata": "", "Original": _strval(v)}


def _semver_cmp(a, b):
    ka, kb = a[:3], b[:3]
    if ka != kb:
        return -1 if ka < kb else 1
    if a[3] == b[3]:
        return 0
    if not a[3]:
        return 1
    if not b[3]:
        return -1
    return -1 if a[3] < b[3] else 1


def _semver_compare(constraint, version):
    v = _semver_parts(version)
    for alt in _strval(constraint).split("||"):
        ok = True
        for c in re.split(r"[\s,]+", alt.strip()):
            if not c:
                continue
            m = re.match(r"^(>=|<=|!=|=|>|<|~|\^)?\s*(.+)$", c)
            op, ver = m.group(1) or "=", m.group(2)
            wild = re.search(r"[xX*]", ver)
            base = _semver_parts(re.sub(r"\.?[xX*].*$", "", ver) or "0")
            r = _semver_cmp(v, base)
            if op == "=" and wild:
                parts = ver.split(".")
                fixed = [p for p in parts if p not in ("x", "X", "*")]
                good = all(int(fixed[i]) == v[i] for i in range(len(fixed)))
            elif op == "=":
                good = r == 0
            elif op == "!=":
                good = r != 0
            elif op == ">":
                good = r > 0
            elif op == "<":
                good = r < 0
            elif op == ">=":
                good = r >= 0
            elif op == "<=":
                good = r <= 0
            elif op == "~":
                good = r >= 0 and v[0] == base[0] and v[1] == base[1]
            else:  # ^
                good = r >= 0 and v[0] == base[0]
            if not good:
                ok = False
                break
        if ok:
            return True
    return False


def _get_host_by_name(name):
    try:
        return socket.gethostbyname(_strval(name))
    except OSError:
        return ""


EXTRA = {
    "hello": lambda: "Hello!",
    # dicts
    "get": _get, "set": _set, "unset": _unset, "hasKey": _has_key,
    "keys": _keys, "values": _values, "pluck": _pluck, "pick": _pick, "omit": _omit,
    "merge": _merge, "mustMerge": _merge,
    "mergeOverwrite": _merge_overwrite, "mustMergeOverwrite": _merge_overwrite,
    "dig": _dig, "deepCopy": copy.deepcopy, "mustDeepCopy": copy.deepcopy,
    # lists
    "tuple": lambda *a: list(a), "chunk": _chunk, "mustChunk": _chunk,
    "slice": _slice, "mustSlice": _slice, "untilStep": _until_step,
    "all": _all, "any": _any, "deepEqual": _deep_equal,
    # strings
    "abbrevboth": _abbrevboth, "initials": _initials, "swapcase": _swapcase,
    "wrap": lambda n, s: _wrap_with(n, "\n", s), "wrapWith": _wrap_with,
    "splitn": _splitn, "toDecimal": _to_decimal, "shuffle": _shuffle,
    "randAlphaNum": lambda n: _rand(string.ascii_letters + string.digits, n),
    "randAlpha": lambda n: _rand(string.ascii_letters, n),
    "randNumeric": lambda n: _rand(string.digits, n),
    "randAscii": lambda n: _rand("".join(chr(c) for c in range(32, 127)), n),
    "randInt": lambda lo, hi: random.randrange(_toint(lo), _toint(hi))
    if _toint(hi) > _toint(lo) else _toint(lo),
    # math
    "add1f": lambda a: _tofloat(a) + 1,
    "addf": lambda a, *r: sum(_fargs(a, r)),
    "subf": lambda a, *r: _fargs(a, r)[0] - sum(_fargs(a, r)[1:]),
    "divf": _divf, "mulf": _mulf,
    "maxf": lambda a, *r: max(_fargs(a, r)), "minf": lambda a, *r: min(_fargs(a, r)),
    "biggest": lambda a, *r: max([_toint(a)] + [_toint(x) for x in r]),
    "floor": lambda v: float(math.floor(_tofloat(v))),
    "ceil": lambda v: float(math.ceil(_tofloat(v))),
    "round": _round,
    # paths
    "base": lambda s: posixpath.basename(_strval(s).rstrip("/")) or ("/" if _strval(s).startswith("/") else "."),
    "dir": lambda s: posixpath.dirname(_strval(s).rstrip("/") or "/") or ".",
    "clean": lambda s: posixpath.normpath(_strval(s)) if _strval(s) else ".",
    "ext": lambda s: posixpath.splitext(_strval(s))[1],
    "isAbs": lambda s: _strval(s).startswith("/"),
    # encodings
    "b32enc": lambda s: base64.b32encode(_strval(s).encode("utf-8")).decode("ascii"),
    "b32dec": _b32dec,
    # dates
    "now": _now, "date": _date, "htmlDate": lambda t: _date("2006-01-02", t),
    "dateInZone": _date_in_zone, "date_in_zone": _date_in_zone,
    "htmlDateInZone": lambda t, z: _date_in_zone("2006-01-02", t, z),
    "unixEpoch": lambda t: str(int(_to_time(t).timestamp())),
    "toDate": _to_date, "mustToDate": _to_date,
    "duration": _duration, "durationRound": _duration, "ago": _ago,
    "dateModify": _date_modify, "date_modify": _date_modify, "mustDateModify": _date_modify,
    # misc
    "urlParse": _url_parse, "urlJoin": _url_join, "fail": _fail,
    "semver": _semver, "semverCompare": _semver_compare,
    "getHostByName": _get_host_by_name,
    "expandenv": lambda s: os.path.expandvars(_strval(s)),
}
for _p in ("base", "dir", "clean", "ext", "isAbs"):
    EXTRA["os" + _p[0].upper() + _p[1:]] = EXTRA[_p]


def register():
    b = gotemplate.BUILTINS
    for name, fn in EXTRA.items():
        if name not in b:
            b[name] = fn
    # must* variants of functions that exist in non-must form
    for name in list(b):
        must = "must" + name[0].upper() + name[1:]
        if must not in b and name in (
                "toJson", "fromJson", "toPrettyJson", "toRawJson", "compact", "first",
                "rest", "last", "initial", "reverse", "uniq", "without", "has",
                "append", "push", "prepend", "regexMatch", "regexFindAll",
                "regexFind", "regexReplaceAll", "regexReplaceAllLiteral", "regexSplit"):
            b[must] = b[name]
    if "typeIsLike" not in b and "typeOf" in b:
        type_of = b["typeOf"]
        b["typeIsLike"] = lambda t, v: _strval(t).lstrip("*") == type_of(v).lstrip("*")
