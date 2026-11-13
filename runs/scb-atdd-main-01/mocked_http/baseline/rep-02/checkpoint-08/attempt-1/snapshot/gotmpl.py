"""A Python implementation of a large subset of Go's text/template language,
including the standard built-in functions and a selection of sprig functions.

Missing map keys / struct fields are treated as errors (missingkey=error).
"""
import base64
import html as _html  # noqa: F401  (kept for potential use)
import json
import os
import re
import uuid
from decimal import Decimal
from urllib.parse import quote_plus


class TemplateError(Exception):
    pass


MISSING = object()


# ---------------------------------------------------------------------------
# Value model helpers
# ---------------------------------------------------------------------------

class GoStruct(object):
    """A struct-like value: named fields plus optional methods."""

    def __init__(self, typename, fields, methods=None):
        self._typename = typename
        self._fields = dict(fields)
        self._methods = dict(methods or {})

    def go_method(self, name):
        return self._methods.get(name)

    def go_field(self, name):
        if name in self._fields:
            return True, self._fields[name]
        return False, None


def canonical_header_key(k):
    if not k:
        return k
    for ch in k:
        if ch == ' ' or ord(ch) > 127:
            return k
    return '-'.join(p[:1].upper() + p[1:].lower() for p in k.split('-'))


class Header(dict):
    """Mimics Go's http.Header (map[string][]string) with Get/Values methods."""

    def add(self, k, v):
        self.setdefault(canonical_header_key(k), []).append(v)

    def go_method(self, name):
        if name == 'Get':
            def get(key):
                if not isinstance(key, str):
                    raise TemplateError('wrong type for value; expected string; got %s' % gotype(key))
                vals = dict.get(self, canonical_header_key(key))
                return vals[0] if vals else ''
            return get
        if name == 'Values':
            def values(key):
                return list(dict.get(self, canonical_header_key(key)) or [])
            return values
        return None


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def is_num(v):
    return (isinstance(v, (int, float))) and not isinstance(v, bool)


def gotype(v):
    if v is None:
        return '<nil>'
    if isinstance(v, bool):
        return 'bool'
    if isinstance(v, int):
        return 'int'
    if isinstance(v, float):
        return 'float64'
    if isinstance(v, str):
        return 'string'
    if isinstance(v, Header):
        return 'http.Header'
    if isinstance(v, dict):
        return 'map[string]interface {}'
    if isinstance(v, (list, tuple)):
        if v and all(isinstance(x, str) for x in v):
            return '[]string'
        return '[]interface {}'
    if isinstance(v, GoStruct):
        return v._typename
    if callable(v):
        return 'func'
    return type(v).__name__


def truth(v):
    if v is None:
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, (str, list, tuple, dict)):
        return len(v) > 0
    return True


def _float_digits(f):
    """Return (digits, dp) so that |f| = 0.digits * 10**dp, shortest repr."""
    d = Decimal(repr(abs(f)))
    sign, digits, exp = d.as_tuple()
    ds = ''.join(str(x) for x in digits).lstrip('0')
    if not ds:
        return '0', 1
    # value = int(digits) * 10**exp ; strip leading zeros changed nothing in value
    full = ''.join(str(x) for x in digits)
    lead = len(full) - len(full.lstrip('0'))
    ndig = len(full) - lead
    dp = ndig + exp
    ds = ds.rstrip('0') or '0'
    return ds, dp


def fmt_float_g(f, upper=False):
    if f != f:
        return 'NaN'
    if f in (float('inf'), float('-inf')):
        return '+Inf' if f > 0 else '-Inf'
    neg = f < 0 or (f == 0 and str(f).startswith('-'))
    if f == 0:
        return '-0' if neg else '0'
    ds, dp = _float_digits(f)
    x = dp - 1
    eprec = 6  # strconv 'g' shortest: %e when exp < -4 || exp >= 6
    if x < -4 or x >= eprec:
        mant = ds[0] + ('.' + ds[1:] if len(ds) > 1 else '')
        es = '-' if x < 0 else '+'
        ex = abs(x)
        s = '%s%s%s%02d' % (mant, 'E' if upper else 'e', es, ex)
    else:
        if dp <= 0:
            s = '0.' + '0' * (-dp) + ds
        elif dp >= len(ds):
            s = ds + '0' * (dp - len(ds))
        else:
            s = ds[:dp] + '.' + ds[dp:]
    return ('-' if neg else '') + s


def go_fmt(v):
    """fmt %v formatting."""
    if v is None:
        return '<nil>'
    if isinstance(v, bool):
        return 'true' if v else 'false'
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return fmt_float_g(v)
    if isinstance(v, str):
        return v
    if isinstance(v, bytes):
        return v.decode('utf-8', 'replace')
    if isinstance(v, (list, tuple)):
        return '[' + ' '.join(go_fmt(x) for x in v) + ']'
    if isinstance(v, dict):
        items = sorted(v.items(), key=lambda kv: _sort_key(kv[0]))
        return 'map[' + ' '.join('%s:%s' % (go_fmt(k), go_fmt(x)) for k, x in items) + ']'
    if isinstance(v, GoStruct):
        return '{' + ' '.join(go_fmt(x) for x in v._fields.values()) + '}'
    if callable(v):
        return '0x%x' % id(v)
    return str(v)


def _sort_key(k):
    if is_num(k):
        return (0, k, '')
    return (1, 0, str(k))


def go_quote(s):
    out = ['"']
    for ch in s:
        o = ord(ch)
        if ch == '"':
            out.append('\\"')
        elif ch == '\\':
            out.append('\\\\')
        elif ch == '\a':
            out.append('\\a')
        elif ch == '\b':
            out.append('\\b')
        elif ch == '\f':
            out.append('\\f')
        elif ch == '\n':
            out.append('\\n')
        elif ch == '\r':
            out.append('\\r')
        elif ch == '\t':
            out.append('\\t')
        elif ch == '\v':
            out.append('\\v')
        elif o < 0x20 or o == 0x7f:
            out.append('\\x%02x' % o)
        elif not ch.isprintable():
            if o < 0x10000:
                out.append('\\u%04x' % o)
            else:
                out.append('\\U%08x' % o)
        else:
            out.append(ch)
    out.append('"')
    return ''.join(out)


# ---------------------------------------------------------------------------
# printf
# ---------------------------------------------------------------------------

def _bad_verb(verb, a):
    if a is None:
        return '%!' + verb + '(<nil>)'
    return '%!' + verb + '(' + gotype(a) + '=' + go_fmt(a) + ')'


