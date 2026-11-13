#!/usr/bin/env python3
"""hmock - a YAML-driven mock server (HTTP)."""
import datetime
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote
import urllib.request
import urllib.error

import yaml

import gotmpl
from gotmpl import GoStruct, Header, TemplateError, canonical_header_key, strval
import redisstore


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

LEVELS = {'debug': 10, 'info': 20, 'warn': 30, 'warning': 30, 'error': 40,
          'fatal': 50}
LEVEL_NAMES = {10: 'debug', 20: 'info', 30: 'warning', 40: 'error', 50: 'fatal'}


class Logger(object):
    def __init__(self, level='info'):
        self.level = LEVELS.get(str(level).strip().lower(), 20)
        self.lock = threading.Lock()

    def log(self, level, msg, **fields):
        lv = LEVELS[level]
        if lv < self.level:
            return
        rec = {'level': LEVEL_NAMES[lv], 'msg': msg,
               'time': datetime.datetime.now(datetime.timezone.utc).astimezone().isoformat()}
        for k, v in fields.items():
            rec[k] = v
        line = json.dumps(rec, default=str, ensure_ascii=False)
        with self.lock:
            try:
                sys.stdout.write(line + '\n')
                sys.stdout.flush()
            except Exception:
                pass

    def debug(self, msg, **f):
        self.log('debug', msg, **f)

    def info(self, msg, **f):
        self.log('info', msg, **f)

    def warn(self, msg, **f):
        self.log('warn', msg, **f)

    def error(self, msg, **f):
        self.log('error', msg, **f)


log = Logger(os.environ.get('HM_LOG_LEVEL', 'info'))


# ---------------------------------------------------------------------------
# Mock model / loading
# ---------------------------------------------------------------------------

class LoadError(Exception):
    pass


_DUR_UNITS = {'ns': 1e-9, 'us': 1e-6, 'µs': 1e-6, 'μs': 1e-6, 'ms': 1e-3,
              's': 1.0, 'm': 60.0, 'h': 3600.0}
_DUR_RE = re.compile(r'(\d+\.?\d*|\.\d+)(ns|us|µs|μs|ms|s|m|h)')


def parse_duration(v):
    """Parse a Go-style duration and return seconds."""
    if isinstance(v, bool):
        raise LoadError('invalid duration %r' % v)
    if isinstance(v, (int, float)):
        return float(v) * 1e-9  # Go: integer durations are nanoseconds
    s = str(v).strip()
    if s == '':
        raise LoadError('invalid duration ""')
    sign = 1.0
    if s[0] in '+-':
        if s[0] == '-':
            sign = -1.0
        s = s[1:]
    if s == '0':
        return 0.0
    pos = 0
    total = 0.0
    while pos < len(s):
        m = _DUR_RE.match(s, pos)
        if not m:
            raise LoadError('invalid duration %r' % v)
        total += float(m.group(1)) * _DUR_UNITS[m.group(2)]
        pos = m.end()
    if pos == 0:
        raise LoadError('invalid duration %r' % v)
    return max(sign * total, 0.0)


def compile_path(path):
    path = str(path)
    if not path.startswith('/'):
        path = '/' + path
    names = []
    out = []
    i = 0
    for seg in re.split(r'(/)', path):
        if seg == '/':
            out.append('/')
        elif seg.startswith(':') and len(seg) > 1:
            names.append(seg[1:])
            out.append('([^/]+)')
        elif seg == '*':
            names.append('*')
            out.append('(.*)')
        elif seg.endswith('*') and '*' not in seg[:-1]:
            names.append('*')
            out.append(re.escape(seg[:-1]) + '(.*)')
        else:
            out.append(re.escape(seg))
        i += 1
    return re.compile(''.join(out)), names


