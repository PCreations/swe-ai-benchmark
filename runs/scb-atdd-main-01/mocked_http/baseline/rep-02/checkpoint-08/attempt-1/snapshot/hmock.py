#!/usr/bin/env python3
"""hmock - a YAML-driven mock server (HTTP, Kafka, AMQP)."""
import datetime
import hashlib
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
import grpcserver
import messaging
import redisstore
import store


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


FILE_CACHE = {}
FILE_CACHE_LOCK = threading.Lock()


def env_bool(name, default):
    v = os.environ.get(name)
    if v is None or v.strip() == '':
        return default
    return v.strip().lower() in ('true', '1', 'yes', 'on', 't', 'y')


def hot_reload_enabled():
    return env_bool('HM_TEMPLATES_DIR_HOT_RELOAD', True)


def read_file_bytes(base_dir, rel):
    """Read a file relative to the templates dir.

    With hot reload disabled, contents are cached for the process lifetime so
    filesystem edits are not observed."""
    fp = os.path.join(base_dir, str(rel))
    cache = not hot_reload_enabled()
    if cache:
        with FILE_CACHE_LOCK:
            if fp in FILE_CACHE:
                return FILE_CACHE[fp]
    with open(fp, 'rb') as f:
        data = f.read()
    if cache:
        with FILE_CACHE_LOCK:
            FILE_CACHE[fp] = data
    return data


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
        self.kafka_topic = None
        kafka = expect.get('kafka')
        if kafka is not None:
            if not isinstance(kafka, dict):
                raise LoadError('mock %s: expect.kafka must be a mapping' % self.key)
            topic = _scalar_str(kafka.get('topic'))
            if topic == '':
                raise LoadError('mock %s: expect.kafka.topic is required' % self.key)
            self.kafka_topic = topic
        self.amqp = None
        amqp = expect.get('amqp')
        if amqp is not None:
            if not isinstance(amqp, dict):
                raise LoadError('mock %s: expect.amqp must be a mapping' % self.key)
            ex = _scalar_str(amqp.get('exchange'))
            rk = _scalar_str(amqp.get('routing_key'))
            q = _scalar_str(amqp.get('queue'))
            if q == '':
                q = rk
            if q == '':
                raise LoadError('mock %s: expect.amqp requires queue or routing_key' % self.key)
            self.amqp = {'exchange': ex, 'routing_key': rk, 'queue': q}
        self.grpc = None
        grpc = expect.get('grpc')
        if grpc is not None:
            if not isinstance(grpc, dict):
                raise LoadError('mock %s: expect.grpc must be a mapping' % self.key)
            svc = _scalar_str(grpc.get('service')).strip()
            meth = _scalar_str(grpc.get('method')).strip()
            if svc == '' or meth == '':
                raise LoadError('mock %s: expect.grpc requires service and method' % self.key)
            self.grpc = (svc, meth)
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
                    try:
                        body = read_file_bytes(base_dir, bff).decode('utf-8', 'replace')
                    except OSError as e:
                        raise LoadError('mock %s: failed to read body_from_file %s: %s'
                                        % (self.key, bff, e))
                binary, bfname = self._load_binary(r, body, base_dir)
                hdrs = []
                for k, v in headers.items():
                    if isinstance(v, bool):
                        v = 'true' if v else 'false'
                    hdrs.append((str(k), '' if v is None else str(v)))
                self.actions.append(('reply_http', {'status_code': sc, 'headers': hdrs, 'body': body,
                                                    'binary': binary,
                                                    'binary_file_name': bfname}))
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
            if 'publish_kafka' in a:
                r = a.get('publish_kafka')
                if not isinstance(r, dict):
                    raise LoadError('mock %s: publish_kafka must be a mapping' % self.key)
                topic = _scalar_str(r.get('topic'))
                if topic == '':
                    raise LoadError('mock %s: publish_kafka.topic is required' % self.key)
                payload = self._load_payload(r, base_dir, 'publish_kafka')
                self.actions.append(('publish_kafka', {'topic': topic, 'payload': payload}))
            if 'reply_grpc' in a:
                r = a.get('reply_grpc')
                if not isinstance(r, dict):
                    raise LoadError('mock %s: reply_grpc must be a mapping' % self.key)
                payload = self._load_payload(r, base_dir, 'reply_grpc')
                headers = r.get('headers') or {}
                if not isinstance(headers, dict):
                    raise LoadError('mock %s: reply_grpc.headers must be a mapping' % self.key)
                self.actions.append(('reply_grpc', {
                    'payload': payload,
                    'headers': [(str(k), _scalar_str(v)) for k, v in headers.items()]}))
            if 'publish_amqp' in a:
                r = a.get('publish_amqp')
                if not isinstance(r, dict):
                    raise LoadError('mock %s: publish_amqp must be a mapping' % self.key)
                ex = _scalar_str(r.get('exchange'))
                rk = _scalar_str(r.get('routing_key'))
                if ex == '' and 'exchange' not in r:
                    raise LoadError('mock %s: publish_amqp.exchange is required' % self.key)
                if rk == '' and 'routing_key' not in r:
                    raise LoadError('mock %s: publish_amqp.routing_key is required' % self.key)
                payload = self._load_payload(r, base_dir, 'publish_amqp')
                self.actions.append(('publish_amqp', {'exchange': ex, 'routing_key': rk,
                                                      'payload': payload}))
        if replies > 1:
            raise LoadError('mock %s: only one reply_http action is allowed' % self.key)


    def _load_payload(self, r, base_dir, what):
        payload = _scalar_str(r.get('payload'))
        pff = r.get('payload_from_file')
        if payload == '' and pff not in (None, ''):
            try:
                payload = read_file_bytes(base_dir, pff).decode('utf-8', 'replace')
            except OSError as e:
                raise LoadError('mock %s: failed to read %s.payload_from_file %s: %s'
                                % (self.key, what, pff, e))
        elif payload == '' and 'payload' not in r:
            raise LoadError('mock %s: %s.payload or payload_from_file is required'
                            % (self.key, what))
        return payload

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
            try:
                body = read_file_bytes(base_dir, bff).decode('utf-8', 'replace')
            except OSError as e:
                raise LoadError('mock %s: failed to read body_from_file %s: %s'
                                % (self.key, bff, e))
        binary, bfname = self._load_binary(r, body, base_dir)
        bpath = r.get('body_from_binary_file')
        if binary is not None and not bfname:
            bfname = os.path.basename(str(bpath))
        return {'url': str(url), 'method': str(method).upper(),
                'headers': [(str(k), _scalar_str(v)) for k, v in headers.items()],
                'body': body, 'binary': binary, 'binary_file_name': bfname}

    def _load_binary(self, r, body, base_dir):
        bpath = r.get('body_from_binary_file')
        bfname = _scalar_str(r.get('binary_file_name'))
        if body != '' or bpath in (None, ''):
            return None, bfname
        try:
            return read_file_bytes(base_dir, bpath), bfname
        except OSError as e:
            raise LoadError('mock %s: failed to read body_from_binary_file %s: %s'
                            % (self.key, bpath, e))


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
# Per-thread backend override (used by the dry-run evaluate endpoint).
REDIS_LOCAL = threading.local()


def _redis_backend():
    b = getattr(REDIS_LOCAL, 'backend', None)
    return b if b is not None else REDIS['backend']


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
    conv = [a if isinstance(a, str) else strval(a) for a in args]
    for a in conv:
        if a.startswith(store.RESERVED_PREFIX):
            log.error('redisDo blocked: reserved keyspace', command=name, key=a)
            raise TemplateError('access to reserved keyspace %s* is not allowed'
                                % store.INTERNAL_PREFIX)
    try:
        res = _redis_backend().do(name, *conv)
    except Exception as e:
        log.error('redisDo failed', command=name, error=str(e))
        return ''
    if isinstance(res, list) and name.upper() in ('KEYS', 'SCAN'):
        res = _filter_internal(res)
    return redisstore.result_string(res)


def _filter_internal(res):
    out = []
    for x in res:
        if isinstance(x, list):
            out.append(_filter_internal(x))
        elif isinstance(x, str) and x.startswith(store.RESERVED_PREFIX):
            continue
        else:
            out.append(x)
    return out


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
    binary = spec.get('binary')
    log_body = body
    if binary is not None:
        if method == 'POST':
            part_ct = 'application/octet-stream'
            rest = []
            for k, v in hdrs:
                if canonical_header_key(k) == 'Content-Type':
                    part_ct = v
                else:
                    rest.append((k, v))
            boundary = 'hmockboundary' + os.urandom(12).hex()
            fname = spec.get('binary_file_name') or 'file'
            fname_q = fname.replace('\\', '\\\\').replace('"', '\\"')
            head = ('--%s\r\nContent-Disposition: form-data; name="file"; filename="%s"\r\n'
                    'Content-Type: %s\r\n\r\n' % (boundary, fname_q, part_ct))
            data = head.encode('utf-8') + binary + ('\r\n--%s--\r\n' % boundary).encode('utf-8')
            hdrs = rest + [('Content-Type', 'multipart/form-data; boundary=%s' % boundary)]
        else:
            data = binary
        log_body = '<binary %d bytes>' % len(binary)
    else:
        data = body.encode('utf-8') if (body != '' or method in ('POST', 'PUT', 'PATCH')) else None
    try:
        req = urllib.request.Request(url, data=data, method=method)
        for k, v in hdrs:
            req.headers[canonical_header_key(k)] = v
        if data is not None:
            req.headers['Content-Length'] = str(len(data))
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
             http_req=log_body, http_res=rbody.decode('utf-8', 'replace'))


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


def collect_fs_items(directory):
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
    return raw_items


def build_mocks(raw_items, directory, quiet=False):
    """Validate, de-duplicate (last wins) and resolve raw items.

    Returns (mocks, named_templates, definitions)."""
    entries = []
    index = {}
    for item, path in raw_items:
        if not isinstance(item, dict):
            raise LoadError('%s: each mock must be a mapping' % path)
        key = item.get('key')
        if not isinstance(key, str) or key.strip() == '':
            raise LoadError('%s: mock key is required and must be a non-empty string' % path)
        validate_item(item, path)
        if key in index:
            if not quiet:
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
                if not quiet:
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
    return mocks, templates, [it for it, _p in entries]


def load_mocks(directory):
    mocks, templates, _defs = build_mocks(collect_fs_items(directory), directory)
    gotmpl.set_named_templates(templates)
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
# Active mock set (filesystem + persisted API mocks)
# ---------------------------------------------------------------------------

STATE = {'mocks': [], 'defs': [], 'fs_items': [], 'dir': './templates',
         'store': None, 'snapshot': None}
STATE_LOCK = threading.RLock()
RELOAD_INTERVAL = 1.0


def _combined_items(base, sets):
    items = list(STATE['fs_items'])
    items.extend((m, 'api') for m in base)
    for set_key, ms in sets:
        items.extend((m, 'template_set:%s' % set_key) for m in ms)
    return items


def _snapshot():
    st = STATE['store']
    if st is None:
        return [], []
    return st.snapshot()


def _store_file_path():
    st = STATE['store']
    kv = getattr(st, 'kv', None) if st is not None else None
    p = getattr(kv, 'path', None)
    return os.path.abspath(p) if p else None


def fs_signature(directory):
    """Cheap fingerprint of every file under the templates directory."""
    sig = []
    skip = _store_file_path()
    if not os.path.isdir(directory):
        return sig
    for root, dirs, files in os.walk(directory):
        dirs.sort()
        for name in sorted(files):
            p = os.path.join(root, name)
            ap = os.path.abspath(p)
            if ap == skip or name.startswith('.hmock_store'):
                continue
            try:
                stt = os.stat(p)
            except OSError:
                continue
            digest = ''
            if stt.st_size <= 4 * 1024 * 1024:
                try:
                    with open(p, 'rb') as f:
                        digest = hashlib.md5(f.read()).hexdigest()
                except OSError:
                    pass
            sig.append([os.path.relpath(p, directory), stt.st_mtime_ns, stt.st_size, digest])
    return sig


def _refresh_fs(quiet):
    """Re-scan the templates directory if it changed (hot reload)."""
    if not hot_reload_enabled():
        return
    sig = fs_signature(STATE['dir'])
    if sig == STATE.get('fs_sig'):
        return
    try:
        items = collect_fs_items(STATE['dir'])
    except LoadError as e:
        log.error('failed to reload templates directory', error=str(e))
        STATE['fs_sig'] = sig
        return
    STATE['fs_items'] = items
    STATE['fs_sig'] = sig


def reload_state(force=False, quiet=False):
    """Rebuild the active mock set from filesystem items and the store."""
    with STATE_LOCK:
        _refresh_fs(quiet)
        try:
            base, sets = _snapshot()
        except Exception as e:
            log.error('failed to read persisted mocks', error=str(e))
            return False
        snap = json.dumps([base, sets, STATE.get('fs_sig')], default=str, sort_keys=True)
        if not force and snap == STATE['snapshot']:
            return False
        try:
            mocks, templates, defs = build_mocks(_combined_items(base, sets),
                                                 STATE['dir'], quiet=quiet)
        except LoadError as e:
            log.error('failed to reload mocks', error=str(e))
            STATE['snapshot'] = snap
            return False
        gotmpl.set_named_templates(templates)
        STATE['mocks'] = mocks
        STATE['defs'] = defs
        STATE['snapshot'] = snap
        log.info('mocks reloaded', count=len(mocks), api=len(base), sets=len(sets))
        return True


def validate_candidate(base, sets):
    build_mocks(_combined_items(base, sets), STATE['dir'], quiet=True)


def reload_loop():
    while True:
        time.sleep(RELOAD_INTERVAL)
        try:
            reload_state(quiet=True)
        except Exception as e:
            log.error('reload failed', error=str(e))


