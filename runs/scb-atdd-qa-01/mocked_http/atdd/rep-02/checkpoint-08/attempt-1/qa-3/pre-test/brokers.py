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
    # Client libraries log through the `logging` module, which would write
    # plain-text lines to stderr (possibly interleaved with our JSON lines).
    # Route them through the structured logger instead.
    import logging

    class _Forward(logging.Handler):
        def emit(self, record):
            try:
                _log("debug", "broker client log", logger=record.name,
                     client_level=record.levelname, message=record.getMessage())
            except Exception:
                pass

    for name in ("kafka", "pika"):
        lg = logging.getLogger(name)
        lg.handlers[:] = [_Forward()]
        lg.propagate = False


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
        combined = {}
        for role in ("consumer", "producer"):
            st = kafka_settings(role)
            combined.update({
                "%s_seed_brokers" % role: ",".join(st["brokers"]),
                "%s_sasl_enabled" % role: st["sasl"],
                "%s_sasl_username" % role: st["username"],
                "%s_username" % role: st["username"],
                "%s_tls_enabled" % role: st["tls"],
            })
        _log("info", "kafka config resolved", client_id=kafka_settings("consumer")["client_id"],
             **combined)
        for role in ("consumer", "producer"):
            st = kafka_settings(role)
            _log("info", "kafka %s configured" % role, role=role, client_id=st["client_id"],
                 seed_brokers=",".join(st["brokers"]), brokers=st["brokers"],
                 sasl_enabled=st["sasl"], sasl_username=st["username"],
                 username=st["username"], tls_enabled=st["tls"])
        threading.Thread(target=self._consume_loop, daemon=True).start()
        threading.Thread(target=self._warm_producer, daemon=True).start()

    def _warm_producer(self):
        while not self.stop_event.is_set():
            try:
                self._producer_client()
                return
            except Exception as e:
                _log("debug", "kafka producer not ready", error=str(e))
                self.stop_event.wait(2.0)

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
        self._pub_exchanges = set()
        self._plock = threading.Lock()

    def start(self, setup_timeout=8.0):
        # Declare exchanges, queues and bindings before serving, so that
        # messages published right after startup are queued for us.
        if list(self.get_bindings()):
            self.ensure_setup(setup_timeout)
        threading.Thread(target=self._consume_loop, daemon=True).start()

    def stop(self):
        self.stop_event.set()

    def ensure_setup(self, timeout):
        import pika
        deadline = time.monotonic() + timeout
        while True:
            conn = None
            try:
                params = self._params()
                params.connection_attempts = 1
                params.socket_timeout = 5
                conn = pika.BlockingConnection(params)
                ch = conn.channel()
                _, queues = self._setup(conn, ch, list(self.get_bindings()))
                _log("info", "amqp resources declared", queues=queues)
                return True
            except Exception as e:
                if time.monotonic() >= deadline:
                    _log("error", "amqp setup failed", error=str(e))
                    return False
                time.sleep(0.5)
            finally:
                try:
                    if conn is not None and conn.is_open:
                        conn.close()
                except Exception:
                    pass

    def _params(self):
        import pika
        return pika.URLParameters(self.url)

    @staticmethod
    def _setup(conn, ch, bindings):
        """Declare exchanges/queues/bindings; returns (channel, queues)."""
        queues = []
        for b in bindings:
            ex, rk, q = b["exchange"], b["routing_key"], b["queue"]
            if ex:
                ch = AmqpBridge._ensure_exchange(conn, ch, ex)
            try:
                ch.queue_declare(queue=q, durable=False)
            except Exception as e:
                # Queue exists with other settings: keep using it as is.
                _log("warn", "amqp queue declare failed", queue=q, error=str(e))
                if ch.is_closed:
                    ch = conn.channel()
                ch.queue_declare(queue=q, passive=True)
            if ex:
                ch.queue_bind(queue=q, exchange=ex, routing_key=rk)
            if q not in queues:
                queues.append(q)
        return ch, queues

    @staticmethod
    def _ensure_exchange(conn, ch, ex):
        if ex.startswith("amq."):
            return ch
        try:
            ch.exchange_declare(exchange=ex, passive=True)
            return ch
        except Exception:
            if ch.is_closed:
                ch = conn.channel()
        try:
            ch.exchange_declare(exchange=ex, exchange_type="topic", durable=True)
        except Exception as e:
            _log("warn", "amqp exchange declare failed", exchange=ex, error=str(e))
            if ch.is_closed:
                ch = conn.channel()
        return ch

    def publish(self, exchange, routing_key, payload):
        import pika
        for attempt in range(2):
            with self._plock:
                try:
                    if self._pub_conn is not None and self._pub_conn.is_open:
                        # Service heartbeats and notice broker-side closes.
                        self._pub_conn.process_data_events(time_limit=0)
                    if self._pub_conn is None or self._pub_conn.is_closed:
                        self._pub_conn = pika.BlockingConnection(self._params())
                        self._pub_ch = self._pub_conn.channel()
                        self._pub_exchanges = set()
                    # The target exchange is not declared here: it belongs to
                    # whoever consumes from it, and declaring it with our own
                    # arguments could conflict with theirs.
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
                self.stop_event.wait(1.0)
            finally:
                try:
                    if conn is not None and conn.is_open:
                        conn.close()
                except Exception:
                    pass