class Behavior(object):
    def __init__(self, raw, source, base_dir='.'):
        self.raw = raw
        self.source = source
        self.key = raw['key']
        self.kind = raw.get('kind') or 'Behavior'
        expect = raw.get('expect') or {}
        if not isinstance(expect, dict):
            raise LoadError('mock %s: expect must be a mapping' % self.key)
        cond = expect.get('condition')
        self.condition = '' if cond is None else str(cond)
        http = expect.get('http')
        self.http = None
        if http is not None:
            if not isinstance(http, dict):
                raise LoadError('mock %s: expect.http must be a mapping' % self.key)
            method = http.get('method')
            self.method = str(method).upper() if method else ''
            self.path = str(http.get('path') or '/')
            self.regex, self.param_names = compile_path(self.path)
            self.http = http
        actions = raw.get('actions') or []
        if not isinstance(actions, list):
            raise LoadError('mock %s: actions must be a list' % self.key)
        values = raw.get('values')
        if values is None:
            values = {}
        if not isinstance(values, dict):
            raise LoadError('mock %s: values must be a mapping' % self.key)
        self.values = values
        ordered = []
        for idx, a in enumerate(actions):
            if not isinstance(a, dict):
                raise LoadError('mock %s: invalid action %r' % (self.key, a))
            order = a.get('order', 0)
            if order is None:
                order = 0
            if isinstance(order, bool):
                raise LoadError('mock %s: invalid action order %r' % (self.key, order))
            if isinstance(order, float) and order.is_integer():
                order = int(order)
            if not isinstance(order, int):
                try:
                    order = int(str(order).strip())
                except ValueError:
                    raise LoadError('mock %s: invalid action order %r' % (self.key, order))
            ordered.append((order, idx, a))
        ordered.sort(key=lambda x: (x[0], x[1]))
        self.actions = []
        replies = 0
        for _o, _i, a in ordered:
            if 'reply_http' in a:
                replies += 1
                r = a.get('reply_http') or {}
                if not isinstance(r, dict):
                    raise LoadError('mock %s: reply_http must be a mapping' % self.key)
                sc = r.get('status_code', 200)
                try:
                    sc = int(sc)
                except (TypeError, ValueError):
                    raise LoadError('mock %s: invalid status_code %r' % (self.key, sc))
                headers = r.get('headers') or {}
                if not isinstance(headers, dict):
                    raise LoadError('mock %s: headers must be a mapping' % self.key)
                body = r.get('body')
                if body is None:
                    body = ''
                elif isinstance(body, bool):
                    body = 'true' if body else 'false'
                elif not isinstance(body, str):
                    body = str(body) if isinstance(body, (int, float)) else json.dumps(body)
                bff = r.get('body_from_file')
                if body == '' and bff not in (None, ''):
                    fp = os.path.join(base_dir, str(bff))
                    try:
                        with open(fp, 'rb') as f:
                            body = f.read().decode('utf-8', 'replace')
                    except OSError as e:
                        raise LoadError('mock %s: failed to read body_from_file %s: %s'
                                        % (self.key, bff, e))
                hdrs = []
                for k, v in headers.items():
                    if isinstance(v, bool):
                        v = 'true' if v else 'false'
                    hdrs.append((str(k), '' if v is None else str(v)))
                self.actions.append(('reply_http', {'status_code': sc, 'headers': hdrs, 'body': body}))
            if 'sleep' in a:
                s = a.get('sleep') or {}
                if not isinstance(s, dict) or 'duration' not in s:
                    raise LoadError('mock %s: sleep requires duration' % self.key)
                self.actions.append(('sleep', parse_duration(s['duration'])))
            if 'redis' in a:
                items = a.get('redis') or []
                if isinstance(items, str):
                    items = [items]
                if not isinstance(items, list):
                    raise LoadError('mock %s: redis must be a list of strings' % self.key)
                self.actions.append(('redis', [_scalar_str(x) for x in items]))
            if 'send_http' in a:
                self.actions.append(('send_http', self._load_send_http(a.get('send_http'), base_dir)))
        if replies > 1:
            raise LoadError('mock %s: only one reply_http action is allowed' % self.key)


    def _load_send_http(self, r, base_dir):
        if not isinstance(r, dict):
            raise LoadError('mock %s: send_http must be a mapping' % self.key)
        url = r.get('url')
        method = r.get('method')
        if url in (None, ''):
            raise LoadError('mock %s: send_http.url is required' % self.key)
        if method in (None, ''):
            raise LoadError('mock %s: send_http.method is required' % self.key)
        headers = r.get('headers') or {}
        if not isinstance(headers, dict):
            raise LoadError('mock %s: send_http.headers must be a mapping' % self.key)
        body = _scalar_str(r.get('body'))
        bff = r.get('body_from_file')
        if body == '' and bff not in (None, ''):
            fp = os.path.join(base_dir, str(bff))
            try:
                with open(fp, 'rb') as f:
                    body = f.read().decode('utf-8', 'replace')
            except OSError as e:
                raise LoadError('mock %s: failed to read body_from_file %s: %s'
                                % (self.key, bff, e))
        return {'url': str(url), 'method': str(method).upper(),
                'headers': [(str(k), _scalar_str(v)) for k, v in headers.items()],
                'body': body}


