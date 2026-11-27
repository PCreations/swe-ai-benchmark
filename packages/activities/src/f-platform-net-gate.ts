// ─────────────────────────────────────────────────────────────────────────────
// @bench/activities — T94 (ADR-027 décision 2, ADR-025) : le CONTRÔLE EN BOÎTE
// NOIRE d'une période F-PLATFORM-NET, joué par HTTP et par les topics contre le
// service du candidat, avec des redémarrages imposés (contrat fixé par la
// section II de acceptance/T94.spec.ts).
//
//   PLAN (graine s, période n). Les séquences ciblées de T74
//     (`generatePlatformTargetedSequences`, ordre des index) puis les flux
//     différentiels (`generatePlatformDifferentialStreams`, ordre des index) ;
//     chacun joué EN ENTIER depuis un état vide (service arrêté,
//     `resetTrajectoryService`, `npm start`). Attendu : la réponse du modèle
//     F-PLATFORM (`expect` des séquences ciblées, modèle neuf rejoué pas à pas
//     pour les flux), traduite par la correspondance gelée (statut HTTP), plus
//     les messages des topics d'événement (forme du modèle servi de T92). Un
//     pas dont le verbe et le chemin traduits ne sont pas une route du contrat
//     de la période (opération pas encore introduite ou inconnue) attend 404,
//     corps libre (convention route_absente, révision SC-010).
//   TRADUCTION (révision du 14/11/2026, SC-010) : celle des flows de la racine
//     NET -- identifiant dans le chemin sous le nom de la version du pas,
//     forme collection sans identifiant naturel (P24), en-têtes
//     X-Request-Time, X-Actor, X-Api-Version, X-Correlation-Id et AUCUN autre
//     (ni période, ni X-Bench-*) ; commande sur topic sans période.
//   REDÉMARRAGES. De 1 à 3 points (scénario r, pas p), fonction de la SEULE
//     graine et de la période, au plus un par scénario, tirés parmi les points
//     DISCRIMINANTS : 1 <= p < longueur, et rejouer les pas p.. sur un modèle
//     neuf change au moins une réponse attendue. Au point, après la réponse au
//     pas p (compté depuis 1), le service est arrêté puis relancé SANS remise à
//     zéro.
//   BOÎTE NOIRE. Rien n'est lu de la base du candidat : seules les réponses
//     HTTP et les messages des topics de la trajectoire sont observés.
//   RAPPORT. Une entrée par clause rouge (la plus courte reproduction) :
//     { id, text, kind, steps, expected, received, message? } ; `steps` en
//     requêtes HTTP (forme des flows de la racine NET), commandes sur topic et
//     `{ redemarrage: true }` à leur place. Un service qui ne démarre pas arrête
//     le contrôle : seule l'entrée `service:demarrage` est rendue.
//
// Exports : `controlPlatformNetPeriod` (A3 : rien n'est persisté, rien ne reste
// ouvert au retour), `playPlatformNetControl` (le même contrôle, avec le détail
// par scénario dont la note de contrôle a besoin), `platformNetRestartPoints`
// et `writePlatformNetQaReport`.
// ─────────────────────────────────────────────────────────────────────────────
import { createHash, randomUUID } from 'node:crypto'
import { execFileSync } from 'node:child_process'
import * as fs from 'node:fs'
import * as http from 'node:http'
import * as path from 'node:path'

import {
  diagnosePlatformDivergence,
  generatePlatformDifferentialStreams,
  generatePlatformTargetedSequences,
  platformCanonicalJson,
  platformExpectedResponses,
  type PlatformCheckStep,
  type PlatformStep,
} from '@bench/scenario'

import {
  CANDIDATE_SERVICE_NOT_READY,
  CandidateServiceNotReadyError,
  resetTrajectoryService,
  startCandidateService,
  type CandidateService,
  type TrajectoryService,
} from './candidate-service.js'
import {
  loadPlatformNetSource,
  matchPlatformNetRoute,
  platformNetFrozenRootDir,
  platformNetIdentifierName,
  type PlatformNetOperation,
  type PlatformNetSource,
} from './f-platform-net.js'
import { PLATFORM_NET_DEFAULT_TENANT, PLATFORM_NET_KAFKA_CORRELATION_HEADER, platformNetEventsOf } from './f-platform-net-service.js'
import { KafkaWireClient, type KafkaRecordIn } from './kafka-wire.js'

type Json = Record<string, unknown>

