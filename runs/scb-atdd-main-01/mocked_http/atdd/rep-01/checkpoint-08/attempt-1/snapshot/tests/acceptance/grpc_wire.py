"""Self-contained gRPC-over-h2c test client (no third-party dependencies).

Contains:
  * a tiny protobuf wire encoder/decoder,
  * a FileDescriptorSet builder (hand-encoded descriptor.proto messages),
  * an HPACK encoder (literal only) and full decoder (incl. Huffman),
  * a minimal HTTP/2 prior-knowledge client issuing one unary gRPC call.
"""
import socket
import struct
import time

# ---------------------------------------------------------------------------
# Protobuf wire format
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


def read_varint(buf, i):
    shift = result = 0
    while True:
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        shift += 7
        if not b & 0x80:
            return result, i


def f_varint(num, v):
    return varint(num << 3 | 0) + varint(v)


def f_bytes(num, data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return varint(num << 3 | 2) + varint(len(data)) + data


def decode_fields(buf):
    """Return list of (field_number, wire_type, value)."""
    out, i = [], 0
    while i < len(buf):
        key, i = read_varint(buf, i)
        num, wt = key >> 3, key & 7
        if wt == 0:
            v, i = read_varint(buf, i)
        elif wt == 2:
            ln, i = read_varint(buf, i)
            v = bytes(buf[i:i + ln])
            i += ln
        elif wt == 1:
            v = bytes(buf[i:i + 8])
            i += 8
        elif wt == 5:
            v = bytes(buf[i:i + 4])
            i += 4
        else:
            raise ValueError("bad wire type %d" % wt)
        out.append((num, wt, v))
    return out


# ---------------------------------------------------------------------------
# Descriptor set builder
# ---------------------------------------------------------------------------

T_INT32, T_BOOL, T_STRING, T_MESSAGE = 5, 8, 9, 11
L_OPTIONAL, L_REPEATED = 1, 3


def field_desc(name, number, ftype, label=L_OPTIONAL, type_name=None):
    b = f_bytes(1, name) + f_varint(3, number) + f_varint(4, label) + f_varint(5, ftype)
    if type_name:
        b += f_bytes(6, type_name)
    b += f_bytes(10, name)  # json_name (single-word names: identical)
    return b


def message_desc(name, fields):
    b = f_bytes(1, name)
    for f in fields:
        b += f_bytes(2, f)
    return b


def method_desc(name, input_type, output_type):
    return f_bytes(1, name) + f_bytes(2, input_type) + f_bytes(3, output_type)


def service_desc(name, methods):
    b = f_bytes(1, name)
    for m in methods:
        b += f_bytes(2, m)
    return b


def file_desc(name, package, messages, services):
    b = f_bytes(1, name) + f_bytes(2, package)
    for m in messages:
        b += f_bytes(4, m)
    for s in services:
        b += f_bytes(6, s)
    b += f_bytes(12, "proto3")
    return b


def demo_descriptor_set():
    """package demo.v1;

    message HelloRequest { string name = 1; int32 count = 2; }
    message HelloReply   { string message = 1; int32 total = 2; repeated string tags = 3; }
    service Greeter {
      rpc SayHello(HelloRequest) returns (HelloReply);
      rpc Echo(HelloRequest) returns (HelloRequest);
    }
    service Other { rpc SayHello(HelloRequest) returns (HelloReply); }
    """
    req = message_desc("HelloRequest", [
        field_desc("name", 1, T_STRING),
        field_desc("count", 2, T_INT32),
    ])
    rep = message_desc("HelloReply", [
        field_desc("message", 1, T_STRING),
        field_desc("total", 2, T_INT32),
        field_desc("tags", 3, T_STRING, L_REPEATED),
    ])
    greeter = service_desc("Greeter", [
        method_desc("SayHello", ".demo.v1.HelloRequest", ".demo.v1.HelloReply"),
        method_desc("Echo", ".demo.v1.HelloRequest", ".demo.v1.HelloRequest"),
    ])
    other = service_desc("Other", [
        method_desc("SayHello", ".demo.v1.HelloRequest", ".demo.v1.HelloReply"),
    ])
    fd = file_desc("demo/v1/demo.proto", "demo.v1", [req, rep], [greeter, other])
    return f_bytes(1, fd)


def encode_hello_request(name=None, count=None):
    b = b""
    if name:
        b += f_bytes(1, name)
    if count:
        b += f_varint(2, count)
    return b


def decode_hello_request(buf):
    out = {"name": "", "count": 0}
    for num, wt, v in decode_fields(buf):
        if num == 1 and wt == 2:
            out["name"] = v.decode("utf-8")
        elif num == 2 and wt == 0:
            out["count"] = v - (1 << 64) if v >= 1 << 63 else v
    return out


def decode_hello_reply(buf):
    out = {"message": "", "total": 0, "tags": []}
    for num, wt, v in decode_fields(buf):
        if num == 1 and wt == 2:
            out["message"] = v.decode("utf-8")
        elif num == 2 and wt == 0:
            out["total"] = v - (1 << 64) if v >= 1 << 63 else v
        elif num == 3 and wt == 2:
            out["tags"].append(v.decode("utf-8"))
    return out


def grpc_frame(msg):
    return b"\x00" + struct.pack(">I", len(msg)) + msg


def grpc_unframe(data):
    msgs, i = [], 0
    while i + 5 <= len(data):
        flag = data[i]
        ln = struct.unpack(">I", data[i + 1:i + 5])[0]
        assert flag == 0, "compressed gRPC message not expected"
        msgs.append(bytes(data[i + 5:i + 5 + ln]))
        i += 5 + ln
    assert i == len(data), "trailing bytes in gRPC body"
    return msgs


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
assert len(STATIC_TABLE) == 61

# RFC 7541 Appendix B Huffman code is canonical: code lengths suffice.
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
    assert len(syms) == 257 and len({s for _, s in syms}) == 257
    codes, code, prev = {}, 0, syms[0][0]
    for ln, s in syms:
        code <<= ln - prev
        prev = ln
        codes[(ln, code)] = s
        code += 1
    # self-checks against RFC 7541 values
    inv = {s: (ln, c) for (ln, c), s in codes.items()}
    assert inv[256] == (30, 0x3FFFFFFF)
    assert inv[ord("!")] == (10, 0x3F8)
    assert inv[ord("a")] == (5, 0x3)
    assert inv[ord("X")] == (8, 0xFC)
    return codes


_HUFF = _build_huffman()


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
                    raise ValueError("EOS in huffman data")
                out.append(s)
                code = ln = 0
    if ln > 7 or code != (1 << ln) - 1:
        raise ValueError("bad huffman padding")
    return bytes(out)


def hpack_int(value, prefix_bits, first_byte_flags=0):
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


def hpack_encode(headers):
    """Literal header field without indexing, new name, no Huffman."""
    out = bytearray()
    for name, value in headers:
        n = name.encode("utf-8")
        v = value.encode("utf-8")
        out += b"\x00" + hpack_int(len(n), 7) + n + hpack_int(len(v), 7) + v
    return bytes(out)


class HPACKDecoder:
    def __init__(self):
        self.dynamic = []
        self.max_size = 4096

    def _size(self):
        return sum(32 + len(n) + len(v) for n, v in self.dynamic)

    def _evict(self):
        while self.dynamic and self._size() > self.max_size:
            self.dynamic.pop()

    def _get(self, idx):
        if idx <= 0:
            raise ValueError("hpack index 0")
        if idx <= 61:
            return STATIC_TABLE[idx - 1]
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
            b = buf[i]
            i += 1
            v += (b & 0x7F) << shift
            shift += 7
            if not b & 0x80:
                return v, i

    def _str(self, buf, i):
        huff = buf[i] & 0x80
        ln, i = self._int(buf, i, 7)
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
                name = self._get(idx)[0] if idx else None
                if name is None:
                    name, i = self._str(buf, i)
                value, i = self._str(buf, i)
                out.append((name, value))
                self.dynamic.insert(0, (name, value))
                self._evict()
            elif b & 0x20:
                size, i = self._int(buf, i, 5)
                self.max_size = size
                self._evict()
            else:
                idx, i = self._int(buf, i, 4)
                name = self._get(idx)[0] if idx else None
                if name is None:
                    name, i = self._str(buf, i)
                value, i = self._str(buf, i)
                out.append((name, value))
        return out


# ---------------------------------------------------------------------------
# HTTP/2 client
# ---------------------------------------------------------------------------

DATA, HEADERS, PRIORITY, RST, SETTINGS, PUSH, PING, GOAWAY, WINDOW, CONT = range(10)
END_STREAM, ACK, END_HEADERS, PADDED, PRIO = 0x1, 0x1, 0x4, 0x8, 0x20


def _frame(ftype, flags, stream, payload):
    return struct.pack(">I", len(payload))[1:] + bytes([ftype, flags]) + struct.pack(">I", stream) + payload


class GrpcResult:
    def __init__(self, headers, trailers, body, rst=None):
        self.headers = headers      # list of (name, value) from first HEADERS block
        self.trailers = trailers    # list of (name, value) from trailing HEADERS block
        self.body = body
        self.rst = rst

    def all_headers(self):
        return list(self.headers) + list(self.trailers)

    def get(self, name):
        name = name.lower()
        for k, v in self.all_headers():
            if k.lower() == name:
                return v
        return None

    def status(self):
        return self.get(":status")

    def messages(self):
        return grpc_unframe(self.body)


def _recv_exact(sock, n, deadline):
    buf = bytearray()
    while len(buf) < n:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("timed out reading HTTP/2 frame")
        sock.settimeout(remaining)
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("connection closed by server")
        buf += chunk
    return bytes(buf)


def grpc_call(port, path, message, metadata=None, timeout=10, host="127.0.0.1"):
    """Perform one unary gRPC call and return a GrpcResult."""
    deadline = time.monotonic() + timeout
    sock = socket.create_connection((host, port), timeout=timeout)
    try:
        sock.sendall(b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n")
        # SETTINGS: large initial window so the server never blocks on flow control.
        settings = struct.pack(">HI", 0x4, 1 << 24)
        sock.sendall(_frame(SETTINGS, 0, 0, settings))
        sock.sendall(_frame(WINDOW, 0, 0, struct.pack(">I", (1 << 24))))
        hdrs = [
            (":method", "POST"), (":scheme", "http"), (":path", path),
            (":authority", "%s:%d" % (host, port)),
            ("content-type", "application/grpc"), ("te", "trailers"),
            ("user-agent", "acceptance-test-grpc/1.0"),
        ] + list(metadata or [])
        sock.sendall(_frame(HEADERS, END_HEADERS, 1, hpack_encode(hdrs)))
        body = grpc_frame(message)
        sock.sendall(_frame(DATA, END_STREAM, 1, body))

        dec = HPACKDecoder()
        blocks, data, rst = [], bytearray(), None
        hbuf, hflags = None, 0
        done = False
        while not done:
            head = _recv_exact(sock, 9, deadline)
            ln = struct.unpack(">I", b"\x00" + head[:3])[0]
            ftype, flags = head[3], head[4]
            stream = struct.unpack(">I", head[5:9])[0] & 0x7FFFFFFF
            payload = _recv_exact(sock, ln, deadline) if ln else b""
            if ftype == SETTINGS:
                if not flags & ACK:
                    sock.sendall(_frame(SETTINGS, ACK, 0, b""))
            elif ftype == PING:
                if not flags & ACK:
                    sock.sendall(_frame(PING, ACK, 0, payload))
            elif ftype == GOAWAY:
                if stream == 0 and not blocks:
                    raise ConnectionError("GOAWAY received before response")
            elif ftype == RST and stream == 1:
                rst = struct.unpack(">I", payload[:4])[0]
                done = True
            elif ftype in (HEADERS, CONT) and stream == 1:
                p = payload
                if ftype == HEADERS:
                    hflags = flags
                    if flags & PADDED:
                        pad = p[0]
                        p = p[1:len(p) - pad]
                    if flags & PRIO:
                        p = p[5:]
                    hbuf = bytearray(p)
                else:
                    hbuf += p
                if flags & END_HEADERS:
                    blocks.append(dec.decode(bytes(hbuf)))
                    hbuf = None
                    if hflags & END_STREAM:
                        done = True
            elif ftype == DATA and stream == 1:
                p = payload
                if flags & PADDED:
                    pad = p[0]
                    p = p[1:len(p) - pad]
                data += p
                if ln:
                    sock.sendall(_frame(WINDOW, 0, 0, struct.pack(">I", ln)))
                    sock.sendall(_frame(WINDOW, 0, 1, struct.pack(">I", ln)))
                if flags & END_STREAM:
                    done = True
        headers = blocks[0] if blocks else []
        trailers = [h for b in blocks[1:] for h in b]
        return GrpcResult(headers, trailers, bytes(data), rst)
    finally:
        try:
            sock.close()
        except OSError:
            pass