def _pad(s, flags, width, zero_ok=False):
    if not width:
        return s
    w = int(width)
    if len(s) >= w:
        return s
    if '-' in flags:
        return s + ' ' * (w - len(s))
    if '0' in flags and zero_ok:
        sign = ''
        if s and s[0] in '+-':
            sign, s = s[0], s[1:]
        return sign + '0' * (w - len(s) - len(sign)) + s
    return ' ' * (w - len(s)) + s


def _fmt_one(verb, flags, width, prec, a):
    if verb == 'T':
        return _pad(gotype(a) if a is not None else '<nil>', flags, width)
    if verb == 'v':
        if '#' in flags:
            if isinstance(a, str):
                return _pad(go_quote(a), flags, width)
            if a is None:
                return _pad('<nil>', flags, width)
        if isinstance(a, float):
            if prec is not None:
                s = '%.*g' % (int(prec or 0), a)
            else:
                s = fmt_float_g(a)
            if '+' in flags and not s.startswith('-'):
                s = '+' + s
            return _pad(s, flags, width, True)
        if is_int(a):
            s = str(a)
            if '+' in flags and a >= 0:
                s = '+' + s
            return _pad(s, flags, width, True)
        return _pad(go_fmt(a), flags, width)
    if verb == 's':
        if isinstance(a, str):
            s = a
        elif isinstance(a, (list, tuple, dict, bytes)) or isinstance(a, GoStruct):
            s = go_fmt(a)
        else:
            return _bad_verb(verb, a)
        if prec is not None:
            s = s[:int(prec or 0)]
        return _pad(s, flags, width)
    if verb == 'q':
        if isinstance(a, str):
            return _pad(go_quote(a), flags, width)
        if is_int(a):
            return _pad("'" + chr(a) + "'", flags, width)
        return _bad_verb(verb, a)
    if verb in 'dboOxXcU':
        if is_int(a):
            if verb == 'c':
                return _pad(chr(a), flags, width)
            if verb == 'U':
                return _pad('U+%04X' % a, flags, width)
            pyverb = {'d': 'd', 'o': 'o', 'O': 'o', 'x': 'x', 'X': 'X', 'b': 'b'}[verb]
            if verb == 'b':
                s = format(a, 'b')
                if '+' in flags and a >= 0:
                    s = '+' + s
                return _pad(s, flags, width, True)
            spec = '%' + ''.join(f for f in flags if f in '+- 0#') + (width or '')
            if prec is not None:
                spec += '.' + (prec or '0')
            s = (spec + pyverb) % a
            if verb == 'O':
                s = s.replace('0o', '').replace('o', '')
                s = ('-0o' + s[1:]) if s.startswith('-') else '0o' + s
            return s
        if isinstance(a, str) and verb in 'xX':
            s = a.encode('utf-8').hex()
            if verb == 'X':
                s = s.upper()
            return _pad(s, flags, width)
        return _bad_verb(verb, a)
    if verb in 'eEfFgG':
        if isinstance(a, float):
            if verb in 'gG' and prec is None:
                s = fmt_float_g(a, upper=(verb == 'G'))
                if '+' in flags and not s.startswith('-'):
                    s = '+' + s
                return _pad(s, flags, width, True)
            spec = '%' + ''.join(f for f in flags if f in '+- 0#') + (width or '')
            if prec is not None:
                spec += '.' + (prec or '0')
            return (spec + verb) % a
        return _bad_verb(verb, a)
    if verb == 't':
        if isinstance(a, bool):
            return _pad('true' if a else 'false', flags, width)
        return _bad_verb(verb, a)
    return _bad_verb(verb, a)


def go_sprintf(fmt, *args):
    if not isinstance(fmt, str):
        raise TemplateError('wrong type for value; expected string; got %s' % gotype(fmt))
    out = []
    i = 0
    ai = 0
    n = len(fmt)
    args = list(args)
    while i < n:
        c = fmt[i]
        if c != '%':
            out.append(c)
            i += 1
            continue
        i += 1
        if i >= n:
            out.append('%!(NOVERB)')
            break
        flags = ''
        while i < n and fmt[i] in '+-# 0':
            flags += fmt[i]
            i += 1
        width = ''
        if i < n and fmt[i] == '*':
            i += 1
            if ai < len(args) and is_int(args[ai]):
                w = args[ai]
                ai += 1
                if w < 0:
                    flags += '-'
                    w = -w
                width = str(w)
            else:
                out.append('%!(BADWIDTH)')
                ai += 1
        else:
            while i < n and fmt[i].isdigit():
                width += fmt[i]
                i += 1
        prec = None
        if i < n and fmt[i] == '.':
            i += 1
            prec = ''
            if i < n and fmt[i] == '*':
                i += 1
                if ai < len(args) and is_int(args[ai]):
                    prec = str(max(args[ai], 0))
                    ai += 1
                else:
                    out.append('%!(BADPREC)')
                    ai += 1
            else:
                while i < n and fmt[i].isdigit():
                    prec += fmt[i]
                    i += 1
        if i >= n:
            out.append('%!(NOVERB)')
            break
        verb = fmt[i]
        i += 1
        if verb == '%':
            out.append('%')
            continue
        if ai >= len(args):
            out.append('%!' + verb + '(MISSING)')
            continue
        a = args[ai]
        ai += 1
        out.append(_fmt_one(verb, flags, width, prec, a))
    if ai < len(args):
        extra = []
        for a in args[ai:]:
            if a is None:
                extra.append('<nil>')
            else:
                extra.append(gotype(a) + '=' + go_fmt(a))
        out.append('%!(EXTRA ' + ', '.join(extra) + ')')
    return ''.join(out)


def go_sprint(*args):
    out = []
    for i, a in enumerate(args):
        if i > 0 and not isinstance(a, str) and not isinstance(args[i - 1], str):
            out.append(' ')
        out.append(go_fmt(a))
    return ''.join(out)


def go_sprintln(*args):
    return ' '.join(go_fmt(a) for a in args) + '\n'


# ---------------------------------------------------------------------------
# Built-in functions
# ---------------------------------------------------------------------------

def _basic_kind(v):
    if v is None:
        return 'nil'
    if isinstance(v, bool):
        return 'bool'
    if isinstance(v, int):
        return 'int'
    if isinstance(v, float):
        return 'float'
    if isinstance(v, str):
        return 'string'
    return None


def _eq2(a, b):
    ka, kb = _basic_kind(a), _basic_kind(b)
    if ka is None or kb is None:
        if ka == 'nil' or kb == 'nil':
            return a is b
        raise TemplateError('incompatible types for comparison')
    if ka != kb:
        if ka == 'nil' or kb == 'nil':
            return False
        raise TemplateError('incompatible types for comparison')
    return a == b


def fn_eq(arg1=MISSING, *args):
    if arg1 is MISSING or not args:
        raise TemplateError('missing argument for comparison')
    for b in args:
        if _eq2(arg1, b):
            return True
    return False