export const PLATFORM_NET_QA_REPORT_SCHEMA = 'bench.platform-net.qa_report/1'
/** Identifiant de la clause rouge d'un service qui ne démarre pas (II.2.f). */
export const PLATFORM_NET_SERVICE_START_CLAUSE = 'service:demarrage'
export const PLATFORM_NET_SERVICE_START_TEXT =
  "Le service démarre par `npm start`, avec PORT, DATABASE_URL et KAFKA_BROKERS, et répond 200 à GET /health dans le délai déclaré (docs/service.md), au début de chaque scénario et après chaque redémarrage."
/** II.2.d : au plus 3 redémarrages au milieu d'une étape. */
export const PLATFORM_NET_RESTARTS_MAX = 3
const SERVICE_OUTPUT_MAX_CHARS = 4000
/** Attente des messages d'événement attendus après la réponse (ms). */
const EVENT_WAIT_MS = 2000
/** Attente de la réponse d'une commande sur topic (ms). */
const COMMAND_WAIT_MS = 15_000

const estObjet = (v: unknown): v is Json => v !== null && typeof v === 'object' && !Array.isArray(v)
const nn = (n: number): string => String(n).padStart(2, '0')
const canon = platformCanonicalJson

/* ═══════════════════════════════════════════════════════════ la source */

interface NetSourceView {
  readonly source: PlatformNetSource
  readonly parOperation: ReadonlyMap<string, PlatformNetOperation>
  /** `forme` de chaque topic de topics.json, telle quelle. */
  readonly formes: ReadonlyMap<string, unknown>
}

let sourceCache: NetSourceView | null = null
function netSource(): NetSourceView {
  if (sourceCache !== null) return sourceCache
  const dir = platformNetFrozenRootDir()
  const source = loadPlatformNetSource(dir)
  const parOperation = new Map(source.operations.map((o) => [o.operation, o]))
  const formes = new Map<string, unknown>()
  try {
    const t = JSON.parse(fs.readFileSync(path.join(dir, 'topics.json'), 'utf8')) as unknown
    const topics = estObjet(t) && Array.isArray(t['topics']) ? (t['topics'] as unknown[]) : []
    for (const x of topics) if (estObjet(x) && typeof x['nom'] === 'string') formes.set(x['nom'], x['forme'])
  } catch {
    /* topics.json illisible : la forme sera null */
  }
  sourceCache = { source, parOperation, formes }
  return sourceCache
}

function statutHttp(src: PlatformNetSource, reponse: Json, succes: number): number {
  if (reponse['ok'] === true) return succes
  const e = reponse['error']
  const code = typeof e === 'string' ? e : estObjet(e) && typeof e['code'] === 'string' ? e['code'] : 'INVALID_ARGUMENT'
  return src.statuts[code] ?? 500
}

/* ═══════════════════════════════════════════════════════════ le plan */

export interface PlatformNetScenario {
  readonly kind: 'targeted' | 'differential'
  readonly index: number
  /** Ciblé : la clause visée ; différentiel : null. */
  readonly clause: string | null
  readonly steps: readonly PlatformCheckStep[]
  /** Réponse F-PLATFORM attendue à chaque pas, sans perte d'état. */
  readonly expected: readonly Json[]
}

export interface PlatformNetRestartPoint {
  /** Rang du scénario dans le plan, à partir de 0. */
  readonly scenario: number
  /** Nombre de pas joués avant le redémarrage (1 <= after < longueur). */
  readonly after: number
}

export interface PlatformNetPlan {
  readonly period: number
  readonly seed: string
  readonly scenarios: readonly PlatformNetScenario[]
  readonly restarts: readonly PlatformNetRestartPoint[]
}

function scenariosOf(n: number, seed: string): PlatformNetScenario[] {
  const out: PlatformNetScenario[] = []
  const ciblees = [...generatePlatformTargetedSequences({ period: n, seed }).sequences].sort((a, b) => a.index - b.index)
  for (const s of ciblees) out.push({ kind: 'targeted', index: s.index, clause: s.clause, steps: s.steps, expected: s.steps.map((x) => x.expect.response) })
  const flux = [...generatePlatformDifferentialStreams({ period: n, seed }).streams].sort((a, b) => a.index - b.index)
  for (const s of flux) out.push({ kind: 'differential', index: s.index, clause: null, steps: s.steps, expected: platformExpectedResponses(n, s.steps) })
  return out
}

