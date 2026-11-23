"""A Python implementation of a large subset of Go's text/template language,
including a selection of Sprig helper functions.

Semantics follow Go's text/template with the ``missingkey=error`` option.
"""

import base64
import math
import os
import re
import unicodedata
import urllib.parse
import uuid

import helpers


class TemplateError(Exception):
    pass


_MISSING = object()  # "no final value" marker for pipelines


# ---------------------------------------------------------------------------
# Value formatting (fmt package emulation)
# ---------------------------------------------------------------------------

def go_float(f, fmt_char='g'):
    """Format a float like Go's %v (strconv 'g' with shortest precision)."""
    if math.isnan(f):
        return 'NaN'
    if math.isinf(f):
        return '+Inf' if f > 0 else '-Inf'
    if f == 0:
        return '-0' if math.copysign(1, f) < 0 else '0'
    r = repr(float(f))
    neg = r.startswith('-')
    if neg:
        r = r[1:]
    # extract digits and decimal exponent
    if 'e' in r or 'E' in r:
        mant, exp = r.lower().split('e')
        exp = int(exp)
    else:
        mant, exp = r, 0
    if '.' in mant:
        ip, fp = mant.split('.')
    else:
        ip, fp = mant, ''
    digits = (ip + fp)
    dp = len(ip) + exp
    stripped = digits.lstrip('0')
    dp -= len(digits) - len(stripped)
    digits = stripped.rstrip('0') or '0'
    nd = len(digits)
    x = dp - 1
    eprec = 6  # Go uses 6 for the %e decision when precision is shortest
    if x < -4 or x >= eprec:
        m = digits[0]
        if nd > 1:
            m += '.' + digits[1:]
        e = 'e' if fmt_char != 'G' else 'E'
        sign = '-' if x < 0 else '+'
        ax = abs(x)
        s = '%s%s%s%02d' % (m, e, sign, ax)
    else:
        if dp <= 0:
            s = '0.' + '0' * (-dp) + digits
        elif dp >= nd:
            s = digits + '0' * (dp - nd)
        else:
            s = digits[:dp] + '.' + digits[dp:]
    return ('-' if neg else '') + s


def type_name(v):
    if v is None:
        return 'nil'
    if isinstance(v, bool):
        return 'bool'
    if isinstance(v, int):
        return 'int'
    if isinstance(v, float):
        return 'float64'
    if isinstance(v, str):
        return 'string'
    if isinstance(v, dict):
        return 'map[string]interface {}'
    if isinstance(v, (list, tuple)):
        return '[]interface {}'
    return type(v).__name__


def fmt_v(v, top=True):
    if v is None:
        return '<nil>'
    if isinstance(v, bool):
        return 'true' if v else 'false'
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return go_float(v)
    if isinstance(v, str):
        return v
    if isinstance(v, (bytes, bytearray)):
        return '[' + ' '.join(str(b) for b in v) + ']'
    if isinstance(v, dict):
        parts = []
        for k in sorted(v.keys(), key=_sort_key):
            parts.append('%s:%s' % (fmt_v(k, False), fmt_v(v[k], False)))
        return 'map[' + ' '.join(parts) + ']'
    if isinstance(v, (list, tuple)):
        return '[' + ' '.join(fmt_v(x, False) for x in v) + ']'
    if hasattr(v, 'go_string'):
        return v.go_string()
    return str(v)


def _sort_key(k):
    if isinstance(k, (int, float)) and not isinstance(k, bool):
        return (0, k, '')
    return (1, 0, str(k))


def go_sprint(args):
    out = []
    prev_str = False
    for i, a in enumerate(args):
        is_str = isinstance(a, str)
        if i > 0 and not is_str and not prev_str:
            out.append(' ')
        out.append(fmt_v(a))
        prev_str = is_str
    return ''.join(out)


def go_sprintln(args):
    return ' '.join(fmt_v(a) for a in args) + '\n'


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
        elif o < 0x80 or ch.isprintable():
            out.append(ch)
        elif o < 0x10000:
            out.append('\\u%04x' % o)
        else:
            out.append('\\U%08x' % o)
    out.append('"')
    return ''.join(out)


_FMT_RE = re.compile(r'%([-+# 0]*)(\*|\d+)?(?:\.(\*|\d*))?([a-zA-Z%])')


def _pad(s, width, flags, numeric=False):
    if width is None or len(s) >= width:
        return s
    if '-' in flags:
        return s + ' ' * (width - len(s))
    if '0' in flags and numeric:
        sign = ''
        if s and s[0] in '+- ':
            sign, s = s[0], s[1:]
        return sign + '0' * (width - len(s) - len(sign)) + s
    return ' ' * (width - len(s)) + s


def _bad(verb, a):
    return '%%!%s(%s=%s)' % (verb, type_name(a), fmt_v(a))


def _fmt_int(a, verb, flags, prec):
    neg = a < 0
    n = -a if neg else a
    if verb == 'd':
        s = str(n)
    elif verb == 'x':
        s = '%x' % n
    elif verb == 'X':
        s = '%X' % n
    elif verb == 'o':
        s = '%o' % n
    elif verb == 'O':
        s = '0o%o' % n
    elif verb == 'b':
        s = '{0:b}'.format(n)
    else:
        s = str(n)
    if prec is not None and len(s) < prec:
        s = '0' * (prec - len(s)) + s
    if '#' in flags:
        if verb == 'x':
            s = '0x' + s
        elif verb == 'X':
            s = '0X' + s
        elif verb == 'o' and not s.startswith('0'):
            s = '0' + s
    if neg:
        s = '-' + s
    elif '+' in flags:
        s = '+' + s
    elif ' ' in flags:
        s = ' ' + s
    return s


