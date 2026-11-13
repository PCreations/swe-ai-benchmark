"""Unit tests for the pure-Python protobuf/HPACK helpers (no sockets needed)."""
import os
import socket
import sys
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests", "acceptance"))

import grpc_wire as gw  # noqa: E402
import h2server  # noqa: E402
import protodesc  # noqa: E402
import pytest  # noqa: E402


def _pool():
    p = protodesc.DescriptorPool()
    p.add_set(gw.demo_descriptor_set())
    p.link()
    return p


def test_huffman_rfc_example():
    assert h2server.huffman_decode(bytes.fromhex("f1e3c2e5f23a6ba0ab90f4ff")) == b"www.example.com"


def test_json_binary_roundtrip():
    md = _pool().method("demo.v1.Greeter", "SayHello")
    b = protodesc.json_to_binary(md.output, '{"message": "hi", "total": 3, "tags": ["a", "b"]}')
    assert gw.decode_hello_reply(b) == {"message": "hi", "total": 3, "tags": ["a", "b"]}
    assert protodesc.binary_to_json(md.input, gw.encode_hello_request("bob", 2)) == '{"name":"bob","count":2}'


def test_invalid_descriptor_rejected():
    with pytest.raises(protodesc.ProtoError):
        protodesc.DescriptorPool().add_set(b"\xff\xff\xff\xff not a descriptor set")


def test_unary_call_over_socketpair():
    def handler(headers, body):
        assert dict(headers)[":path"] == "/demo.v1.Greeter/SayHello"
        return ([(":status", "200"), ("content-type", "application/grpc")], body,
                [("grpc-status", "0"), ("grpc-message", "OK")])

    a, b = socket.socketpair()
    conn = h2server._Connection(b, handler, None)
    threading.Thread(target=conn.run, daemon=True).start()
    orig = gw.socket.create_connection
    gw.socket.create_connection = lambda *args, **kw: a
    try:
        res = gw.grpc_call(1, "/demo.v1.Greeter/SayHello", b"\x0a\x01x")
    finally:
        gw.socket.create_connection = orig
    assert res.get("grpc-status") == "0"
    assert res.messages() == [b"\x0a\x01x"]