def init_store():
    kind = (os.environ.get('HM_REDIS_TYPE') or 'memory').strip().lower()
    if kind == 'redis':
        kv = store.RedisKV(REDIS['backend'])
    else:
        path = os.environ.get('HM_STORE_FILE') or \
            os.path.join(STATE['dir'], '.hmock_store.json')
        kv = store.FileKV(path)
    STATE['store'] = store.MockStore(kv)


# ---------------------------------------------------------------------------
# Admin server
# ---------------------------------------------------------------------------

def parse_mock_body(raw):
    text = raw.decode('utf-8', 'replace')
    if text.strip() == '':
        raise LoadError('request body is empty')
    try:
        docs = [d for d in yaml.safe_load_all(text) if d is not None]
    except Exception as e:
        raise LoadError('invalid request body: %s' % e)
    items = []
    for doc in docs:
        if isinstance(doc, dict):
            doc = [doc]
        if not isinstance(doc, list):
            raise LoadError('expected a list of mocks')
        for it in doc:
            if it is None:
                continue
            if not isinstance(it, dict):
                raise LoadError('each mock must be a mapping')
            key = it.get('key')
            if not isinstance(key, str) or key.strip() == '':
                raise LoadError('mock key is required and must be a non-empty string')
            validate_item(it, 'request')
            items.append(it)
    if not items:
        raise LoadError('no mocks in request body')
    return items


def uses_grpc(b):
    return b.grpc is not None or any(k == 'reply_grpc' for k, _s in b.actions)


# ---------------------------------------------------------------------------
# Dry-run evaluation
# ---------------------------------------------------------------------------

class EvalError(Exception):
    pass


def _ctx_str(d, name, field):
    v = d.get(field)
    if v is None:
        return ''
    if isinstance(v, (dict, list)):
        if field in ('payload', 'body'):
            return json.dumps(v)
        raise EvalError('context.%s.%s must be a string' % (name, field))
    return _scalar_str(v)


def _ctx_headers(d, name):
    h = d.get('headers')
    out = Header()
    if h is None:
        return out
    if not isinstance(h, dict):
        raise EvalError('context.%s.headers must be a string map' % name)
    for k, v in h.items():
        if isinstance(v, list):
            for x in v:
                out.add(str(k), _scalar_str(x))
        else:
            out.add(str(k), _scalar_str(v))
    return out


def _require(d, fields, where):
    for f in fields:
        if _scalar_str(d.get(f)).strip() == '':
            raise EvalError('%s.%s is required' % (where, f))