def _scalar_str(v):
    if v is None:
        return ''
    if isinstance(v, bool):
        return 'true' if v else 'false'
    if isinstance(v, str):
        return v
    if isinstance(v, (int, float)):
        return str(v)
    return json.dumps(v)


# ---------------------------------------------------------------------------
# Redis
# ---------------------------------------------------------------------------

REDIS = {'backend': redisstore.MemoryRedis()}


def init_redis():
    kind = (os.environ.get('HM_REDIS_TYPE') or 'memory').strip().lower()
    url = os.environ.get('HM_REDIS_URL') or 'redis://redis:6379'
    REDIS['backend'] = redisstore.make_backend(kind, url)
    if kind == 'redis':
        log.info('redis backend initialized', type=kind, url=url)
    else:
        log.info('redis backend initialized', type='memory')


def redis_do(cmd=None, *args):
    if cmd is None:
        return ''
    name = strval(cmd)
    try:
        conv = [a if isinstance(a, str) else strval(a) for a in args]
        res = REDIS['backend'].do(name, *conv)
    except Exception as e:
        log.error('redisDo failed', command=name, error=str(e))
        return ''
    return redisstore.result_string(res)


gotmpl.FUNCS['redisDo'] = redis_do


# ---------------------------------------------------------------------------
# Outbound HTTP
# ---------------------------------------------------------------------------

_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def send_http(spec, ctx, key):
    try:
        url = gotmpl.render(spec['url'], ctx).strip()
        hdrs = [(k, gotmpl.render(v, ctx)) for k, v in spec['headers']]
        body = gotmpl.render(spec['body'], ctx)
    except TemplateError as e:
        log.error('failed to render send_http', key=key, error=str(e))
        return
    method = spec['method']
    data = body.encode('utf-8') if (body != '' or method in ('POST', 'PUT', 'PATCH')) else None
    try:
        req = urllib.request.Request(url, data=data, method=method)
        for k, v in hdrs:
            req.headers[canonical_header_key(k)] = v
        with _OPENER.open(req, timeout=10) as resp:
            rbody = resp.read()
            status = resp.status
    except urllib.error.HTTPError as e:
        status = e.code
        try:
            rbody = e.read()
        except Exception:
            rbody = b''
    except Exception as e:
        log.error('send_http failed', key=key, url=url, method=method, error=str(e))
        return
    log.info('send_http done', key=key, url=url, method=method, status=status,
             http_req=body, http_res=rbody.decode('utf-8', 'replace'))


def iter_yaml_files(d):
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return
    for name in names:
        p = os.path.join(d, name)
        if os.path.isdir(p):
            for x in iter_yaml_files(p):
                yield x
        elif name.lower().endswith(('.yaml', '.yml')) and os.path.isfile(p):
            yield p


def load_mocks(directory):
    raw_items = []
    if not os.path.isdir(directory):
        log.warn('templates directory does not exist', dir=directory)
        return []
    for path in iter_yaml_files(directory):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                docs = list(yaml.safe_load_all(f))
        except Exception as e:
            raise LoadError('failed to parse %s: %s' % (path, e))
        for doc in docs:
            if doc is None:
                continue
            if isinstance(doc, dict):
                doc = [doc]
            if not isinstance(doc, list):
                raise LoadError('%s: expected a list of mocks' % path)
            for item in doc:
                if item is None:
                    continue
                if not isinstance(item, dict):
                    raise LoadError('%s: each mock must be a mapping' % path)
                raw_items.append((item, path))
    # Validate and de-duplicate (later definitions override earlier ones).
    entries = []
    index = {}
    for item, path in raw_items:
        key = item.get('key')
        if not isinstance(key, str) or key.strip() == '':
            raise LoadError('%s: mock key is required and must be a non-empty string' % path)
        validate_item(item, path)
        if key in index:
            log.warn('mock key overridden', key=key, file=path,
                     previous_file=entries[index[key]][1])
            entries[index[key]] = None
        index[key] = len(entries)
        entries.append((item, path))
    entries = [e for e in entries if e is not None]
    by_key = dict((it['key'], (it, p)) for it, p in entries)

    templates = {}
    for item, path in entries:
        if item.get('kind') == 'Template':
            templates[item['key']] = _scalar_str(item.get('template'))
    gotmpl.set_named_templates(templates)

    resolved = {}

    def resolve(key, stack):
        if key in resolved:
            return resolved[key]
        item, path = by_key[key]
        parent_key = item.get('extend')
        merged = dict(item)
        merged.pop('extend', None)
        if parent_key not in (None, ''):
            parent_key = str(parent_key)
            if parent_key in stack:
                raise LoadError('%s: mock %s: circular extend via %s' % (path, key, parent_key))
            pent = by_key.get(parent_key)
            if pent is None or pent[0].get('kind') == 'Template':
                log.warn('parent behavior not found, skipping extend', key=key,
                         extend=parent_key, file=path)
            else:
                parent = resolve(parent_key, stack + [key])
                merged = merge_behaviors(parent, merged)
        resolved[key] = merged
        return merged

    mocks = []
    for item, path in entries:
        kind = item.get('kind') or 'Behavior'
        if kind == 'Template':
            continue
        merged = resolve(item['key'], [])
        merged['key'] = item['key']
        merged['kind'] = kind
        if kind == 'Behavior':
            exp = merged.get('expect')
            if not isinstance(exp, dict) or not exp:
                raise LoadError('%s: mock %s: expect is required' % (path, item['key']))
        b = Behavior(merged, path, directory)
        if kind == 'Behavior':
            mocks.append(b)
    return mocks


KIND_FIELDS = {
    'Behavior': {'key', 'kind', 'extend', 'expect', 'actions', 'values'},
    'AbstractBehavior': {'key', 'kind', 'expect', 'actions', 'values'},
    'Template': {'key', 'kind', 'template'},
}


def validate_item(item, path):
    key = item.get('key')
    kind = item.get('kind')
    if kind is None or kind == '':
        kind = 'Behavior'
    if not isinstance(kind, str) or kind not in KIND_FIELDS:
        raise LoadError('%s: mock %s: invalid kind %r' % (path, key, kind))
    extra = sorted(str(k) for k in item.keys() if k not in KIND_FIELDS[kind])
    if extra:
        raise LoadError('%s: mock %s: field(s) %s not allowed for kind %s'
                        % (path, key, ', '.join(extra), kind))
    if kind == 'Template':
        t = item.get('template')
        if t is not None and not isinstance(t, (str, int, float, bool)):
            raise LoadError('%s: template %s: template must be a string' % (path, key))
    else:
        v = item.get('values')
        if v is not None and not isinstance(v, dict):
            raise LoadError('%s: mock %s: values must be a mapping' % (path, key))
        e = item.get('expect')
        if e is not None and not isinstance(e, dict):
            raise LoadError('%s: mock %s: expect must be a mapping' % (path, key))
        a = item.get('actions')
        if a is not None and not isinstance(a, list):
            raise LoadError('%s: mock %s: actions must be a list' % (path, key))
        ext = item.get('extend')
        if ext is not None and not isinstance(ext, str):
            raise LoadError('%s: mock %s: extend must be a string' % (path, key))