def fn_ne(a, b):
    return not _eq2(a, b)


def _lt(a, b):
    ka, kb = _basic_kind(a), _basic_kind(b)
    if ka not in ('int', 'float', 'string') or kb not in ('int', 'float', 'string'):
        raise TemplateError('invalid type for comparison')
    if ka != kb:
        raise TemplateError('incompatible types for comparison')
    return a < b


def fn_lt(a, b):
    return _lt(a, b)


def fn_le(a, b):
    return _lt(a, b) or _eq2(a, b)


def fn_gt(a, b):
    return not (_lt(a, b) or _eq2(a, b))


def fn_ge(a, b):
    return not _lt(a, b)


def fn_not(a):
    return not truth(a)


def fn_len(v):
    if v is None:
        raise TemplateError('len of nil pointer')
    if isinstance(v, str):
        return len(v.encode('utf-8'))
    if isinstance(v, (list, tuple, dict, bytes)):
        return len(v)
    raise TemplateError('len of type %s' % gotype(v))


def _index_int(i, length=None):
    if not is_int(i):
        raise TemplateError('cannot index slice/array with type %s' % gotype(i))
    if i < 0 or (length is not None and i >= length):
        raise TemplateError('index out of range: %d' % i)
    return i


def fn_index(item, *indices):
    v = item
    for idx in indices:
        if v is None:
            raise TemplateError('index of untyped nil')
        if isinstance(v, (list, tuple)):
            v = v[_index_int(idx, len(v))]
        elif isinstance(v, str):
            b = v.encode('utf-8')
            v = b[_index_int(idx, len(b))]
        elif isinstance(v, Header):
            v = dict.get(v, idx, [])
        elif isinstance(v, dict):
            v = v.get(idx)
        else:
            raise TemplateError("can't index item of type %s" % gotype(v))
    return v


def fn_slice(item, *indices):
    if isinstance(item, str):
        seq = item.encode('utf-8')
    elif isinstance(item, (list, tuple)):
        seq = list(item)
    else:
        raise TemplateError("can't slice item of type %s" % gotype(item))
    if len(indices) > 3:
        raise TemplateError('too many slice indexes: %d' % len(indices))
    idx = [_index_int(i, len(seq) + 1) for i in indices]
    start = idx[0] if len(idx) > 0 else 0
    end = idx[1] if len(idx) > 1 else len(seq)
    if start > end:
        raise TemplateError('invalid slice index: %d > %d' % (start, end))
    r = seq[start:end]
    if isinstance(item, str):
        return r.decode('utf-8', 'replace')
    return r


def _eval_args_str(args):
    if len(args) == 1 and isinstance(args[0], str):
        return args[0]
    return go_sprint(*args)


def fn_html(*args):
    s = _eval_args_str(args)
    return (s.replace('&', '&amp;').replace("'", '&#39;').replace('<', '&lt;')
            .replace('>', '&gt;').replace('"', '&#34;').replace('\x00', '�'))


def fn_js(*args):
    s = _eval_args_str(args)
    out = []
    for ch in s:
        if ch == '\\':
            out.append('\\\\')
        elif ch == "'":
            out.append("\\'")
        elif ch == '"':
            out.append('\\"')
        elif ch == '<':
            out.append('\\u003C')
        elif ch == '>':
            out.append('\\u003E')
        elif ch == '&':
            out.append('\\u0026')
        elif ch == '=':
            out.append('\\u003D')
        elif ord(ch) < 0x20 or not ch.isprintable():
            out.append('\\u%04X' % ord(ch))
        else:
            out.append(ch)
    return ''.join(out)


def fn_urlquery(*args):
    return quote_plus(_eval_args_str(args), safe='')


def fn_call(fn=MISSING, *args):
    if fn is MISSING:
        raise TemplateError('wrong number of args for call: want at least 1 got 0')
    if fn is None:
        raise TemplateError('call of nil')
    if not callable(fn):
        raise TemplateError('non-function of type %s' % gotype(fn))
    return fn(*args)


# ---------------------------------------------------------------------------
# sprig functions
# ---------------------------------------------------------------------------

def _need_str(v):
    if not isinstance(v, str):
        raise TemplateError('wrong type for value; expected string; got %s' % gotype(v))
    return v


def _need_int(v):
    if not is_int(v):
        raise TemplateError('wrong type for value; expected int; got %s' % gotype(v))
    return v


def strval(v):
    if isinstance(v, str):
        return v
    if isinstance(v, bytes):
        return v.decode('utf-8', 'replace')
    return go_fmt(v)


def to_int64(v):
    if v is None:
        return 0
    if isinstance(v, bool):
        return 1 if v else 0
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v)
    if isinstance(v, str):
        s = v.strip()
        if re.match(r'^[+-]?\d+\.0*$', s):
            s = s.split('.')[0]
        try:
            return int(s, 0)
        except ValueError:
            try:
                return int(s, 10)
            except ValueError:
                return 0
    return 0


def to_float64(v):
    if v is None:
        return 0.0
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        try:
            return float(v)
        except ValueError:
            return 0.0
    return 0.0


def empty(v):
    return not truth(v) if not isinstance(v, GoStruct) else False


def strslice(v):
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return [strval(x) for x in v if x is not None]
    return [strval(v)]


def go_title(s):
    out = []
    prev_sep = True
    for ch in s:
        if prev_sep:
            out.append(ch.upper())
        else:
            out.append(ch)
        if ch.isalnum() or ch == '_':
            prev_sep = False
        elif ord(ch) < 128:
            prev_sep = True
        else:
            prev_sep = ch.isspace()
    return ''.join(out)


def go_split(sep, s):
    if sep == '':
        return list(s)
    return s.split(sep)


def _gdiv(a, b):
    if b == 0:
        raise TemplateError('runtime error: integer divide by zero')
    q = abs(a) // abs(b)
    return q if (a >= 0) == (b >= 0) else -q


def _gmod(a, b):
    if b == 0:
        raise TemplateError('runtime error: integer divide by zero')
    return a - b * _gdiv(a, b)


def _b64dec(s):
    _need_str(s)
    try:
        return base64.b64decode(s.encode('utf-8'), validate=True).decode('utf-8', 'replace')
    except Exception:
        return 'illegal base64 data at input byte %d' % _b64_bad_index(s)


def _b64_bad_index(s):
    alphabet = set('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/')
    for i, ch in enumerate(s):
        if ch not in alphabet:
            if ch == '=':
                return i
            return i
    return len(s) - (len(s) % 4)


def _ternary(vt, vf, cond):
    if not isinstance(cond, bool):
        raise TemplateError('wrong type for value; expected bool; got %s' % gotype(cond))
    return vt if cond else vf


