"""Acceptance tests: gRPC mocking (HTTP/2 cleartext, protobuf via descriptor sets)."""
import json
import subprocess

import pytest

from conftest import _wait_ready, free_port
import h2grpc
from h2grpc import OTHER_SERVICE, SERVICE, grpc_call, hello_request, parse_hello_reply


def yaml_of(*mocks):
    return json.dumps(list(mocks), indent=2) + "\n"


def grpc_mock(key, method, payload, service=SERVICE, headers=None, condition=None,
              payload_from_file=None):
    expect = {"grpc": {"service": service, "method": method}}
    if condition is not None:
        expect["condition"] = condition
    reply = {}
    if payload is not None:
        reply["payload"] = payload
    if payload_from_file is not None:
        reply["payload_from_file"] = payload_from_file
    if headers:
        reply["headers"] = headers
    return {"key": key, "expect": expect, "actions": [{"reply_grpc": reply}]}


HTTP_MOCK = {
    "key": "http-ping",
    "expect": {"http": {"method": "GET", "path": "/ping"}},
    "actions": [{"reply_http": {"status_code": 200, "headers": {"Content-Type": "text/plain"},
                                "body": "pong"}}],
}


def write_descriptor(path):
    path.write_bytes(h2grpc.descriptor_set_bytes())
    return path


def start_grpc(start_server, tmp_path, files, descriptor="abs", extra_env=None):
    """Start hmock with gRPC enabled. descriptor: 'abs' (absolute path), None, or a raw
    env value. Returns (server, grpc_port)."""
    gport = free_port()
    env = {"HM_GRPC_ENABLED": "true", "HM_GRPC_PORT": str(gport), "HM_GRPC_HOST": "127.0.0.1"}
    if descriptor == "abs":
        env["HM_GRPC_DESCRIPTOR_SET_PATHS"] = str(write_descriptor(tmp_path / "greeter.pb"))
    elif descriptor is not None:
        env["HM_GRPC_DESCRIPTOR_SET_PATHS"] = descriptor
    if extra_env:
        env.update(extra_env)
    s = start_server(files, env=env)
    if not _wait_ready(s.proc, gport, timeout=10.0):
        pytest.fail("gRPC port not listening; output:\n" + s.log_text())
    return s, gport


def assert_ok(res):
    assert res.reset is None, (res.reset, res.header_blocks)
    assert res.header("grpc-status") == "0", res.header_blocks
    assert res.header("grpc-message") == "OK", res.header_blocks
    ct = res.header("content-type")
    assert ct is not None and ct.startswith("application/grpc"), res.header_blocks
    msgs = res.messages
    assert len(msgs) == 1, (res.data, res.header_blocks)
    return parse_hello_reply(msgs[0])


def expect_startup_failure(start_server, files, env):
    s = start_server(files, env=env, require_ready=False)
    try:
        s.proc.wait(timeout=20)
    except subprocess.TimeoutExpired:
        pytest.fail("server kept running despite bad gRPC descriptor config; output:\n"
                    + s.log_text())
    assert s.proc.returncode != 0, s.log_text()


# ---------------------------------------------------------------------------
# basic request / response
# ---------------------------------------------------------------------------


def test_grpc_unary_reply_rendered_from_request(start_server, tmp_path):
    mock = grpc_mock(
        "hello", "SayHello",
        '{"message": "hello {{ gJsonPath "name" .GRPCPayload }}", '
        '"code": {{ gJsonPath "count" .GRPCPayload }}}')
    s, gport = start_grpc(start_server, tmp_path, {"m.yaml": yaml_of(mock)})
    res = grpc_call(gport, SERVICE, "SayHello", hello_request("alice", 5))
    assert assert_ok(res) == {"message": "hello alice", "code": 5}


def test_grpc_payload_is_json_of_request(start_server, tmp_path):
    # .GRPCPayload is the JSON form of the request; probe it for the field name and values.
    mock = grpc_mock(
        "echo", "SayHello",
        '{"message": "{{ if contains "name" .GRPCPayload }}has-name{{ end }}'
        '{{ if contains "bob" .GRPCPayload }}-bob{{ end }}'
        '{{ if contains "42" .GRPCPayload }}-42{{ end }}"}')
    s, gport = start_grpc(start_server, tmp_path, {"m.yaml": yaml_of(mock)})
    res = grpc_call(gport, SERVICE, "SayHello", hello_request("bob", 42))
    assert assert_ok(res)["message"] == "has-name-bob-42"


