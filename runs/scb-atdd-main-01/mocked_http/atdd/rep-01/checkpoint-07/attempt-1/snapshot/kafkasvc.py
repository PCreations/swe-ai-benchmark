"""Kafka consume/publish support for hmock.

Configuration resolution is pure Python; the broker I/O uses the optional
``kafka-python`` package, imported lazily only when HM_KAFKA_ENABLED is true.
"""
import os
import threading
import time


def _bool(v, default=False):
    if v is None or str(v).strip() == "":
        return default
    return str(v).strip().lower() in ("1", "true", "yes", "on", "t", "y")


def _brokers(v):
    return [b.strip() for b in str(v).split(",") if b.strip()]


def resolve_kafka_config(env=None):
    """Return {"enabled", "client_id", "producer": {...}, "consumer": {...}}."""
    env = os.environ if env is None else env
    shared_brokers = env.get("HM_KAFKA_SEED_BROKERS") or "kafka:9092"
    shared_user = env.get("HM_KAFKA_SASL_USERNAME") or ""
    shared_pw = env.get("HM_KAFKA_SASL_PASSWORD") or ""
    shared_tls = _bool(env.get("HM_KAFKA_TLS_ENABLED"), False)

    def side(name):
        up = name.upper()
        brokers = env.get("HM_KAFKA_%s_SEED_BROKERS" % up)
        if brokers is None or brokers.strip() == "":
            brokers = shared_brokers
        user = env.get("HM_KAFKA_SASL_%s_USERNAME" % up)
        if user is None:
            user = shared_user
        pw = env.get("HM_KAFKA_SASL_%s_PASSWORD" % up)
        if pw is None:
            pw = shared_pw
        tls = _bool(env.get("HM_KAFKA_TLS_%s_ENABLED" % up), shared_tls)
        return {
            "brokers": _brokers(brokers),
            "sasl_enabled": bool(user) and bool(pw),
            "sasl_username": user,
            "sasl_password": pw,
            "tls_enabled": tls,
        }

    return {
        "enabled": _bool(env.get("HM_KAFKA_ENABLED"), False),
        "client_id": env.get("HM_KAFKA_CLIENT_ID") or "hmock",
        "producer": side("producer"),
        "consumer": side("consumer"),
    }


def _client_kwargs(cfg, side):
    s = cfg[side]
    kw = {"bootstrap_servers": s["brokers"], "client_id": cfg["client_id"]}
    if s["sasl_enabled"]:
        kw.update(sasl_mechanism="PLAIN", sasl_plain_username=s["sasl_username"],
                  sasl_plain_password=s["sasl_password"],
                  security_protocol="SASL_SSL" if s["tls_enabled"] else "SASL_PLAINTEXT")
    elif s["tls_enabled"]:
        kw["security_protocol"] = "SSL"
    return kw


class KafkaService:
    def __init__(self, cfg, log, on_message):
        self.cfg = cfg
        self.log = log
        self.on_message = on_message  # (topic, payload_str)
        self.lock = threading.Lock()
        self.topics = ()
        self.generation = 0
        self.producer = None
        self.pub_lock = threading.Lock()
        self._thread = None

    def set_topics(self, topics):
        topics = tuple(sorted(set(topics)))
        with self.lock:
            if topics == self.topics:
                return
            self.topics = topics
            self.generation += 1
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True, name="hmock-kafka")
            self._thread.start()

    def _run(self):
        backoff = 0.5
        while True:
            with self.lock:
                topics, gen = self.topics, self.generation
            if not topics:
                time.sleep(0.5)
                continue
            consumer = None
            try:
                from kafka import KafkaConsumer
                consumer = KafkaConsumer(*topics, group_id=self.cfg["client_id"],
                                         auto_offset_reset="latest", enable_auto_commit=True,
                                         **_client_kwargs(self.cfg, "consumer"))
                self.log.info("kafka consumer ready", topics=",".join(topics))
                backoff = 0.5
                while True:
                    with self.lock:
                        if self.generation != gen:
                            break
                    batch = consumer.poll(timeout_ms=500)
                    for _tp, records in batch.items():
                        for rec in records:
                            val = rec.value or b""
                            try:
                                self.on_message(rec.topic, val.decode("utf-8", "replace"))
                            except Exception as e:
                                self.log.error("kafka message handling failed", error=repr(e))
            except ImportError:
                self.log.error("kafka support requires the kafka-python package")
                return
            except Exception as e:
                self.log.warn("kafka consumer error, retrying", error=str(e))
                time.sleep(backoff)
                backoff = min(backoff * 2, 10.0)
            finally:
                if consumer is not None:
                    try:
                        consumer.close()
                    except Exception:
                        pass

    def publish(self, topic, payload):
        with self.pub_lock:
            if self.producer is None:
                from kafka import KafkaProducer
                self.producer = KafkaProducer(**_client_kwargs(self.cfg, "producer"))
            fut = self.producer.send(topic, payload.encode("utf-8"))
            fut.get(timeout=10)
