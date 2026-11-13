// ─────────────────────────────────────────────────────────────────────────────
// @bench/activities — T92 (ADR-027 décision 1) : un client MINIMAL du protocole
// Kafka, écrit à la main, pour le modèle attendu F-PLATFORM-NET.
//
// POURQUOI À LA MAIN. Le banc travaille hors ligne et son lockfile ne porte
// aucune bibliothèque Kafka. Les outils console du broker (une JVM par appel,
// une à deux secondes chacune) conviennent à une suite qui observe, pas à un
// service qui doit publier ses événements, acquittés, AVANT chaque réponse
// HTTP et consommer ses commandes en continu. Le sous-ensemble utile du
// protocole est petit, stable et documenté : quatre requêtes en versions NON
// « flexibles » (aucun champ compact ni étiqueté), toutes encore servies par
// Kafka 4.x (KIP-896 n'a retiré que des versions plus anciennes) :
//
//   Metadata v4     leader de la partition, SANS création automatique de
//                   topic (allow_auto_topic_creation = false : le service n'en
//                   crée aucun) ;
//   Produce v3      lot d'enregistrements v2 (magic 2, CRC-32C), en-têtes
//                   compris, acks = -1 (acquitté par toutes les répliques en
//                   synchronisation) ;
//   Fetch v4        lecture d'une partition à partir d'un offset ;
//   ListOffsets v1  premier offset disponible (reprise après une rétention)
//                   et dernier offset ;
//
// T93 (ADR-027, ressources de la trajectoire) y ajoute l'ADMINISTRATION des
// topics par le BANC (le service du candidat n'en crée aucun), toujours en
// versions non flexibles servies par Kafka 4.x :
//
//   Metadata v4       liste de tous les topics (topics = null) ;
//   CreateTopics v4   création (une partition, facteur de réplication 1) ;
//   DeleteTopics v3   suppression ;
//   DeleteRecords v1  vidage d'une partition jusqu'à son dernier offset.
//
// Ce que ce client NE fait PAS : groupes de consommateurs, transactions,
// compression autre que gzip à la lecture, SASL/TLS. Le service n'en a pas
// besoin (une partition par topic, offsets consommés gardés en PostgreSQL) ;
// une réponse hors de ce périmètre est une erreur nommée, jamais ignorée.
// ─────────────────────────────────────────────────────────────────────────────
import * as net from 'node:net'
import { gunzipSync } from 'node:zlib'

/* ════════════════════════════════════════════════════════════ CRC-32C */

const CRC32C_TABLE = ((): Uint32Array => {
  const t = new Uint32Array(256)
  for (let i = 0; i < 256; i += 1) {
    let c = i
    for (let k = 0; k < 8; k += 1) c = c & 1 ? (c >>> 1) ^ 0x82f63b78 : c >>> 1
    t[i] = c >>> 0
  }
  return t
})()

/** CRC-32C (Castagnoli), celui des lots d'enregistrements v2. */
export function crc32c(buf: Uint8Array): number {
  let c = 0xffffffff
  for (const b of buf) c = (CRC32C_TABLE[(c ^ b) & 0xff] as number) ^ (c >>> 8)
  return (c ^ 0xffffffff) >>> 0
}

/* ═══════════════════════════════════════════════════ codage élémentaire */

class Writer {
  private parts: Buffer[] = []
  int8(v: number): this {
    const b = Buffer.alloc(1)
    b.writeInt8(v)
    this.parts.push(b)
    return this
  }
  int16(v: number): this {
    const b = Buffer.alloc(2)
    b.writeInt16BE(v)
    this.parts.push(b)
    return this
  }
  int32(v: number): this {
    const b = Buffer.alloc(4)
    b.writeInt32BE(v)
    this.parts.push(b)
    return this
  }
  uint32(v: number): this {
    const b = Buffer.alloc(4)
    b.writeUInt32BE(v >>> 0)
    this.parts.push(b)
    return this
  }
  int64(v: bigint): this {
    const b = Buffer.alloc(8)
    b.writeBigInt64BE(v)
    this.parts.push(b)
    return this
  }
  string(s: string | null): this {
    if (s === null) return this.int16(-1)
    const b = Buffer.from(s, 'utf8')
    this.int16(b.length)
    this.parts.push(b)
    return this
  }
  bytes(b: Buffer | null): this {
    if (b === null) return this.int32(-1)
    this.int32(b.length)
    this.parts.push(b)
    return this
  }
  raw(b: Buffer): this {
    this.parts.push(b)
    return this
  }
  /** Entier à longueur variable, zigzag (enregistrements v2). */
  varint(v: number): this {
    let z = BigInt.asUintN(64, (BigInt(v) << 1n) ^ (BigInt(v) >> 63n))
    const out: number[] = []
    while (z >= 0x80n) {
      out.push(Number((z & 0x7fn) | 0x80n))
      z >>= 7n
    }
    out.push(Number(z))
    this.parts.push(Buffer.from(out))
    return this
  }
  varbytes(b: Buffer | null): this {
    if (b === null) return this.varint(-1)
    this.varint(b.length)
    this.parts.push(b)
    return this
  }
  build(): Buffer {
    return Buffer.concat(this.parts)
  }
}

