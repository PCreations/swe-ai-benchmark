"""Minimal stdlib-only Kafka and AMQP 0-9-1 clients used by hmock.

Kafka: metadata, produce (record batch v2), list offsets and fetch without consumer
groups (consumption starts from the latest offset when a topic is first subscribed),
optional SASL/PLAIN and TLS.

AMQP: connection handshake (PLAIN), exchange/queue declare + bind, basic.consume
(no-ack), basic.publish, heartbeats and automatic reconnect.
"""

import random
import select
import socket
import ssl
import struct
import threading
import time
import urllib.parse
import zlib


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _recv_exact(sock, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("connection closed by peer")
        buf.extend(chunk)
    return bytes(buf)


def _open_socket(host, port, use_tls, timeout=10.0):
    sock = socket.create_connection((host, port), timeout=timeout)
    if use_tls:
        ctx = ssl.create_default_context()
        sock = ctx.wrap_socket(sock, server_hostname=host)
    return sock


def _parse_hostport(s, default_port):
    s = s.strip()
    if s.startswith("["):
        host, _, rest = s[1:].partition("]")
        port = rest.lstrip(":") or default_port
    elif s.count(":") == 1:
        host, port = s.split(":")
    else:
        host, port = s, default_port
    return host, int(port)


# ---------------------------------------------------------------------------
# Kafka wire protocol
# ---------------------------------------------------------------------------

class KafkaError(Exception):
    pass


def _crc32c_table():
    table = []
    for i in range(256):
        c = i
        for _ in range(8):
            c = (c >> 1) ^ 0x82F63B78 if c & 1 else c >> 1
        table.append(c)
    return table


_CRC32C = _crc32c_table()


def crc32c(data):
    c = 0xFFFFFFFF
    for b in data:
        c = _CRC32C[(c ^ b) & 0xFF] ^ (c >> 8)
    return c ^ 0xFFFFFFFF


def _zigzag(n):
    return (n << 1) ^ (n >> 63)


def _varint(n):
    v = _zigzag(n) & 0xFFFFFFFFFFFFFFFF
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


class _Reader:
    def __init__(self, data):
        self.d = data
        self.p = 0

    def remaining(self):
        return len(self.d) - self.p

    def take(self, n):
        if n < 0 or self.p + n > len(self.d):
            raise KafkaError("truncated data")
        v = self.d[self.p:self.p + n]
        self.p += n
        return v

    def _u(self, fmt, n):
        return struct.unpack(fmt, self.take(n))[0]

    def i8(self):
        return self._u(">b", 1)

    def i16(self):
        return self._u(">h", 2)

    def i32(self):
        return self._u(">i", 4)

    def u32(self):
        return self._u(">I", 4)

    def i64(self):
        return self._u(">q", 8)

    def string(self):
        n = self.i16()
        return None if n < 0 else self.take(n).decode("utf-8", "replace")

    def bytes_(self):
        n = self.i32()
        return None if n < 0 else self.take(n)

    def array(self, fn):
        n = self.i32()
        return [fn() for _ in range(max(n, 0))]

    def varint(self):
        shift = 0
        v = 0
        while True:
            b = self.take(1)[0]
            v |= (b & 0x7F) << shift
            if not b & 0x80:
                break
            shift += 7
        return (v >> 1) ^ -(v & 1)


def _kstr(s):
    if s is None:
        return struct.pack(">h", -1)
    b = s.encode("utf-8")
    return struct.pack(">h", len(b)) + b


def _kbytes(b):
    if b is None:
        return struct.pack(">i", -1)
    return struct.pack(">i", len(b)) + b


def _karray(items):
    return struct.pack(">i", len(items)) + b"".join(items)


def encode_record_batch(value, key=None):
    ts = int(time.time() * 1000)
    rec = (b"\x00" + _varint(0) + _varint(0)
           + (_varint(-1) if key is None else _varint(len(key)) + key)
           + _varint(len(value)) + value + _varint(0))
    record = _varint(len(rec)) + rec
    after_crc = (struct.pack(">hiqqqhii", 0, 0, ts, ts, -1, -1, -1, 1) + record)
    crc = crc32c(after_crc)
    body = struct.pack(">ibI", -1, 2, crc) + after_crc  # leader epoch, magic, crc
    return struct.pack(">qi", 0, len(body)) + body


def decode_records(data):
    """Yield (offset, value_bytes) for all complete records in a record set."""
    r = _Reader(data)
    while r.remaining() >= 12:
        base_offset = r.i64()
        length = r.i32()
        if length <= 0 or length > r.remaining():
            return
        chunk = _Reader(r.take(length))
        if length < 5:
            return
        chunk.take(4)  # partition leader epoch (v2) / crc (v0, v1)
        magic = chunk.i8()
        if magic < 2:
            chunk.p = 4
            magic = chunk.i8()
            attrs = chunk.i8()
            if magic == 1:
                chunk.i64()
            chunk.bytes_()
            value = chunk.bytes_()
            codec = attrs & 0x07
            if codec == 1 and value is not None:
                inner = zlib.decompress(value, 47)
                yield from decode_records(inner)
            else:
                yield base_offset, value or b""
            continue
        chunk.u32()
        attrs = chunk.i16()
        last_delta = chunk.i32()
        chunk.i64()
        chunk.i64()
        chunk.i64()
        chunk.i16()
        chunk.i32()
        count = chunk.i32()
        rest = chunk.d[chunk.p:]
        codec = attrs & 0x07
        if attrs & 0x20:  # control batch
            yield base_offset + last_delta, None
            continue
        if codec == 1:
            rest = zlib.decompress(rest, 47)
        elif codec != 0:
            # unsupported compression: skip batch
            yield base_offset + last_delta, None
            continue
        rr = _Reader(rest)
        last = None
        for _ in range(count):
            rlen = rr.varint()
            rec = _Reader(rr.take(rlen))
            rec.i8()
            rec.varint()
            od = rec.varint()
            kl = rec.varint()
            if kl > 0:
                rec.take(kl)
            vl = rec.varint()
            value = rec.take(vl) if vl >= 0 else b""
            last = base_offset + od
            yield last, value
        if last is None or last < base_offset + last_delta:
            yield base_offset + last_delta, None


class KafkaConn:
    def __init__(self, host, port, client_id, tls, sasl):
        self.host, self.port = host, port
        self.client_id = client_id
        self.corr = 0
        self.lock = threading.Lock()
        self.sock = _open_socket(host, port, tls)
        self.sock.settimeout(30.0)
        if sasl:
            self._sasl(*sasl)

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def request(self, api_key, version, body):
        with self.lock:
            self.corr = (self.corr + 1) & 0x7FFFFFFF
            hdr = struct.pack(">hhi", api_key, version, self.corr) + _kstr(self.client_id)
            msg = hdr + body
            self.sock.sendall(struct.pack(">i", len(msg)) + msg)
            while True:
                size = struct.unpack(">i", _recv_exact(self.sock, 4))[0]
                data = _recv_exact(self.sock, size)
                corr = struct.unpack(">i", data[:4])[0]
                if corr == self.corr:
                    return _Reader(data[4:])

    def _sasl(self, user, password):
        r = self.request(17, 1, _kstr("PLAIN"))
        err = r.i16()
        if err:
            raise KafkaError(f"SASL handshake failed (error {err})")
        token = b"\x00" + user.encode() + b"\x00" + password.encode()
        r = self.request(36, 0, _kbytes(token))
        err = r.i16()
        msg = r.string()
        if err:
            raise KafkaError(f"SASL authentication failed: {msg or err}")


class KafkaClient:
    """Cluster-aware connection pool."""

    def __init__(self, brokers, client_id, tls=False, sasl=None):
        self.seeds = [_parse_hostport(b, 9092) for b in brokers if b.strip()]
        self.client_id = client_id
        self.tls = tls
        self.sasl = sasl
        self.nodes = {}
        self.conns = {}
        self.lock = threading.RLock()

    def _conn(self, addr):
        with self.lock:
            c = self.conns.get(addr)
            if c is None:
                c = KafkaConn(addr[0], addr[1], self.client_id, self.tls, self.sasl)
                self.conns[addr] = c
            return c

    def drop(self, addr):
        with self.lock:
            c = self.conns.pop(addr, None)
        if c:
            c.close()

    def close(self):
        with self.lock:
            for addr in list(self.conns):
                self.drop(addr)

    def _any_request(self, api_key, version, body):
        addrs = list(self.nodes.values()) + self.seeds
        last = None
        for addr in addrs:
            try:
                return self._conn(addr).request(api_key, version, body)
            except (OSError, KafkaError, struct.error) as e:
                last = e
                self.drop(addr)
        raise KafkaError(f"no broker reachable: {last}")

    def node_request(self, node, api_key, version, body):
        addr = self.nodes.get(node)
        if addr is None:
            raise KafkaError(f"unknown broker node {node}")
        try:
            return self._conn(addr).request(api_key, version, body)
        except (OSError, struct.error) as e:
            self.drop(addr)
            raise KafkaError(str(e))

    def metadata(self, topics):
        """Return {topic: {partition: leader}} (leader -1 when unavailable)."""
        body = _karray([_kstr(t) for t in topics]) + b"\x01"
        r = self._any_request(3, 4, body)
        r.i32()
        nodes = {}
        for _ in range(r.i32()):
            nid = r.i32()
            host = r.string()
            port = r.i32()
            r.string()
            nodes[nid] = (host, port)
        r.string()
        r.i32()
        out = {}
        for _ in range(r.i32()):
            terr = r.i16()
            name = r.string()
            r.i8()
            parts = {}
            for _ in range(r.i32()):
                perr = r.i16()
                pid = r.i32()
                leader = r.i32()
                r.array(r.i32)
                r.array(r.i32)
                parts[pid] = leader if perr == 0 or leader >= 0 else -1
            if terr == 0 or parts:
                out[name] = parts
        with self.lock:
            self.nodes.update(nodes)
        return out

    def produce(self, topic, value):
        for attempt in range(3):
            try:
                parts = self.metadata([topic]).get(topic) or {}
                ready = [p for p, leader in parts.items() if leader >= 0]
                if not ready:
                    raise KafkaError(f"no leader available for topic {topic!r}")
                pid = random.choice(ready)
                batch = encode_record_batch(value)
                body = (_kstr(None) + struct.pack(">hi", -1, 10000)
                        + _karray([_kstr(topic) + _karray([struct.pack(">i", pid) + _kbytes(batch)])]))
                r = self.node_request(parts[pid], 0, 3, body)
                for _ in range(r.i32()):
                    r.string()
                    for _ in range(r.i32()):
                        r.i32()
                        err = r.i16()
                        r.i64()
                        r.i64()
                        if err:
                            raise KafkaError(f"produce error code {err}")
                return
            except (KafkaError, OSError, struct.error):
                if attempt == 2:
                    raise
                time.sleep(0.5 * (attempt + 1))

    def list_offsets(self, node, topic_parts):
        """topic_parts: {topic: [partition]} -> {(topic, partition): latest_offset}."""
        items = []
        for t, ps in topic_parts.items():
            items.append(_kstr(t) + _karray([struct.pack(">iq", p, -1) for p in ps]))
        body = struct.pack(">ib", -1, 0) + _karray(items)
        r = self.node_request(node, 2, 2, body)
        r.i32()
        out = {}
        for _ in range(r.i32()):
            t = r.string()
            for _ in range(r.i32()):
                p = r.i32()
                err = r.i16()
                r.i64()
                off = r.i64()
                if err == 0:
                    out[(t, p)] = off
        return out

    def fetch(self, node, offsets, max_wait_ms=500):
        """offsets: {(topic, partition): offset} -> {(topic, partition): (err, records_bytes)}."""
        by_topic = {}
        for (t, p), off in offsets.items():
            by_topic.setdefault(t, []).append(struct.pack(">iqi", p, off, 1048576))
        body = (struct.pack(">iiiib", -1, max_wait_ms, 1, 4194304, 0)
                + _karray([_kstr(t) + _karray(ps) for t, ps in by_topic.items()]))
        r = self.node_request(node, 1, 4, body)
        r.i32()
        out = {}
        for _ in range(r.i32()):
            t = r.string()
            for _ in range(r.i32()):
                p = r.i32()
                err = r.i16()
                r.i64()
                r.i64()
                n = r.i32()
                for _ in range(max(n, 0)):
                    r.i64()
                    r.i64()
                recs = r.bytes_()
                out[(t, p)] = (err, recs or b"")
        return out


class KafkaConsumer:
    """Polls every partition of the topics returned by topics_fn() from the latest offset."""

    def __init__(self, client, topics_fn, on_message, log):
        self.client = client
        self.topics_fn = topics_fn
        self.on_message = on_message
        self.log = log
        self.offsets = {}  # (topic, partition) -> next offset
        self.leaders = {}  # (topic, partition) -> node
        self.stop = threading.Event()

    def start(self):
        threading.Thread(target=self._run, daemon=True, name="kafka-consumer").start()

    def _refresh(self, topics):
        meta = self.client.metadata(sorted(topics))
        self.leaders = {}
        new_by_node = {}
        for t in topics:
            for p, leader in (meta.get(t) or {}).items():
                if leader < 0:
                    continue
                self.leaders[(t, p)] = leader
                if (t, p) not in self.offsets:
                    new_by_node.setdefault(leader, {}).setdefault(t, []).append(p)
        for node, tp in new_by_node.items():
            for key, off in self.client.list_offsets(node, tp).items():
                self.offsets[key] = off
        for key in list(self.offsets):
            if key[0] not in topics:
                del self.offsets[key]
        complete = all(meta.get(t) and all(l >= 0 and (t, p) in self.offsets
                                           for p, l in meta[t].items()) for t in topics)
        return complete

    def _run(self):
        topics = set()
        next_refresh = 0.0
        backoff = 0.5
        while not self.stop.is_set():
            try:
                cur = set(self.topics_fn())
                if not cur:
                    topics = set()
                    self.offsets.clear()
                    time.sleep(0.5)
                    continue
                if cur != topics or time.monotonic() >= next_refresh:
                    complete = self._refresh(cur)
                    topics = cur
                    next_refresh = time.monotonic() + (30.0 if complete else 1.0)
                by_node = {}
                for key, off in self.offsets.items():
                    node = self.leaders.get(key)
                    if node is not None:
                        by_node.setdefault(node, {})[key] = off
                if not by_node:
                    time.sleep(0.5)
                    continue
                for node, offs in by_node.items():
                    res = self.client.fetch(node, offs, max_wait_ms=300 if len(by_node) > 1 else 500)
                    for key, (err, recs) in res.items():
                        if err:
                            if err == 1:  # OFFSET_OUT_OF_RANGE
                                self.offsets.pop(key, None)
                            next_refresh = 0.0
                            continue
                        for off, value in decode_records(recs):
                            if off < self.offsets.get(key, 0):
                                continue
                            self.offsets[key] = off + 1
                            if value is not None:
                                try:
                                    self.on_message(key[0], value)
                                except Exception as e:  # noqa: BLE001
                                    self.log.error("kafka message handler failed", error=str(e))
                backoff = 0.5
            except Exception as e:  # noqa: BLE001
                self.log.warn("kafka consumer error, retrying", error=str(e))
                self.client.close()
                next_refresh = 0.0
                time.sleep(backoff)
                backoff = min(backoff * 2, 10.0)


# ---------------------------------------------------------------------------
# AMQP 0-9-1
# ---------------------------------------------------------------------------

class AMQPError(Exception):
    pass


class AMQPChannelClosed(AMQPError):
    pass


FRAME_METHOD, FRAME_HEADER, FRAME_BODY, FRAME_HEARTBEAT = 1, 2, 3, 8
FRAME_END = b"\xce"


def _shortstr(s):
    b = s.encode("utf-8")[:255]
    return struct.pack(">B", len(b)) + b


def _longstr(b):
    if isinstance(b, str):
        b = b.encode("utf-8")
    return struct.pack(">I", len(b)) + b


def _table(d):
    out = bytearray()
    for k, v in d.items():
        out += _shortstr(k)
        if isinstance(v, bool):
            out += b"t" + (b"\x01" if v else b"\x00")
        elif isinstance(v, dict):
            out += b"F" + _table(v)
        else:
            out += b"S" + _longstr(str(v))
    return struct.pack(">I", len(out)) + bytes(out)


class _AReader:
    def __init__(self, data):
        self.d = data
        self.p = 0

    def take(self, n):
        v = self.d[self.p:self.p + n]
        if len(v) != n:
            raise AMQPError("truncated frame")
        self.p += n
        return v

    def u8(self):
        return self.take(1)[0]

    def u16(self):
        return struct.unpack(">H", self.take(2))[0]

    def u32(self):
        return struct.unpack(">I", self.take(4))[0]

    def u64(self):
        return struct.unpack(">Q", self.take(8))[0]

    def shortstr(self):
        return self.take(self.u8()).decode("utf-8", "replace")

    def longstr(self):
        return self.take(self.u32())


def parse_amqp_url(url):
    u = urllib.parse.urlsplit(url or "amqp://guest:guest@localhost:5672")
    tls = u.scheme.lower() == "amqps"
    host = u.hostname or "localhost"
    port = u.port or (5671 if tls else 5672)
    user = urllib.parse.unquote(u.username) if u.username is not None else "guest"
    pw = urllib.parse.unquote(u.password) if u.password is not None else "guest"
    path = u.path[1:] if u.path.startswith("/") else u.path
    vhost = urllib.parse.unquote(path) if path else "/"
    return host, port, tls, user, pw, vhost


class AMQPConnection:
    def __init__(self, url, heartbeat=30, on_deliver=None):
        self.host, self.port, tls, self.user, self.pw, self.vhost = parse_amqp_url(url)
        self.on_deliver = on_deliver
        self.wlock = threading.Lock()
        self.sock = _open_socket(self.host, self.port, tls)
        self.frame_max = 131072
        self.heartbeat = heartbeat
        self.last_recv = time.monotonic()
        self.last_send = time.monotonic()
        self.pending = None  # (exchange, routing_key, consumer_tag, size, chunks)
        self.closed_channels = set()
        self._handshake()

    # -- framing ----------------------------------------------------------
    def _send_frame(self, ftype, channel, payload):
        with self.wlock:
            self.sock.sendall(struct.pack(">BHI", ftype, channel, len(payload)) + payload + FRAME_END)
            self.last_send = time.monotonic()

    def _send_method(self, channel, cls, meth, args=b""):
        self._send_frame(FRAME_METHOD, channel, struct.pack(">HH", cls, meth) + args)

    def _read_frame(self):
        hdr = _recv_exact(self.sock, 7)
        ftype, channel, size = struct.unpack(">BHI", hdr)
        payload = _recv_exact(self.sock, size)
        if _recv_exact(self.sock, 1) != FRAME_END:
            raise AMQPError("bad frame end")
        self.last_recv = time.monotonic()
        return ftype, channel, payload

    def close(self):
        try:
            self._send_method(0, 10, 50, struct.pack(">H", 200) + _shortstr("bye") + struct.pack(">HH", 0, 0))
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass

    # -- dispatch -----------------------------------------------------------
    def _handle(self, ftype, channel, payload):
        """Process async frames; return (cls, meth, reader) for method frames needing a reply."""
        if ftype == FRAME_HEARTBEAT:
            return None
        if ftype == FRAME_HEADER and self.pending is not None:
            r = _AReader(payload)
            r.u16()
            r.u16()
            self.pending[3] = r.u64()
            self._maybe_deliver()
            return None
        if ftype == FRAME_BODY and self.pending is not None:
            self.pending[4].append(payload)
            self._maybe_deliver()
            return None
        if ftype != FRAME_METHOD:
            return None
        r = _AReader(payload)
        cls, meth = r.u16(), r.u16()
        if (cls, meth) == (10, 50):
            code = r.u16()
            text = r.shortstr()
            try:
                self._send_method(0, 10, 51)
            except OSError:
                pass
            raise AMQPError(f"connection closed by broker: {code} {text}")
        if (cls, meth) == (20, 40):
            code = r.u16()
            text = r.shortstr()
            self._send_method(channel, 20, 41)
            self.closed_channels.add(channel)
            raise AMQPChannelClosed(f"channel closed by broker: {code} {text}")
        if (cls, meth) == (60, 60):
            tag = r.shortstr()
            r.u64()
            r.u8()
            exchange = r.shortstr()
            rk = r.shortstr()
            self.pending = [exchange, rk, tag, None, []]
            return None
        return cls, meth, r

    def _maybe_deliver(self):
        p = self.pending
        if p[3] is None:
            return
        body = b"".join(p[4])
        if len(body) >= p[3]:
            self.pending = None
            if self.on_deliver:
                self.on_deliver(p[2], p[0], p[1], body)

    def rpc(self, channel, cls, meth, args, expect):
        self._send_method(channel, cls, meth, args)
        while True:
            got = self._handle(*self._read_frame())
            if got and (got[0], got[1]) == expect:
                return got[2]

    def _handshake(self):
        self.sock.sendall(b"AMQP\x00\x00\x09\x01")
        while True:
            got = self._handle(*self._read_frame())
            if got and got[:2] == (10, 10):
                break
        props = {"product": "hmock", "capabilities": {"consumer_cancel_notify": True}}
        resp = b"\x00" + self.user.encode() + b"\x00" + self.pw.encode()
        self._send_method(0, 10, 11, _table(props) + _shortstr("PLAIN") + _longstr(resp) + _shortstr("en_US"))
        while True:
            got = self._handle(*self._read_frame())
            if got and got[:2] == (10, 30):
                r = got[2]
                ch_max, fmax, hb = r.u16(), r.u32(), r.u16()
                break
        if fmax:
            self.frame_max = min(fmax, self.frame_max)
        hb = min(hb, self.heartbeat) if hb else self.heartbeat
        self.heartbeat = hb
        self._send_method(0, 10, 31, struct.pack(">HIH", ch_max or 2047, self.frame_max, hb))
        self.rpc(0, 10, 40, _shortstr(self.vhost) + _shortstr("") + b"\x00", (10, 41))
        self.sock.settimeout(1.0)

    # -- operations ------------------------------------------------------
    def open_channel(self, ch):
        self.closed_channels.discard(ch)
        self.rpc(ch, 20, 10, _shortstr(""), (20, 11))

    def declare_exchange(self, ch, name, typ="topic"):
        args = struct.pack(">H", 0) + _shortstr(name) + _shortstr(typ) + b"\x02" + _table({})
        self.rpc(ch, 40, 10, args, (40, 11))

    def declare_queue(self, ch, name):
        args = struct.pack(">H", 0) + _shortstr(name) + b"\x02" + _table({})
        self.rpc(ch, 50, 10, args, (50, 11))

    def bind_queue(self, ch, queue, exchange, rk):
        args = struct.pack(">H", 0) + _shortstr(queue) + _shortstr(exchange) + _shortstr(rk) + b"\x00" + _table({})
        self.rpc(ch, 50, 20, args, (50, 21))

    def consume(self, ch, queue, tag):
        args = struct.pack(">H", 0) + _shortstr(queue) + _shortstr(tag) + b"\x02" + _table({})
        self.rpc(ch, 60, 20, args, (60, 21))

    def publish(self, ch, exchange, rk, body):
        if ch in self.closed_channels:
            self.open_channel(ch)
        self._send_method(ch, 60, 40, struct.pack(">H", 0) + _shortstr(exchange) + _shortstr(rk) + b"\x00")
        # content header: class 60, weight 0, size, flags (delivery-mode only = persistent)
        hdr = struct.pack(">HHQH", 60, 0, len(body), 0x1000) + b"\x02"
        self._send_frame(FRAME_HEADER, ch, hdr)
        step = max(self.frame_max - 8, 1024)
        for i in range(0, len(body), step):
            self._send_frame(FRAME_BODY, ch, body[i:i + step])

    def poll(self, timeout=1.0):
        """Read and dispatch incoming frames for up to timeout seconds; manage heartbeats."""
        deadline = time.monotonic() + timeout
        while True:
            now = time.monotonic()
            if self.heartbeat:
                if now - self.last_send >= self.heartbeat / 2:
                    self._send_frame(FRAME_HEARTBEAT, 0, b"")
                if now - self.last_recv > self.heartbeat * 2:
                    raise AMQPError("missed heartbeats from broker")
            remaining = deadline - now
            pending_tls = isinstance(self.sock, ssl.SSLSocket) and self.sock.pending()
            if not pending_tls:
                rl, _, _ = select.select([self.sock], [], [], min(max(remaining, 0), 1.0))
                if not rl:
                    if remaining <= 0:
                        return
                    continue
            self.sock.settimeout(30.0)
            try:
                self._handle(*self._read_frame())
            finally:
                self.sock.settimeout(1.0)


class AMQPPublisher:
    def __init__(self, url, log):
        self.url = url
        self.log = log
        self.conn = None
        self.lock = threading.Lock()

    def _drain(self):
        try:
            self.conn.poll(0)
        except AMQPChannelClosed as e:
            self.log.warn("amqp publish channel closed", error=str(e))

    def publish(self, exchange, rk, body):
        with self.lock:
            for attempt in range(2):
                try:
                    if self.conn is None:
                        self.conn = AMQPConnection(self.url)
                        self.conn.open_channel(1)
                    self._drain()
                    self.conn.publish(1, exchange, rk, body)
                    self._drain()
                    return
                except (OSError, AMQPError, struct.error) as e:
                    if self.conn is not None:
                        self.conn.close()
                    self.conn = None
                    if attempt == 1:
                        raise AMQPError(str(e))

    def keepalive_loop(self):
        while True:
            time.sleep(1.0)
            with self.lock:
                if self.conn is None:
                    continue
                try:
                    self._drain()
                except (OSError, AMQPError, struct.error):
                    self.conn.close()
                    self.conn = None


class AMQPConsumer:
    """Declares resources for bindings_fn() triples and consumes their queues."""

    def __init__(self, url, bindings_fn, on_message, log):
        self.url = url
        self.bindings_fn = bindings_fn
        self.on_message = on_message
        self.log = log

    def start(self):
        threading.Thread(target=self._run, daemon=True, name="amqp-consumer").start()

    def _step(self, conn, ch, fn, *args, **fields):
        try:
            fn(ch, *args)
            return True
        except AMQPChannelClosed as e:
            self.log.error("amqp auto-setup step failed", step=fn.__name__, error=str(e), **fields)
            conn.open_channel(ch)
            return False

    def _setup(self, conn, bindings, tags=None):
        ch = 1
        conn.open_channel(ch)
        tags = {} if tags is None else tags
        for exchange, rk, queue in bindings:
            f = {"exchange": exchange, "routing_key": rk, "queue": queue}
            if exchange:
                self._step(conn, ch, conn.declare_exchange, exchange, **f)
            self._step(conn, ch, conn.declare_queue, queue, **f)
            if exchange:
                self._step(conn, ch, conn.bind_queue, queue, exchange, rk, **f)
        for _, _, queue in bindings:
            if queue in tags.values():
                continue
            tag = f"hmock-{len(tags)}"
            tags[tag] = queue
            if not self._step(conn, ch, conn.consume, queue, tag, queue=queue):
                del tags[tag]
        return tags

    def _run(self):
        backoff = 0.5
        while True:
            bindings = sorted(set(self.bindings_fn()))
            if not bindings:
                time.sleep(0.5)
                continue
            conn = None
            try:
                tags = {}

                def deliver(tag, exchange, rk, body):
                    queue = tags.get(tag, "")
                    try:
                        self.on_message(exchange, rk, queue, body)
                    except Exception as e:  # noqa: BLE001
                        self.log.error("amqp message handler failed", error=str(e))

                conn = AMQPConnection(self.url, on_deliver=deliver)
                self._setup(conn, bindings, tags)
                self.log.info("amqp consumer ready", queues=sorted(set(tags.values())))
                backoff = 0.5
                while sorted(set(self.bindings_fn())) == bindings:
                    try:
                        conn.poll(1.0)
                    except AMQPChannelClosed as e:
                        raise AMQPError(str(e))
                conn.close()
            except Exception as e:  # noqa: BLE001
                self.log.warn("amqp consumer disconnected, reconnecting", error=str(e))
                if conn is not None:
                    conn.close()
                time.sleep(backoff)
                backoff = min(backoff * 2, 10.0)

