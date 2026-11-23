"""Minimal, dependency-free gRPC-over-h2c test client and protobuf helpers.

Only the standard library is used so the acceptance tests do not depend on
whichever gRPC/HTTP2 stack the implementation chooses.
"""
import socket
import struct
import time

from _hpack_huffman import HUFFMAN_CODES, STATIC_TABLE

# ---------------------------------------------------------------------------
# protobuf wire encoding
# ---------------------------------------------------------------------------


def varint(n):
    if n < 0:
        n += 1 << 64
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def f_varint(num, value):
    return varint((num << 3) | 0) + varint(value)


def f_bytes(num, value):
    if isinstance(value, str):
        value = value.encode("utf-8")
    return varint((num << 3) | 2) + varint(len(value)) + value


def decode_message(data):
    """Decode a protobuf message into {field_number: [values]} (varint/len only)."""
    out = {}
    i = 0
    while i < len(data):
        key, i = _read_varint(data, i)
        num, wt = key >> 3, key & 7
        if wt == 0:
            v, i = _read_varint(data, i)
        elif wt == 2:
            ln, i = _read_varint(data, i)
            v = bytes(data[i:i + ln])
            i += ln
        elif wt == 1:
            v = bytes(data[i:i + 8])
            i += 8
        elif wt == 5:
            v = bytes(data[i:i + 4])
            i += 4
        else:
            raise ValueError("unsupported wire type %d" % wt)
        out.setdefault(num, []).append(v)
    return out


def _read_varint(data, i):
    shift = 0
    result = 0
    while True:
        b = data[i]
        i += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, i
        shift += 7


# ---------------------------------------------------------------------------
# descriptor set (google.protobuf.FileDescriptorSet) builder
# ---------------------------------------------------------------------------

TYPE_INT32 = 5
TYPE_STRING = 9
LABEL_OPTIONAL = 1


def _field(name, number, ftype):
    return (f_bytes(1, name) + f_varint(3, number) + f_varint(4, LABEL_OPTIONAL)
            + f_varint(5, ftype) + f_bytes(10, name))


def _message(name, fields):
    body = f_bytes(1, name)
    for fname, num, ftype in fields:
        body += f_bytes(2, _field(fname, num, ftype))
    return body


def _service(name, methods):
    body = f_bytes(1, name)
    for mname, inp, outp in methods:
        body += f_bytes(2, f_bytes(1, mname) + f_bytes(2, inp) + f_bytes(3, outp))
    return body


def greeter_descriptor_set():
    """Descriptor set for:

        syntax = "proto3";
        package test.v1;
        message HelloRequest { string name = 1; int32 count = 2; }
        message HelloReply   { string message = 1; int32 code = 2; }
        service Greeter {
          rpc SayHello (HelloRequest) returns (HelloReply);
          rpc SayBye   (HelloRequest) returns (HelloReply);
        }
    """
    fd = f_bytes(1, "test/v1/greeter.proto") + f_bytes(2, "test.v1")
    fd += f_bytes(4, _message("HelloRequest", [("name", 1, TYPE_STRING),
                                                ("count", 2, TYPE_INT32)]))
    fd += f_bytes(4, _message("HelloReply", [("message", 1, TYPE_STRING),
                                              ("code", 2, TYPE_INT32)]))
    fd += f_bytes(6, _service("Greeter", [
        ("SayHello", ".test.v1.HelloRequest", ".test.v1.HelloReply"),
        ("SayBye", ".test.v1.HelloRequest", ".test.v1.HelloReply"),
    ]))
    fd += f_bytes(12, "proto3")
    return f_bytes(1, fd)


def hello_request(name, count):
    return f_bytes(1, name) + f_varint(2, count)


def parse_hello_reply(data):
    m = decode_message(data)
    message = m.get(1, [b""])[-1].decode("utf-8")
    code = m.get(2, [0])[-1]
    if code >= 1 << 63:
        code -= 1 << 64
    return {"message": message, "code": code}