def evaluate_mock(mock, context):
    """Validate and dry-run evaluate a mock against simulated contexts."""
    if not isinstance(mock, dict):
        raise EvalError('mock is required and must be an object')
    key = mock.get('key')
    if not isinstance(key, str) or key.strip() == '':
        raise EvalError('mock.key is required')
    if not isinstance(context, dict):
        raise EvalError('context is required and must be an object')
    exp = mock.get('expect')
    if not isinstance(exp, dict):
        raise EvalError('mock.expect is required')
    channels = [c for c in ('http', 'kafka', 'amqp', 'grpc') if exp.get(c) is not None]
    if not channels:
        raise EvalError('mock.expect must include one of http, kafka, amqp, grpc')
    for c in channels:
        if not isinstance(exp[c], dict):
            raise EvalError('mock.expect.%s must be an object' % c)
    if 'http' in channels:
        _require(exp['http'], ('method', 'path'), 'mock.expect.http')
    if 'kafka' in channels:
        _require(exp['kafka'], ('topic',), 'mock.expect.kafka')
    if 'amqp' in channels:
        _require(exp['amqp'], ('exchange', 'routing_key'), 'mock.expect.amqp')
    if 'grpc' in channels:
        _require(exp['grpc'], ('service', 'method'), 'mock.expect.grpc')
    ctxs = {}
    for c in channels:
        name = c + '_context'
        sub = context.get(name)
        if not isinstance(sub, dict):
            raise EvalError('context.%s is required for expect.%s' % (name, c))
    for c in ('http', 'kafka', 'amqp', 'grpc'):
        sub = context.get(c + '_context')
        if sub is not None:
            if not isinstance(sub, dict):
                raise EvalError('context.%s_context must be an object' % c)
            ctxs[c] = sub
    item = dict(mock)
    item.pop('extend', None)
    if item.get('kind') in (None, ''):
        item['kind'] = 'Behavior'
    try:
        validate_item(item, 'evaluate')
        b = Behavior(item, 'evaluate', STATE['dir'])
    except LoadError as e:
        raise EvalError(str(e))

    # Build the merged template context.
    fields = {
        'HTTPHeader': Header(), 'HTTPBody': '', 'HTTPPath': '', 'HTTPQueryString': '',
        'HTTPMethod': '', 'KafkaTopic': '', 'KafkaPayload': '',
        'AMQPExchange': '', 'AMQPRoutingKey': '', 'AMQPQueue': '', 'AMQPPayload': '',
        'GRPCService': '', 'GRPCMethod': '', 'GRPCPayload': '', 'GRPCHeader': Header(),
    }
    params = {}
    passed = True
    if 'http' in ctxs:
        h = ctxs['http']
        method = _ctx_str(h, 'http_context', 'method').upper()
        path = _ctx_str(h, 'http_context', 'path')
        qs = _ctx_str(h, 'http_context', 'query_string')
        if '?' in path:
            path, _, q2 = path.partition('?')
            if not qs:
                qs = q2
        if qs.startswith('?'):
            qs = qs[1:]
        full = path + ('?' + qs if qs else '')
        fields.update({'HTTPHeader': _ctx_headers(h, 'http_context'),
                       'HTTPBody': _ctx_str(h, 'http_context', 'body'),
                       'HTTPPath': full, 'HTTPQueryString': qs, 'HTTPMethod': method})
        if b.http is not None:
            m = b.regex.fullmatch(unquote(path)) if path else None
            if (b.method and b.method != method) or not m:
                passed = False
            else:
                params = dict(zip(b.param_names, m.groups()))
    if 'kafka' in ctxs:
        k = ctxs['kafka']
        fields.update({'KafkaTopic': _ctx_str(k, 'kafka_context', 'topic'),
                       'KafkaPayload': _ctx_str(k, 'kafka_context', 'payload')})
        if b.kafka_topic is not None and b.kafka_topic != fields['KafkaTopic']:
            passed = False
    if 'amqp' in ctxs:
        a = ctxs['amqp']
        ex = _ctx_str(a, 'amqp_context', 'exchange')
        rk = _ctx_str(a, 'amqp_context', 'routing_key')
        q = _ctx_str(a, 'amqp_context', 'queue')
        fields.update({'AMQPExchange': ex, 'AMQPRoutingKey': rk, 'AMQPQueue': q,
                       'AMQPPayload': _ctx_str(a, 'amqp_context', 'payload')})
        if b.amqp is not None:
            want = b.amqp
            if want['exchange'] != ex or not messaging.routing_key_matches(
                    want['routing_key'], rk) or want['queue'] != (q or rk):
                passed = False
    if 'grpc' in ctxs:
        g = ctxs['grpc']
        fields.update({'GRPCService': _ctx_str(g, 'grpc_context', 'service'),
                       'GRPCMethod': _ctx_str(g, 'grpc_context', 'method'),
                       'GRPCPayload': _ctx_str(g, 'grpc_context', 'payload'),
                       'GRPCHeader': _ctx_headers(g, 'grpc_context')})
        if b.grpc is not None and b.grpc != (fields['GRPCService'], fields['GRPCMethod']):
            passed = False
    if not passed:
        return {'expect_passed': False, 'condition_passed': False,
                'condition_rendered': '', 'actions_performed': []}

    def param(name):
        return params.get(name, '')
    fields.update({
        'HTTPPathParams': params, 'HTTPParams': params, 'PathParams': params,
        'HTTPContext': GoStruct('HTTPContext', {'Params': params,
                                                'Path': fields['HTTPPath']},
                                {'Param': param}),
        'Values': b.values,
    })
    ctx = GoStruct('Context', fields)

    REDIS_LOCAL.backend = redisstore.MemoryRedis()
    try:
        rendered = ''
        if b.condition:
            try:
                rendered = gotmpl.render(b.condition, ctx)
            except TemplateError as e:
                rendered = str(e)
                return {'expect_passed': True, 'condition_passed': False,
                        'condition_rendered': rendered, 'actions_performed': []}
            if rendered != 'true':
                return {'expect_passed': True, 'condition_passed': False,
                        'condition_rendered': rendered, 'actions_performed': []}
        performed = []
        for kind, spec in b.actions:
            try:
                if kind == 'reply_http':
                    performed.append({'reply_http_action_performed': _dry_reply(spec, ctx)})
                elif kind == 'publish_kafka':
                    performed.append({'publish_kafka_action_performed': {
                        'topic': spec['topic'],
                        'payload': gotmpl.render(spec['payload'], ctx)}})
            except TemplateError as e:
                raise EvalError('failed to render %s action: %s' % (kind, e))
        return {'expect_passed': True, 'condition_passed': True,
                'condition_rendered': rendered, 'actions_performed': performed}
    finally:
        REDIS_LOCAL.backend = None


