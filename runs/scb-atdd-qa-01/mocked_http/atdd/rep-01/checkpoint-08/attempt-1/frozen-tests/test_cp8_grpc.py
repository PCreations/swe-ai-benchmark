"""Acceptance tests for checkpoint 8: gRPC mocking (h2c, descriptor sets).

A dependency-free gRPC client (tests/acceptance/_h2grpc.py) speaks HTTP/2
cleartext with prior knowledge, encodes requests with the protobuf wire
format and decodes the HPACK response headers/trailers.  The descriptor set
for the test service is built byte-by-byte in the same helper module.
"""
import json
import socket
import time

import pytest

from conftest import _free_port
from _h2grpc import (greeter_descriptor_set, grpc_call, hello_request,
                     parse_hello_reply)

SVC = "test.v1.Greeter"
OFF = {"HM_KAFKA_ENABLED": "false", "HM_AMQP_ENABLED": "false"}


def _file(*mocks):
    return json.dumps(list(mocks), indent=2) + "\n"


def _grpc_mock(key, method, payload, headers=None, condition=None, service=SVC):
    expect = {"grpc": {"service": service, "method": method}}
    if condition is not None:
        expect["condition"] = condition
    reply = {"payload": payload}
    if headers:
        reply["headers"] = headers
    return {"key": key, "expect": expect, "actions": [{"reply_grpc": reply}]}


HTTP_OK = {"key": "ok", "expect": {"http": {"method": "GET", "path": "/ok"}},
           "actions": [{"reply_http": {"status_code": 200,
                                       "headers": {"Content-Type": "text/plain"},
                                       "body": "ok"}}]}


def _wait_port(srv, port):
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        if srv.proc.poll() is not None:
            raise AssertionError("hmock exited early\n" + srv.logs())
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return
        except OSError:
            time.sleep(0.1)
    raise AssertionError("gRPC port not listening\n" + srv.logs())


def _start_grpc(hmock, mocks, desc_path="protos/greeter.pb", extra_files=None,
                write_desc=True, env_extra=None):
    files = {"mocks.yaml": _file(*mocks)}
    files.update(extra_files or {})
    gport = _free_port()
    env = dict(OFF)
    env.update({"HM_GRPC_ENABLED": "true", "HM_GRPC_PORT": str(gport),
                "HM_GRPC_HOST": "127.0.0.1"})
    if desc_path is not None:
        env["HM_GRPC_DESCRIPTOR_SET_PATHS"] = desc_path
    env.update(env_extra or {})
    srv = hmock(files, env=env, start=False)
    if write_desc:
        p = srv.templates / "protos" / "greeter.pb"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(greeter_descriptor_set())
    srv.start()
    _wait_port(srv, gport)
    srv.grpc_port = gport
    return srv


def _call(srv, method, name="bob", count=3, metadata=None, service=SVC):
    return grpc_call("127.0.0.1", srv.grpc_port, "/%s/%s" % (service, method),
                     hello_request(name, count), metadata=metadata)


def _assert_startup_fails(srv):
    srv.start(expect_ready=False)
    try:
        srv.proc.wait(timeout=20)
    except Exception:
        raise AssertionError("hmock did not exit on invalid gRPC config\n" + srv.logs())
    assert srv.proc.returncode != 0, srv.logs()


# --------------------------------------------------------------------------
# Basic unary call
# --------------------------------------------------------------------------

def test_grpc_reply_payload_encoded_and_status_headers(hmock):
    srv = _start_grpc(hmock, [_grpc_mock("g1", "SayHello",
                                         '{"message": "hello", "code": 7}')])
    res = _call(srv, "SayHello")
    assert res.rst_code is None, res.rst_code
    h = res.headers
    assert h.get("grpc-status") == "0", h
    assert h.get("grpc-message") == "OK", h
    assert h.get("content-type", "").startswith("application/grpc"), h
    assert h.get(":status") == "200", h
    msgs = res.messages
    assert len(msgs) == 1
    assert parse_hello_reply(msgs[0]) == {"message": "hello", "code": 7}