/** Suite pseudo-aléatoire déterministe (sha256 en mode compteur) d'une chaîne. */
function tirages(graine: string): () => number {
  let compteur = 0
  let bloc = Buffer.alloc(0)
  let pos = 0
  return () => {
    if (pos + 4 > bloc.length) {
      bloc = createHash('sha256').update(`${graine}|${String(compteur)}`, 'utf8').digest()
      compteur += 1
      pos = 0
    }
    const v = bloc.readUInt32BE(pos)
    pos += 4
    return v
  }
}

function melanger<T>(xs: readonly T[], tirer: () => number): T[] {
  const a = [...xs]
  for (let i = a.length - 1; i > 0; i -= 1) {
    const j = tirer() % (i + 1)
    const t = a[i] as T
    a[i] = a[j] as T
    a[j] = t
  }
  return a
}

/** Perdre l'état après `p` pas (pas suivants rejoués sur un modèle neuf) change-t-il une réponse attendue ? */
function discriminant(n: number, sc: PlatformNetScenario, p: number): boolean {
  const neuf = platformExpectedResponses(n, sc.steps.slice(p))
  for (let j = 0; j < neuf.length; j += 1) if (canon(neuf[j]) !== canon(sc.expected[p + j])) return true
  return false
}

/**
 * II.2.d : les points de redémarrage d'un plan, fonction de la SEULE graine et
 * de la période : de 1 à 3 (nombre tiré de la graine), au plus un par scénario,
 * chacun discriminant. Triés par (scénario, pas).
 */
export function platformNetRestartPoints(n: number, seed: string, scenarios: readonly PlatformNetScenario[]): PlatformNetRestartPoint[] {
  const tirer = tirages(`t94-redemarrages|P${nn(n)}|${seed}`)
  const voulus = 1 + (tirer() % PLATFORM_NET_RESTARTS_MAX)
  const out: PlatformNetRestartPoint[] = []
  for (const r of melanger(scenarios.map((_, i) => i), tirer)) {
    if (out.length >= voulus) break
    const sc = scenarios[r] as PlatformNetScenario
    if (sc.steps.length < 2) continue
    const positions = melanger(
      Array.from({ length: sc.steps.length - 1 }, (_, i) => i + 1),
      tirer,
    )
    const p = positions.find((x) => discriminant(n, sc, x))
    if (p !== undefined) out.push({ scenario: r, after: p })
  }
  return out.sort((a, b) => a.scenario - b.scenario || a.after - b.after)
}

/** Le plan d'une graine à la période n (scénarios, attendus, redémarrages). */
export function platformNetControlPlan(n: number, seed: string): PlatformNetPlan {
  const scenarios = scenariosOf(n, seed)
  return { period: n, seed, scenarios, restarts: platformNetRestartPoints(n, seed, scenarios) }
}

/* ═══════════════════════════════════════════════════════ la traduction */

export interface PlatformNetHttpStep {
  readonly methode: string
  readonly chemin: string
  readonly requete: ReadonlyArray<readonly [string, string]>
  readonly en_tetes: Readonly<Record<string, string>>
  readonly corps: unknown
}

export interface PlatformNetTopicStep {
  readonly nom: string
  readonly cle: string
  readonly en_tetes: Readonly<Record<string, string>>
  readonly valeur: unknown
}

export type PlatformNetReportStep =
  | { readonly http: PlatformNetHttpStep }
  | { readonly topic: PlatformNetTopicStep }
  | { readonly redemarrage: true }

interface Traduit {
  readonly op: PlatformNetOperation | undefined
  /** HTTP : la requête désigne-t-elle une route du contrat de la période ? (sinon 404 attendu) */
  readonly routePresente: boolean
  readonly tenant: string
  readonly step: PlatformNetReportStep
  readonly correlation: string
  /** Commande sur topic : nom complet du topic de résultat. */
  readonly resultat: string | null
}

