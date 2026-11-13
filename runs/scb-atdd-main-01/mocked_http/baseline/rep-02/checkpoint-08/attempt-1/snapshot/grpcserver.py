"""gRPC (HTTP/2 cleartext) mock server for hmock.

Implements the server side of the gRPC wire protocol on top of the pure-python
``h2`` library and converts messages between protobuf and JSON using
descriptor sets loaded from ``HM_GRPC_DESCRIPTOR_SET_PATHS``."""
import gzip
import json
import os
import socket
import struct
import threading
import zlib

# Wired by hmock at import time.
HOOKS = {
    'log': None,        # Logger
    'mocks': None,      # callable -> list of Behavior
    'ctx': None,        # callable(service, method, payload, headers, values) -> ctx
    'condition': None,  # callable(behavior, ctx) -> bool
    'run': None,        # callable(behavior, ctx) -> (payload_json or None, headers list)
}


class DescriptorError(Exception):
    pass


def _log():
    return HOOKS['log']


def env_bool(name, default):
    v = os.environ.get(name)
    if v is None or v.strip() == '':
        return default
    return v.strip().lower() in ('true', '1', 'yes', 'on', 't', 'y')


def grpc_enabled():
    return env_bool('HM_GRPC_ENABLED', False)


# ---------------------------------------------------------------------------
# Descriptors
# ---------------------------------------------------------------------------

class Descriptors(object):
    def __init__(self, pool):
        self.pool = pool
        self.cache = {}

    def method(self, service, method):
        k = (service, method)
        if k in self.cache:
            return self.cache[k]
        from google.protobuf import message_factory
        try:
            sd = self.pool.FindServiceByName(service)
        except KeyError:
            raise DescriptorError('service %s not found in descriptor sets' % service)
        md = sd.methods_by_name.get(method)
        if md is None:
            raise DescriptorError('method %s not found in service %s' % (method, service))
        req = message_factory.GetMessageClass(md.input_type)
        resp = message_factory.GetMessageClass(md.output_type)
        self.cache[k] = (req, resp)
        return req, resp


def _import_wkt():
    # Make well-known types available in the default pool.
    for mod in ('any_pb2', 'api_pb2', 'duration_pb2', 'empty_pb2', 'field_mask_pb2',
                'source_context_pb2', 'struct_pb2', 'timestamp_pb2', 'type_pb2',
                'wrappers_pb2', 'descriptor_pb2'):
        try:
            __import__('google.protobuf.' + mod)
        except Exception:
            pass


def load_descriptors(paths_value, base_dir):
    """Parse comma-separated descriptor-set files into a Descriptors object."""
    try:
        from google.protobuf import descriptor_pb2, descriptor_pool
    except ImportError as e:
        raise DescriptorError('protobuf support unavailable: %s' % e)
    paths = [p.strip() for p in (paths_value or '').split(',') if p.strip()]
    if not paths:
        raise DescriptorError('HM_GRPC_DESCRIPTOR_SET_PATHS is not configured')
    files = {}
    order = []
    for p in paths:
        fp = p if os.path.isabs(p) else os.path.join(base_dir or '.', p)
        try:
            with open(fp, 'rb') as f:
                data = f.read()
        except OSError as e:
            raise DescriptorError('failed to read descriptor set %s: %s' % (fp, e))
        fds = descriptor_pb2.FileDescriptorSet()
        try:
            fds.ParseFromString(data)
        except Exception as e:
            raise DescriptorError('invalid descriptor set %s: %s' % (fp, e))
        if not fds.file:
            raise DescriptorError('invalid descriptor set %s: no files' % fp)
        for fdp in fds.file:
            if not fdp.name:
                raise DescriptorError('invalid descriptor set %s: unnamed file' % fp)
            if fdp.name not in files:
                order.append(fdp.name)
            files[fdp.name] = fdp
    _import_wkt()
    default = descriptor_pool.Default()
    pool = descriptor_pool.DescriptorPool()
    added = set()

    def add(name, stack):
        if name in added:
            return
        if name in stack:
            raise DescriptorError('circular import in descriptor sets: %s' % name)
        fdp = files.get(name)
        if fdp is None:
            try:
                fd = default.FindFileByName(name)
            except KeyError:
                raise DescriptorError('descriptor set dependency %s not found' % name)
            fdp = descriptor_pb2.FileDescriptorProto()
            fd.CopyToProto(fdp)
        for dep in fdp.dependency:
            add(dep, stack | {name})
        try:
            pool.Add(fdp)
        except Exception as e:
            raise DescriptorError('invalid descriptor %s: %s' % (name, e))
        added.add(name)

    for name in order:
        add(name, frozenset())
    return Descriptors(pool)


DESC = {'value': None, 'error': None, 'lock': threading.Lock()}


def configure_descriptors(base_dir):
    """Load descriptors from environment; raises DescriptorError on failure."""
    d = load_descriptors(os.environ.get('HM_GRPC_DESCRIPTOR_SET_PATHS', ''), base_dir)
    DESC['value'] = d
    return d


