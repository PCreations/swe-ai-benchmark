#!/usr/bin/env python3
"""hmock - a YAML driven mock server (HTTP)."""

import atexit
import datetime
import http.client
import json
import logging
import os
import queue
import re
import signal
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
# Pure-Python copies of the Kafka/AMQP/gRPC client libraries (pinned, known
# to work on all supported Python versions). They take precedence over
# whatever happens to be installed: older installed releases (e.g.
# kafka-python 2.0.x, pika < 1.3) cannot be imported on recent Pythons.
_VENDOR_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), '_vendor')
if os.path.isdir(_VENDOR_DIR):
    sys.path.insert(1, _VENDOR_DIR)

import yaml  # noqa: E402

from gotemplate import (TemplateError, render, install_global_templates,  # noqa: E402
                        parse_global_templates)
import redisstore  # noqa: E402


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

_LEVELS = {'debug': 10, 'info': 20, 'warn': 30, 'warning': 30, 'error': 40,
           'fatal': 50, 'panic': 50}
class _StreamWriter(object):
    """Writes log lines to a stream from a dedicated thread. Callers wait a
    bounded time for their line to be written, so logs are normally visible
    before the response is sent, while an undrained pipe can never block
    request handling for long."""

    WAIT = 2.0

    def __init__(self, getter, name):
        self.getter = getter
        self.queue = queue.Queue()
        self.stuck = False
        t = threading.Thread(target=self._run, name=name, daemon=True)
        t.start()

    def _run(self):
        while True:
            line, done = self.queue.get()
            try:
                stream = self.getter()
                stream.write(line)
                stream.flush()
            except Exception:
                pass
            finally:
                done.set()
                self.queue.task_done()
                if self.queue.unfinished_tasks == 0:
                    self.stuck = False

    MAX_BACKLOG = 20000

    def write(self, line):
        if self.stuck and self.queue.unfinished_tasks > self.MAX_BACKLOG:
            # The stream is not drained (e.g. an unread pipe): drop the line
            # rather than buffering without bound.
            return
        done = threading.Event()
        self.queue.put((line, done))
        if not self.stuck and not done.wait(self.WAIT) and not done.is_set():
            self.stuck = True

    def drain(self, timeout):
        deadline = time.time() + timeout
        while self.queue.unfinished_tasks and time.time() < deadline:
            time.sleep(0.01)


def _same_file(a, b):
    try:
        sa, sb = os.fstat(a.fileno()), os.fstat(b.fileno())
        return (sa.st_dev, sa.st_ino) == (sb.st_dev, sb.st_ino)
    except Exception:
        return False


_WRITERS = [_StreamWriter(lambda: sys.stdout, 'stdout-log')]
if not _same_file(sys.stdout, sys.stderr):
    _WRITERS.append(_StreamWriter(lambda: sys.stderr, 'stderr-log'))
_LOG_LOCK = threading.Lock()


def _drain_logs(timeout=2.0, others=None):
    """Wait for pending log lines. stdout (the primary log stream) gets the
    whole budget; the other streams share `others` seconds at most."""
    deadline = time.time() + timeout
    _WRITERS[0].drain(timeout)
    rest = max(0.0, deadline - time.time())
    if others is not None:
        rest = min(rest, others)
    end = time.time() + rest
    for w in _WRITERS[1:]:
        w.drain(max(0.0, end - time.time()))


atexit.register(_drain_logs)


class Logger(object):
    def __init__(self, level='info'):
        self.level = _LEVELS.get(str(level).strip().lower(), 20)

    def log(self, level, msg, **fields):
        if _LEVELS[level] < self.level:
            return
        rec = {'level': 'warning' if level == 'warn' else level, 'msg': msg,
               'time': datetime.datetime.now(datetime.timezone.utc).astimezone().isoformat()}
        rec.update(fields)
        line = json.dumps(rec, default=str, separators=(',', ':')) + '\n'
        with _LOG_LOCK:
            for w in _WRITERS:
                w.write(line)

    def debug(self, msg, **f):
        self.log('debug', msg, **f)

    def info(self, msg, **f):
        self.log('info', msg, **f)

    def warn(self, msg, **f):
        self.log('warn', msg, **f)

    def error(self, msg, **f):
        self.log('error', msg, **f)


log = Logger(os.environ.get('HM_LOG_LEVEL', 'info'))


class _LibLogHandler(logging.Handler):
    """Forwards records of third-party libraries (kafka-python, pika...)
    to the server logger. Without it Python's last-resort handler writes
    them synchronously to stderr, which blocks the calling (broker client)
    thread forever when stderr is a pipe nobody reads."""

    def emit(self, record):
        try:
            msg = record.getMessage()
        except Exception:
            msg = str(record.msg)
        try:
            log.debug(msg, logger=record.name, lib_level=record.levelname.lower())
        except Exception:
            pass


logging.raiseExceptions = False
logging.lastResort = None
_root_logger = logging.getLogger()
for _h in list(_root_logger.handlers):
    _root_logger.removeHandler(_h)
_root_logger.addHandler(_LibLogHandler())
_root_logger.setLevel(logging.INFO if log.level <= 10 else logging.WARNING)
logging.captureWarnings(True)


def _thread_excepthook(args):
    # Uncaught exceptions in background threads are logged instead of being
    # printed (synchronously) to stderr.
    if args.exc_type is SystemExit:
        return
    try:
        log.error('background thread failed', error=str(args.exc_value),
                  thread=getattr(args.thread, 'name', ''))
    except Exception:
        pass


threading.excepthook = _thread_excepthook


# ---------------------------------------------------------------------------
# Template context objects
# ---------------------------------------------------------------------------

_TOKEN_CHARS = set("!#$%&'*+-.^_`|~0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ")


def canonical_header_key(k):
    if not k or any(c not in _TOKEN_CHARS for c in k):
        return k
    out = []
    upper = True
    for c in k:
        if upper and 'a' <= c <= 'z':
            c = c.upper()
        elif not upper and 'A' <= c <= 'Z':
            c = c.lower()
        out.append(c)
        upper = c == '-'
    return ''.join(out)


class Header(dict):
    """Emulates Go's http.Header (map[string][]string with Get/Values)."""
    go_methods = ('Get', 'Values')

    def Get(self, key):
        v = dict.get(self, canonical_header_key(key))
        return v[0] if v else ''

    def Values(self, key):
        return list(dict.get(self, canonical_header_key(key), []))

    def add(self, key, value):
        self.setdefault(canonical_header_key(key), []).append(value)


class Values(dict):
    """Emulates Go's url.Values."""
    go_methods = ('Get', 'Has')

    def Get(self, key):
        v = dict.get(self, key)
        return v[0] if v else ''

    def Has(self, key):
        return key in self


class HTTPContext(object):
    """A small subset of an echo.Context-like request context."""
    go_methods = ('Param', 'ParamNames', 'ParamValues', 'QueryParam', 'QueryParams',
                  'QueryString', 'Path', 'FormValue', 'RealIP', 'Scheme')
    go_fields = ()

    def __init__(self, route, params, query, raw_query, remote, body):
        self._route = route
        self._params = params
        self._query = query
        self._raw_query = raw_query
        self._remote = remote
        self._body = body

    def Param(self, name):
        return self._params.get(name, '')

    def ParamNames(self):
        return list(self._params.keys())

    def ParamValues(self):
        return list(self._params.values())

    def QueryParam(self, name):
        return self._query.Get(name)

    def QueryParams(self):
        return self._query

    def QueryString(self):
        return self._raw_query

    def Path(self):
        return self._route

    def FormValue(self, name):
        v = self._query.Get(name)
        if v:
            return v
        try:
            form = urllib.parse.parse_qs(self._body, keep_blank_values=True)
            return form.get(name, [''])[0]
        except Exception:
            return ''

    def RealIP(self):
        return self._remote

    def Scheme(self):
        return 'http'


class URLContext(object):
    go_fields = ('Path', 'RawQuery', 'Params')
    go_methods = ('Query', 'Param', 'String')

    def __init__(self, path, raw_query, params, query, full):
        self.Path = path
        self.RawQuery = raw_query
        self.Params = params
        self._query = query
        self._full = full

    def Query(self):
        return self._query

    def Param(self, name):
        return self.Params.get(name, '')

    def String(self):
        return self._full


class Context(object):
    go_fields = ('HTTPHeader', 'HTTPBody', 'HTTPPath', 'HTTPQueryString', 'HTTPContext',
                 'HTTPParams', 'HTTPURL', 'HTTPMethod', 'Values',
                 'KafkaTopic', 'KafkaPayload',
                 'AMQPExchange', 'AMQPRoutingKey', 'AMQPQueue', 'AMQPPayload',
                 'GRPCService', 'GRPCMethod', 'GRPCPayload', 'GRPCHeader')
    go_methods = ()

    def __init__(self, **kw):
        for f in ('HTTPBody', 'HTTPPath', 'HTTPQueryString', 'HTTPMethod',
                  'KafkaTopic', 'KafkaPayload',
                  'AMQPExchange', 'AMQPRoutingKey', 'AMQPQueue', 'AMQPPayload',
                  'GRPCService', 'GRPCMethod', 'GRPCPayload'):
            self.__dict__[f] = ''
        self.__dict__['HTTPHeader'] = Header()
        self.__dict__['GRPCHeader'] = Header()
        self.__dict__['HTTPParams'] = {}
        self.__dict__['Values'] = {}
        self.__dict__.update(kw)


# ---------------------------------------------------------------------------
# Mock loading
# ---------------------------------------------------------------------------

class LoadError(Exception):
    pass


_DUR_RE = re.compile(r'(\d+(?:\.\d*)?|\.\d+)(ns|us|µs|μs|ms|s|m|h)')
_DUR_UNITS = {'ns': 1e-9, 'us': 1e-6, 'µs': 1e-6, 'μs': 1e-6, 'ms': 1e-3,
              's': 1.0, 'm': 60.0, 'h': 3600.0}


def parse_duration(v):
    """Parse a Go duration string; returns seconds."""
    if isinstance(v, bool):
        raise ValueError('invalid duration %r' % v)
    if isinstance(v, (int, float)):
        return float(v) / 1e9  # bare numbers are nanoseconds as in Go
    s = str(v).strip()
    if not s:
        raise ValueError('invalid duration ""')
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
            raise ValueError('invalid duration %r' % v)
        total += float(m.group(1)) * _DUR_UNITS[m.group(2)]
        pos = m.end()
    if pos == 0:
        raise ValueError('invalid duration %r' % v)
    return sign * total


def compile_path(path):
    """Compile an echo-style route (with :param and *) into a regex."""
    names = []
    out = ['^']
    i = 0
    n = len(path)
    while i < n:
        c = path[i]
        if c == ':':
            j = i + 1
            while j < n and path[j] != '/':
                j += 1
            name = path[i + 1:j]
            names.append(name)
            out.append('(?P<p%d>[^/]*)' % (len(names) - 1))
            i = j
        elif c == '*':
            names.append('*')
            out.append('(?P<p%d>.*)' % (len(names) - 1))
            i += 1
        else:
            out.append(re.escape(c))
            i += 1
    out.append('$')
    return re.compile(''.join(out)), names


