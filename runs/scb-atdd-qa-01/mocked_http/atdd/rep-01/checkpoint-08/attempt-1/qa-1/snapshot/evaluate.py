"""Dry-run evaluation of one mock definition (POST /api/v1/evaluate).

Matches the mock against simulated channel contexts, renders its condition
and its reply_http / publish_kafka actions without executing side effects.
"""
import json
from urllib.parse import urlsplit, unquote


class EvalError(Exception):
    pass


MATCHERS = ("http", "kafka", "amqp", "grpc")
REQUIRED = {
    "http": ("path",),
    "kafka": ("topic",),
    "amqp": ("exchange", "routing_key"),
    "grpc": ("service", "method"),
}


def _s(v):
    return "" if v is None else str(v)


def _obj(container, name):
    v = container.get(name)
    if v is None:
        return None
    if not isinstance(v, dict):
        raise EvalError("%s must be an object" % name)
    return v


def _str_map(m, name):
    if m is None:
        return {}
    if not isinstance(m, dict):
        raise EvalError("%s must be an object" % name)
    return {str(k): _s(v) for k, v in m.items()}


def _parse(body):
    try:
        req = json.loads(body.decode("utf-8") if isinstance(body, bytes) else body)
    except (ValueError, UnicodeDecodeError) as e:
        raise EvalError("invalid JSON body: %s" % e)
    if not isinstance(req, dict):
        raise EvalError("request body must be a JSON object")
    mock = req.get("mock")
    if not isinstance(mock, dict):
        raise EvalError("mock is required and must be an object")
    key = mock.get("key")
    if not isinstance(key, str) or not key.strip():
        raise EvalError("mock.key is required")
    expect = mock.get("expect")
    if not isinstance(expect, dict):
        raise EvalError("mock.expect is required")
    declared = []
    for m in MATCHERS:
        spec = expect.get(m)
        if spec in (None, ""):
            continue
        if not isinstance(spec, dict):
            raise EvalError("mock.expect.%s must be an object" % m)
        for f in REQUIRED[m]:
            if _s(spec.get(f)).strip() == "":
                raise EvalError("mock.expect.%s.%s is required" % (m, f))
        declared.append(m)
    if not declared:
        raise EvalError("mock.expect must declare one of: %s" % ", ".join(MATCHERS))
    ctx = req.get("context")
    if not isinstance(ctx, dict):
        raise EvalError("context is required and must be an object")
    contexts = {}
    for m in MATCHERS:
        contexts[m] = _obj(ctx, "%s_context" % m)
    for m in declared:
        if contexts[m] is None:
            raise EvalError("context.%s_context is required for expect.%s" % (m, m))
    return mock, declared, contexts


def _build_ctx(hm, behavior, contexts):
    """Merge the simulated contexts into one template context.

    Returns (ctx, http_info) where http_info is (method, path, query) or None.
    """
    ctx = {"Values": behavior.values}
    http_info = None
    h = contexts.get("http")
    if h is not None:
        method = _s(h.get("method")).strip().upper()
        raw_path = _s(h.get("path")) or "/"
        qs = _s(h.get("query_string")).lstrip("?")
        parts = urlsplit(raw_path)
        if parts.query and not qs:
            qs = parts.query
        path = parts.path or "/"
        headers = _str_map(h.get("headers"), "http_context.headers")
        full = path + ("?" + qs if qs else "")
        params = {}
        if behavior.path_re is not None:
            m = behavior.path_re.match(path) or behavior.path_re.match(unquote(path))
            if m:
                params = {n: m.group("p%d" % i) for i, n in enumerate(behavior.param_names)}
        ctx.update(hm.build_context(list(headers.items()), _s(h.get("body")), full,
                                    params, behavior.values))
        http_info = (method, path)
    k = contexts.get("kafka")
    if k is not None:
        ctx.update({"KafkaTopic": _s(k.get("topic")), "KafkaPayload": _s(k.get("payload"))})
    a = contexts.get("amqp")
    if a is not None:
        rk = _s(a.get("routing_key"))
        ctx.update({"AMQPExchange": _s(a.get("exchange")), "AMQPRoutingKey": rk,
                    "AMQPQueue": _s(a.get("queue")) or rk, "AMQPPayload": _s(a.get("payload"))})
    g = contexts.get("grpc")
    if g is not None:
        headers = _str_map(g.get("headers"), "grpc_context.headers")
        ctx.update({"GRPCService": _s(g.get("service")).lstrip("."),
                    "GRPCMethod": _s(g.get("method")),
                    "GRPCPayload": _s(g.get("payload")),
                    "GRPCHeader": hm.HeaderMap(list(headers.items()))})
    return ctx, http_info