def _fmt_one(verb, flags, width, prec, a):
    numeric = False
    if verb in ('v',):
        if isinstance(a, float):
            s = go_float(a)
            if '+' in flags and a >= 0:
                s = '+' + s
            numeric = True
        elif isinstance(a, int) and not isinstance(a, bool):
            s = _fmt_int(a, 'd', flags, None)
            numeric = True
        else:
            s = fmt_v(a)
    elif verb == 's':
        if isinstance(a, str):
            s = a
        elif isinstance(a, (list, tuple)) and all(isinstance(x, str) for x in a):
            s = fmt_v(a)
        elif isinstance(a, (bytes, bytearray)):
            s = a.decode('utf-8', 'replace')
        elif isinstance(a, (int, float)) or a is None:
            return _bad(verb, a)
        else:
            s = fmt_v(a)
        if prec is not None:
            s = s[:prec]
    elif verb == 'q':
        if isinstance(a, str):
            s = go_quote(a)
        elif isinstance(a, int) and not isinstance(a, bool):
            s = "'" + chr(a) + "'"
        else:
            return _bad(verb, a)
    elif verb == 't':
        if isinstance(a, bool):
            s = 'true' if a else 'false'
        else:
            return _bad(verb, a)
    elif verb in ('d', 'b', 'o', 'O', 'x', 'X', 'c', 'U'):
        if isinstance(a, int) and not isinstance(a, bool):
            if verb == 'c':
                s = chr(a)
            elif verb == 'U':
                s = 'U+%04X' % a
            else:
                s = _fmt_int(a, verb, flags, prec)
                numeric = True
        elif verb in ('x', 'X') and isinstance(a, str):
            s = a.encode('utf-8').hex()
            if verb == 'X':
                s = s.upper()
        elif verb in ('x', 'X') and isinstance(a, float):
            s = float.hex(a)
        else:
            return _bad(verb, a)
    elif verb in ('e', 'E', 'f', 'F', 'g', 'G'):
        if isinstance(a, float):
            if verb in ('g', 'G') and prec is None:
                s = go_float(a, verb)
            else:
                p = 6 if prec is None else prec
                s = ('%' + ('+' if '+' in flags else '') + '.' + str(p) + verb) % a
                if verb in ('g', 'G') and '#' not in flags:
                    pass
            if '+' in flags and not s.startswith(('-', '+')):
                s = '+' + s
            numeric = True
        else:
            return _bad(verb, a)
    else:
        return '%%!%s(%s=%s)' % (verb, type_name(a), fmt_v(a))
    return _pad(s, width, flags, numeric)


def go_sprintf(fmt, args):
    out = []
    pos = 0
    ai = 0
    n = len(fmt)
    while pos < n:
        i = fmt.find('%', pos)
        if i < 0:
            out.append(fmt[pos:])
            break
        out.append(fmt[pos:i])
        m = _FMT_RE.match(fmt, i)
        if not m:
            out.append('%!(NOVERB)')
            pos = i + 1
            break
        flags, width, prec, verb = m.groups()
        pos = m.end()
        if verb == '%':
            out.append('%')
            continue
        if width == '*':
            if ai < len(args) and isinstance(args[ai], int):
                width = args[ai]
                ai += 1
            else:
                width = None
        elif width:
            width = int(width)
        else:
            width = None
        if prec == '*':
            if ai < len(args) and isinstance(args[ai], int):
                prec = args[ai]
                ai += 1
            else:
                prec = None
        elif prec is not None:
            prec = int(prec) if prec else 0
        if ai >= len(args):
            out.append('%!' + verb + '(MISSING)')
            continue
        out.append(_fmt_one(verb, flags, width, prec, args[ai]))
        ai += 1
    if ai < len(args):
        extra = ', '.join('%s=%s' % (type_name(a), fmt_v(a)) for a in args[ai:])
        out.append('%!(EXTRA ' + extra + ')')
    return ''.join(out)


# ---------------------------------------------------------------------------
# Truth & comparison
# ---------------------------------------------------------------------------

def truth(v):
    if v is None or v is _MISSING:
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, (str, bytes, list, tuple, dict)):
        return len(v) > 0
    return True


def _kind(v):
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
    if isinstance(v, (list, tuple, dict)):
        return 'noncomparable'
    return 'other'


def _basic_eq(a, b):
    ka, kb = _kind(a), _kind(b)
    if ka == 'noncomparable' or kb == 'noncomparable':
        raise TemplateError('error calling eq: incompatible types for comparison')
    if ka != kb:
        if ka == 'nil' or kb == 'nil' or ka == 'other' or kb == 'other':
            return a == b
        raise TemplateError('error calling eq: incompatible types for comparison')
    return a == b


def fn_eq(*args):
    if len(args) < 2:
        raise TemplateError('error calling eq: missing argument for comparison')
    a = args[0]
    for b in args[1:]:
        if _basic_eq(a, b):
            return True
    return False


def fn_ne(a, b):
    return not _basic_eq(a, b)


def _ordered(name, a, b):
    ka, kb = _kind(a), _kind(b)
    if ka not in ('int', 'float', 'string') or kb not in ('int', 'float', 'string'):
        raise TemplateError('error calling %s: invalid type for comparison' % name)
    if ka != kb:
        raise TemplateError('error calling %s: incompatible types for comparison' % name)


def fn_lt(a, b):
    _ordered('lt', a, b)
    return a < b


def fn_le(a, b):
    _ordered('le', a, b)
    return a <= b


def fn_gt(a, b):
    _ordered('gt', a, b)
    return a > b


def fn_ge(a, b):
    _ordered('ge', a, b)
    return a >= b


# ---------------------------------------------------------------------------
# Built-in functions
# ---------------------------------------------------------------------------

def _eval_args_str(args):
    if len(args) == 1 and isinstance(args[0], str):
        return args[0]
    return go_sprint(args)