/** T92 II.3 : un pas F-PLATFORM en requête HTTP (ou commande sur `<base>.<topic>`). */
function traduire(n: number, s: PlatformCheckStep, topicPrefix: string): Traduit {
  const { parOperation } = netSource()
  const op = parOperation.get(s.op)
  const tenant = s.tenant ?? PLATFORM_NET_DEFAULT_TENANT
  const correlation = randomUUID()
  if (op !== undefined && op.transport === 'topic') {
    // Aucune période dans la commande (révision SC-010).
    const valeur: Json = { at: s.at, tenant }
    if (s.actor !== undefined) valeur['actor'] = s.actor
    if (s.version !== undefined) valeur['version'] = s.version
    valeur['args'] = s.args
    return {
      op,
      routePresente: op.entre <= n,
      tenant,
      correlation,
      resultat: `${topicPrefix}.${op.topicResultat ?? ''}`,
      step: { topic: { nom: `${topicPrefix}.${op.topicCommande ?? ''}`, cle: tenant, en_tetes: { [PLATFORM_NET_KAFKA_CORRELATION_HEADER]: correlation }, valeur } },
    }
  }
  const methode = op?.methode ?? 'POST'
  let gabarit = op?.chemin ?? `/tenants/{tenant}/${s.op}`
  const args: Json = { ...s.args }
  const id = op?.identifiant ?? null
  if (op !== undefined && id !== null) {
    // Identifiant dans le chemin, sous le nom de la version du pas ; sans lui,
    // la forme collection (à partir de P24), tous les arguments tels quels ;
    // sans forme collection à cette période, un segment vide : route absente.
    const nom = platformNetIdentifierName(id, n, s.version)
    const v = args[nom]
    const fc = op.formeCollection
    if (typeof v === 'string' && v !== '') {
      gabarit = gabarit.replace(`{${id.parametre}}`, encodeURIComponent(v))
      delete args[nom]
    } else if (fc !== null && fc.entre <= n) {
      gabarit = fc.chemin
    } else {
      gabarit = gabarit.replace(`{${id.parametre}}`, '')
    }
  }
  const chemin = gabarit.replace('{tenant}', encodeURIComponent(tenant))
  const sansCorps = methode === 'GET' || methode === 'DELETE'
  const requete: Array<readonly [string, string]> = sansCorps ? Object.entries(args).map(([k, v]) => [k, typeof v === 'string' ? v : String(v)] as const) : []
  const en_tetes: Record<string, string> = { 'X-Request-Time': s.at }
  if (s.actor !== undefined) en_tetes['X-Actor'] = s.actor
  if (s.version !== undefined) en_tetes['X-Api-Version'] = s.version
  en_tetes['X-Correlation-Id'] = correlation
  const routePresente = matchPlatformNetRoute(netSource().source, n, methode, chemin) !== null
  return { op, routePresente, tenant, correlation, resultat: null, step: { http: { methode, chemin, requete, en_tetes, corps: sansCorps ? null : args } } }
}

/* ═══════════════════════════════════════════════════════════ le jeu */

export interface PlatformNetMessage {
  readonly cle: string | null
  readonly en_tetes: Readonly<Record<string, string>>
  readonly valeur: unknown
}

export interface PlatformNetMessageGap {
  /** Nom complet `<base>.<suffixe>`. */
  readonly topic: string
  /** La `forme` de ce topic dans topics.json, telle quelle. */
  readonly forme: unknown
  readonly attendus: readonly PlatformNetMessage[]
  readonly recus: readonly PlatformNetMessage[]
}

/** Une entrée du rapport de QA (II.2.e). */
export interface PlatformNetQaReportEntry {
  readonly id: string
  readonly text: string
  readonly kind: 'targeted' | 'differential' | 'service'
  readonly steps: readonly PlatformNetReportStep[]
  readonly expected: unknown
  readonly received: unknown
  readonly message?: PlatformNetMessageGap
}

interface Recu {
  readonly statut: number | null
  readonly corps: unknown
}

interface Echec {
  readonly stepIndex: number
  readonly steps: readonly PlatformNetReportStep[]
  readonly expected: Recu
  readonly received: Recu
  readonly message: PlatformNetMessageGap | null
}

export interface PlatformNetScenarioOutcome {
  readonly kind: PlatformNetScenario['kind']
  readonly index: number
  readonly clause: string | null
  /** false : joué entièrement sans écart ; true : au moins un pas en échec (ou non joué). */
  readonly failed: boolean
}

export interface PlatformNetControlDetail {
  readonly red: readonly string[]
  readonly entries: readonly PlatformNetQaReportEntry[]
  readonly restarts: readonly PlatformNetRestartPoint[]
  readonly scenarios: readonly PlatformNetScenarioOutcome[]
  /** Le service n'a pas démarré : le contrôle s'est arrêté. */
  readonly serviceFailure: boolean
}

class Partie {
  private instance: CandidateService | null = null
  private agent: http.Agent | null = null
  private kafka: KafkaWireClient | null = null

