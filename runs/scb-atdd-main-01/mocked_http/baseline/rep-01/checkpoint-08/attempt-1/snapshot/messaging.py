"""Kafka and AMQP consume/publish support for hmock."""
import os
import ssl
import threading
import time

_log = None


def _l(level, msg, **fields):
    if _log is not None:
        _log(level, msg, **fields)


def _env(name, default=""):
    v = os.environ.get(name)
    return default if v is None else v


def _is_set(name):
    v = os.environ.get(name)
    return v is not None and v.strip() != ""


def _bool(v, default=False):
    if v is None or v.strip() == "":
        return default
    return v.strip().lower() in ("1", "true", "t", "yes", "y", "on")


# ---------------------------------------------------------------------------
# Kafka
# ---------------------------------------------------------------------------

def kafka_side_config(side):
    """Resolve config for side in ('producer', 'consumer')."""
    up = side.upper()
    brokers = _env("HM_KAFKA_%s_SEED_BROKERS" % up) if _is_set("HM_KAFKA_%s_SEED_BROKERS" % up) \
        else _env("HM_KAFKA_SEED_BROKERS", "kafka:9092")
    if not brokers.strip():
        brokers = "kafka:9092"
    user = _env("HM_KAFKA_SASL_%s_USERNAME" % up) if _is_set("HM_KAFKA_SASL_%s_USERNAME" % up) \
        else _env("HM_KAFKA_SASL_USERNAME")
    pw = _env("HM_KAFKA_SASL_%s_PASSWORD" % up) if _is_set("HM_KAFKA_SASL_%s_PASSWORD" % up) \
        else _env("HM_KAFKA_SASL_PASSWORD")
    if _is_set("HM_KAFKA_TLS_%s_ENABLED" % up):
        tls = _bool(_env("HM_KAFKA_TLS_%s_ENABLED" % up))
    else:
        tls = _bool(_env("HM_KAFKA_TLS_ENABLED"), False)
    return {
        "brokers": [b.strip() for b in brokers.split(",") if b.strip()],
        "client_id": _env("HM_KAFKA_CLIENT_ID", "hmock") or "hmock",
        "sasl": user != "" and pw != "",
        "username": user,
        "password": pw,
        "tls": tls,
    }


def _kafka_kwargs(cfg):
    kw = {"bootstrap_servers": cfg["brokers"], "client_id": cfg["client_id"],
          "bootstrap_timeout_ms": 10000}
    if cfg["sasl"]:
        kw["security_protocol"] = "SASL_SSL" if cfg["tls"] else "SASL_PLAINTEXT"
        kw["sasl_mechanism"] = "PLAIN"
        kw["sasl_plain_username"] = cfg["username"]
        kw["sasl_plain_password"] = cfg["password"]
    elif cfg["tls"]:
        kw["security_protocol"] = "SSL"
    if cfg["tls"]:
        kw["ssl_context"] = ssl.create_default_context()
    return kw


