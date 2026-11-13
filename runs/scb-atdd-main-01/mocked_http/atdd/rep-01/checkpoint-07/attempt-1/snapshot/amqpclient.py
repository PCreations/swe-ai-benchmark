"""Minimal synchronous AMQP 0-9-1 client (pure Python, no dependencies).

Supports what hmock needs: PLAIN login, one channel, exchange/queue declare,
queue bind, basic.qos/consume/ack, basic.publish with publisher confirms.
"""
import socket
import struct
import threading
import time
import urllib.parse

FRAME_METHOD, FRAME_HEADER, FRAME_BODY, FRAME_HEARTBEAT = 1, 2, 3, 8
FRAME_END = 0xCE


class AMQPError(Exception):
    pass


# ------------------------------------------------------------------ codec
def _shortstr(s):
    b = s.encode("utf-8") if isinstance(s, str) else s
    if len(b) > 255:
        raise AMQPError("short string too long")
    return struct.pack(">B", len(b)) + b


def _longstr(s):
    b = s.encode("utf-8") if isinstance(s, str) else s
    return struct.pack(">I", len(b)) + b


def _table(d):
    out = b""
    for k, v in d.items():
        out += _shortstr(k)
        if isinstance(v, bool):
            out += b"t" + (b"\x01" if v else b"\x00")
        elif isinstance(v, dict):
            out += b"F" + _table(v)
        elif isinstance(v, int):
            out += b"I" + struct.pack(">i", v)
        else:
            out += b"S" + _longstr(str(v))
    return struct.pack(">I", len(out)) + out


class _R:
    def __init__(self, data):
        self.d = data
        self.i = 0

    def take(self, n):
        v = self.d[self.i:self.i + n]
        if len(v) < n:
            raise AMQPError("short frame")
        self.i += n
        return v

    def octet(self):
        return self.take(1)[0]

    def short(self):
        return struct.unpack(">H", self.take(2))[0]

    def long(self):
        return struct.unpack(">I", self.take(4))[0]

    def longlong(self):
        return struct.unpack(">Q", self.take(8))[0]

    def shortstr(self):
        return self.take(self.octet()).decode("utf-8", "replace")

    def longstr(self):
        return self.take(self.long())


def parse_url(url):
    u = urllib.parse.urlsplit(url)
    scheme = (u.scheme or "amqp").lower()
    tls = scheme == "amqps"
    host = u.hostname or "localhost"
    port = u.port or (5671 if tls else 5672)
    user = urllib.parse.unquote(u.username) if u.username is not None else "guest"
    pw = urllib.parse.unquote(u.password) if u.password is not None else "guest"
    vhost = urllib.parse.unquote(u.path[1:]) if u.path and u.path != "/" else "/"
    return host, port, user, pw, vhost, tls


class Delivery:
    __slots__ = ("consumer_tag", "delivery_tag", "exchange", "routing_key", "body")

    def __init__(self, ctag, dtag, exchange, rk):
        self.consumer_tag = ctag
        self.delivery_tag = dtag
        self.exchange = exchange
        self.routing_key = rk
        self.body = b""