# ---------------------------------------------------------------------------
# HPACK
# ---------------------------------------------------------------------------

_HUFF = {}
for _sym, (_code, _ln) in enumerate(HUFFMAN_CODES):
    _HUFF[(_ln, _code)] = _sym


def _huffman_decode(data):
    out = bytearray()
    code = 0
    ln = 0
    for byte in data:
        for k in range(7, -1, -1):
            code = (code << 1) | ((byte >> k) & 1)
            ln += 1
            sym = _HUFF.get((ln, code))
            if sym is not None:
                if sym == 256:
                    raise ValueError("EOS in huffman data")
                out.append(sym)
                code = 0
                ln = 0
    return bytes(out)


def _enc_int(value, prefix_bits, first_byte_flags):
    maxp = (1 << prefix_bits) - 1
    if value < maxp:
        return bytes([first_byte_flags | value])
    out = bytearray([first_byte_flags | maxp])
    value -= maxp
    while value >= 128:
        out.append((value & 0x7F) | 0x80)
        value >>= 7
    out.append(value)
    return bytes(out)


def _dec_int(data, i, prefix_bits):
    maxp = (1 << prefix_bits) - 1
    value = data[i] & maxp
    i += 1
    if value < maxp:
        return value, i
    shift = 0
    while True:
        b = data[i]
        i += 1
        value += (b & 0x7F) << shift
        shift += 7
        if not b & 0x80:
            return value, i


def _enc_str(s):
    b = s.encode("utf-8")
    return _enc_int(len(b), 7, 0) + b


def hpack_encode(headers):
    out = bytearray()
    for name, value in headers:
        out += b"\x00" + _enc_str(name) + _enc_str(value)
    return bytes(out)


class HpackDecoder:
    def __init__(self):
        self.dynamic = []  # newest first
        self.max_size = 4096

    def _size(self):
        return sum(32 + len(n) + len(v) for n, v in self.dynamic)

    def _evict(self):
        while self.dynamic and self._size() > self.max_size:
            self.dynamic.pop()

    def _get(self, idx):
        if idx <= 0:
            raise ValueError("bad hpack index 0")
        if idx <= len(STATIC_TABLE):
            n, v = STATIC_TABLE[idx - 1]
            return n.encode(), v.encode()
        return self.dynamic[idx - len(STATIC_TABLE) - 1]

    def _str(self, data, i):
        huff = data[i] & 0x80
        ln, i = _dec_int(data, i, 7)
        raw = bytes(data[i:i + ln])
        i += ln
        return (_huffman_decode(raw) if huff else raw), i

    def decode(self, data):
        headers = []
        i = 0
        while i < len(data):
            b = data[i]
            if b & 0x80:
                idx, i = _dec_int(data, i, 7)
                headers.append(self._get(idx))
            elif b & 0x40:
                idx, i = _dec_int(data, i, 6)
                name = self._get(idx)[0] if idx else None
                if name is None:
                    name, i = self._str(data, i)
                value, i = self._str(data, i)
                headers.append((name, value))
                self.dynamic.insert(0, (name, value))
                self._evict()
            elif b & 0x20:
                self.max_size, i = _dec_int(data, i, 5)
                self._evict()
            else:
                idx, i = _dec_int(data, i, 4)
                name = self._get(idx)[0] if idx else None
                if name is None:
                    name, i = self._str(data, i)
                value, i = self._str(data, i)
                headers.append((name, value))
        return [(n.decode("utf-8", "replace").lower(), v.decode("utf-8", "replace"))
                for n, v in headers]


# ---------------------------------------------------------------------------
# HTTP/2 + gRPC
# ---------------------------------------------------------------------------

PREFACE = b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n"
DATA, HEADERS, PRIORITY, RST_STREAM, SETTINGS, PUSH, PING, GOAWAY, WINDOW_UPDATE, CONTINUATION = range(10)


