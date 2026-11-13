"""Minimal, dependency-free gRPC-over-HTTP/2 (cleartext, prior knowledge) client plus
protobuf wire-format helpers, used by the gRPC acceptance tests.

Only what the tests need is implemented: unary calls, HPACK decoding (static table,
dynamic table and Huffman), SETTINGS/PING acknowledgement, and protobuf encoding of
simple messages and FileDescriptorSet files.
"""
import socket
import struct

# ---------------------------------------------------------------------------
# protobuf wire format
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


def field_bytes(num, data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return varint((num << 3) | 2) + varint(len(data)) + data


def field_varint(num, value):
    return varint((num << 3) | 0) + varint(value)


def decode_message(data):
    """Generic decode -> {field_number: [values]} (varints as int, len-delimited as bytes)."""
    out = {}
    i = 0
    n = len(data)

    def read_varint():
        nonlocal i
        shift = 0
        result = 0
        while True:
            if i >= n:
                raise ValueError("truncated varint")
            b = data[i]
            i += 1
            result |= (b & 0x7F) << shift
            if not b & 0x80:
                return result
            shift += 7

    while i < n:
        key = read_varint()
        num, wt = key >> 3, key & 7
        if wt == 0:
            val = read_varint()
        elif wt == 1:
            val = data[i:i + 8]
            i += 8
        elif wt == 2:
            ln = read_varint()
            val = bytes(data[i:i + ln])
            i += ln
        elif wt == 5:
            val = data[i:i + 4]
            i += 4
        else:
            raise ValueError(f"unsupported wire type {wt}")
        out.setdefault(num, []).append(val)
    return out


# FieldDescriptorProto types / labels
TYPE_INT32 = 5
TYPE_BOOL = 8
TYPE_STRING = 9
LABEL_OPTIONAL = 1


def field_descriptor(name, number, ftype, json_name=None):
    b = field_bytes(1, name) + field_varint(3, number) + field_varint(4, LABEL_OPTIONAL)
    b += field_varint(5, ftype)
    b += field_bytes(10, json_name or name)
    return b


def message_descriptor(name, fields):
    b = field_bytes(1, name)
    for f in fields:
        b += field_bytes(2, field_descriptor(*f))
    return b


def method_descriptor(name, input_type, output_type):
    return field_bytes(1, name) + field_bytes(2, input_type) + field_bytes(3, output_type)


def service_descriptor(name, methods):
    b = field_bytes(1, name)
    for m in methods:
        b += field_bytes(2, method_descriptor(*m))
    return b


def file_descriptor(filename, package, messages, services):
    b = field_bytes(1, filename) + field_bytes(2, package)
    for m in messages:
        b += field_bytes(4, message_descriptor(*m))
    for s in services:
        b += field_bytes(6, service_descriptor(*s))
    b += field_bytes(12, "proto3")
    return b


def file_descriptor_set(*files):
    return b"".join(field_bytes(1, f) for f in files)


# The schema used by the tests:
#
#   syntax = "proto3";
#   package test.v1;
#   message HelloRequest { string name = 1; int32 count = 2; }
#   message HelloReply   { string message = 1; int32 code = 2; }
#   service Greeter { rpc SayHello(HelloRequest) returns (HelloReply);
#                     rpc SayBye(HelloRequest) returns (HelloReply); }
#   service Other   { rpc Ping(HelloRequest) returns (HelloReply); }

SERVICE = "test.v1.Greeter"
OTHER_SERVICE = "test.v1.Other"


def test_descriptor_set():
    fd = file_descriptor(
        "test/v1/greeter.proto",
        "test.v1",
        [
            ("HelloRequest", [("name", 1, TYPE_STRING), ("count", 2, TYPE_INT32)]),
            ("HelloReply", [("message", 1, TYPE_STRING), ("code", 2, TYPE_INT32)]),
        ],
        [
            ("Greeter", [("SayHello", ".test.v1.HelloRequest", ".test.v1.HelloReply"),
                         ("SayBye", ".test.v1.HelloRequest", ".test.v1.HelloReply")]),
            ("Other", [("Ping", ".test.v1.HelloRequest", ".test.v1.HelloReply")]),
        ],
    )
    return file_descriptor_set(fd)


# keep pytest from collecting the helper as a test
test_descriptor_set.__test__ = False
descriptor_set_bytes = test_descriptor_set


def hello_request(name="", count=0):
    b = b""
    if name:
        b += field_bytes(1, name)
    if count:
        b += field_varint(2, count)
    return b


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

STATIC_TABLE = [
    (":authority", ""), (":method", "GET"), (":method", "POST"), (":path", "/"),
    (":path", "/index.html"), (":scheme", "http"), (":scheme", "https"), (":status", "200"),
    (":status", "204"), (":status", "206"), (":status", "304"), (":status", "400"),
    (":status", "404"), (":status", "500"), ("accept-charset", ""),
    ("accept-encoding", "gzip, deflate"), ("accept-language", ""), ("accept-ranges", ""),
    ("accept", ""), ("access-control-allow-origin", ""), ("age", ""), ("allow", ""),
    ("authorization", ""), ("cache-control", ""), ("content-disposition", ""),
    ("content-encoding", ""), ("content-language", ""), ("content-length", ""),
    ("content-location", ""), ("content-range", ""), ("content-type", ""), ("cookie", ""),
    ("date", ""), ("etag", ""), ("expect", ""), ("expires", ""), ("from", ""), ("host", ""),
    ("if-match", ""), ("if-modified-since", ""), ("if-none-match", ""), ("if-range", ""),
    ("if-unmodified-since", ""), ("last-modified", ""), ("link", ""), ("location", ""),
    ("max-forwards", ""), ("proxy-authenticate", ""), ("proxy-authorization", ""),
    ("range", ""), ("referer", ""), ("refresh", ""), ("retry-after", ""), ("server", ""),
    ("set-cookie", ""), ("strict-transport-security", ""), ("transfer-encoding", ""),
    ("user-agent", ""), ("vary", ""), ("via", ""), ("www-authenticate", ""),
]
assert len(STATIC_TABLE) == 61


def _huffman_lengths():
    groups = {
        5: [ord(c) for c in "012aceiost"],
        6: [ord(c) for c in " %-./3456789=A_bdfghlmnpru"],
        7: [ord(c) for c in ":BCDEFGHIJKLMNOPQRSTUVWYjkqvwxyz"],
        8: [ord(c) for c in "&*,;XZ"],
        10: [ord(c) for c in "!\"()?"],
        11: [ord(c) for c in "'+|"],
        12: [ord(c) for c in "#>"],
        13: [0] + [ord(c) for c in "$@[]~"],
        14: [ord(c) for c in "^}"],
        15: [ord(c) for c in "<`{"],
        19: [ord("\\"), 0xC3, 0xD0],
        20: [0x80, 0x82, 0x83, 0xA2, 0xB8, 0xC2, 0xE0, 0xE2],
        21: [0x99, 0xA1, 0xA7, 0xAC, 0xB0, 0xB1, 0xB3, 0xD1, 0xD8, 0xD9, 0xE3, 0xE5, 0xE6],
        22: [0x81, 0x84, 0x85, 0x86, 0x88, 0x92, 0x9A, 0x9C, 0xA0, 0xA3, 0xA4, 0xA9, 0xAA,
             0xAD, 0xB2, 0xB5, 0xB9, 0xBA, 0xBB, 0xBD, 0xBE, 0xC4, 0xC6, 0xE4, 0xE8, 0xE9],
        23: [0x01, 0x87, 0x89, 0x8A, 0x8B, 0x8C, 0x8D, 0x8F, 0x93, 0x95, 0x96, 0x97, 0x98,
             0x9B, 0x9D, 0x9E, 0xA5, 0xA6, 0xA8, 0xAE, 0xAF, 0xB4, 0xB6, 0xB7, 0xBC, 0xBF,
             0xC5, 0xE7, 0xEF],
        24: [0x09, 0x8E, 0x90, 0x91, 0x94, 0x9F, 0xAB, 0xCE, 0xD7, 0xE1, 0xEC, 0xED],
        25: [0xC7, 0xCF, 0xEA, 0xEB],
        26: [0xC0, 0xC1, 0xC8, 0xC9, 0xCA, 0xCD, 0xD2, 0xD5, 0xDA, 0xDB, 0xEE, 0xF0, 0xF2,
             0xF3, 0xFF],
        27: [0xCB, 0xCC, 0xD3, 0xD4, 0xD6, 0xDD, 0xDE, 0xDF, 0xF1, 0xF4, 0xF5, 0xF6, 0xF7,
             0xF8, 0xFA, 0xFB, 0xFC, 0xFD, 0xFE],
        28: list(range(0x02, 0x09)) + [0x0B, 0x0C] + list(range(0x0E, 0x16))
        + list(range(0x17, 0x20)) + [0x7F, 0xDC, 0xF9],
        30: [0x0A, 0x0D, 0x16, 256],
    }
    lengths = {}
    for ln, syms in groups.items():
        for s in syms:
            assert s not in lengths, s
            lengths[s] = ln
    assert len(lengths) == 257
    return lengths


def _build_huffman():
    # The HPACK Huffman code (RFC 7541 Appendix B) is canonical: codes are assigned in
    # order of (length, symbol).
    lengths = _huffman_lengths()
    decode = {}
    code = 0
    prev_len = 0
    for sym, ln in sorted(lengths.items(), key=lambda kv: (kv[1], kv[0])):
        code <<= ln - prev_len
        prev_len = ln
        decode[(ln, code)] = sym
        code += 1
    assert code == 1 << 30  # complete prefix code
    return decode


_HUFF_DECODE = _build_huffman()


def huffman_decode(data):
    out = bytearray()
    cur = 0
    ln = 0
    for byte in data:
        for bit in range(7, -1, -1):
            cur = (cur << 1) | ((byte >> bit) & 1)
            ln += 1
            sym = _HUFF_DECODE.get((ln, cur))
            if sym is not None:
                if sym == 256:
                    raise ValueError("EOS in huffman string")
                out.append(sym)
                cur = 0
                ln = 0
    if ln > 7 or cur != (1 << ln) - 1:
        raise ValueError("bad huffman padding")
    return bytes(out)


# self-check against RFC 7541 C.4.1 / C.6.1
assert huffman_decode(bytes.fromhex("f1e3c2e5f23a6ba0ab90f4ff")) == b"www.example.com"
assert huffman_decode(bytes.fromhex("aec3771a4b")) == b"private"
assert huffman_decode(bytes.fromhex(
    "d07abe941054d444a8200595040b8166e082a62d1bff")) == b"Mon, 21 Oct 2013 20:13:21 GMT"


def hpack_int_encode(value, prefix_bits, first_byte_flags=0):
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


def hpack_str_encode(s):
    b = s.encode("utf-8") if isinstance(s, str) else s
    return hpack_int_encode(len(b), 7) + b


def hpack_encode(headers):
    """Literal header field without indexing, new name, no Huffman."""
    out = bytearray()
    for name, value in headers:
        out += b"\x00" + hpack_str_encode(name.lower()) + hpack_str_encode(value)
    return bytes(out)


class HpackDecoder:
    def __init__(self):
        self.dynamic = []  # newest first
        self.max_size = 4096

    def _size(self):
        return sum(len(n) + len(v) + 32 for n, v in self.dynamic)

    def _evict(self):
        while self.dynamic and self._size() > self.max_size:
            self.dynamic.pop()

    def _get(self, idx):
        if idx <= 0:
            raise ValueError("hpack index 0")
        if idx <= len(STATIC_TABLE):
            return STATIC_TABLE[idx - 1]
        return self.dynamic[idx - len(STATIC_TABLE) - 1]

    def decode(self, data):
        pos = 0
        headers = []

        def read_int(prefix_bits):
            nonlocal pos
            maxp = (1 << prefix_bits) - 1
            v = data[pos] & maxp
            pos += 1
            if v < maxp:
                return v
            m = 0
            while True:
                b = data[pos]
                pos += 1
                v += (b & 0x7F) << m
                m += 7
                if not b & 0x80:
                    return v

        def read_str():
            nonlocal pos
            huff = data[pos] & 0x80
            ln = read_int(7)
            raw = bytes(data[pos:pos + ln])
            pos += ln
            if huff:
                raw = huffman_decode(raw)
            return raw.decode("utf-8", errors="replace")

        while pos < len(data):
            b = data[pos]
            if b & 0x80:
                headers.append(self._get(read_int(7)))
            elif b & 0x40:
                idx = read_int(6)
                name = self._get(idx)[0] if idx else read_str()
                value = read_str()
                headers.append((name, value))
                self.dynamic.insert(0, (name, value))
                self._evict()
            elif b & 0x20:
                self.max_size = read_int(5)
                self._evict()
            else:
                idx = read_int(4)
                name = self._get(idx)[0] if idx else read_str()
                value = read_str()
                headers.append((name, value))
        return headers


# ---------------------------------------------------------------------------
# HTTP/2 + gRPC unary call
# ---------------------------------------------------------------------------

DATA, HEADERS, PRIORITY, RST_STREAM, SETTINGS, PUSH_PROMISE, PING, GOAWAY, WINDOW_UPDATE, \
    CONTINUATION = range(10)
FLAG_END_STREAM = 0x1
FLAG_ACK = 0x1
FLAG_END_HEADERS = 0x4
FLAG_PADDED = 0x8
FLAG_PRIORITY = 0x20
PREFACE = b"PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n"


def _frame(ftype, flags, stream, payload=b""):
    return struct.pack(">I", len(payload))[1:] + bytes([ftype, flags]) + \
        struct.pack(">I", stream & 0x7FFFFFFF) + payload


class GrpcResult:
    def __init__(self, header_blocks, data, reset, goaway):
        self.header_blocks = header_blocks  # list of [(name, value)]
        self.data = data
        self.reset = reset
        self.goaway = goaway

    @property
    def all_headers(self):
        return [h for block in self.header_blocks for h in block]

    def header(self, name):
        """Last value of a header (case-insensitive) across headers and trailers."""
        name = name.lower()
        val = None
        for n, v in self.all_headers:
            if n.lower() == name:
                val = v
        return val

    @property
    def messages(self):
        out = []
        d = self.data
        i = 0
        while i + 5 <= len(d):
            ln = struct.unpack(">I", d[i + 1:i + 5])[0]
            out.append(d[i + 5:i + 5 + ln])
            i += 5 + ln
        return out


def _recv_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("connection closed")
        buf += chunk
    return bytes(buf)


def grpc_call(port, service, method, message, metadata=None, host="127.0.0.1", timeout=10.0):
    """Perform one unary gRPC call with a raw protobuf request message."""
    sock = socket.create_connection((host, port), timeout=timeout)
    sock.settimeout(timeout)
    try:
        sock.sendall(PREFACE + _frame(SETTINGS, 0, 0))
        hdrs = [
            (":method", "POST"),
            (":scheme", "http"),
            (":path", f"/{service}/{method}"),
            (":authority", f"{host}:{port}"),
            ("content-type", "application/grpc"),
            ("te", "trailers"),
        ]
        for k, v in (metadata or {}).items():
            hdrs.append((k, v))
        body = b"\x00" + struct.pack(">I", len(message)) + message
        sock.sendall(_frame(HEADERS, FLAG_END_HEADERS, 1, hpack_encode(hdrs)) +
                     _frame(DATA, FLAG_END_STREAM, 1, body))

        decoder = HpackDecoder()
        blocks = []
        data = bytearray()
        pending = None
        reset = None
        goaway = None
        while True:
            try:
                head = _recv_exact(sock, 9)
            except ConnectionError:
                break
            ln = struct.unpack(">I", b"\x00" + head[:3])[0]
            ftype, flags = head[3], head[4]
            stream = struct.unpack(">I", head[5:9])[0] & 0x7FFFFFFF
            payload = _recv_exact(sock, ln) if ln else b""
            if ftype == SETTINGS:
                if not flags & FLAG_ACK:
                    sock.sendall(_frame(SETTINGS, FLAG_ACK, 0))
                continue
            if ftype == PING:
                if not flags & FLAG_ACK:
                    sock.sendall(_frame(PING, FLAG_ACK, 0, payload))
                continue
            if ftype == GOAWAY:
                goaway = payload
                break
            if stream != 1:
                continue
            if ftype in (HEADERS, CONTINUATION):
                p = payload
                if ftype == HEADERS:
                    pad = 0
                    if flags & FLAG_PADDED:
                        pad = p[0]
                        p = p[1:]
                    if flags & FLAG_PRIORITY:
                        p = p[5:]
                    if pad:
                        p = p[:-pad]
                    pending = (bytearray(p), bool(flags & FLAG_END_STREAM))
                else:
                    pending[0].extend(p)
                if flags & FLAG_END_HEADERS:
                    blocks.append(decoder.decode(bytes(pending[0])))
                    ended = pending[1]
                    pending = None
                    if ended:
                        break
            elif ftype == DATA:
                p = payload
                if flags & FLAG_PADDED:
                    pad = p[0]
                    p = p[1:len(p) - pad]
                data.extend(p)
                if ln:
                    sock.sendall(_frame(WINDOW_UPDATE, 0, 0, struct.pack(">I", ln)) +
                                 _frame(WINDOW_UPDATE, 0, 1, struct.pack(">I", ln)))
                if flags & FLAG_END_STREAM:
                    break
            elif ftype == RST_STREAM:
                reset = struct.unpack(">I", payload[:4])[0] if len(payload) >= 4 else -1
                break
        return GrpcResult(blocks, bytes(data), reset, goaway)
    finally:
        try:
            sock.close()
        except OSError:
            pass