def _matches(behavior, declared, ctx, http_info):
    for m in declared:
        if m == "http":
            method, path = http_info
            if behavior.method and behavior.method != method:
                return False
            if behavior.path_re is None:
                return False
            if not (behavior.path_re.match(path) or behavior.path_re.match(unquote(path))):
                return False
        elif m == "kafka":
            if ctx["KafkaTopic"] != behavior.kafka_topic:
                return False
        elif m == "amqp":
            want = behavior.amqp
            if ctx["AMQPExchange"] != want["exchange"]:
                return False
            if ctx["AMQPRoutingKey"] != want["routing_key"]:
                return False
            if ctx["AMQPQueue"] != (want["queue"] or want["routing_key"]):
                return False
        elif m == "grpc":
            g = behavior.grpc
            if ctx["GRPCService"] != g["service"] or ctx["GRPCMethod"] != g["method"]:
                return False
    return True


def _render_actions(hm, behavior, ctx):
    render = hm.render
    out = []
    for kind, spec in behavior.actions:
        if kind == "reply_http":
            hdrs = {"Content-Type": "application/json"}
            for k, v in spec["headers"].items():
                for existing in list(hdrs):
                    if existing.lower() == k.lower():
                        del hdrs[existing]
                hdrs[k] = render(v, ctx)
            if spec.get("binary") is not None:
                body = spec["binary"].decode("utf-8", "replace")
                length = len(spec["binary"])
            else:
                body = render(spec["body"], ctx)
                length = len(body.encode("utf-8"))
            ctype = next((v for k, v in hdrs.items() if k.lower() == "content-type"), "")
            for k in list(hdrs):
                if k.lower() == "content-length":
                    del hdrs[k]
            hdrs["Content-Length"] = str(length)
            out.append({"reply_http_action_performed": {
                "status_code": str(spec["status_code"]),
                "content_type": ctype or "application/json",
                "body": body,
                "headers": hdrs,
            }})
        elif kind == "publish_kafka":
            out.append({"publish_kafka_action_performed": {
                "topic": render(spec["topic"], ctx),
                "payload": render(spec["payload"], ctx),
            }})
        # every other action type is a dry-run no-op
    return out


def evaluate(hm, templates_dir, body):
    """Return (status, response_object)."""
    try:
        mock, declared, contexts = _parse(body)
    except EvalError as e:
        return 400, {"error": str(e)}
    raw = dict(mock)
    raw.pop("kind", None)
    raw.pop("extend", None)
    try:
        behavior = hm.Behavior(raw, "<evaluate>", templates_dir)
    except hm.InvalidMock as e:
        return 400, {"error": str(e)}
    try:
        ctx, http_info = _build_ctx(hm, behavior, contexts)
    except EvalError as e:
        return 400, {"error": str(e)}
    if not _matches(behavior, declared, ctx, http_info):
        return 200, {"expect_passed": False, "actions_performed": []}
    result = {"expect_passed": True, "condition_passed": False,
              "condition_rendered": "", "actions_performed": []}
    if behavior.condition.strip():
        try:
            rendered = hm.render(behavior.condition, ctx)
        except Exception as e:  # noqa: BLE001
            result["condition_rendered"] = "template error: %s" % e
            return 200, result
        result["condition_rendered"] = rendered
        if rendered.strip() != "true":
            return 200, result
    result["condition_passed"] = True
    try:
        result["actions_performed"] = _render_actions(hm, behavior, ctx)
    except Exception as e:  # noqa: BLE001
        return 400, {"error": "action render failed: %s" % e}
    return 200, result