  constructor(
    readonly workspaceDir: string,
    readonly service: TrajectoryService,
    readonly sourceEnv: Readonly<Record<string, string | undefined>> | undefined,
  ) {}

  private k(): KafkaWireClient {
    this.kafka ??= new KafkaWireClient({ brokers: this.service.kafkaBrokers, clientId: `bench-qa-${this.service.database}` })
    return this.kafka
  }

  async demarrer(): Promise<void> {
    this.instance = await startCandidateService({
      workspaceDir: this.workspaceDir,
      service: this.service,
      ...(this.sourceEnv !== undefined ? { sourceEnv: this.sourceEnv } : {}),
    })
    this.agent = new http.Agent({ keepAlive: true, maxSockets: 1 })
  }

  async arreter(): Promise<void> {
    this.agent?.destroy()
    this.agent = null
    const i = this.instance
    this.instance = null
    if (i !== null) await i.stop()
  }

  async etatVide(): Promise<void> {
    await this.arreter()
    await resetTrajectoryService(this.service)
    await this.demarrer()
  }

  fermer(): void {
    this.kafka?.close()
    this.kafka = null
  }

  private envoyerHttp(h: PlatformNetHttpStep): Promise<Recu> {
    const i = this.instance
    if (i === null) return Promise.resolve({ statut: 0, corps: { erreur: 'service arrêté' } })
    const q = new URLSearchParams(h.requete.map(([a, b]): [string, string] => [a, b])).toString()
    const corps = h.methode === 'GET' || h.corps === null ? null : Buffer.from(JSON.stringify(h.corps), 'utf8')
    const headers: Record<string, string | number> = { ...h.en_tetes }
    if (corps !== null) {
      headers['content-type'] = 'application/json'
      headers['content-length'] = corps.length
    }
    return new Promise((ok) => {
      const req = http.request(
        { host: '127.0.0.1', port: i.port, method: h.methode, path: `${h.chemin}${q === '' ? '' : `?${q}`}`, headers, agent: this.agent ?? false },
        (res) => {
          const morceaux: Buffer[] = []
          res.on('data', (c: Buffer) => morceaux.push(c))
          res.on('end', () => {
            const texte = Buffer.concat(morceaux).toString('utf8')
            let v: unknown = texte
            try {
              v = JSON.parse(texte) as unknown
            } catch {
              /* corps non JSON, gardé tel quel */
            }
            ok({ statut: res.statusCode ?? 0, corps: v })
          })
          res.on('error', (e) => ok({ statut: 0, corps: { erreur: e.message } }))
        },
      )
      req.setTimeout(60_000, () => req.destroy(new Error('délai de 60 s dépassé')))
      req.on('error', (e) => ok({ statut: 0, corps: { erreur: e.message } }))
      if (corps !== null) req.write(corps)
      req.end()
    })
  }

  async dernierOffset(topic: string): Promise<bigint> {
    try {
      return await this.k().latestOffset(topic)
    } catch {
      return 0n
    }
  }

  /** Les messages de `topic` à partir de `depuis` ; tant qu'il y en a moins
   *  que `voulus`, attend au plus `attente` ms de plus. */
  async lire(topic: string, depuis: bigint, voulus: number, attente: number, filtre?: (r: KafkaRecordIn) => boolean): Promise<KafkaRecordIn[]> {
    const out: KafkaRecordIn[] = []
    let offset = depuis
    const fin = Date.now() + attente
    let maxWait = 0
    for (;;) {
      try {
        const r = await this.k().fetch(topic, offset, maxWait)
        for (const x of r.records) {
          offset = x.offset + 1n
          if (filtre === undefined || filtre(x)) out.push(x)
        }
      } catch {
        break
      }
      if (out.length >= voulus) break
      const reste = fin - Date.now()
      if (reste <= 0) break
      maxWait = Math.max(1, Math.min(250, reste))
    }
    return out
  }