class KafkaBus(object):
    def __init__(self, dispatch):
        self.dispatch = dispatch
        self.pcfg = kafka_side_config("producer")
        self.ccfg = kafka_side_config("consumer")
        self.topics = []
        self.lock = threading.Lock()
        self.plock = threading.Lock()
        self.producer = None
        self.started = False
        for side, cfg in (("producer", self.pcfg), ("consumer", self.ccfg)):
            _l("info", "kafka %s config" % side, brokers=",".join(cfg["brokers"]),
               client_id=cfg["client_id"], sasl_enabled=cfg["sasl"], tls_enabled=cfg["tls"])

    def set_topics(self, topics):
        with self.lock:
            self.topics = list(topics)
        if not self.started:
            self.started = True
            threading.Thread(target=self._consume_loop, daemon=True).start()

    # -- consuming ---------------------------------------------------------
    def _consume_loop(self):
        while True:
            consumer = None
            try:
                from kafka import KafkaConsumer
                consumer = KafkaConsumer(enable_auto_commit=False, group_id=None,
                                         auto_offset_reset="earliest",
                                         allow_auto_create_topics=True,
                                         metadata_max_age_ms=5000,
                                         **_kafka_kwargs(self.ccfg))
                _l("info", "kafka consumer connected", brokers=",".join(self.ccfg["brokers"]))
                self._run(consumer)
            except Exception as e:
                _l("error", "kafka consumer error, retrying", err=str(e))
            finally:
                if consumer is not None:
                    try:
                        consumer.close()
                    except Exception:
                        pass
            time.sleep(1.0)

    def _run(self, consumer):
        from kafka import TopicPartition
        assigned = {}  # TopicPartition -> True
        seen_topics = {}  # topic -> True once its first scan was done
        last_scan = 0.0
        while True:
            now = time.time()
            if now - last_scan >= 0.5:
                last_scan = now
                with self.lock:
                    want = list(self.topics)
                new_parts = []
                at_end = []
                for t in want:
                    try:
                        parts = consumer.partitions_for_topic(t)
                    except Exception as e:
                        _l("debug", "kafka metadata lookup failed", topic=t, err=str(e))
                        parts = None
                    first = t not in seen_topics
                    seen_topics[t] = True
                    for p in sorted(parts or []):
                        tp = TopicPartition(t, p)
                        if tp not in assigned:
                            new_parts.append(tp)
                            if first:
                                at_end.append(tp)
                wanted = set(want)
                removed = [tp for tp in assigned if tp.topic not in wanted]
                for t in list(seen_topics):
                    if t not in wanted:
                        del seen_topics[t]
                if new_parts or removed:
                    for tp in removed:
                        del assigned[tp]
                    prev = set(assigned)
                    for tp in new_parts:
                        assigned[tp] = True
                    positions = {}
                    for tp in prev:
                        try:
                            positions[tp] = consumer.position(tp)
                        except Exception:
                            pass
                    consumer.assign(list(assigned))
                    for tp, off in positions.items():
                        if off is not None:
                            consumer.seek(tp, off)
                    begin = [tp for tp in new_parts if tp not in at_end]
                    if at_end:
                        consumer.seek_to_end(*at_end)
                        for tp in at_end:
                            consumer.position(tp)  # resolve now, not lazily
                    if begin:
                        consumer.seek_to_beginning(*begin)
                    _l("info", "kafka consumer assigned", topics=sorted(set(tp.topic for tp in assigned)))
            if not assigned:
                time.sleep(0.2)
                continue
            records = consumer.poll(timeout_ms=200)
            for _tp, msgs in records.items():
                for msg in msgs:
                    payload = msg.value.decode("utf-8", "replace") if msg.value is not None else ""
                    try:
                        self.dispatch(msg.topic, payload)
                    except Exception as e:
                        _l("error", "kafka message handling failed", topic=msg.topic, err=str(e))

    # -- publishing --------------------------------------------------------
    def _get_producer(self):
        if self.producer is None:
            from kafka import KafkaProducer
            self.producer = KafkaProducer(acks="all", retries=5, max_block_ms=10000, **_kafka_kwargs(self.pcfg))
        return self.producer

    def publish(self, topic, payload):
        data = payload.encode("utf-8")
        with self.plock:
            last = None
            for _ in range(2):
                fresh = self.producer is None
                try:
                    p = self._get_producer()
                    p.send(topic, value=data).get(timeout=30)
                    return
                except Exception as e:
                    last = e
                    try:
                        if self.producer is not None:
                            self.producer.close(timeout=1)
                    except Exception:
                        pass
                    self.producer = None
                    if fresh:
                        break
            raise last


# ---------------------------------------------------------------------------
# AMQP
# ---------------------------------------------------------------------------