def _to_text(v):
    if v is None:
        return ''
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return 'true' if v else 'false'
    if isinstance(v, (dict, list)):
        return json.dumps(v)
    return str(v)


def _body_file_candidates(templates_dir, rel):
    out = [os.path.normpath(os.path.join(templates_dir, rel.lstrip('/\\')))]
    if os.path.isabs(rel):
        out.append(os.path.normpath(rel))
    else:
        out.append(os.path.abspath(rel))
    return out


def _body_file_path(templates_dir, rel):
    cands = _body_file_candidates(templates_dir, rel)
    for p in cands:
        if os.path.isfile(p):
            return p
    return cands[0]


def _load_body_file(templates_dir, rel, key, strict=False):
    """Read a reply body file (resolved relative to the templates dir) once,
    at load time, so a loaded configuration uses a stable snapshot."""
    p = _body_file_path(templates_dir, rel)
    try:
        with open(p, 'rb') as fh:
            data = fh.read()
        return data.decode('utf-8', 'replace')
    except OSError as e:
        # A missing body file makes startup fail; later rebuilds (hot reload,
        # API mutations) use an empty body instead.
        if strict:
            raise LoadError('mock %r: failed to load body_from_file %s: %s' % (key, p, e))
        log.warn('failed to load body_from_file, using an empty body', key=key,
                 file=p, error=str(e))
        return ''



def _load_binary_file(templates_dir, rel, key, strict=False):
    """Read a binary payload file once, at load time (stable snapshot)."""
    p = _body_file_path(templates_dir, rel)
    try:
        with open(p, 'rb') as fh:
            data = fh.read()
        return data
    except OSError as e:
        if strict:
            raise LoadError('mock %r: failed to load body_from_binary_file %s: %s'
                            % (key, p, e))
        log.warn('failed to load body_from_binary_file, using an empty body', key=key,
                 file=p, error=str(e))
        return b''


class Behavior(object):
    def __init__(self, raw, source, templates_dir='.', strict_files=False):
        self.raw = raw
        self.source = source
        strict = strict_files and not (source == 'api' or str(source).startswith('template_set:'))
        self.key = raw['key']
        self.kind = raw.get('kind') or 'Behavior'
        expect = raw.get('expect') or {}
        if not isinstance(expect, dict):
            raise LoadError('mock %r: expect must be a mapping' % self.key)
        self.condition = _to_text(expect.get('condition'))
        http = expect.get('http')
        self.method = None
        self.path = None
        self.path_re = None
        self.param_names = []
        if http is not None:
            if not isinstance(http, dict):
                raise LoadError('mock %r: expect.http must be a mapping' % self.key)
            self.method = str(http.get('method') or '').strip().upper()
            self.path = str(http.get('path') or '')
            self.path_re, self.param_names = compile_path(self.path)
        self.kafka_topic = None
        kafka = expect.get('kafka')
        if kafka is not None:
            if not isinstance(kafka, dict):
                raise LoadError('mock %r: expect.kafka must be a mapping' % self.key)
            t = _to_text(kafka.get('topic')).strip()
            if t:
                self.kafka_topic = t
        self.amqp = None
        amqp = expect.get('amqp')
        if amqp is not None:
            if not isinstance(amqp, dict):
                raise LoadError('mock %r: expect.amqp must be a mapping' % self.key)
            ex = _to_text(amqp.get('exchange')).strip()
            rk = _to_text(amqp.get('routing_key')).strip()
            q = _to_text(amqp.get('queue')).strip() or rk
            if q or ex:
                self.amqp = {'exchange': ex, 'routing_key': rk, 'queue': q}
        self.grpc = None
        grpc = expect.get('grpc')
        if grpc is not None:
            if not isinstance(grpc, dict):
                raise LoadError('mock %r: expect.grpc must be a mapping' % self.key)
            svc = _to_text(grpc.get('service')).strip().lstrip('.')
            meth = _to_text(grpc.get('method')).strip()
            if svc or meth:
                self.grpc = {'service': svc, 'method': meth}
        actions = raw.get('actions') or []
        if not isinstance(actions, list):
            raise LoadError('mock %r: actions must be a list' % self.key)
        values = raw.get('values')
        if values is None:
            values = {}
        if not isinstance(values, dict):
            raise LoadError('mock %r: values must be a mapping' % self.key)
        self.values = values
        self.actions = []
        ordered = []
        replies = 0
        for a in actions:
            if not isinstance(a, dict):
                raise LoadError('mock %r: invalid action %r' % (self.key, a))
            order = a.get('order', 0)
            if order is None:
                order = 0
            if isinstance(order, bool):
                raise LoadError('mock %r: action order must be an integer' % self.key)
            if isinstance(order, float) and order.is_integer():
                order = int(order)
            if isinstance(order, str):
                try:
                    order = int(order.strip())
                except ValueError:
                    raise LoadError('mock %r: action order must be an integer' % self.key)
            if not isinstance(order, int):
                raise LoadError('mock %r: action order must be an integer' % self.key)
            ordered.append((order, len(ordered)))
            first = len(self.actions)
            for name, spec in a.items():
                if name == 'order':
                    continue
                if name == 'reply_http':
                    replies += 1
                    if replies > 1:
                        raise LoadError('mock %r: only one reply_http action is allowed' % self.key)
                    if not isinstance(spec, dict):
                        raise LoadError('mock %r: reply_http must be a mapping' % self.key)
                    sc = spec.get('status_code')
                    try:
                        if isinstance(sc, bool) or sc is None:
                            raise ValueError()
                        sc = int(sc)
                    except (TypeError, ValueError):
                        raise LoadError('mock %r: reply_http.status_code is required and must be an int'
                                        % self.key)
                    headers = spec.get('headers') or {}
                    if not isinstance(headers, dict):
                        raise LoadError('mock %r: reply_http.headers must be a mapping' % self.key)
                    body = _to_text(spec.get('body'))
                    bff = _to_text(spec.get('body_from_file'))
                    if body == '' and bff != '':
                        body = _load_body_file(templates_dir, bff, self.key, strict)
                    binary = None
                    bbf = _to_text(spec.get('body_from_binary_file'))
                    if body == '' and bbf != '':
                        binary = _load_binary_file(templates_dir, bbf, self.key, strict)
                    self.actions.append(('reply_http', {
                        'status_code': sc,
                        'headers': [(str(k), _to_text(v)) for k, v in headers.items()],
                        'body': body,
                        'binary': binary,
                        'binary_file_name': _to_text(spec.get('binary_file_name')),
                    }))
                elif name == 'sleep':
                    if not isinstance(spec, dict) or 'duration' not in spec:
                        raise LoadError('mock %r: sleep.duration is required' % self.key)
                    try:
                        d = parse_duration(spec['duration'])
                    except ValueError as e:
                        raise LoadError('mock %r: %s' % (self.key, e))
                    self.actions.append(('sleep', d))
                elif name == 'redis':
                    if spec is None:
                        spec = []
                    if isinstance(spec, str):
                        spec = [spec]
                    if not isinstance(spec, list):
                        raise LoadError('mock %r: redis must be a list of strings' % self.key)
                    self.actions.append(('redis', [_to_text(x) for x in spec]))
                elif name == 'send_http':
                    if not isinstance(spec, dict):
                        raise LoadError('mock %r: send_http must be a mapping' % self.key)
                    url = _to_text(spec.get('url'))
                    smethod = _to_text(spec.get('method')).strip().upper()
                    if url == '':
                        raise LoadError('mock %r: send_http.url is required' % self.key)
                    if smethod == '':
                        raise LoadError('mock %r: send_http.method is required' % self.key)
                    headers = spec.get('headers') or {}
                    if not isinstance(headers, dict):
                        raise LoadError('mock %r: send_http.headers must be a mapping' % self.key)
                    body = _to_text(spec.get('body'))
                    bff = _to_text(spec.get('body_from_file'))
                    if body == '' and bff != '':
                        body = _load_body_file(templates_dir, bff, self.key, strict)
                    binary = None
                    bbf = _to_text(spec.get('body_from_binary_file'))
                    bname = _to_text(spec.get('binary_file_name'))
                    if body == '' and bbf != '':
                        binary = _load_binary_file(templates_dir, bbf, self.key, strict)
                        if bname == '':
                            bname = os.path.basename(bbf.replace('\\', '/'))
                    self.actions.append(('send_http', {
                        'url': url,
                        'method': smethod,
                        'headers': [(str(k), _to_text(v)) for k, v in headers.items()],
                        'body': body,
                        'binary': binary,
                        'binary_file_name': bname,
                    }))
                elif name in ('publish_kafka', 'publish_amqp'):
                    if not isinstance(spec, dict):
                        raise LoadError('mock %r: %s must be a mapping' % (self.key, name))
                    payload = _to_text(spec.get('payload'))
                    pff = _to_text(spec.get('payload_from_file'))
                    if payload == '' and pff != '':
                        payload = _load_body_file(templates_dir, pff, self.key, strict)
                    if name == 'publish_kafka':
                        topic = _to_text(spec.get('topic'))
                        if topic == '':
                            raise LoadError('mock %r: publish_kafka.topic is required' % self.key)
                        self.actions.append(('publish_kafka', {'topic': topic, 'payload': payload}))
                    else:
                        exchange = _to_text(spec.get('exchange'))
                        rk = _to_text(spec.get('routing_key'))
                        self.actions.append(('publish_amqp', {
                            'exchange': exchange, 'routing_key': rk, 'payload': payload}))
                elif name == 'reply_grpc':
                    if not isinstance(spec, dict):
                        raise LoadError('mock %r: reply_grpc must be a mapping' % self.key)
                    headers = spec.get('headers') or {}
                    if not isinstance(headers, dict):
                        raise LoadError('mock %r: reply_grpc.headers must be a mapping' % self.key)
                    payload = _to_text(spec.get('payload'))
                    pff = _to_text(spec.get('payload_from_file'))
                    if payload == '' and pff != '':
                        payload = _load_body_file(templates_dir, pff, self.key, strict)
                    self.actions.append(('reply_grpc', {
                        'payload': payload,
                        'headers': [(str(k), _to_text(v)) for k, v in headers.items()],
                    }))
                else:
                    log.warn('unsupported action ignored', key=self.key, action=name)
            ordered[-1] = (order, ordered[-1][1], self.actions[first:])
        # stable sort by order (Python's sort is stable)
        ordered.sort(key=lambda t: t[0])
        self.actions = [act for _, _, acts in ordered for act in acts]

    def needs_proto(self):
        return self.grpc is not None or any(k == 'reply_grpc' for k, _ in self.actions)

    def match_path(self, path):
        if self.path_re is None:
            return None
        m = self.path_re.match(path)
        if not m:
            return None
        params = {}
        for i, name in enumerate(self.param_names):
            params[name] = m.group('p%d' % i)
        return params


def _walk_files(root):
    """Lexically ordered recursive walk (like Go's filepath.Walk)."""
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        return
    for e in entries:
        p = os.path.join(root, e)
        if os.path.isdir(p):
            for f in _walk_files(p):
                yield f
        elif e.lower().endswith(('.yaml', '.yml')) and os.path.isfile(p):
            yield p


