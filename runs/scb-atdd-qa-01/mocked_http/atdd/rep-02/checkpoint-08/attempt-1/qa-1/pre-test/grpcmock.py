"""gRPC support for hmock: descriptor-set loading, protobuf <-> JSON
conversion and a generic (descriptor driven) unary gRPC server."""
import json
import os
from concurrent import futures


class GrpcError(Exception):
    pass


def _log(level, msg, **fields):
    pass


def set_logger(fn):
    global _log
    _log = fn


class Descriptors:
    """Protobuf descriptors loaded from one or more FileDescriptorSet files."""

    def __init__(self, paths, base_dir="."):
        from google.protobuf import descriptor_pb2, descriptor_pool

        self.pool = descriptor_pool.DescriptorPool()
        files = {}
        for rel in paths:
            path = rel if os.path.isabs(rel) else os.path.join(base_dir, rel)
            try:
                with open(path, "rb") as f:
                    data = f.read()
            except OSError as e:
                raise GrpcError("descriptor set %r cannot be read: %s" % (rel, e))
            try:
                fds = descriptor_pb2.FileDescriptorSet.FromString(data)
            except Exception as e:
                raise GrpcError("descriptor set %r is invalid: %s" % (rel, e))
            if not fds.file:
                raise GrpcError("descriptor set %r contains no files" % rel)
            for fd in fds.file:
                files.setdefault(fd.name, fd)
        self._add_all(files)
        self._classes = {}

    def _add_all(self, files):
        from google.protobuf import descriptor_pool

        pending = dict(files)
        default = descriptor_pool.Default()
        added = set()
        while pending:
            progress = False
            for name, fd in list(pending.items()):
                deps = [d for d in fd.dependency if d not in added]
                missing = [d for d in deps if d not in pending]
                for d in missing:
                    # Well-known types not bundled in the set.
                    try:
                        from google.protobuf import descriptor_pb2
                        wk = default.FindFileByName(d)
                        proto = descriptor_pb2.FileDescriptorProto()
                        wk.CopyToProto(proto)
                        self.pool.Add(proto)
                        added.add(d)
                    except Exception:
                        raise GrpcError("descriptor set is invalid: %s imports unknown %s"
                                        % (name, d))
                if any(d not in added for d in fd.dependency):
                    continue
                try:
                    self.pool.Add(fd)
                except Exception as e:
                    raise GrpcError("descriptor set is invalid: %s: %s" % (name, e))
                added.add(name)
                del pending[name]
                progress = True
            if not progress and pending:
                raise GrpcError("descriptor set is invalid: unresolved dependencies in %s"
                                % ", ".join(sorted(pending)))

    def method(self, service, method):
        """Return (input_class, output_class) or None."""
        key = (service, method)
        if key in self._classes:
            return self._classes[key]
        from google.protobuf import message_factory

        try:
            svc = self.pool.FindServiceByName(service)
        except KeyError:
            return None
        m = svc.methods_by_name.get(method)
        if m is None:
            return None
        out = (message_factory.GetMessageClass(m.input_type),
               message_factory.GetMessageClass(m.output_type))
        self._classes[key] = out
        return out

    def check(self, service, method):
        if self.method(service, method) is None:
            raise GrpcError("gRPC method %s/%s not found in descriptor sets" % (service, method))


def to_json(cls, data):
    from google.protobuf import json_format

    msg = cls.FromString(data)
    return json.dumps(json_format.MessageToDict(msg), separators=(",", ":"),
                      ensure_ascii=False)


def from_json(cls, text):
    from google.protobuf import json_format

    msg = cls()
    json_format.Parse(text, msg, ignore_unknown_fields=True)
    return msg.SerializeToString()


class GrpcServer:
    """Unary gRPC server dispatching every call to `handler`.

    handler(service, method, request_bytes, metadata_pairs) returns either
    (response_bytes, [(name, value)]) or None when nothing matched.
    """

    def __init__(self, host, port, handler):
        import grpc

        self._grpc = grpc
        self.handler = handler
        self.server = grpc.server(futures.ThreadPoolExecutor(max_workers=16))
        generic = type("_GenericHandler", (_Generic, grpc.GenericRpcHandler), {})
        self.server.add_generic_rpc_handlers((generic(self),))
        addr = "%s:%d" % ("[%s]" % host if ":" in host else host, port)
        bound = self.server.add_insecure_port(addr)
        if not bound:
            raise GrpcError("failed to bind gRPC server on %s" % addr)

    def start(self):
        self.server.start()

    def stop(self):
        try:
            self.server.stop(0)
        except Exception:
            pass

    def _call(self, service, method, request, context):
        grpc = self._grpc
        md = [(k, v if isinstance(v, str) else v.decode("latin-1"))
              for k, v in (context.invocation_metadata() or ())]
        names = {k.lower() for k, _ in md}
        if "content-type" not in names:
            md.insert(0, ("content-type", "application/grpc"))
        try:
            result = self.handler(service, method, request, md)
        except Exception as e:
            _log("error", "grpc request failed", service=service, method=method, error=str(e))
            context.abort(grpc.StatusCode.INTERNAL, str(e))
        if result is None:
            context.abort(grpc.StatusCode.UNIMPLEMENTED,
                          "no mock matched %s/%s" % (service, method))
        body, headers = result
        meta = []
        for n, v in headers:
            n = str(n).strip().lower()
            if not n or n in ("content-type", "grpc-status", "grpc-message"):
                continue
            meta.append((n, str(v)))
        if meta:
            context.send_initial_metadata(meta)
        context.set_code(grpc.StatusCode.OK)
        context.set_details("OK")
        return body


class _Generic:
    def __init__(self, owner):
        self.owner = owner

    def service(self, details):
        import grpc

        full = details.method or ""
        parts = full.lstrip("/").split("/")
        if len(parts) != 2:
            return None
        service, method = parts
        owner = self.owner

        def unary(request, context):
            return owner._call(service, method, request, context)

        return grpc.unary_unary_rpc_method_handler(unary)
