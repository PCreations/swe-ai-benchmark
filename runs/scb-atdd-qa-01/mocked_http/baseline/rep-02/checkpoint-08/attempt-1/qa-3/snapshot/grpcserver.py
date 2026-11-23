"""Minimal gRPC (HTTP/2 cleartext) server and protobuf helpers for hmock.

The HTTP/2 layer uses the pure-Python `h2` library; protobuf messages are
decoded/encoded with descriptor sets loaded at startup (no generated code).
"""

import json
import os
import socket
import struct
import threading


class DescriptorError(Exception):
    pass


class ProtoRegistry(object):
    """Protobuf descriptors loaded from FileDescriptorSet files."""

    def __init__(self, paths):
        from google.protobuf import descriptor_pb2, descriptor_pool
        self.pool = descriptor_pool.DescriptorPool()
        self._classes = {}
        self._lock = threading.Lock()
        files = {}
        order = []
        for p in paths:
            try:
                with open(p, 'rb') as f:
                    data = f.read()
            except OSError as e:
                raise DescriptorError('cannot read descriptor set %s: %s' % (p, e))
            fds = descriptor_pb2.FileDescriptorSet()
            try:
                fds.ParseFromString(data)
            except Exception as e:
                raise DescriptorError('invalid descriptor set %s: %s' % (p, e))
            if not fds.file:
                raise DescriptorError('invalid descriptor set %s: no file descriptors' % p)
            for fd in fds.file:
                if fd.name not in files:
                    files[fd.name] = fd
                    order.append(fd.name)
        added = set()

        def add(name, stack):
            if name in added:
                return
            fd = files.get(name)
            if fd is None:
                return  # may be a well-known type already known to the pool
            if name in stack:
                raise DescriptorError('circular import in descriptor sets: %s' % name)
            for dep in fd.dependency:
                add(dep, stack + [name])
            try:
                self.pool.Add(fd)
            except Exception as e:
                raise DescriptorError('invalid descriptor %s: %s' % (name, e))
            added.add(name)

        for name in order:
            add(name, [])
        # Force resolution so that broken references fail now.
        for name in order:
            try:
                self.pool.FindFileByName(name)
            except Exception as e:
                raise DescriptorError('invalid descriptor %s: %s' % (name, e))

    def find_method(self, service, method):
        try:
            sd = self.pool.FindServiceByName(service)
        except KeyError:
            raise DescriptorError('service %r not found in descriptor sets' % service)
        md = sd.methods_by_name.get(method)
        if md is None:
            raise DescriptorError('method %r not found in service %r' % (method, service))
        return md

    def message_class(self, desc):
        with self._lock:
            cls = self._classes.get(desc.full_name)
            if cls is None:
                from google.protobuf import message_factory
                cls = message_factory.GetMessageClass(desc)
                self._classes[desc.full_name] = cls
            return cls

    def decode_json(self, desc, data):
        from google.protobuf import json_format
        msg = self.message_class(desc)()
        msg.ParseFromString(data)
        d = json_format.MessageToDict(msg)
        return json.dumps(d, separators=(',', ':'), ensure_ascii=False)

    def encode_json(self, desc, text):
        from google.protobuf import json_format
        msg = self.message_class(desc)()
        if text.strip():
            json_format.Parse(text, msg, ignore_unknown_fields=True)
        return msg.SerializeToString()


def load_registry(paths, base_dir):
    resolved = []
    for p in paths:
        p = p.strip()
        if not p:
            continue
        if not os.path.isabs(p):
            p = os.path.join(base_dir, p)
        resolved.append(p)
    if not resolved:
        raise DescriptorError('HM_GRPC_DESCRIPTOR_SET_PATHS is not configured')
    return ProtoRegistry(resolved)


def frame_messages(data):
    """Split a gRPC length-prefixed body into messages."""
    out = []
    i = 0
    while i + 5 <= len(data):
        compressed = data[i]
        n = struct.unpack('>I', data[i + 1:i + 5])[0]
        msg = data[i + 5:i + 5 + n]
        if len(msg) < n:
            raise ValueError('truncated gRPC message')
        if compressed:
            raise ValueError('compressed gRPC messages are not supported')
        out.append(msg)
        i += 5 + n
    if i != len(data):
        raise ValueError('truncated gRPC frame')
    return out


def frame(msg):
    return b'\x00' + struct.pack('>I', len(msg)) + msg


class GRPCResult(object):
    def __init__(self, status=0, message='OK', payload=None, headers=None):
        self.status = status
        self.message = message
        self.payload = payload          # bytes (serialized message) or None
        self.headers = headers or []    # list of (name, value)


class GRPCServer(object):
    """handler(path, headers, body_bytes) -> GRPCResult"""

    def __init__(self, host, port, handler, log):
        self.host = host
        self.port = port
        self.handler = handler
        self.log = log
        self.sock = None

    def bind(self):
        fam = socket.AF_INET6 if ':' in self.host else socket.AF_INET
        s = socket.socket(fam, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((self.host, self.port))
            s.listen(128)
        except OSError:
            s.close()
            raise
        self.sock = s

    def serve_forever(self):
        while True:
            try:
                conn, addr = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=_Conn(self, conn, addr).run, daemon=True,
                             name='grpc-conn').start()

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


class _Conn(object):
    def __init__(self, server, sock, addr):
        import h2.config
        import h2.connection
        self.server = server
        self.sock = sock
        self.addr = addr
        cfg = h2.config.H2Configuration(client_side=False, header_encoding='utf-8',
                                        validate_inbound_headers=False)
        self.h2 = h2.connection.H2Connection(config=cfg)
        self.lock = threading.RLock()
        self.streams = {}       # stream id -> {'headers': [...], 'body': bytearray}
        self.pending = {}       # stream id -> [bytes remaining, trailers]
        self.closed = False

    def _flush(self):
        data = self.h2.data_to_send()
        if data:
            try:
                self.sock.sendall(data)
            except OSError:
                self.closed = True

    def run(self):
        import h2.events
        import h2.exceptions
        try:
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        with self.lock:
            self.h2.initiate_connection()
            self._flush()
        try:
            while not self.closed:
                try:
                    data = self.sock.recv(65536)
                except OSError:
                    break
                if not data:
                    break
                with self.lock:
                    try:
                        events = self.h2.receive_data(data)
                    except h2.exceptions.ProtocolError:
                        self._flush()
                        break
                    for ev in events:
                        self._event(ev, h2.events)
                    self._flush()
        finally:
            self.closed = True
            try:
                self.sock.close()
            except OSError:
                pass

    def _event(self, ev, E):
        if isinstance(ev, E.RequestReceived):
            self.streams[ev.stream_id] = {'headers': list(ev.headers), 'body': bytearray()}
            if ev.stream_ended is not None:
                self._dispatch(ev.stream_id)
        elif isinstance(ev, E.DataReceived):
            st = self.streams.get(ev.stream_id)
            if st is not None:
                st['body'].extend(ev.data)
            try:
                self.h2.acknowledge_received_data(ev.flow_controlled_length, ev.stream_id)
            except Exception:
                pass
            if ev.stream_ended is not None:
                self._dispatch(ev.stream_id)
        elif isinstance(ev, E.StreamEnded):
            self._dispatch(ev.stream_id)
        elif isinstance(ev, E.StreamReset):
            self.streams.pop(ev.stream_id, None)
            self.pending.pop(ev.stream_id, None)
        elif isinstance(ev, E.WindowUpdated):
            if ev.stream_id == 0:
                for sid in list(self.pending):
                    self._send_pending(sid)
            elif ev.stream_id in self.pending:
                self._send_pending(ev.stream_id)
        elif isinstance(ev, E.ConnectionTerminated):
            self.closed = True

    def _dispatch(self, sid):
        st = self.streams.pop(sid, None)
        if st is None:
            return
        threading.Thread(target=self._handle, args=(sid, st), daemon=True,
                         name='grpc-stream').start()

    def _handle(self, sid, st):
        headers = st['headers']
        path = ''
        for k, v in headers:
            if k == ':path':
                path = v
        try:
            res = self.server.handler(path, headers, bytes(st['body']))
        except Exception as e:
            self.server.log.error('grpc request failed', error=str(e), grpc_path=path)
            res = GRPCResult(13, str(e))
        with self.lock:
            if self.closed:
                return
            try:
                resp_headers = [(':status', '200'), ('content-type', 'application/grpc')]
                seen = set(['content-type'])
                for k, v in res.headers:
                    lk = str(k).lower()
                    if lk.startswith(':') or lk in ('content-type', 'grpc-status',
                                                    'grpc-message', 'content-length',
                                                    'connection', 'transfer-encoding'):
                        continue
                    resp_headers.append((lk, str(v)))
                    seen.add(lk)
                trailers = [('grpc-status', str(res.status)),
                            ('grpc-message', _pct_encode(res.message))]
                self.h2.send_headers(sid, resp_headers)
                body = frame(res.payload) if res.payload is not None else b''
                self.pending[sid] = [body, trailers]
                self._send_pending(sid)
                self._flush()
            except Exception as e:
                self.server.log.debug('grpc send failed', error=str(e))

    def _send_pending(self, sid):
        item = self.pending.get(sid)
        if item is None:
            return
        body, trailers = item
        try:
            while body:
                window = self.h2.local_flow_control_window(sid)
                if window <= 0:
                    item[0] = body
                    return
                n = min(window, self.h2.max_outbound_frame_size, len(body))
                self.h2.send_data(sid, body[:n])
                body = body[n:]
            self.h2.send_headers(sid, trailers, end_stream=True)
        except Exception as e:
            self.server.log.debug('grpc send failed', error=str(e))
        self.pending.pop(sid, None)


def _pct_encode(s):
    out = []
    for b in (s or '').encode('utf-8'):
        if 0x20 <= b <= 0x7e and b != 0x25:
            out.append(chr(b))
        else:
            out.append('%%%02X' % b)
    return ''.join(out)
