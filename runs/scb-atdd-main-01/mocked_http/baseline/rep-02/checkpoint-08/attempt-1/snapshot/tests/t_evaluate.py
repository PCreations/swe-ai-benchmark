import sys, json; sys.path.insert(0, sys.argv[1])
import hmock
def ev(o):
    print(hmock.evaluate_request(json.dumps(o).encode()))
mock = {"key": "k1", "expect": {"http": {"method": "POST", "path": "/u/:id"},
        "condition": '{{ .HTTPHeader.Get "X-A" | eq "1" }}'},
        "actions": [{"order": 2, "publish_kafka": {"topic": "t", "payload": "id={{.HTTPContext.Param \"id\"}} {{ redisDo \"SET\" \"a\" \"b\" }}"}},
                    {"order": 1, "reply_http": {"status_code": 201, "body": '{"b": "{{.HTTPBody}}", "q": "{{.HTTPQueryString}}"}', "headers": {"x-y": "z"}}},
                    {"sleep": {"duration": "10s"}}, {"send_http": {"url": "http://nowhere", "method": "GET"}}]}
ctx = {"http_context": {"method": "post", "path": "/u/7", "body": "hello", "headers": {"x-a": "1"}, "query_string": "a=b"}}
ev({"mock": mock, "context": ctx})
ctx2 = dict(ctx); ctx2["http_context"] = dict(ctx["http_context"], headers={"x-a": "2"})
ev({"mock": mock, "context": ctx2})
ev({"mock": mock, "context": {"http_context": dict(ctx["http_context"], path="/v/7")}})
ev({"mock": mock, "context": {"kafka_context": {"topic": "t"}}})
ev({"mock": mock, "context": [ctx]})
ev({"mock": dict(mock, key=""), "context": ctx})
ev({"mock": {"key": "a", "expect": {"amqp": {"exchange": "e"}}}, "context": {"amqp_context": {}}})
ev({"mock": {"key": "a", "expect": {"amqp": {"exchange": "e", "routing_key": "r"}}, "actions": [{"publish_kafka": {"topic": "o", "payload": "{{.AMQPPayload}}{{.KafkaPayload}}"}}]},
    "context": {"amqp_context": {"exchange": "e", "routing_key": "r", "payload": "P"}, "kafka_context": {"topic": "zz", "payload": "K"}}})
ev({"mock": {"key": "g", "expect": {"grpc": {"service": "a.S", "method": "M"}, "condition": '{{ .GRPCPayload | jsonPath "n" }}'}, "actions": [{"reply_grpc": {"payload": "{}"}}]},
    "context": {"grpc_context": {"service": "a.S", "method": "M", "payload": '{"n": "x"}', "headers": {"k": "v"}}}})
ev({"mock": {"key": "g", "expect": {"kafka": {"topic": "t"}}, "actions": [{"reply_http": {"body": "{{.KafkaPayload}}", "headers": {"Content-Type": "text/plain"}}}]},
    "context": {"kafka_context": {"topic": "t", "payload": "héllo"}}})
print(hmock.redis_do("GET", "a"))
