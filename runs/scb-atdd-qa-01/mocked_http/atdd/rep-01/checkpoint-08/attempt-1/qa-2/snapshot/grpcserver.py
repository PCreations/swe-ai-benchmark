"""gRPC mocking over HTTP/2 cleartext (h2c, no TLS).

Requests are decoded with protobuf descriptors loaded from descriptor-set
files (HM_GRPC_DESCRIPTOR_SET_PATHS) and exposed to templates as JSON;
``reply_grpc.payload`` JSON is encoded as the method's output message.
"""
import os
import socket
import socketserver
import struct
import threading


class DescriptorError(Exception):
    pass


GRPC_OK = 0
GRPC_INTERNAL = 13
GRPC_UNIMPLEMENTED = 12


def _env_bool(v):
    return str(v).strip().lower() in ("true", "1", "yes", "on", "t", "y")


class Descriptors:
    """Protobuf descriptors loaded from one or more descriptor-set files."""

    def __init__(self, paths, base_dir):
        try:
            from google.protobuf import descriptor_pb2, descriptor_pool
        except ImportError as e:  # pragma: no cover
            raise DescriptorError("protobuf library unavailable: %s" % e)
        if not paths:
            raise DescriptorError("HM_GRPC_DESCRIPTOR_SET_PATHS is not configured")
        self.pool = descriptor_pool.DescriptorPool()
        added = set()
        for rel in paths:
            path = rel if os.path.isabs(rel) else os.path.join(base_dir, rel)
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except OSError as e:
                raise DescriptorError("cannot read descriptor set %s: %s" % (path, e))
            try:
                fds = descriptor_pb2.FileDescriptorSet.FromString(data)
            except Exception as e:  # noqa: BLE001
                raise DescriptorError("invalid descriptor set %s: %s" % (path, e))
            if not fds.file:
                raise DescriptorError("descriptor set %s contains no files" % path)
            pending = [f for f in fds.file if f.name not in added]
            # Add files in dependency order.
            while pending:
                progress = False
                for f in list(pending):
                    if all(d in added for d in f.dependency) or not any(
                            d == g.name for d in f.dependency for g in pending):
                        try:
                            self.pool.Add(f)
                        except Exception as e:  # noqa: BLE001
                            raise DescriptorError("invalid descriptor set %s: %s" % (path, e))
                        added.add(f.name)
                        pending.remove(f)
                        progress = True
                if not progress:
                    raise DescriptorError("unresolvable dependencies in %s" % path)

    def method(self, service, method):
        """Return (input_class, output_class) or raise DescriptorError."""
        from google.protobuf import message_factory
        try:
            svc = self.pool.FindServiceByName(service)
        except KeyError:
            raise DescriptorError("service %s not found in descriptor sets" % service)
        m = svc.methods_by_name.get(method)
        if m is None:
            raise DescriptorError("method %s/%s not found in descriptor sets" % (service, method))
        return (message_factory.GetMessageClass(m.input_type),
                message_factory.GetMessageClass(m.output_type))


def uses_grpc(behaviors):
    for b in behaviors:
        if getattr(b, "grpc", None) is not None:
            return True
        if any(kind == "reply_grpc" for kind, _ in getattr(b, "actions", [])):
            return True
    return False


def config_paths():
    raw = os.environ.get("HM_GRPC_DESCRIPTOR_SET_PATHS") or ""
    return [p.strip() for p in raw.split(",") if p.strip()]


def to_json(msg):
    from google.protobuf import json_format
    return json_format.MessageToJson(msg, indent=None)


def from_json(text, cls):
    from google.protobuf import json_format
    msg = cls()
    json_format.Parse(text, msg)
    return msg