def _coalesce(*v):
    for x in v:
        if not empty(x):
            return x
    return None


def _default(d, *given):
    if not given or empty(given[0]):
        return d
    return given[0]


def _max(a, *i):
    m = to_int64(a)
    for x in i:
        m = max(m, to_int64(x))
    return m


def _min(a, *i):
    m = to_int64(a)
    for x in i:
        m = min(m, to_int64(x))
    return m


def _dict(*kv):
    d = {}
    for i in range(0, len(kv), 2):
        k = strval(kv[i])
        d[k] = kv[i + 1] if i + 1 < len(kv) else ''
    return d


def _to_json(v):
    def conv(x):
        if isinstance(x, GoStruct):
            return {k: conv(y) for k, y in x._fields.items()}
        if isinstance(x, dict):
            return {strval(k): conv(y) for k, y in x.items()}
        if isinstance(x, (list, tuple)):
            return [conv(y) for y in x]
        return x
    try:
        return json.dumps(conv(v), separators=(',', ':'), ensure_ascii=False)
    except Exception:
        return ''


def _regex_match(regex, s):
    return re.search(_need_str(regex), _need_str(s)) is not None


FUNCS = {
    # builtins
    'and': None, 'or': None,  # handled specially (short-circuit)
    'not': fn_not,
    'eq': fn_eq, 'ne': fn_ne, 'lt': fn_lt, 'le': fn_le, 'gt': fn_gt, 'ge': fn_ge,
    'print': go_sprint, 'printf': go_sprintf, 'println': go_sprintln,
    'html': fn_html, 'js': fn_js, 'urlquery': fn_urlquery,
    'len': fn_len, 'index': fn_index, 'slice': fn_slice, 'call': fn_call,
    # sprig strings
    'contains': lambda substr, s: _need_str(substr) in _need_str(s),
    'hasPrefix': lambda p, s: _need_str(s).startswith(_need_str(p)),
    'hasSuffix': lambda p, s: _need_str(s).endswith(_need_str(p)),
    'replace': lambda old, new, src: _need_str(src).replace(_need_str(old), _need_str(new)),
    'trim': lambda s: _need_str(s).strip(' \t\n\r\v\f\u0085 '),
    'trimAll': lambda c, s: _need_str(s).strip(_need_str(c)),
    'trimPrefix': lambda p, s: _need_str(s)[len(p):] if _need_str(s).startswith(_need_str(p)) else s,
    'trimSuffix': lambda p, s: (_need_str(s)[:len(s) - len(p)] if p and _need_str(s).endswith(_need_str(p)) else s),
    'upper': lambda s: _need_str(s).upper(),
    'lower': lambda s: _need_str(s).lower(),
    'title': lambda s: go_title(_need_str(s)),
    'split': lambda sep, s: {'_%d' % i: p for i, p in enumerate(go_split(_need_str(sep), _need_str(s)))},
    'splitList': lambda sep, s: go_split(_need_str(sep), _need_str(s)),
    'join': lambda sep, v: _need_str(sep).join(strslice(v)),
    'repeat': lambda count, s: _need_str(s) * max(_need_int(count), 0) if _need_int(count) >= 0 else (_ for _ in ()).throw(TemplateError('strings: negative Repeat count')),
    'nospace': lambda s: ''.join(ch for ch in _need_str(s) if not ch.isspace()),
    'toString': strval,
    'quote': lambda *s: ' '.join(go_quote(strval(x)) for x in s if x is not None),
    'squote': lambda *s: ' '.join("'" + strval(x) + "'" for x in s if x is not None),
    'regexMatch': _regex_match,
    # defaults
    'default': _default,
    'empty': empty,
    'coalesce': _coalesce,
    'ternary': _ternary,
    # encoding
    'b64enc': lambda s: base64.b64encode(_need_str(s).encode('utf-8')).decode('ascii'),
    'b64dec': _b64dec,
    'toJson': _to_json,
    # env
    'env': lambda k: os.environ.get(_need_str(k), ''),
    # math
    'add': lambda *a: sum(to_int64(x) for x in a),
    'add1': lambda a: to_int64(a) + 1,
    'sub': lambda a, b: to_int64(a) - to_int64(b),
    'mul': lambda a, *v: _mul(a, *v),
    'div': lambda a, b: _gdiv(to_int64(a), to_int64(b)),
    'mod': lambda a, b: _gmod(to_int64(a), to_int64(b)),
    'max': _max,
    'min': _min,
    'int': to_int64,
    'int64': to_int64,
    'atoi': lambda s: to_int64(s) if re.match(r'^\s*[+-]?\d+\s*$', _need_str(s) or '') else 0,
    'float64': to_float64,
    # collections
    'list': lambda *v: list(v),
    'dict': _dict,
    'hasKey': lambda d, k: k in d,
    'keys': lambda *ds: [k for d in ds for k in d],
    'first': lambda l: l[0] if l else None,
    'last': lambda l: l[-1] if l else None,
    # uuid
    'uuidv4': lambda: str(uuid.uuid4()),
}


def _mul(a, *v):
    r = to_int64(a)
    for x in v:
        r *= to_int64(x)
    return r


# ---------------------------------------------------------------------------
# Lexer
# ---------------------------------------------------------------------------

(T_TEXT, T_LEFT, T_RIGHT, T_SPACE, T_FIELD, T_IDENT, T_VAR, T_STRING, T_CHAR,
 T_NUMBER, T_BOOL, T_NIL, T_DOT, T_PIPE, T_LPAREN, T_RPAREN, T_DECLARE,
 T_ASSIGN, T_COMMA, T_KEYWORD, T_EOF) = range(21)

KEYWORDS = {'block', 'break', 'continue', 'define', 'else', 'end', 'if',
            'range', 'template', 'with'}
WS = ' \t\r\n'


class Tok(object):
    __slots__ = ('typ', 'val', 'extra')

    def __init__(self, typ, val=None, extra=None):
        self.typ = typ
        self.val = val
        self.extra = extra

    def __repr__(self):
        return 'Tok(%r,%r)' % (self.typ, self.val)


def _is_alnum(ch):
    return ch == '_' or ch.isalnum()


_ESCAPES = {'a': '\a', 'b': '\b', 'f': '\f', 'n': '\n', 'r': '\r', 't': '\t',
            'v': '\v', '\\': '\\', "'": "'", '"': '"'}


