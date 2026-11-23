"""QA round 3 for checkpoint 7: AMQP consume/publish end to end.

QA saw every AMQP scenario time out ("condition not met in time"). No real
broker is available to the harness, so these tests run a small in-process
AMQP 0-9-1 broker (frames are encoded/decoded with pika's own codec, pika
being a declared dependency of the program). It routes published messages
to queues by (exchange, exact routing key) bindings, delivers them to
consumers, and records what hmock publishes so the tests can assert on it.
"""
import socket
import threading
import time

import pytest
from pika import frame as pframe
from pika import spec

DEADLINE = 25.0


class _Conn:
    def __init__(self, broker, sock):
        self.broker = broker
        self.sock = sock
        self.wlock = threading.Lock()
        self.pending = {}  # channel -> [publish_method, header, body_bytes]
        self.alive = True

    def send(self, *frames):
        data = b"".join(f.marshal() for f in frames)
        with self.wlock:
            try:
                self.sock.sendall(data)
            except OSError:
                self.alive = False

    def method(self, ch, m):
        self.send(pframe.Method(ch, m))

    def run(self):
        buf = b""
        try:
            self.sock.settimeout(None)
            while len(buf) < 8:
                chunk = self.sock.recv(8 - len(buf))
                if not chunk:
                    return
                buf += chunk
            buf = b""
            self.method(0, spec.Connection.Start(
                server_properties={"product": "fake"}, mechanisms="PLAIN AMQPLAIN",
                locales="en_US"))
            while self.alive:
                chunk = self.sock.recv(65536)
                if not chunk:
                    break
                buf += chunk
                while True:
                    consumed, fr = pframe.decode_frame(buf)
                    if not consumed:
                        break
                    buf = buf[consumed:]
                    if fr is not None:
                        self.handle(fr)
        except OSError:
            pass
        finally:
            self.alive = False
            self.broker.forget(self)
            try:
                self.sock.close()
            except OSError:
                pass

    def handle(self, fr):
        ch = fr.channel_number
        if isinstance(fr, pframe.Method):
            m = fr.method
            nowait = getattr(m, "nowait", False)
            if isinstance(m, spec.Connection.StartOk):
                self.method(0, spec.Connection.Tune(channel_max=2047, frame_max=131072,
                                                    heartbeat=0))
            elif isinstance(m, spec.Connection.Open):
                self.method(0, spec.Connection.OpenOk())
            elif isinstance(m, spec.Connection.Close):
                self.method(0, spec.Connection.CloseOk())
                self.alive = False
            elif isinstance(m, spec.Channel.Open):
                self.method(ch, spec.Channel.OpenOk())
            elif isinstance(m, spec.Channel.Close):
                self.method(ch, spec.Channel.CloseOk())
            elif isinstance(m, spec.Exchange.Declare):
                self.broker.exchanges.add(m.exchange)
                if not nowait:
                    self.method(ch, spec.Exchange.DeclareOk())
            elif isinstance(m, spec.Queue.Declare):
                self.broker.declare_queue(m.queue)
                if not nowait:
                    self.method(ch, spec.Queue.DeclareOk(queue=m.queue, message_count=0,
                                                         consumer_count=0))
            elif isinstance(m, spec.Queue.Bind):
                self.broker.bind(m.exchange, m.routing_key, m.queue)
                if not nowait:
                    self.method(ch, spec.Queue.BindOk())
            elif isinstance(m, spec.Basic.Qos):
                self.method(ch, spec.Basic.QosOk())
            elif isinstance(m, spec.Confirm.Select):
                if not nowait:
                    self.method(ch, spec.Confirm.SelectOk())
            elif isinstance(m, spec.Basic.Consume):
                tag = m.consumer_tag or "ctag-%d" % id(m)
                if not nowait:
                    self.method(ch, spec.Basic.ConsumeOk(consumer_tag=tag))
                self.broker.add_consumer(self, ch, tag, m.queue)
            elif isinstance(m, spec.Basic.Cancel):
                self.broker.cancel(self, m.consumer_tag)
                if not nowait:
                    self.method(ch, spec.Basic.CancelOk(consumer_tag=m.consumer_tag))
            elif isinstance(m, spec.Basic.Publish):
                self.pending[ch] = [m, None, b""]
        elif isinstance(fr, pframe.Header):
            p = self.pending.get(ch)
            if p is not None:
                p[1] = fr.body_size
                if fr.body_size == 0:
                    self._complete(ch)
        elif isinstance(fr, pframe.Body):
            p = self.pending.get(ch)
            if p is not None:
                p[2] += fr.fragment
                if len(p[2]) >= (p[1] or 0):
                    self._complete(ch)

    def _complete(self, ch):
        m, _, body = self.pending.pop(ch)
        self.broker.route(m.exchange, m.routing_key, body, from_client=True)