class AMQPBus(object):
    def __init__(self, dispatch):
        self.dispatch = dispatch
        self.url = _env("HM_AMQP_URL", "amqp://guest:guest@rabbitmq:5672") or \
            "amqp://guest:guest@rabbitmq:5672"
        self.specs = []  # list of (exchange, routing_key, queue)
        self.gen = 0
        self.lock = threading.Lock()
        self.plock = threading.Lock()
        self.pconn = None
        self.pch = None
        self.started = False

    def _params(self):
        import pika
        p = pika.URLParameters(self.url)
        p.heartbeat = 30
        p.blocked_connection_timeout = 30
        p.connection_attempts = 1
        return p

    def set_specs(self, specs):
        specs = list(specs)
        with self.lock:
            if specs != self.specs:
                self.specs = specs
                self.gen += 1
        if not self.started:
            self.started = True
            threading.Thread(target=self._consume_loop, daemon=True).start()

    @staticmethod
    def _ensure_exchange(conn, ch, name):
        import pika
        if name == "" or name.startswith("amq."):
            return ch
        try:
            ch.exchange_declare(exchange=name, passive=True)
            return ch
        except pika.exceptions.ChannelClosedByBroker:
            ch = conn.channel()
        ch.exchange_declare(exchange=name, exchange_type="topic", durable=True)
        return ch

    @staticmethod
    def _ensure_queue(conn, ch, name):
        import pika
        try:
            ch.queue_declare(queue=name, passive=True)
            return ch
        except pika.exceptions.ChannelClosedByBroker:
            ch = conn.channel()
        ch.queue_declare(queue=name, durable=True)
        return ch

    def _setup(self, conn, specs):
        ch = conn.channel()
        queues = []
        for ex, rk, q in specs:
            try:
                ch = self._ensure_exchange(conn, ch, ex)
                ch = self._ensure_queue(conn, ch, q)
                if ex != "":
                    ch.queue_bind(queue=q, exchange=ex, routing_key=rk)
            except Exception as e:
                if not conn.is_open:
                    raise
                _l("error", "amqp setup failed", exchange=ex, routing_key=rk, queue=q, err=str(e))
                if not ch.is_open:
                    ch = conn.channel()
                continue
            if q not in queues:
                queues.append(q)
        return ch, queues

    def _consume_loop(self):
        import pika
        while True:
            conn = None
            try:
                with self.lock:
                    specs = list(self.specs)
                    gen = self.gen
                conn = pika.BlockingConnection(self._params())
                ch, queues = self._setup(conn, specs)
                ch.basic_qos(prefetch_count=100)
                for q in queues:
                    def cb(channel, method, props, body, q=q):
                        payload = body.decode("utf-8", "replace") if body is not None else ""
                        try:
                            self.dispatch(method.exchange or "", method.routing_key or "", q, payload)
                        except Exception as e:
                            _l("error", "amqp message handling failed", queue=q, err=str(e))
                    ch.basic_consume(queue=q, on_message_callback=cb, auto_ack=True)
                _l("info", "amqp consumer connected", queues=queues)
                while True:
                    conn.process_data_events(time_limit=0.2)
                    with self.lock:
                        if self.gen != gen:
                            break
            except Exception as e:
                _l("error", "amqp consumer error, reconnecting", err=str(e) or type(e).__name__)
                time.sleep(1.0)
            finally:
                if conn is not None:
                    try:
                        if conn.is_open:
                            conn.close()
                    except Exception:
                        pass

    def publish(self, exchange, routing_key, payload):
        import pika
        data = payload.encode("utf-8")
        with self.plock:
            last = None
            for _ in range(2):
                try:
                    if self.pconn is None or not self.pconn.is_open or \
                            self.pch is None or not self.pch.is_open:
                        if self.pconn is not None and self.pconn.is_open:
                            self.pch = self.pconn.channel()
                        else:
                            self.pconn = pika.BlockingConnection(self._params())
                            self.pch = self.pconn.channel()
                    self.pch.basic_publish(exchange=exchange, routing_key=routing_key, body=data)
                    return
                except Exception as e:
                    last = e
                    try:
                        if self.pconn is not None and self.pconn.is_open:
                            self.pconn.close()
                    except Exception:
                        pass
                    self.pconn = None
                    self.pch = None
            raise last


# ---------------------------------------------------------------------------
# Facade
# ---------------------------------------------------------------------------

class Bus(object):
    def __init__(self):
        self.kafka = None
        self.amqp = None

    def start(self, logger, kafka_dispatch, amqp_dispatch):
        global _log
        _log = logger
        if _bool(os.environ.get("HM_KAFKA_ENABLED"), False):
            self.kafka = KafkaBus(kafka_dispatch)
        if _bool(os.environ.get("HM_AMQP_ENABLED"), False):
            self.amqp = AMQPBus(amqp_dispatch)

    def update(self, app):
        if self.kafka is not None:
            topics = []
            for b in app.kafka_behaviors:
                if b.kafka and b.kafka not in topics:
                    topics.append(b.kafka)
            self.kafka.set_topics(topics)
        if self.amqp is not None:
            specs = []
            for b in app.amqp_behaviors:
                if b.amqp not in specs and b.amqp[2]:
                    specs.append(b.amqp)
            self.amqp.set_specs(specs)


BUS = Bus()