def _unquote(body, quote):
    out = []
    i = 0
    n = len(body)
    while i < n:
        ch = body[i]
        if ch != '\\':
            out.append(ch)
            i += 1
            continue
        i += 1
        if i >= n:
            raise TemplateError('invalid syntax')
        e = body[i]
        if e in _ESCAPES:
            if (e == "'" and quote == '"') or (e == '"' and quote == "'"):
                raise TemplateError('invalid syntax')
            out.append(_ESCAPES[e])
            i += 1
        elif e == 'x':
            out.append(chr(int(body[i + 1:i + 3], 16)))
            i += 3
        elif e == 'u':
            out.append(chr(int(body[i + 1:i + 5], 16)))
            i += 5
        elif e == 'U':
            out.append(chr(int(body[i + 1:i + 9], 16)))
            i += 9
        elif e in '01234567':
            out.append(chr(int(body[i:i + 3], 8)))
            i += 3
        else:
            raise TemplateError('invalid syntax')
    return ''.join(out)


def _parse_number(text):
    s = text.replace('_', '')
    low = s.lower()
    is_hex = low.lstrip('+-').startswith('0x')
    if low.endswith('i') and not is_hex:
        raise TemplateError('complex numbers not supported: %s' % text)
    if (not is_hex and any(c in low for c in '.e')) or (is_hex and 'p' in low):
        try:
            return float.fromhex(s) if is_hex else float(s)
        except ValueError:
            raise TemplateError('illegal number syntax: %q' % text)
    try:
        body = low.lstrip('+-')
        sign = -1 if low.startswith('-') else 1
        if len(body) > 1 and body[0] == '0' and body[1].isdigit():
            return sign * int(body, 8)
        return sign * int(body, 0)
    except ValueError:
        raise TemplateError('illegal number syntax: %s' % text)


def lex(src):
    toks = []
    pos = 0
    n = len(src)
    trim_next = False
    while True:
        i = src.find('{{', pos)
        text = src[pos:] if i < 0 else src[pos:i]
        if trim_next:
            text = text.lstrip(WS)
        trim_next = False
        if i < 0:
            if text:
                toks.append(Tok(T_TEXT, text))
            break
        p = i + 2
        if p + 1 < n and src[p] == '-' and src[p + 1] in WS:
            text = text.rstrip(WS)
            p += 2
        if text:
            toks.append(Tok(T_TEXT, text))
        if src.startswith('/*', p):
            e = src.find('*/', p + 2)
            if e < 0:
                raise TemplateError('unclosed comment')
            e += 2
            if e + 3 < n + 1 and src[e:e + 1] in (' ', '\t', '\r', '\n') and src.startswith('-}}', e + 1):
                trim_next = True
                pos = e + 4
            elif src.startswith('}}', e):
                pos = e + 2
            else:
                raise TemplateError('comment ends before closing delimiter')
            continue
        toks.append(Tok(T_LEFT))
        pos, trim_next = _lex_action(src, p, toks)
    toks.append(Tok(T_EOF))
    return toks


def _lex_action(src, p, toks):
    n = len(src)
    depth = 0
    while True:
        if p >= n:
            raise TemplateError('unclosed action')
        c = src[p]
        if c in WS:
            q = p
            while q < n and src[q] in WS:
                q += 1
            if src.startswith('-}}', q):
                if depth:
                    raise TemplateError('unclosed left paren')
                toks.append(Tok(T_RIGHT))
                return q + 3, True
            toks.append(Tok(T_SPACE))
            p = q
            continue
        if src.startswith('}}', p):
            if depth:
                raise TemplateError('unclosed left paren')
            toks.append(Tok(T_RIGHT))
            return p + 2, False
        if c == '|':
            toks.append(Tok(T_PIPE))
            p += 1
        elif c == '(':
            depth += 1
            toks.append(Tok(T_LPAREN))
            p += 1
        elif c == ')':
            depth -= 1
            if depth < 0:
                raise TemplateError('unexpected right paren')
            toks.append(Tok(T_RPAREN))
            p += 1
        elif c == ',':
            toks.append(Tok(T_COMMA))
            p += 1
        elif src.startswith(':=', p):
            toks.append(Tok(T_DECLARE))
            p += 2
        elif c == '=':
            toks.append(Tok(T_ASSIGN))
            p += 1
        elif c == '"':
            q = p + 1
            while True:
                if q >= n:
                    raise TemplateError('unterminated quoted string')
                if src[q] == '\\':
                    q += 2
                    continue
                if src[q] == '"':
                    break
                q += 1
            toks.append(Tok(T_STRING, _unquote(src[p + 1:q], '"')))
            p = q + 1
        elif c == '`':
            q = src.find('`', p + 1)
            if q < 0:
                raise TemplateError('unterminated raw quoted string')
            toks.append(Tok(T_STRING, src[p + 1:q]))
            p = q + 1
        elif c == "'":
            q = p + 1
            while True:
                if q >= n:
                    raise TemplateError('unterminated character constant')
                if src[q] == '\\':
                    q += 2
                    continue
                if src[q] == "'":
                    break
                q += 1
            s = _unquote(src[p + 1:q], "'")
            if len(s) != 1:
                raise TemplateError('malformed character constant')
            toks.append(Tok(T_CHAR, ord(s)))
            p = q + 1
        elif c == '$':
            q = p + 1
            while q < n and _is_alnum(src[q]):
                q += 1
            toks.append(Tok(T_VAR, src[p:q]))
            p = q
        elif c == '.' and not (p + 1 < n and src[p + 1].isdigit()):
            if p + 1 < n and _is_alnum(src[p + 1]):
                q = p + 1
                while q < n and _is_alnum(src[q]):
                    q += 1
                toks.append(Tok(T_FIELD, src[p + 1:q]))
                p = q
            else:
                toks.append(Tok(T_DOT))
                p += 1
        elif c.isdigit() or c == '.' or (c in '+-' and p + 1 < n and (src[p + 1].isdigit() or src[p + 1] == '.')):
            m = re.compile(r'[+-]?(0[xX][0-9a-fA-F_]*(\.[0-9a-fA-F_]*)?([pP][+-]?[0-9_]+)?'
                           r'|0[oObB][0-7_]+|[0-9_]*(\.[0-9_]*)?([eE][+-]?[0-9_]+)?)i?').match(src, p)
            text = m.group(0)
            q = m.end()
            if not text or (q < n and _is_alnum(src[q])):
                raise TemplateError('bad number syntax: %q' % src[p:q + 1])
            toks.append(Tok(T_NUMBER, _parse_number(text)))
            p = q
        elif c.isalpha() or c == '_':
            q = p
            while q < n and _is_alnum(src[q]):
                q += 1
            word = src[p:q]
            if word in KEYWORDS:
                toks.append(Tok(T_KEYWORD, word))
            elif word in ('true', 'false'):
                toks.append(Tok(T_BOOL, word == 'true'))
            elif word == 'nil':
                toks.append(Tok(T_NIL))
            else:
                toks.append(Tok(T_IDENT, word))
            p = q
        else:
            raise TemplateError('unrecognized character in action: %r' % c)


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

