// ─────────────────────────────────────────────────────────────────────────────
// @bench/activities — T92 (ADR-027 décisions 1 et 2) : le MODÈLE ATTENDU
// F-PLATFORM-NET servi par HTTP et par Kafka (`bench platform-net serve`).
//
// LOGIQUE MÉTIER. Celle de F-PLATFORM, inchangée : `createPlatformModel`
// (@bench/oracle, T70-T72, réexporté par @bench/scenario). Ce module ne fait
// que la TRADUIRE par la correspondance de la référence
// (acceptance/reference-platform-net/correspondance.json, conventions) :
//   - requête HTTP -> enveloppe { id, period, at, op, tenant?, actor?, version?,
//     args } : en-têtes X-Bench-Period, X-Bench-At, X-Actor, X-Api-Version,
//     X-Correlation-Id ; locataire dans le chemin ('default' = aucun) ;
//     arguments GET par paramètres de requête (types du contrat de la
//     période), POST/PUT par corps JSON ; route inactive à la période ou
//     inconnue -> 400 { ok: false, error: 'INVALID_ARGUMENT' }, sans effet ;
//     code HTTP = succès de la route, ou statut du code d'erreur ;
//   - commande sur `<base>.<topic_commande>` -> même enveloppe ; UNE réponse
//     sur `<base>.<topic_resultat>` (clé = locataire, en-tête correlation-id
//     de la commande) ;
//   - succès de issue_invoices / erase_member -> événements sur
//     `<base>.invoices.issued` / `<base>.members.erased`, publiés et acquittés
//     AVANT la réponse, en-tête correlation-id = X-Correlation-Id.
//
// ÉTAT : ENTIÈREMENT DANS LA BASE DE DATABASE_URL. Le modèle est une machine
// déterministe (aucune horloge : l'instant est celui de l'enveloppe) ; la base
// garde le JOURNAL des enveloppes appliquées, dans l'ordre, et le modèle en
// mémoire n'en est qu'une projection, reconstruite au démarrage en rejouant le
// journal. Dans la même transaction que chaque enveloppe : l'offset consommé
// de son topic de commande et les messages à publier (boîte d'envoi). Un
// message n'est marqué envoyé qu'après l'acquittement du broker ; au
// démarrage, la boîte d'envoi est vidée avant toute nouvelle opération. Une
// commande déjà traitée n'est donc ni rejouée (offset en base) ni republiée
// (message marqué). L'arrêt (SIGTERM) termine l'opération en cours avant de
// fermer.
//
// TOPICS : `<base>.<suffixe>`, <base> = nom de la base de DATABASE_URL. Le
// service n'en crée aucun (Metadata sans création automatique).
//
// POSTGRESQL par `psql` (libpq : toutes les formes de DATABASE_URL et
// d'authentification), comme le reste de ce paquet ; KAFKA par le client
// minimal de kafka-wire.ts (aucune bibliothèque dans le lockfile, hors ligne).
// ─────────────────────────────────────────────────────────────────────────────
import { spawn } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import * as http from 'node:http'

import { createPlatformModel, type PlatformModel, type PlatformStep } from '@bench/scenario'

import { KAFKA_OFFSET_OUT_OF_RANGE, KAFKA_UNKNOWN_TOPIC_OR_PARTITION, KafkaBrokerError, KafkaWireClient } from './kafka-wire.js'
import { loadPlatformNetSource, platformNetFrozenRootDir, type PlatformNetOperation, type PlatformNetSource } from './f-platform-net.js'
import { PSQL_MAX_BUFFER } from './psql-buffer.js'

type Json = Record<string, unknown>

const estObjet = (v: unknown): v is Json => v !== null && typeof v === 'object' && !Array.isArray(v)
const numeroPeriode = (p: string): number => {
  const m = /^P(\d{1,2})$/.exec(p)
  return m ? Number(m[1]) : NaN
}

export const PLATFORM_NET_DEFAULT_TENANT = 'default'
export const PLATFORM_NET_KAFKA_CORRELATION_HEADER = 'correlation-id'

/* ═══════════════════════════════════════════════════════════ PostgreSQL */