def _detab(text):
    """Lenient fallback for YAML that PyYAML rejects because of tab characters
    (which Go's YAML parser tolerates in more places, e.g. inside plain or
    block scalars). Tabs are not significant for templates (they are turned
    into spaces before parsing), so tab-led lines are re-indented so that they
    stay inside the scalar they continue, and other tabs become spaces."""
    block_re = re.compile(r'(?:^|:\s|^-\s)\s*[|>][-+0-9]*\s*(?:#.*)?$')
    out = []
    prev_indent = 0          # indent of previous non-blank line
    block_parent = None      # indent of the line that opened a block scalar
    block_indent = None      # indent of block scalar content
    for line in text.split('\n'):
        cr = line.endswith('\r')
        if cr:
            line = line[:-1]
        stripped = line.lstrip(' \t')
        lead = line[:len(line) - len(stripped)]
        has_tab = '\t' in lead
        indent = len(lead.expandtabs(8)) if has_tab else len(lead)
        body = stripped.replace('\t', ' ')
        if not stripped:
            out.append('' if has_tab else line.replace('\t', ' '))
            continue
        if block_parent is not None:
            if block_indent is None:
                if indent <= block_parent:
                    if has_tab:
                        indent = block_parent + 2
                    else:
                        block_parent = None
                if block_parent is not None:
                    block_indent = indent
            elif indent < block_indent:
                if has_tab:
                    indent = block_indent
                else:
                    block_parent = block_indent = None
        elif has_tab and indent <= prev_indent:
            indent = prev_indent + 1
        if block_parent is not None:
            # keep block content verbatim apart from indentation
            body = stripped.replace('\t', ' ') if has_tab else stripped
        out.append(' ' * indent + body + ('\r' if cr else ''))
        prev_indent = indent if block_parent is None else prev_indent
        if block_parent is None and block_re.search(body):
            block_parent = indent
            block_indent = None
    return '\n'.join(out)


_KEY_LINE_RE = re.compile(r'^(\s*)(?:-\s+)*(?:[^\s#\'"{\[][^#]*?|"[^"]*"|\'[^\']*\'):(?:\s|$)')
_DASH_LINE_RE = re.compile(r'^(\s*)-(?:\s|$)')
_BRACE_VALUE_RE = re.compile(r'^(\s*(?:-\s+)*[^\s#\'"{\[][^#]*?:[ \t]+)(\{\{.*?)[ \t]*$')


def _repair_once(lines, err):
    """Try to fix the region PyYAML complains about: re-indent scalar
    continuation lines that are less indented than their owning key, or quote
    an unquoted value starting with a template (`key: {{ ... }}`).
    Returns True if something changed."""
    mark = getattr(err, 'problem_mark', None) or getattr(err, 'context_mark', None)
    if mark is None or mark.line >= len(lines):
        return False
    ln = mark.line
    owner = None
    for j in range(ln, -1, -1):
        if j < ln and not lines[j].strip():
            continue
        if _KEY_LINE_RE.match(lines[j]) or (j < ln and _DASH_LINE_RE.match(lines[j])):
            owner = j
            break
    if owner is None:
        return False
    pind = len(lines[owner]) - len(lines[owner].lstrip(' '))
    want = pind + 2
    changed = False
    for k in range(owner + 1, ln + 1):
        st = lines[k].lstrip(' ')
        if not st:
            continue
        if len(lines[k]) - len(st) < want:
            lines[k] = ' ' * want + st
            changed = True
    if changed:
        return True
    m = _BRACE_VALUE_RE.match(lines[owner])
    if m:
        last = owner
        for k in range(owner + 1, len(lines)):
            st = lines[k].lstrip(' ')
            if not st:
                continue
            if len(lines[k]) - len(st) >= want or not (
                    _KEY_LINE_RE.match(lines[k]) or _DASH_LINE_RE.match(lines[k])
                    or st.startswith('#') or st.startswith('---')):
                last = k
            else:
                break
        seg = [m.group(2)] + [(' ' * want + x.lstrip(' ')) if x.strip() else x
                              for x in lines[owner + 1:last + 1]]
        seg = [x.replace("'", "''") for x in seg]
        seg[0] = m.group(1) + "'" + seg[0]
        seg[-1] = seg[-1].rstrip() + "'"
        lines[owner:last + 1] = seg
        return True
    return False


_FLOW_VALUE_RE = re.compile(r'^([ ]*(?:-[ ]+)*[^\s#\'"{\[][^#]*?:[ ]+)([{\[].*?)[ ]*$')
_TPL_ACTION_RE = re.compile(r'\{\{.*?\}\}', re.S)
_QUOTED_RE = re.compile(r'"(?:[^"\\]|\\.)*"|\'(?:[^\']|\'\')*\'')


def _flow_balance(s):
    s = _TPL_ACTION_RE.sub('', s)
    s = _QUOTED_RE.sub('', s)
    return s.count('{') + s.count('[') - s.count('}') - s.count(']')


def _quote_flow_templates(text):
    """Turn flow-looking values that embed template actions, such as
        body: { "id": {{ .HTTPPath }},
                "n": 1 }
    into a single-quoted scalar holding the raw template text (YAML would
    otherwise read them as flow collections with unhashable keys)."""
    lines = text.split('\n')
    out = []
    i = 0
    changed = False
    while i < len(lines):
        m = _FLOW_VALUE_RE.match(lines[i].rstrip('\r'))
        if not m:
            out.append(lines[i])
            i += 1
            continue
        prefix, first = m.group(1), m.group(2)
        owner_indent = len(prefix) - len(prefix.lstrip(' '))
        seg = [first]
        bal = _flow_balance(first)
        j = i + 1
        while bal > 0 and j < len(lines):
            ln = lines[j].rstrip('\r')
            st = ln.lstrip(' ')
            ind = len(ln) - len(st)
            if st and ind <= owner_indent and re.match(r'(?:-(?:\s|$)|[A-Za-z_][\w\-]*:(?:\s|$))', st):
                break
            seg.append(st)
            if st:
                bal += _flow_balance(st)
            j += 1
        if '{{' not in '\n'.join(seg) or bal > 0:
            out.append(lines[i])
            i += 1
            continue
        pad = ' ' * (owner_indent + 2)
        seg = [s.replace("'", "''") for s in seg]
        quoted = [prefix + "'" + seg[0]] + [(pad + s) if s else '' for s in seg[1:]]
        quoted[-1] = quoted[-1].rstrip() + "'"
        out.extend(quoted)
        changed = True
        i = j
    return '\n'.join(out) if changed else None


_EMPTY_KEY_RE = re.compile(r'^([ ]*(?:-[ ]+)*[^\s#\'"{\[][^#]*?:)[ ]*(?:#.*)?$')


def _quote_next_line_templates(text):
    """Handle values that start on the line after their key with a template
    action, e.g.
        body:
          {{ .HTTPPath }}
          more
    by turning them into a single-quoted (line folded) scalar."""
    lines = text.split('\n')
    out = []
    i = 0
    changed = False
    while i < len(lines):
        m = _EMPTY_KEY_RE.match(lines[i].rstrip('\r'))
        if not m:
            out.append(lines[i])
            i += 1
            continue
        owner_indent = len(m.group(1)) - len(m.group(1).lstrip(' '))
        j = i + 1
        while j < len(lines) and not lines[j].strip():
            j += 1
        if j >= len(lines):
            out.append(lines[i])
            i += 1
            continue
        first = lines[j].rstrip('\r')
        st = first.lstrip(' ')
        if len(first) - len(st) <= owner_indent or not st.startswith(('{', '[')):
            out.append(lines[i])
            i += 1
            continue
        seg = []
        k = j
        while k < len(lines):
            ln = lines[k].rstrip('\r')
            s = ln.lstrip(' ')
            if s and len(ln) - len(s) <= owner_indent:
                break
            seg.append(s)
            k += 1
        while seg and not seg[-1]:
            seg.pop()
            k -= 1
        if '{{' not in '\n'.join(seg):
            out.append(lines[i])
            i += 1
            continue
        pad = ' ' * (owner_indent + 2)
        seg = [s.replace("'", "''") for s in seg]
        quoted = [m.group(1) + " '" + seg[0]] + [(pad + s) if s else '' for s in seg[1:]]
        quoted[-1] = quoted[-1].rstrip() + "'"
        out.extend(quoted)
        changed = True
        i = k
    return '\n'.join(out) if changed else None


_BAD_CHARS_RE = re.compile(u'[\x00-\x08\x0e-\x1f\x7f-\x9f\u2028\u2029\ufffe\uffff]')


def _lenient_load(text):
    """Try the lenient fallbacks on the text as is, then with lone carriage
    returns treated as line breaks, then as plain spaces."""
    lead_norm = _normalize_lead_spaces(text)
    if lead_norm != text:
        try:
            return list(yaml.safe_load_all(lead_norm))
        except yaml.YAMLError:
            pass
    variants = [text]
    if re.search(r'\r(?!\n)', text):
        variants.append(re.sub(r'\r(?!\n)', '\n', text))
        variants.append(re.sub(r'\r(?!\n)', ' ', text))
    for v in variants:
        docs = _lenient_load_one(v)
        if docs is not None:
            return docs
    # Further normalizations of whitespace and of plain scalars starting with
    # reserved indicators, tried only as a last resort.
    base = variants[-1] if len(variants) > 1 else text
    extra = []
    norm = _UNI_SPACE_RE.sub(' ', base)
    if norm != base:
        extra.append(norm)
    for src in [base] + extra[:]:
        lines = src.split('\n')
        exp = '\n'.join(_expand_lead_tabs(ln) for ln in lines)
        if exp != src:
            extra.append(exp)
    for src in [base] + extra[:]:
        q = _RESERVED_VALUE_RE.sub(_quote_reserved, src)
        if q != src:
            extra.append(q)
    for v in extra:
        docs = _lenient_load_one(v)
        if docs is not None:
            return docs
    return None


_UNI_SPACES = u'\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u200b\u202f\u205f\u3000\ufeff'
_UNI_SPACE_RE = re.compile(u'[' + _UNI_SPACES + u']')
_RESERVED_VALUE_RE = re.compile(r'(?m)^([ ]*(?:-[ ]+)*[^\s#\'"{\[`@%][^#:]*?:[ ]+)([`@%].*?)[ ]*$')


def _normalize_lead_spaces(text):
    """Unicode spaces (e.g. non-breaking spaces) used as indentation become
    plain spaces."""
    out = []
    for line in text.split('\n'):
        st = line.lstrip(' \t' + _UNI_SPACES)
        lead = line[:len(line) - len(st)]
        if lead and lead.strip(' \t'):
            lead = _UNI_SPACE_RE.sub(' ', lead)
        out.append(lead + st)
    return '\n'.join(out)


def _quote_reserved(m):
    return m.group(1) + "'" + m.group(2).replace("'", "''") + "'"


def _expand_lead_tabs(line):
    st = line.lstrip(' \t')
    lead = line[:len(line) - len(st)]
    if '\t' not in lead:
        return line
    return lead.expandtabs(8) + st


