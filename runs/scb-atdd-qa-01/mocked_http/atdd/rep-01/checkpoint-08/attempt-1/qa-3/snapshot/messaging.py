"""Kafka and AMQP message handling (expect.kafka / expect.amqp, publish_*).

Broker client libraries are imported lazily so that the HTTP mock works
even when Kafka/AMQP are disabled or the libraries are unavailable.
"""
import os
import threading
import time

RETRY_DELAY = 2.0
POLL_SECONDS = 1.0

_state = {"log": None, "render": None, "run_actions": None, "registry": None,
          "kafka": None, "amqp": None}


def _env(name, default=""):
    v = os.environ.get(name)
    return default if v is None else v


def _env_bool(v):
    return str(v).strip().lower() in ("true", "1", "yes", "on", "t", "y")


def _log():
    return _state["log"]


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

def kafka_config(role):
    """Resolve the configuration of the Kafka 'producer' or 'consumer'."""
    r = role.upper()

    def pick(specific, shared, default=""):
        v = os.environ.get(specific)
        if v is not None and v.strip() != "":
            return v
        return _env(shared, default)

    brokers = pick("HM_KAFKA_%s_SEED_BROKERS" % r, "HM_KAFKA_SEED_BROKERS", "kafka:9092")
    if not brokers.strip():
        brokers = "kafka:9092"
    username = pick("HM_KAFKA_SASL_%s_USERNAME" % r, "HM_KAFKA_SASL_USERNAME")
    password = pick("HM_KAFKA_SASL_%s_PASSWORD" % r, "HM_KAFKA_SASL_PASSWORD")
    tls = _env_bool(pick("HM_KAFKA_TLS_%s_ENABLED" % r, "HM_KAFKA_TLS_ENABLED", "false"))
    sasl = username != "" and password != ""
    return {
        "brokers": [b.strip() for b in brokers.split(",") if b.strip()],
        "client_id": _env("HM_KAFKA_CLIENT_ID", "hmock") or "hmock",
        "sasl": sasl,
        "username": username,
        "password": password,
        "tls": tls,
    }


def _kafka_kwargs(cfg):
    kw = {"bootstrap_servers": cfg["brokers"], "client_id": cfg["client_id"]}
    if cfg["sasl"]:
        kw["security_protocol"] = "SASL_SSL" if cfg["tls"] else "SASL_PLAINTEXT"
        kw["sasl_mechanism"] = "PLAIN"
        kw["sasl_plain_username"] = cfg["username"]
        kw["sasl_plain_password"] = cfg["password"]
    elif cfg["tls"]:
        kw["security_protocol"] = "SSL"
    return kw


# ---------------------------------------------------------------------------
# Dispatch of consumed messages
# ---------------------------------------------------------------------------

def _behaviors():
    reg = _state["registry"]
    if reg is None:
        return []
    return list(getattr(reg, "behaviors", None) or [])


def _dispatch(selector, extra):
    """Run every matching behavior, in loaded order."""
    render = _state["render"]
    for b in _behaviors():
        if not selector(b):
            continue
        ctx = {"Values": b.values}
        ctx.update(extra)
        if b.condition.strip():
            try:
                out = render(b.condition, ctx)
            except Exception as e:  # noqa: BLE001
                _log().debug("condition render failed", key=b.key, error=str(e))
                continue
            if out.strip() != "true":
                continue
        try:
            _state["run_actions"](b, ctx)
        except Exception as e:  # noqa: BLE001
            _log().error("message actions failed", key=b.key, error=str(e))


def dispatch_kafka(topic, payload):
    _log().info("kafka message", kafka_topic=topic, kafka_payload=payload)
    _dispatch(lambda b: getattr(b, "kafka_topic", "") and b.kafka_topic == topic,
              {"KafkaTopic": topic, "KafkaPayload": payload})


def dispatch_amqp(exchange, routing_key, queue, payload):
    _log().info("amqp message", amqp_exchange=exchange, amqp_routing_key=routing_key,
                amqp_queue=queue, amqp_payload=payload)
    _dispatch(lambda b: getattr(b, "amqp", None) is not None and b.amqp["queue"] == queue,
              {"AMQPExchange": exchange, "AMQPRoutingKey": routing_key,
               "AMQPQueue": queue, "AMQPPayload": payload})


# ---------------------------------------------------------------------------
# Kafka
# ---------------------------------------------------------------------------

class KafkaClient:
    def __init__(self):
        self.producer_cfg = kafka_config("producer")
        self.consumer_cfg = kafka_config("consumer")
        self._producer = None
        self._lock = threading.Lock()
        self._stop = threading.Event()

    def topics(self):
        return sorted({b.kafka_topic for b in _behaviors() if getattr(b, "kafka_topic", "")})

    def _new_producer(self):
        from kafka import KafkaProducer
        return KafkaProducer(max_block_ms=10000, request_timeout_ms=10000,
                             **_kafka_kwargs(self.producer_cfg))

    def connect_producer(self):
        """Eagerly connect the producer so the broker sees it at startup."""
        with self._lock:
            if self._producer is None:
                try:
                    self._producer = self._new_producer()
                except Exception as e:  # noqa: BLE001
                    _log().warn("kafka producer not connected yet", error=str(e))

    def publish(self, topic, payload):
        with self._lock:
            try:
                if self._producer is None:
                    self._producer = self._new_producer()
                fut = self._producer.send(topic, payload.encode("utf-8"))
                self._producer.flush(timeout=10)
                fut.get(timeout=10)
            except Exception:
                p, self._producer = self._producer, None
                if p is not None:
                    try:
                        p.close(timeout=1)
                    except Exception:  # noqa: BLE001
                        pass
                raise

    def consume_forever(self):
        log = _log()
        while not self._stop.is_set():
            consumer = None
            try:
                from kafka import KafkaConsumer
                # The consumer connects to its seed brokers (with its own
                # credentials) at startup, then follows the topics
                # referenced by the loaded mocks.
                consumer = KafkaConsumer(auto_offset_reset="latest", enable_auto_commit=False,
                                         **_kafka_kwargs(self.consumer_cfg))
                log.info("kafka consumer connected", brokers=self.consumer_cfg["brokers"])
                topics = []
                while not self._stop.is_set():
                    current = self.topics()
                    if current != topics:
                        topics = current
                        if topics:
                            consumer.subscribe(topics)
                            log.info("kafka consumer subscribed", topics=topics)
                        else:
                            consumer.unsubscribe()
                    if not topics:
                        # Keep the client's broker connection alive (and
                        # authenticated) while no topic is referenced yet.
                        try:
                            consumer._client.poll(timeout_ms=int(POLL_SECONDS * 1000))
                        except AttributeError:
                            pass
                        time.sleep(0.2)
                        continue
                    records = consumer.poll(timeout_ms=int(POLL_SECONDS * 1000))
                    for _tp, msgs in records.items():
                        for m in msgs:
                            value = m.value or b""
                            dispatch_kafka(m.topic, value.decode("utf-8", "replace"))
            except Exception as e:  # noqa: BLE001
                log.error("kafka consumer error, retrying", error=str(e))
                time.sleep(RETRY_DELAY)
            finally:
                if consumer is not None:
                    try:
                        consumer.close(autocommit=False)
                    except Exception:  # noqa: BLE001
                        pass


# ---------------------------------------------------------------------------
# AMQP
# ---------------------------------------------------------------------------

class AMQPClient:
    def __init__(self):
        self.url = _env("HM_AMQP_URL", "amqp://guest:guest@rabbitmq:5672") \
            or "amqp://guest:guest@rabbitmq:5672"
        self._pub_conn = None
        self._pub_chan = None
        self._lock = threading.Lock()
        self._stop = threading.Event()

    def _connect(self):
        import pika
        return pika.BlockingConnection(pika.URLParameters(self.url))

    def bindings(self):
        out = []
        for b in _behaviors():
            a = getattr(b, "amqp", None)
            if a is None:
                continue
            t = (a["exchange"], a["routing_key"], a["queue"])
            if t not in out:
                out.append(t)
        return out

    @staticmethod
    def setup(channel, bindings):
        for exchange, routing_key, queue in bindings:
            if exchange:
                channel.exchange_declare(exchange=exchange, exchange_type="topic", durable=True)
            if queue:
                channel.queue_declare(queue=queue, durable=True)
                if exchange:
                    channel.queue_bind(queue=queue, exchange=exchange, routing_key=routing_key)

    def publish(self, exchange, routing_key, payload):
        with self._lock:
            for attempt in (1, 2):
                try:
                    if self._pub_conn is None or self._pub_conn.is_closed:
                        self._pub_conn = self._connect()
                        self._pub_chan = self._pub_conn.channel()
                    self._pub_chan.basic_publish(exchange=exchange, routing_key=routing_key,
                                                 body=payload.encode("utf-8"))
                    return
                except Exception:
                    try:
                        if self._pub_conn is not None:
                            self._pub_conn.close()
                    except Exception:  # noqa: BLE001
                        pass
                    self._pub_conn = self._pub_chan = None
                    if attempt == 2:
                        raise

    def consume_forever(self):
        log = _log()
        while not self._stop.is_set():
            conn = None
            try:
                conn = self._connect()
                channel = conn.channel()
                consumed = set()
                bindings = []
                while not self._stop.is_set():
                    current = self.bindings()
                    if current != bindings:
                        self.setup(channel, current)
                        bindings = current
                        log.info("amqp resources ready", bindings=[list(b) for b in bindings])
                    for _ex, _rk, queue in bindings:
                        if queue and queue not in consumed:
                            channel.basic_consume(queue=queue, on_message_callback=self._callback(queue),
                                                  auto_ack=True)
                            consumed.add(queue)
                    conn.process_data_events(time_limit=POLL_SECONDS)
            except Exception as e:  # noqa: BLE001
                log.error("amqp consumer error, reconnecting", error=str(e))
                time.sleep(RETRY_DELAY)
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:  # noqa: BLE001
                        pass

    @staticmethod
    def _callback(queue):
        def on_message(channel, method, properties, body):
            dispatch_amqp(method.exchange or "", method.routing_key or "", queue,
                          (body or b"").decode("utf-8", "replace"))
        return on_message


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def start(registry, log, render, run_actions):
    _state.update(registry=registry, log=log, render=render, run_actions=run_actions)
    if _env_bool(_env("HM_KAFKA_ENABLED", "false")):
        k = KafkaClient()
        _state["kafka"] = k
        threading.Thread(target=k.consume_forever, daemon=True, name="hmock-kafka").start()
        log.info("kafka enabled", producer_brokers=k.producer_cfg["brokers"],
                 consumer_brokers=k.consumer_cfg["brokers"],
                 producer_sasl=k.producer_cfg["sasl"], consumer_sasl=k.consumer_cfg["sasl"],
                 producer_sasl_username=k.producer_cfg["username"],
                 consumer_sasl_username=k.consumer_cfg["username"])
    if _env_bool(_env("HM_AMQP_ENABLED", "false")):
        a = AMQPClient()
        _state["amqp"] = a
        threading.Thread(target=a.consume_forever, daemon=True, name="hmock-amqp").start()
        log.info("amqp enabled")


def publish(kind, key, spec, ctx, render):
    log = _state["log"]
    try:
        payload = render(spec["payload"], ctx)
        if kind == "publish_kafka":
            topic = render(spec["topic"], ctx).strip()
        else:
            exchange = render(spec["exchange"], ctx).strip()
            routing_key = render(spec["routing_key"], ctx).strip()
    except Exception as e:  # noqa: BLE001
        if log:
            log.error("%s render failed" % kind, key=key, error=str(e))
        return
    if kind == "publish_kafka":
        target = {"kafka_topic": topic}
    else:
        target = {"amqp_exchange": exchange, "amqp_routing_key": routing_key}
    client = _state["kafka"] if kind == "publish_kafka" else _state["amqp"]
    if client is None:
        if log:
            log.warn("%s disabled, message not published"
                     % ("kafka" if kind == "publish_kafka" else "amqp"), key=key, **target)
        return
    # Broker I/O happens on a background worker (FIFO, so messages keep
    # their order): a slow or unreachable broker never delays the caller.
    _publish_queue().put((kind, key, client, target, payload))


_pq = {"queue": None}
_pq_lock = threading.Lock()


def _publish_queue():
    with _pq_lock:
        if _pq["queue"] is None:
            import queue
            _pq["queue"] = queue.Queue()
            threading.Thread(target=_publish_worker, args=(_pq["queue"],), daemon=True,
                             name="hmock-publisher").start()
        return _pq["queue"]


def _publish_worker(q):
    while True:
        kind, key, client, target, payload = q.get()
        log = _state["log"]
        try:
            if kind == "publish_kafka":
                client.publish(target["kafka_topic"], payload)
                log.info("publish_kafka", key=key, kafka_payload=payload, **target)
            else:
                client.publish(target["amqp_exchange"], target["amqp_routing_key"], payload)
                log.info("publish_amqp", key=key, amqp_payload=payload, **target)
        except Exception as e:  # noqa: BLE001
            if log:
                log.error("%s failed" % kind, key=key, error=str(e))