def _dry_reply(spec, ctx):
    hdrs = {}
    ct = None
    for k, v in spec['headers']:
        ck = canonical_header_key(k)
        if ck == 'Content-Length':
            continue
        val = gotmpl.render(v, ctx)
        if ck == 'Content-Type':
            ct = val
        hdrs[ck] = val
    if ct is None:
        ct = 'application/json'
        hdrs['Content-Type'] = ct
    if spec.get('binary') is not None:
        raw = spec['binary']
        if spec.get('binary_file_name'):
            hdrs['Content-Disposition'] = 'inline; filename="%s"' % spec['binary_file_name']
        body = raw.decode('utf-8', 'replace')
    else:
        body = gotmpl.render(spec['body'], ctx)
        raw = body.encode('utf-8')
    hdrs['Content-Length'] = str(len(raw))
    return {'status_code': str(spec['status_code']), 'content_type': ct,
            'body': body, 'headers': hdrs}


def evaluate_request(raw):
    text = raw.decode('utf-8', 'replace')
    try:
        req = json.loads(text) if text.strip() else None
    except ValueError:
        try:
            req = yaml.safe_load(text)
        except Exception as e:
            return 400, {'message': 'invalid request body: %s' % e}
    if not isinstance(req, dict):
        return 400, {'message': 'request body must be an object with mock and context'}
    try:
        return 200, evaluate_mock(req.get('mock'), req.get('context'))
    except EvalError as e:
        return 400, {'message': str(e)}


class AdminHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'hmock'
    sys_version = ''

    def version_string(self):
        return 'hmock'

    def log_message(self, fmt, *args):
        pass

    _read_body = None  # set below (shared with Handler)

    def _send(self, status, obj=None):
        if obj is None:
            body = b''
        else:
            body = (json.dumps(obj, default=str, ensure_ascii=False) + '\n').encode('utf-8')
        self.send_response(status)
        if status != 204:
            self.send_header('Content-Type', 'application/json; charset=UTF-8')
            self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if body and self.command != 'HEAD' and status != 204:
            self.wfile.write(body)
        try:
            self.wfile.flush()
        except Exception:
            pass

    def handle_admin(self):
        method = self.command.upper()
        raw = self._read_body()
        path = self.path.split('?', 1)[0].split('#', 1)[0]
        if len(path) > 1:
            path = path.rstrip('/')
        parts = [unquote(p) for p in path.split('/')[1:]]
        try:
            status, obj = self.route(method, parts, raw)
        except Exception as e:
            log.error('admin request failed', error=str(e), path=path, method=method)
            status, obj = 500, {'message': str(e)}
        self._send(status, obj)
        log.info('admin request', http_path=path, http_method=method, status=status)

    def route(self, method, parts, raw):
        if parts[:2] != ['api', 'v1'] or len(parts) < 3:
            return 404, {'message': 'Not Found'}
        res = parts[2]
        rest = parts[3:]
        st = STATE['store']
        if res == 'health' and not rest:
            if method in ('GET', 'HEAD'):
                return 200, {'status': 'OK'}
            return 405, {'message': 'Method Not Allowed'}
        if res == 'evaluate' and not rest:
            if method != 'POST':
                return 405, {'message': 'Method Not Allowed'}
            return evaluate_request(raw)
        if res == 'templates' and not rest:
            if method == 'GET':
                with STATE_LOCK:
                    reload_state(quiet=True)
                    return 200, list(STATE['defs'])
            if method == 'POST':
                try:
                    items = parse_mock_body(raw)
                except LoadError as e:
                    return 400, {'message': str(e)}
                with STATE_LOCK:
                    base, sets = _snapshot()
                    cand = list(base)
                    idx = dict((m.get('key'), i) for i, m in enumerate(cand))
                    for m in items:
                        if m['key'] in idx:
                            cand[idx[m['key']]] = m
                        else:
                            idx[m['key']] = len(cand)
                            cand.append(m)
                    try:
                        validate_candidate(cand, sets)
                    except LoadError as e:
                        return 400, {'message': str(e)}
                    st.upsert_templates(items)
                    reload_state(force=True)
                return 200, items
            if method == 'DELETE':
                with STATE_LOCK:
                    st.delete_templates()
                    reload_state(force=True)
                return 204, None
            return 405, {'message': 'Method Not Allowed'}
        if res == 'templates' and len(rest) == 1:
            if method == 'DELETE':
                with STATE_LOCK:
                    if not st.delete_template(rest[0]):
                        return 404, {'message': 'template %s not found' % rest[0]}
                    reload_state(force=True)
                return 204, None
            return 405, {'message': 'Method Not Allowed'}
        if res == 'template_sets' and len(rest) == 1 and rest[0] != '':
            set_key = rest[0]
            if method == 'POST':
                try:
                    items = parse_mock_body(raw)
                except LoadError as e:
                    return 400, {'message': str(e)}
                with STATE_LOCK:
                    base, sets = _snapshot()
                    cand = [(k, v) for k, v in sets if k != set_key]
                    cand.append((set_key, items))
                    cand.sort(key=lambda kv: kv[0])
                    try:
                        validate_candidate(base, cand)
                    except LoadError as e:
                        return 400, {'message': str(e)}
                    st.put_set(set_key, items)
                    reload_state(force=True)
                return 200, items
            if method == 'DELETE':
                with STATE_LOCK:
                    st.delete_set(set_key)
                    reload_state(force=True)
                return 204, None
            return 405, {'message': 'Method Not Allowed'}
        return 404, {'message': 'Not Found'}