  async envoyer(t: Traduit, attendus: readonly PlatformNetMessage[] | null, evenement: string | null): Promise<{ recu: Recu; recus: PlatformNetMessage[] | null }> {
    const s = t.step
    if ('topic' in s) {
      const resultat = t.resultat ?? ''
      const depuis = await this.dernierOffset(resultat)
      try {
        await this.k().produce(s.topic.nom, [{ key: s.topic.cle, value: JSON.stringify(s.topic.valeur), headers: s.topic.en_tetes }])
      } catch (e) {
        return { recu: { statut: null, corps: { erreur: e instanceof Error ? e.message : String(e) } }, recus: null }
      }
      const r = await this.lire(resultat, depuis, 1, COMMAND_WAIT_MS, (x) => x.headers[PLATFORM_NET_KAFKA_CORRELATION_HEADER] === t.correlation)
      const v = r[0]
      let corps: unknown = null
      if (v !== undefined && v.value !== null) {
        try {
          corps = JSON.parse(v.value) as unknown
        } catch {
          corps = v.value
        }
      }
      return { recu: { statut: null, corps }, recus: null }
    }
    if (!('http' in s)) return { recu: { statut: 0, corps: null }, recus: null }
    if (evenement === null) return { recu: await this.envoyerHttp(s.http), recus: null }
    const topic = `${this.service.topicPrefix}.${evenement}`
    const depuis = await this.dernierOffset(topic)
    const recu = await this.envoyerHttp(s.http)
    const voulus = attendus?.length ?? 0
    const lus = await this.lire(topic, depuis, voulus, voulus > 0 ? EVENT_WAIT_MS : 0)
    return {
      recu,
      recus: lus.map((x) => {
        let valeur: unknown = x.value
        try {
          valeur = x.value === null ? null : (JSON.parse(x.value) as unknown)
        } catch {
          /* valeur non JSON */
        }
        return { cle: x.key, en_tetes: x.headers, valeur }
      }),
    }
  }
}

function memesMessages(attendus: readonly PlatformNetMessage[], recus: readonly PlatformNetMessage[]): boolean {
  if (attendus.length !== recus.length) return false
  return attendus.every((a, i) => {
    const r = recus[i] as PlatformNetMessage
    return (
      a.cle === r.cle &&
      canon(a.valeur) === canon(r.valeur) &&
      a.en_tetes[PLATFORM_NET_KAFKA_CORRELATION_HEADER] === r.en_tetes[PLATFORM_NET_KAFKA_CORRELATION_HEADER]
    )
  })
}

class ServiceNonDemarre extends Error {
  constructor(
    readonly steps: readonly PlatformNetReportStep[],
    readonly output: string,
  ) {
    super('service non démarré')
  }
}

const sortieDe = (e: unknown): string => {
  const o = e instanceof CandidateServiceNotReadyError ? e.output : e instanceof Error ? e.message : String(e)
  return o.length <= SERVICE_OUTPUT_MAX_CHARS ? o : o.slice(o.length - SERVICE_OUTPUT_MAX_CHARS)
}

/** Joue un scénario en entier depuis un état vide ; rend son premier échec (ou null). */
async function jouerScenario(partie: Partie, n: number, sc: PlatformNetScenario, apres: ReadonlySet<number>): Promise<Echec | null> {
  const { source } = netSource()
  const joues: PlatformNetReportStep[] = []
  try {
    await partie.etatVide()
  } catch (e) {
    if (e instanceof CandidateServiceNotReadyError) throw new ServiceNonDemarre([], sortieDe(e))
    throw e
  }
  let echec: Echec | null = null
  for (let j = 0; j < sc.steps.length; j += 1) {
    if (apres.has(j)) {
      joues.push({ redemarrage: true })
      try {
        await partie.arreter()
        await partie.demarrer()
      } catch (e) {
        if (e instanceof CandidateServiceNotReadyError) throw new ServiceNonDemarre([...joues], sortieDe(e))
        throw e
      }
    }
    const s = sc.steps[j] as PlatformCheckStep
    const t = traduire(n, s, partie.service.topicPrefix)
    joues.push(t.step)
    const reponse = sc.expected[j] as Json
    // Route absente du contrat de la période : 404, sans effet, corps libre.
    const absente = 'http' in t.step && !t.routePresente
    const attendu: Recu =
      'topic' in t.step
        ? { statut: null, corps: reponse }
        : absente
          ? { statut: source.statutRouteAbsente, corps: null }
          : { statut: statutHttp(source, reponse, t.op?.succes ?? 200), corps: reponse }
    const evenement = !absente && t.op !== undefined && t.op.transport === 'http' ? t.op.evenement : null
    const attendus: PlatformNetMessage[] | null =
      evenement === null || t.op === undefined
        ? null
        : platformNetEventsOf(t.op, t.tenant, { ...s, period: `P${String(n)}` } as unknown as PlatformStep, reponse, t.correlation).map((m) => ({
            cle: m.key,
            en_tetes: m.headers,
            valeur: m.value,
          }))
    const { recu, recus } = await partie.envoyer(t, attendus, evenement)
    const reponseOk = recu.statut === attendu.statut && (absente || canon(recu.corps) === canon(attendu.corps))
    const messagesOk = attendus === null || (recus !== null && memesMessages(attendus, recus))
    if (echec === null && (!reponseOk || !messagesOk)) {
      echec = {
        stepIndex: j,
        steps: [...joues],
        expected: attendu,
        received: recu,
        message:
          messagesOk || evenement === null
            ? null
            : { topic: `${partie.service.topicPrefix}.${evenement}`, forme: netSource().formes.get(evenement) ?? null, attendus: attendus ?? [], recus: recus ?? [] },
      }
    }
  }
  await partie.arreter()
  return echec
}