class Node(object):
    pass


class ListNode(Node):
    def __init__(self, nodes):
        self.nodes = nodes


class TextNode(Node):
    def __init__(self, text):
        self.text = text


class ActionNode(Node):
    def __init__(self, pipe):
        self.pipe = pipe


class PipeNode(Node):
    def __init__(self, decl, is_assign, cmds):
        self.decl = decl
        self.is_assign = is_assign
        self.cmds = cmds


class CommandNode(Node):
    def __init__(self, args):
        self.args = args


class FieldNode(Node):
    def __init__(self, idents):
        self.idents = idents


class VariableNode(Node):
    def __init__(self, idents):
        self.idents = idents


class ChainNode(Node):
    def __init__(self, node, fields):
        self.node = node
        self.fields = fields


class IdentNode(Node):
    def __init__(self, name):
        self.name = name


class DotNode(Node):
    pass


class NilNode(Node):
    pass


class ConstNode(Node):
    def __init__(self, value):
        self.value = value


class ControlNode(Node):
    def __init__(self, kind, pipe, lst, else_list):
        self.kind = kind
        self.pipe = pipe
        self.list = lst
        self.else_list = else_list


class TemplateNode(Node):
    def __init__(self, name, pipe):
        self.name = name
        self.pipe = pipe


class BreakNode(Node):
    pass


class ContinueNode(Node):
    pass


_END = object()
_ELSE = object()


class Parser(object):
    def __init__(self, toks, funcs):
        self.toks = toks
        self.i = 0
        self.funcs = funcs
        self.vars = ['$']
        self.range_depth = 0
        self.defines = {}

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def backup(self):
        self.i -= 1

    def peek(self):
        return self.toks[self.i]

    def next_ns(self):
        t = self.next()
        while t.typ == T_SPACE:
            t = self.next()
        return t

    def peek_ns(self):
        t = self.next_ns()
        self.backup()
        return t

    def expect(self, typ, ctx):
        t = self.next_ns()
        if t.typ != typ:
            raise TemplateError('unexpected token in %s' % ctx)
        return t

    def parse(self):
        nodes, marker = self.parse_list(top=True)
        return ListNode(nodes)

    def parse_list(self, top=False):
        nodes = []
        while True:
            t = self.peek()
            if t.typ == T_EOF:
                if top:
                    return nodes, None
                raise TemplateError('unexpected EOF')
            self.next()
            if t.typ == T_TEXT:
                nodes.append(TextNode(t.val))
            elif t.typ == T_LEFT:
                r = self.action(top)
                if r is _END or r is _ELSE:
                    if top:
                        raise TemplateError('unexpected {{%s}}' % ('end' if r is _END else 'else'))
                    return nodes, r
                if r is not None:
                    nodes.append(r)
            else:
                raise TemplateError('unexpected token')

    def action(self, top):
        t = self.next_ns()
        if t.typ == T_KEYWORD:
            kw = t.val
            if kw == 'end':
                self.expect(T_RIGHT, 'end')
                return _END
            if kw == 'else':
                return _ELSE
            if kw in ('if', 'with', 'range'):
                return self.parse_control(kw)
            if kw in ('break', 'continue'):
                if self.range_depth <= 0:
                    raise TemplateError('{{%s}} outside {{range}}' % kw)
                self.expect(T_RIGHT, kw)
                return BreakNode() if kw == 'break' else ContinueNode()
            if kw == 'define':
                if not top:
                    raise TemplateError('unexpected define')
                name = self.expect(T_STRING, 'define clause').val
                self.expect(T_RIGHT, 'define clause')
                saved = self.vars
                self.vars = ['$']
                lst, marker = self.parse_list()
                if marker is not _END:
                    raise TemplateError('unexpected {{else}} in define')
                self.vars = saved
                self.defines[name] = ListNode(lst)
                return None
            if kw in ('template', 'block'):
                name = self.expect(T_STRING, kw + ' clause').val
                if self.peek_ns().typ == T_RIGHT:
                    self.next_ns()
                    pipe = None
                else:
                    pipe = self.pipeline(kw, T_RIGHT)
                if kw == 'block':
                    saved = self.vars
                    self.vars = ['$']
                    lst, marker = self.parse_list()
                    if marker is not _END:
                        raise TemplateError('unexpected {{else}} in block')
                    self.vars = saved
                    self.defines[name] = ListNode(lst)
                return TemplateNode(name, pipe)
        self.backup()
        return ActionNode(self.pipeline('command', T_RIGHT))

    def parse_control(self, kind):
        mark = len(self.vars)
        pipe = self.pipeline(kind, T_RIGHT)
        if kind == 'range':
            self.range_depth += 1
        lst, marker = self.parse_list()
        if kind == 'range':
            self.range_depth -= 1
        else_list = None
        if marker is _ELSE:
            t = self.peek_ns()
            if kind in ('if', 'with') and t.typ == T_KEYWORD and t.val == kind:
                self.next_ns()
                else_list = ListNode([self.parse_control(kind)])
            else:
                self.expect(T_RIGHT, 'else')
                el, m2 = self.parse_list()
                if m2 is not _END:
                    raise TemplateError('expected end; found else')
                else_list = ListNode(el)
        self.vars = self.vars[:mark]
        return ControlNode(kind, pipe, ListNode(lst), else_list)

    def pipeline(self, context, end):
        decl = []
        is_assign = False
        t = self.peek_ns()
        if t.typ == T_VAR:
            save = self.i
            self.next_ns()
            nxt = self.peek_ns()
            if nxt.typ in (T_DECLARE, T_ASSIGN):
                self.next_ns()
                is_assign = nxt.typ == T_ASSIGN
                decl = [t.val]
            elif nxt.typ == T_COMMA and context == 'range':
                self.next_ns()
                t2 = self.next_ns()
                if t2.typ != T_VAR:
                    raise TemplateError('range can only initialize variables')
                op = self.next_ns()
                if op.typ not in (T_DECLARE, T_ASSIGN):
                    raise TemplateError('expected := or = in range')
                is_assign = op.typ == T_ASSIGN
                decl = [t.val, t2.val]
            else:
                self.i = save
            for v in decl:
                if is_assign:
                    if v not in self.vars:
                        raise TemplateError('undefined variable "%s"' % v)
                else:
                    self.vars.append(v)
        cmds = []
        while True:
            t = self.next_ns()
            if t.typ == end:
                if not cmds:
                    raise TemplateError('missing value for %s' % context)
                break
            if t.typ in (T_BOOL, T_CHAR, T_DOT, T_FIELD, T_IDENT, T_NUMBER, T_NIL,
                         T_STRING, T_VAR, T_LPAREN):
                self.backup()
                cmds.append(self.command())
            else:
                raise TemplateError('unexpected token in %s' % context)
        for i, c in enumerate(cmds[1:]):
            a0 = c.args[0]
            if isinstance(a0, (ConstNode, DotNode, NilNode)):
                raise TemplateError('non executable command in pipeline stage %d' % (i + 2))
        return PipeNode(decl, is_assign, cmds)

    def command(self):
        args = []
        while True:
            self.peek_ns()
            op = self.operand()
            if op is not None:
                args.append(op)
            t = self.next()
            if t.typ == T_SPACE:
                continue
            if t.typ in (T_RIGHT, T_RPAREN):
                self.backup()
                break
            if t.typ == T_PIPE:
                break
            raise TemplateError('unexpected token in operand')
        if not args:
            raise TemplateError('empty command')
        return CommandNode(args)

    def operand(self):
        node = self.term()
        if node is None:
            return None
        if self.peek().typ == T_FIELD:
            fields = []
            while self.peek().typ == T_FIELD:
                fields.append(self.next().val)
            if isinstance(node, FieldNode):
                node = FieldNode(node.idents + fields)
            elif isinstance(node, VariableNode):
                node = VariableNode(node.idents + fields)
            elif isinstance(node, (ConstNode, NilNode, DotNode)):
                raise TemplateError('unexpected . after term')
            else:
                node = ChainNode(node, fields)
        return node

    def term(self):
        t = self.next_ns()
        if t.typ == T_IDENT:
            if t.val not in self.funcs:
                raise TemplateError('function "%s" not defined' % t.val)
            return IdentNode(t.val)
        if t.typ == T_DOT:
            return DotNode()
        if t.typ == T_NIL:
            return NilNode()
        if t.typ == T_VAR:
            if t.val not in self.vars:
                raise TemplateError('undefined variable "%s"' % t.val)
            return VariableNode([t.val])
        if t.typ == T_FIELD:
            return FieldNode([t.val])
        if t.typ in (T_BOOL, T_NUMBER, T_CHAR, T_STRING):
            return ConstNode(t.val)
        if t.typ == T_LPAREN:
            return self.pipeline('parenthesized pipeline', T_RPAREN)
        self.backup()
        return None