def fn_html(*args):
    s = _eval_args_str(args)
    out = []
    for ch in s:
        if ch == '&':
            out.append('&amp;')
        elif ch == '<':
            out.append('&lt;')
        elif ch == '>':
            out.append('&gt;')
        elif ch == '"':
            out.append('&#34;')
        elif ch == "'":
            out.append('&#39;')
        elif ch == '\x00':
            out.append('�')
        else:
            out.append(ch)
    return ''.join(out)


def fn_js(*args):
    s = _eval_args_str(args)
    out = []
    table = {'\\': '\\\\', "'": "\\'", '"': '\\"', '<': '\\u003C',
             '>': '\\u003E', '&': '\\u0026', '=': '\\u003D'}
    for ch in s:
        o = ord(ch)
        if ch in table:
            out.append(table[ch])
        elif o < 0x20:
            out.append('\\u%04X' % o)
        elif o >= 0x80 and not ch.isprintable():
            out.append('\\u%04X' % o)
        else:
            out.append(ch)
    return ''.join(out)


def fn_urlquery(*args):
    s = _eval_args_str(args)
    return urllib.parse.quote_plus(s, safe='')


def fn_len(v):
    if isinstance(v, str):
        return len(v.encode('utf-8'))
    if isinstance(v, (list, tuple, dict, bytes)):
        return len(v)
    raise TemplateError('error calling len: len of type %s' % type_name(v))


def fn_index(item, *indices):
    v = item
    for idx in indices:
        if v is None:
            raise TemplateError('error calling index: index of untyped nil')
        if isinstance(v, dict):
            v = v.get(idx)
        elif isinstance(v, (list, tuple, str, bytes)):
            if not isinstance(idx, int) or isinstance(idx, bool):
                raise TemplateError('error calling index: cannot index slice/array with type %s' % type_name(idx))
            seq = v.encode('utf-8') if isinstance(v, str) else v
            if idx < 0 or idx >= len(seq):
                raise TemplateError('error calling index: index out of range: %d' % idx)
            v = seq[idx]
        else:
            raise TemplateError("error calling index: can't index item of type %s" % type_name(v))
    return v


def fn_slice(item, *indices):
    if len(indices) > 2:
        raise TemplateError('error calling slice: too many slice indexes')
    if not isinstance(item, (str, list, tuple)):
        raise TemplateError("error calling slice: can't slice item of type %s" % type_name(item))
    i = indices[0] if len(indices) > 0 else 0
    j = indices[1] if len(indices) > 1 else len(item)
    if i < 0 or j > len(item) or i > j:
        raise TemplateError('error calling slice: index out of range')
    return item[i:j]


def fn_call(fn, *args):
    if not callable(fn):
        raise TemplateError('error calling call: non-function of type %s' % type_name(fn))
    return fn(*args)


def fn_not(a):
    return not truth(a)


# ---------------------------------------------------------------------------
# Sprig functions
# ---------------------------------------------------------------------------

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
        try:
            return int(s, 0)
        except ValueError:
            try:
                if s and s.lstrip('+-').isdigit():
                    return int(s, 10)
            except ValueError:
                pass
            return 0
    return 0


def strval(v):
    if isinstance(v, str):
        return v
    if isinstance(v, (bytes, bytearray)):
        return v.decode('utf-8', 'replace')
    return fmt_v(v)


def _empty(v):
    if v is None:
        return True
    if isinstance(v, bool):
        return not v
    if isinstance(v, (int, float)):
        return v == 0
    if isinstance(v, (str, list, tuple, dict, bytes)):
        return len(v) == 0
    return False


def _title(s):
    def is_sep(r):
        o = ord(r)
        if o <= 0x7F:
            if r.isalnum() or r == '_':
                return False
            return True
        if r.isalpha() or r.isdigit():
            return False
        return r.isspace()
    out = []
    prev = ' '
    for ch in s:
        if is_sep(prev):
            out.append(ch.title() if len(ch.title()) == 1 else ch.upper())
        else:
            out.append(ch)
        prev = ch
    return ''.join(out)


def _go_div(a, b, name):
    if b == 0:
        raise TemplateError('error calling %s: runtime error: integer divide by zero' % name)
    q = abs(a) // abs(b)
    if (a < 0) != (b < 0):
        q = -q
    return q


def _go_mod(a, b):
    if b == 0:
        raise TemplateError('error calling mod: runtime error: integer divide by zero')
    return a - _go_div(a, b, 'mod') * b


def _b64dec(s):
    try:
        return base64.b64decode(s.encode('utf-8'), validate=True).decode('utf-8', 'replace')
    except Exception as e:  # sprig returns the error text
        return 'illegal base64 data at input byte 0' if not str(e) else str(e)


def _join(sep, v):
    if v is None:
        items = []
    elif isinstance(v, str):
        items = [v]
    elif isinstance(v, (list, tuple)):
        items = [strval(x) for x in v if x is not None]
    else:
        items = [strval(v)]
    return sep.join(items)


def _split(sep, s):
    parts = s.split(sep) if sep else list(s)
    return {'_%d' % i: p for i, p in enumerate(parts)}


def _split_list(sep, s):
    return s.split(sep) if sep else list(s)


def _repeat(count, s):
    if count < 0:
        raise TemplateError('error calling repeat: negative Repeat count')
    return s * count


def _nospace(s):
    return ''.join(ch for ch in s if not ch.isspace())


def _default(d, *given):
    if not given or _empty(given[0]):
        return d
    return given[0]


def _coalesce(*vals):
    for v in vals:
        if not _empty(v):
            return v
    return None


def _ternary(vt, vf, v):
    return vt if v else vf


def _env(name):
    return os.environ.get(name, '')


