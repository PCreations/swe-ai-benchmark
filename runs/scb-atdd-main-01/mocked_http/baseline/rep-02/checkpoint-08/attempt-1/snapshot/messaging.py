"""Kafka and AMQP consume/publish support for hmock."""
import os
import re
import ssl
import threading
import time

# Wired by hmock at import time.
HOOKS = {
    'log': None,          # Logger
    'mocks': None,        # callable -> list of Behavior
    'dispatch': None,     # callable(behavior, ctx)
    'kafka_ctx': None,    # callable(topic, payload, values) -> ctx
    'amqp_ctx': None,     # callable(exchange, rk, queue, payload, values) -> ctx
    'condition': None,    # callable(behavior, ctx) -> bool
}


def _log():
    return HOOKS['log']


def env_bool(name, default):
    v = os.environ.get(name)
    if v is None or v.strip() == '':
        return default
    return v.strip().lower() in ('true', '1', 'yes', 'on', 't', 'y')


def _env_set(name):
    return name in os.environ


# ---------------------------------------------------------------------------
# Kafka
# ---------------------------------------------------------------------------

def kafka_enabled():
    return env_bool('HM_KAFKA_ENABLED', False)


def kafka_config(role):
    """Resolve the configuration for role 'producer' or 'consumer'."""
    up = role.upper()
    brokers = os.environ.get('HM_KAFKA_%s_SEED_BROKERS' % up)
    if brokers is None or brokers.strip() == '':
        brokers = os.environ.get('HM_KAFKA_SEED_BROKERS') or 'kafka:9092'
    user = os.environ.get('HM_KAFKA_SASL_%s_USERNAME' % up)
    if user is None:
        user = os.environ.get('HM_KAFKA_SASL_USERNAME', '')
    pw = os.environ.get('HM_KAFKA_SASL_%s_PASSWORD' % up)
    if pw is None:
        pw = os.environ.get('HM_KAFKA_SASL_PASSWORD', '')
    tls_name = 'HM_KAFKA_TLS_%s_ENABLED' % up
    tv = os.environ.get(tls_name)
    if tv is None or tv.strip() == '':
        tls = env_bool('HM_KAFKA_TLS_ENABLED', False)
    else:
        tls = env_bool(tls_name, False)
    sasl = user != '' and pw != ''
    return {
        'brokers': [b.strip() for b in brokers.split(',') if b.strip()],
        'client_id': os.environ.get('HM_KAFKA_CLIENT_ID') or 'hmock',
        'sasl': sasl, 'username': user, 'password': pw, 'tls': tls,
    }


def kafka_client_kwargs(cfg):
    kw = {'bootstrap_servers': cfg['brokers'], 'client_id': cfg['client_id']}
    if cfg['sasl']:
        kw['security_protocol'] = 'SASL_SSL' if cfg['tls'] else 'SASL_PLAINTEXT'
        kw['sasl_mechanism'] = (os.environ.get('HM_KAFKA_SASL_MECHANISM') or 'PLAIN').upper()
        kw['sasl_plain_username'] = cfg['username']
        kw['sasl_plain_password'] = cfg['password']
    elif cfg['tls']:
        kw['security_protocol'] = 'SSL'
    if cfg['tls']:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        kw['ssl_context'] = ctx
        kw['ssl_check_hostname'] = False
    return kw


def kafka_topics(mocks):
    out = []
    for b in mocks:
        t = getattr(b, 'kafka_topic', None)
        if b.kind == 'Behavior' and t and t not in out:
            out.append(t)
    return out


def handle_kafka_message(topic, payload):
    log = _log()
    log.info('kafka message consumed', kafka_topic=topic, kafka_payload=payload)
    for b in HOOKS['mocks']():
        if b.kind != 'Behavior' or getattr(b, 'kafka_topic', None) != topic:
            continue
        ctx = HOOKS['kafka_ctx'](topic, payload, b.values)
        if not HOOKS['condition'](b, ctx):
            continue
        log.debug('kafka behavior matched', key=b.key)
        try:
            HOOKS['dispatch'](b, ctx)
        except Exception as e:
            log.error('failed to execute kafka behavior', key=b.key, error=str(e))