def _frame(ftype, flags, stream, payload=b""):
    return struct.pack(">I", len(payload))[1:] + bytes([ftype, flags]) + struct.pack(">I", stream) + payload


class GrpcResult:
    def __init__(self):
        self.header_blocks = []  # list of [(name, value)]
        self.data = b""
        self.rst_code = None
        self.goaway = False

    @property
    def headers(self):
        """All received headers (initial headers + trailers), lower-cased names."""
        d = {}
        for block in self.header_blocks:
            for n, v in block:
                d.setdefault(n, v)
        return d

    @property
    def messages(self):
        out = []
        i = 0
        while i + 5 <= len(self.data):
            ln = struct.unpack(">I", self.data[i + 1:i + 5])[0]
            out.append(self.data[i + 5:i + 5 + ln])
            i += 5 + ln
        return out


def grpc_frame(msg):
    return b"\x00" + struct.pack(">I", len(msg)) + msg


def _recv_exact(sock, n, deadline):
    buf = bytearray()
    while len(buf) < n:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("timed out reading HTTP/2 frames")
        sock.settimeout(remaining)
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("connection closed")
        buf += chunk
    return bytes(buf)


def grpc_call(host, port, path, message, metadata=None, timeout=15.0, raw_body=None):
    """Perform one unary gRPC call over h2c (prior knowledge)."""
    deadline = time.monotonic() + timeout
    res = GrpcResult()
    dec = HpackDecoder()
    sock = socket.create_connection((host, port), timeout=timeout)
    try:
        hdrs = [(":method", "POST"), (":scheme", "http"), (":path", path),
                (":authority", "%s:%d" % (host, port)),
                ("content-type", "application/grpc"), ("te", "trailers")]
        for k, v in (metadata or {}).items():
            hdrs.append((k.lower(), v))
        body = raw_body if raw_body is not None else grpc_frame(message)
        sock.sendall(PREFACE + _frame(SETTINGS, 0, 0)
                     + _frame(HEADERS, 0x4, 1, hpack_encode(hdrs))
                     + _frame(DATA, 0x1, 1, body))
        block = b""
        end_stream = False
        while True:
            head = _recv_exact(sock, 9, deadline)
            ln = struct.unpack(">I", b"\x00" + head[:3])[0]
            ftype, flags = head[3], head[4]
            stream = struct.unpack(">I", head[5:9])[0] & 0x7FFFFFFF
            payload = _recv_exact(sock, ln, deadline) if ln else b""
            if ftype == SETTINGS:
                if not flags & 0x1:
                    sock.sendall(_frame(SETTINGS, 0x1, 0))
                continue
            if ftype == PING:
                if not flags & 0x1:
                    sock.sendall(_frame(PING, 0x1, 0, payload))
                continue
            if ftype == GOAWAY:
                res.goaway = True
                return res
            if stream != 1:
                continue
            if ftype == RST_STREAM:
                res.rst_code = struct.unpack(">I", payload[:4])[0]
                return res
            if ftype == DATA:
                if flags & 0x8:
                    pad = payload[0]
                    payload = payload[1:len(payload) - pad]
                res.data += payload
                if payload:
                    sock.sendall(_frame(WINDOW_UPDATE, 0, 0, struct.pack(">I", len(payload)))
                                 + _frame(WINDOW_UPDATE, 0, 1, struct.pack(">I", len(payload))))
                if flags & 0x1:
                    return res
            elif ftype in (HEADERS, CONTINUATION):
                if ftype == HEADERS:
                    end_stream = bool(flags & 0x1)
                    if flags & 0x8:
                        pad = payload[0]
                        payload = payload[1:len(payload) - pad]
                    if flags & 0x20:
                        payload = payload[5:]
                block += payload
                if flags & 0x4:
                    res.header_blocks.append(dec.decode(block))
                    block = b""
                    if end_stream:
                        return res
    finally:
        try:
            sock.close()
        except OSError:
            pass