def test_grpc_service_method_and_metadata_context(start_server, tmp_path):
    mock = grpc_mock(
        "ctx", "SayHello",
        '{"message": "{{ .GRPCService }}|{{ .GRPCMethod }}|{{ .GRPCHeader.Get "x-user" }}"}')
    s, gport = start_grpc(start_server, tmp_path, {"m.yaml": yaml_of(mock)})
    res = grpc_call(gport, SERVICE, "SayHello", hello_request("x"), metadata={"x-user": "carol"})
    assert assert_ok(res)["message"] == f"{SERVICE}|SayHello|carol"


def test_grpc_custom_metadata_headers_rendered(start_server, tmp_path):
    mock = grpc_mock(
        "hdr", "SayHello", '{"message": "ok"}',
        headers={"x-static": "fixed", "x-greeted": "{{ gJsonPath \"name\" .GRPCPayload }}"})
    s, gport = start_grpc(start_server, tmp_path, {"m.yaml": yaml_of(mock)})
    res = grpc_call(gport, SERVICE, "SayHello", hello_request("dave"))
    assert assert_ok(res)["message"] == "ok"
    assert res.header("x-static") == "fixed", res.header_blocks
    assert res.header("x-greeted") == "dave", res.header_blocks


def test_grpc_empty_request_message(start_server, tmp_path):
    mock = grpc_mock("empty", "SayHello", '{"message": "empty", "code": 1}')
    s, gport = start_grpc(start_server, tmp_path, {"m.yaml": yaml_of(mock)})
    res = grpc_call(gport, SERVICE, "SayHello", b"")
    assert assert_ok(res) == {"message": "empty", "code": 1}


# ---------------------------------------------------------------------------
# matching
# ---------------------------------------------------------------------------


def test_grpc_matches_by_service_and_method(start_server, tmp_path):
    mocks = yaml_of(
        grpc_mock("hello", "SayHello", '{"message": "from-hello"}'),
        grpc_mock("bye", "SayBye", '{"message": "from-bye"}'),
        grpc_mock("ping", "Ping", '{"message": "from-ping"}', service=OTHER_SERVICE),
    )
    s, gport = start_grpc(start_server, tmp_path, {"m.yaml": mocks})
    assert assert_ok(grpc_call(gport, SERVICE, "SayHello", hello_request("a")))["message"] \
        == "from-hello"
    assert assert_ok(grpc_call(gport, SERVICE, "SayBye", hello_request("a")))["message"] \
        == "from-bye"
    assert assert_ok(grpc_call(gport, OTHER_SERVICE, "Ping", hello_request("a")))["message"] \
        == "from-ping"


def test_grpc_first_match_wins(start_server, tmp_path):
    mocks = yaml_of(
        grpc_mock("first", "SayHello", '{"message": "first"}'),
        grpc_mock("second", "SayHello", '{"message": "second"}'),
    )
    s, gport = start_grpc(start_server, tmp_path, {"m.yaml": mocks})
    for _ in range(3):
        res = grpc_call(gport, SERVICE, "SayHello", hello_request("a"))
        assert assert_ok(res)["message"] == "first"


def test_grpc_condition_selects_behavior(start_server, tmp_path):
    mocks = yaml_of(
        grpc_mock("vip", "SayHello", '{"message": "vip"}',
                  condition='{{ eq (gJsonPath "name" .GRPCPayload) "boss" }}'),
        grpc_mock("default", "SayHello", '{"message": "regular"}'),
    )
    s, gport = start_grpc(start_server, tmp_path, {"m.yaml": mocks})
    assert assert_ok(grpc_call(gport, SERVICE, "SayHello", hello_request("boss")))["message"] \
        == "vip"
    assert assert_ok(grpc_call(gport, SERVICE, "SayHello", hello_request("intern")))["message"] \
        == "regular"


# ---------------------------------------------------------------------------
# payload_from_file and descriptor paths
# ---------------------------------------------------------------------------


def test_grpc_payload_from_file(start_server, tmp_path):
    mock = grpc_mock("file", "SayHello", None, payload_from_file="replies/hello.json")
    files = {
        "m.yaml": yaml_of(mock),
        "replies/hello.json": '{"message": "file {{ gJsonPath "name" .GRPCPayload }}", '
                              '"code": 9}\n',
    }
    s, gport = start_grpc(start_server, tmp_path, files)
    res = grpc_call(gport, SERVICE, "SayHello", hello_request("erin"))
    assert assert_ok(res) == {"message": "file erin", "code": 9}