def _lenient_load_one(text):
    """Fallbacks for YAML that PyYAML rejects but more lenient parsers (such as
    the Go one) accept. Only used when strict parsing failed."""
    text = text.replace('\x0b', ' ').replace('\x0c', ' ')
    if text.startswith(u'\ufeff'):
        text = text[1:]
    text = _BAD_CHARS_RE.sub(' ', text)
    try:
        return list(yaml.safe_load_all(text))
    except yaml.YAMLError:
        pass
    candidates = [_detab(text)]
    for base in (text.replace('\t', ' '), candidates[0]):
        q = _quote_flow_templates(base)
        if q is not None:
            candidates.append(q)
        q2 = _quote_next_line_templates(q if q is not None else base)
        if q2 is not None:
            candidates.append(q2)
    for c in candidates:
        try:
            return list(yaml.safe_load_all(c))
        except yaml.YAMLError:
            pass
    lines = candidates[0].split('\n')
    for _ in range(200):
        try:
            return list(yaml.safe_load_all('\n'.join(lines)))
        except yaml.YAMLError as e:
            if not _repair_once(lines, e):
                break
    try:
        return list(yaml.safe_load_all(text.replace('\t', ' ')))
    except yaml.YAMLError:
        return None


_KEY_FIELD_RE = re.compile(r'(?m)(?:^[ \t]*(?:-[ \t]+)*|[{,][ \t]*)["\']?key["\']?[ \t]*:')


def load_raw_mocks(templates_dir, refs_out=None):
    raw_list = []
    files = []
    if not os.path.isdir(templates_dir):
        log.warn('templates directory not found', dir=templates_dir)
        return []
    for path in _walk_files(templates_dir):
        try:
            with open(path, 'rb') as fh:
                raw = fh.read()
            try:
                text = raw.decode('utf-8')
            except UnicodeDecodeError:
                text = raw.decode('utf-8', 'replace')
            text = text.replace('\r\n', '\n')
        except FileNotFoundError:
            log.warn('template file vanished while loading, skipped', file=path)
            continue
        except OSError as e:
            raise LoadError('failed to load %s: %s' % (path, e))
        try:
            docs = list(yaml.safe_load_all(text))
        except yaml.YAMLError as e:
            docs = _lenient_load(text)
            if docs is None:
                if not _KEY_FIELD_RE.search(text):
                    # Not a mock definition (e.g. a body template stored
                    # with a YAML extension): skipped.
                    log.warn('skipping unparsable non-mock YAML file', file=path,
                             error=str(e))
                    continue
                files.append((path, None, 'failed to load %s: %s' % (path, e)))
                continue
        items = []
        problem = None
        for doc in docs:
            if doc is None:
                continue
            if isinstance(doc, dict):
                doc = [doc]
            if not isinstance(doc, list):
                problem = '%s: expected a list of mocks' % path
                break
            for item in doc:
                if not isinstance(item, dict):
                    problem = '%s: each mock must be a mapping' % path
                    break
                items.append((item, path))
            if problem:
                break
        files.append((path, items, problem))

    # Files used as body files (body_from_file) by some mock are body
    # templates, not mock definitions: they are skipped.
    referenced = set()
    for _, items, _ in files:
        for item, _ in items or []:
            for a in (item.get('actions') or []) if isinstance(item.get('actions'), list) else []:
                if not isinstance(a, dict):
                    continue
                for spec in a.values():
                    if not isinstance(spec, dict):
                        continue
                    for fld in ('body_from_file', 'body_from_binary_file', 'payload_from_file'):
                        if spec.get(fld):
                            rel = _to_text(spec.get(fld))
                            for c in _body_file_candidates(templates_dir, rel):
                                referenced.add(os.path.realpath(c))
                                if refs_out is not None:
                                    refs_out.add(c)
    for path, items, problem in files:
        if os.path.realpath(path) in referenced:
            log.debug('skipping body file', file=path)
            continue
        if problem:
            raise LoadError(problem)
        raw_list.extend(items)
        log.debug('loaded mock file', file=path)
    return raw_list


def normalize_raw(item, path):
    """Normalize and validate one raw mock definition (in place)."""
    # Scalars decode into string fields (as Go's YAML decoder does).
    for f in ('key', 'extend', 'kind'):
        v = item.get(f)
        if v is not None and not isinstance(v, (str, dict, list)):
            item[f] = _to_text(v)
    key = item.get('key')
    if not isinstance(key, str) or key == '':
        raise LoadError('%s: mock key is required and must be a non-empty string' % path)
    _validate_raw(item, path)


def dedupe_raw(raw_list, warn=True):
    """Apply the duplicate-key rule (last loaded wins), keeping the position
    of the last definition."""
    ordered = []
    index = {}
    for item, path in raw_list:
        normalize_raw(item, path)
        key = item['key']
        if key in index:
            if warn:
                log.warn('duplicate mock key, overriding previous definition', key=key,
                         file=path, previous_file=ordered[index[key]][1])
            ordered[index[key]] = None
        index[key] = len(ordered)
        ordered.append((item, path))
    return [x for x in ordered if x is not None]


def load_mocks(templates_dir):
    out, defs = build_mocks(load_raw_mocks(templates_dir), templates_dir)
    install_global_templates(defs)
    return out


def build_mocks(raw_list, templates_dir, warn=True, strict_files=False):
    """Build behaviors from raw definitions. Returns (behaviors, template
    defs); nothing global is modified."""
    ordered = dedupe_raw(raw_list, warn)
    by_key = {item['key']: (item, path) for item, path in ordered}

    templates = {}
    for item, path in ordered:
        if _kind_of(item) == 'Template':
            templates[item['key']] = _to_text(item.get('template'))
    try:
        defs = parse_global_templates(templates)
    except TemplateError as e:
        raise LoadError(str(e))

    resolved_cache = {}
    out = []
    for item, path in ordered:
        kind = _kind_of(item)
        if kind == 'Template':
            continue
        merged = _resolve(item['key'], by_key, resolved_cache, [])
        if kind == 'Behavior':
            _validate_behavior(merged, path)
        b = Behavior(merged, path, templates_dir, strict_files)
        if kind == 'Behavior':
            out.append(b)
    return out, defs


_KINDS = ('Behavior', 'Template', 'AbstractBehavior')
_ALLOWED_FIELDS = {
    'Behavior': ('key', 'kind', 'extend', 'expect', 'actions', 'values'),
    'AbstractBehavior': ('key', 'kind', 'expect', 'actions', 'values'),
    'Template': ('key', 'kind', 'template'),
}


def _kind_of(item):
    k = item.get('kind')
    return 'Behavior' if k is None or k == '' else k


def _validate_raw(item, path):
    key = item.get('key')
    kind = _kind_of(item)
    if kind not in _KINDS:
        raise LoadError('%s: mock %r: invalid kind %r (expected one of %s)'
                        % (path, key, kind, ', '.join(_KINDS)))
    allowed = _ALLOWED_FIELDS[kind]
    for f in item:
        if f not in allowed:
            raise LoadError('%s: mock %r: field %r is not allowed for kind %s'
                            % (path, key, f, kind))
    if kind == 'Template':
        t = item.get('template')
        if t is None or isinstance(t, (dict, list)):
            raise LoadError('%s: mock %r: template is required and must be a string' % (path, key))
    else:
        if 'extend' in item:
            ext = item.get('extend')
            if ext is not None and not isinstance(ext, str):
                raise LoadError('%s: mock %r: extend must be a string' % (path, key))
        v = item.get('values')
        if v is not None and not isinstance(v, dict):
            raise LoadError('%s: mock %r: values must be a mapping' % (path, key))
        e = item.get('expect')
        if e is not None and not isinstance(e, dict):
            raise LoadError('%s: mock %r: expect must be a mapping' % (path, key))
        a = item.get('actions')
        if a is not None and not isinstance(a, list):
            raise LoadError('%s: mock %r: actions must be a list' % (path, key))
        replies = sum(1 for x in (a or []) if isinstance(x, dict) and 'reply_http' in x)
        if replies > 1:
            raise LoadError('%s: mock %r: only one reply_http action is allowed' % (path, key))


def _is_zero(v):
    return v is None or v == '' or v == {} or v == [] or v is False or (
        isinstance(v, (int, float)) and not isinstance(v, bool) and v == 0)


def _merge_expect(parent, child):
    out = dict(parent)
    for k, v in child.items():
        pv = out.get(k)
        if isinstance(v, dict) and isinstance(pv, dict):
            out[k] = _merge_expect(pv, v)
        elif _is_zero(v) and k in out:
            continue
        else:
            out[k] = v
    return out


def _resolve(key, by_key, cache, stack):
    """Return the raw definition for `key` merged with its ancestors."""
    if key in cache:
        return cache[key]
    item, path = by_key[key]
    parent_key = item.get('extend')
    if isinstance(parent_key, str) and parent_key != '':
        if parent_key in stack or parent_key == key:
            raise LoadError('%s: mock %r: circular extend via %r' % (path, key, parent_key))
        parent = by_key.get(parent_key)
        if parent is None or _kind_of(parent[0]) == 'Template':
            log.warn('extended mock not found, extension skipped', key=key, extend=parent_key,
                     file=path)
        else:
            p = _resolve(parent_key, by_key, cache, stack + [key])
            merged = {}
            for f, v in p.items():
                if f in ('extend',):
                    continue
                merged[f] = v
            for f, v in item.items():
                if f in ('values', 'actions', 'expect', 'extend'):
                    continue
                if not _is_zero(v):
                    merged[f] = v
            vals = dict(p.get('values') or {})
            vals.update(item.get('values') or {})
            merged['values'] = vals
            merged['actions'] = list(p.get('actions') or []) + list(item.get('actions') or [])
            merged['expect'] = _merge_expect(p.get('expect') or {}, item.get('expect') or {})
            if _kind_of(item) == 'Behavior':
                merged['kind'] = 'Behavior'
            cache[key] = merged
            return merged
    merged = dict(item)
    merged.pop('extend', None)
    cache[key] = merged
    return merged


def _validate_behavior(merged, path):
    key = merged.get('key')
    expect = merged.get('expect')
    if not expect:
        raise LoadError('%s: mock %r: expect is required' % (path, key))
    http = expect.get('http')
    if http is not None:
        if not isinstance(http, dict):
            raise LoadError('%s: mock %r: expect.http must be a mapping' % (path, key))
    replies = sum(1 for x in (merged.get('actions') or [])
                  if isinstance(x, dict) and 'reply_http' in x)
    if replies > 1:
        raise LoadError('%s: mock %r: only one reply_http action is allowed' % (path, key))


# ---------------------------------------------------------------------------
# HTTP server
# ---------------------------------------------------------------------------

def _dump_request(method, target, version, headers, body):
    lines = ['%s %s %s' % (method, target, version)]
    for k, v in headers:
        lines.append('%s: %s' % (k, v))
    return '\r\n'.join(lines) + '\r\n\r\n' + body


def _dump_response(status, reason, headers, body):
    lines = ['HTTP/1.1 %d %s' % (status, reason)]
    for k, v in headers:
        lines.append('%s: %s' % (k, v))
    return '\r\n'.join(lines) + '\r\n\r\n' + body