class GrpcService:
    def __init__(self, registry, descriptors, log, render, run_actions, HeaderMap):
        self.registry = registry
        self.descriptors = descriptors
        self.log = log
        self.render = render
        self.run_actions = run_actions
        self.HeaderMap = HeaderMap

    def _find(self, service, method, ctx_base):
        for b in list(getattr(self.registry, "behaviors", None) or []):
            g = getattr(b, "grpc", None)
            if g is None or g["service"] != service or g["method"] != method:
                continue
            ctx = {"Values": b.values}
            ctx.update(ctx_base)
            if b.condition.strip():
                try:
                    out = self.render(b.condition, ctx)
                except Exception as e:  # noqa: BLE001
                    self.log.debug("condition render failed", key=b.key, error=str(e))
                    continue
                if out.strip() != "true":
                    continue
            return b, ctx
        return None, None

    def handle(self, path, header_pairs, body):
        """Return (initial_headers, data, trailers)."""
        parts = path.split("?", 1)[0].strip("/").split("/")
        if len(parts) != 2:
            return self._error(GRPC_UNIMPLEMENTED, "malformed method path")
        service, method = parts[0].lstrip("."), parts[1]
        if self.descriptors is None:
            return self._error(GRPC_UNIMPLEMENTED, "no descriptor sets loaded")
        try:
            in_cls, out_cls = self.descriptors.method(service, method)
        except DescriptorError as e:
            return self._error(GRPC_UNIMPLEMENTED, str(e))
        if len(body) < 5:
            raw = b""
        else:
            if body[0] != 0:
                return self._error(GRPC_UNIMPLEMENTED, "compressed messages are not supported")
            ln = struct.unpack(">I", body[1:5])[0]
            raw = body[5:5 + ln]
        try:
            payload = to_json(in_cls.FromString(raw))
        except Exception as e:  # noqa: BLE001
            return self._error(GRPC_INTERNAL, "cannot decode request: %s" % e)
        base = {"GRPCService": service, "GRPCMethod": method, "GRPCPayload": payload,
                "GRPCHeader": self.HeaderMap(header_pairs)}
        b, ctx = self._find(service, method, base)
        if b is None:
            self.log.info("grpc request", key=None, grpc_service=service,
                          grpc_method=method, grpc_req=payload)
            return self._error(GRPC_UNIMPLEMENTED, "no mock for %s/%s" % (service, method))
        try:
            self.run_actions(b, ctx)
        except Exception as e:  # noqa: BLE001
            self.log.error("grpc actions failed", key=b.key, error=str(e))
        reply = next((spec for kind, spec in b.actions if kind == "reply_grpc"), None)
        headers = [(":status", "200"), ("content-type", "application/grpc")]
        data = b""
        try:
            if reply is not None:
                for k, v in reply["headers"].items():
                    name = k.strip().lower()
                    if not name or name.startswith(":") or name in (
                            "content-type", "grpc-status", "grpc-message"):
                        continue
                    headers.append((name, self.render(v, ctx)))
                out_json = self.render(reply["payload"], ctx)
            else:
                out_json = "{}"
            msg = from_json(out_json if out_json.strip() else "{}", out_cls).SerializeToString()
        except Exception as e:  # noqa: BLE001
            self.log.error("grpc reply failed", key=b.key, error=str(e))
            return self._error(GRPC_INTERNAL, "reply error: %s" % e)
        data = b"\x00" + struct.pack(">I", len(msg)) + msg
        self.log.info("grpc request", key=b.key, grpc_service=service, grpc_method=method,
                      grpc_req=payload, grpc_res=out_json)
        return headers, data, [("grpc-status", "0"), ("grpc-message", "OK")]

    @staticmethod
    def _error(code, message):
        msg = message.replace("%", "%25").replace("\r", " ").replace("\n", " ")
        return ([(":status", "200"), ("content-type", "application/grpc")], b"",
                [("grpc-status", str(code)), ("grpc-message", msg)])


class _ConnHandler(socketserver.BaseRequestHandler):
    def handle(self):
        import h2.config
        import h2.connection
        import h2.events
        import h2.exceptions

        service = self.server.grpc_service
        sock = self.request
        conn = h2.connection.H2Connection(h2.config.H2Configuration(
            client_side=False, header_encoding="utf-8", validate_inbound_headers=False))
        conn.initiate_connection()
        sock.sendall(conn.data_to_send())
        streams = {}
        while True:
            try:
                data = sock.recv(65536)
            except OSError:
                return
            if not data:
                return
            try:
                events = conn.receive_data(data)
            except h2.exceptions.ProtocolError:
                try:
                    sock.sendall(conn.data_to_send())
                except OSError:
                    pass
                return
            for ev in events:
                if isinstance(ev, h2.events.RequestReceived):
                    streams[ev.stream_id] = {"headers": list(ev.headers), "body": b""}
                elif isinstance(ev, h2.events.DataReceived):
                    st = streams.setdefault(ev.stream_id, {"headers": [], "body": b""})
                    st["body"] += ev.data
                    if ev.flow_controlled_length:
                        try:
                            conn.acknowledge_received_data(ev.flow_controlled_length, ev.stream_id)
                        except h2.exceptions.StreamClosedError:
                            pass
                elif isinstance(ev, h2.events.StreamEnded):
                    st = streams.pop(ev.stream_id, None)
                    if st is not None:
                        self._respond(conn, service, ev.stream_id, st)
                elif isinstance(ev, h2.events.StreamReset):
                    streams.pop(ev.stream_id, None)
                elif isinstance(ev, h2.events.ConnectionTerminated):
                    try:
                        sock.sendall(conn.data_to_send())
                    except OSError:
                        pass
                    return
            out = conn.data_to_send()
            if out:
                try:
                    sock.sendall(out)
                except OSError:
                    return

    @staticmethod
    def _respond(conn, service, stream_id, st):
        hdrs = [(k.decode() if isinstance(k, bytes) else k, v.decode() if isinstance(v, bytes) else v)
                for k, v in st["headers"]]
        path = next((v for k, v in hdrs if k == ":path"), "")
        try:
            headers, data, trailers = service.handle(path, hdrs, st["body"])
        except Exception as e:  # noqa: BLE001
            headers, data, trailers = GrpcService._error(GRPC_INTERNAL, str(e))
        try:
            conn.send_headers(stream_id, headers)
            if data:
                conn.send_data(stream_id, data)
            conn.send_headers(stream_id, trailers, end_stream=True)
        except Exception:  # noqa: BLE001
            try:
                conn.reset_stream(stream_id)
            except Exception:  # noqa: BLE001
                pass


class _Server(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


def start(registry, templates_dir, log, render, run_actions, HeaderMap):
    """Start the gRPC server when enabled. Returns the server or None.

    Raises DescriptorError / OSError when startup must fail.
    """
    if not _env_bool(os.environ.get("HM_GRPC_ENABLED", "false")):
        return None
    host = os.environ.get("HM_GRPC_HOST", "0.0.0.0") or "0.0.0.0"
    port = int(os.environ.get("HM_GRPC_PORT", "50051") or "50051")
    behaviors = list(getattr(registry, "behaviors", None) or [])
    needed = uses_grpc(behaviors)
    paths = config_paths()
    descriptors = None
    if needed or paths:
        try:
            descriptors = Descriptors(paths, templates_dir)
        except DescriptorError:
            if needed:
                raise
            descriptors = None
        if needed:
            for b in behaviors:
                g = getattr(b, "grpc", None)
                if g is not None and g["service"] and g["method"]:
                    descriptors.method(g["service"], g["method"])
    svc = GrpcService(registry, descriptors, log, render, run_actions, HeaderMap)
    server = _Server((host, port), _ConnHandler)
    server.grpc_service = svc
    threading.Thread(target=server.serve_forever, daemon=True, name="hmock-grpc").start()
    log.info("grpc server listening", host=host, port=port)
    return server
