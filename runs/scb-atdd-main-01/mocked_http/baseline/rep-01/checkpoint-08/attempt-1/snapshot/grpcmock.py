"""gRPC mocking support for hmock (protobuf descriptor handling + server)."""
import json
import os
from concurrent import futures

_log = None


def _l(level, msg, **fields):
    if _log is not None:
        _log(level, msg, **fields)


class DescriptorError(Exception):
    pass


class Descriptors(object):
    """Protobuf descriptors loaded from FileDescriptorSet files."""

    def __init__(self, paths):
        from google.protobuf import descriptor_pb2, descriptor_pool
        self.pool = descriptor_pool.DescriptorPool()
        files = {}
        order = []
        for p in paths:
            try:
                with open(p, "rb") as f:
                    data = f.read()
            except OSError as e:
                raise DescriptorError("failed to read descriptor set %s: %s" % (p, e))
            fds = descriptor_pb2.FileDescriptorSet()
            try:
                fds.ParseFromString(data)
            except Exception as e:
                raise DescriptorError("invalid descriptor set %s: %s" % (p, e))
            if not fds.file:
                raise DescriptorError("descriptor set %s contains no files" % p)
            for fd in fds.file:
                if fd.name not in files:
                    files[fd.name] = fd
                    order.append(fd.name)
        added = set()

        def add(name, stack):
            if name in added:
                return
            fd = files.get(name)
            if fd is None:
                return  # may be a well-known type already present / missing dep
            if name in stack:
                raise DescriptorError("circular import in descriptor set: %s" % name)
            for dep in fd.dependency:
                add(dep, stack + [name])
            try:
                self.pool.Add(fd)
            except Exception as e:
                raise DescriptorError("invalid descriptor %s: %s" % (name, e))
            added.add(name)

        for name in order:
            add(name, [])
        # Validate everything resolves.
        for name in order:
            try:
                self.pool.FindFileByName(name)
            except Exception as e:
                raise DescriptorError("invalid descriptor %s: %s" % (name, e))

    def method(self, service, method):
        try:
            svc = self.pool.FindServiceByName(service)
        except Exception:
            return None
        for m in svc.methods:
            if m.name == method:
                return m
        return None

    @staticmethod
    def _cls(desc):
        from google.protobuf import message_factory
        return message_factory.GetMessageClass(desc)

    def decode_request(self, mdesc, data):
        from google.protobuf import json_format
        msg = self._cls(mdesc.input_type)()
        msg.ParseFromString(data)
        d = json_format.MessageToDict(msg)
        return json.dumps(d, separators=(",", ":"), ensure_ascii=False)

    def encode_response(self, mdesc, payload_json):
        from google.protobuf import json_format
        msg = self._cls(mdesc.output_type)()
        if payload_json.strip() != "":
            json_format.Parse(payload_json, msg, ignore_unknown_fields=False)
        return msg.SerializeToString()


def load_descriptors(paths_env, templates_dir):
    paths = [p.strip() for p in (paths_env or "").split(",") if p.strip()]
    if not paths:
        raise DescriptorError("HM_GRPC_DESCRIPTOR_SET_PATHS is not configured")
    resolved = [p if os.path.isabs(p) else os.path.join(templates_dir or ".", p) for p in paths]
    return Descriptors(resolved)


class GRPCServer(object):
    def __init__(self, host, port, dispatch, descriptors_getter, logger):
        global _log
        _log = logger
        import grpc
        self.grpc = grpc
        self.dispatch = dispatch
        self.get_desc = descriptors_getter
        self.server = grpc.server(futures.ThreadPoolExecutor(max_workers=32),
                                  handlers=[_Generic(self)])
        addr = "%s:%d" % (("[%s]" % host) if ":" in host else host, port)
        bound = self.server.add_insecure_port(addr)
        if not bound:
            raise OSError("failed to bind gRPC server on %s" % addr)

    def start(self):
        self.server.start()

    def stop(self):
        self.server.stop(0)

    def handle(self, full_method, request, context):
        grpc = self.grpc
        parts = full_method.lstrip("/").split("/", 1)
        service, method = (parts + [""])[:2]
        headers = []
        for k, v in context.invocation_metadata() or ():
            if isinstance(v, bytes):
                v = v.decode("utf-8", "replace")
            headers.append((k, v))
        headers.append(("content-type", "application/grpc"))
        try:
            desc = self.get_desc()
        except DescriptorError as e:
            _l("error", "grpc descriptors unavailable", err=str(e))
            context.abort(grpc.StatusCode.INTERNAL, str(e))
        mdesc = desc.method(service, method) if desc is not None else None
        if mdesc is None:
            _l("info", "", grpc_service=service, grpc_method=method, key=None,
               err="unknown service/method")
            context.abort(grpc.StatusCode.UNIMPLEMENTED,
                          "unknown method %s for service %s" % (method, service))
        try:
            payload = desc.decode_request(mdesc, request or b"")
        except Exception as e:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "failed to decode request: %s" % e)
        result = self.dispatch(service, method, payload, headers)
        if result is None:
            _l("info", "", grpc_service=service, grpc_method=method, grpc_req=payload, key=None)
            context.abort(grpc.StatusCode.UNIMPLEMENTED,
                          "no mock matched %s/%s" % (service, method))
        key, out_payload, out_headers, err = result
        if err is not None:
            _l("error", "grpc reply failed", key=key, err=err)
            context.abort(grpc.StatusCode.INTERNAL, err)
        try:
            data = desc.encode_response(mdesc, out_payload)
        except Exception as e:
            _l("error", "failed to encode grpc response", key=key, err=str(e))
            context.abort(grpc.StatusCode.INTERNAL, "failed to encode response: %s" % e)
        md = []
        for k, v in out_headers:
            lk = k.strip().lower()
            if lk in ("content-type", "grpc-status", "grpc-message", "content-length") or \
                    lk.startswith(":") or lk == "":
                continue
            md.append((lk, v))
        if md:
            try:
                context.send_initial_metadata(tuple(md))
            except Exception as e:
                _l("error", "failed to send grpc metadata", key=key, err=str(e))
        context.set_code(grpc.StatusCode.OK)
        context.set_details("OK")
        _l("info", "", grpc_service=service, grpc_method=method, grpc_req=payload,
           grpc_res=out_payload, key=key)
        return data


class _Generic(object):
    def __init__(self, srv):
        self.srv = srv

    def service(self, handler_call_details):
        grpc = self.srv.grpc
        full = handler_call_details.method

        def fn(request, context):
            return self.srv.handle(full, request, context)
        return grpc.unary_unary_rpc_method_handler(fn)