def send_http(key, spec, ctx):
    """Outbound HTTP side effect; failures are logged and otherwise ignored."""
    try:
        url = render(spec['url'], ctx).strip()
        headers = {}
        for k, v in spec['headers']:
            headers[k] = render(v, ctx)
        body = render(spec['body'], ctx)
    except TemplateError as e:
        log.error('failed to render send_http', key=key, error=str(e))
        return
    method = spec['method']
    try:
        if '://' not in url:
            url = 'http://' + url.lstrip('/')
        parts = urllib.parse.urlsplit(url)
        scheme = (parts.scheme or 'http').lower()
        if scheme not in ('http', 'https') or not parts.hostname:
            raise ValueError('unsupported url %r' % url)
        target = parts.path or '/'
        if parts.query:
            target += '?' + parts.query
        target = urllib.parse.quote(target, safe="/?&=%:@!$'()*+,;~-._[]")
        host = parts.hostname
        port = parts.port
        if scheme == 'https':
            import ssl
            conn = http.client.HTTPSConnection(host, port, timeout=10,
                                               context=ssl._create_unverified_context())
        else:
            conn = http.client.HTTPConnection(host, port, timeout=10)
        data = body.encode('utf-8')
        binary = spec.get('binary')
        if binary is not None:
            if method == 'POST':
                part_ct = 'application/octet-stream'
                for k in list(headers):
                    if k.lower() == 'content-type':
                        part_ct = headers.pop(k) or part_ct
                boundary = '----hmockBoundary' + os.urandom(12).hex()
                fname = (spec.get('binary_file_name') or 'file').replace('\\', '\\\\') \
                    .replace('"', '\\"')
                data = (('--%s\r\n'
                         'Content-Disposition: form-data; name="file"; filename="%s"\r\n'
                         'Content-Type: %s\r\n\r\n') % (boundary, fname, part_ct)).encode('utf-8') \
                    + binary + ('\r\n--%s--\r\n' % boundary).encode('utf-8')
                headers['Content-Type'] = 'multipart/form-data; boundary=%s' % boundary
            else:
                data = binary
            body = '<binary %d bytes>' % len(binary)
        # Connection-level failures (nothing sent yet) are retried briefly, so
        # a target that is just starting up still receives the request.
        for attempt in range(6):
            try:
                conn.connect()
                break
            except ConnectionError:
                conn.close()
                if attempt == 5:
                    raise
                time.sleep(0.1 * (attempt + 1))
        try:
            names = set()
            out_headers = []
            for k, v in headers.items():
                names.add(k.lower())
                out_headers.append((k, v))
            conn.putrequest(method, target, skip_host=("host" in names),
                            skip_accept_encoding=True)
            if 'user-agent' not in names:
                conn.putheader('User-Agent', 'hmock')
            for k, v in out_headers:
                if k.lower() == 'content-length':
                    continue
                conn.putheader(k, v)
            if data or method in ('POST', 'PUT', 'PATCH'):
                conn.putheader('Content-Length', str(len(data)))
            conn.endheaders(data if data else None)
            resp = conn.getresponse()
            status = resp.status
            rbody = resp.read()
        finally:
            conn.close()
        log.info('send_http', key=key, url=url, method=method, req=body,
                 status_code=status, res=rbody.decode('utf-8', 'replace'))
    except Exception as e:
        log.error('send_http failed', key=key, url=url, method=method, error=str(e))


CORS_HEADERS = [
    ('Access-Control-Allow-Origin', '*'),
    ('Access-Control-Allow-Methods', '*'),
    ('Access-Control-Allow-Headers', '*'),
    ('Access-Control-Allow-Credentials', 'true'),
]


class MockHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'hmock'
    sys_version = ''
    behaviors = []
    cors_enabled = False

    def version_string(self):
        return 'hmock'

    def log_message(self, format, *args):  # silence default logging
        pass

    def __getattr__(self, name):
        if name.startswith('do_'):
            return self.handle_mock
        raise AttributeError(name)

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
                        trailer = self.rfile.readline()
                        if not trailer or trailer in (b'\r\n', b'\n'):
                            break
                    break
                chunks.append(self.rfile.read(size))
                self.rfile.readline()
            return b''.join(chunks)
        length = self.headers.get('Content-Length')
        if length:
            try:
                n = int(length)
            except ValueError:
                n = 0
            if n > 0:
                return self.rfile.read(n)
        return b''

    def handle_mock(self):
        method = self.command.upper()
        target = self.path
        if target.startswith(('http://', 'https://')):
            parts = urllib.parse.urlsplit(target)
            target = parts.path + (('?' + parts.query) if parts.query else '')
        raw_path, sep, raw_query = target.partition('?')
        path = urllib.parse.unquote(raw_path) or '/'
        body_bytes = self._read_body()
        body = body_bytes.decode('utf-8', 'replace')

        header = Header()
        for k, v in self.headers.items():
            if k.lower() == 'host':
                continue
            header.add(k, v)
        host = self.headers.get('Host', '')
        query = Values()
        for k, v in urllib.parse.parse_qsl(raw_query, keep_blank_values=True):
            query.setdefault(k, []).append(v)

        status, out_headers, out_body = None, None, None
        matched = None
        for b in self.behaviors:
            if b.method != method:
                continue
            params = b.match_path(path)
            if params is None:
                continue
            ctx = Context(
                HTTPHeader=header,
                HTTPBody=body,
                HTTPPath=target,
                HTTPQueryString=raw_query,
                HTTPMethod=method,
                HTTPParams=dict(params),
                HTTPURL=URLContext(path, raw_query, dict(params), query, target),
                HTTPContext=HTTPContext(b.path, dict(params), query, raw_query,
                                        self.client_address[0] if self.client_address else '', body),
                Values=b.values,
            )
            if b.condition != '':
                try:
                    res = render(b.condition, ctx)
                except TemplateError as e:
                    log.debug('condition render failed', key=b.key, error=str(e))
                    continue
                if res.strip() != 'true':
                    continue
            matched = b
            status, out_headers, out_body = self.run_actions(b, ctx)
            break

        if matched is None:
            if self.cors_enabled and method == 'OPTIONS':
                status = 200
                out_body = ''
                out_headers = []
            else:
                status = 404
                out_body = 'not found'
                out_headers = [('Content-Type', 'text/plain; charset=utf-8')]

        if self.cors_enabled:
            present = set(k.lower() for k, _ in out_headers)
            for k, v in CORS_HEADERS:
                if k.lower() not in present:
                    out_headers.append((k, v))

        self.send_reply(status, out_headers, out_body, method, target, host, body)

    def run_actions(self, b, ctx):
        return run_actions(b, ctx)


    def send_reply(self, status, headers, body, method, target, host, req_body):
        if isinstance(body, bytes):
            payload = body
            body = body.decode('utf-8', 'replace')
        else:
            payload = (body or '').encode('utf-8')
        no_body = method == 'HEAD' or status in (204, 304) or 100 <= status < 200
        final_headers = [(k, v) for k, v in headers if k.lower() != 'content-length']
        if not (100 <= status < 200):
            final_headers.append(('Content-Length', str(len(payload))))
        reason = self.responses.get(status, ('',))[0]
        req_headers = [('Host', host)] + [(k, v) for k, v in self.headers.items()
                                          if k.lower() != 'host']
        raw_path, _, raw_query = (target or '/').partition('?')
        log.info('http request', http_path=raw_path or '/',
                 http_method=method, http_host=host,
                 http_req=req_body or '', http_res=body or '',
                 http_status=status, http_status_code=status,
                 http_url=target or '/',
                 http_uri=urllib.parse.unquote(raw_path) or '/',
                 http_query=raw_query,
                 http_proto=self.request_version,
                 http_remote_addr=self.client_address[0] if self.client_address else '',
                 http_req_header={k: v for k, v in req_headers},
                 http_res_header={k: v for k, v in final_headers},
                 http_req_dump=_dump_request(method, target, self.request_version, req_headers, req_body),
                 http_res_dump=_dump_response(status, reason, final_headers, body or ''))
        try:
            self.send_response(status, reason)
            for k, v in final_headers:
                self.send_header(k, v)
            self.end_headers()
            if not no_body:
                self.wfile.write(payload)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


def _publish(b, kind, spec, ctx):
    try:
        payload = render(spec['payload'], ctx)
    except TemplateError as e:
        log.error('failed to render %s payload' % kind, key=b.key, error=str(e))
        return
    if kind == 'publish_kafka':
        try:
            topic = render(spec['topic'], ctx).strip()
        except TemplateError as e:
            log.error('failed to render publish_kafka topic', key=b.key, error=str(e))
            return
        if KAFKA is None:
            log.warn('kafka is disabled, publish skipped', key=b.key, kafka_topic=topic)
            return
        KAFKA.publish(topic, payload)
    else:
        try:
            exchange = render(spec['exchange'], ctx).strip()
            rk = render(spec['routing_key'], ctx).strip()
        except TemplateError as e:
            log.error('failed to render publish_amqp', key=b.key, error=str(e))
            return
        if AMQP is None:
            log.warn('amqp is disabled, publish skipped', key=b.key, amqp_exchange=exchange)
            return
        AMQP.publish(exchange, rk, payload)




def run_actions(b, ctx, grpc_out=None):
    status, headers, body = 200, [], ''
    for kind, spec in b.actions:
        if kind == 'reply_grpc':
            if grpc_out is None:
                continue
            try:
                hdrs = [(k, render(v, ctx)) for k, v in spec['headers']]
                grpc_out['reply'] = (render(spec['payload'], ctx), hdrs)
            except TemplateError as e:
                log.error('failed to render reply_grpc', key=b.key, error=str(e))
                grpc_out['error'] = str(e)
        elif kind in ('publish_kafka', 'publish_amqp'):
            _publish(b, kind, spec, ctx)
        elif kind == 'sleep':
            if spec > 0:
                time.sleep(spec)
        elif kind == 'redis':
            for item in spec:
                try:
                    render(item, ctx)
                except TemplateError as e:
                    log.error('failed to render redis action', key=b.key, error=str(e))
        elif kind == 'send_http':
            send_http(b.key, spec, ctx)
        elif kind == 'reply_http':
            try:
                hdrs = {'Content-Type': ('Content-Type', 'application/json')}
                for k, v in spec['headers']:
                    ck = canonical_header_key(k)
                    hdrs[ck] = (ck, render(v, ctx))
                if spec.get('binary') is not None:
                    rbody = spec['binary']
                    fname = spec.get('binary_file_name') or ''
                    if fname and 'Content-Disposition' not in hdrs:
                        hdrs['Content-Disposition'] = (
                            'Content-Disposition', 'inline; filename="%s"' % fname)
                else:
                    rbody = render(spec['body'], ctx)
                status, headers, body = spec['status_code'], list(hdrs.values()), rbody
            except TemplateError as e:
                log.error('failed to render reply_http', key=b.key, error=str(e))
                status = 500
                headers = [('Content-Type', 'text/plain; charset=utf-8')]
                body = str(e)
    return status, headers, body


KAFKA = None
AMQP = None


def _condition_ok(b, ctx):
    if b.condition == '':
        return True
    try:
        res = render(b.condition, ctx)
    except TemplateError as e:
        log.debug('condition render failed', key=b.key, error=str(e))
        return False
    return res.strip() == 'true'


def handle_kafka_message(b, topic, payload):
    ctx = Context(KafkaTopic=topic, KafkaPayload=payload, Values=b.values)
    if not _condition_ok(b, ctx):
        return
    log.info('kafka behavior matched', key=b.key, kafka_topic=topic)
    run_actions(b, ctx)


