"""Kafka and AMQP bridges for hmock.

Each bridge owns a consumer thread (which keeps the broker connection alive
and recovers from disconnects) and a worker thread that runs the matching
behaviors for each received message, in arrival order.
"""

import os
import queue
import ssl
import threading
import time
import uuid


def _env(name, default=''):
    v = os.environ.get(name)
    if v is None:
        return default
    return v


def _env_set(name):
    v = os.environ.get(name)
    return v is not None and v.strip() != ''


def _parse_bool(v, default=False):
    if v is None or v.strip() == '':
        return default
    return v.strip().lower() in ('1', 't', 'true', 'yes', 'y', 'on')


def _env_bool(name, default=False):
    return _parse_bool(os.environ.get(name), default)


def _brokers(v):
    return [b.strip() for b in (v or '').split(',') if b.strip()]


class _Worker(object):
    """Runs message handlers sequentially off the I/O thread."""

    def __init__(self, name, log):
        self.q = queue.Queue()
        self.log = log
        t = threading.Thread(target=self._run, name=name, daemon=True)
        t.start()

    def submit(self, fn, *args):
        self.q.put((fn, args))

    def _run(self):
        while True:
            fn, args = self.q.get()
            try:
                fn(*args)
            except Exception as e:  # never let the worker die
                self.log.error('message handler failed', error=str(e))


# ---------------------------------------------------------------------------
# Kafka
# ---------------------------------------------------------------------------

class KafkaConfig(object):
    def __init__(self):
        self.enabled = _env_bool('HM_KAFKA_ENABLED', False)
        self.client_id = _env('HM_KAFKA_CLIENT_ID', 'hmock') or 'hmock'
        seed = _env('HM_KAFKA_SEED_BROKERS', 'kafka:9092')
        user = _env('HM_KAFKA_SASL_USERNAME')
        pwd = _env('HM_KAFKA_SASL_PASSWORD')
        tls_raw = os.environ.get('HM_KAFKA_TLS_ENABLED')
        tls = _parse_bool(tls_raw, False)
        self.producer = self._side('PRODUCER', seed, user, pwd, tls)
        self.consumer = self._side('CONSUMER', seed, user, pwd, tls)

    @staticmethod
    def _side(side, seed, user, pwd, tls):
        b = _env('HM_KAFKA_%s_SEED_BROKERS' % side) if _env_set(
            'HM_KAFKA_%s_SEED_BROKERS' % side) else seed
        # A side-specific credential overrides the shared one when set
        # (non-empty); otherwise the shared default applies.
        u = os.environ.get('HM_KAFKA_SASL_%s_USERNAME' % side) or user
        p = os.environ.get('HM_KAFKA_SASL_%s_PASSWORD' % side) or pwd
        t = _env_bool('HM_KAFKA_TLS_%s_ENABLED' % side, tls) if _env_set(
            'HM_KAFKA_TLS_%s_ENABLED' % side) else tls
        return {
            'brokers': _brokers(b),
            'username': u,
            'password': p,
            'sasl': u != '' and p != '',
            'tls': t,
        }


def _kafka_kwargs(client_id, side):
    kw = {'bootstrap_servers': side['brokers'] or ['kafka:9092'], 'client_id': client_id}
    if side['sasl']:
        kw['security_protocol'] = 'SASL_SSL' if side['tls'] else 'SASL_PLAINTEXT'
        kw['sasl_mechanism'] = 'PLAIN'
        kw['sasl_plain_username'] = side['username']
        kw['sasl_plain_password'] = side['password']
    elif side['tls']:
        kw['security_protocol'] = 'SSL'
    if side['tls']:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        kw['ssl_context'] = ctx
    return kw


