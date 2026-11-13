"""Minimal in-process fake AMQP 0-9-1 broker used by the acceptance tests.

Supports: connection handshake (PLAIN), channels, exchange/queue declare,
queue bind, basic.qos, basic.consume/cancel, basic.publish (with publisher
confirms), basic.deliver, basic.ack/nack/reject, heartbeats and close.
Routing: default exchange routes by queue name; other exchanges match the
binding key exactly, or with topic wildcards (* and #).
"""
import socket
import struct
import threading
import time

FRAME_END = b"\xce"


# ---------------------------------------------------------------- encoding
def shortstr(s):
    b = s.encode() if isinstance(s, str) else s
    return struct.pack(">B", len(b)) + b


def longstr(s):
    b = s.encode() if isinstance(s, str) else s
    return struct.pack(">I", len(b)) + b


def table(d):
    out = b""
    for k, v in d.items():
        out += shortstr(k)
        if isinstance(v, bool):
            out += b"t" + (b"\x01" if v else b"\x00")
        elif isinstance(v, dict):
            out += b"F" + table(v)
        elif isinstance(v, int):
            out += b"I" + struct.pack(">i", v)
        else:
            out += b"S" + longstr(str(v))
    return struct.pack(">I", len(out)) + out


class Reader:
    def __init__(self, data):
        self.d = data
        self.i = 0

    def take(self, n):
        v = self.d[self.i:self.i + n]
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

    def table(self):
        self.take(self.long())
        return {}


def topic_match(pattern, key):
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


# ---------------------------------------------------------------- broker
class FakeAMQPBroker:
    def __init__(self):
        self.lock = threading.RLock()
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(50)
        self.port = self.sock.getsockname()[1]
        self.exchanges = {}          # name -> type
        self.queues = {}             # name -> list of pending bodies (tuple)
        self.bindings = []           # (queue, exchange, key)
        self.consumers = []          # dicts: conn, channel, tag, queue
        self.consume_count = {}      # queue -> total basic.consume seen
        self.published = []          # (exchange, routing_key, body bytes)
        self.connections = []
        self.connection_count = 0
        self.closed = False
        self._dtag = 0
        threading.Thread(target=self._accept, daemon=True).start()

    @property
    def url(self):
        return "amqp://guest:guest@127.0.0.1:%d" % self.port

    # -- public helpers ---------------------------------------------------
    def wait_for(self, pred, timeout=20):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self.lock:
                if pred():
                    return True
            time.sleep(0.05)
        with self.lock:
            return bool(pred())

    def has_binding(self, queue, exchange, key):
        return (queue, exchange, key) in self.bindings

    def active_consumers(self, queue):
        return [c for c in self.consumers if c["queue"] == queue]

    def published_to(self, exchange, routing_key):
        return [b.decode("utf-8", "replace") for e, r, b in self.published
                if e == exchange and r == routing_key]

    def inject(self, exchange, routing_key, body):
        """Publish a message as if from an external producer."""
        if isinstance(body, str):
            body = body.encode()
        with self.lock:
            self._route(exchange, routing_key, body, record=False)

    def drop_connections(self):
        with self.lock:
            conns = list(self.connections)
            self.connections = []
            self.consumers = []
        for c in conns:
            c.kill()

    def close(self):
        self.closed = True
        try:
            self.sock.close()
        except OSError:
            pass
        self.drop_connections()

    # -- internals --------------------------------------------------------
    def _accept(self):
        while not self.closed:
            try:
                s, _ = self.sock.accept()
            except OSError:
                return
            c = _Conn(self, s)
            with self.lock:
                self.connections.append(c)
                self.connection_count += 1
            threading.Thread(target=c.run, daemon=True).start()

    def _route(self, exchange, rk, body, record=True):
        if record:
            self.published.append((exchange, rk, body))
        targets = []
        if exchange == "":
            if rk in self.queues:
                targets.append(rk)
        else:
            for q, e, k in self.bindings:
                if e == exchange and (k == rk or topic_match(k, rk)) and q not in targets:
                    targets.append(q)
        for q in targets:
            self.queues.setdefault(q, []).append((exchange, rk, body))
            self._dispatch(q)

    def _dispatch(self, q):
        pending = self.queues.get(q, [])
        while pending:
            cons = self.active_consumers(q)
            if not cons:
                return
            c = cons[0]
            exchange, rk, body = pending.pop(0)
            self._dtag += 1
            c["conn"].deliver(c["channel"], c["tag"], self._dtag, exchange, rk, body)
            # rotate for fairness
            self.consumers.remove(c)
            self.consumers.append(c)


