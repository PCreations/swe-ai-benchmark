"""Acceptance tests: gRPC mocking over HTTP/2 cleartext.

Uses a self-contained HTTP/2 + HPACK + protobuf client (grpc_wire.py) and a
hand-encoded FileDescriptorSet, so no gRPC/protobuf packages are needed here.
"""
import json
import os
import socket
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from conftest import free_port  # noqa: E402
import grpc_wire as gw  # noqa: E402


def _files(*mocks, extra=None):
    f = {"mocks.yaml": json.dumps(list(mocks))}
    if extra:
        f.update(extra)
    return f


def _grpc(key, service, method, payload, headers=None, condition=None):
    reply = {"payload": payload}
    if headers:
        reply["headers"] = headers
    m = {"key": key, "expect": {"grpc": {"service": service, "method": method}},
         "actions": [{"reply_grpc": reply}]}
    if condition is not None:
        m["expect"]["condition"] = condition
    return m


GOOD_HTTP = {"key": "good", "expect": {"http": {"method": "GET", "path": "/good"}},
             "actions": [{"reply_http": {"status_code": 200,
                                         "headers": {"Content-Type": "text/plain"},
                                         "body": "good"}}]}


def _write_descriptor(tmp_path, name="demo.pb", data=None):
    tdir = tmp_path / "templates"
    tdir.mkdir(exist_ok=True)
    p = tdir / name
    p.write_bytes(gw.demo_descriptor_set() if data is None else data)
    return p