def _is_zero(v):
    return v is None or v == '' or v == {} or v == [] or v is False or \
        (isinstance(v, (int, float)) and not isinstance(v, bool) and v == 0)


def _deep_merge(parent, child):
    if isinstance(parent, dict) and isinstance(child, dict):
        out = dict(parent)
        for k, v in child.items():
            if k in out:
                out[k] = _deep_merge(out[k], v)
            else:
                out[k] = v
        return out
    if child is None:
        return parent
    return child


def merge_behaviors(parent, child):
    out = {}
    for k in set(parent) | set(child):
        if k == 'extend':
            continue
        pv, cv = parent.get(k), child.get(k)
        if k == 'values':
            v = dict(pv or {}) if isinstance(pv, dict) else {}
            if isinstance(cv, dict):
                v.update(cv)
            out[k] = v
        elif k == 'actions':
            out[k] = list(pv or []) + list(cv or [])
        elif k == 'expect':
            if pv is None:
                out[k] = cv
            elif cv is None:
                out[k] = pv
            else:
                out[k] = _deep_merge(pv, cv)
        else:
            out[k] = pv if _is_zero(cv) else cv
    return out


# ---------------------------------------------------------------------------
# HTTP server
# ---------------------------------------------------------------------------

STATE = {'mocks': []}