/** Nom de la base d'une URL PostgreSQL (dernier segment du chemin, décodé). */
export function platformNetDatabaseName(databaseUrl: string): string {
  // Lecture à la main : la forme libpq `postgresql://user@/base?host=/socket`
  // (hôte vide) n'est pas une URL WHATWG valide.
  const m = /^postgres(?:ql)?:\/\/[^/?#]*\/([^?#]*)/.exec(databaseUrl)
  if (m === null) throw new Error(`DATABASE_URL illisible : ${databaseUrl}`)
  let nom = ''
  try {
    nom = decodeURIComponent(m[1] ?? '')
  } catch {
    throw new Error(`DATABASE_URL illisible : ${databaseUrl}`)
  }
  if (nom === '') throw new Error(`DATABASE_URL sans nom de base : ${databaseUrl}`)
  return nom
}

const litteral = (s: string): string => `'${s.replace(/'/g, "''")}'`

class Psql {
  constructor(readonly dsn: string) {}

  /** Exécute un script dans UNE transaction ; rend la sortie (-tA). */
  run(sql: string): Promise<string> {
    return new Promise((ok, ko) => {
      const p = spawn('psql', ['-tAqX', '-v', 'ON_ERROR_STOP=1', '--single-transaction', '-d', this.dsn, '-f', '-'], { stdio: ['pipe', 'pipe', 'pipe'] })
      const out: Buffer[] = []
      const err: Buffer[] = []
      let taille = 0
      p.stdout.on('data', (c: Buffer) => {
        taille += c.length
        if (taille <= PSQL_MAX_BUFFER) out.push(c)
      })
      p.stderr.on('data', (c: Buffer) => err.push(c))
      p.on('error', (e) => ko(new Error(`psql : ${e.message}`)))
      p.on('close', (code) => {
        if (code === 0) ok(Buffer.concat(out).toString('utf8'))
        else ko(new Error(`psql (code ${String(code)}) : ${Buffer.concat(err).toString('utf8').trim().slice(0, 800)}`))
      })
      p.stdin.end(`SET standard_conforming_strings = on;\n${sql}\n`)
    })
  }

  async rows(sql: string): Promise<unknown[]> {
    const out = await this.run(sql)
    return out
      .split('\n')
      .filter((l) => l.length > 0)
      .map((l) => JSON.parse(l) as unknown)
  }
}

const SCHEMA_SQL = `
CREATE TABLE IF NOT EXISTS platform_net_journal (
  seq         bigserial PRIMARY KEY,
  step_id     text NOT NULL,
  step        text NOT NULL,
  recorded_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS platform_net_outbox (
  id        text PRIMARY KEY,
  seq       bigserial,
  topic     text NOT NULL,
  key       text,
  headers   text NOT NULL,
  value     text NOT NULL,
  published boolean NOT NULL DEFAULT false
);
CREATE TABLE IF NOT EXISTS platform_net_offsets (
  topic       text PRIMARY KEY,
  next_offset bigint NOT NULL
);`

/* ═══════════════════════════════════════════════════════ traduction */

interface Sortant {
  readonly id: string
  /** Suffixe du topic. */
  readonly topic: string
  readonly key: string
  readonly headers: Record<string, string>
  readonly value: unknown
}

/** Événements publiés par une opération réussie (forme : topics.json de la référence). */
function evenements(op: PlatformNetOperation, tenant: string, step: PlatformStep, reponse: Json, correlation: string): Sortant[] {
  if (op.evenement === null || reponse['ok'] !== true) return []
  const h = { [PLATFORM_NET_KAFKA_CORRELATION_HEADER]: correlation }
  const at = String(step.at)
  if (op.evenement === 'invoices.issued') {
    const ids = Array.isArray(reponse['invoice_ids']) ? (reponse['invoice_ids'] as unknown[]) : []
    return ids.map((id) => ({ id: randomUUID(), topic: op.evenement as string, key: tenant, headers: h, value: { tenant, month: reponse['month'], invoice_id: id, issued_at: at } }))
  }
  if (op.evenement === 'members.erased') {
    const { ok: _ok, ...reste } = reponse
    return [{ id: randomUUID(), topic: op.evenement, key: tenant, headers: h, value: { tenant, erased_at: at, ...reste } }]
  }
  throw new Error(`F-PLATFORM-NET : événement ${op.evenement} de ${op.operation} sans forme connue`)
}

/** T94 : les événements qu'une opération réussie publie (suffixe du topic,
 *  clé, en-têtes, valeur), tels que le modèle servi les publie. La porte NET
 *  s'en sert comme messages attendus. */
export function platformNetEventsOf(
  op: PlatformNetOperation,
  tenant: string,
  step: PlatformStep,
  reponse: Json,
  correlation: string,
): Array<{ readonly topic: string; readonly key: string; readonly headers: Readonly<Record<string, string>>; readonly value: unknown }> {
  return evenements(op, tenant, step, reponse, correlation).map((m) => ({ topic: m.topic, key: m.key, headers: m.headers, value: m.value }))
}

function correspondreChemin(modele: string, chemin: string): Record<string, string> | null {
  const a = modele.split('/')
  const b = chemin.split('/')
  if (a.length !== b.length) return null
  const params: Record<string, string> = {}
  for (let i = 0; i < a.length; i += 1) {
    const m = /^\{(.+)\}$/.exec(a[i] ?? '')
    if (m) {
      try {
        params[m[1] ?? ''] = decodeURIComponent(b[i] ?? '')
      } catch {
        return null
      }
      if (params[m[1] ?? ''] === '') return null
    } else if (a[i] !== b[i]) return null
  }
  return params
}

/** Type déclaré d'un paramètre de requête par le contrat de la période. */
function typeParametre(contrat: Json | undefined, chemin: string, methode: string, nom: string): unknown {
  const p = estObjet(contrat) && estObjet(contrat['paths']) ? contrat['paths'][chemin] : undefined
  const o = estObjet(p) ? p[methode.toLowerCase()] : undefined
  const params = estObjet(o) && Array.isArray(o['parameters']) ? (o['parameters'] as unknown[]) : []
  for (const x of params) {
    if (estObjet(x) && x['in'] === 'query' && x['name'] === nom && estObjet(x['schema'])) return x['schema']['type']
  }
  return null
}

function decoderParametre(type: unknown, v: string): unknown {
  const types = Array.isArray(type) ? type : [type]
  const numerique = types.includes('integer') || types.includes('number')
  return numerique && /^-?\d+(\.\d+)?$/.test(v) ? Number(v) : v
}

/* ═══════════════════════════════════════════════════════════ le service */

export interface PlatformNetServeOptions {
  readonly port: number
  readonly host?: string
  readonly databaseUrl: string
  readonly kafkaBrokers: string
  /** Racine de référence (correspondance et contrats) ; par défaut la racine gelée. */
  readonly referenceDir?: string
  readonly log?: (line: string) => void
}

export interface PlatformNetServer {
  readonly url: string
  readonly database: string
  /** Étapes rejouées depuis le journal au démarrage. */
  readonly replayed: number
  stop(): Promise<void>
}

class Service {
  private model: PlatformModel = createPlatformModel()
  private chain: Promise<unknown> = Promise.resolve()
  private stopping = false
  private readonly producer: KafkaWireClient
  private readonly consumers: KafkaWireClient[] = []
  private readonly loops: Array<Promise<void>> = []
  private readonly routesHttp: PlatformNetOperation[]
  private readonly parTopic = new Map<string, PlatformNetOperation>()
  replayed = 0

  constructor(
    readonly source: PlatformNetSource,
    readonly db: Psql,
    readonly base: string,
    readonly options: PlatformNetServeOptions,
  ) {
    this.producer = new KafkaWireClient({ brokers: options.kafkaBrokers, clientId: `platform-net-${base}` })
    this.routesHttp = source.operations.filter((o) => o.transport === 'http')
    for (const o of source.operations) if (o.transport === 'topic' && o.topicCommande !== undefined) this.parTopic.set(o.topicCommande, o)
  }

  private log(s: string): void {
    this.options.log?.(s)
  }

  private topicComplet(suffixe: string): string {
    return `${this.base}.${suffixe}`
  }

  /** Sérialise toute opération qui touche l'état (un seul écrivain, ordre total). */
  exclusive<T>(f: () => Promise<T>): Promise<T> {
    const r = this.chain.then(f, f)
    this.chain = r.catch(() => undefined)
    return r
  }

  async init(): Promise<void> {
    await this.db.run(SCHEMA_SQL)
    await this.rebuild()
    await this.flushOutbox()
  }

  /** Reconstruit le modèle en rejouant le journal de la base. */
  private async rebuild(): Promise<void> {
    const steps = await this.db.rows('SELECT step FROM platform_net_journal ORDER BY seq;')
    const m = createPlatformModel()
    for (const s of steps) m.apply(s as PlatformStep)
    this.model = m
    this.replayed = steps.length
  }

  /** Publie les messages en attente, dans l'ordre, puis les marque envoyés. */
  private async flushOutbox(): Promise<void> {
    const rows = await this.db.rows(
      'SELECT json_build_array(id, topic, key, headers, value)::text FROM platform_net_outbox WHERE NOT published ORDER BY seq;',
    )
    const msgs: Sortant[] = rows.map((r) => {
      const [id, topic, key, headers, value] = r as [string, string, string | null, string, string]
      return { id, topic, key: key ?? PLATFORM_NET_DEFAULT_TENANT, headers: JSON.parse(headers) as Record<string, string>, value: JSON.parse(value) as unknown }
    })
    if (msgs.length > 0) this.log(`boîte d'envoi : ${String(msgs.length)} message(s) en attente republiés`)
    await this.publish(msgs)
  }

  private async publish(msgs: readonly Sortant[]): Promise<void> {
    if (msgs.length === 0) return
    for (const m of msgs) {
      await this.producer.produce(this.topicComplet(m.topic), [{ key: m.key, value: JSON.stringify(m.value), headers: m.headers }])
    }
    await this.db.run(`UPDATE platform_net_outbox SET published = true WHERE id IN (${msgs.map((m) => litteral(m.id)).join(', ')});`)
  }

  /**
   * Persiste, dans UNE transaction, l'enveloppe appliquée (null : refus sans
   * effet), l'offset consommé et les messages à publier ; publie ensuite les
   * messages, acquittés par le broker, et les marque envoyés.
   */
  private async commit(step: PlatformStep | null, sortants: Sortant[], offset: { topic: string; next: bigint } | null): Promise<void> {
    const sql: string[] = []
    if (step !== null) sql.push(`INSERT INTO platform_net_journal (step_id, step) VALUES (${litteral(String(step.id ?? ''))}, ${litteral(JSON.stringify(step))});`)
    if (offset !== null) {
      sql.push(
        `INSERT INTO platform_net_offsets (topic, next_offset) VALUES (${litteral(offset.topic)}, ${offset.next.toString()}) ON CONFLICT (topic) DO UPDATE SET next_offset = EXCLUDED.next_offset;`,
      )
    }
    for (const m of sortants) {
      sql.push(
        `INSERT INTO platform_net_outbox (id, topic, key, headers, value) VALUES (${litteral(m.id)}, ${litteral(m.topic)}, ${litteral(m.key)}, ${litteral(JSON.stringify(m.headers))}, ${litteral(JSON.stringify(m.value))});`,
      )
    }
    if (sql.length === 0) return
    try {
      await this.db.run(sql.join('\n'))
    } catch (e) {
      // L'état en mémoire a peut-être avancé sans la base : il est reconstruit.
      if (step !== null) await this.rebuild()
      throw e
    }
    await this.publish(sortants)
  }

  /* ── HTTP ─────────────────────────────────────────────────────────────── */

  private statutDe(reponse: Json, succes: number): number {
    if (reponse['ok'] === true) return succes
    const e = reponse['error']
    const code = typeof e === 'string' ? e : estObjet(e) && typeof e['code'] === 'string' ? e['code'] : 'INVALID_ARGUMENT'
    return this.source.statuts[code] ?? 500
  }

  async handle(req: http.IncomingMessage, corps: Buffer): Promise<{ statut: number; corps: unknown }> {
    const url = new URL(req.url ?? '/', 'http://platform-net')
    if (req.method === 'GET' && url.pathname === '/health') return { statut: 200, corps: { ok: true } }
    const h = (n: string): string | undefined => {
      const v = req.headers[n.toLowerCase()]
      return Array.isArray(v) ? v[0] : v
    }
    const invalide = { statut: this.source.statuts['INVALID_ARGUMENT'] ?? 400, corps: { ok: false, error: 'INVALID_ARGUMENT' } }
    const periode = h('X-Bench-Period') ?? ''
    const n = numeroPeriode(periode)
    let route: PlatformNetOperation | null = null
    let params: Record<string, string> = {}
    for (const r of this.routesHttp) {
      if (r.methode !== req.method || !(r.entre <= n)) continue
      const p = correspondreChemin(r.chemin ?? '', url.pathname)
      if (p !== null) {
        route = r
        params = p
        break
      }
    }
    if (route === null) return invalide
    let args: Json = {}
    if (route.methode === 'GET') {
      for (const [k, v] of url.searchParams) args[k] = decoderParametre(typeParametre(this.source.contrats.get(n), route.chemin ?? '', 'GET', k), v)
    } else {
      const brut = corps.toString('utf8')
      let lu: unknown = {}
      if (brut.trim().length > 0) {
        try {
          lu = JSON.parse(brut) as unknown
        } catch {
          return invalide
        }
      }
      if (!estObjet(lu)) return invalide
      args = lu
    }
    const correlation = h('X-Correlation-Id') ?? `http-${randomUUID()}`
    const tenant = params['tenant'] ?? PLATFORM_NET_DEFAULT_TENANT
    const step: Json = { id: correlation, period: periode, at: h('X-Bench-At') ?? '', op: route.operation }
    if (params['tenant'] !== undefined && params['tenant'] !== PLATFORM_NET_DEFAULT_TENANT) step['tenant'] = params['tenant']
    const acteur = h('X-Actor')
    if (acteur !== undefined) step['actor'] = acteur
    const version = h('X-Api-Version')
    if (version !== undefined) step['version'] = version
    step['args'] = args
    const op = route
    const reponse = await this.exclusive(async () => {
      if (this.stopping) throw new Error('service en cours d\'arrêt')
      const s = step as unknown as PlatformStep
      let r: Json
      try {
        r = this.model.apply(s) as unknown as Json
      } catch (e) {
        await this.rebuild()
        throw e
      }
      await this.commit(s, evenements(op, tenant, s, r, correlation), null)
      return r
    })
    return { statut: this.statutDe(reponse, op.succes ?? 200), corps: reponse }
  }

  /* ── commandes par topic ─────────────────────────────────────────────── */

  private async offsetEnBase(suffixe: string): Promise<bigint> {
    const rows = await this.db.rows(`SELECT json_build_array(next_offset::text)::text FROM platform_net_offsets WHERE topic = ${litteral(suffixe)};`)
    const r = rows[0]
    return Array.isArray(r) && typeof r[0] === 'string' ? BigInt(r[0]) : 0n
  }

  private async traiterCommande(op: PlatformNetOperation, offset: bigint, key: string | null, headers: Record<string, string>, valeur: string | null): Promise<void> {
    const correlation = headers[PLATFORM_NET_KAFKA_CORRELATION_HEADER] ?? `${op.topicCommande ?? ''}@${offset.toString()}`
    let v: unknown = null
    try {
      v = valeur === null ? null : (JSON.parse(valeur) as unknown)
    } catch {
      v = null
    }
    const tenant = estObjet(v) && typeof v['tenant'] === 'string' && v['tenant'] !== '' ? v['tenant'] : (key ?? PLATFORM_NET_DEFAULT_TENANT)
    let step: Json | null = null
    let reponse: Json = { ok: false, error: 'INVALID_ARGUMENT' }
    if (estObjet(v) && typeof v['period'] === 'string' && numeroPeriode(v['period']) >= op.entre) {
      step = { id: correlation, period: v['period'], at: typeof v['at'] === 'string' ? v['at'] : '', op: op.operation }
      if (tenant !== PLATFORM_NET_DEFAULT_TENANT) step['tenant'] = tenant
      if (typeof v['actor'] === 'string') step['actor'] = v['actor']
      if (typeof v['version'] === 'string') step['version'] = v['version']
      step['args'] = estObjet(v['args']) ? v['args'] : {}
      reponse = this.model.apply(step as unknown as PlatformStep) as unknown as Json
    }
    const resultat: Sortant = {
      id: randomUUID(),
      topic: op.topicResultat ?? '',
      key: tenant,
      headers: { [PLATFORM_NET_KAFKA_CORRELATION_HEADER]: correlation },
      value: reponse,
    }
    const s = step as unknown as PlatformStep | null
    const sortants = [...(s === null ? [] : evenements(op, tenant, s, reponse, correlation)), resultat]
    await this.commit(s, sortants, { topic: op.topicCommande ?? '', next: offset + 1n })
  }

  private async boucle(op: PlatformNetOperation): Promise<void> {
    const suffixe = op.topicCommande ?? ''
    const topic = this.topicComplet(suffixe)
    const client = new KafkaWireClient({ brokers: this.options.kafkaBrokers, clientId: `platform-net-${this.base}-${suffixe}` })
    this.consumers.push(client)
    let offset = await this.offsetEnBase(suffixe)
    let absentSignale = false
    while (!this.stopping) {
      try {
        const r = await client.fetch(topic, offset, 500)
        absentSignale = false
        for (const rec of r.records) {
          if (this.stopping) break
          await this.exclusive(async () => {
            if (this.stopping) return
            await this.traiterCommande(op, rec.offset, rec.key, rec.headers, rec.value)
            offset = rec.offset + 1n
          })
        }
      } catch (e) {
        if (this.stopping) break
        if (e instanceof KafkaBrokerError && e.code === KAFKA_OFFSET_OUT_OF_RANGE) {
          const debut = await client.earliestOffset(topic).catch(() => offset)
          this.log(`${topic} : offset ${offset.toString()} hors de la partition, reprise à ${debut.toString()}`)
          offset = debut > offset ? debut : offset
          continue
        }
        if (!(e instanceof KafkaBrokerError && e.code === KAFKA_UNKNOWN_TOPIC_OR_PARTITION) || !absentSignale) {
          this.log(`${topic} : ${e instanceof Error ? e.message : String(e)} ; nouvel essai`)
        }
        absentSignale = e instanceof KafkaBrokerError && e.code === KAFKA_UNKNOWN_TOPIC_OR_PARTITION
        await new Promise((ok) => setTimeout(ok, 1000))
      }
    }
  }

  startConsumers(): void {
    for (const op of this.parTopic.values()) {
      this.loops.push(
        this.boucle(op).catch((e: unknown) => {
          this.log(`consommateur ${op.topicCommande ?? ''} arrêté : ${e instanceof Error ? e.message : String(e)}`)
        }),
      )
    }
  }

  async stop(): Promise<void> {
    this.stopping = true
    await this.chain.catch(() => undefined)
    await Promise.race([Promise.all(this.loops), new Promise((ok) => setTimeout(ok, 3000))])
    for (const c of this.consumers) c.close()
    this.producer.close()
  }
}

/**
 * Démarre le modèle attendu F-PLATFORM-NET : schéma de la base, rejeu du
 * journal, boîte d'envoi vidée, consommateurs des topics de commande, puis
 * écoute HTTP (GET /health = 200 dès que le service est prêt).
 */
export async function servePlatformNet(options: PlatformNetServeOptions): Promise<PlatformNetServer> {
  const source = loadPlatformNetSource(options.referenceDir ?? platformNetFrozenRootDir())
  if (source.contrats.size === 0) throw new Error(`F-PLATFORM-NET : la référence ${source.dir} ne porte pas les contrats de période (contracts/)`)
  const base = platformNetDatabaseName(options.databaseUrl)
  const service = new Service(source, new Psql(options.databaseUrl), base, options)
  await service.init()
  service.startConsumers()

  const serveur = http.createServer((req, res) => {
    const morceaux: Buffer[] = []
    req.on('data', (c: Buffer) => morceaux.push(c))
    req.on('end', () => {
      service
        .handle(req, Buffer.concat(morceaux))
        .then(
          (r) => r,
          (e: unknown) => ({ statut: 500, corps: { ok: false, error: 'INTERNAL', message: e instanceof Error ? e.message : String(e) } }),
        )
        .then((r) => {
          const b = JSON.stringify(r.corps)
          res.writeHead(r.statut, { 'content-type': 'application/json', 'content-length': Buffer.byteLength(b) })
          res.end(b)
        })
    })
  })
  const host = options.host ?? '127.0.0.1'
  await new Promise<void>((ok, ko) => {
    serveur.once('error', ko)
    serveur.listen(options.port, host, () => {
      serveur.off('error', ko)
      ok()
    })
  })
  const adresse = serveur.address()
  const port = typeof adresse === 'object' && adresse !== null ? adresse.port : options.port
  options.log?.(`platform-net : prêt sur http://${host}:${String(port)} (base ${base}, ${String(service.replayed)} étape(s) rejouée(s))`)
  let arret: Promise<void> | null = null
  return {
    url: `http://${host}:${String(port)}`,
    database: base,
    replayed: service.replayed,
    stop: () => {
      arret ??= (async () => {
        const ferme = new Promise<void>((ok) => serveur.close(() => ok()))
        serveur.closeIdleConnections()
        await service.stop()
        serveur.closeAllConnections()
        await ferme
      })()
      return arret
    },
  }
}