class _Conn:
    def __init__(self, broker, sock):
        self.b = broker
        self.s = sock
        self.wlock = threading.Lock()
        self.alive = True
        self.frame_max = 131072
        self.pending = {}     # channel -> [exchange, rk, size, bytearray]
        self.confirm = {}     # channel -> next publish seq
        self.ctag_n = 0

    def kill(self):
        self.alive = False
        try:
            self.s.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.s.close()
        except OSError:
            pass

    def _recv(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.s.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("eof")
            buf += chunk
        return buf

    def send_frame(self, ftype, channel, payload):
        data = struct.pack(">BHI", ftype, channel, len(payload)) + payload + FRAME_END
        with self.wlock:
            try:
                self.s.sendall(data)
            except OSError:
                self.alive = False

    def method(self, channel, cls, mid, args=b""):
        self.send_frame(1, channel, struct.pack(">HH", cls, mid) + args)

    def deliver(self, channel, ctag, dtag, exchange, rk, body):
        args = shortstr(ctag) + struct.pack(">QB", dtag, 0) + shortstr(exchange) + shortstr(rk)
        self.method(channel, 60, 60, args)
        self.send_frame(2, channel, struct.pack(">HHQH", 60, 0, len(body), 0))
        step = max(1, self.frame_max - 8)
        for i in range(0, len(body), step):
            self.send_frame(3, channel, body[i:i + step])
        if not body:
            pass

    def run(self):
        try:
            hdr = self._recv(8)
            if not hdr.startswith(b"AMQP"):
                self.kill()
                return
            caps = {
                "publisher_confirms": True, "exchange_exchange_bindings": True,
                "basic.nack": True, "consumer_cancel_notify": True,
                "connection.blocked": True, "consumer_priorities": True,
                "authentication_failure_close": True, "per_consumer_qos": True,
                "direct_reply_to": True,
            }
            props = {"product": "FakeAMQP", "version": "3.12.0", "platform": "python",
                     "capabilities": caps}
            self.method(0, 10, 10, struct.pack(">BB", 0, 9) + table(props)
                        + longstr("PLAIN AMQPLAIN") + longstr("en_US"))
            while self.alive:
                ftype, ch, size = struct.unpack(">BHI", self._recv(7))
                payload = self._recv(size)
                self._recv(1)
                with self.b.lock:
                    self.handle(ftype, ch, payload)
        except (OSError, ConnectionError, struct.error):
            pass
        finally:
            self.alive = False
            with self.b.lock:
                self.b.consumers = [c for c in self.b.consumers if c["conn"] is not self]
                if self in self.b.connections:
                    self.b.connections.remove(self)
            try:
                self.s.close()
            except OSError:
                pass

    def handle(self, ftype, ch, payload):
        if ftype == 8:
            return
        if ftype == 2:
            r = Reader(payload)
            r.short(); r.short()
            size = r.longlong()
            p = self.pending.get(ch)
            if p is not None:
                p[2] = size
                if size == 0:
                    self._finish_publish(ch)
            return
        if ftype == 3:
            p = self.pending.get(ch)
            if p is not None:
                p[3] += payload
                if p[2] is not None and len(p[3]) >= p[2]:
                    self._finish_publish(ch)
            return
        if ftype != 1:
            return
        r = Reader(payload)
        cls, mid = r.short(), r.short()
        key = (cls, mid)
        if key == (10, 11):      # start-ok
            self.method(0, 10, 30, struct.pack(">HIH", 2047, self.frame_max, 0))
        elif key == (10, 31):    # tune-ok
            r.short()
            fm = r.long()
            if fm:
                self.frame_max = min(self.frame_max, fm)
        elif key == (10, 40):    # open
            self.method(0, 10, 41, shortstr(""))
        elif key == (10, 50):    # close
            self.method(0, 10, 51)
            self.alive = False
        elif key == (10, 51):
            self.alive = False
        elif key == (20, 10):    # channel.open
            self.method(ch, 20, 11, longstr(""))
        elif key == (20, 40):    # channel.close
            self.b.consumers = [c for c in self.b.consumers
                                if not (c["conn"] is self and c["channel"] == ch)]
            self.method(ch, 20, 41)
        elif key == (20, 20):    # flow
            self.method(ch, 20, 21, struct.pack(">B", r.octet()))
        elif key == (40, 10):    # exchange.declare
            r.short()
            name = r.shortstr()
            etype = r.shortstr()
            bits = r.octet()
            self.b.exchanges.setdefault(name, etype or "direct")
            if not bits & 16:
                self.method(ch, 40, 11)
        elif key == (40, 20):    # exchange.delete
            r.short(); r.shortstr()
            bits = r.octet()
            if not bits & 2:
                self.method(ch, 40, 21)
        elif key == (50, 10):    # queue.declare
            r.short()
            name = r.shortstr()
            bits = r.octet()
            if name == "":
                name = "amq.gen-%d" % id(self)
            self.b.queues.setdefault(name, [])
            if not bits & 16:
                n = len(self.b.queues[name])
                cc = len(self.b.active_consumers(name))
                self.method(ch, 50, 11, shortstr(name) + struct.pack(">II", n, cc))
        elif key == (50, 20):    # queue.bind
            r.short()
            q = r.shortstr()
            e = r.shortstr()
            k = r.shortstr()
            bits = r.octet()
            if (q, e, k) not in self.b.bindings:
                self.b.bindings.append((q, e, k))
            if not bits & 1:
                self.method(ch, 50, 21)
        elif key == (50, 30):    # queue.purge
            r.short()
            q = r.shortstr()
            bits = r.octet()
            n = len(self.b.queues.get(q, []))
            self.b.queues[q] = []
            if not bits & 1:
                self.method(ch, 50, 31, struct.pack(">I", n))
        elif key == (60, 10):    # basic.qos
            self.method(ch, 60, 11)
        elif key == (60, 20):    # basic.consume
            r.short()
            q = r.shortstr()
            tag = r.shortstr()
            bits = r.octet()
            if tag == "":
                self.ctag_n += 1
                tag = "ctag-%d-%d" % (id(self), self.ctag_n)
            self.b.queues.setdefault(q, [])
            if not bits & 8:
                self.method(ch, 60, 21, shortstr(tag))
            self.b.consumers.append({"conn": self, "channel": ch, "tag": tag, "queue": q})
            self.b.consume_count[q] = self.b.consume_count.get(q, 0) + 1
            self.b._dispatch(q)
        elif key == (60, 30):    # basic.cancel
            tag = r.shortstr()
            bits = r.octet()
            self.b.consumers = [c for c in self.b.consumers
                                if not (c["conn"] is self and c["tag"] == tag)]
            if not bits & 1:
                self.method(ch, 60, 31, shortstr(tag))
        elif key == (60, 40):    # basic.publish
            r.short()
            e = r.shortstr()
            k = r.shortstr()
            self.pending[ch] = [e, k, None, bytearray()]
        elif key == (60, 70):    # basic.get -> empty
            self.method(ch, 60, 72, shortstr(""))
        elif key == (60, 110):   # recover
            self.method(ch, 60, 111)
        elif key == (85, 10):    # confirm.select
            bits = r.octet()
            self.confirm[ch] = 0
            if not bits & 1:
                self.method(ch, 85, 11)
        elif key in ((60, 80), (60, 90), (60, 120)):
            pass                 # ack / reject / nack from consumer
        elif key == (90, 10):    # tx.select
            self.method(ch, 90, 11)
        elif key == (90, 20):
            self.method(ch, 90, 21)
        elif key == (90, 30):
            self.method(ch, 90, 31)

    def _finish_publish(self, ch):
        e, k, _, body = self.pending.pop(ch)
        self.b._route(e, k, bytes(body))
        if ch in self.confirm:
            self.confirm[ch] += 1
            self.method(ch, 60, 80, struct.pack(">QB", self.confirm[ch], 0))
