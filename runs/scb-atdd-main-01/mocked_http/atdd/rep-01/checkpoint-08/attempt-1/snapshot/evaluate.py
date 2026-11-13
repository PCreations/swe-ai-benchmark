"""Dry-run evaluation of a single mock definition against simulated contexts.

Used by POST /api/v1/evaluate. Never executes side effects: only the
matchers, the condition and the rendering of reply_http / publish_kafka are
computed.
"""

import urllib.parse


class EvalError(Exception):
    """Validation failure (400 Bad Request)."""


MATCHERS = ("http", "kafka", "amqp", "grpc")
CONTEXT_FOR = {"http": "http_context", "kafka": "kafka_context",
               "amqp": "amqp_context", "grpc": "grpc_context"}
REQUIRED = {
    "http": ("method", "path"),
    "kafka": ("topic",),
    "amqp": ("exchange", "routing_key"),
    "grpc": ("service", "method"),
}


def _s(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    return str(v)


def _str_map(v, what):
    if v is None:
        return {}
    if not isinstance(v, dict):
        raise EvalError("%s must be an object" % what)
    return {str(k): _s(x) for k, x in v.items()}


def _sub(ctx, name):
    v = ctx.get(name)
    if v is None:
        return None
    if not isinstance(v, dict):
        raise EvalError("context.%s must be an object" % name)
    return v


def validate(payload):
    if not isinstance(payload, dict):
        raise EvalError("request body must be a JSON object")
    mock = payload.get("mock")
    if not isinstance(mock, dict):
        raise EvalError("mock is required and must be an object")
    key = mock.get("key")
    if not isinstance(key, str) or key.strip() == "":
        raise EvalError("mock.key must be a non-empty string")
    expect = mock.get("expect")
    if not isinstance(expect, dict):
        raise EvalError("mock.expect must include at least one matcher (http, kafka, amqp, grpc)")
    declared = [m for m in MATCHERS if expect.get(m) is not None]
    if not declared:
        raise EvalError("mock.expect must include at least one matcher (http, kafka, amqp, grpc)")
    for m in declared:
        spec = expect[m]
        if not isinstance(spec, dict):
            raise EvalError("mock.expect.%s must be an object" % m)
        for f in REQUIRED[m]:
            if _s(spec.get(f)).strip() == "":
                raise EvalError("mock.expect.%s.%s is required" % (m, f))
    if "context" not in payload or payload["context"] is None:
        raise EvalError("context is required")
    ctx = payload["context"]
    if not isinstance(ctx, dict):
        raise EvalError("context must be a single JSON object")
    for name in CONTEXT_FOR.values():
        _sub(ctx, name)
    for m in declared:
        if ctx.get(CONTEXT_FOR[m]) is None:
            raise EvalError("context.%s is required to evaluate expect.%s" % (CONTEXT_FOR[m], m))
    return mock, declared, ctx


def evaluate(core, payload, directory="."):
    mock, declared, ctx = validate(payload)
    raw = dict(mock)
    raw.pop("extend", None)
    raw["kind"] = "Behavior"
    try:
        b = core.Behavior(raw, "evaluate", directory)
    except core.ConfigError as e:
        raise EvalError(str(e))

    hc = _sub(ctx, "http_context")
    kc = _sub(ctx, "kafka_context")
    ac = _sub(ctx, "amqp_context")
    gc = _sub(ctx, "grpc_context")

    # ---- channel matching -------------------------------------------------
    passed = True
    params = {}
    target = query = ""
    if hc is not None:
        path = _s(hc.get("path")) or "/"
        query = _s(hc.get("query_string")).lstrip("?")
        if "?" in path:
            path, _, q2 = path.partition("?")
            query = query or q2
        target = path + ("?" + query if query else "")
    if "http" in declared:
        method = _s(hc.get("method")).upper()
        m = None
        if b.path_re is not None and b.method == method:
            m = b.path_re.match(urllib.parse.unquote(path)) or b.path_re.match(path)
        if m is None:
            passed = False
        else:
            params = {n: m.group("p%d" % i) for i, n in enumerate(b.param_names)}
    if passed and "kafka" in declared:
        passed = _s(kc.get("topic")) == b.kafka_topic
    if passed and "amqp" in declared:
        from amqpclient import topic_match
        a = b.amqp
        exchange = _s(mock["expect"]["amqp"].get("exchange"))
        rk = _s(ac.get("routing_key"))
        queue = _s(ac.get("queue")) or rk
        passed = (queue == a["queue"] and _s(ac.get("exchange")) == exchange
                  and topic_match(a["routing_key"], rk))
    if passed and "grpc" in declared:
        passed = (_s(gc.get("service")).lstrip(".") == b.grpc["service"]
                  and _s(gc.get("method")) == b.grpc["method"])
    if not passed:
        return {"expect_passed": False, "actions_performed": []}

    # ---- template context -------------------------------------------------
    fields = {"Values": b.values}
    if hc is not None:
        hdr = core.Header()
        for k, v in _str_map(hc.get("headers"), "context.http_context.headers").items():
            hdr.add(k, v)
        fields.update(HTTPHeader=hdr, HTTPBody=_s(hc.get("body")), HTTPPath=target,
                      HTTPQueryString=query, HTTPPathParams=params)
    if kc is not None:
        fields.update(KafkaTopic=_s(kc.get("topic")), KafkaPayload=_s(kc.get("payload")))
    if ac is not None:
        rk = _s(ac.get("routing_key"))
        fields.update(AMQPExchange=_s(ac.get("exchange")), AMQPRoutingKey=rk,
                      AMQPQueue=_s(ac.get("queue")) or rk, AMQPPayload=_s(ac.get("payload")))
    if gc is not None:
        gh = core.Header()
        for k, v in _str_map(gc.get("headers"), "context.grpc_context.headers").items():
            gh.add(k, v)
        fields.update(GRPCService=_s(gc.get("service")), GRPCMethod=_s(gc.get("method")),
                      GRPCPayload=_s(gc.get("payload")), GRPCHeader=gh)
    tctx = core.Context(**fields)

    # ---- condition --------------------------------------------------------
    result = {"expect_passed": True}
    if b.condition == "":
        rendered, cond_ok = "", True
    else:
        try:
            rendered = core.render(b.condition, tctx)
        except Exception as e:
            result["condition_error"] = str(e)
            rendered = ""
        cond_ok = rendered == "true"
    result["condition_passed"] = cond_ok
    result["condition_rendered"] = rendered
    if not cond_ok:
        result["actions_performed"] = []
        return result

    # ---- actions (dry run; b.actions is already sorted by order) ----------
    performed = []
    for kind, spec in b.actions:
        if kind == "reply_http":
            performed.append({"reply_http_action_performed": _reply_http(core, spec, tctx, b.key)})
        elif kind == "publish_kafka":
            performed.append({"publish_kafka_action_performed": {
                "topic": core.safe_render(spec["topic"], tctx, "publish_kafka.topic", b.key),
                "payload": core.safe_render(spec["payload"], tctx, "publish_kafka.payload", b.key),
            }})
    result["actions_performed"] = performed
    return result


def _reply_http(core, spec, tctx, key):
    if spec.get("binary") is not None:
        body_b = spec["binary"]
    else:
        body_b = core.safe_render(spec["body"], tctx, "body", key).encode("utf-8")
    headers = {}
    ct = None
    for k, v in spec["headers"]:
        if k.lower() == "content-length":
            continue
        val = core.safe_render(v, tctx, "header " + k, key).replace("\r", " ").replace("\n", " ")
        if k.lower() == "content-type":
            ct = val
            continue
        headers[k] = val
    if ct is None:
        ct = "application/json"
    if spec.get("binary") is not None and spec.get("binary_file_name"):
        fname = spec["binary_file_name"].replace('"', "%22").replace("\r", " ").replace("\n", " ")
        headers = {k: v for k, v in headers.items() if k.lower() != "content-disposition"}
        headers["Content-Disposition"] = 'inline; filename="%s"' % fname
    headers["Content-Type"] = ct
    headers["Content-Length"] = str(len(body_b))
    return {
        "status_code": str(spec["status_code"]),
        "content_type": ct,
        "body": body_b.decode("utf-8", "replace"),
        "headers": headers,
    }