def handle_amqp_message(b, exchange, routing_key, queue_name, payload):
    ctx = Context(AMQPExchange=exchange, AMQPRoutingKey=routing_key, AMQPQueue=queue_name,
                  AMQPPayload=payload, Values=b.values)
    if not _condition_ok(b, ctx):
        return
    log.info('amqp behavior matched', key=b.key, amqp_queue=queue_name)
    run_actions(b, ctx)


GRPC_REGISTRY = None
GRPC_BEHAVIORS = []
GRPC_DESCRIPTOR_CFG = [[], '.']


def _set_registry(reg):
    global GRPC_REGISTRY
    GRPC_REGISTRY = reg


def handle_grpc_request(path, headers, body):
    import grpcserver
    svc, _, meth = path.lstrip('/').partition('/')
    header = Header()
    for k, v in headers:
        if k.startswith(':'):
            continue
        header.add(k, v)
    candidates = [b for b in GRPC_BEHAVIORS
                  if b.grpc['service'] == svc and b.grpc['method'] == meth]
    if not candidates:
        log.info('grpc request not matched', grpc_service=svc, grpc_method=meth)
        return grpcserver.GRPCResult(12, 'no mock found for %s/%s' % (svc, meth))
    reg = GRPC_REGISTRY
    if reg is None and GRPC_DESCRIPTOR_CFG[0]:
        try:
            reg = grpcserver.load_registry(GRPC_DESCRIPTOR_CFG[0], GRPC_DESCRIPTOR_CFG[1])
            _set_registry(reg)
        except grpcserver.DescriptorError as e:
            log.error('failed to load grpc descriptor sets', error=str(e))
            reg = None
    if reg is None:
        return grpcserver.GRPCResult(13, 'protobuf descriptors are not loaded')
    try:
        md = reg.find_method(svc, meth)
    except grpcserver.DescriptorError as e:
        return grpcserver.GRPCResult(12, str(e))
    try:
        msgs = grpcserver.frame_messages(body)
        payload = reg.decode_json(md.input_type, msgs[0] if msgs else b'')
    except Exception as e:
        return grpcserver.GRPCResult(3, 'invalid request message: %s' % e)
    for b in candidates:
        ctx = Context(GRPCService=svc, GRPCMethod=meth, GRPCPayload=payload,
                      GRPCHeader=header, Values=b.values)
        if not _condition_ok(b, ctx):
            continue
        out = {}
        run_actions(b, ctx, grpc_out=out)
        if 'error' in out:
            return grpcserver.GRPCResult(13, out['error'])
        text, hdrs = out.get('reply', ('', []))
        try:
            data = reg.encode_json(md.output_type, text)
        except Exception as e:
            log.error('failed to encode reply_grpc payload', key=b.key, error=str(e))
            return grpcserver.GRPCResult(13, 'invalid reply payload: %s' % e)
        log.info('grpc request', key=b.key, grpc_service=svc, grpc_method=meth,
                 grpc_req=payload, grpc_res=text)
        return grpcserver.GRPCResult(0, 'OK', data, hdrs)
    log.info('grpc request not matched', grpc_service=svc, grpc_method=meth)
    return grpcserver.GRPCResult(12, 'no mock found for %s/%s' % (svc, meth))


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


# ---------------------------------------------------------------------------
# Active mock set: filesystem mocks + persisted API mocks + template sets
# ---------------------------------------------------------------------------

def _copy(v):
    return json.loads(json.dumps(v, default=str))


class MockState(object):
    RELOAD_INTERVAL = 1.0

    def __init__(self, templates_dir, fs_raw, backend):
        self.templates_dir = templates_dir
        self.fs_raw = fs_raw            # list of (item, path)
        self.backend = backend
        self.base = []                  # list of items (API base templates)
        self.sets = {}                  # set key -> list of items
        self.active = []                # deduped raw items, in load order
        self.lock = threading.RLock()
        self._version = None
        self.hot_reload = True
        self.fs_sig = None
        self.fs_refs = set()            # body/binary files referenced by fs mocks

    # -- filesystem (templates directory) --

    @staticmethod
    def _stat_sig(p):
        try:
            st = os.stat(p)
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size, st.st_ino)

    def _yaml_signature(self):
        """Signature of the mock definition files (YAML) only: unrelated
        files (logs, editor temp files, the store...) never trigger a
        reload."""
        return tuple((p, self._stat_sig(p)) for p in _walk_files(self.templates_dir))

    def _refs_signature(self, refs):
        return tuple((p, self._stat_sig(p)) for p in sorted(refs))

    def fs_signature(self):
        return (self._yaml_signature(), self._refs_signature(self.fs_refs))

    def load_fs(self):
        """Load the templates directory. Returns (fs_raw, signature); raises
        LoadError. The YAML part of the signature is taken before reading, so
        an edit made while loading is picked up by the next poll."""
        ysig = self._yaml_signature()
        refs = set()
        try:
            fs_raw = load_raw_mocks(self.templates_dir, refs)
        finally:
            self.fs_refs = refs
        return fs_raw, (ysig, self._refs_signature(self.fs_refs))

    def _fresh_fs(self):
        """Re-read the templates directory for a reload boundary; falls back
        to the current filesystem mocks if it cannot be loaded."""
        try:
            return self.load_fs()
        except LoadError as e:
            log.error('failed to reload templates directory', error=str(e))
            return self.fs_raw, self.fs_sig

    def _build_with_fs(self, base, sets, refresh):
        """Build using a fresh filesystem snapshot when possible, falling back
        to the current one if the fresh one is invalid."""
        old = self.fs_raw
        if refresh:
            fs_raw, sig = self._fresh_fs()
            if fs_raw is not old:
                self.fs_raw = fs_raw
                try:
                    built = self.build(base, sets)
                    return built, fs_raw, sig
                except LoadError as e:
                    log.error('failed to reload templates directory', error=str(e))
                finally:
                    self.fs_raw = old
        return self.build(base, sets), old, self.fs_sig

    def reload_fs(self):
        """Hot reload: rebuild when anything under the templates dir changed."""
        with self.lock:
            sig = self.fs_signature()
            if sig == self.fs_sig:
                return
            try:
                fs_raw, sig = self.load_fs()
            except LoadError as e:
                # Use the signature taken before reading: a file completed
                # while it was being read is picked up by the next poll.
                self.fs_sig = sig
                log.error('failed to reload templates directory', error=str(e))
                return
            self.fs_sig = sig
            old = self.fs_raw
            self.fs_raw = fs_raw
            try:
                built = self.build(self.base, self.sets)
            except LoadError as e:
                self.fs_raw = old
                log.error('failed to reload templates directory', error=str(e))
                return
            self.commit(self.base, self.sets, built)
            log.info('mocks reloaded from templates directory', count=len(self.active))

    def start_fs_watcher(self, interval=0.25):
        def run():
            while True:
                time.sleep(interval)
                try:
                    self.reload_fs()
                except Exception as e:
                    log.error('templates hot reload failed', error=str(e))
        threading.Thread(target=run, name='fs-watcher', daemon=True).start()

    def _raw_list(self, base, sets):
        out = [(_copy(item), path) for item, path in self.fs_raw]
        for item in base:
            out.append((_copy(item), 'api'))
        for k in sorted(sets):
            for item in sets[k]:
                out.append((_copy(item), 'template_set:%s' % k))
        return out

    def build(self, base, sets, warn=False, strict_files=False):
        raw = self._raw_list(base, sets)
        behaviors, defs = build_mocks(raw, self.templates_dir, warn=warn,
                                      strict_files=strict_files)
        active = [item for item, _ in dedupe_raw(self._raw_list(base, sets), warn=False)]
        return behaviors, defs, active

    def commit(self, base, sets, built):
        behaviors, defs, active = built
        self.base = base
        self.sets = sets
        self.active = active
        install_global_templates(defs)
        http_behaviors = [b for b in behaviors if b.kind == 'Behavior' and b.method]
        MockHandler.behaviors = http_behaviors
        live = [b for b in behaviors if b.kind == 'Behavior']
        global GRPC_BEHAVIORS
        GRPC_BEHAVIORS = [b for b in live if b.grpc is not None]
        if KAFKA is not None:
            KAFKA.set_behaviors(live)
        if AMQP is not None:
            AMQP.set_behaviors(live)
        return behaviors, http_behaviors

    def _load_backend(self):
        base, sets = self.backend.load()
        base = [x for x in base if isinstance(x, dict)]
        sets = {str(k): [x for x in v if isinstance(x, dict)]
                for k, v in sets.items() if isinstance(v, list)}
        return base, sets

    def initial_load(self):
        """Load persisted mocks and build the active set. Falls back to the
        filesystem mocks alone if the persisted ones cannot be used."""
        with self.lock:
            try:
                self._version = self.backend.version()
                base, sets = self._load_backend()
            except Exception as e:
                log.error('failed to load persisted mocks', error=str(e))
                base, sets = [], {}
            try:
                built = self.build(base, sets, warn=True, strict_files=True)
            except LoadError as e:
                if not base and not sets:
                    raise
                log.error('persisted mocks are invalid, ignored', error=str(e))
                base, sets = [], {}
                built = self.build(base, sets, warn=True, strict_files=True)
            return self.commit(base, sets, built)

    def reload_from_backend(self):
        with self.lock:
            try:
                v = self.backend.version()
                if v is not None and v == self._version:
                    return
                base, sets = self._load_backend()
            except Exception as e:
                log.debug('failed to poll persisted mocks', error=str(e))
                return
            self._version = v
            if _copy(base) == _copy(self.base) and _copy(sets) == _copy(self.sets):
                return
            try:
                built, fs_raw, sig = self._build_with_fs(base, sets, not self.hot_reload)
            except LoadError as e:
                log.error('failed to reload persisted mocks', error=str(e))
                return
            self.fs_raw, self.fs_sig = fs_raw, sig
            self.commit(base, sets, built)
            log.info('mocks reloaded', count=len(self.active))

    def start_reloader(self):
        def run():
            while True:
                time.sleep(self.RELOAD_INTERVAL)
                try:
                    self.reload_from_backend()
                except Exception as e:  # never let the reloader die
                    log.error('reload failed', error=str(e))
        threading.Thread(target=run, name='mock-reloader', daemon=True).start()

    # -- mutations (raise LoadError on validation failure) --

    def _apply(self, base, sets, persist):
        with self.lock:
            built, fs_raw, sig = self._build_with_fs(base, sets, not self.hot_reload)
            persist()
            self.fs_raw, self.fs_sig = fs_raw, sig
            try:
                self._version = self.backend.version()
            except Exception:
                self._version = None
            self.commit(base, sets, built)

    def upsert_base(self, items):
        with self.lock:
            base = [dict(x) for x in self.base]
            pos = {x['key']: i for i, x in enumerate(base)}
            for item in items:
                if item['key'] in pos:
                    base[pos[item['key']]] = item
                else:
                    pos[item['key']] = len(base)
                    base.append(item)
            self._apply(base, self.sets, lambda: self.backend.save_base(base))

    def clear_base(self):
        with self.lock:
            self._apply([], self.sets, lambda: self.backend.save_base([]))

    def delete_base(self, key):
        with self.lock:
            base = [x for x in self.base if x.get('key') != key]
            if len(base) == len(self.base):
                return False
            self._apply(base, self.sets, lambda: self.backend.save_base(base))
            return True

    def put_set(self, set_key, items):
        with self.lock:
            sets = dict(self.sets)
            sets[set_key] = items
            self._apply(self.base, sets, lambda: self.backend.save_set(set_key, items))

    def delete_set(self, set_key):
        with self.lock:
            sets = dict(self.sets)
            sets.pop(set_key, None)
            self._apply(self.base, sets, lambda: self.backend.delete_set(set_key))