for _m in ('GET', 'POST', 'PUT', 'DELETE', 'PATCH', 'HEAD', 'OPTIONS'):
    setattr(AdminHandler, 'do_' + _m, AdminHandler.handle_admin)


# ---------------------------------------------------------------------------
# HTTP server
# ---------------------------------------------------------------------------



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


def run_actions(b, ctx, grpc_out=None):
    status, headers, body = None, [], b''
    for kind, spec in b.actions:
        if kind == 'reply_grpc':
            if grpc_out is not None:
                grpc_out['payload'] = gotmpl.render(spec['payload'], ctx)
                grpc_out['headers'] = [(k, gotmpl.render(v, ctx)) for k, v in spec['headers']]
            continue
        if kind == 'redis':
            for item in spec:
                try:
                    gotmpl.render(item, ctx)
                except TemplateError as e:
                    log.error('failed to render redis action', key=b.key, error=str(e))
        elif kind == 'send_http':
            send_http(spec, ctx, b.key)
        elif kind == 'publish_kafka':
            try:
                payload = gotmpl.render(spec['payload'], ctx)
            except TemplateError as e:
                log.error('failed to render publish_kafka', key=b.key, error=str(e))
                continue
            messaging.publish_kafka(spec['topic'], payload)
        elif kind == 'publish_amqp':
            try:
                payload = gotmpl.render(spec['payload'], ctx)
            except TemplateError as e:
                log.error('failed to render publish_amqp', key=b.key, error=str(e))
                continue
            messaging.publish_amqp(spec['exchange'], spec['routing_key'], payload)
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
            if spec.get('binary') is not None:
                body = spec['binary']
                if spec.get('binary_file_name'):
                    hdrs = [(k, v) for k, v in hdrs if k != 'Content-Disposition']
                    hdrs.append(('Content-Disposition',
                                 'inline; filename="%s"' % spec['binary_file_name']))
            else:
                body = gotmpl.render(spec['body'], ctx).encode('utf-8')
            status = spec['status_code']
            headers = hdrs
    return status, headers, body


def build_kafka_context(topic, payload, values=None):
    return GoStruct('Context', {
        'KafkaTopic': topic,
        'KafkaPayload': payload,
        'Values': values if values is not None else {},
    })


def build_amqp_context(exchange, routing_key, queue, payload, values=None):
    return GoStruct('Context', {
        'AMQPExchange': exchange,
        'AMQPRoutingKey': routing_key,
        'AMQPQueue': queue,
        'AMQPPayload': payload,
        'Values': values if values is not None else {},
    })


def build_grpc_context(service, method, payload, headers, values=None):
    return GoStruct('Context', {
        'GRPCService': service,
        'GRPCMethod': method,
        'GRPCPayload': payload,
        'GRPCHeader': headers,
        'Values': values if values is not None else {},
    })


def run_grpc_behavior(b, ctx):
    out = {}
    run_actions(b, ctx, grpc_out=out)
    return out.get('payload'), out.get('headers') or []


def condition_met(b, ctx):
    if not b.condition:
        return True
    try:
        out = gotmpl.render(b.condition, ctx)
    except TemplateError as e:
        log.debug('condition render failed', key=b.key, error=str(e))
        return False
    if out != 'true':
        log.debug('condition not met', key=b.key, result=out)
        return False
    return True


def dispatch_message_behavior(b, ctx):
    try:
        run_actions(b, ctx)
    except TemplateError as e:
        log.error('failed to execute actions', key=b.key, error=str(e))


messaging.HOOKS.update({
    'log': log,
    'mocks': lambda: STATE['mocks'],
    'dispatch': dispatch_message_behavior,
    'kafka_ctx': build_kafka_context,
    'amqp_ctx': build_amqp_context,
    'condition': condition_met,
})


