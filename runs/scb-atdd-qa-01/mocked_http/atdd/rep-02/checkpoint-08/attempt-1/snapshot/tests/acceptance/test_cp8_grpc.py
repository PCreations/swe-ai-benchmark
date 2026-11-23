"""Acceptance tests for checkpoint 8: gRPC mocking.

The descriptor sets and protobuf messages are hand-encoded (protobuf wire
format) so the tests don't depend on protoc or the protobuf runtime. The gRPC
client is `grpcio` (imported lazily; the program declares it as a dependency).
"""
import os
import socket
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HMOCK = ROOT / "hmock.py"

SERVICE = "demo.v1.Greeter"


# ---------------------------------------------------------------- protobuf wire helpers


def _varint(n):
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _ld(field, data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    return _varint((field << 3) | 2) + _varint(len(data)) + data


def _vi(field, n):
    return _varint(field << 3) + _varint(n)


def _field(name, number, ftype):
    # FieldDescriptorProto: name=1 number=3 label=4 type=5 json_name=10
    return _ld(1, name) + _vi(3, number) + _vi(4, 1) + _vi(5, ftype) + _ld(10, name)


def _message(name, fields):
    return _ld(1, name) + b"".join(_ld(2, f) for f in fields)


def _method(name, inp, out):
    return _ld(1, name) + _ld(2, inp) + _ld(3, out)


TYPE_INT32 = 5
TYPE_STRING = 9


def _descriptor_set(fname, package, service, methods):
    """FileDescriptorSet with HelloRequest/HelloReply and one service."""
    req = _message("HelloRequest", [_field("name", 1, TYPE_STRING),
                                     _field("count", 2, TYPE_INT32)])
    rep = _message("HelloReply", [_field("message", 1, TYPE_STRING),
                                  _field("total", 2, TYPE_INT32)])
    svc = _ld(1, service) + b"".join(
        _ld(2, _method(m, ".%s.HelloRequest" % package, ".%s.HelloReply" % package))
        for m in methods)
    fdp = (_ld(1, fname) + _ld(2, package) + _ld(4, req) + _ld(4, rep) + _ld(6, svc)
           + _ld(12, "proto3"))
    return _ld(1, fdp)


def demo_descriptor():
    return _descriptor_set("demo.proto", "demo.v1", "Greeter", ["SayHello", "Other"])


def extra_descriptor():
    return _descriptor_set("extra.proto", "extra.v1", "Echo", ["Ping"])


def encode_request(name, count):
    out = b""
    if name:
        out += _ld(1, name)
    if count:
        out += _vi(2, count)
    return out


def _read_varint(data, i):
    shift = 0
    val = 0
    while True:
        b = data[i]
        i += 1
        val |= (b & 0x7F) << shift
        if not b & 0x80:
            return val, i
        shift += 7


def decode_reply(data):
    """Decode HelloReply bytes -> dict(message=str, total=int)."""
    out = {"message": "", "total": 0}
    i = 0
    while i < len(data):
        key, i = _read_varint(data, i)
        field, wt = key >> 3, key & 7
        if wt == 0:
            v, i = _read_varint(data, i)
            if field == 2:
                out["total"] = v
        elif wt == 2:
            ln, i = _read_varint(data, i)
            v = data[i:i + ln]
            i += ln
            if field == 1:
                out["message"] = v.decode("utf-8")
        elif wt == 1:
            i += 8
        elif wt == 5:
            i += 4
        else:
            raise AssertionError("unexpected wire type %d" % wt)
    return out


# ---------------------------------------------------------------- server management


def _free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _port_open(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


class GrpcServer:
    def __init__(self, proc, http_port, grpc_port, log_path):
        self.proc = proc
        self.http_port = http_port
        self.grpc_port = grpc_port
        self.log_path = log_path

    def log_text(self):
        try:
            return self.log_path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return ""

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)

    def call(self, method, request, metadata=None, service=SERVICE):
        """Unary call; returns (response_bytes, call)."""
        import grpc  # noqa: WPS433 (lazy import: only gRPC round-trip tests need it)

        channel = grpc.insecure_channel("127.0.0.1:%d" % self.grpc_port)
        try:
            stub = channel.unary_unary("/%s/%s" % (service, method))
            return stub.with_call(request, metadata=metadata or [], timeout=10)
        finally:
            channel.close()

    def call_error(self, method, request, service=SERVICE):
        import grpc

        channel = grpc.insecure_channel("127.0.0.1:%d" % self.grpc_port)
        try:
            stub = channel.unary_unary("/%s/%s" % (service, method))
            with pytest.raises(grpc.RpcError) as ei:
                stub.with_call(request, timeout=10)
            return ei.value
        finally:
            channel.close()


@pytest.fixture
def launch(tmp_path):
    """launch(files, env=None, expect_exit=False).

    `files` maps relative paths (inside the templates dir) to str (YAML text)
    or bytes (binary files such as descriptor sets).
    Returns a GrpcServer, or the exit code when expect_exit=True.
    """
    servers = []
    counter = [0]

    def _launch(files, env=None, expect_exit=False, grpc_enabled=True):
        counter[0] += 1
        base = tmp_path / ("g%d" % counter[0])
        tdir = base / "templates"
        tdir.mkdir(parents=True)
        for rel, content in files.items():
            p = tdir / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                p.write_bytes(content)
            else:
                p.write_text(textwrap.dedent(content), encoding="utf-8")
        http_port = _free_port()
        grpc_port = _free_port()
        full = dict(os.environ)
        for k in list(full):
            if k.startswith("HM_"):
                full.pop(k)
        full.update({
            "HM_TEMPLATES_DIR": str(tdir),
            "HM_HTTP_PORT": str(http_port),
            "HM_HTTP_HOST": "127.0.0.1",
            "HM_ADMIN_HTTP_PORT": str(_free_port()),
            "HM_ADMIN_HTTP_HOST": "127.0.0.1",
            "HM_REDIS_TYPE": "memory",
            "HM_GRPC_PORT": str(grpc_port),
            "HM_GRPC_HOST": "127.0.0.1",
            "PYTHONUNBUFFERED": "1",
        })
        if grpc_enabled:
            full["HM_GRPC_ENABLED"] = "true"
        if env:
            full.update(env)
        log_path = base / "server.log"
        with open(log_path, "wb") as log_file:
            proc = subprocess.Popen([sys.executable, str(HMOCK)], cwd=str(base), env=full,
                                    stdin=subprocess.DEVNULL, stdout=log_file,
                                    stderr=subprocess.STDOUT)
        srv = GrpcServer(proc, http_port, grpc_port, log_path)
        servers.append(srv)
        if expect_exit:
            try:
                return proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                pytest.fail("hmock kept running although startup should fail. Output:\n%s"
                            % srv.log_text())
        ports = [http_port] + ([grpc_port] if grpc_enabled else [])
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            if all(_port_open(p) for p in ports):
                return srv
            time.sleep(0.1)
        srv.stop()
        pytest.fail("hmock did not start (ports %s). Output:\n%s" % (ports, srv.log_text()))

    yield _launch
    for s in servers:
        s.stop()


def _http_get(port, path):
    import http.client

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request("GET", path)
        r = conn.getresponse()
        return r.status, r.read().decode("utf-8")
    finally:
        conn.close()


DESC_ENV = {"HM_GRPC_DESCRIPTOR_SET_PATHS": "protos/demo.desc"}

GREETER_MOCK = """
- key: say-hello
  expect:
    condition: '{{ eq (gJsonPath "name" .GRPCPayload) "alice" }}'
    grpc:
      service: demo.v1.Greeter
      method: SayHello
  actions:
    - reply_grpc:
        payload: >-
          {"message": "hi {{ gJsonPath "name" .GRPCPayload }} via {{ .GRPCService }}.{{ .GRPCMethod }} user={{ .GRPCHeader.Get "x-user" }} ct={{ .GRPCHeader.Get "content-type" }}",
           "total": {{ add (gJsonPath "count" .GRPCPayload | atoi) 1 }}}
        headers:
          x-mock: 'mocked-{{ .GRPCMethod }}'
- key: say-hello-fallback
  expect:
    grpc:
      service: demo.v1.Greeter
      method: SayHello
  actions:
    - reply_grpc:
        payload: '{"message": "fallback", "total": 1}'
- key: say-hello-shadowed
  expect:
    grpc:
      service: demo.v1.Greeter
      method: SayHello
  actions:
    - reply_grpc:
        payload: '{"message": "shadowed", "total": 2}'
"""

HTTP_PING = """
- key: ping
  expect:
    http:
      method: GET
      path: /ping
  actions:
    - reply_http:
        status_code: 200
        headers:
          Content-Type: text/plain
        body: pong
"""


def _greeter_files(extra=None):
    files = {"grpc.yaml": GREETER_MOCK, "http.yaml": HTTP_PING,
             "protos/demo.desc": demo_descriptor()}
    files.update(extra or {})
    return files


# ---------------------------------------------------------------- round trips


def test_grpc_unary_reply_decodes_request_and_encodes_response(launch):
    srv = launch(_greeter_files(), env=DESC_ENV)
    resp, call = srv.call("SayHello", encode_request("alice", 41),
                          metadata=[("x-user", "u-7")])
    reply = decode_reply(resp)
    assert reply["message"] == ("hi alice via demo.v1.Greeter.SayHello user=u-7 "
                                "ct=application/grpc")
    assert reply["total"] == 42


def test_grpc_status_ok_and_custom_metadata(launch):
    import grpc

    srv = launch(_greeter_files(), env=DESC_ENV)
    _, call = srv.call("SayHello", encode_request("alice", 1))
    assert call.code() == grpc.StatusCode.OK
    # grpcio's client never surfaces grpc-message for an OK status (details()
    # is always empty then), so only the status code is observable here.
    assert call.details() in ("", "OK")
    md = dict(call.initial_metadata() or ())
    md.update(dict(call.trailing_metadata() or ()))
    assert md.get("x-mock") == "mocked-SayHello"


def test_grpc_first_match_wins_with_condition(launch):
    srv = launch(_greeter_files(), env=DESC_ENV)
    # condition of the first behavior fails -> the next matching one wins,
    # the third (also matching) is shadowed.
    resp, _ = srv.call("SayHello", encode_request("bob", 5))
    assert decode_reply(resp) == {"message": "fallback", "total": 1}


def test_grpc_unmatched_method_is_not_ok(launch):
    import grpc

    srv = launch(_greeter_files(), env=DESC_ENV)
    err = srv.call_error("Other", encode_request("alice", 1))
    assert err.code() != grpc.StatusCode.OK


def test_grpc_payload_from_file(launch):
    mock = """
    - key: other-from-file
      expect:
        grpc:
          service: demo.v1.Greeter
          method: Other
      actions:
        - reply_grpc:
            payload_from_file: payloads/other.json
    """
    files = {
        "grpc.yaml": mock,
        "protos/demo.desc": demo_descriptor(),
        "payloads/other.json": '{"message": "file {{ gJsonPath "name" .GRPCPayload }}", '
                               '"total": 9}',
    }
    srv = launch(files, env=DESC_ENV)
    resp, _ = srv.call("Other", encode_request("zed", 0))
    assert decode_reply(resp) == {"message": "file zed", "total": 9}


def test_grpc_multiple_descriptor_sets(launch):
    mock = """
    - key: echo-ping
      expect:
        grpc:
          service: extra.v1.Echo
          method: Ping
      actions:
        - reply_grpc:
            payload: '{"message": "pong {{ gJsonPath "name" .GRPCPayload }}", "total": 3}'
    """
    files = _greeter_files({"echo.yaml": mock, "protos/extra.desc": extra_descriptor()})
    env = {"HM_GRPC_DESCRIPTOR_SET_PATHS": "protos/demo.desc,protos/extra.desc"}
    srv = launch(files, env=env)
    resp, _ = srv.call("Ping", encode_request("p", 0), service="extra.v1.Echo")
    assert decode_reply(resp) == {"message": "pong p", "total": 3}
    resp, _ = srv.call("SayHello", encode_request("alice", 0))
    assert decode_reply(resp)["message"].startswith("hi alice")


def test_grpc_absolute_descriptor_path(launch, tmp_path):
    desc = tmp_path / "abs.desc"
    desc.write_bytes(demo_descriptor())
    files = {"grpc.yaml": GREETER_MOCK}
    srv = launch(files, env={"HM_GRPC_DESCRIPTOR_SET_PATHS": str(desc)})
    resp, _ = srv.call("SayHello", encode_request("bob", 0))
    assert decode_reply(resp)["message"] == "fallback"


def test_grpc_and_http_coexist(launch):
    srv = launch(_greeter_files(), env=DESC_ENV)
    assert _http_get(srv.http_port, "/ping") == (200, "pong")
    resp, _ = srv.call("SayHello", encode_request("bob", 0))
    assert decode_reply(resp)["message"] == "fallback"


# ---------------------------------------------------------------- startup


def test_grpc_enabled_without_grpc_behaviors_starts_without_descriptors(launch):
    srv = launch({"http.yaml": HTTP_PING})
    assert _http_get(srv.http_port, "/ping") == (200, "pong")


def test_grpc_disabled_ignores_missing_descriptors(launch):
    srv = launch(_greeter_files(), grpc_enabled=False)
    assert _http_get(srv.http_port, "/ping") == (200, "pong")


def test_grpc_startup_fails_without_descriptor_config(launch):
    code = launch({"grpc.yaml": GREETER_MOCK, "http.yaml": HTTP_PING}, expect_exit=True)
    assert code != 0


def test_grpc_startup_fails_with_missing_descriptor_file(launch):
    code = launch({"grpc.yaml": GREETER_MOCK, "http.yaml": HTTP_PING},
                  env={"HM_GRPC_DESCRIPTOR_SET_PATHS": "protos/missing.desc"},
                  expect_exit=True)
    assert code != 0


def test_grpc_startup_fails_with_invalid_descriptor_file(launch):
    files = {"grpc.yaml": GREETER_MOCK, "http.yaml": HTTP_PING,
             "protos/demo.desc": b"\xff\xff\xff\xff\x0f garbage \x00\x01"}
    code = launch(files, env=DESC_ENV, expect_exit=True)
    assert code != 0