def _parse_mock_payload(body):
    """Parse a request body holding mock definitions (JSON or YAML; a list
    or a single mapping). Returns a list of normalized items."""
    text = body.decode('utf-8', 'replace') if isinstance(body, bytes) else body
    if not text.strip():
        raise LoadError('request body is empty')
    try:
        data = json.loads(text)
    except ValueError:
        try:
            docs = [d for d in yaml.safe_load_all(text) if d is not None]
        except yaml.YAMLError as e:
            raise LoadError('invalid request body: %s' % e)
        if len(docs) == 1:
            data = docs[0]
        else:
            data = []
            for d in docs:
                data.extend(d if isinstance(d, list) else [d])
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise LoadError('request body must be a list of mocks')
    items = []
    seen = {}
    for item in data:
        if not isinstance(item, dict):
            raise LoadError('each mock must be a mapping')
        item = _copy(item)
        normalize_raw(item, 'request')
        if item['key'] in seen:
            items[seen[item['key']]] = item
        else:
            seen[item['key']] = len(items)
            items.append(item)
    return data, items


class EvalError(Exception):
    pass


def _ctx_obj(context, name):
    v = context.get(name)
    if v is None:
        return None
    if not isinstance(v, dict):
        raise EvalError('context.%s must be an object' % name)
    return v


def _str_map(v, what):
    if v is None:
        return {}
    if not isinstance(v, dict):
        raise EvalError('%s must be an object' % what)
    return {str(k): _to_text(x) for k, x in v.items()}


def evaluate_mock(body, templates_dir='.'):
    """Dry-run evaluation of one mock against simulated channel contexts.
    Returns the result object; raises EvalError on validation failure."""
    text = body.decode('utf-8', 'replace') if isinstance(body, bytes) else (body or '')
    try:
        data = json.loads(text)
    except ValueError as e:
        raise EvalError('invalid JSON body: %s' % e)
    if not isinstance(data, dict):
        raise EvalError('request body must be an object')
    mock = data.get('mock')
    if not isinstance(mock, dict):
        raise EvalError('mock is required and must be an object')
    context = data.get('context')
    if not isinstance(context, dict):
        raise EvalError('context is required and must be an object')
    mock = _copy(mock)
    key = mock.get('key')
    if key is None or _to_text(key).strip() == '' or isinstance(key, (dict, list)):
        raise EvalError('mock.key is required')
    mock['key'] = _to_text(key)
    expect = mock.get('expect')
    if not isinstance(expect, dict):
        raise EvalError('mock.expect is required')
    declared = [m for m in ('http', 'kafka', 'amqp', 'grpc') if expect.get(m) is not None]
    if not declared:
        raise EvalError('mock.expect must include one of http, kafka, amqp or grpc')
    required = {'http': ('method', 'path'), 'kafka': ('topic',),
                'amqp': ('exchange', 'routing_key'), 'grpc': ('service', 'method')}
    for m in declared:
        spec = expect[m]
        if not isinstance(spec, dict):
            raise EvalError('mock.expect.%s must be an object' % m)
        for f in required[m]:
            if _to_text(spec.get(f)).strip() == '':
                raise EvalError('mock.expect.%s.%s is required' % (m, f))
    ctxs = {}
    for m in ('http', 'kafka', 'amqp', 'grpc'):
        ctxs[m] = _ctx_obj(context, '%s_context' % m)
    usable = [m for m in declared if ctxs[m] is not None]
    if not usable:
        raise EvalError('context must include %s' % ' or '.join(
            'context.%s_context' % m for m in declared))
    try:
        normalize_raw(mock, 'evaluate')
        if _kind_of(mock) != 'Behavior':
            raise LoadError('mock kind must be Behavior')
        mock.pop('extend', None)
        b = Behavior(mock, 'api', templates_dir)
    except LoadError as e:
        raise EvalError(str(e))

    kw = {'Values': b.values}
    http_ctx = ctxs['http']
    params = {}
    if http_ctx is not None:
        method = _to_text(http_ctx.get('method')).strip().upper()
        target = _to_text(http_ctx.get('path')) or '/'
        raw_path, _, inline_query = target.partition('?')
        raw_query = _to_text(http_ctx.get('query_string'))
        if raw_query.startswith('?'):
            raw_query = raw_query[1:]
        if raw_query == '':
            raw_query = inline_query
        path = urllib.parse.unquote(raw_path) or '/'
        full = path + (('?' + raw_query) if raw_query else '')
        hbody = _to_text(http_ctx.get('body'))
        header = Header()
        for k, v in _str_map(http_ctx.get('headers'), 'context.http_context.headers').items():
            header.add(k, v)
        query = Values()
        for k, v in urllib.parse.parse_qsl(raw_query, keep_blank_values=True):
            query.setdefault(k, []).append(v)
        http_ok = b.method is not None and b.method == method
        if http_ok:
            p = b.match_path(path)
            if p is None:
                http_ok = False
            else:
                params = p
        kw.update(HTTPHeader=header, HTTPBody=hbody, HTTPPath=full,
                  HTTPQueryString=raw_query, HTTPMethod=method, HTTPParams=dict(params),
                  HTTPURL=URLContext(path, raw_query, dict(params), query, full),
                  HTTPContext=HTTPContext(b.path or '', dict(params), query, raw_query,
                                          '', hbody))
    kafka_ctx = ctxs['kafka']
    if kafka_ctx is not None:
        kw.update(KafkaTopic=_to_text(kafka_ctx.get('topic')),
                  KafkaPayload=_to_text(kafka_ctx.get('payload')))
    amqp_ctx = ctxs['amqp']
    if amqp_ctx is not None:
        ex = _to_text(amqp_ctx.get('exchange'))
        rk = _to_text(amqp_ctx.get('routing_key'))
        q = _to_text(amqp_ctx.get('queue'))
        kw.update(AMQPExchange=ex, AMQPRoutingKey=rk, AMQPQueue=q or rk,
                  AMQPPayload=_to_text(amqp_ctx.get('payload')))
    grpc_ctx = ctxs['grpc']
    if grpc_ctx is not None:
        gh = Header()
        for k, v in _str_map(grpc_ctx.get('headers'), 'context.grpc_context.headers').items():
            gh.add(k, v)
        gp = grpc_ctx.get('payload')
        if gp is not None and not isinstance(gp, str):
            gp = json.dumps(gp, separators=(',', ':'))
        kw.update(GRPCService=_to_text(grpc_ctx.get('service')).strip().lstrip('.'),
                  GRPCMethod=_to_text(grpc_ctx.get('method')).strip(),
                  GRPCPayload=_to_text(gp), GRPCHeader=gh)

    def matched(m):
        if m == 'http':
            return b.method is not None and b.method == kw['HTTPMethod'] and \
                b.match_path(kw['HTTPURL'].Path) is not None
        if m == 'kafka':
            return b.kafka_topic is not None and b.kafka_topic == kw['KafkaTopic'].strip()
        if m == 'amqp':
            a = b.amqp
            if a is None:
                return False
            ex = kw['AMQPExchange'].strip()
            rk = kw['AMQPRoutingKey'].strip()
            q = kw['AMQPQueue'].strip() or rk
            return a['exchange'] == ex and a['routing_key'] == rk and a['queue'] == q
        if m == 'grpc':
            g = b.grpc
            return g is not None and g['service'] == kw['GRPCService'] and \
                g['method'] == kw['GRPCMethod']
        return False

    if not any(matched(m) for m in usable):
        return {'expect_passed': False, 'actions_performed': []}
    ctx = Context(**kw)
    rendered = ''
    passed = True
    if b.condition != '':
        try:
            rendered = render(b.condition, ctx)
        except TemplateError as e:
            rendered = str(e)
            passed = False
        else:
            passed = rendered.strip() == 'true'
    if not passed:
        return {'expect_passed': True, 'condition_passed': False,
                'condition_rendered': rendered, 'actions_performed': []}
    performed = []
    for kind, spec in b.actions:
        if kind == 'reply_http':
            try:
                hdrs = {'Content-Type': 'application/json'}
                for k, v in spec['headers']:
                    hdrs[canonical_header_key(k)] = render(v, ctx)
                if spec.get('binary') is not None:
                    raw = spec['binary']
                    rbody = raw.decode('utf-8', 'replace')
                    fname = spec.get('binary_file_name') or ''
                    if fname and 'Content-Disposition' not in hdrs:
                        hdrs['Content-Disposition'] = 'inline; filename="%s"' % fname
                else:
                    rbody = render(spec['body'], ctx)
                    raw = rbody.encode('utf-8')
                status = spec['status_code']
            except TemplateError as e:
                hdrs = {'Content-Type': 'text/plain; charset=utf-8'}
                rbody = str(e)
                raw = rbody.encode('utf-8')
                status = 500
            hdrs['Content-Length'] = str(len(raw))
            performed.append({'reply_http_action_performed': {
                'status_code': str(status),
                'content_type': hdrs.get('Content-Type') or 'application/json',
                'body': rbody,
                'headers': hdrs,
            }})
        elif kind == 'publish_kafka':
            try:
                topic = render(spec['topic'], ctx).strip()
                payload = render(spec['payload'], ctx)
            except TemplateError as e:
                log.error('failed to render publish_kafka', key=b.key, error=str(e))
                continue
            performed.append({'publish_kafka_action_performed': {
                'topic': topic, 'payload': payload}})
    return {'expect_passed': True, 'condition_passed': True,
            'condition_rendered': rendered, 'actions_performed': performed}