class KafkaBridge(object):
    def __init__(self, log, handler):
        """handler(behavior, topic, payload) runs one behavior's actions;
        behaviors are filtered and condition-checked by the caller-provided
        matcher passed via set_behaviors."""
        self.log = log
        self.handler = handler
        self.cfg = KafkaConfig()
        self.enabled = self.cfg.enabled
        self.behaviors = []
        self.topics = set()
        self._lock = threading.Lock()
        self._producer = None
        self._plock = threading.Lock()
        self._ready = threading.Event()
        self._worker = None
        self._started = False
        self._positions = {}
        self._since = {}          # topic -> ms timestamp it became wanted
        self._t0_ms = int(time.time() * 1000)
        self._known_topics = set()
        self._klock = threading.Lock()

    # -- configuration --

    def set_behaviors(self, behaviors):
        bs = [b for b in behaviors if getattr(b, 'kafka_topic', None)]
        now = int(time.time() * 1000)
        with self._lock:
            self.behaviors = bs
            self.topics = set(b.kafka_topic for b in bs)
            for t in self.topics:
                self._since.setdefault(t, self._t0_ms if not self._started else now)
        self._publish_topics = set()
        for b in behaviors:
            for kind, spec in getattr(b, 'actions', []):
                if kind == 'publish_kafka' and '{{' not in spec.get('topic', ''):
                    t = spec['topic'].strip()
                    if t:
                        self._publish_topics.add(t)

    def start(self, wait=10.0):
        if not self.enabled or self._started:
            return
        self._started = True
        self._t0 = time.time()
        self._worker = _Worker('kafka-worker', self.log)
        threading.Thread(target=self._consume_loop, name='kafka-consumer', daemon=True).start()
        threading.Thread(target=self._warm_producer, name='kafka-producer-warmup',
                         daemon=True).start()
        self._ready.wait(wait)

    def _warm_producer(self):
        """Connect the producer and make sure statically known output topics
        exist, so the first publish is not delayed."""
        try:
            topics = sorted(getattr(self, '_publish_topics', set()))
            if topics:
                self._ensure_topics(topics, self.cfg.producer)
                with self._klock:
                    self._known_topics.update(topics)
            with self._plock:
                if self._producer is None:
                    from kafka import KafkaProducer
                    self._producer = KafkaProducer(
                        max_block_ms=8000,
                        **_kafka_kwargs(self.cfg.client_id, self.cfg.producer))
        except Exception as e:
            self.log.debug('kafka producer warmup failed', error=str(e))

    # -- consumer --

    def _ensure_topics(self, topics, side=None):
        try:
            from kafka.admin import KafkaAdminClient, NewTopic
            admin = KafkaAdminClient(**_kafka_kwargs(self.cfg.client_id + '-admin',
                                                     side or self.cfg.consumer))
        except Exception as e:
            self.log.debug('kafka admin unavailable', error=str(e))
            return
        try:
            existing = set(admin.list_topics())
            missing = [t for t in topics if t not in existing]
            if missing:
                try:
                    admin.create_topics([NewTopic(name=t, num_partitions=1, replication_factor=1)
                                         for t in missing])
                except Exception as e:
                    self.log.debug('kafka create topics failed', error=str(e))
        except Exception as e:
            self.log.debug('kafka list topics failed', error=str(e))
        finally:
            try:
                admin.close()
            except Exception:
                pass

    def _assign(self, consumer, topics, assigned, fresh):
        """Assign partitions for topics not yet assigned. Returns the set of
        topics fully handled."""
        from kafka import TopicPartition
        done = set()
        new_tps = []
        for t in topics:
            parts = consumer.partitions_for_topic(t)
            if not parts:
                continue
            for p in sorted(parts):
                new_tps.append(TopicPartition(t, p))
            done.add(t)
        if not new_tps:
            return done
        current = list(consumer.assignment())
        consumer.assign(current + new_tps)
        # Resume from the last consumed position after a reconnect. Otherwise
        # consume the messages published since the topic became wanted (the
        # server start for mocks loaded at startup): older messages, e.g. left
        # over by previous runs, are not replayed.
        fresh_tps = []
        for tp in new_tps:
            key = (tp.topic, tp.partition)
            if key not in self._positions and tp.topic in fresh:
                # Topic created by us: consume it from the start.
                self._positions[key] = 0
            if key in self._positions:
                consumer.seek(tp, self._positions[key])
            else:
                fresh_tps.append(tp)
        if fresh_tps:
            ends = {}
            try:
                ends = consumer.end_offsets(fresh_tps) or {}
            except Exception as e:
                self.log.debug('kafka end offsets failed', error=str(e))
            by_time = {}
            try:
                with self._lock:
                    q = {tp: self._since.get(tp.topic, self._t0_ms) for tp in fresh_tps}
                by_time = consumer.offsets_for_times(q) or {}
            except Exception as e:
                self.log.debug('kafka offsets for times failed', error=str(e))
            for tp in fresh_tps:
                ot = by_time.get(tp)
                if ot is not None and getattr(ot, 'offset', None) is not None and ot.offset >= 0:
                    off = ot.offset
                elif tp in ends and ends[tp] is not None:
                    off = ends[tp]
                else:
                    off = None
                if off is None:
                    consumer.seek_to_end(tp)
                else:
                    consumer.seek(tp, off)
                    self._positions[(tp.topic, tp.partition)] = off
        return done

    def _consume_loop(self):
        delay = 0.5
        while True:
            consumer = None
            try:
                from kafka import KafkaConsumer
                kw = _kafka_kwargs(self.cfg.client_id, self.cfg.consumer)
                consumer = KafkaConsumer(enable_auto_commit=False, group_id=None,
                                         auto_offset_reset='earliest', **kw)
                assigned = set()
                fresh = set()
                seen = set()
                last_try = 0.0
                while True:
                    with self._lock:
                        wanted = set(self.topics)
                    pending = wanted - assigned
                    if pending and time.time() - last_try > 0.5:
                        last_try = time.time()
                        known = consumer.topics()
                        for t in pending:
                            if t not in known and t not in seen:
                                fresh.add(t)
                            seen.add(t)
                        if fresh & pending:
                            self._ensure_topics(sorted(fresh & pending))
                        assigned |= self._assign(consumer, sorted(pending), assigned, fresh)
                    if not (wanted - assigned):
                        self._ready.set()
                    if not assigned:
                        if not wanted:
                            self._ready.set()
                        time.sleep(0.2)
                        continue
                    records = consumer.poll(timeout_ms=200)
                    delay = 0.5
                    for tp, msgs in sorted(records.items(), key=lambda kv: (kv[0].topic, kv[0].partition)):
                        for m in msgs:
                            payload = m.value
                            if isinstance(payload, bytes):
                                payload = payload.decode('utf-8', 'replace')
                            elif payload is None:
                                payload = ''
                            self._positions[(tp.topic, tp.partition)] = m.offset + 1
                            self._worker.submit(self._dispatch, tp.topic, payload)
            except Exception as e:
                self.log.error('kafka consumer error, reconnecting', error=str(e))
                if consumer is not None:
                    try:
                        consumer.close()
                    except Exception:
                        pass
                time.sleep(delay)
                delay = min(delay * 2, 1.0)
                if time.time() - self._t0 > 5.0:
                    self._ready.set()

    def _dispatch(self, topic, payload):
        with self._lock:
            bs = [b for b in self.behaviors if b.kafka_topic == topic]
        self.log.info('kafka message received', kafka_topic=topic, kafka_payload=payload)
        for b in bs:
            try:
                self.handler(b, topic, payload)
            except Exception as e:
                self.log.error('kafka behavior failed', key=b.key, error=str(e))

    # -- producer --

    def publish(self, topic, payload):
        if not self.enabled:
            self.log.warn('kafka is disabled, publish skipped', kafka_topic=topic)
            return False
        data = payload.encode('utf-8') if isinstance(payload, str) else payload
        with self._klock:
            known = topic in self._known_topics
        if not known:
            self._ensure_topics([topic], self.cfg.producer)
            with self._klock:
                self._known_topics.add(topic)
        for attempt in range(2):
            try:
                with self._plock:
                    if self._producer is None:
                        from kafka import KafkaProducer
                        self._producer = KafkaProducer(
                            max_block_ms=8000,
                            **_kafka_kwargs(self.cfg.client_id, self.cfg.producer))
                    fut = self._producer.send(topic, value=data)
                    self._producer.flush(timeout=10)
                fut.get(timeout=10)
                self.log.info('kafka message published', kafka_topic=topic, kafka_payload=payload)
                return True
            except Exception as e:
                self.log.error('kafka publish failed', kafka_topic=topic, error=str(e))
                with self._plock:
                    try:
                        if self._producer is not None:
                            self._producer.close(timeout=1)
                    except Exception:
                        pass
                    self._producer = None
                if attempt == 0:
                    # The topic may not exist (and not be auto-created).
                    self._ensure_topics([topic], self.cfg.producer)
        return False