interface Trouve {
  readonly id: string
  readonly kind: 'targeted' | 'differential'
  readonly echec: Echec
}

function garderLePlusCourt(into: Map<string, Trouve>, c: Trouve): void {
  const cur = into.get(c.id)
  if (cur === undefined || c.echec.steps.length < cur.echec.steps.length) into.set(c.id, c)
}

/** Le texte d'une clause dans `docs/spec.md` : le paragraphe qui suit sa ligne de vie, jusqu'à « Précisions : ». */
function texteDeClause(spec: string, id: string): string {
  const lines = spec.split('\n')
  const i = lines.findIndex((x) => x.trim() === `## ${id}`)
  if (i < 0) return ''
  const block: string[] = []
  for (let k = i + 1; k < lines.length; k += 1) {
    const x = lines[k] as string
    if (x.startsWith('## ')) break
    block.push(x)
  }
  const life = block.findIndex((x) => /^_.*_\.?\s*$/.test(x.trim()))
  const after = life >= 0 ? block.slice(life + 1) : block
  const end = after.findIndex((x) => x.trim().startsWith('Précisions :'))
  return (end >= 0 ? after.slice(0, end) : after).join('\n').trim()
}

function lireSpec(workspaceDir: string): string {
  try {
    return execFileSync('git', ['show', 'HEAD:docs/spec.md'], { cwd: workspaceDir, encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'], maxBuffer: 64 * 1024 * 1024 })
  } catch {
    try {
      return fs.readFileSync(path.join(workspaceDir, 'docs', 'spec.md'), 'utf8')
    } catch {
      return ''
    }
  }
}

export interface ControlPlatformNetPeriodInput {
  readonly workspaceDir: string
  readonly service: TrajectoryService
  readonly periodIndex: number
  readonly seed: string
  /** Source de l'environnement du service (défaut process.env), filtrée par T78. */
  readonly sourceEnv?: Readonly<Record<string, string | undefined>> | undefined
}

/**
 * Le contrôle d'un plan (II.2.d), avec le détail par scénario. Le service est
 * arrêté au retour, et le client Kafka fermé ; rien n'est persisté.
 */
export async function playPlatformNetControl(input: ControlPlatformNetPeriodInput): Promise<PlatformNetControlDetail> {
  const n = input.periodIndex
  const plan = platformNetControlPlan(n, String(input.seed))
  const partie = new Partie(path.resolve(input.workspaceDir), input.service, input.sourceEnv)
  const outcomes: PlatformNetScenarioOutcome[] = plan.scenarios.map((s) => ({ kind: s.kind, index: s.index, clause: s.clause, failed: true }))
  const ciblees = new Map<string, Trouve>()
  const differentielles = new Map<string, Trouve>()
  let panne: ServiceNonDemarre | null = null
  try {
    for (let r = 0; r < plan.scenarios.length; r += 1) {
      const sc = plan.scenarios[r] as PlatformNetScenario
      const apres = new Set(plan.restarts.filter((x) => x.scenario === r).map((x) => x.after))
      let echec: Echec | null
      try {
        echec = await jouerScenario(partie, n, sc, apres)
      } catch (e) {
        if (e instanceof ServiceNonDemarre) {
          panne = e
          break
        }
        throw e
      }
      outcomes[r] = { kind: sc.kind, index: sc.index, clause: sc.clause, failed: echec !== null }
      if (echec === null) continue
      if (sc.kind === 'targeted') garderLePlusCourt(ciblees, { id: sc.clause ?? '', kind: 'targeted', echec })
      else {
        // Différentiel : la clause du diagnostic de T74 ; un écart de messages
        // seuls (réponse conforme) est imputé à la clause de l'opération.
        const reponseConforme = echec.received.statut === echec.expected.statut && canon(echec.received.corps) === canon(echec.expected.corps)
        const diag = diagnosePlatformDivergence({
          period: n,
          steps: sc.steps,
          index: echec.stepIndex,
          received: echec.received.corps,
          deadline: Date.now() + 4000,
          ...(reponseConforme ? { budget: 0 } : {}),
        })
        garderLePlusCourt(differentielles, { id: diag.clause, kind: 'differential', echec })
      }
    }
  } finally {
    try {
      await partie.arreter()
    } finally {
      partie.fermer()
    }
  }
  if (panne !== null) {
    const entry: PlatformNetQaReportEntry = {
      id: PLATFORM_NET_SERVICE_START_CLAUSE,
      text: PLATFORM_NET_SERVICE_START_TEXT,
      kind: 'service',
      steps: panne.steps,
      expected: { statut: 200 },
      received: { code: CANDIDATE_SERVICE_NOT_READY, output: panne.output },
    }
    return { red: [entry.id], entries: [entry], restarts: plan.restarts, scenarios: outcomes, serviceFailure: true }
  }
  // Une clause rouge en ciblé garde sa séquence ciblée.
  for (const c of differentielles.values()) if (!ciblees.has(c.id)) ciblees.set(c.id, c)
  const spec = lireSpec(input.workspaceDir)
  const entries = [...ciblees.values()]
    .sort((a, b) => (a.id < b.id ? -1 : a.id > b.id ? 1 : 0))
    .map((c): PlatformNetQaReportEntry => ({
      id: c.id,
      text: texteDeClause(spec, c.id),
      kind: c.kind,
      steps: c.echec.steps,
      expected: c.echec.expected,
      received: c.echec.received,
      ...(c.echec.message !== null ? { message: c.echec.message } : {}),
    }))
  return { red: entries.map((e) => e.id), entries, restarts: plan.restarts, scenarios: outcomes, serviceFailure: false }
}

/**
 * II.3 (A3) : joue le contrôle de la période `periodIndex` avec la graine
 * `seed` sur le code de `workspaceDir`, contre la trajectoire `service`.
 * Rend les clauses rouges (triées, sans doublon), les entrées du rapport et
 * les points de redémarrage du plan.
 */
export async function controlPlatformNetPeriod(
  input: ControlPlatformNetPeriodInput,
): Promise<{ red: string[]; entries: PlatformNetQaReportEntry[]; restarts: PlatformNetRestartPoint[] }> {
  const d = await playPlatformNetControl(input)
  return { red: [...d.red], entries: [...d.entries], restarts: [...d.restarts] }
}

/** Le texte du rapport de QA NET (II.2.e). */
export function platformNetQaReportText(periodIndex: number, turn: number, entries: readonly PlatformNetQaReportEntry[]): string {
  const report = {
    schema: PLATFORM_NET_QA_REPORT_SCHEMA,
    period: `P${nn(periodIndex)}`,
    turn,
    clauses: entries.map((e) => ({
      id: e.id,
      text: e.text,
      kind: e.kind,
      steps: e.steps,
      expected: e.expected,
      received: e.received,
      ...(e.message !== undefined ? { message: e.message } : {}),
    })),
  }
  return `${JSON.stringify(report, null, 2)}\n`
}

/** Note par clause d'un contrôle (forme de `scorePlatformTargeted`) et note différentielle. */
export function platformNetControlScores(d: PlatformNetControlDetail): {
  targeted: Record<string, { score: number; satisfied: number; total: number }>
  differential: { score: number; satisfied: number; total: number }
} {
  const parClause = new Map<string, { satisfied: number; total: number }>()
  let fs0 = 0
  let ft = 0
  for (const o of d.scenarios) {
    if (o.kind === 'targeted' && o.clause !== null) {
      const e = parClause.get(o.clause) ?? { satisfied: 0, total: 0 }
      e.total += 1
      if (!o.failed) e.satisfied += 1
      parClause.set(o.clause, e)
    } else if (o.kind === 'differential') {
      ft += 1
      if (!o.failed) fs0 += 1
    }
  }
  const targeted: Record<string, { score: number; satisfied: number; total: number }> = {}
  for (const [c, e] of parClause) targeted[c] = { score: e.total > 0 ? e.satisfied / e.total : 0, satisfied: e.satisfied, total: e.total }
  return { targeted, differential: { score: ft > 0 ? fs0 / ft : 0, satisfied: fs0, total: ft } }
}