class Reader {
  o = 0
  constructor(readonly b: Buffer) {}
  private need(n: number): void {
    if (this.o + n > this.b.length) throw new KafkaProtocolError(`réponse tronquée (offset ${String(this.o)} + ${String(n)} > ${String(this.b.length)})`)
  }
  int8(): number {
    this.need(1)
    const v = this.b.readInt8(this.o)
    this.o += 1
    return v
  }
  int16(): number {
    this.need(2)
    const v = this.b.readInt16BE(this.o)
    this.o += 2
    return v
  }
  int32(): number {
    this.need(4)
    const v = this.b.readInt32BE(this.o)
    this.o += 4
    return v
  }
  uint32(): number {
    this.need(4)
    const v = this.b.readUInt32BE(this.o)
    this.o += 4
    return v
  }
  int64(): bigint {
    this.need(8)
    const v = this.b.readBigInt64BE(this.o)
    this.o += 8
    return v
  }
  string(): string | null {
    const n = this.int16()
    if (n < 0) return null
    this.need(n)
    const s = this.b.toString('utf8', this.o, this.o + n)
    this.o += n
    return s
  }
  bytes(): Buffer | null {
    const n = this.int32()
    if (n < 0) return null
    this.need(n)
    const s = this.b.subarray(this.o, this.o + n)
    this.o += n
    return s
  }
  varint(): number {
    let shift = 0n
    let z = 0n
    for (;;) {
      this.need(1)
      const x = this.b[this.o] as number
      this.o += 1
      z |= BigInt(x & 0x7f) << shift
      if ((x & 0x80) === 0) break
      shift += 7n
      if (shift > 63n) throw new KafkaProtocolError('varint trop long')
    }
    return Number((z >> 1n) ^ -(z & 1n))
  }
  varbytes(): Buffer | null {
    const n = this.varint()
    if (n < 0) return null
    this.need(n)
    const s = this.b.subarray(this.o, this.o + n)
    this.o += n
    return s
  }
  array<T>(f: () => T): T[] {
    const n = this.int32()
    const out: T[] = []
    for (let i = 0; i < n; i += 1) out.push(f())
    return out
  }
}

/* ═══════════════════════════════════════════════════════════ erreurs */

export class KafkaProtocolError extends Error {
  constructor(message: string) {
    super(`kafka : ${message}`)
    this.name = 'KafkaProtocolError'
  }
}

/** Erreur renvoyée par le broker (code du protocole). */
export class KafkaBrokerError extends Error {
  constructor(
    readonly code: number,
    readonly where: string,
  ) {
    super(`kafka : ${where} : erreur ${String(code)} (${KAFKA_ERROR_NAMES[code] ?? 'inconnue'})`)
    this.name = 'KafkaBrokerError'
  }
}

const KAFKA_ERROR_NAMES: Record<number, string> = {
  1: 'OFFSET_OUT_OF_RANGE',
  2: 'CORRUPT_MESSAGE',
  3: 'UNKNOWN_TOPIC_OR_PARTITION',
  5: 'LEADER_NOT_AVAILABLE',
  6: 'NOT_LEADER_OR_FOLLOWER',
  7: 'REQUEST_TIMED_OUT',
  19: 'NOT_ENOUGH_REPLICAS',
  20: 'NOT_ENOUGH_REPLICAS_AFTER_APPEND',
  35: 'UNSUPPORTED_VERSION',
  36: 'TOPIC_ALREADY_EXISTS',
  37: 'INVALID_PARTITIONS',
  38: 'INVALID_REPLICATION_FACTOR',
  41: 'NOT_CONTROLLER',
}
export const KAFKA_OFFSET_OUT_OF_RANGE = 1
export const KAFKA_UNKNOWN_TOPIC_OR_PARTITION = 3
export const KAFKA_TOPIC_ALREADY_EXISTS = 36