class KafkaPublisher(object):
    def __init__(self):
        self.lock = threading.Lock()
        self.producer = None

    def _get(self):
        if self.producer is None:
            from kafka import KafkaProducer
            kw = kafka_client_kwargs(kafka_config('producer'))
            kw['acks'] = 'all'
            kw['linger_ms'] = 0
            self.producer = KafkaProducer(**kw)
        return self.producer

    def publish(self, topic, payload):
        with self.lock:
            last = None
            for attempt in range(3):
                try:
                    p = self._get()
                    fut = p.send(topic, value=payload.encode('utf-8'))
                    p.flush(timeout=10)
                    fut.get(timeout=10)
                    return
                except Exception as e:
                    last = e
                    try:
                        if self.producer is not None:
                            self.producer.close(timeout=1)
                    except Exception:
                        pass
                    self.producer = None
                    time.sleep(0.5)
            raise last


class KafkaConsumerWorker(object):
    def __init__(self):
        self.consumer = None
        self.assigned = set()
        self.ready = threading.Event()
        self.started = False

    def start(self):
        if self.started:
            return
        self.started = True
        threading.Thread(target=self.run, daemon=True, name='kafka-consumer').start()

    def _connect(self):
        from kafka import KafkaConsumer
        kw = kafka_client_kwargs(kafka_config('consumer'))
        kw.update({'group_id': None, 'enable_auto_commit': False,
                   'auto_offset_reset': 'latest', 'metadata_max_age_ms': 2000,
                   'consumer_timeout_ms': 1000})
        self.consumer = KafkaConsumer(**kw)
        self.assigned = set()

    def _ensure_topics(self, topics):
        try:
            from kafka import KafkaAdminClient
            from kafka.admin import NewTopic
        except ImportError:
            return
        try:
            admin = KafkaAdminClient(**kafka_client_kwargs(kafka_config('consumer')))
        except Exception as e:
            _log().warn('kafka admin connect failed', error=str(e))
            return
        try:
            existing = set(admin.list_topics())
            missing = [t for t in topics if t not in existing]
            if missing:
                try:
                    admin.create_topics([NewTopic(name=t, num_partitions=1, replication_factor=1)
                                         for t in missing])
                    _log().info('kafka topics created', topics=missing)
                except Exception as e:
                    _log().debug('kafka create topics', error=str(e))
        except Exception as e:
            _log().warn('kafka ensure topics failed', error=str(e))
        finally:
            try:
                admin.close()
            except Exception:
                pass

    def _sync_assignment(self, topics, force_meta=False):
        from kafka import TopicPartition
        c = self.consumer
        want = set()
        missing = []
        for t in topics:
            parts = c.partitions_for_topic(t)
            if not parts:
                missing.append(t)
                continue
            for p in parts:
                want.add(TopicPartition(t, p))
        if want != self.assigned:
            new = want - self.assigned
            if want:
                c.assign(list(want))
            else:
                c.unsubscribe()
            if new:
                c.seek_to_end(*list(new))
                for tp in new:
                    c.position(tp)
            self.assigned = want
            _log().info('kafka consumer assigned', topics=sorted(set(tp.topic for tp in want)))
        return missing

    def run(self):
        log = _log()
        last_topics = None
        last_sync = 0.0
        while True:
            try:
                if self.consumer is None:
                    self._connect()
                    last_topics = None
                topics = kafka_topics(HOOKS['mocks']())
                now = time.time()
                if topics != last_topics or now - last_sync > 2.0:
                    if topics != last_topics and topics:
                        self._ensure_topics(topics)
                    missing = self._sync_assignment(topics)
                    if missing:
                        try:
                            self.consumer.topics()  # refresh metadata
                        except Exception:
                            pass
                        missing = self._sync_assignment(topics)
                    last_topics = topics
                    last_sync = now
                    if not missing:
                        self.ready.set()
                if not self.assigned:
                    if not topics:
                        self.ready.set()
                    time.sleep(0.5)
                    continue
                batch = self.consumer.poll(timeout_ms=500)
                for tp, records in batch.items():
                    for rec in records:
                        v = rec.value
                        payload = v.decode('utf-8', 'replace') if isinstance(v, (bytes, bytearray)) \
                            else ('' if v is None else str(v))
                        handle_kafka_message(rec.topic, payload)
            except Exception as e:
                log.error('kafka consumer error', error=str(e))
                try:
                    if self.consumer is not None:
                        self.consumer.close()
                except Exception:
                    pass
                self.consumer = None
                time.sleep(1.0)