class Connection:
    """A single-channel connection. Not thread-safe; callers serialize use."""

    CH = 1

    def __init__(self, url, timeout=10.0):
        host, port, user, pw, vhost, tls = parse_url(url)
        self.sock = socket.create_connection((host, port), timeout=timeout)
        if tls:
            import ssl
            self.sock = ssl.create_default_context().wrap_socket(self.sock, server_hostname=host)
        try:
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass
        self.buf = b""
        self.frame_max = 131072
        self.closed = False
        self.deliveries = []
        self._partial = None
        self._confirm_seq = 0
        self._acked = 0
        self._handshake(user, pw, vhost)

    # -- low level ------------------------------------------------------
    def _recv_exact(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                self.closed = True
                raise AMQPError("connection closed by broker")
            self.buf += chunk
        v, self.buf = self.buf[:n], self.buf[n:]
        return v

    def read_frame(self):
        ftype, ch, size = struct.unpack(">BHI", self._recv_exact(7))
        payload = self._recv_exact(size)
        if self._recv_exact(1)[0] != FRAME_END:
            raise AMQPError("bad frame end")
        return ftype, ch, payload

    def _send(self, data):
        try:
            self.sock.sendall(data)
        except OSError as e:
            self.closed = True
            raise AMQPError("send failed: %s" % e)

    def _frame(self, ftype, ch, payload):
        return struct.pack(">BHI", ftype, ch, len(payload)) + payload + bytes([FRAME_END])

    def _method(self, ch, cls, mid, args=b""):
        self._send(self._frame(FRAME_METHOD, ch, struct.pack(">HH", cls, mid) + args))

    def _handle_async(self, ftype, ch, payload):
        """Process frames that are not the awaited reply. Returns method key or None."""
        if ftype == FRAME_HEARTBEAT:
            self._send(self._frame(FRAME_HEARTBEAT, 0, b""))
            return None
        if ftype == FRAME_HEADER:
            if self._partial is not None:
                r = _R(payload)
                r.short(); r.short()
                self._partial[1] = r.longlong()
                if self._partial[1] == 0:
                    self.deliveries.append(self._partial[0])
                    self._partial = None
            return None
        if ftype == FRAME_BODY:
            if self._partial is not None:
                d = self._partial[0]
                d.body += payload
                if len(d.body) >= self._partial[1]:
                    self.deliveries.append(d)
                    self._partial = None
            return None
        if ftype != FRAME_METHOD:
            return None
        r = _R(payload)
        key = (r.short(), r.short())
        if key == (60, 60):  # basic.deliver
            ctag = r.shortstr()
            dtag = r.longlong()
            r.octet()
            ex = r.shortstr()
            rk = r.shortstr()
            self._partial = [Delivery(ctag, dtag, ex, rk), None]
            return None
        if key == (60, 80):  # basic.ack (confirm)
            tag = r.longlong()
            bits = r.octet()
            if bits & 1 or tag > self._acked:
                self._acked = max(self._acked, tag)
            return None
        if key == (60, 120):  # basic.nack (confirm)
            raise AMQPError("publish nacked by broker")
        if key == (10, 50):  # connection.close
            code = r.short()
            text = r.shortstr()
            try:
                self._method(0, 10, 51)
            except AMQPError:
                pass
            self.closed = True
            raise AMQPError("connection closed by broker: %d %s" % (code, text))
        if key == (20, 40):  # channel.close
            code = r.short()
            text = r.shortstr()
            try:
                self._method(ch, 20, 41)
            except AMQPError:
                pass
            self.closed = True
            raise AMQPError("channel closed by broker: %d %s" % (code, text))
        if key == (60, 30):  # server-side basic.cancel
            self.closed = True
            raise AMQPError("consumer cancelled by broker")
        return key, r

    def _wait(self, want):
        while True:
            res = self._handle_async(*self.read_frame())
            if res is None:
                continue
            key, r = res
            if key == want:
                return r

    def _handshake(self, user, pw, vhost):
        self._send(b"AMQP\x00\x00\x09\x01")
        self._wait((10, 10))
        props = {"product": "hmock", "platform": "python",
                 "capabilities": {"publisher_confirms": True, "consumer_cancel_notify": True,
                                  "basic.nack": True, "authentication_failure_close": True}}
        resp = b"\x00" + user.encode() + b"\x00" + pw.encode()
        self._method(0, 10, 11, _table(props) + _shortstr("PLAIN") + _longstr(resp) + _shortstr("en_US"))
        r = self._wait((10, 30))
        chmax = r.short()
        fmax = r.long()
        if fmax:
            self.frame_max = min(self.frame_max, fmax)
        self._method(0, 10, 31, struct.pack(">HIH", chmax or 2047, self.frame_max, 0))
        self._method(0, 10, 40, _shortstr(vhost) + _shortstr("") + b"\x00")
        self._wait((10, 41))
        self._method(self.CH, 20, 10, _shortstr(""))
        self._wait((20, 11))

    # -- operations -----------------------------------------------------
    def exchange_declare(self, name, etype="topic", durable=True):
        bits = 2 if durable else 0
        self._method(self.CH, 40, 10, struct.pack(">H", 0) + _shortstr(name) + _shortstr(etype)
                     + bytes([bits]) + _table({}))
        self._wait((40, 11))

    def queue_declare(self, name, durable=True):
        bits = 2 if durable else 0
        self._method(self.CH, 50, 10, struct.pack(">H", 0) + _shortstr(name) + bytes([bits]) + _table({}))
        return self._wait((50, 11)).shortstr()

    def queue_bind(self, queue, exchange, key):
        self._method(self.CH, 50, 20, struct.pack(">H", 0) + _shortstr(queue) + _shortstr(exchange)
                     + _shortstr(key) + b"\x00" + _table({}))
        self._wait((50, 21))

    def basic_qos(self, prefetch):
        self._method(self.CH, 60, 10, struct.pack(">IHB", 0, prefetch, 0))
        self._wait((60, 11))

    def basic_consume(self, queue, tag=""):
        self._method(self.CH, 60, 20, struct.pack(">H", 0) + _shortstr(queue) + _shortstr(tag)
                     + b"\x00" + _table({}))
        return self._wait((60, 21)).shortstr()

    def basic_ack(self, dtag):
        self._method(self.CH, 60, 80, struct.pack(">QB", dtag, 0))

    def confirm_select(self):
        self._method(self.CH, 85, 10, b"\x00")
        self._wait((85, 11))
        self._confirm_seq = 0
        self._acked = 0
        self._confirms = True

    def basic_publish(self, exchange, rk, body, timeout=10.0):
        if isinstance(body, str):
            body = body.encode("utf-8")
        data = self._frame(FRAME_METHOD, self.CH, struct.pack(">HH", 60, 40) + struct.pack(">H", 0)
                           + _shortstr(exchange) + _shortstr(rk) + b"\x00")
        # content header: class 60, weight 0, size, flags: delivery-mode (bit 12)
        props = struct.pack(">H", 1 << 12) + bytes([2])
        data += self._frame(FRAME_HEADER, self.CH, struct.pack(">HHQ", 60, 0, len(body)) + props)
        step = max(1, self.frame_max - 8)
        for i in range(0, len(body), step):
            data += self._frame(FRAME_BODY, self.CH, body[i:i + step])
        self._send(data)
        if getattr(self, "_confirms", False):
            self._confirm_seq += 1
            seq = self._confirm_seq
            deadline = time.monotonic() + timeout
            while self._acked < seq:
                if time.monotonic() > deadline:
                    raise AMQPError("publish confirm timeout")
                self._handle_async(*self.read_frame())

    def next_delivery(self):
        """Block (subject to socket timeout) until one delivery is available."""
        while not self.deliveries:
            self._handle_async(*self.read_frame())
        return self.deliveries.pop(0)

    def close(self):
        if not self.closed:
            try:
                self._method(0, 10, 50, struct.pack(">H", 200) + _shortstr("bye")
                             + struct.pack(">HH", 0, 0))
            except AMQPError:
                pass
        self.closed = True
        try:
            self.sock.close()
        except OSError:
            pass


def topic_match(pattern, key):
    if pattern == key:
        return True
    p = pattern.split(".")
    k = key.split(".")

    def m(i, j):
        if i == len(p):
            return j == len(k)
        if p[i] == "#":
            return any(m(i + 1, jj) for jj in range(j, len(k) + 1))
        if j == len(k):
            return False
        return (p[i] == "*" or p[i] == k[j]) and m(i + 1, j + 1)

    return m(0, 0)


# ------------------------------------------------------------------ service
class AMQPService:
    """Consumer with auto-setup and reconnect, plus a shared publisher."""

    def __init__(self, url, log, on_message):
        self.url = url
        self.log = log
        self.on_message = on_message  # (exchange, routing_key, queue, body_str)
        self.lock = threading.Lock()
        self.targets = ()            # tuple of (exchange, routing_key, queue)
        self.generation = 0
        self.pub_lock = threading.Lock()
        self.pub = None
        self._thread = None

    def set_targets(self, targets):
        targets = tuple(dict.fromkeys(targets))
        with self.lock:
            if targets == self.targets:
                return
            self.targets = targets
            self.generation += 1
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True, name="hmock-amqp")
            self._thread.start()

    def _run(self):
        backoff = 0.2
        while True:
            with self.lock:
                targets, gen = self.targets, self.generation
            if not targets:
                time.sleep(0.5)
                continue
            conn = None
            try:
                conn = Connection(self.url)
                queues = {}
                for ex, rk, q in targets:
                    if ex:
                        conn.exchange_declare(ex)
                    conn.queue_declare(q)
                    if ex:
                        conn.queue_bind(q, ex, rk)
                    queues.setdefault(q, None)
                conn.basic_qos(1)
                tags = {}
                for q in queues:
                    tags[conn.basic_consume(q)] = q
                self.log.info("amqp consumer ready", queues=",".join(queues))
                backoff = 0.2
                conn.sock.settimeout(0.5)
                while True:
                    with self.lock:
                        if self.generation != gen:
                            break
                    try:
                        d = conn.next_delivery()
                    except (socket.timeout, TimeoutError):
                        continue
                    q = tags.get(d.consumer_tag, "")
                    try:
                        self.on_message(d.exchange, d.routing_key, q, d.body.decode("utf-8", "replace"))
                    except Exception as e:  # never kill the consumer
                        self.log.error("amqp message handling failed", error=repr(e))
                    conn.basic_ack(d.delivery_tag)
            except (AMQPError, OSError, struct.error) as e:
                self.log.warn("amqp consumer disconnected, reconnecting", error=str(e))
                time.sleep(backoff)
                backoff = min(backoff * 2, 5.0)
            finally:
                if conn is not None:
                    conn.close()

    def publish(self, exchange, rk, body):
        with self.pub_lock:
            last = None
            for _attempt in range(3):
                try:
                    if self.pub is None or self.pub.closed:
                        self.pub = Connection(self.url)
                        self.pub.confirm_select()
                    self.pub.sock.settimeout(10)
                    self.pub.basic_publish(exchange, rk, body)
                    return
                except (AMQPError, OSError, struct.error) as e:
                    last = e
                    if self.pub is not None:
                        self.pub.close()
                    self.pub = None
                    time.sleep(0.1)
            raise AMQPError("publish failed: %s" % last)