/* ═══════════════════════════════════════════════════════ une connexion */

const API = { produce: 0, fetch: 1, listOffsets: 2, metadata: 3, createTopics: 19, deleteTopics: 20, deleteRecords: 21 } as const

interface Pending {
  resolve: (b: Buffer) => void
  reject: (e: Error) => void
}

/** Une connexion TCP à un broker ; requêtes en file, réponses dans l'ordre. */
class Connection {
  private socket: net.Socket | null = null
  private connecting: Promise<net.Socket> | null = null
  private pending = new Map<number, Pending>()
  private buffer: Buffer = Buffer.alloc(0)
  private nextId = 1
  constructor(
    readonly host: string,
    readonly port: number,
    readonly clientId: string,
  ) {}

  private open(): Promise<net.Socket> {
    if (this.socket !== null) return Promise.resolve(this.socket)
    if (this.connecting !== null) return this.connecting
    this.connecting = new Promise<net.Socket>((ok, ko) => {
      const s = net.connect({ host: this.host, port: this.port })
      s.setNoDelay(true)
      const echec = (e: Error): void => {
        this.connecting = null
        ko(new KafkaProtocolError(`connexion à ${this.host}:${String(this.port)} : ${e.message}`))
      }
      s.once('error', echec)
      s.once('connect', () => {
        s.off('error', echec)
        s.on('error', (e) => this.fail(e))
        s.on('close', () => this.fail(new Error('connexion fermée')))
        s.on('data', (c: Buffer) => this.onData(c))
        this.socket = s
        this.connecting = null
        ok(s)
      })
    })
    return this.connecting
  }

  private fail(e: Error): void {
    const s = this.socket
    this.socket = null
    this.buffer = Buffer.alloc(0)
    if (s !== null) s.destroy()
    const p = [...this.pending.values()]
    this.pending.clear()
    for (const x of p) x.reject(new KafkaProtocolError(`${this.host}:${String(this.port)} : ${e.message}`))
  }

  private onData(c: Buffer): void {
    this.buffer = this.buffer.length === 0 ? c : Buffer.concat([this.buffer, c])
    while (this.buffer.length >= 4) {
      const n = this.buffer.readInt32BE(0)
      if (this.buffer.length < 4 + n) break
      const frame = this.buffer.subarray(4, 4 + n)
      this.buffer = this.buffer.subarray(4 + n)
      const id = frame.readInt32BE(0)
      const p = this.pending.get(id)
      if (p === undefined) continue
      this.pending.delete(id)
      p.resolve(frame.subarray(4))
    }
  }

  async request(apiKey: number, apiVersion: number, body: Buffer, timeoutMs: number): Promise<Reader> {
    const s = await this.open()
    const id = this.nextId
    this.nextId = this.nextId >= 0x7ffffff0 ? 1 : this.nextId + 1
    const head = new Writer().int16(apiKey).int16(apiVersion).int32(id).string(this.clientId).build()
    const frame = Buffer.concat([head, body])
    const len = Buffer.alloc(4)
    len.writeInt32BE(frame.length)
    const reponse = new Promise<Buffer>((resolve, reject) => {
      const t = setTimeout(() => {
        if (this.pending.delete(id)) reject(new KafkaProtocolError(`délai dépassé (api ${String(apiKey)}, ${String(timeoutMs)} ms)`))
      }, timeoutMs)
      this.pending.set(id, {
        resolve: (b) => {
          clearTimeout(t)
          resolve(b)
        },
        reject: (e) => {
          clearTimeout(t)
          reject(e)
        },
      })
    })
    s.write(Buffer.concat([len, frame]))
    return new Reader(await reponse)
  }

  close(): void {
    const s = this.socket
    this.socket = null
    if (s !== null) s.destroy()
    const p = [...this.pending.values()]
    this.pending.clear()
    for (const x of p) x.reject(new KafkaProtocolError('connexion fermée par le client'))
  }
}

/* ═══════════════════════════════════════════════════ lots d'enregistrements */

export interface KafkaRecordOut {
  readonly key: string | null
  readonly value: string
  readonly headers?: Readonly<Record<string, string>>
}