def get_descriptors(base_dir):
    with DESC['lock']:
        if DESC['value'] is None:
            configure_descriptors(base_dir)
        return DESC['value']


def decode_json(msg_cls, data):
    from google.protobuf import json_format
    msg = msg_cls()
    msg.ParseFromString(data)
    d = json_format.MessageToDict(msg)
    return json.dumps(d, separators=(',', ':'), ensure_ascii=False)


def encode_json(msg_cls, text):
    from google.protobuf import json_format
    msg = msg_cls()
    if text.strip() != '':
        json_format.Parse(text, msg, ignore_unknown_fields=True)
    return msg.SerializeToString()


# ---------------------------------------------------------------------------
# HTTP/2 server
# ---------------------------------------------------------------------------

def frame(data):
    return struct.pack('>BI', 0, len(data)) + data


def unframe(buf, encoding):
    """Return the first length-prefixed message in buf."""
    if len(buf) < 5:
        if not buf:
            return b''
        raise ValueError('truncated grpc frame')
    flag, n = struct.unpack('>BI', buf[:5])
    data = buf[5:5 + n]
    if len(data) < n:
        raise ValueError('truncated grpc message')
    if flag & 1:
        enc = (encoding or '').lower()
        if enc == 'gzip':
            data = gzip.decompress(data)
        elif enc == 'deflate':
            data = zlib.decompress(data)
        elif enc in ('', 'identity'):
            pass
        else:
            raise ValueError('unsupported grpc-encoding %s' % enc)
    return data


GRPC_UNIMPLEMENTED = 12
GRPC_INTERNAL = 13
GRPC_INVALID_ARGUMENT = 3


def _pct(s):
    out = []
    for b in s.encode('utf-8'):
        if b < 0x20 or b > 0x7e or b == 0x25:
            out.append('%%%02X' % b)
        else:
            out.append(chr(b))
    return ''.join(out)