class AdminHandler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'hmock'
    sys_version = ''
    state = None

    def version_string(self):
        return 'hmock'

    def log_message(self, format, *args):
        pass

    def __getattr__(self, name):
        if name.startswith('do_'):
            return self.dispatch
        raise AttributeError(name)

    _read_body = MockHandler._read_body

    def _send(self, status, obj=None):
        payload = b''
        if obj is not None and status != 204:
            payload = json.dumps(obj, default=str).encode('utf-8')
        try:
            self.send_response(status)
            if status != 204:
                self.send_header('Content-Type', 'application/json; charset=UTF-8')
                self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            if status != 204 and self.command != 'HEAD':
                self.wfile.write(payload)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _error(self, status, msg):
        self._send(status, {'error': msg, 'message': msg})

    def dispatch(self):
        method = self.command.upper()
        raw_path = self.path.split('?', 1)[0]
        if raw_path.startswith(('http://', 'https://')):
            raw_path = urllib.parse.urlsplit(raw_path).path
        segs = [urllib.parse.unquote(s) for s in raw_path.strip('/').split('/')] \
            if raw_path.strip('/') else []
        try:
            body = self._read_body()
        except Exception:
            body = b''
        st = self.state
        status = 404
        try:
            if segs[:2] != ['api', 'v1'] or len(segs) < 3:
                status = 404
                self._error(404, 'not found')
            elif segs[2:] == ['health']:
                if method in ('GET', 'HEAD'):
                    status = 200
                    self._send(200, {'status': 'OK'})
                else:
                    status = 405
                    self._error(405, 'method not allowed')
            elif segs[2:] == ['evaluate']:
                if method == 'POST':
                    try:
                        result = evaluate_mock(body, st.templates_dir)
                    except EvalError as e:
                        status = 400
                        self._error(400, str(e))
                    else:
                        status = 200
                        self._send(200, result)
                else:
                    status = 405
                    self._error(405, 'method not allowed')
            elif segs[2] == 'templates' and len(segs) == 3:
                if method in ('GET', 'HEAD'):
                    with st.lock:
                        active = list(st.active)
                    status = 200
                    self._send(200, active)
                elif method in ('POST', 'PUT'):
                    try:
                        submitted, items = _parse_mock_payload(body)
                        st.upsert_base(items)
                    except LoadError as e:
                        status = 400
                        self._error(400, str(e))
                    else:
                        status = 200
                        self._send(200, submitted)
                elif method == 'DELETE':
                    st.clear_base()
                    status = 204
                    self._send(204)
                else:
                    status = 405
                    self._error(405, 'method not allowed')
            elif segs[2] == 'template_sets' and len(segs) == 3 and method in ('GET', 'HEAD'):
                with st.lock:
                    sets = {k: list(v) for k, v in st.sets.items()}
                status = 200
                self._send(200, sets)
            elif segs[2] == 'template_sets' and len(segs) == 4 and method in ('GET', 'HEAD'):
                with st.lock:
                    items = st.sets.get(segs[3])
                    items = list(items) if items is not None else None
                if items is None:
                    status = 404
                    self._error(404, 'template set %r not found' % segs[3])
                else:
                    status = 200
                    self._send(200, items)
            elif segs[2] == 'templates' and len(segs) == 4 and method in ('GET', 'HEAD'):
                with st.lock:
                    found = [x for x in st.active if x.get('key') == segs[3]]
                if not found:
                    status = 404
                    self._error(404, 'template %r not found' % segs[3])
                else:
                    status = 200
                    self._send(200, found[-1])
            elif segs[2] == 'templates' and len(segs) == 4:
                if method == 'DELETE':
                    if st.delete_base(segs[3]):
                        status = 204
                        self._send(204)
                    else:
                        status = 404
                        self._error(404, 'template %r not found' % segs[3])
                else:
                    status = 405
                    self._error(405, 'method not allowed')
            elif segs[2] == 'template_sets' and len(segs) == 4 and segs[3] != '':
                set_key = segs[3]
                if method in ('POST', 'PUT'):
                    try:
                        submitted, items = _parse_mock_payload(body)
                        st.put_set(set_key, items)
                    except LoadError as e:
                        status = 400
                        self._error(400, str(e))
                    else:
                        status = 200
                        self._send(200, submitted)
                elif method == 'DELETE':
                    st.delete_set(set_key)
                    status = 204
                    self._send(204)
                else:
                    status = 405
                    self._error(405, 'method not allowed')
            else:
                status = 404
                self._error(404, 'not found')
        except Exception as e:
            log.error('admin request failed', error=str(e), path=self.path, method=method)
            status = 500
            self._error(500, str(e))
        log.debug('admin request', admin_method=method, admin_path=raw_path,
                  admin_status=status)


def _bind(host, port, handler, what):
    import errno
    deadline = time.time() + 3.0
    while True:
        try:
            return Server((host, port), handler)
        except OSError as e:
            # The port may still be held by a previous instance that is
            # shutting down: retry for a few seconds before giving up.
            if e.errno == errno.EADDRINUSE and time.time() < deadline:
                time.sleep(0.1)
                continue
            log.error('failed to start %s server' % what, error=str(e))
            sys.exit(1)


def _setup_grpc(templates_dir, behaviors):
    import grpcserver
    global GRPC_REGISTRY
    needed = any(b.needs_proto() for b in behaviors if b.kind == 'Behavior')
    raw_paths = os.environ.get('HM_GRPC_DESCRIPTOR_SET_PATHS', '')
    paths = [p.strip() for p in raw_paths.split(',') if p.strip()]
    GRPC_DESCRIPTOR_CFG[:] = [paths, templates_dir]
    if paths:
        try:
            GRPC_REGISTRY = grpcserver.load_registry(paths, templates_dir)
        except grpcserver.DescriptorError as e:
            if needed:
                log.error('failed to load grpc descriptor sets', error=str(e))
                sys.exit(1)
            log.warn('failed to load grpc descriptor sets', error=str(e))
    elif needed:
        log.error('grpc behaviors require HM_GRPC_DESCRIPTOR_SET_PATHS')
        sys.exit(1)
    if needed and GRPC_REGISTRY is not None:
        for b in behaviors:
            if b.kind == 'Behavior' and b.grpc is not None:
                try:
                    GRPC_REGISTRY.find_method(b.grpc['service'], b.grpc['method'])
                except grpcserver.DescriptorError as e:
                    log.error('invalid grpc behavior', key=b.key, error=str(e))
                    sys.exit(1)
    host = os.environ.get('HM_GRPC_HOST', '0.0.0.0')
    try:
        port = int(os.environ.get('HM_GRPC_PORT', '50051'))
    except ValueError:
        log.error('invalid HM_GRPC_PORT', value=os.environ.get('HM_GRPC_PORT'))
        sys.exit(1)
    srv = grpcserver.GRPCServer(host, port, handle_grpc_request, log)
    import errno
    deadline = time.time() + 3.0
    while True:
        try:
            srv.bind()
            break
        except OSError as e:
            if e.errno == errno.EADDRINUSE and time.time() < deadline:
                time.sleep(0.1)
                continue
            log.error('failed to start grpc server', error=str(e))
            sys.exit(1)
    log.info('starting grpc server', host=host, port=port)
    threading.Thread(target=srv.serve_forever, name='grpc', daemon=True).start()
    return srv


def _env_bool(name, default):
    v = os.environ.get(name)
    if v is None or v.strip() == '':
        return default
    return v.strip().lower() in ('1', 't', 'true', 'yes', 'y', 'on')


def main():
    templates_dir = os.environ.get('HM_TEMPLATES_DIR', './templates')
    host = os.environ.get('HM_HTTP_HOST', '0.0.0.0')
    try:
        port = int(os.environ.get('HM_HTTP_PORT', '9999'))
    except ValueError:
        log.error('invalid HM_HTTP_PORT', value=os.environ.get('HM_HTTP_PORT'))
        sys.exit(1)
    admin_enabled = _env_bool('HM_ADMIN_HTTP_ENABLED', True)
    admin_host = os.environ.get('HM_ADMIN_HTTP_HOST', '0.0.0.0')
    try:
        admin_port = int(os.environ.get('HM_ADMIN_HTTP_PORT', '9998'))
    except ValueError:
        log.error('invalid HM_ADMIN_HTTP_PORT', value=os.environ.get('HM_ADMIN_HTTP_PORT'))
        sys.exit(1)
    hot_reload = _env_bool('HM_TEMPLATES_DIR_HOT_RELOAD', True)
    MockHandler.cors_enabled = _env_bool('HM_CORS_ENABLED', False)
    global KAFKA, AMQP
    import messaging
    if _env_bool('HM_KAFKA_ENABLED', False):
        KAFKA = messaging.KafkaBridge(log, handle_kafka_message)
    if _env_bool('HM_AMQP_ENABLED', False):
        AMQP = messaging.AMQPBridge(log, handle_amqp_message)
    try:
        import mockstore
        state = MockState(templates_dir, [], mockstore.new_backend(templates_dir))
        state.hot_reload = hot_reload
        state.fs_raw, state.fs_sig = state.load_fs()
        behaviors, http_behaviors = state.initial_load()
    except LoadError as e:
        log.error('failed to load mocks', error=str(e))
        sys.exit(1)
    log.info('mocks loaded', count=len(behaviors), http_count=len(http_behaviors),
             templates_dir=templates_dir, store=state.backend.describe())
    grpc_srv = None
    if _env_bool('HM_GRPC_ENABLED', False):
        grpc_srv = _setup_grpc(templates_dir, behaviors)
    # Set up brokers before serving so that messages published once the
    # server is up are consumed (bounded wait; recovery continues in the
    # background).
    starters = [threading.Thread(target=x.start, daemon=True) for x in (KAFKA, AMQP) if x]
    for t in starters:
        t.start()
    for t in starters:
        t.join(12.0)
    srv = _bind(host, port, MockHandler, 'http')
    admin_box = []
    if admin_enabled:
        AdminHandler.state = state

        import errno
        first = [None]
        try:
            first[0] = Server((admin_host, admin_port), AdminHandler)
        except OSError as e:
            if e.errno != errno.EADDRINUSE:
                log.error('failed to start admin http server', error=str(e),
                          host=admin_host, port=admin_port)
                admin_enabled = False

        def _run_admin():
            # The admin server never blocks nor brings down the mock server:
            # if its port is busy it is bound in the background, retrying.
            deadline = time.time() + 30.0
            delay = 0.05
            a = first[0]
            while a is None:
                try:
                    a = Server((admin_host, admin_port), AdminHandler)
                except OSError as e:
                    if e.errno == errno.EADDRINUSE and time.time() < deadline:
                        time.sleep(delay)
                        delay = min(delay * 2, 0.5)
                        continue
                    log.error('failed to start admin http server', error=str(e),
                              host=admin_host, port=admin_port)
                    return
            admin_box.append(a)
            log.info('starting admin http server', host=admin_host, port=admin_port)
            a.serve_forever()

        if admin_enabled:
            if first[0] is not None:
                admin_box.append(first[0])
            threading.Thread(target=_run_admin, name='admin-http', daemon=True).start()
    state.start_reloader()
    if hot_reload:
        state.start_fs_watcher()
    log.info('starting http server', host=host, port=port)

    def _on_term(signum, frame):
        # Release the listening port right away so a new instance can bind
        # it immediately, then give pending log lines a short time to flush.
        if grpc_srv is not None:
            grpc_srv.close()
        for s in [srv] + list(admin_box):
            try:
                if s is not None:
                    s.socket.close()
            except Exception:
                pass
        _drain_logs(2.0, others=0.3)
        os._exit(0)

    for sig in (signal.SIGTERM, signal.SIGINT, getattr(signal, 'SIGHUP', None)):
        if sig is None:
            continue
        try:
            signal.signal(sig, _on_term)
        except (ValueError, OSError):
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == '__main__':
    _code = 0
    try:
        main()
    except SystemExit as e:
        _code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    except KeyboardInterrupt:
        _code = 0
    except BaseException as e:
        log.error('fatal error', error=str(e))
        _code = 1
    # Exit without the interpreter's final flush of the standard streams,
    # which could block forever on a pipe nobody reads.
    _drain_logs(2.0, others=0.3)
    try:
        sys.stdout.flush()
    except Exception:
        pass
    os._exit(_code)