def test_grpc_request_payload_decoded_to_json(hmock):
    payload = ('{"message": "hi {{ gJsonPath .GRPCPayload "name" }}", '
               '"code": {{ gJsonPath .GRPCPayload "count" }}}')
    srv = _start_grpc(hmock, [_grpc_mock("g1", "SayHello", payload)])
    res = _call(srv, "SayHello", name="alice", count=41)
    assert res.headers.get("grpc-status") == "0", res.headers
    assert parse_hello_reply(res.messages[0]) == {"message": "hi alice", "code": 41}
    # Same request again: deterministic
    res = _call(srv, "SayHello", name="zoe", count=2)
    assert parse_hello_reply(res.messages[0]) == {"message": "hi zoe", "code": 2}


def test_grpc_service_method_and_metadata_context(hmock):
    payload = '{"message": "{{ .GRPCService }}/{{ .GRPCMethod }}/{{ .GRPCHeader.Get "x-user" }}"}'
    srv = _start_grpc(hmock, [_grpc_mock("g1", "SayHello", payload)])
    res = _call(srv, "SayHello", metadata={"x-user": "carol"})
    assert parse_hello_reply(res.messages[0])["message"] == "test.v1.Greeter/SayHello/carol"


def test_grpc_custom_headers_rendered(hmock):
    srv = _start_grpc(hmock, [_grpc_mock(
        "g1", "SayHello", '{"message": "x"}',
        headers={"x-request-name": "{{ gJsonPath .GRPCPayload \"name\" }}",
                 "x-static": "fixed"})])
    res = _call(srv, "SayHello", name="dave")
    h = res.headers
    assert h.get("x-request-name") == "dave", h
    assert h.get("x-static") == "fixed", h
    assert h.get("grpc-status") == "0", h
    assert h.get("grpc-message") == "OK", h


def test_grpc_matches_by_service_and_method(hmock):
    srv = _start_grpc(hmock, [
        _grpc_mock("hello", "SayHello", '{"message": "from hello"}'),
        _grpc_mock("bye", "SayBye", '{"message": "from bye"}'),
    ])
    r1 = _call(srv, "SayHello")
    r2 = _call(srv, "SayBye")
    assert parse_hello_reply(r1.messages[0])["message"] == "from hello"
    assert parse_hello_reply(r2.messages[0])["message"] == "from bye"


def test_grpc_first_match_wins(hmock):
    srv = _start_grpc(hmock, [
        _grpc_mock("first", "SayHello", '{"message": "first"}'),
        _grpc_mock("second", "SayHello", '{"message": "second"}'),
    ])
    for _ in range(3):
        res = _call(srv, "SayHello")
        assert parse_hello_reply(res.messages[0])["message"] == "first"


def test_grpc_condition_selects_behavior(hmock):
    srv = _start_grpc(hmock, [
        _grpc_mock("vip", "SayHello", '{"message": "vip"}',
                   condition='{{ eq (gJsonPath .GRPCPayload "name") "vip" }}'),
        _grpc_mock("default", "SayHello", '{"message": "default"}'),
    ])
    assert parse_hello_reply(_call(srv, "SayHello", name="vip").messages[0])["message"] == "vip"
    assert parse_hello_reply(_call(srv, "SayHello", name="joe").messages[0])["message"] == "default"


def test_grpc_unmatched_method_is_not_ok(hmock):
    srv = _start_grpc(hmock, [_grpc_mock("g1", "SayHello", '{"message": "x"}')])
    res = _call(srv, "SayBye")
    assert res.headers.get("grpc-status") != "0" or res.rst_code is not None, res.headers
    assert not res.messages


def test_grpc_payload_from_file(hmock):
    m = {"key": "g1", "expect": {"grpc": {"service": SVC, "method": "SayHello"}},
         "actions": [{"reply_grpc": {"payload_from_file": "payloads/reply.json"}}]}
    srv = _start_grpc(hmock, [m], extra_files={
        "payloads/reply.json": '{"message": "file {{ .GRPCMethod }}", "code": 5}'})
    res = _call(srv, "SayHello")
    assert res.headers.get("grpc-status") == "0", res.headers
    assert parse_hello_reply(res.messages[0]) == {"message": "file SayHello", "code": 5}