# Function registry: name -> (callable, signature or None)
# Signature: tuple of type codes; last may be prefixed with '*' for variadic.
# Codes: s=string, i=int, b=bool, a=any
FUNCS = {
    'eq': (fn_eq, None),
    'ne': (fn_ne, ('a', 'a')),
    'lt': (fn_lt, ('a', 'a')),
    'le': (fn_le, ('a', 'a')),
    'gt': (fn_gt, ('a', 'a')),
    'ge': (fn_ge, ('a', 'a')),
    'and': (None, None),  # special-cased
    'or': (None, None),   # special-cased
    'not': (fn_not, ('a',)),
    'print': (lambda *a: go_sprint(a), None),
    'printf': (lambda f, *a: go_sprintf(f, a), ('s', '*a')),
    'println': (lambda *a: go_sprintln(a), None),
    'html': (fn_html, None),
    'js': (fn_js, None),
    'urlquery': (fn_urlquery, None),
    'len': (fn_len, ('a',)),
    'index': (fn_index, ('a', '*a')),
    'slice': (fn_slice, ('a', '*i')),
    'call': (fn_call, ('a', '*a')),
    # sprig
    'contains': (lambda sub, s: sub in s, ('s', 's')),
    'hasPrefix': (lambda p, s: s.startswith(p), ('s', 's')),
    'hasSuffix': (lambda p, s: s.endswith(p), ('s', 's')),
    'replace': (lambda old, new, s: s.replace(old, new), ('s', 's', 's')),
    'trim': (lambda s: s.strip(' \t\n\r\v\f\x85\xa0'), ('s',)),
    'upper': (lambda s: s.upper(), ('s',)),
    'lower': (lambda s: s.lower(), ('s',)),
    'title': (_title, ('s',)),
    'split': (_split, ('s', 's')),
    'splitList': (_split_list, ('s', 's')),
    'join': (_join, ('s', 'a')),
    'repeat': (_repeat, ('i', 's')),
    'nospace': (_nospace, ('s',)),
    'toString': (strval, ('a',)),
    'default': (_default, ('a', '*a')),
    'empty': (_empty, ('a',)),
    'coalesce': (_coalesce, ('*a',)),
    'ternary': (_ternary, ('a', 'a', 'b')),
    'b64enc': (lambda s: base64.b64encode(s.encode('utf-8')).decode('ascii'), ('s',)),
    'b64dec': (_b64dec, ('s',)),
    'env': (_env, ('s',)),
    'add': (lambda *a: sum(to_int64(x) for x in a), ('*a',)),
    'sub': (lambda a, b: to_int64(a) - to_int64(b), ('a', 'a')),
    'mul': (lambda a, *v: _mul(a, v), ('a', '*a')),
    'div': (lambda a, b: _go_div(to_int64(a), to_int64(b), 'div'), ('a', 'a')),
    'mod': (lambda a, b: _go_mod(to_int64(a), to_int64(b)), ('a', 'a')),
    'max': (lambda a, *v: max([to_int64(a)] + [to_int64(x) for x in v]), ('a', '*a')),
    'min': (lambda a, *v: min([to_int64(a)] + [to_int64(x) for x in v]), ('a', '*a')),
    'uuidv4': (lambda: str(uuid.uuid4()), ()),
    # hmock helpers
    'jsonPath': (helpers.json_path, ('s', 's')),
    'gJsonPath': (helpers.gjson_path, ('s', 's')),
    'xmlPath': (helpers.xml_path, ('s', 's')),
    'uuidv5': (helpers.uuidv5, ('s',)),
    'regexFindAllSubmatch': (helpers.regex_find_all_submatch, ('s', 's')),
    'regexFindFirstSubmatch': (helpers.regex_find_first_submatch, ('s', 's')),
    'hmacSHA256': (helpers.hmac_sha256, ('s', 's')),
    'isLastIndex': (helpers.is_last_index, ('i', 'a')),
    'htmlEscapeString': (lambda s: fn_html(s), ('s',)),
}


def _mul(a, v):
    r = to_int64(a)
    for x in v:
        r *= to_int64(x)
    return r


_TYPE_NAMES = {'s': 'string', 'i': 'int', 'b': 'bool'}


def _check_arg(name, code, v, idx):
    if code == 'a':
        return v
    ok = True
    if code == 's':
        ok = isinstance(v, str)
    elif code == 'i':
        ok = isinstance(v, int) and not isinstance(v, bool)
        if not ok and isinstance(v, float) and v == int(v):
            ok, v = True, int(v)
    elif code == 'b':
        ok = isinstance(v, bool)
    if not ok:
        raise TemplateError('wrong type for value; expected %s; got %s (calling %s, arg %d)'
                            % (_TYPE_NAMES[code], type_name(v), name, idx))
    return v


def call_func(name, args):
    fn, sig = FUNCS[name]
    if sig is not None:
        fixed = [c for c in sig if not c.startswith('*')]
        variadic = sig[-1][1:] if sig and sig[-1].startswith('*') else None
        if variadic is None and len(args) != len(fixed):
            raise TemplateError('wrong number of args for %s: want %d got %d' % (name, len(fixed), len(args)))
        if variadic is not None and len(args) < len(fixed):
            raise TemplateError('wrong number of args for %s: want at least %d got %d'
                                % (name, len(fixed), len(args)))
        checked = []
        for i, a in enumerate(args):
            code = fixed[i] if i < len(fixed) else variadic
            checked.append(_check_arg(name, code, a, i))
        args = checked
    try:
        return fn(*args)
    except TemplateError:
        raise
    except TypeError as e:
        raise TemplateError('error calling %s: %s' % (name, e))
    except Exception as e:
        raise TemplateError('error calling %s: %s' % (name, e))


# ---------------------------------------------------------------------------
# Lexer
# ---------------------------------------------------------------------------

KEYWORDS = {'if', 'else', 'end', 'range', 'with', 'define', 'template',
            'block', 'break', 'continue'}