export interface KafkaRecordIn {
  readonly offset: bigint
  readonly key: string | null
  readonly value: string | null
  readonly headers: Record<string, string>
  readonly timestamp: bigint
}

/** Encode un lot d'enregistrements v2 (non compressé). */
export function encodeRecordBatch(records: readonly KafkaRecordOut[], now: bigint = BigInt(Date.now())): Buffer {
  const corps = new Writer()
  records.forEach((r, i) => {
    const rec = new Writer()
      .int8(0)
      .varint(0)
      .varint(i)
      .varbytes(r.key === null ? null : Buffer.from(r.key, 'utf8'))
      .varbytes(Buffer.from(r.value, 'utf8'))
    const h = Object.entries(r.headers ?? {})
    rec.varint(h.length)
    for (const [k, v] of h) rec.varbytes(Buffer.from(k, 'utf8')).varbytes(Buffer.from(v, 'utf8'))
    const b = rec.build()
    corps.varint(b.length).raw(b)
  })
  // Partie couverte par le CRC : des attributs à la fin.
  const crcPart = new Writer()
    .int16(0) // attributs : pas de compression, horodatage CreateTime
    .int32(records.length - 1)
    .int64(now)
    .int64(now)
    .int64(-1n) // producerId
    .int16(-1) // producerEpoch
    .int32(-1) // baseSequence
    .int32(records.length)
    .raw(corps.build())
    .build()
  const apresLongueur = new Writer().int32(0).int8(2).uint32(crc32c(crcPart)).raw(crcPart).build()
  return new Writer().int64(0n).int32(apresLongueur.length).raw(apresLongueur).build()
}

/** Décode les lots v2 d'une réponse Fetch ; un lot final partiel est ignoré. */
export function decodeRecordBatches(buf: Buffer): KafkaRecordIn[] {
  const out: KafkaRecordIn[] = []
  let o = 0
  while (o + 12 <= buf.length) {
    const baseOffset = buf.readBigInt64BE(o)
    const batchLength = buf.readInt32BE(o + 8)
    if (o + 12 + batchLength > buf.length) break
    const batch = buf.subarray(o + 12, o + 12 + batchLength)
    o += 12 + batchLength
    const r = new Reader(batch)
    r.int32() // partitionLeaderEpoch
    const magic = r.int8()
    if (magic !== 2) throw new KafkaProtocolError(`lot de magic ${String(magic)} non pris en charge (2 attendu)`)
    const crc = r.uint32()
    if (crc32c(batch.subarray(r.o)) !== crc) throw new KafkaProtocolError(`CRC-32C invalide pour le lot à l'offset ${String(baseOffset)}`)
    const attributes = r.int16()
    r.int32() // lastOffsetDelta
    const baseTimestamp = r.int64()
    r.int64() // maxTimestamp
    r.int64() // producerId
    r.int16() // producerEpoch
    r.int32() // baseSequence
    const count = r.int32()
    if ((attributes & 0x20) !== 0) continue // lot de contrôle (transactions)
    const codec = attributes & 0x07
    let data: Buffer = batch.subarray(r.o)
    if (codec === 1) data = gunzipSync(data)
    else if (codec !== 0) throw new KafkaProtocolError(`compression ${String(codec)} non prise en charge (aucune ou gzip)`)
    const rr = new Reader(data)
    for (let i = 0; i < count; i += 1) {
      const len = rr.varint()
      const fin = rr.o + len
      rr.int8() // attributs de l'enregistrement
      const tsDelta = rr.varint()
      const offsetDelta = rr.varint()
      const key = rr.varbytes()
      const value = rr.varbytes()
      const nh = rr.varint()
      const headers: Record<string, string> = {}
      for (let k = 0; k < nh; k += 1) {
        const hk = rr.varbytes()
        const hv = rr.varbytes()
        if (hk !== null) headers[hk.toString('utf8')] = hv === null ? '' : hv.toString('utf8')
      }
      rr.o = fin
      out.push({
        offset: baseOffset + BigInt(offsetDelta),
        key: key === null ? null : key.toString('utf8'),
        value: value === null ? null : value.toString('utf8'),
        headers,
        timestamp: baseTimestamp + BigInt(tsDelta),
      })
    }
  }
  return out
}

/* ════════════════════════════════════════════════════════════ le client */

export interface KafkaClientOptions {
  /** Liste `hôte:port[,hôte:port…]` (KAFKA_BROKERS). */
  readonly brokers: string
  readonly clientId?: string
  readonly requestTimeoutMs?: number
}

export interface FetchResult {
  readonly records: KafkaRecordIn[]
  readonly highWatermark: bigint
}

/**
 * Client d'un broker Kafka pour UNE partition par topic (la partition 0).
 * Chaque instance ouvre ses propres connexions : un consommateur en attente
 * longue (Fetch) ne retarde jamais une publication d'une autre instance.
 */
export class KafkaWireClient {
  private readonly brokers: Array<{ host: string; port: number }>
  private readonly clientId: string
  private readonly timeoutMs: number
  private connections = new Map<string, Connection>()
  private leaders = new Map<string, { host: string; port: number }>()

  constructor(options: KafkaClientOptions) {
    this.brokers = options.brokers
      .split(',')
      .map((x) => x.trim())
      .filter((x) => x.length > 0)
      .map((x) => {
        const i = x.lastIndexOf(':')
        return i < 0 ? { host: x, port: 9092 } : { host: x.slice(0, i), port: Number(x.slice(i + 1)) }
      })
    if (this.brokers.length === 0) throw new KafkaProtocolError(`KAFKA_BROKERS vide ou illisible : ${JSON.stringify(options.brokers)}`)
    this.clientId = options.clientId ?? 'bench-platform-net'
    this.timeoutMs = options.requestTimeoutMs ?? 30_000
  }

  private connection(host: string, port: number): Connection {
    const k = `${host}:${String(port)}`
    let c = this.connections.get(k)
    if (c === undefined) {
      c = new Connection(host, port, this.clientId)
      this.connections.set(k, c)
    }
    return c
  }

  private async bootstrapRequest(apiKey: number, version: number, body: Buffer): Promise<Reader> {
    let derniere: unknown = null
    for (const b of this.brokers) {
      try {
        return await this.connection(b.host, b.port).request(apiKey, version, body, this.timeoutMs)
      } catch (e) {
        derniere = e
      }
    }
    throw derniere instanceof Error ? derniere : new KafkaProtocolError(String(derniere))
  }

  /** Leader de la partition 0 du topic (Metadata v4, sans création de topic). */
  async leader(topic: string): Promise<{ host: string; port: number }> {
    const connu = this.leaders.get(topic)
    if (connu !== undefined) return connu
    const body = new Writer().int32(1).string(topic).int8(0).build()
    const r = await this.bootstrapRequest(API.metadata, 4, body)
    r.int32() // throttle
    const brokers = new Map<number, { host: string; port: number }>()
    for (const b of r.array(() => ({ id: r.int32(), host: r.string() ?? '', port: r.int32(), rack: r.string() }))) brokers.set(b.id, { host: b.host, port: b.port })
    r.string() // cluster_id
    r.int32() // controller_id
    const topics = r.array(() => {
      const error = r.int16()
      const name = r.string()
      r.int8() // is_internal
      const partitions = r.array(() => {
        const perr = r.int16()
        const index = r.int32()
        const leader = r.int32()
        r.array(() => r.int32()) // replica_nodes
        r.array(() => r.int32()) // isr_nodes (offline_replicas : v5 et plus)
        return { perr, index, leader }
      })
      return { error, name, partitions }
    })
    const t = topics.find((x) => x.name === topic)
    if (t === undefined) throw new KafkaBrokerError(KAFKA_UNKNOWN_TOPIC_OR_PARTITION, `metadata ${topic}`)
    if (t.error !== 0) throw new KafkaBrokerError(t.error, `metadata ${topic}`)
    const p = t.partitions.find((x) => x.index === 0)
    if (p === undefined) throw new KafkaBrokerError(KAFKA_UNKNOWN_TOPIC_OR_PARTITION, `metadata ${topic} partition 0`)
    if (p.perr !== 0) throw new KafkaBrokerError(p.perr, `metadata ${topic} partition 0`)
    const l = brokers.get(p.leader)
    if (l === undefined) throw new KafkaBrokerError(5, `metadata ${topic} : leader ${String(p.leader)} inconnu`)
    // Le broker annonce son adresse ; si elle n'est pas joignable telle quelle
    // (nom local), l'adresse d'amorçage la remplace pour un nœud unique.
    const choisi = brokers.size === 1 && this.brokers.length === 1 ? (this.brokers[0] as { host: string; port: number }) : l
    this.leaders.set(topic, choisi)
    return choisi
  }

  private async onLeader(topic: string, apiKey: number, version: number, body: Buffer): Promise<Reader> {
    const l = await this.leader(topic)
    try {
      return await this.connection(l.host, l.port).request(apiKey, version, body, this.timeoutMs)
    } catch (e) {
      this.leaders.delete(topic)
      throw e
    }
  }

  /** Publie des enregistrements sur la partition 0, acquittés par le broker (acks = -1). */
  async produce(topic: string, records: readonly KafkaRecordOut[]): Promise<bigint> {
    if (records.length === 0) return -1n
    const batch = encodeRecordBatch(records)
    const body = new Writer()
      .string(null) // transactional_id
      .int16(-1) // acks
      .int32(this.timeoutMs)
      .int32(1)
      .string(topic)
      .int32(1)
      .int32(0)
      .bytes(batch)
      .build()
    const r = await this.onLeader(topic, API.produce, 3, body)
    let base = -1n
    for (const t of r.array(() => ({ name: r.string(), parts: r.array(() => ({ index: r.int32(), error: r.int16(), base: r.int64(), ts: r.int64() })) }))) {
      for (const p of t.parts) {
        if (p.error !== 0) {
          this.leaders.delete(topic)
          throw new KafkaBrokerError(p.error, `produce ${topic}`)
        }
        base = p.base
      }
    }
    return base
  }

  /** Lit la partition 0 à partir de `offset` ; attend au plus `maxWaitMs` s'il n'y a rien. */
  async fetch(topic: string, offset: bigint, maxWaitMs: number): Promise<FetchResult> {
    const body = new Writer()
      .int32(-1) // replica_id
      .int32(maxWaitMs)
      .int32(1) // min_bytes
      .int32(16 * 1024 * 1024)
      .int8(0) // isolation : read_uncommitted
      .int32(1)
      .string(topic)
      .int32(1)
      .int32(0)
      .int64(offset)
      .int32(8 * 1024 * 1024)
      .build()
    const r = await this.onLeader(topic, API.fetch, 4, body)
    r.int32() // throttle
    let records: KafkaRecordIn[] = []
    let highWatermark = -1n
    const topics = r.array(() => ({
      name: r.string(),
      parts: r.array(() => {
        const index = r.int32()
        const error = r.int16()
        const hw = r.int64()
        r.int64() // last_stable_offset
        const n = r.int32()
        for (let i = 0; i < n; i += 1) {
          r.int64()
          r.int64()
        }
        const recs = r.bytes()
        return { index, error, hw, recs }
      }),
    }))
    for (const t of topics) {
      for (const p of t.parts) {
        if (p.error !== 0) {
          if (p.error !== KAFKA_OFFSET_OUT_OF_RANGE) this.leaders.delete(topic)
          throw new KafkaBrokerError(p.error, `fetch ${topic}@${String(offset)}`)
        }
        highWatermark = p.hw
        if (p.recs !== null) records = records.concat(decodeRecordBatches(p.recs))
      }
    }
    return { records: records.filter((x) => x.offset >= offset), highWatermark }
  }

  /** Premier offset disponible de la partition 0 (ListOffsets v1, temps -2). */
  async earliestOffset(topic: string): Promise<bigint> {
    const body = new Writer().int32(-1).int32(1).string(topic).int32(1).int32(0).int64(-2n).build()
    const r = await this.onLeader(topic, API.listOffsets, 1, body)
    let offset = 0n
    for (const t of r.array(() => ({ name: r.string(), parts: r.array(() => ({ index: r.int32(), error: r.int16(), ts: r.int64(), offset: r.int64() })) }))) {
      for (const p of t.parts) {
        if (p.error !== 0) throw new KafkaBrokerError(p.error, `listOffsets ${topic}`)
        offset = p.offset
      }
    }
    return offset
  }

  /** Dernier offset (high watermark) de la partition 0 (ListOffsets v1, temps -1). */
  async latestOffset(topic: string): Promise<bigint> {
    const body = new Writer().int32(-1).int32(1).string(topic).int32(1).int32(0).int64(-1n).build()
    const r = await this.onLeader(topic, API.listOffsets, 1, body)
    let offset = 0n
    for (const t of r.array(() => ({ name: r.string(), parts: r.array(() => ({ index: r.int32(), error: r.int16(), ts: r.int64(), offset: r.int64() })) }))) {
      for (const p of t.parts) {
        if (p.error !== 0) throw new KafkaBrokerError(p.error, `listOffsets ${topic}`)
        offset = p.offset
      }
    }
    return offset
  }

  /* ── administration des topics (T93) ── */

  /** Tous les topics du broker (Metadata v4, topics = null), hors topics
   *  internes, avec leurs partitions (index et leader, -1 sans leader). */
  async listTopics(): Promise<Array<{ name: string; partitions: Array<{ index: number; leader: number; error: number }> }>> {
    const body = new Writer().int32(-1).int8(0).build()
    const r = await this.bootstrapRequest(API.metadata, 4, body)
    r.int32() // throttle
    r.array(() => ({ id: r.int32(), host: r.string(), port: r.int32(), rack: r.string() }))
    r.string() // cluster_id
    r.int32() // controller_id
    const topics = r.array(() => {
      const error = r.int16()
      const name = r.string() ?? ''
      const internal = r.int8() !== 0
      const partitions = r.array(() => {
        const perr = r.int16()
        const index = r.int32()
        const leader = r.int32()
        r.array(() => r.int32())
        r.array(() => r.int32())
        return { index, leader, error: perr }
      })
      return { error, name, internal, partitions }
    })
    return topics.filter((t) => !t.internal && t.error === 0).map((t) => ({ name: t.name, partitions: t.partitions }))
  }

  /** Crée les topics absents (CreateTopics v4) ; un topic déjà présent n'est
   *  pas une erreur. Rend les noms effectivement créés. */
  async createTopics(names: readonly string[], numPartitions = 1, replicationFactor = 1): Promise<string[]> {
    if (names.length === 0) return []
    const w = new Writer().int32(names.length)
    for (const n of names) w.string(n).int32(numPartitions).int16(replicationFactor).int32(0).int32(0)
    w.int32(this.timeoutMs).int8(0)
    const r = await this.bootstrapRequest(API.createTopics, 4, w.build())
    r.int32() // throttle
    const crees: string[] = []
    for (const t of r.array(() => ({ name: r.string() ?? '', error: r.int16(), message: r.string() }))) {
      if (t.error === 0) crees.push(t.name)
      else if (t.error !== KAFKA_TOPIC_ALREADY_EXISTS) throw new KafkaBrokerError(t.error, `createTopics ${t.name}${t.message === null ? '' : ` : ${t.message}`}`)
    }
    return crees
  }

  /** Supprime les topics (DeleteTopics v3) ; un topic absent n'est pas une erreur. */
  async deleteTopics(names: readonly string[]): Promise<void> {
    if (names.length === 0) return
    const w = new Writer().int32(names.length)
    for (const n of names) w.string(n)
    w.int32(this.timeoutMs)
    const r = await this.bootstrapRequest(API.deleteTopics, 3, w.build())
    r.int32() // throttle
    for (const t of r.array(() => ({ name: r.string() ?? '', error: r.int16() }))) {
      if (t.error !== 0 && t.error !== KAFKA_UNKNOWN_TOPIC_OR_PARTITION) throw new KafkaBrokerError(t.error, `deleteTopics ${t.name}`)
      this.leaders.delete(t.name)
    }
  }

  /** Vide les partitions données d'un topic jusqu'à leur dernier offset
   *  (DeleteRecords v1, offset -1 = high watermark). Nœud unique : la requête
   *  part vers le leader de la partition 0. */
  async deleteAllRecords(topic: string, partitions: readonly number[] = [0]): Promise<void> {
    if (partitions.length === 0) return
    const w = new Writer().int32(1).string(topic).int32(partitions.length)
    for (const p of partitions) w.int32(p).int64(-1n)
    w.int32(this.timeoutMs)
    const r = await this.onLeader(topic, API.deleteRecords, 1, w.build())
    r.int32() // throttle
    for (const t of r.array(() => ({ name: r.string(), parts: r.array(() => ({ index: r.int32(), low: r.int64(), error: r.int16() })) }))) {
      for (const p of t.parts) {
        if (p.error !== 0) {
          this.leaders.delete(topic)
          throw new KafkaBrokerError(p.error, `deleteRecords ${topic}[${String(p.index)}]`)
        }
      }
    }
  }

  close(): void {
    for (const c of this.connections.values()) c.close()
    this.connections.clear()
  }
}