class FakeBroker:
    def __init__(self):
        self.lock = threading.RLock()
        self.exchanges = set()
        self.queues = {}  # name -> list of pending bodies (exchange, rk, body)
        self.bindings = []  # (exchange, routing_key, queue)
        self.consumers = []  # (conn, channel, tag, queue)
        self.conns = []
        self.published = []  # (exchange, routing_key, body str) from clients
        self.consume_count = 0
        self.tag = 0
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(16)
        self.port = self.srv.getsockname()[1]
        self.stopped = False
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self):
        while not self.stopped:
            try:
                s, _ = self.srv.accept()
            except OSError:
                return
            c = _Conn(self, s)
            with self.lock:
                self.conns.append(c)
            threading.Thread(target=c.run, daemon=True).start()

    def forget(self, conn):
        with self.lock:
            if conn in self.conns:
                self.conns.remove(conn)
            self.consumers = [c for c in self.consumers if c[0] is not conn]

    def declare_queue(self, q):
        with self.lock:
            self.queues.setdefault(q, [])

    def bind(self, ex, rk, q):
        with self.lock:
            self.declare_queue(q)
            if (ex, rk, q) not in self.bindings:
                self.bindings.append((ex, rk, q))

    def add_consumer(self, conn, ch, tag, q):
        with self.lock:
            self.declare_queue(q)
            self.consumers.append((conn, ch, tag, q))
            self.consume_count += 1
            backlog, self.queues[q] = self.queues[q], []
        for ex, rk, body in backlog:
            self._deliver(q, ex, rk, body)

    def cancel(self, conn, tag):
        with self.lock:
            self.consumers = [c for c in self.consumers
                              if not (c[0] is conn and c[2] == tag)]

    def consumer_queues(self):
        with self.lock:
            return [c[3] for c in self.consumers if c[0].alive]

    def route(self, ex, rk, body, from_client=False):
        if from_client:
            with self.lock:
                self.published.append((ex, rk, body.decode("utf-8", "replace")))
        with self.lock:
            if ex == "":
                targets = [rk] if rk in self.queues else []
            else:
                targets = [q for (e, k, q) in self.bindings if e == ex and k == rk]
        for q in dict.fromkeys(targets):
            self._deliver(q, ex, rk, body)

    def _deliver(self, q, ex, rk, body):
        with self.lock:
            cons = [c for c in self.consumers if c[3] == q and c[0].alive]
            if not cons:
                self.queues.setdefault(q, []).append((ex, rk, body))
                return
            conn, ch, tag, _ = cons[0]
            self.tag += 1
            dtag = self.tag
        conn.send(pframe.Method(ch, spec.Basic.Deliver(
                      consumer_tag=tag, delivery_tag=dtag, redelivered=False,
                      exchange=ex, routing_key=rk)),
                  pframe.Header(ch, len(body), spec.BasicProperties()),
                  pframe.Body(ch, body))

    def drop_all(self):
        with self.lock:
            conns = list(self.conns)
        for c in conns:
            c.alive = False
            try:
                c.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                c.sock.close()
            except OSError:
                pass

    def outputs(self, exchange):
        with self.lock:
            return [b for (e, _, b) in self.published if e == exchange]

    def close(self):
        self.stopped = True
        self.drop_all()
        try:
            self.srv.close()
        except OSError:
            pass


def _wait(pred, timeout=DEADLINE):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        v = pred()
        if v:
            return v
        time.sleep(0.1)
    return pred()


@pytest.fixture
def broker():
    b = FakeBroker()
    yield b
    b.close()


def _start(start_server, broker, files):
    env = {"HM_REDIS_TYPE": "memory", "HM_KAFKA_ENABLED": "false",
           "HM_AMQP_ENABLED": "true",
           "HM_AMQP_URL": "amqp://guest:guest@127.0.0.1:%d/%%2F" % broker.port}
    return start_server(files, env=env)


def _ready(srv, broker, queues):
    ok = _wait(lambda: all(q in broker.consumer_queues() for q in queues))
    assert ok, (broker.consumer_queues(), broker.bindings, srv.log_text())


def _expect_outputs(srv, broker, exchange, expected):
    got = _wait(lambda: len(broker.outputs(exchange)) >= len(expected))
    assert broker.outputs(exchange)[:len(expected)] == expected, srv.log_text()