_NUM_RE = re.compile(
    r'[+-]?(?:0[xX][0-9a-fA-F_]+|0[bB][01_]+|0[oO][0-7_]+|'
    r'(?:\d[\d_]*(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)')
_IDENT_RE = re.compile(r'[A-Za-z_][A-Za-z0-9_]*')
_VAR_RE = re.compile(r'\$[A-Za-z0-9_]*')
_SPACE = ' \t\r\n'


class Tok(object):
    __slots__ = ('kind', 'val', 'space')

    def __init__(self, kind, val, space):
        self.kind = kind
        self.val = val
        self.space = space

    def __repr__(self):
        return 'Tok(%s,%r)' % (self.kind, self.val)


def _unquote(s):
    """Interpret a Go double-quoted string body (without quotes)."""
    out = []
    i = 0
    n = len(s)
    simple = {'a': '\a', 'b': '\b', 'f': '\f', 'n': '\n', 'r': '\r',
              't': '\t', 'v': '\v', '\\': '\\', '"': '"', "'": "'"}
    while i < n:
        c = s[i]
        if c != '\\':
            out.append(c)
            i += 1
            continue
        i += 1
        if i >= n:
            raise TemplateError('unterminated escape')
        c = s[i]
        if c in simple:
            out.append(simple[c])
            i += 1
        elif c == 'x':
            out.append(chr(int(s[i + 1:i + 3], 16)))
            i += 3
        elif c == 'u':
            out.append(chr(int(s[i + 1:i + 5], 16)))
            i += 5
        elif c == 'U':
            out.append(chr(int(s[i + 1:i + 9], 16)))
            i += 9
        elif c in '01234567':
            out.append(chr(int(s[i:i + 3], 8)))
            i += 3
        else:
            raise TemplateError('invalid syntax: unknown escape \\%s' % c)
    return ''.join(out)


def _parse_number(s):
    t = s.replace('_', '')
    sign = 1
    if t.startswith(('+', '-')):
        if t[0] == '-':
            sign = -1
        t = t[1:]
    low = t.lower()
    if low.startswith(('0x', '0b', '0o')):
        return sign * int(t, 0)
    if '.' in t or 'e' in low:
        return sign * float(t)
    if len(t) > 1 and t.startswith('0'):
        return sign * int(t, 8)
    return sign * int(t)


def lex(src):
    """Return list of items: ('text', str) or ('action', [Tok])."""
    items = []
    pos = 0
    n = len(src)
    while pos < n:
        i = src.find('{{', pos)
        if i < 0:
            items.append(['text', src[pos:]])
            break
        text = src[pos:i]
        p = i + 2
        # left trim marker
        if p + 1 < n and src[p] == '-' and src[p + 1] in _SPACE:
            text = text.rstrip(_SPACE)
            p += 2
        if text:
            items.append(['text', text])
        toks, p, rtrim, is_comment = _lex_action(src, p)
        if not is_comment:
            items.append(['action', toks])
        pos = p
        if rtrim:
            while pos < n and src[pos] in _SPACE:
                pos += 1
    return items


def _lex_action(src, p):
    n = len(src)
    # comment
    q = p
    while q < n and src[q] in _SPACE:
        q += 1
    if src.startswith('/*', q):
        end = src.find('*/', q + 2)
        if end < 0:
            raise TemplateError('unclosed comment')
        p = end + 2
        if src.startswith('}}', p):
            return [], p + 2, False, True
        if p + 3 < n + 1 and src[p] in _SPACE and src.startswith('-}}', p + 1):
            return [], p + 4, True, True
        raise TemplateError('comment ends before closing delimiter')
    toks = []
    space = True
    while True:
        if p >= n:
            raise TemplateError('unclosed action')
        c = src[p]
        if c in _SPACE:
            if src.startswith('-}}', p + 1):
                return toks, p + 4, True, False
            p += 1
            space = True
            continue
        if src.startswith('}}', p):
            return toks, p + 2, False, False
        if c == '"':
            q = p + 1
            while q < n and src[q] != '"':
                if src[q] == '\\':
                    q += 1
                q += 1
            if q >= n:
                raise TemplateError('unterminated quoted string')
            toks.append(Tok('string', _unquote(src[p + 1:q]), space))
            p = q + 1
        elif c == '`':
            q = src.find('`', p + 1)
            if q < 0:
                raise TemplateError('unterminated raw quoted string')
            toks.append(Tok('string', src[p + 1:q], space))
            p = q + 1
        elif c == "'":
            q = p + 1
            while q < n and src[q] != "'":
                if src[q] == '\\':
                    q += 1
                q += 1
            if q >= n:
                raise TemplateError('unterminated character constant')
            body = _unquote(src[p + 1:q])
            if len(body) != 1:
                raise TemplateError('malformed character constant')
            toks.append(Tok('number', ord(body), space))
            p = q + 1
        elif c == '|':
            toks.append(Tok('pipe', '|', space))
            p += 1
        elif c == '(':
            toks.append(Tok('lparen', '(', space))
            p += 1
        elif c == ')':
            toks.append(Tok('rparen', ')', space))
            p += 1
        elif c == ',':
            toks.append(Tok('comma', ',', space))
            p += 1
        elif src.startswith(':=', p):
            toks.append(Tok('declare', ':=', space))
            p += 2
        elif c == '=':
            toks.append(Tok('assign', '=', space))
            p += 1
        elif c == '$':
            m = _VAR_RE.match(src, p)
            toks.append(Tok('var', m.group(0), space))
            p = m.end()
        elif c == '.' and p + 1 < n and (src[p + 1].isalpha() or src[p + 1] == '_'):
            m = _IDENT_RE.match(src, p + 1)
            toks.append(Tok('field', m.group(0), space))
            p = m.end()
        elif c.isdigit() or (c in '+-.' and p + 1 < n and src[p + 1].isdigit()) or \
                (c in '+-' and src.startswith('.', p + 1) and p + 2 < n and src[p + 2].isdigit()):
            m = _NUM_RE.match(src, p)
            if not m or not m.group(0):
                raise TemplateError('bad number syntax')
            q = m.end()
            if q < n and (src[q].isalnum() or src[q] == '_'):
                raise TemplateError('bad number syntax: %r' % src[p:q + 1])
            try:
                val = _parse_number(m.group(0))
            except ValueError:
                raise TemplateError('bad number syntax: %r' % m.group(0))
            toks.append(Tok('number', val, space))
            p = q
        elif c == '.':
            toks.append(Tok('dot', '.', space))
            p += 1
        elif c.isalpha() or c == '_':
            m = _IDENT_RE.match(src, p)
            w = m.group(0)
            if w in KEYWORDS:
                toks.append(Tok('keyword', w, space))
            elif w in ('true', 'false'):
                toks.append(Tok('bool', w == 'true', space))
            elif w == 'nil':
                toks.append(Tok('nil', None, space))
            else:
                toks.append(Tok('ident', w, space))
            p = m.end()
        else:
            raise TemplateError('unexpected %r in command' % c)
        space = False