class Connection(object):
    def __init__(self, sock, base_dir):
        import h2.config
        import h2.connection
        self.sock = sock
        self.base_dir = base_dir
        cfg = h2.config.H2Configuration(client_side=False, header_encoding='utf-8',
                                        validate_inbound_headers=False)
        self.conn = h2.connection.H2Connection(config=cfg)
        self.lock = threading.RLock()
        self.streams = {}       # stream_id -> {'headers': [...], 'data': bytearray}
        self.pending = {}       # stream_id -> [bytes remaining, trailers]
        self.closed = False

    def flush(self):
        data = self.conn.data_to_send()
        if data:
            try:
                self.sock.sendall(data)
            except OSError:
                self.closed = True

    def run(self):
        import h2.events
        import h2.exceptions
        with self.lock:
            self.conn.initiate_connection()
            try:
                self.conn.update_settings({0x4: 4 * 1024 * 1024})
                self.conn.increment_flow_control_window(16 * 1024 * 1024)
            except Exception:
                pass
            self.flush()
        try:
            while not self.closed:
                try:
                    data = self.sock.recv(65535)
                except OSError:
                    break
                if not data:
                    break
                with self.lock:
                    try:
                        events = self.conn.receive_data(data)
                    except h2.exceptions.ProtocolError:
                        self.flush()
                        break
                    for ev in events:
                        self.handle_event(ev, h2.events)
                    self.flush()
        finally:
            self.closed = True
            try:
                self.sock.close()
            except OSError:
                pass

    def handle_event(self, ev, events):
        if isinstance(ev, events.RequestReceived):
            self.streams[ev.stream_id] = {'headers': list(ev.headers), 'data': bytearray()}
            if ev.stream_ended:
                self.dispatch(ev.stream_id)
        elif isinstance(ev, events.DataReceived):
            st = self.streams.get(ev.stream_id)
            if st is not None:
                st['data'].extend(ev.data)
            if ev.flow_controlled_length:
                try:
                    self.conn.acknowledge_received_data(ev.flow_controlled_length, ev.stream_id)
                except Exception:
                    pass
            if ev.stream_ended:
                self.dispatch(ev.stream_id)
        elif isinstance(ev, events.TrailersReceived):
            if ev.stream_ended:
                self.dispatch(ev.stream_id)
        elif isinstance(ev, events.StreamEnded):
            self.dispatch(ev.stream_id)
        elif isinstance(ev, events.WindowUpdated):
            self.send_pending()
        elif isinstance(ev, events.RemoteSettingsChanged):
            self.send_pending()
        elif isinstance(ev, events.StreamReset):
            self.streams.pop(ev.stream_id, None)
            self.pending.pop(ev.stream_id, None)
        elif isinstance(ev, events.ConnectionTerminated):
            self.closed = True

    def dispatch(self, sid):
        st = self.streams.pop(sid, None)
        if st is None:
            return
        t = threading.Thread(target=self.process, args=(sid, st), daemon=True)
        t.start()

    # -- responses ---------------------------------------------------------

    def respond(self, sid, status, message, body=None, headers=None):
        with self.lock:
            if self.closed:
                return
            try:
                if body is None:
                    hdrs = [(':status', '200'), ('content-type', 'application/grpc')]
                    hdrs += headers or []
                    hdrs += [('grpc-status', str(status)), ('grpc-message', _pct(message))]
                    self.conn.send_headers(sid, hdrs, end_stream=True)
                else:
                    hdrs = [(':status', '200'), ('content-type', 'application/grpc')]
                    hdrs += headers or []
                    self.conn.send_headers(sid, hdrs)
                    trailers = [('grpc-status', str(status)), ('grpc-message', _pct(message))]
                    self.pending[sid] = [bytes(body), trailers]
                    self.send_pending()
            except Exception as e:
                _log().error('grpc response failed', error=str(e))
            self.flush()

    def send_pending(self):
        for sid in list(self.pending.keys()):
            buf, trailers = self.pending[sid]
            try:
                while buf:
                    window = self.conn.local_flow_control_window(sid)
                    n = min(window, self.conn.max_outbound_frame_size, len(buf))
                    if n <= 0:
                        break
                    self.conn.send_data(sid, buf[:n])
                    buf = buf[n:]
                self.pending[sid][0] = buf
                if not buf:
                    self.conn.send_headers(sid, trailers, end_stream=True)
                    del self.pending[sid]
            except Exception:
                self.pending.pop(sid, None)

    # -- request processing ------------------------------------------------

    def process(self, sid, st):
        from gotmpl import Header
        log = _log()
        path = ''
        headers = Header()
        encoding = ''
        for k, v in st['headers']:
            if isinstance(k, bytes):
                k = k.decode('utf-8', 'replace')
            if isinstance(v, bytes):
                v = v.decode('utf-8', 'replace')
            if k == ':path':
                path = v
            if k.lower() == 'grpc-encoding':
                encoding = v
            headers.add(k, v)
        parts = path.split('?', 1)[0].strip('/').split('/')
        if len(parts) != 2:
            self.respond(sid, GRPC_UNIMPLEMENTED, 'malformed method path %s' % path)
            return
        service, method = parts
        matched = [b for b in HOOKS['mocks']()
                   if b.kind == 'Behavior' and getattr(b, 'grpc', None) is not None
                   and b.grpc == (service, method)]
        if not matched:
            log.info('grpc request unmatched', grpc_service=service, grpc_method=method)
            self.respond(sid, GRPC_UNIMPLEMENTED,
                         'no mock for %s/%s' % (service, method))
            return
        try:
            desc = get_descriptors(self.base_dir)
            req_cls, resp_cls = desc.method(service, method)
        except DescriptorError as e:
            log.error('grpc descriptor lookup failed', grpc_service=service,
                      grpc_method=method, error=str(e))
            self.respond(sid, GRPC_UNIMPLEMENTED, str(e))
            return
        try:
            payload = decode_json(req_cls, unframe(bytes(st['data']), encoding))
        except Exception as e:
            log.error('grpc request decode failed', error=str(e))
            self.respond(sid, GRPC_INVALID_ARGUMENT, 'failed to decode request: %s' % e)
            return
        for b in matched:
            ctx = HOOKS['ctx'](service, method, payload, headers, b.values)
            if not HOOKS['condition'](b, ctx):
                continue
            log.debug('grpc behavior matched', key=b.key)
            try:
                resp_json, resp_headers = HOOKS['run'](b, ctx)
            except Exception as e:
                log.error('failed to execute grpc behavior', key=b.key, error=str(e))
                self.respond(sid, GRPC_INTERNAL, 'failed to render response: %s' % e)
                return
            try:
                body = encode_json(resp_cls, resp_json or '')
            except Exception as e:
                log.error('grpc response encode failed', key=b.key, error=str(e))
                self.respond(sid, GRPC_INTERNAL, 'failed to encode response: %s' % e)
                return
            hdrs = []
            for k, v in resp_headers:
                lk = str(k).lower()
                if lk in ('content-type', 'grpc-status', 'grpc-message', 'content-length') \
                        or lk.startswith(':'):
                    continue
                hdrs.append((lk, str(v)))
            self.respond(sid, 0, 'OK', frame(body), hdrs)
            log.info('grpc request', grpc_service=service, grpc_method=method,
                     grpc_req=payload, grpc_res=resp_json or '')
            return
        log.info('grpc request unmatched', grpc_service=service, grpc_method=method)
        self.respond(sid, GRPC_UNIMPLEMENTED, 'no mock matched %s/%s' % (service, method))


class GRPCServer(object):
    def __init__(self, host, port, base_dir):
        self.base_dir = base_dir
        self.sock = socket.socket(socket.AF_INET6 if ':' in host else socket.AF_INET,
                                  socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((host, port))
        self.sock.listen(128)

    def serve_forever(self):
        while True:
            try:
                c, _addr = self.sock.accept()
            except OSError:
                return
            try:
                c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
            conn = Connection(c, self.base_dir)
            threading.Thread(target=conn.run, daemon=True).start()

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass
