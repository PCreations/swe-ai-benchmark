"""Minimal HTTP/2 cleartext (prior knowledge, h2c) server for unary gRPC calls.

Pure Python: HPACK decoder (with Huffman), literal-only HPACK encoder,
basic flow control, CONTINUATION/padding/priority handling.
"""

import socket
import struct
import threading

PREFACE = b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n"
DATA, HEADERS, PRIORITY, RST_STREAM, SETTINGS, PUSH_PROMISE, PING, GOAWAY, WINDOW_UPDATE, CONTINUATION = range(10)
END_STREAM, ACK, END_HEADERS, PADDED, PRIO = 0x1, 0x1, 0x4, 0x8, 0x20

# ---------------------------------------------------------------------------
# HPACK
# ---------------------------------------------------------------------------

STATIC_TABLE = [
    (":authority", ""), (":method", "GET"), (":method", "POST"), (":path", "/"),
    (":path", "/index.html"), (":scheme", "http"), (":scheme", "https"),
    (":status", "200"), (":status", "204"), (":status", "206"), (":status", "304"),
    (":status", "400"), (":status", "404"), (":status", "500"),
    ("accept-charset", ""), ("accept-encoding", "gzip, deflate"),
    ("accept-language", ""), ("accept-ranges", ""), ("accept", ""),
    ("access-control-allow-origin", ""), ("age", ""), ("allow", ""),
    ("authorization", ""), ("cache-control", ""), ("content-disposition", ""),
    ("content-encoding", ""), ("content-language", ""), ("content-length", ""),
    ("content-location", ""), ("content-range", ""), ("content-type", ""),
    ("cookie", ""), ("date", ""), ("etag", ""), ("expect", ""), ("expires", ""),
    ("from", ""), ("host", ""), ("if-match", ""), ("if-modified-since", ""),
    ("if-none-match", ""), ("if-range", ""), ("if-unmodified-since", ""),
    ("last-modified", ""), ("link", ""), ("location", ""), ("max-forwards", ""),
    ("proxy-authenticate", ""), ("proxy-authorization", ""), ("range", ""),
    ("referer", ""), ("refresh", ""), ("retry-after", ""), ("server", ""),
    ("set-cookie", ""), ("strict-transport-security", ""),
    ("transfer-encoding", ""), ("user-agent", ""), ("vary", ""), ("via", ""),
    ("www-authenticate", ""),
]

# RFC 7541 Appendix B: the Huffman code is canonical, so code lengths per
# symbol fully determine it.
_HUFF_LENGTHS = {
    5: b"012aceiost",
    6: b" %-./3456789=A_bdfghlmnpru",
    7: b":BCDEFGHIJKLMNOPQRSTUVWYjkqvwxyz",
    8: b"&*,;XZ",
    10: b"!\"()?",
    11: b"'+|",
    12: b"#>",
    13: bytes([0]) + b"$@[]~",
    14: b"^}",
    15: b"<`{",
    19: bytes([92, 195, 208]),
    20: bytes([128, 130, 131, 162, 184, 194, 224, 226]),
    21: bytes([153, 161, 167, 172, 176, 177, 179, 209, 216, 217, 227, 229, 230]),
    22: bytes([129, 132, 133, 134, 136, 146, 154, 156, 160, 163, 164, 169, 170,
               173, 178, 181, 185, 186, 187, 189, 190, 196, 198, 228, 232, 233]),
    23: bytes([1, 135, 137, 138, 139, 140, 141, 143, 147, 149, 150, 151, 152,
               155, 157, 158, 165, 166, 168, 174, 175, 180, 182, 183, 188, 191,
               197, 231, 239]),
    24: bytes([9, 142, 144, 145, 148, 159, 171, 206, 215, 225, 236, 237]),
    25: bytes([199, 207, 234, 235]),
    26: bytes([192, 193, 200, 201, 202, 205, 210, 213, 218, 219, 238, 240, 242,
               243, 255]),
    27: bytes([203, 204, 211, 212, 214, 221, 222, 223, 241, 244, 245, 246, 247,
               248, 250, 251, 252, 253, 254]),
    28: bytes(list(range(2, 9)) + [11, 12] + list(range(14, 22))
              + list(range(23, 32)) + [127, 220, 249]),
    30: bytes([10, 13, 22]),  # + EOS (256)
}


def _build_huffman():
    syms = []
    for ln in sorted(_HUFF_LENGTHS):
        group = sorted(_HUFF_LENGTHS[ln])
        if ln == 30:
            group = group + [256]
        syms.extend((ln, s) for s in group)
    codes, code, prev = {}, 0, syms[0][0]
    for ln, s in syms:
        code <<= ln - prev
        prev = ln
        codes[(ln, code)] = s
        code += 1
    return codes


_HUFF = _build_huffman()


class HPACKError(Exception):
    pass


def huffman_decode(data):
    out = bytearray()
    code = ln = 0
    for byte in data:
        for bit in range(7, -1, -1):
            code = (code << 1) | ((byte >> bit) & 1)
            ln += 1
            s = _HUFF.get((ln, code))
            if s is not None:
                if s == 256:
                    raise HPACKError("EOS in huffman data")
                out.append(s)
                code = ln = 0
            elif ln > 30:
                raise HPACKError("bad huffman code")
    if ln > 7 or code != (1 << ln) - 1:
        raise HPACKError("bad huffman padding")
    return bytes(out)


def _hpack_int(value, prefix_bits, flags=0):
    maxp = (1 << prefix_bits) - 1
    if value < maxp:
        return bytes([flags | value])
    out = bytearray([flags | maxp])
    value -= maxp
    while value >= 128:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def hpack_encode(headers):
    out = bytearray()
    for name, value in headers:
        n = name.encode("utf-8")
        v = value.encode("utf-8")
        out += b"\x00" + _hpack_int(len(n), 7) + n + _hpack_int(len(v), 7) + v
    return bytes(out)


class HPACKDecoder:
    def __init__(self):
        self.dynamic = []
        self.size = 0
        self.max_size = 4096

    def _evict(self):
        while self.dynamic and self.size > self.max_size:
            n, v = self.dynamic.pop()
            self.size -= 32 + len(n.encode()) + len(v.encode())

    def _insert(self, name, value):
        self.dynamic.insert(0, (name, value))
        self.size += 32 + len(name.encode()) + len(value.encode())
        self._evict()

    def _get(self, idx):
        if idx <= 0:
            raise HPACKError("hpack index 0")
        if idx <= 61:
            return STATIC_TABLE[idx - 1]
        if idx - 62 >= len(self.dynamic):
            raise HPACKError("hpack index out of range")
        return self.dynamic[idx - 62]

    @staticmethod
    def _int(buf, i, prefix_bits):
        maxp = (1 << prefix_bits) - 1
        v = buf[i] & maxp
        i += 1
        if v < maxp:
            return v, i
        shift = 0
        while True:
            if i >= len(buf):
                raise HPACKError("truncated integer")
            b = buf[i]
            i += 1
            v += (b & 0x7F) << shift
            shift += 7
            if not b & 0x80:
                return v, i

    def _str(self, buf, i):
        if i >= len(buf):
            raise HPACKError("truncated string")
        huff = buf[i] & 0x80
        ln, i = self._int(buf, i, 7)
        if i + ln > len(buf):
            raise HPACKError("truncated string")
        raw = bytes(buf[i:i + ln])
        i += ln
        if huff:
            raw = huffman_decode(raw)
        return raw.decode("utf-8", "replace"), i

    def decode(self, buf):
        out, i = [], 0
        while i < len(buf):
            b = buf[i]
            if b & 0x80:
                idx, i = self._int(buf, i, 7)
                out.append(self._get(idx))
            elif b & 0x40:
                idx, i = self._int(buf, i, 6)
                if idx:
                    name = self._get(idx)[0]
                else:
                    name, i = self._str(buf, i)
                value, i = self._str(buf, i)
                out.append((name, value))
                self._insert(name, value)
            elif b & 0x20:
                size, i = self._int(buf, i, 5)
                self.max_size = size
                self._evict()
            else:
                idx, i = self._int(buf, i, 4)
                if idx:
                    name = self._get(idx)[0]
                else:
                    name, i = self._str(buf, i)
                value, i = self._str(buf, i)
                out.append((name, value))
        return out