# ---------------------------------------------------------------------------
# Parser
# ---------------------------------------------------------------------------

class Pipe(object):
    def __init__(self, decl, is_assign, cmds):
        self.decl = decl
        self.is_assign = is_assign
        self.cmds = cmds


class Node(object):
    def __init__(self, kind, **kw):
        self.kind = kind
        self.__dict__.update(kw)


class _Stream(object):
    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else None

    def next(self):
        t = self.peek()
        if t is None:
            raise TemplateError('unexpected end of action')
        self.i += 1
        return t

    def done(self):
        return self.i >= len(self.toks)


class Parser(object):
    def __init__(self, src, funcs):
        self.items = lex(src)
        self.i = 0
        self.funcs = funcs
        self.scopes = [['$']]
        self.range_depth = 0
        self.defs = {}

    def _has_var(self, name):
        for s in self.scopes:
            if name in s:
                return True
        return False

    def parse(self):
        nodes, term = self.parse_list()
        if term is not None:
            raise TemplateError('unexpected {{%s}}' % term[0])
        return nodes

    def parse_list(self):
        nodes = []
        while self.i < len(self.items):
            kind, val = self.items[self.i]
            self.i += 1
            if kind == 'text':
                nodes.append(Node('text', text=val))
                continue
            toks = val
            if not toks:
                raise TemplateError('missing value for command')
            t0 = toks[0]
            if t0.kind == 'keyword':
                kw = t0.val
                if kw in ('end', 'else'):
                    return nodes, (kw, toks[1:])
                if kw in ('if', 'range', 'with'):
                    nodes.append(self.parse_control(kw, toks[1:]))
                elif kw in ('break', 'continue'):
                    if len(toks) > 1:
                        raise TemplateError('unexpected token in {{%s}}' % kw)
                    if self.range_depth == 0:
                        raise TemplateError('{{%s}} outside {{range}}' % kw)
                    nodes.append(Node(kw))
                elif kw == 'define':
                    if len(toks) != 2 or toks[1].kind != 'string':
                        raise TemplateError('bad define clause')
                    saved = self.scopes
                    self.scopes = [['$']]
                    body, term = self.parse_list()
                    self.scopes = saved
                    if term is None or term[0] != 'end' or term[1]:
                        raise TemplateError('unexpected EOF in define')
                    self.defs[toks[1].val] = body
                elif kw in ('template', 'block'):
                    if len(toks) < 2 or toks[1].kind != 'string':
                        raise TemplateError('bad name in {{%s}}' % kw)
                    name = toks[1].val
                    pipe = self.parse_pipeline(toks[2:], allow_decl=False) if len(toks) > 2 else None
                    if kw == 'block':
                        saved = self.scopes
                        self.scopes = [['$']]
                        body, term = self.parse_list()
                        self.scopes = saved
                        if term is None or term[0] != 'end' or term[1]:
                            raise TemplateError('unexpected EOF in block')
                        self.defs[name] = body
                    nodes.append(Node('template', name=name, pipe=pipe))
                else:
                    raise TemplateError('unexpected keyword %s' % kw)
            else:
                pipe = self.parse_pipeline(toks, allow_decl=True)
                nodes.append(Node('action', pipe=pipe))
        return nodes, None

    def parse_control(self, kw, toks):
        self.scopes.append([])
        pipe = self.parse_pipeline(toks, allow_decl=True, is_range=(kw == 'range'))
        if kw == 'range':
            self.range_depth += 1
        body, term = self.parse_list()
        if kw == 'range':
            self.range_depth -= 1
        if term is None:
            raise TemplateError('unexpected EOF')
        else_list = None
        if term[0] == 'else':
            rest = term[1]
            if rest:
                if rest[0].kind == 'keyword' and rest[0].val in ('if', 'with') and kw in ('if', 'with'):
                    else_list = [self.parse_control(rest[0].val, rest[1:])]
                else:
                    raise TemplateError('unexpected token in else')
            else:
                else_list, term2 = self.parse_list()
                if term2 is None or term2[0] != 'end':
                    raise TemplateError('expected end; found %s' % (term2[0] if term2 else 'EOF'))
                if term2[1]:
                    raise TemplateError('unexpected token in end')
        elif term[1]:
            raise TemplateError('unexpected token in end')
        self.scopes.pop()
        return Node(kw, pipe=pipe, body=body, else_list=else_list)

    def parse_pipeline(self, toks, allow_decl=True, is_range=False):
        if not toks:
            raise TemplateError('missing value for command')
        decl = []
        is_assign = False
        start = 0
        if allow_decl and toks[0].kind == 'var':
            if len(toks) > 1 and toks[1].kind in ('declare', 'assign'):
                decl = [toks[0].val]
                is_assign = toks[1].kind == 'assign'
                start = 2
            elif is_range and len(toks) > 3 and toks[1].kind == 'comma' and toks[2].kind == 'var' \
                    and toks[3].kind in ('declare', 'assign'):
                decl = [toks[0].val, toks[2].val]
                is_assign = toks[3].kind == 'assign'
                start = 4
        if is_assign:
            for d in decl:
                if not self._has_var(d):
                    raise TemplateError('undefined variable "%s"' % d)
        ts = _Stream(toks[start:])
        pipe = self._pipeline(ts, decl, is_assign)
        if not ts.done():
            raise TemplateError('unexpected %r in operand' % ts.peek().val)
        if decl and not is_assign:
            self.scopes[-1].extend(decl)
        return pipe

    def _pipeline(self, ts, decl=None, is_assign=False):
        cmds = []
        while True:
            cmd = []
            while True:
                t = ts.peek()
                if t is None or t.kind in ('pipe', 'rparen'):
                    break
                cmd.append(self._operand(ts))
            if not cmd:
                raise TemplateError('missing value for command')
            cmds.append(cmd)
            t = ts.peek()
            if t is not None and t.kind == 'pipe':
                ts.next()
                continue
            break
        for c in cmds[1:]:
            if c[0].kind not in ('field', 'ident', 'chain', 'var') or \
                    (c[0].kind == 'var' and not c[0].fields):
                if c[0].kind not in ('field', 'ident'):
                    raise TemplateError('non executable command in pipeline stage')
        return Pipe(decl or [], is_assign, cmds)

    def _operand(self, ts):
        t = ts.next()
        if t.kind == 'field':
            names = [t.val]
            while ts.peek() is not None and ts.peek().kind == 'field' and not ts.peek().space:
                names.append(ts.next().val)
            return Node('field', names=names)
        if t.kind == 'var':
            if not self._has_var(t.val):
                raise TemplateError('undefined variable "%s"' % t.val)
            names = []
            while ts.peek() is not None and ts.peek().kind == 'field' and not ts.peek().space:
                names.append(ts.next().val)
            return Node('var', name=t.val, fields=names)
        if t.kind == 'dot':
            return Node('dot')
        if t.kind == 'ident':
            if t.val not in self.funcs:
                raise TemplateError('function "%s" not defined' % t.val)
            return Node('ident', name=t.val)
        if t.kind in ('string', 'number', 'bool'):
            return Node('const', value=t.val)
        if t.kind == 'nil':
            return Node('nil')
        if t.kind == 'lparen':
            pipe = self._pipeline(ts)
            r = ts.next()
            if r.kind != 'rparen':
                raise TemplateError('unclosed left paren')
            names = []
            while ts.peek() is not None and ts.peek().kind == 'field' and not ts.peek().space:
                names.append(ts.next().val)
            node = Node('paren', pipe=pipe)
            if names:
                return Node('chain', base=node, names=names)
            return node
        raise TemplateError('unexpected %r in operand' % (t.val,))


# ---------------------------------------------------------------------------
# Executor
# ---------------------------------------------------------------------------

class _Break(Exception):
    pass


class _Continue(Exception):
    pass


def get_field(recv, name, args, has_args):
    if recv is None or recv is _MISSING:
        raise TemplateError('nil pointer evaluating interface {}.%s' % name)
    methods = getattr(type(recv), 'go_methods', ())
    if name in methods:
        fn = getattr(recv, name)
        try:
            return fn(*args)
        except TemplateError:
            raise
        except TypeError as e:
            raise TemplateError('error calling %s: %s' % (name, e))
    if has_args:
        raise TemplateError('%s is not a method but has arguments' % name)
    if isinstance(recv, dict):
        if name in recv:
            return recv[name]
        raise TemplateError('map has no entry for key "%s"' % name)
    fields = getattr(type(recv), 'go_fields', ())
    if name in fields:
        return getattr(recv, name)
    raise TemplateError("can't evaluate field %s in type %s" % (name, type_name(recv)))


class Template(object):
    def __init__(self, src, preprocess=True):
        if preprocess:
            src = src.replace('\r\n', ' ').replace('\n', ' ').replace('\t', ' ')
        self.src = src
        parser = Parser(src, FUNCS)
        self.root = parser.parse()
        self.defs = parser.defs

    def render(self, data):
        ex = _Exec(self.defs, data)
        out = []
        ex.walk(self.root, data, out)
        return ''.join(out)


class _Exec(object):
    def __init__(self, defs, data):
        self.defs = defs
        self.vars = [['$', data]]
        self.depth = 0

    def lookup(self, name):
        for i in range(len(self.vars) - 1, -1, -1):
            if self.vars[i][0] == name:
                return self.vars[i][1]
        raise TemplateError('undefined variable: %s' % name)

    def set_var(self, name, value):
        for i in range(len(self.vars) - 1, -1, -1):
            if self.vars[i][0] == name:
                self.vars[i][1] = value
                return
        raise TemplateError('undefined variable: %s' % name)

    def walk(self, nodes, dot, out):
        for node in nodes:
            k = node.kind
            if k == 'text':
                out.append(node.text)
            elif k == 'action':
                val = self.eval_pipeline(node.pipe, dot)
                if not node.pipe.decl:
                    out.append(self.print_value(val))
            elif k in ('if', 'with'):
                mark = len(self.vars)
                val = self.eval_pipeline(node.pipe, dot)
                if truth(val):
                    self.walk(node.body, val if k == 'with' else dot, out)
                elif node.else_list is not None:
                    self.walk(node.else_list, dot, out)
                del self.vars[mark:]
            elif k == 'range':
                self.walk_range(node, dot, out)
            elif k == 'break':
                raise _Break()
            elif k == 'continue':
                raise _Continue()
            elif k == 'template':
                if node.name not in self.defs:
                    raise TemplateError('no such template "%s"' % node.name)
                val = self.eval_pipeline(node.pipe, dot) if node.pipe else None
                self.depth += 1
                if self.depth > 100000:
                    raise TemplateError('exceeded maximum template depth')
                saved = self.vars
                self.vars = [['$', val]]
                try:
                    self.walk(self.defs[node.name], val, out)
                finally:
                    self.vars = saved
                    self.depth -= 1

    def walk_range(self, node, dot, out):
        mark = len(self.vars)
        pipe = node.pipe
        val = self._eval_cmds(pipe.cmds, dot)
        if val is None:
            pairs = []
        elif isinstance(val, dict):
            pairs = [(k, val[k]) for k in sorted(val.keys(), key=_sort_key)]
        elif isinstance(val, (list, tuple)):
            pairs = list(enumerate(val))
        elif isinstance(val, int) and not isinstance(val, bool):
            pairs = [(i, i) for i in range(val)]
        else:
            raise TemplateError("range can't iterate over %s" % fmt_v(val))
        if not pairs:
            if node.else_list is not None:
                self.walk(node.else_list, dot, out)
            del self.vars[mark:]
            return
        for k, v in pairs:
            imark = len(self.vars)
            if pipe.decl:
                if pipe.is_assign:
                    if len(pipe.decl) == 1:
                        self.set_var(pipe.decl[0], v)
                    else:
                        self.set_var(pipe.decl[0], k)
                        self.set_var(pipe.decl[1], v)
                else:
                    if len(pipe.decl) == 1:
                        self.vars.append([pipe.decl[0], v])
                    else:
                        self.vars.append([pipe.decl[0], k])
                        self.vars.append([pipe.decl[1], v])
            try:
                self.walk(node.body, v, out)
            except _Continue:
                pass
            except _Break:
                del self.vars[imark:]
                break
            del self.vars[imark:]
        del self.vars[mark:]

    def print_value(self, v):
        if v is None or v is _MISSING:
            return '<no value>'
        return fmt_v(v)

    def eval_pipeline(self, pipe, dot):
        val = self._eval_cmds(pipe.cmds, dot)
        if pipe.decl:
            if pipe.is_assign:
                self.set_var(pipe.decl[0], val)
            else:
                self.vars.append([pipe.decl[0], val])
        return val

    def _eval_cmds(self, cmds, dot):
        val = _MISSING
        for cmd in cmds:
            val = self.eval_command(cmd, dot, val)
        return val

    def eval_command(self, cmd, dot, final):
        first = cmd[0]
        k = first.kind
        if k == 'field':
            return self.eval_field_chain(dot, first.names, cmd[1:], final, dot)
        if k == 'var' and first.fields:
            return self.eval_field_chain(self.lookup(first.name), first.fields, cmd[1:], final, dot)
        if k == 'chain':
            recv = self.eval_arg(first.base, dot)
            return self.eval_field_chain(recv, first.names, cmd[1:], final, dot)
        if k == 'ident':
            return self.eval_function(first.name, cmd[1:], final, dot)
        if len(cmd) > 1 or final is not _MISSING:
            raise TemplateError("can't give argument to non-function %s" % k)
        return self.eval_arg(first, dot)

    def eval_field_chain(self, recv, names, args, final, dot):
        for name in names[:-1]:
            recv = get_field(recv, name, [], False)
        argv = [self.eval_arg(a, dot) for a in args]
        if final is not _MISSING:
            argv.append(final)
        return get_field(recv, names[-1], argv, bool(args) or final is not _MISSING)

    def eval_function(self, name, args, final, dot):
        if name in ('and', 'or'):
            nargs = len(args) + (0 if final is _MISSING else 1)
            if nargs < 1:
                raise TemplateError('wrong number of args for %s: want at least 1 got 0' % name)
            val = None
            for a in args:
                val = self.eval_arg(a, dot)
                t = truth(val)
                if (name == 'and' and not t) or (name == 'or' and t):
                    return val
            if final is not _MISSING:
                val = final
            return val
        argv = [self.eval_arg(a, dot) for a in args]
        if final is not _MISSING:
            argv.append(final)
        return call_func(name, argv)

    def eval_arg(self, node, dot):
        k = node.kind
        if k == 'const':
            return node.value
        if k == 'dot':
            return dot
        if k == 'nil':
            return None
        if k == 'field':
            return self.eval_field_chain(dot, node.names, [], _MISSING, dot)
        if k == 'var':
            v = self.lookup(node.name)
            if node.fields:
                return self.eval_field_chain(v, node.fields, [], _MISSING, dot)
            return v
        if k == 'paren':
            mark = len(self.vars)
            v = self.eval_pipeline(node.pipe, dot)
            del self.vars[mark:]
            return v
        if k == 'chain':
            recv = self.eval_arg(node.base, dot)
            return self.eval_field_chain(recv, node.names, [], _MISSING, dot)
        if k == 'ident':
            return self.eval_function(node.name, [], _MISSING, dot)
        raise TemplateError('cannot evaluate %s' % k)


_CACHE = {}


def render(src, data):
    """Render template source with data; raises TemplateError on any failure."""
    if src is None:
        src = ''
    tpl = _CACHE.get(src)
    if tpl is None:
        try:
            tpl = Template(src)
        except TemplateError:
            raise
        except Exception as e:
            raise TemplateError('template parse error: %s' % e)
        if len(_CACHE) < 10000:
            _CACHE[src] = tpl
    try:
        return tpl.render(data)
    except TemplateError:
        raise
    except RecursionError:
        raise TemplateError('template recursion too deep')
    except Exception as e:
        raise TemplateError('template exec error: %s' % e)
