"""Wire-level tests of the stdlib Kafka/AMQP clients against in-process fake brokers.

They use socket.socketpair(), so no TCP port needs to be bound.
"""
import socket
import struct
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import messaging as m  # noqa: E402


def _recv(sock, n):
    return m._recv_exact(sock, n)


# ---------------------------------------------------------------------------
# AMQP
# ---------------------------------------------------------------------------

def _aframe(ftype, ch, payload):
    return struct.pack(">BHI", ftype, ch, len(payload)) + payload + b"\xce"


def _amethod(ch, cls, meth, args=b""):
    return _aframe(1, ch, struct.pack(">HH", cls, meth) + args)


def _read_aframe(sock):
    ftype, ch, size = struct.unpack(">BHI", _recv(sock, 7))
    payload = _recv(sock, size)
    assert _recv(sock, 1) == b"\xce"
    return ftype, ch, payload


def fake_amqp_broker(sock, log):
    assert _recv(sock, 8) == b"AMQP\x00\x00\x09\x01"
    sock.sendall(_amethod(0, 10, 10, b"\x00\x09" + struct.pack(">I", 0) + m._longstr("PLAIN")
                          + m._longstr("en_US")))
    while True:
        try:
            ftype, ch, p = _read_aframe(sock)
        except ConnectionError:
            return
        if ftype != 1:
            log.append(("frame", ftype, p))
            continue
        cls, meth = struct.unpack(">HH", p[:4])
        log.append((cls, meth))
        if (cls, meth) == (10, 11):
            sock.sendall(_amethod(0, 10, 30, struct.pack(">HIH", 0, 4096, 0)))
        elif (cls, meth) == (10, 40):
            sock.sendall(_amethod(0, 10, 41, m._shortstr("")))
        elif (cls, meth) == (20, 10):
            sock.sendall(_amethod(ch, 20, 11, m._longstr("")))
        elif (cls, meth) == (50, 10):
            sock.sendall(_amethod(ch, 50, 11, m._shortstr("q") + struct.pack(">II", 0, 0)))
        elif (cls, meth) in ((40, 10), (50, 20)):
            sock.sendall(_amethod(ch, cls, meth + 1))
        elif (cls, meth) == (60, 20):
            r = m._AReader(p[4:])
            r.u16()
            r.shortstr()
            tag = r.shortstr()
            sock.sendall(_amethod(ch, 60, 21, m._shortstr(tag)))
            body = b"hello amqp"
            sock.sendall(_amethod(ch, 60, 60, m._shortstr(tag) + struct.pack(">QB", 1, 0)
                                  + m._shortstr("ex-in") + m._shortstr("rk-in")))
            sock.sendall(_aframe(2, ch, struct.pack(">HHQH", 60, 0, len(body), 0)))
            sock.sendall(_aframe(3, ch, body[:5]) + _aframe(3, ch, body[5:]))
        elif (cls, meth) == (10, 50):
            sock.sendall(_amethod(0, 10, 51))
            return


def test_amqp_handshake_setup_consume_and_publish(monkeypatch):
    client, server = socket.socketpair()
    monkeypatch.setattr(m, "_open_socket", lambda *a, **k: client)
    log = []
    threading.Thread(target=fake_amqp_broker, args=(server, log), daemon=True).start()
    got = []
    conn = m.AMQPConnection("amqp://guest:guest@broker:5672/",
                            on_deliver=lambda tag, ex, rk, body: got.append((tag, ex, rk, body)))
    consumer = m.AMQPConsumer("x", lambda: [("ex-in", "rk-in", "q-in")], None, None)
    tags = consumer._setup(conn, [("ex-in", "rk-in", "q-in")])
    assert tags == {"hmock-0": "q-in"}
    for _ in range(5):
        if got:
            break
        conn.poll(0.5)
    assert got == [("hmock-0", "ex-in", "rk-in", b"hello amqp")]
    conn.publish(1, "ex-out", "rk-out", b"x" * 5000)
    conn.close()
    assert (40, 10) in log and (50, 10) in log and (50, 20) in log and (60, 40) in log
    bodies = b"".join(p for kind, ftype, p in [e for e in log if e[0] == "frame"] if ftype == 3)
    assert bodies == b"x" * 5000