# ---------------------------------------------------------------------------
# Connection handling
# ---------------------------------------------------------------------------

def _frame(ftype, flags, stream, payload):
    return struct.pack(">I", len(payload))[1:] + bytes([ftype, flags]) + struct.pack(">I", stream) + payload


class _Stream:
    def __init__(self, sid, headers, window):
        self.sid = sid
        self.headers = headers
        self.body = bytearray()
        self.window = window
        self.closed = False
        self.dispatched = False


class _Connection:
    def __init__(self, sock, handler, log):
        self.sock = sock
        self.handler = handler
        self.log = log
        self.decoder = HPACKDecoder()
        self.wlock = threading.Lock()
        self.cond = threading.Condition()
        self.streams = {}
        self.conn_window = 65535
        self.peer_initial_window = 65535
        self.peer_max_frame = 16384
        self.alive = True

    def send(self, data):
        with self.wlock:
            self.sock.sendall(data)

    def _recv_exact(self, n):
        buf = bytearray()
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("closed")
            buf += chunk
        return bytes(buf)

    def run(self):
        try:
            if self._recv_exact(len(PREFACE)) != PREFACE:
                return
            # Our SETTINGS: allow large client frames/windows.
            self.send(_frame(SETTINGS, 0, 0, struct.pack(">HI", 0x3, 1000)
                             + struct.pack(">HI", 0x4, (1 << 24))))
            self.send(_frame(WINDOW_UPDATE, 0, 0, struct.pack(">I", (1 << 24))))
            hbuf = None
            hstream = 0
            hflags = 0
            while self.alive:
                head = self._recv_exact(9)
                ln = struct.unpack(">I", b"\x00" + head[:3])[0]
                ftype, flags = head[3], head[4]
                sid = struct.unpack(">I", head[5:9])[0] & 0x7FFFFFFF
                payload = self._recv_exact(ln) if ln else b""
                if hbuf is not None and ftype != CONTINUATION:
                    self._goaway(1)
                    return
                if ftype == SETTINGS:
                    if not flags & ACK:
                        self._settings(payload)
                        self.send(_frame(SETTINGS, ACK, 0, b""))
                elif ftype == PING:
                    if not flags & ACK:
                        self.send(_frame(PING, ACK, 0, payload))
                elif ftype == GOAWAY:
                    break
                elif ftype == WINDOW_UPDATE:
                    inc = struct.unpack(">I", payload[:4])[0] & 0x7FFFFFFF
                    with self.cond:
                        if sid == 0:
                            self.conn_window += inc
                        elif sid in self.streams:
                            self.streams[sid].window += inc
                        self.cond.notify_all()
                elif ftype == RST_STREAM:
                    with self.cond:
                        st = self.streams.pop(sid, None)
                        if st is not None:
                            st.closed = True
                        self.cond.notify_all()
                elif ftype == HEADERS:
                    p = payload
                    if flags & PADDED:
                        pad = p[0]
                        p = p[1:len(p) - pad]
                    if flags & PRIO:
                        p = p[5:]
                    hbuf, hstream, hflags = bytearray(p), sid, flags
                    if flags & END_HEADERS:
                        self._headers_done(hstream, hflags, bytes(hbuf))
                        hbuf = None
                elif ftype == CONTINUATION:
                    if hbuf is None or sid != hstream:
                        self._goaway(1)
                        return
                    hbuf += payload
                    if flags & END_HEADERS:
                        self._headers_done(hstream, hflags, bytes(hbuf))
                        hbuf = None
                elif ftype == DATA:
                    p = payload
                    if flags & PADDED:
                        pad = p[0]
                        p = p[1:len(p) - pad]
                    st = self.streams.get(sid)
                    if ln:
                        self.send(_frame(WINDOW_UPDATE, 0, 0, struct.pack(">I", ln)))
                    if st is not None and not st.dispatched:
                        st.body += p
                        if flags & END_STREAM:
                            self._dispatch(st)
                        elif ln:
                            self.send(_frame(WINDOW_UPDATE, 0, sid, struct.pack(">I", ln)))
                # PRIORITY, PUSH_PROMISE and unknown frames are ignored
        except (ConnectionError, OSError, HPACKError, struct.error, IndexError):
            pass
        except Exception as e:  # pragma: no cover
            self.log.error("grpc connection error", error=repr(e))
        finally:
            self.alive = False
            with self.cond:
                self.cond.notify_all()
            try:
                self.sock.close()
            except OSError:
                pass

    def _goaway(self, code):
        try:
            self.send(_frame(GOAWAY, 0, 0, struct.pack(">II", 0, code)))
        except OSError:
            pass

    def _settings(self, payload):
        for i in range(0, len(payload) - len(payload) % 6, 6):
            ident, val = struct.unpack(">HI", payload[i:i + 6])
            if ident == 0x4:
                with self.cond:
                    delta = val - self.peer_initial_window
                    self.peer_initial_window = val
                    for st in self.streams.values():
                        st.window += delta
                    self.cond.notify_all()
            elif ident == 0x5:
                self.peer_max_frame = max(16384, min(val, (1 << 24) - 1))

    def _headers_done(self, sid, flags, block):
        headers = self.decoder.decode(block)
        st = self.streams.get(sid)
        if st is None:
            with self.cond:
                st = _Stream(sid, headers, self.peer_initial_window)
                self.streams[sid] = st
        if flags & END_STREAM and not st.dispatched:
            self._dispatch(st)

    def _dispatch(self, st):
        st.dispatched = True
        threading.Thread(target=self._serve_stream, args=(st,), daemon=True,
                         name="hmock-grpc-stream").start()

    def _serve_stream(self, st):
        try:
            headers, body, trailers = self.handler(st.headers, bytes(st.body))
        except Exception as e:
            self.log.error("grpc handler failed", error=repr(e))
            headers, body, trailers = [(":status", "200"), ("content-type", "application/grpc")], b"", \
                [("grpc-status", "13"), ("grpc-message", "internal error")]
        try:
            if body or trailers is None:
                self.send(_frame(HEADERS, END_HEADERS, st.sid, hpack_encode(headers)))
                self._send_data(st, body)
                self.send(_frame(HEADERS, END_HEADERS | END_STREAM, st.sid,
                                 hpack_encode(trailers or [])))
            else:
                # Trailers-only response
                self.send(_frame(HEADERS, END_HEADERS | END_STREAM, st.sid,
                                 hpack_encode(list(headers) + list(trailers))))
        except OSError:
            pass
        finally:
            with self.cond:
                self.streams.pop(st.sid, None)

    def _send_data(self, st, body):
        i = 0
        while i < len(body):
            with self.cond:
                while self.alive and not st.closed and (self.conn_window <= 0 or st.window <= 0):
                    self.cond.wait(5)
                if not self.alive or st.closed:
                    raise OSError("stream closed")
                n = min(len(body) - i, self.conn_window, st.window, self.peer_max_frame)
                self.conn_window -= n
                st.window -= n
            self.send(_frame(DATA, 0, st.sid, body[i:i + n]))
            i += n


class H2Server:
    def __init__(self, host, port, handler, log):
        self.handler = handler
        self.log = log
        self.sock = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((host, port))
        self.sock.listen(128)

    def serve_background(self):
        threading.Thread(target=self._accept_loop, daemon=True, name="hmock-grpc").start()

    def _accept_loop(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            try:
                c.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass
            conn = _Connection(c, self.handler, self.log)
            threading.Thread(target=conn.run, daemon=True, name="hmock-grpc-conn").start()

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass
