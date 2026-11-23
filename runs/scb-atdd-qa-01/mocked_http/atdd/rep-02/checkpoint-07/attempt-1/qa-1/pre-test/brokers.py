"""Kafka and AMQP integration for hmock.

Client libraries (kafka-python, pika) are imported lazily, only when the
corresponding integration is enabled, so a disabled integration never needs
a broker nor the library.
"""
import os
import threading
import time

_log = lambda level, msg, **f: None  # noqa: E731


def set_logger(fn):
    global _log
    _log = fn


def _env(name):
    return os.environ.get(name)


def _env_bool_val(v, default):
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() in ("1", "true", "t", "yes", "y", "on")


def _pick(specific, shared, default=""):
    v = _env(specific)
    if v is not None and v.strip() != "":
        return v
    v = _env(shared)
    return default if v is None or v.strip() == "" else v


def kafka_settings(role):
    """Resolved settings for role 'producer' or 'consumer'."""
    brokers = _pick("HM_KAFKA_%s_SEED_BROKERS" % role.upper(), "HM_KAFKA_SEED_BROKERS",
                    "kafka:9092")
    user = _pick("HM_KAFKA_SASL_%s_USERNAME" % role.upper(), "HM_KAFKA_SASL_USERNAME")
    password = _pick("HM_KAFKA_SASL_%s_PASSWORD" % role.upper(), "HM_KAFKA_SASL_PASSWORD")
    tls_specific = _env("HM_KAFKA_TLS_%s_ENABLED" % role.upper())
    shared_tls = _env_bool_val(_env("HM_KAFKA_TLS_ENABLED"), False)
    tls = _env_bool_val(tls_specific, shared_tls)
    return {
        "brokers": [b.strip() for b in brokers.split(",") if b.strip()],
        "client_id": _env("HM_KAFKA_CLIENT_ID") or "hmock",
        "sasl": bool(user) and bool(password),
        "username": user,
        "password": password,
        "tls": tls,
    }


def _kafka_kwargs(s):
    kw = {"bootstrap_servers": s["brokers"], "client_id": s["client_id"]}
    if s["sasl"]:
        kw["security_protocol"] = "SASL_SSL" if s["tls"] else "SASL_PLAINTEXT"
        kw["sasl_mechanism"] = "PLAIN"
        kw["sasl_plain_username"] = s["username"]
        kw["sasl_plain_password"] = s["password"]
    elif s["tls"]:
        kw["security_protocol"] = "SSL"
    return kw


class KafkaBridge:
    def __init__(self, get_topics, on_message):
        self.get_topics = get_topics
        self.on_message = on_message
        self.stop_event = threading.Event()
        self._producer = None
        self._plock = threading.Lock()

    def start(self):
        threading.Thread(target=self._consume_loop, daemon=True).start()

    def stop(self):
        self.stop_event.set()

    def _producer_client(self):
        with self._plock:
            if self._producer is None:
                from kafka import KafkaProducer
                self._producer = KafkaProducer(**_kafka_kwargs(kafka_settings("producer")))
            return self._producer

    def publish(self, topic, payload):
        try:
            p = self._producer_client()
            p.send(topic, payload.encode("utf-8")).get(timeout=10)
            p.flush(timeout=10)
            _log("info", "kafka message published", topic=topic)
        except Exception as e:
            _log("error", "kafka publish failed", topic=topic, error=str(e))
            with self._plock:
                try:
                    if self._producer is not None:
                        self._producer.close(timeout=1)
                except Exception:
                    pass
                self._producer = None

    def _consume_loop(self):
        consumer = None
        subscribed = None
        while not self.stop_event.is_set():
            try:
                if consumer is None:
                    from kafka import KafkaConsumer
                    kw = _kafka_kwargs(kafka_settings("consumer"))
                    kw["group_id"] = None
                    kw["auto_offset_reset"] = "latest"
                    consumer = KafkaConsumer(**kw)
                    subscribed = None
                topics = sorted(set(self.get_topics()))
                if topics != subscribed:
                    if topics:
                        consumer.subscribe(topics=topics)
                    else:
                        consumer.unsubscribe()
                    subscribed = topics
                    _log("info", "kafka consumer subscribed", topics=topics)
                if not topics:
                    self.stop_event.wait(1.0)
                    continue
                batch = consumer.poll(timeout_ms=500)
                for _, records in batch.items():
                    for rec in records:
                        value = rec.value or b""
                        if isinstance(value, bytes):
                            value = value.decode("utf-8", "replace")
                        self.on_message(rec.topic, value)
            except Exception as e:
                _log("error", "kafka consumer error", error=str(e))
                try:
                    if consumer is not None:
                        consumer.close()
                except Exception:
                    pass
                consumer = None
                self.stop_event.wait(2.0)
        if consumer is not None:
            try:
                consumer.close()
            except Exception:
                pass


class AmqpBridge:
    def __init__(self, get_bindings, on_message):
        """get_bindings() -> list of dicts {exchange, routing_key, queue}."""
        self.url = os.environ.get("HM_AMQP_URL") or "amqp://guest:guest@rabbitmq:5672"
        self.get_bindings = get_bindings
        self.on_message = on_message
        self.stop_event = threading.Event()
        self._pub_conn = None
        self._pub_ch = None
        self._plock = threading.Lock()

    def start(self):
        threading.Thread(target=self._consume_loop, daemon=True).start()

    def stop(self):
        self.stop_event.set()

    def _params(self):
        import pika
        return pika.URLParameters(self.url)

    @staticmethod
    def _setup(conn, ch, bindings):
        """Declare exchanges/queues/bindings; returns (channel, queues)."""
        queues = []
        for b in bindings:
            ex, rk, q = b["exchange"], b["routing_key"], b["queue"]
            if ex and not ex.startswith("amq."):
                try:
                    ch.exchange_declare(exchange=ex, exchange_type="topic", durable=True)
                except Exception as e:
                    # Exchange exists with other settings: keep using it as is.
                    _log("warn", "amqp exchange declare failed", exchange=ex, error=str(e))
                    if ch.is_closed:
                        ch = conn.channel()
            ch.queue_declare(queue=q, durable=True)
            if ex:
                ch.queue_bind(queue=q, exchange=ex, routing_key=rk)
            if q not in queues:
                queues.append(q)
        return ch, queues

    def publish(self, exchange, routing_key, payload):
        import pika
        for attempt in range(2):
            with self._plock:
                try:
                    if self._pub_conn is None or self._pub_conn.is_closed:
                        self._pub_conn = pika.BlockingConnection(self._params())
                        self._pub_ch = self._pub_conn.channel()
                    self._pub_ch.basic_publish(exchange=exchange, routing_key=routing_key,
                                               body=payload.encode("utf-8"))
                    _log("info", "amqp message published", exchange=exchange,
                         routing_key=routing_key)
                    return
                except Exception as e:
                    try:
                        if self._pub_conn is not None:
                            self._pub_conn.close()
                    except Exception:
                        pass
                    self._pub_conn = None
                    if attempt == 1:
                        _log("error", "amqp publish failed", exchange=exchange,
                             routing_key=routing_key, error=str(e))

    def _consume_loop(self):
        import pika
        while not self.stop_event.is_set():
            conn = None
            try:
                conn = pika.BlockingConnection(self._params())
                ch = conn.channel()
                bindings = list(self.get_bindings())
                ch, queues = self._setup(conn, ch, bindings)
                current = sorted((b["exchange"], b["routing_key"], b["queue"]) for b in bindings)

                for q in queues:
                    def make(qname):
                        def callback(channel, method, props, body):
                            try:
                                self.on_message(method.exchange or "", method.routing_key or "",
                                                qname, (body or b"").decode("utf-8", "replace"))
                            finally:
                                channel.basic_ack(delivery_tag=method.delivery_tag)
                        return callback
                    ch.basic_consume(queue=q, on_message_callback=make(q))
                _log("info", "amqp consumer started", queues=queues)
                while not self.stop_event.is_set():
                    conn.process_data_events(time_limit=0.5)
                    new = sorted((b["exchange"], b["routing_key"], b["queue"])
                                 for b in self.get_bindings())
                    if new != current:
                        break  # mocks changed: reconnect and set up again
            except Exception as e:
                _log("error", "amqp consumer error, reconnecting", error=str(e))
                self.stop_event.wait(2.0)
            finally:
                try:
                    if conn is not None and conn.is_open:
                        conn.close()
                except Exception:
                    pass