def test_grpc_relative_descriptor_path_resolved_from_templates_dir(start_server, tmp_path):
    base = tmp_path / "relbase"
    mocks_dir = base / "mocks"
    (mocks_dir / "pb").mkdir(parents=True)
    write_descriptor(mocks_dir / "pb" / "greeter.pb")
    mock = grpc_mock("rel", "SayHello", '{"message": "relative"}')
    gport = free_port()
    env = {"HM_GRPC_ENABLED": "true", "HM_GRPC_PORT": str(gport), "HM_GRPC_HOST": "127.0.0.1",
           "HM_GRPC_DESCRIPTOR_SET_PATHS": "pb/greeter.pb"}
    s = start_server({"m.yaml": yaml_of(mock)}, env=env, reuse_base=base)
    assert _wait_ready(s.proc, gport, timeout=10.0), s.log_text()
    res = grpc_call(gport, SERVICE, "SayHello", hello_request("a"))
    assert assert_ok(res)["message"] == "relative"


def test_grpc_multiple_descriptor_paths(start_server, tmp_path):
    # An unrelated (empty) descriptor set plus the real one, comma-separated.
    empty = tmp_path / "empty.pb"
    empty.write_bytes(h2grpc.file_descriptor_set(
        h2grpc.file_descriptor("other/x.proto", "other", [("X", [("a", 1, h2grpc.TYPE_STRING)])],
                               [])))
    real = write_descriptor(tmp_path / "greeter.pb")
    mock = grpc_mock("multi", "SayHello", '{"message": "multi"}')
    s, gport = start_grpc(start_server, tmp_path, {"m.yaml": yaml_of(mock)},
                          descriptor=f"{empty},{real}")
    res = grpc_call(gport, SERVICE, "SayHello", hello_request("a"))
    assert assert_ok(res)["message"] == "multi"


def test_grpc_http_still_served_alongside(start_server, tmp_path):
    mocks = yaml_of(HTTP_MOCK, grpc_mock("hello", "SayHello", '{"message": "hi"}'))
    s, gport = start_grpc(start_server, tmp_path, {"m.yaml": mocks})
    r = s.get("/ping")
    assert r.status == 200 and r.text == "pong"
    assert assert_ok(grpc_call(gport, SERVICE, "SayHello", hello_request("a")))["message"] == "hi"


# ---------------------------------------------------------------------------
# startup validation
# ---------------------------------------------------------------------------


def _grpc_env(descriptor=None):
    env = {"HM_GRPC_ENABLED": "true", "HM_GRPC_PORT": str(free_port()),
           "HM_GRPC_HOST": "127.0.0.1"}
    if descriptor is not None:
        env["HM_GRPC_DESCRIPTOR_SET_PATHS"] = descriptor
    return env


def test_grpc_startup_fails_without_descriptor_config(start_server):
    files = {"m.yaml": yaml_of(grpc_mock("hello", "SayHello", '{"message": "x"}'))}
    expect_startup_failure(start_server, files, _grpc_env())


def test_grpc_startup_fails_with_missing_descriptor_file(start_server, tmp_path):
    files = {"m.yaml": yaml_of(grpc_mock("hello", "SayHello", '{"message": "x"}'))}
    expect_startup_failure(start_server, files, _grpc_env(str(tmp_path / "nope.pb")))


def test_grpc_startup_fails_with_invalid_descriptor_file(start_server, tmp_path):
    bad = tmp_path / "bad.pb"
    bad.write_bytes(b"\xff\xff\xff\xff not a descriptor set \x00\x01")
    files = {"m.yaml": yaml_of(grpc_mock("hello", "SayHello", '{"message": "x"}'))}
    expect_startup_failure(start_server, files, _grpc_env(str(bad)))


def test_grpc_enabled_without_grpc_behaviors_needs_no_descriptors(start_server):
    gport = free_port()
    env = {"HM_GRPC_ENABLED": "true", "HM_GRPC_PORT": str(gport), "HM_GRPC_HOST": "127.0.0.1"}
    s = start_server({"m.yaml": yaml_of(HTTP_MOCK)}, env=env)
    r = s.get("/ping")
    assert r.status == 200 and r.text == "pong"
    assert s.alive()


def test_grpc_disabled_by_default_ignores_descriptor_requirements(start_server):
    # gRPC disabled (default): grpc behaviors without descriptors must not prevent startup.
    files = {"m.yaml": yaml_of(HTTP_MOCK, grpc_mock("hello", "SayHello", '{"message": "x"}'))}
    s = start_server(files)
    r = s.get("/ping")
    assert r.status == 200 and r.text == "pong"