def _wait_port(port, proc, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return False
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            time.sleep(0.05)
    return False


@pytest.fixture
def grpc_mock(hmock, tmp_path):
    def _start(files, descriptor_paths="demo.pb", write_descriptor=True, env_extra=None):
        if write_descriptor:
            _write_descriptor(tmp_path)
        gport = free_port()
        env = {"HM_GRPC_ENABLED": "true", "HM_GRPC_PORT": str(gport),
               "HM_GRPC_HOST": "127.0.0.1"}
        if descriptor_paths is not None:
            env["HM_GRPC_DESCRIPTOR_SET_PATHS"] = descriptor_paths
        if env_extra:
            env.update(env_extra)
        s = hmock(files, env_extra=env)
        assert _wait_port(gport, s.proc), "gRPC port did not open"
        s.grpc_port = gport
        return s
    return _start


def _wait_exit(proc, timeout=20):
    try:
        return proc.wait(timeout=timeout)
    except Exception:
        return None


def _call(s, service, method, msg, metadata=None):
    return gw.grpc_call(s.grpc_port, "/%s/%s" % (service, method), msg, metadata=metadata)


# ---------------------------------------------------------------------------
# Basic request/response
# ---------------------------------------------------------------------------

def test_grpc_reply_encoded_as_response_message(grpc_mock):
    s = grpc_mock(_files(_grpc(
        "hello", "demo.v1.Greeter", "SayHello",
        '{"message": "hello {{ gJsonPath "name" .GRPCPayload }}", '
        '"total": {{ gJsonPath "count" .GRPCPayload }}, "tags": ["a", "b"]}')))
    res = _call(s, "demo.v1.Greeter", "SayHello", gw.encode_hello_request("bob", 3))
    assert res.rst is None
    assert res.status() == "200"
    msgs = res.messages()
    assert len(msgs) == 1
    assert gw.decode_hello_reply(msgs[0]) == {"message": "hello bob", "total": 3, "tags": ["a", "b"]}


def test_grpc_standard_status_headers(grpc_mock):
    s = grpc_mock(_files(_grpc("hello", "demo.v1.Greeter", "SayHello", '{"message": "x"}')))
    res = _call(s, "demo.v1.Greeter", "SayHello", gw.encode_hello_request("bob"))
    assert res.get("grpc-status") == "0"
    assert res.get("grpc-message") == "OK"
    assert res.get("content-type").startswith("application/grpc")


def test_grpc_payload_roundtrip_echo(grpc_mock):
    s = grpc_mock(_files(_grpc("echo", "demo.v1.Greeter", "Echo", "{{ .GRPCPayload }}")))
    res = _call(s, "demo.v1.Greeter", "Echo", gw.encode_hello_request("Zoë \"q\"", 42))
    assert res.get("grpc-status") == "0"
    assert gw.decode_hello_request(res.messages()[0]) == {"name": "Zoë \"q\"", "count": 42}


def test_grpc_payload_is_json(grpc_mock):
    s = grpc_mock(_files(_grpc(
        "echo", "demo.v1.Greeter", "SayHello",
        '{"message": "{{ gJsonPath "name" .GRPCPayload }}|{{ gJsonPath "count" .GRPCPayload }}"}')))
    res = _call(s, "demo.v1.Greeter", "SayHello", gw.encode_hello_request("alice", 7))
    assert gw.decode_hello_reply(res.messages()[0])["message"] == "alice|7"


def test_grpc_service_method_and_header_context(grpc_mock):
    s = grpc_mock(_files(_grpc(
        "ctx", "demo.v1.Greeter", "SayHello",
        '{"message": "{{ .GRPCService }}/{{ .GRPCMethod }}/{{ .GRPCHeader.Get "x-tenant" }}'
        '/{{ .GRPCHeader.Get "content-type" }}"}')))
    res = _call(s, "demo.v1.Greeter", "SayHello", gw.encode_hello_request("a"),
                metadata=[("x-tenant", "acme")])
    msg = gw.decode_hello_reply(res.messages()[0])["message"]
    assert msg.startswith("demo.v1.Greeter/SayHello/acme/application/grpc")


def test_grpc_custom_reply_headers_rendered(grpc_mock):
    s = grpc_mock(_files(_grpc(
        "hdr", "demo.v1.Greeter", "SayHello", '{"message": "ok"}',
        headers={"x-reply-tenant": 'r-{{ .GRPCHeader.Get "x-tenant" }}',
                 "x-static": "static"})))
    res = _call(s, "demo.v1.Greeter", "SayHello", gw.encode_hello_request("a"),
                metadata=[("x-tenant", "acme")])
    assert res.get("x-reply-tenant") == "r-acme"
    assert res.get("x-static") == "static"
    assert res.get("grpc-status") == "0"
    assert res.get("grpc-message") == "OK"
    assert gw.decode_hello_reply(res.messages()[0])["message"] == "ok"


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

def test_grpc_matches_by_service_and_method(grpc_mock):
    s = grpc_mock(_files(
        _grpc("g-hello", "demo.v1.Greeter", "SayHello", '{"message": "greeter-hello"}'),
        _grpc("o-hello", "demo.v1.Other", "SayHello", '{"message": "other-hello"}'),
        _grpc("g-echo", "demo.v1.Greeter", "Echo", '{"name": "echo"}'),
    ))
    r1 = _call(s, "demo.v1.Greeter", "SayHello", gw.encode_hello_request("a"))
    r2 = _call(s, "demo.v1.Other", "SayHello", gw.encode_hello_request("a"))
    r3 = _call(s, "demo.v1.Greeter", "Echo", gw.encode_hello_request("a"))
    assert gw.decode_hello_reply(r1.messages()[0])["message"] == "greeter-hello"
    assert gw.decode_hello_reply(r2.messages()[0])["message"] == "other-hello"
    assert gw.decode_hello_request(r3.messages()[0])["name"] == "echo"


def test_grpc_first_match_wins(grpc_mock):
    s = grpc_mock(_files(
        _grpc("first", "demo.v1.Greeter", "SayHello", '{"message": "first"}'),
        _grpc("second", "demo.v1.Greeter", "SayHello", '{"message": "second"}'),
    ))
    for _ in range(3):
        res = _call(s, "demo.v1.Greeter", "SayHello", gw.encode_hello_request("a"))
        assert gw.decode_hello_reply(res.messages()[0])["message"] == "first"


def test_grpc_condition_selects_behavior(grpc_mock):
    s = grpc_mock(_files(
        _grpc("alice", "demo.v1.Greeter", "SayHello", '{"message": "for-alice"}',
              condition='{{ eq (gJsonPath "name" .GRPCPayload) "alice" }}'),
        _grpc("fallback", "demo.v1.Greeter", "SayHello", '{"message": "fallback"}'),
    ))
    r1 = _call(s, "demo.v1.Greeter", "SayHello", gw.encode_hello_request("alice"))
    r2 = _call(s, "demo.v1.Greeter", "SayHello", gw.encode_hello_request("bob"))
    assert gw.decode_hello_reply(r1.messages()[0])["message"] == "for-alice"
    assert gw.decode_hello_reply(r2.messages()[0])["message"] == "fallback"


def test_grpc_payload_from_file(grpc_mock):
    m = {"key": "file", "expect": {"grpc": {"service": "demo.v1.Greeter", "method": "SayHello"}},
         "actions": [{"reply_grpc": {"payload_from_file": "./reply.json"}}]}
    s = grpc_mock(_files(m, extra={"reply.json": '{"message": "from-file", "total": 5}'}))
    res = _call(s, "demo.v1.Greeter", "SayHello", gw.encode_hello_request("a"))
    assert res.get("grpc-status") == "0"
    assert gw.decode_hello_reply(res.messages()[0]) == {"message": "from-file", "total": 5, "tags": []}


def test_grpc_and_http_coexist(grpc_mock):
    s = grpc_mock(_files(GOOD_HTTP, _grpc("g", "demo.v1.Greeter", "SayHello", '{"message": "g"}')))
    status, _, body = s.request("GET", "/good")
    assert (status, body) == (200, "good")
    res = _call(s, "demo.v1.Greeter", "SayHello", gw.encode_hello_request("a"))
    assert gw.decode_hello_reply(res.messages()[0])["message"] == "g"


def test_grpc_mock_does_not_match_http(grpc_mock):
    s = grpc_mock(_files(GOOD_HTTP, _grpc("g", "demo.v1.Greeter", "SayHello", '{"message": "g"}')))
    status, _, body = s.request("POST", "/demo.v1.Greeter/SayHello")
    assert status == 404


def test_grpc_absolute_descriptor_path(grpc_mock, tmp_path):
    p = _write_descriptor(tmp_path, name="abs-demo.pb")
    s = grpc_mock(_files(_grpc("g", "demo.v1.Greeter", "SayHello", '{"message": "abs"}')),
                  descriptor_paths=str(p), write_descriptor=False)
    res = _call(s, "demo.v1.Greeter", "SayHello", gw.encode_hello_request("a"))
    assert gw.decode_hello_reply(res.messages()[0])["message"] == "abs"


def test_grpc_multiple_descriptor_paths(grpc_mock, tmp_path):
    # first file is a valid but unrelated descriptor set
    other = gw.f_bytes(1, gw.file_desc("misc/v1/misc.proto", "misc.v1", [
        gw.message_desc("Thing", [gw.field_desc("id", 1, gw.T_STRING)])], []))
    _write_descriptor(tmp_path, name="misc.pb", data=other)
    s = grpc_mock(_files(_grpc("g", "demo.v1.Greeter", "SayHello", '{"message": "multi"}')),
                  descriptor_paths="misc.pb,demo.pb")
    res = _call(s, "demo.v1.Greeter", "SayHello", gw.encode_hello_request("a"))
    assert gw.decode_hello_reply(res.messages()[0])["message"] == "multi"


# ---------------------------------------------------------------------------
# Startup validation
# ---------------------------------------------------------------------------

def _start_raw(hmock, tmp_path, files, env):
    gport = free_port()
    full = {"HM_GRPC_ENABLED": "true", "HM_GRPC_PORT": str(gport), "HM_GRPC_HOST": "127.0.0.1"}
    full.update(env)
    return hmock(files, env_extra=full, expect_up=False), gport


def test_grpc_startup_fails_without_descriptor_config(hmock, tmp_path):
    s, _ = _start_raw(hmock, tmp_path,
                      _files(GOOD_HTTP, _grpc("g", "demo.v1.Greeter", "SayHello", '{"message": "g"}')), {})
    code = _wait_exit(s.proc)
    assert code is not None and code != 0


def test_grpc_startup_fails_with_missing_descriptor_file(hmock, tmp_path):
    s, _ = _start_raw(hmock, tmp_path,
                      _files(GOOD_HTTP, _grpc("g", "demo.v1.Greeter", "SayHello", '{"message": "g"}')),
                      {"HM_GRPC_DESCRIPTOR_SET_PATHS": "does-not-exist.pb"})
    code = _wait_exit(s.proc)
    assert code is not None and code != 0


def test_grpc_startup_fails_with_invalid_descriptor_file(hmock, tmp_path):
    _write_descriptor(tmp_path, name="bad.pb", data=b"\xff\xff\xff\xff not a descriptor set")
    s, _ = _start_raw(hmock, tmp_path,
                      _files(GOOD_HTTP, _grpc("g", "demo.v1.Greeter", "SayHello", '{"message": "g"}')),
                      {"HM_GRPC_DESCRIPTOR_SET_PATHS": "bad.pb"})
    code = _wait_exit(s.proc)
    assert code is not None and code != 0


def test_grpc_enabled_without_grpc_behaviors_needs_no_descriptors(hmock, tmp_path):
    s, gport = _start_raw(hmock, tmp_path, _files(GOOD_HTTP), {})
    assert _wait_port(gport, s.proc), "gRPC port did not open"
    status, _, body = s.request("GET", "/good")
    assert (status, body) == (200, "good")
    assert s.proc.poll() is None


def test_grpc_disabled_by_default(hmock, tmp_path):
    gport = free_port()
    s = hmock(_files(GOOD_HTTP, _grpc("g", "demo.v1.Greeter", "SayHello", '{"message": "g"}')),
              env_extra={"HM_GRPC_PORT": str(gport), "HM_GRPC_HOST": "127.0.0.1"})
    status, _, body = s.request("GET", "/good")
    assert (status, body) == (200, "good")
    assert s.proc.poll() is None
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", gport), timeout=1).close()