ECHO = """
- key: amqp-echo
  expect:
    amqp:
      exchange: in-ex
      routing_key: in.key
      queue: in-queue
  actions:
    - publish_amqp:
        exchange: out-ex
        routing_key: out.key
        payload: '{{ .AMQPExchange }}|{{ .AMQPRoutingKey }}|{{ .AMQPQueue }}|{{ .AMQPPayload }}'
"""


def test_amqp_publish_on_message(start_server, broker):
    srv = _start(start_server, broker, {"m.yaml": ECHO})
    _ready(srv, broker, ["in-queue"])
    assert ("in-ex", "in.key", "in-queue") in broker.bindings
    broker.route("in-ex", "in.key", b"hello")
    _expect_outputs(srv, broker, "out-ex", ["in-ex|in.key|in-queue|hello"])


def test_amqp_default_queue_is_routing_key(start_server, broker):
    yaml = """
- key: dq
  expect:
    amqp:
      exchange: in-ex
      routing_key: orders.created
  actions:
    - publish_amqp:
        exchange: out-ex
        routing_key: out
        payload: 'q={{ .AMQPQueue }} p={{ .AMQPPayload }}'
"""
    srv = _start(start_server, broker, {"m.yaml": yaml})
    _ready(srv, broker, ["orders.created"])
    assert ("in-ex", "orders.created", "orders.created") in broker.bindings
    broker.route("in-ex", "orders.created", b"o1")
    _expect_outputs(srv, broker, "out-ex", ["q=orders.created p=o1"])


def test_amqp_condition_filter(start_server, broker):
    yaml = """
- key: cond
  expect:
    condition: '{{ contains "yes" .AMQPPayload }}'
    amqp:
      exchange: in-ex
      routing_key: c.key
      queue: c-queue
  actions:
    - publish_amqp:
        exchange: out-ex
        routing_key: out
        payload: 'matched {{ .AMQPPayload }}'
"""
    srv = _start(start_server, broker, {"m.yaml": yaml})
    _ready(srv, broker, ["c-queue"])
    broker.route("in-ex", "c.key", b"no-1")
    broker.route("in-ex", "c.key", b"yes-2")
    _expect_outputs(srv, broker, "out-ex", ["matched yes-2"])
    assert broker.outputs("out-ex") == ["matched yes-2"]


def test_amqp_multi_behavior_order(start_server, broker):
    yaml = """
- key: first
  expect:
    amqp:
      exchange: in-ex
      routing_key: m.key
      queue: m-queue
  actions:
    - publish_amqp:
        exchange: out-ex
        routing_key: out
        payload: 'first {{ .AMQPPayload }}'
- key: second
  expect:
    amqp:
      exchange: in-ex
      routing_key: m.key
      queue: m-queue
  actions:
    - publish_amqp:
        exchange: out-ex
        routing_key: out
        payload: 'second {{ .AMQPPayload }}'
"""
    srv = _start(start_server, broker, {"m.yaml": yaml})
    _ready(srv, broker, ["m-queue"])
    broker.route("in-ex", "m.key", b"x")
    _expect_outputs(srv, broker, "out-ex", ["first x", "second x"])


def test_amqp_payload_from_file_and_default_queue_condition(start_server, broker):
    yaml = """
- key: pf
  expect:
    condition: '{{ ne .AMQPPayload "skip" }}'
    amqp:
      exchange: in-ex
      routing_key: f.key
  actions:
    - publish_amqp:
        exchange: out-ex
        routing_key: out
        payload_from_file: payloads/out.tmpl
"""
    tmpl = '{{ dict "queue" .AMQPQueue "payload" .AMQPPayload | toJson }}'
    srv = _start(start_server, broker, {"m.yaml": yaml, "payloads/out.tmpl": tmpl})
    _ready(srv, broker, ["f.key"])
    broker.route("in-ex", "f.key", b"skip")
    broker.route("in-ex", "f.key", b'{"id":"9"}')
    _expect_outputs(srv, broker, "out-ex",
                    ['{"payload":"{\\"id\\":\\"9\\"}","queue":"f.key"}'])
    assert len(broker.outputs("out-ex")) == 1


def test_amqp_reconnect_after_drop(start_server, broker):
    srv = _start(start_server, broker, {"m.yaml": ECHO})
    _ready(srv, broker, ["in-queue"])
    broker.route("in-ex", "in.key", b"one")
    _expect_outputs(srv, broker, "out-ex", ["in-ex|in.key|in-queue|one"])
    before = broker.consume_count
    broker.drop_all()
    assert _wait(lambda: broker.consume_count > before
                 and "in-queue" in broker.consumer_queues()), srv.log_text()
    broker.route("in-ex", "in.key", b"two")
    _expect_outputs(srv, broker, "out-ex",
                    ["in-ex|in.key|in-queue|one", "in-ex|in.key|in-queue|two"])