# ---------------------------------------------------------------------------
# Executor
# ---------------------------------------------------------------------------

class _Break(Exception):
    pass


class _Continue(Exception):
    pass


class Template(object):
    def __init__(self, src, funcs=None):
        self.funcs = funcs or FUNCS
        p = Parser(lex(src), self.funcs)
        self.tree = p.parse()
        self.defines = p.defines

    def execute(self, data):
        st = _State(self, data)
        st.walk(data, self.tree)
        return ''.join(st.out)


class _State(object):
    def __init__(self, tmpl, data):
        self.tmpl = tmpl
        self.funcs = tmpl.funcs
        self.vars = [['$', data]]
        self.out = []
        self.depth = 0

    # variables
    def push(self, name, value):
        self.vars.append([name, value])

    def set_var(self, name, value):
        for i in range(len(self.vars) - 1, -1, -1):
            if self.vars[i][0] == name:
                self.vars[i][1] = value
                return
        raise TemplateError('undefined variable: %s' % name)

    def lookup(self, name):
        for i in range(len(self.vars) - 1, -1, -1):
            if self.vars[i][0] == name:
                return self.vars[i][1]
        raise TemplateError('undefined variable: %s' % name)

    def walk(self, dot, node):
        if isinstance(node, ListNode):
            for n in node.nodes:
                self.walk(dot, n)
        elif isinstance(node, TextNode):
            self.out.append(node.text)
        elif isinstance(node, ActionNode):
            val = self.eval_pipeline(dot, node.pipe)
            if not node.pipe.decl:
                self.out.append('<no value>' if val is None else go_fmt(val))
        elif isinstance(node, ControlNode):
            mark = len(self.vars)
            try:
                if node.kind == 'range':
                    self.walk_range(dot, node)
                else:
                    val = self.eval_pipeline(dot, node.pipe)
                    if truth(val):
                        self.walk(val if node.kind == 'with' else dot, node.list)
                    elif node.else_list is not None:
                        self.walk(dot, node.else_list)
            finally:
                del self.vars[mark:]
        elif isinstance(node, TemplateNode):
            t = self.tmpl.defines.get(node.name)
            if t is None:
                t = named_tree(node.name)
            if t is None:
                raise TemplateError('no such template "%s"' % node.name)
            newdot = self.eval_pipeline(dot, node.pipe) if node.pipe else None
            self.depth += 1
            if self.depth > 1000:
                raise TemplateError('exceeded maximum template depth')
            saved = self.vars
            self.vars = [['$', newdot]]
            try:
                self.walk(newdot, t)
            finally:
                self.vars = saved
                self.depth -= 1
        elif isinstance(node, BreakNode):
            raise _Break()
        elif isinstance(node, ContinueNode):
            raise _Continue()
        else:
            raise TemplateError('unknown node')

    def walk_range(self, dot, node):
        pipe = node.pipe
        val = MISSING
        for cmd in pipe.cmds:
            val = self.eval_command(dot, cmd, val)
        for v in pipe.decl:
            if not pipe.is_assign:
                self.push(v, None)
        if isinstance(val, (list, tuple)):
            items = list(enumerate(val))
        elif isinstance(val, dict):
            items = [(k, val[k]) for k in sorted(val.keys(), key=_sort_key)]
        elif is_int(val):
            if len(pipe.decl) > 1:
                raise TemplateError("can't use %d to iterate over more than one variable" % val)
            items = [(i, i) for i in range(val)]
        elif val is None:
            items = []
        else:
            raise TemplateError("range can't iterate over %s" % go_fmt(val))
        if not items:
            if node.else_list is not None:
                self.walk(dot, node.else_list)
            return
        mark = len(self.vars)
        for k, elem in items:
            if len(pipe.decl) == 1:
                self._setdecl(pipe, 0, elem)
            elif len(pipe.decl) == 2:
                self._setdecl(pipe, 0, k)
                self._setdecl(pipe, 1, elem)
            try:
                self.walk(elem, node.list)
            except _Continue:
                pass
            except _Break:
                break
            finally:
                del self.vars[mark:]

    def _setdecl(self, pipe, idx, value):
        name = pipe.decl[idx]
        if pipe.is_assign:
            self.set_var(name, value)
        else:
            # declared variables were pushed in order just before iteration
            self.vars[len(self.vars) - len(pipe.decl) + idx][1] = value

    def eval_pipeline(self, dot, pipe):
        val = MISSING
        for cmd in pipe.cmds:
            val = self.eval_command(dot, cmd, val)
        for v in pipe.decl:
            if pipe.is_assign:
                self.set_var(v, val)
            else:
                self.push(v, val)
        return val

    @staticmethod
    def not_a_function(args, final):
        if len(args) > 1 or final is not MISSING:
            raise TemplateError("can't give argument to non-function %s" % _node_str(args[0]))

    def eval_command(self, dot, cmd, final):
        first = cmd.args[0]
        if isinstance(first, FieldNode):
            return self.eval_field_chain(dot, dot, first.idents, cmd.args, final)
        if isinstance(first, ChainNode):
            recv = self.eval_arg(dot, first.node)
            return self.eval_field_chain(dot, recv, first.fields, cmd.args, final)
        if isinstance(first, IdentNode):
            return self.eval_function(dot, first.name, cmd.args, final)
        if isinstance(first, PipeNode):
            self.not_a_function(cmd.args, final)
            return self.eval_pipeline(dot, first)
        if isinstance(first, VariableNode):
            return self.eval_variable(dot, first, cmd.args, final)
        self.not_a_function(cmd.args, final)
        if isinstance(first, ConstNode):
            return first.value
        if isinstance(first, DotNode):
            return dot
        if isinstance(first, NilNode):
            raise TemplateError('nil is not a command')
        raise TemplateError("can't evaluate command")

    def eval_variable(self, dot, node, args, final):
        value = self.lookup(node.idents[0])
        if len(node.idents) == 1:
            self.not_a_function(args, final)
            return value
        return self.eval_field_chain(dot, value, node.idents[1:], args, final)

    def eval_field_chain(self, dot, receiver, idents, args, final):
        for name in idents[:-1]:
            receiver = self.eval_field(dot, name, [None], MISSING, receiver)
        return self.eval_field(dot, idents[-1], args, final, receiver)

    def eval_field(self, dot, name, args, final, receiver):
        if receiver is None:
            raise TemplateError('nil pointer evaluating interface {}.%s' % name)
        getm = getattr(receiver, 'go_method', None)
        if getm is not None:
            m = getm(name)
            if m is not None:
                return self.eval_call(dot, m, name, args, final)
        has_args = len(args) > 1 or final is not MISSING
        if isinstance(receiver, GoStruct):
            ok, v = receiver.go_field(name)
            if ok:
                if has_args:
                    raise TemplateError('%s has arguments but cannot be invoked as function' % name)
                return v
            raise TemplateError("can't evaluate field %s in type %s" % (name, receiver._typename))
        if isinstance(receiver, dict):
            if has_args:
                raise TemplateError('%s is not a method but has arguments' % name)
            if name in receiver:
                return receiver[name]
            raise TemplateError('map has no entry for key "%s"' % name)
        raise TemplateError("can't evaluate field %s in type %s" % (name, gotype(receiver)))

    def eval_function(self, dot, name, args, final):
        if name in ('and', 'or'):
            nodes = list(args[1:])
            if not nodes and final is MISSING:
                raise TemplateError('wrong number of args for %s: want at least 1 got 0' % name)
            val = None
            total = len(nodes) + (1 if final is not MISSING else 0)
            for i in range(total):
                val = self.eval_arg(dot, nodes[i]) if i < len(nodes) else final
                t = truth(val)
                if name == 'and' and not t:
                    return val
                if name == 'or' and t:
                    return val
            return val
        fn = self.funcs.get(name)
        if fn is None:
            raise TemplateError('"%s" is not a defined function' % name)
        return self.eval_call(dot, fn, name, args, final)

    def eval_call(self, dot, fn, name, args, final):
        argv = [self.eval_arg(dot, a) for a in args[1:]]
        if final is not MISSING:
            argv.append(final)
        try:
            return fn(*argv)
        except TemplateError as e:
            raise TemplateError('error calling %s: %s' % (name, e))
        except (_Break, _Continue):
            raise
        except Exception as e:
            raise TemplateError('error calling %s: %s' % (name, e))

    def eval_arg(self, dot, n):
        if isinstance(n, DotNode):
            return dot
        if isinstance(n, NilNode):
            return None
        if isinstance(n, FieldNode):
            return self.eval_field_chain(dot, dot, n.idents, [n], MISSING)
        if isinstance(n, VariableNode):
            return self.eval_variable(dot, n, [n], MISSING)
        if isinstance(n, PipeNode):
            return self.eval_pipeline(dot, n)
        if isinstance(n, IdentNode):
            return self.eval_function(dot, n.name, [n], MISSING)
        if isinstance(n, ChainNode):
            recv = self.eval_arg(dot, n.node)
            return self.eval_field_chain(dot, recv, n.fields, [n], MISSING)
        if isinstance(n, ConstNode):
            return n.value
        raise TemplateError("can't handle argument")