# ---------------------------------------------------------------------------
# Kafka
# ---------------------------------------------------------------------------

def fake_kafka_broker(sock, store):
    def respond(corr, body):
        msg = struct.pack(">i", corr) + body
        sock.sendall(struct.pack(">i", len(msg)) + msg)

    while True:
        try:
            size = struct.unpack(">i", _recv(sock, 4))[0]
        except ConnectionError:
            return
        r = m._Reader(_recv(sock, size))
        api, ver, corr = r.i16(), r.i16(), r.i32()
        r.string()
        if api == 3:
            topics = r.array(r.string)
            body = struct.pack(">i", 0) + m._karray([struct.pack(">i", 1) + m._kstr("localhost")
                                                     + struct.pack(">i", 9092) + m._kstr(None)])
            body += m._kstr("c") + struct.pack(">i", 1)
            body += m._karray([struct.pack(">h", 0) + m._kstr(t) + b"\x00" + m._karray(
                [struct.pack(">hii", 0, 0, 1) + m._karray([]) + m._karray([])]) for t in topics])
            respond(corr, body)
        elif api == 2:
            r.i32()
            r.i8()
            n = r.i32()
            items = []
            for _ in range(n):
                t = r.string()
                for _ in range(r.i32()):
                    p = r.i32()
                    r.i64()
                    items.append(m._kstr(t) + m._karray([struct.pack(">ihqq", p, 0, -1, len(store))]))
            respond(corr, struct.pack(">i", 0) + m._karray(items))
        elif api == 0:
            r.string()
            r.i16()
            r.i32()
            for _ in range(r.i32()):
                t = r.string()
                for _ in range(r.i32()):
                    p = r.i32()
                    for _, v in m.decode_records(r.bytes_()):
                        store.append((t, v))
            respond(corr, m._karray([m._kstr(t) + m._karray([struct.pack(">ihqq", 0, 0, 0, -1)])])
                    + struct.pack(">i", 0))
        elif api == 1:
            r.i32()
            r.i32()
            r.i32()
            r.i32()
            r.i8()
            out = []
            for _ in range(r.i32()):
                t = r.string()
                for _ in range(r.i32()):
                    p, off, _ = r.i32(), r.i64(), r.i32()
                    recs = b""
                    for i, (tt, v) in enumerate(store):
                        if i >= off and tt == t:
                            batch = bytearray(m.encode_record_batch(v))
                            batch[0:8] = struct.pack(">q", i)
                            recs += bytes(batch)
                    out.append(m._kstr(t) + m._karray([struct.pack(">ihqq", p, 0, len(store), len(store))
                                                       + struct.pack(">i", -1) + m._kbytes(recs)]))
            respond(corr, struct.pack(">i", 0) + m._karray(out))


def test_kafka_produce_and_consume_from_latest(monkeypatch):
    client, server = socket.socketpair()
    monkeypatch.setattr(m, "_open_socket", lambda *a, **k: client)
    store = [("orders-in", b"old")]
    threading.Thread(target=fake_kafka_broker, args=(server, store), daemon=True).start()
    kc = m.KafkaClient(["broker:9092"], "hmock")
    got = []
    consumer = m.KafkaConsumer(kc, lambda: {"orders-in"}, lambda t, v: got.append((t, v)), None)
    consumer._refresh({"orders-in"})
    assert consumer.offsets == {("orders-in", 0): 1}
    # The pool keyed the seed and node addresses separately; both map to the same socket.
    kc.conns[("localhost", 9092)] = kc.conns[("broker", 9092)]
    kc.produce("orders-in", b"new")
    assert store[-1] == ("orders-in", b"new")
    res = kc.fetch(1, consumer.offsets)
    err, recs = res[("orders-in", 0)]
    assert err == 0
    assert list(m.decode_records(recs)) == [(1, b"new")]