def build_context(method, full_path, query, headers, body, params, values=None):
    def param(name):
        return params.get(name, '')
    http_ctx = GoStruct('HTTPContext', {'Params': params, 'Path': full_path},
                        {'Param': param})
    return GoStruct('Context', {
        'HTTPHeader': headers,
        'HTTPBody': body,
        'HTTPPath': full_path,
        'HTTPQueryString': query,
        'HTTPMethod': method,
        'HTTPPathParams': params,
        'HTTPParams': params,
        'PathParams': params,
        'HTTPContext': http_ctx,
        'Values': values if values is not None else {},
    })


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'hmock'
    sys_version = ''

    def version_string(self):
        return 'hmock'

    def log_message(self, fmt, *args):
        pass

    def _read_body(self):
        te = (self.headers.get('Transfer-Encoding') or '').lower()
        if 'chunked' in te:
            chunks = []
            while True:
                line = self.rfile.readline()
                if not line:
                    break
                size = int(line.split(b';')[0].strip() or b'0', 16)
                if size == 0:
                    while True:
                        l2 = self.rfile.readline()
                        if not l2 or l2 in (b'\r\n', b'\n'):
                            break
                    break
                chunks.append(self.rfile.read(size))
                self.rfile.readline()
            return b''.join(chunks)
        try:
            n = int(self.headers.get('Content-Length') or 0)
        except ValueError:
            n = 0
        return self.rfile.read(n) if n > 0 else b''

    def handle_any(self):
        method = self.command.upper()
        raw_body = self._read_body()
        body = raw_body.decode('utf-8', 'replace')
        full_path = self.path
        if full_path.startswith('http://') or full_path.startswith('https://'):
            m = re.match(r'^https?://[^/]*', full_path)
            full_path = full_path[m.end():] or '/'
        path, _, query = full_path.partition('?')
        path = path.split('#', 1)[0]
        upath = unquote(path)
        headers = Header()
        for k, v in self.headers.items():
            headers.add(k, v)
        host = self.headers.get('Host', '')

        status, resp_headers, resp_body = None, [], b''
        handled = False
        for b in STATE['mocks']:
            if b.http is None or b.kind != 'Behavior':
                continue
            if b.method and b.method != method:
                continue
            m = b.regex.fullmatch(upath)
            if not m:
                continue
            params = {}
            for name, val in zip(b.param_names, m.groups()):
                params[name] = val
            ctx = build_context(method, full_path, query, headers, body, params, b.values)
            if b.condition:
                try:
                    out = gotmpl.render(b.condition, ctx)
                except TemplateError as e:
                    log.debug('condition render failed', key=b.key, error=str(e))
                    continue
                if out != 'true':
                    log.debug('condition not met', key=b.key, result=out)
                    continue
            handled = True
            log.debug('behavior matched', key=b.key)
            try:
                status, resp_headers, resp_body = self.run_actions(b, ctx)
            except TemplateError as e:
                log.error('failed to render response', key=b.key, error=str(e))
                status = 500
                resp_headers = [('Content-Type', 'application/json; charset=UTF-8')]
                resp_body = b'{"message":"Internal Server Error"}\n'
            break

        if not handled:
            status = 404
            resp_headers = [('Content-Type', 'text/plain; charset=utf-8')]
            resp_body = b'not found'
        elif status is None:
            status = 200
            resp_headers = []
            resp_body = b''

        self.send_response(status)
        for k, v in resp_headers:
            self.send_header(k, v)
        self.send_header('Content-Length', str(len(resp_body)))
        self.end_headers()
        if method != 'HEAD' and resp_body:
            self.wfile.write(resp_body)
        try:
            self.wfile.flush()
        except Exception:
            pass

        log.info('', http_path=path, http_method=method, http_host=host,
                 http_req=body, http_res=resp_body.decode('utf-8', 'replace'))

    def run_actions(self, b, ctx):
        status, headers, body = None, [], b''
        for kind, spec in b.actions:
            if kind == 'redis':
                for item in spec:
                    try:
                        gotmpl.render(item, ctx)
                    except TemplateError as e:
                        log.error('failed to render redis action', key=b.key, error=str(e))
            elif kind == 'send_http':
                send_http(spec, ctx, b.key)
            elif kind == 'sleep':
                if spec > 0:
                    time.sleep(spec)
            elif kind == 'reply_http':
                hdrs = []
                has_ct = False
                for k, v in spec['headers']:
                    ck = canonical_header_key(k)
                    if ck == 'Content-Length':
                        continue
                    if ck == 'Content-Type':
                        has_ct = True
                    hdrs.append((ck, gotmpl.render(v, ctx)))
                if not has_ct:
                    hdrs.insert(0, ('Content-Type', 'application/json'))
                body = gotmpl.render(spec['body'], ctx).encode('utf-8')
                status = spec['status_code']
                headers = hdrs
        return status, headers, body


for _m in ('GET', 'POST', 'PUT', 'DELETE', 'PATCH', 'HEAD', 'OPTIONS', 'TRACE', 'CONNECT',
           'PROPFIND'):
    setattr(Handler, 'do_' + _m, Handler.handle_any)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    tdir = os.environ.get('HM_TEMPLATES_DIR', './templates')
    host = os.environ.get('HM_HTTP_HOST', '0.0.0.0')
    try:
        port = int(os.environ.get('HM_HTTP_PORT', '9999'))
    except ValueError:
        log.error('invalid HM_HTTP_PORT')
        sys.exit(1)
    try:
        init_redis()
    except Exception as e:
        log.error('failed to init redis', error=str(e))
        sys.exit(1)
    try:
        STATE['mocks'] = load_mocks(tdir)
    except LoadError as e:
        log.error('failed to load mocks', error=str(e))
        sys.exit(1)
    log.info('mocks loaded', count=len(STATE['mocks']), dir=tdir)
    try:
        srv = Server((host, port), Handler)
    except OSError as e:
        log.error('failed to start http server', error=str(e))
        sys.exit(1)
    log.info('starting http server', host=host, port=port)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == '__main__':
    main()