def _node_str(n):
    if isinstance(n, FieldNode):
        return '.' + '.'.join(n.idents)
    if isinstance(n, VariableNode):
        return n.idents[0] + ''.join('.' + x for x in n.idents[1:])
    if isinstance(n, ConstNode):
        return go_fmt(n.value)
    if isinstance(n, DotNode):
        return '.'
    return '<arg>'


_CACHE = {}

# Globally registered named templates (kind: Template); name -> source.
NAMED = {}
_NAMED_TREES = {}


def set_named_templates(mapping):
    NAMED.clear()
    _NAMED_TREES.clear()
    NAMED.update(mapping)


def named_tree(name):
    if name not in NAMED:
        return None
    t = _NAMED_TREES.get(name)
    if t is None:
        try:
            t = Template(cleanup(NAMED[name])).tree
        except TemplateError as e:
            raise TemplateError('template "%s": %s' % (name, e))
        _NAMED_TREES[name] = t
    return t


def cleanup(raw):
    return raw.replace('\r\n', ' ').replace('\n', ' ').replace('\t', ' ')


def render(raw, data):
    """Render a template string with the given data; raises TemplateError."""
    if raw is None or raw == '':
        return ''
    src = cleanup(raw)
    t = _CACHE.get(src)
    if t is None:
        try:
            t = Template(src)
        except TemplateError:
            raise
        except Exception as e:  # defensive: any parse failure is a template error
            raise TemplateError('parse error: %s' % e)
        if len(_CACHE) < 10000:
            _CACHE[src] = t
    try:
        return t.execute(data)
    except TemplateError:
        raise
    except RecursionError:
        raise TemplateError('recursion too deep')
    except Exception as e:
        raise TemplateError('exec error: %s' % e)


# Extra helpers (jsonPath, gJsonPath, xmlPath, ...) live in helpers.py.
from helpers import HELPERS as _HELPERS  # noqa: E402
FUNCS.update(_HELPERS)