# ---------------------------------------------------------------------------
# AMQP
# ---------------------------------------------------------------------------

class AMQPBridge(object):
    def __init__(self, log, handler):
        self.log = log
        self.handler = handler
        self.enabled = _env_bool('HM_AMQP_ENABLED', False)
        self.url = _env('HM_AMQP_URL', 'amqp://guest:guest@rabbitmq:5672') or \
            'amqp://guest:guest@rabbitmq:5672'
        self.behaviors = []
        self.bindings = ()
        self._gen = 0
        self._lock = threading.Lock()
        self._pconn = None
        self._pch = None
        self._plock = threading.Lock()
        self._ready = threading.Event()
        self._worker = None
        self._started = False
        self._tag = uuid.uuid4().hex[:8]
        self._purged = set()
        self._pub_exchanges = ()
        self._known_exchanges = set()

    def set_behaviors(self, behaviors):
        bs = [b for b in behaviors if getattr(b, 'amqp', None)]
        bindings = []
        for b in bs:
            k = (b.amqp['exchange'], b.amqp['routing_key'], b.amqp['queue'])
            if k not in bindings:
                bindings.append(k)
        pubs = []
        for b in behaviors:
            for kind, spec in getattr(b, 'actions', []):
                if kind == 'publish_amqp':
                    ex = (spec.get('exchange') or '').strip()
                    if ex and '{{' not in ex and ex not in pubs:
                        pubs.append(ex)
        with self._lock:
            self.behaviors = bs
            self._pub_exchanges = tuple(pubs)
            if tuple(bindings) != self.bindings:
                self.bindings = tuple(bindings)
                self._gen += 1

    def start(self, wait=10.0):
        if not self.enabled or self._started:
            return
        self._started = True
        self._t0 = time.time()
        self._worker = _Worker('amqp-worker', self.log)
        threading.Thread(target=self._consume_loop, name='amqp-consumer', daemon=True).start()
        self._ready.wait(wait)

    def _params(self, heartbeat=None):
        import pika
        params = pika.URLParameters(self.url)
        params.connection_attempts = 1
        params.socket_timeout = 5
        params.blocked_connection_timeout = 10
        if heartbeat is not None:
            params.heartbeat = heartbeat
        return params

    def _declare(self, conn, active, passive):
        """Declare a resource (idempotent when it already exists with the
        same properties). If the broker refuses the declaration (e.g. the
        resource exists with other properties), fall back to a passive check
        so that an existing resource is used as is."""
        ch = conn.channel()
        try:
            active(ch)
            return
        except Exception as e:
            if not conn.is_open:
                raise
            self.log.debug('amqp declare refused, checking existing resource', error=str(e))
        finally:
            try:
                if ch.is_open:
                    ch.close()
            except Exception:
                pass
        ch = conn.channel()
        try:
            passive(ch)
        finally:
            try:
                if ch.is_open:
                    ch.close()
            except Exception:
                pass

    def _ensure_exchange(self, conn, ch, name):
        if not name or name.startswith('amq.'):
            return ch
        self._declare(conn,
                      lambda c: c.exchange_declare(exchange=name, exchange_type='topic',
                                                   durable=True),
                      lambda c: c.exchange_declare(exchange=name, passive=True))
        return ch

    def _ensure_queue(self, conn, name):
        if not name:
            return
        self._declare(conn,
                      lambda c: c.queue_declare(queue=name, durable=True),
                      lambda c: c.queue_declare(queue=name, passive=True))

    def setup(self, conn, bindings):
        """Ensure exchanges, queues and bindings exist. Messages left in a
        queue from before this server started (e.g. by previous runs) are
        discarded the first time the queue is set up."""
        for ex, rk, q in bindings:
            try:
                self._ensure_exchange(conn, None, ex)
                if ex:
                    self._known_exchanges.add(ex)
                self._ensure_queue(conn, q)
                if q and q not in self._purged:
                    ch = conn.channel()
                    try:
                        ch.queue_purge(queue=q)
                    except Exception as e:
                        self.log.debug('amqp queue purge failed', amqp_queue=q, error=str(e))
                    finally:
                        try:
                            if ch.is_open:
                                ch.close()
                        except Exception:
                            pass
                    self._purged.add(q)
                if ex and q:
                    ch = conn.channel()
                    try:
                        ch.queue_bind(queue=q, exchange=ex, routing_key=rk)
                    finally:
                        try:
                            ch.close()
                        except Exception:
                            pass
            except Exception as e:
                self.log.error('amqp setup failed', amqp_exchange=ex, amqp_routing_key=rk,
                               amqp_queue=q, error=str(e))
                if not conn.is_open:
                    raise

    def _consume_loop(self):
        delay = 0.5
        while True:
            conn = None
            try:
                import pika
                with self._lock:
                    gen = self._gen
                    bindings = self.bindings
                conn = pika.BlockingConnection(self._params())
                self.setup(conn, bindings)
                ch = conn.channel()
                queues = []
                for _, _, q in bindings:
                    if q and q not in queues:
                        queues.append(q)
                for q in queues:
                    ch.basic_consume(queue=q, on_message_callback=self._make_cb(q), auto_ack=False)
                self.log.info('amqp consumer started', queues=queues)
                self._ready.set()
                delay = 0.5
                while True:
                    conn.process_data_events(time_limit=0.2)
                    with self._lock:
                        changed = self._gen != gen
                    if changed:
                        break
                try:
                    conn.close()
                except Exception:
                    pass
            except Exception as e:
                self.log.error('amqp consumer error, reconnecting', error=str(e))
                if conn is not None:
                    try:
                        if conn.is_open:
                            conn.close()
                    except Exception:
                        pass
                if time.time() - self._t0 > 5.0:
                    self._ready.set()
                time.sleep(delay)
                delay = min(delay * 2, 1.0)

    def _make_cb(self, queue_name):
        def cb(ch, method, props, body):
            payload = body.decode('utf-8', 'replace') if isinstance(body, bytes) else (body or '')
            self._worker.submit(self._dispatch, method.exchange or '', method.routing_key or '',
                                queue_name, payload)
            try:
                ch.basic_ack(delivery_tag=method.delivery_tag)
            except Exception:
                pass
        return cb

    def _dispatch(self, exchange, routing_key, queue_name, payload):
        with self._lock:
            bs = [b for b in self.behaviors if b.amqp['queue'] == queue_name]
        self.log.info('amqp message received', amqp_exchange=exchange,
                      amqp_routing_key=routing_key, amqp_queue=queue_name,
                      amqp_payload=payload)
        for b in bs:
            try:
                self.handler(b, exchange, routing_key, queue_name, payload)
            except Exception as e:
                self.log.error('amqp behavior failed', key=b.key, error=str(e))

    # -- publisher --

    def publish(self, exchange, routing_key, payload):
        if not self.enabled:
            self.log.warn('amqp is disabled, publish skipped', amqp_exchange=exchange,
                          amqp_routing_key=routing_key)
            return False
        import pika
        data = payload.encode('utf-8') if isinstance(payload, str) else payload
        for attempt in range(3):
            with self._plock:
                try:
                    if self._pconn is None or not self._pconn.is_open or \
                            self._pch is None or not self._pch.is_open:
                        self._close_pub()
                        self._pconn = pika.BlockingConnection(self._params(heartbeat=10))
                        self._pch = self._pconn.channel()
                        try:
                            self._pch.confirm_delivery()
                        except Exception as e:
                            self.log.debug('amqp confirm mode unavailable', error=str(e))
                    else:
                        self._pconn.process_data_events(time_limit=0)
                    self._pch.basic_publish(exchange=exchange, routing_key=routing_key, body=data)
                    self.log.info('amqp message published', amqp_exchange=exchange,
                                  amqp_routing_key=routing_key, amqp_payload=payload)
                    return True
                except Exception as e:
                    self.log.error('amqp publish failed', amqp_exchange=exchange,
                                   amqp_routing_key=routing_key, error=str(e))
                    self._close_pub()
                    if getattr(e, 'reply_code', None) == 404:
                        # The target exchange does not exist: retrying is useless.
                        return False
                    self._close_pub()
        return False

    def _close_pub(self):
        try:
            if self._pconn is not None and self._pconn.is_open:
                self._pconn.close()
        except Exception:
            pass
        self._pconn = None
        self._pch = None