# ---------------------------------------------------------------------------
# AMQP
# ---------------------------------------------------------------------------

def amqp_enabled():
    return env_bool('HM_AMQP_ENABLED', False)


def amqp_url():
    return os.environ.get('HM_AMQP_URL') or 'amqp://guest:guest@rabbitmq:5672'


def amqp_bindings(mocks):
    """Distinct (exchange, routing_key, queue) triples in loaded order."""
    out = []
    for b in mocks:
        a = getattr(b, 'amqp', None)
        if b.kind != 'Behavior' or a is None:
            continue
        t = (a['exchange'], a['routing_key'], a['queue'])
        if t not in out:
            out.append(t)
    return out


def _topic_match(pw, kw):
    if not pw:
        return not kw
    if pw[0] == '#':
        for i in range(len(kw) + 1):
            if _topic_match(pw[1:], kw[i:]):
                return True
        return False
    if not kw:
        return False
    if pw[0] == '*' or pw[0] == kw[0]:
        return _topic_match(pw[1:], kw[1:])
    return False


def routing_key_matches(binding, key):
    if binding == key:
        return True
    if '*' in binding or '#' in binding:
        return _topic_match(binding.split('.'), key.split('.') if key != '' else [])
    return False


def handle_amqp_message(exchange, routing_key, queue, payload):
    log = _log()
    log.info('amqp message consumed', amqp_exchange=exchange, amqp_routing_key=routing_key,
             amqp_queue=queue, amqp_payload=payload)
    for b in HOOKS['mocks']():
        a = getattr(b, 'amqp', None)
        if b.kind != 'Behavior' or a is None:
            continue
        if a['queue'] != queue:
            continue
        if a['exchange'] and exchange and a['exchange'] != exchange:
            continue
        if a['routing_key'] and not routing_key_matches(a['routing_key'], routing_key):
            continue
        ctx = HOOKS['amqp_ctx'](exchange, routing_key, queue, payload, b.values)
        if not HOOKS['condition'](b, ctx):
            continue
        log.debug('amqp behavior matched', key=b.key)
        try:
            HOOKS['dispatch'](b, ctx)
        except Exception as e:
            log.error('failed to execute amqp behavior', key=b.key, error=str(e))


def _ensure_exchange(conn, ch, exchange):
    """Make sure exchange exists; returns a usable channel."""
    if exchange == '' or exchange.startswith('amq.'):
        return ch
    try:
        ch.exchange_declare(exchange=exchange, passive=True)
        return ch
    except Exception:
        ch = conn.channel()
        ch.exchange_declare(exchange=exchange, exchange_type='topic', durable=True)
        return ch


def _ensure_queue(conn, ch, queue):
    try:
        ch.queue_declare(queue=queue, passive=True)
        return ch
    except Exception:
        ch = conn.channel()
        ch.queue_declare(queue=queue, durable=True)
        return ch


def setup_amqp(conn, ch, bindings):
    for ex, rk, q in bindings:
        ch = _ensure_exchange(conn, ch, ex)
        ch = _ensure_queue(conn, ch, q)
        if ex != '':
            ch.queue_bind(queue=q, exchange=ex, routing_key=rk)
    return ch


class AMQPConsumerWorker(object):
    def __init__(self):
        self.ready = threading.Event()
        self.started = False

    def start(self):
        if self.started:
            return
        self.started = True
        threading.Thread(target=self.run, daemon=True, name='amqp-consumer').start()

    def run(self):
        import pika
        log = _log()
        while True:
            conn = None
            try:
                bindings = amqp_bindings(HOOKS['mocks']())
                params = pika.URLParameters(amqp_url())
                params.heartbeat = 30
                params.blocked_connection_timeout = 30
                conn = pika.BlockingConnection(params)
                ch = conn.channel()
                ch = setup_amqp(conn, ch, bindings)
                ch.basic_qos(prefetch_count=50)
                queues = []
                for _ex, _rk, q in bindings:
                    if q not in queues:
                        queues.append(q)

                def make_cb(qname):
                    def cb(chan, method, props, body):
                        payload = body.decode('utf-8', 'replace') if body is not None else ''
                        try:
                            handle_amqp_message(method.exchange or '', method.routing_key or '',
                                                qname, payload)
                        finally:
                            try:
                                chan.basic_ack(delivery_tag=method.delivery_tag)
                            except Exception:
                                pass
                    return cb

                for q in queues:
                    ch.basic_consume(queue=q, on_message_callback=make_cb(q), auto_ack=False)
                log.info('amqp consumer started', queues=queues)
                self.ready.set()
                while True:
                    conn.process_data_events(time_limit=0.5)
                    if amqp_bindings(HOOKS['mocks']()) != bindings:
                        log.info('amqp bindings changed, restarting consumer')
                        break
                try:
                    conn.close()
                except Exception:
                    pass
            except Exception as e:
                log.error('amqp consumer error, reconnecting', error=str(e) or repr(e))
                try:
                    if conn is not None and conn.is_open:
                        conn.close()
                except Exception:
                    pass
                time.sleep(1.0)


class AMQPPublisher(object):
    def __init__(self):
        self.lock = threading.Lock()
        self.conn = None
        self.ch = None

    def _get(self):
        import pika
        if self.conn is None or not self.conn.is_open or self.ch is None or not self.ch.is_open:
            try:
                if self.conn is not None and self.conn.is_open:
                    self.conn.close()
            except Exception:
                pass
            self.conn = pika.BlockingConnection(pika.URLParameters(amqp_url()))
            self.ch = self.conn.channel()
        return self.ch

    def publish(self, exchange, routing_key, payload):
        import pika
        with self.lock:
            last = None
            for attempt in range(3):
                try:
                    ch = self._get()
                    ch.basic_publish(exchange=exchange, routing_key=routing_key,
                                     body=payload.encode('utf-8'),
                                     properties=pika.BasicProperties(delivery_mode=2))
                    return
                except Exception as e:
                    last = e
                    try:
                        if self.conn is not None and self.conn.is_open:
                            self.conn.close()
                    except Exception:
                        pass
                    self.conn = None
                    self.ch = None
                    time.sleep(0.5)
            raise last


KAFKA_PUB = KafkaPublisher()
AMQP_PUB = AMQPPublisher()
KAFKA_CONSUMER = KafkaConsumerWorker()
AMQP_CONSUMER = AMQPConsumerWorker()


def publish_kafka(topic, payload):
    if not kafka_enabled():
        _log().warn('publish_kafka skipped: kafka disabled', kafka_topic=topic)
        return
    try:
        KAFKA_PUB.publish(topic, payload)
    except Exception as e:
        _log().error('publish_kafka failed', kafka_topic=topic, error=str(e))
        return
    _log().info('publish_kafka done', kafka_topic=topic, kafka_payload=payload)


def publish_amqp(exchange, routing_key, payload):
    if not amqp_enabled():
        _log().warn('publish_amqp skipped: amqp disabled', amqp_exchange=exchange)
        return
    try:
        AMQP_PUB.publish(exchange, routing_key, payload)
    except Exception as e:
        _log().error('publish_amqp failed', amqp_exchange=exchange,
                     amqp_routing_key=routing_key, error=str(e))
        return
    _log().info('publish_amqp done', amqp_exchange=exchange, amqp_routing_key=routing_key,
                amqp_payload=payload)


def start(wait=10.0):
    """Start consumers; wait (bounded) for initial readiness."""
    evs = []
    if kafka_enabled():
        KAFKA_CONSUMER.start()
        evs.append(KAFKA_CONSUMER.ready)
    if amqp_enabled():
        AMQP_CONSUMER.start()
        evs.append(AMQP_CONSUMER.ready)
    deadline = time.time() + wait
    for ev in evs:
        ev.wait(max(0.0, deadline - time.time()))