grpcserver.HOOKS.update({
    'log': log,
    'mocks': lambda: STATE['mocks'],
    'ctx': build_grpc_context,
    'condition': condition_met,
    'run': run_grpc_behavior,
})


CORS_HEADERS = [
    ('Access-Control-Allow-Origin', '*'),
    ('Access-Control-Allow-Methods', '*'),
    ('Access-Control-Allow-Headers', '*'),
    ('Access-Control-Allow-Credentials', 'true'),
]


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

        cors = env_bool('HM_CORS_ENABLED', False)
        if not handled:
            if cors and method == 'OPTIONS':
                status, resp_headers, resp_body = 200, [], b''
            else:
                status = 404
                resp_headers = [('Content-Type', 'text/plain; charset=utf-8')]
                resp_body = b'not found'
        elif status is None:
            status = 200
            resp_headers = []
            resp_body = b''

        if cors:
            present = set(canonical_header_key(k) for k, _v in resp_headers)
            for k, v in CORS_HEADERS:
                if k not in present:
                    resp_headers.append((k, v))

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
        return run_actions(b, ctx)


for _m in ('GET', 'POST', 'PUT', 'DELETE', 'PATCH', 'HEAD', 'OPTIONS', 'TRACE', 'CONNECT',
           'PROPFIND'):
    setattr(Handler, 'do_' + _m, Handler.handle_any)

AdminHandler._read_body = Handler._read_body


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
    STATE['dir'] = tdir
    try:
        STATE['fs_sig'] = fs_signature(tdir) if hot_reload_enabled() else None
        STATE['fs_items'] = collect_fs_items(tdir)
        mocks, templates, defs = build_mocks(STATE['fs_items'], tdir)
    except LoadError as e:
        log.error('failed to load mocks', error=str(e))
        sys.exit(1)
    gotmpl.set_named_templates(templates)
    STATE['mocks'], STATE['defs'] = mocks, defs
    log.info('mocks loaded', count=len(STATE['mocks']), dir=tdir)
    try:
        init_store()
        reload_state(force=True, quiet=True)
    except Exception as e:
        log.error('failed to load persisted mocks', error=str(e))

    grpc_srv = None
    if grpcserver.grpc_enabled():
        if any(uses_grpc(b) for b in STATE['mocks']):
            try:
                grpcserver.configure_descriptors(tdir)
            except grpcserver.DescriptorError as e:
                log.error('failed to load grpc descriptor sets', error=str(e))
                sys.exit(1)
            for b in STATE['mocks']:
                if b.grpc is not None:
                    try:
                        grpcserver.DESC['value'].method(*b.grpc)
                    except grpcserver.DescriptorError as e:
                        log.error('invalid grpc mock', key=b.key, error=str(e))
                        sys.exit(1)
        ghost = os.environ.get('HM_GRPC_HOST') or '0.0.0.0'
        try:
            gport = int(os.environ.get('HM_GRPC_PORT') or '50051')
            grpc_srv = grpcserver.GRPCServer(ghost, gport, tdir)
        except (ValueError, OSError) as e:
            log.error('failed to start grpc server', error=str(e))
            sys.exit(1)
        log.info('starting grpc server', host=ghost, port=gport)
        threading.Thread(target=grpc_srv.serve_forever, daemon=True).start()

    if messaging.kafka_enabled() or messaging.amqp_enabled():
        log.info('starting message consumers', kafka=messaging.kafka_enabled(),
                 amqp=messaging.amqp_enabled())
        messaging.start()

    admin_enabled = (os.environ.get('HM_ADMIN_HTTP_ENABLED') or 'true').strip().lower() \
        not in ('false', '0', 'no', 'off', 'f')
    admin_host = os.environ.get('HM_ADMIN_HTTP_HOST', '0.0.0.0')
    try:
        admin_port = int(os.environ.get('HM_ADMIN_HTTP_PORT', '9998'))
    except ValueError:
        log.error('invalid HM_ADMIN_HTTP_PORT')
        sys.exit(1)

    try:
        srv = Server((host, port), Handler)
    except OSError as e:
        log.error('failed to start http server', error=str(e))
        sys.exit(1)
    admin = None
    if admin_enabled:
        try:
            admin = Server((admin_host, admin_port), AdminHandler)
        except OSError as e:
            log.error('failed to start admin http server', error=str(e))
            sys.exit(1)
        log.info('starting admin http server', host=admin_host, port=admin_port)
        threading.Thread(target=admin.serve_forever, daemon=True).start()
    threading.Thread(target=reload_loop, daemon=True).start()
    log.info('starting http server', host=host, port=port)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        if admin is not None:
            admin.server_close()


if __name__ == '__main__':
    main()