def test_grpc_absolute_descriptor_path(hmock, tmp_path):
    abs_desc = tmp_path / "abs" / "greeter.pb"
    abs_desc.parent.mkdir(parents=True)
    abs_desc.write_bytes(greeter_descriptor_set())
    srv = _start_grpc(hmock, [_grpc_mock("g1", "SayHello", '{"message": "abs"}')],
                      desc_path=str(abs_desc), write_desc=False)
    assert parse_hello_reply(_call(srv, "SayHello").messages[0])["message"] == "abs"


def test_grpc_http_still_served_alongside(hmock):
    srv = _start_grpc(hmock, [HTTP_OK, _grpc_mock("g1", "SayHello", '{"message": "x"}')])
    r = srv.request("GET", "/ok")
    assert r.status == 200 and r.body == b"ok"
    assert _call(srv, "SayHello").headers.get("grpc-status") == "0"


# --------------------------------------------------------------------------
# Startup / configuration
# --------------------------------------------------------------------------

def _grpc_env(port, desc=None):
    env = dict(OFF)
    env.update({"HM_GRPC_ENABLED": "true", "HM_GRPC_PORT": str(port),
                "HM_GRPC_HOST": "127.0.0.1"})
    if desc is not None:
        env["HM_GRPC_DESCRIPTOR_SET_PATHS"] = desc
    return env


def test_grpc_enabled_without_grpc_behaviors_starts_without_descriptors(hmock):
    gport = _free_port()
    srv = hmock({"m.yaml": _file(HTTP_OK)}, env=_grpc_env(gport))
    assert srv.request("GET", "/ok").status == 200
    _wait_port(srv, gport)


def test_grpc_enabled_missing_descriptor_config_fails_startup(hmock):
    srv = hmock({"m.yaml": _file(HTTP_OK, _grpc_mock("g1", "SayHello", '{"message":"x"}'))},
                env=_grpc_env(_free_port()), start=False)
    srv.env.pop("HM_GRPC_DESCRIPTOR_SET_PATHS", None)
    _assert_startup_fails(srv)


def test_grpc_enabled_unreadable_descriptor_fails_startup(hmock):
    srv = hmock({"m.yaml": _file(HTTP_OK, _grpc_mock("g1", "SayHello", '{"message":"x"}'))},
                env=_grpc_env(_free_port(), "protos/does-not-exist.pb"), start=False)
    _assert_startup_fails(srv)


def test_grpc_enabled_invalid_descriptor_fails_startup(hmock):
    srv = hmock({"m.yaml": _file(HTTP_OK, _grpc_mock("g1", "SayHello", '{"message":"x"}'))},
                env=_grpc_env(_free_port(), "protos/bad.pb"), start=False)
    bad = srv.templates / "protos" / "bad.pb"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_bytes(b"\xff\xff\xff\xff not a descriptor set \x0a\xff")
    _assert_startup_fails(srv)


def test_grpc_disabled_by_default_grpc_mocks_load(hmock):
    srv = hmock({"m.yaml": _file(HTTP_OK, _grpc_mock("g1", "SayHello", '{"message":"x"}'))},
                env=OFF, start=False)
    for k in list(srv.env):
        if k.startswith("HM_GRPC"):
            del srv.env[k]
    srv.start()
    r = srv.request("GET", "/ok")
    assert r.status == 200 and r.body == b"ok"


def test_grpc_mock_via_admin_api(hmock):
    srv = _start_grpc(hmock, [HTTP_OK, _grpc_mock("g0", "SayBye", '{"message":"bye"}')])
    srv.wait_admin()
    r = srv.admin("POST", "/api/v1/templates",
                  [_grpc_mock("g1", "SayHello", '{"message": "from api"}')])
    assert r.status == 200, r.text
    deadline = time.monotonic() + 20.0
    while True:
        res = _call(srv, "SayHello")
        if res.messages and parse_hello_reply(res.messages[0])["message"] == "from api":
            break
        assert time.monotonic() < deadline, res.headers
        time.sleep(0.2)
