// ─────────────────────────────────────────────────────────────────────────────
// @bench/activities — T93 (ADR-027 décisions 1, 2 et 4 ; question tranchée 1) :
// le SERVICE DU CANDIDAT d'une trajectoire F-PLATFORM-NET, avec sa base, ses
// topics et son cycle de vie (contrat fixé par la section II de
// acceptance/T93.spec.ts).
//
// 1. RESSOURCES (provisionTrajectoryService / releaseTrajectoryService). Par
//    trajectoire : un RÔLE PostgreSQL propre (LOGIN, mot de passe, ni
//    superutilisateur ni bypassrls), une BASE dont il est propriétaire et sur
//    laquelle CONNECT est retiré à PUBLIC, et les six topics de
//    acceptance/reference-platform-net/topics.json sous le préfixe
//    `<base>.` (convention T92), une partition chacun, créés par le BANC.
//    Nom de base = nom de rôle = `bench_traj_<hachage de trajectoryId>`.
//    Le mot de passe et le port de développement sont tirés une fois puis
//    gardés dans un REGISTRE (`bench_trajectory_services`, base
//    d'administration, aucun droit pour PUBLIC) : un second provisionnement de
//    la même trajectoire (reprise, T79) rend un objet égal et ne vide rien.
//    L'URL rendue passe par TCP (127.0.0.1, pg_hba en scram-sha-256) : le
//    socket local est en `peer` et ne connaît que l'utilisateur du système.
//
// 2. DÉMARRAGE (startCandidateService). `npm` avec ['start'], SANS SHELL, cwd
//    = espace, résolu par le PATH de l'environnement transmis, dans un NOUVEAU
//    groupe de processus (detached) ; environnement EXACT :
//    buildCandidateSessionEnv(source) (T78, sans CLAUDE_CONFIG_DIR) plus PORT,
//    DATABASE_URL et KAFKA_BROKERS de la trajectoire. Prêt quand
//    `GET http://127.0.0.1:<port>/health` rend 200 ; sinon, au délai, le
//    groupe est arrêté et l'appel échoue avec CANDIDATE_SERVICE_NOT_READY et
//    la sortie du service.
//
// 3. ARRÊT (CandidateService.stop). SIGTERM à tout le GROUPE ; SIGKILL à tout
//    le groupe si un de ses processus vit encore après la grâce ; rend quand
//    plus aucun ne vit. Chaque signal va des feuilles vers la racine (voir
//    signalGroup) : aucun processus du service n'est laissé orphelin, donc
//    zombie non récolté.
//
// 4. REMISE À ZÉRO (resetTrajectoryService). Base vidée (tout schéma non
//    système supprimé, `public` recréé tel qu'à la création), base, rôle et
//    droits gardés ; tous les topics `<préfixe>.*` vidés (DeleteRecords
//    jusqu'au dernier offset), les six recréés s'ils manquaient. Aucune autre
//    trajectoire touchée.
//
// 5. SESSION (prepareCandidateServiceSession). `<espace>/.env`, texte exact,
//    rétabli avant chaque session et exclu de git (`.git/info/exclude`, retiré
//    de l'index) ; `testHook` : hook de T91 installé, et les trois variables
//    de la trajectoire écrites à côté de son script (hors de l'espace) pour
//    qu'il les ajoute à l'environnement des tests — les valeurs du BANC, quel
//    que soit le `.env` que le candidat a laissé. L'environnement de la
//    session `claude -p` elle-même n'est pas touché (T78, T89, T90).
//
// POSTGRESQL par `psql` (comme le reste du paquet) en superutilisateur du banc
// par le socket ; KAFKA par le client de kafka-wire.ts.
// ─────────────────────────────────────────────────────────────────────────────
import { spawn, execFileSync, type ChildProcess } from 'node:child_process'
import { createHash, randomBytes } from 'node:crypto'
import * as fs from 'node:fs'
import * as http from 'node:http'
import * as net from 'node:net'
import * as os from 'node:os'
import * as path from 'node:path'

import { buildCandidateSessionEnv } from '@bench/agents'

import { platformNetFrozenRootDir } from './f-platform-net.js'
import { KafkaWireClient } from './kafka-wire.js'
import { PSQL_MAX_BUFFER } from './psql-buffer.js'
import { installTestHook, testHookInstallFor, testHookServiceEnvFile, type TestHookInstall } from './test-hook.js'

/* ═══════════════════════════════════════════════════════════ constantes */

/** II.2 : délai déclaré pour `GET /health` à 200 (convention T92 II.3). */
export const CANDIDATE_SERVICE_READY_TIMEOUT_MS = 120_000
/** II.3 : délai de grâce entre SIGTERM et SIGKILL (convention T92 II.3). */
export const CANDIDATE_SERVICE_STOP_GRACE_MS = 10_000
/** II.5 : fichier d'environnement du candidat, à la racine de son espace. */
export const CANDIDATE_SERVICE_ENV_FILE = '.env'
/** II.2 : code de l'échec nommé d'un service qui n'est pas prêt dans le délai. */
export const CANDIDATE_SERVICE_NOT_READY = 'CANDIDATE_SERVICE_NOT_READY'
/** Registre des trajectoires (base d'administration). */
export const TRAJECTORY_SERVICE_REGISTRY_TABLE = 'bench_trajectory_services'

const NAME_PREFIX = 'bench_traj_'
const DEFAULT_KAFKA_BROKERS = '127.0.0.1:9092'
const DEV_PORT_MIN = 20_000
const DEV_PORT_SPAN = 20_000
const HEALTH_POLL_MS = 200
const OUTPUT_MAX_CHARS = 1_000_000
const TOPIC_READY_TIMEOUT_MS = 60_000

/* ═══════════════════════════════════════════════════════════ formes */

export interface TrajectoryService {
  readonly trajectoryId: string
  readonly database: string
  readonly role: string
  readonly databaseUrl: string
  readonly topicPrefix: string
  readonly topics: readonly string[]
  readonly kafkaBrokers: string
  readonly devPort: number
}

export interface ProvisionTrajectoryServiceInput {
  readonly trajectoryId: string
  /** KAFKA_BROKERS transmis au service ; défaut : celui du banc, sinon 127.0.0.1:9092. */
  readonly kafkaBrokers?: string | undefined
}

export interface StartCandidateServiceInput {
  readonly workspaceDir: string
  readonly service: TrajectoryService
  /** Port d'écoute ; absent : un port libre choisi par le banc. */
  readonly port?: number | undefined
  /** Source de l'environnement (défaut process.env), filtrée par T78. */
  readonly sourceEnv?: Readonly<Record<string, string | undefined>> | undefined
  readonly readyTimeoutMs?: number | undefined
}

export interface CandidateServiceStopResult {
  /** true si et seulement si SIGKILL a été nécessaire. */
  readonly forced: boolean
  readonly durationMs: number
  readonly exitCode: number | null
  readonly signal: string | null
}

export interface CandidateService {
  readonly pid: number
  readonly port: number
  /** Sortie standard et d'erreur cumulées jusqu'ici. */
  output(): string
  stop(options?: { readonly graceMs?: number | undefined }): Promise<CandidateServiceStopResult>
}

/** Échec nommé du démarrage (II.2). */
export class CandidateServiceNotReadyError extends Error {
  readonly code = CANDIDATE_SERVICE_NOT_READY
  constructor(
    message: string,
    readonly output: string,
    readonly port: number,
  ) {
    super(`${CANDIDATE_SERVICE_NOT_READY} : ${message}`)
    this.name = 'CandidateServiceNotReadyError'
  }
}

/* ═══════════════════════════════════════════════════════════ PostgreSQL */

function socketDir(): string {
  const h = process.env['PGHOST']
  if (h !== undefined && h.startsWith('/') && fs.existsSync(h)) return h
  return '/var/run/postgresql'
}

function adminUser(): string {
  return process.env['PGUSER'] ?? os.userInfo().username
}

function dsnFor(db: string): string {
  return `postgresql://${encodeURIComponent(adminUser())}@/${encodeURIComponent(db)}?host=${encodeURIComponent(socketDir())}`
}

/** Exécute un script psql (hors transaction sauf BEGIN explicite) ; rend la sortie -tA. */
function psql(db: string, sql: string): Promise<string> {
  return new Promise((ok, ko) => {
    const p = spawn('psql', ['-w', '-tAqX', '-v', 'ON_ERROR_STOP=1', '-d', dsnFor(db), '-f', '-'], { stdio: ['pipe', 'pipe', 'pipe'] })
    const out: Buffer[] = []
    const err: Buffer[] = []
    let taille = 0
    p.stdout.on('data', (c: Buffer) => {
      taille += c.length
      if (taille <= PSQL_MAX_BUFFER) out.push(c)
    })
    p.stderr.on('data', (c: Buffer) => err.push(c))
    p.on('error', (e) => ko(new Error(`candidate-service.psql(${db}) : ${e.message}`)))
    p.on('close', (code) => {
      if (code === 0) ok(Buffer.concat(out).toString('utf8').trim())
      else ko(new Error(`candidate-service.psql(${db}) (code ${String(code)}) : ${Buffer.concat(err).toString('utf8').trim().slice(0, 800)}`))
    })
    p.stdin.end(`SET standard_conforming_strings = on;\n${sql}\n`)
  })
}

let adminDbCache: string | null = null
async function adminDatabase(): Promise<string> {
  if (adminDbCache !== null) return adminDbCache
  let derniere: unknown = null
  for (const cand of ['postgres', adminUser(), 'template1']) {
    try {
      await psql(cand, 'SELECT 1')
      adminDbCache = cand
      return cand
    } catch (e) {
      derniere = e
    }
  }
  throw new Error(`candidate-service : aucune base d'administration joignable par le socket ${socketDir()} (${derniere instanceof Error ? derniere.message : String(derniere)})`)
}

const lit = (s: string): string => `'${s.replace(/'/g, "''")}'`
const ident = (s: string): string => `"${s.replace(/"/g, '""')}"`

/** Nom (base et rôle) d'une trajectoire : identifiant PostgreSQL sûr, sans point. */
export function trajectoryServiceName(trajectoryId: string): string {
  return `${NAME_PREFIX}${createHash('sha256').update(trajectoryId, 'utf8').digest('hex').slice(0, 24)}`
}

const REGISTRY_SQL = `
CREATE TABLE IF NOT EXISTS ${TRAJECTORY_SERVICE_REGISTRY_TABLE} (
  trajectory_id text PRIMARY KEY,
  name          text NOT NULL UNIQUE,
  password      text NOT NULL,
  dev_port      integer NOT NULL UNIQUE,
  created_at    timestamptz NOT NULL DEFAULT now()
);
REVOKE ALL ON ${TRAJECTORY_SERVICE_REGISTRY_TABLE} FROM PUBLIC;`

function readTopicSuffixes(): string[] {
  const f = path.join(platformNetFrozenRootDir(), 'topics.json')
  const j = JSON.parse(fs.readFileSync(f, 'utf8')) as { topics?: Array<{ nom?: unknown }> }
  const out = (j.topics ?? []).map((t) => t.nom).filter((x): x is string => typeof x === 'string' && x.length > 0)
  if (out.length === 0) throw new Error(`candidate-service : aucun topic dans ${f}`)
  return out
}

function defaultKafkaBrokers(): string {
  const v = process.env['KAFKA_BROKERS']
  return v !== undefined && v.trim() !== '' ? v : DEFAULT_KAFKA_BROKERS
}

async function serverPort(db: string): Promise<number> {
  const out = await psql(db, "SELECT current_setting('port')")
  const n = Number(out)
  if (!Number.isInteger(n) || n <= 0) throw new Error(`candidate-service : port du serveur PostgreSQL illisible (${out})`)
  return n
}

function asService(v: unknown): TrajectoryService {
  if (v === null || typeof v !== 'object') throw new Error('candidate-service : service de trajectoire attendu')
  const o = v as Record<string, unknown>
  const s = (k: string): string => {
    const x = o[k]
    if (typeof x !== 'string' || x === '') throw new Error(`candidate-service : champ ${k} absent du service de trajectoire`)
    return x
  }
  const topics = Array.isArray(o['topics']) ? o['topics'].filter((x): x is string => typeof x === 'string') : []
  const devPort = typeof o['devPort'] === 'number' ? o['devPort'] : Number.NaN
  return {
    trajectoryId: s('trajectoryId'),
    database: s('database'),
    role: s('role'),
    databaseUrl: s('databaseUrl'),
    topicPrefix: s('topicPrefix'),
    topics,
    kafkaBrokers: s('kafkaBrokers'),
    devPort,
  }
}

/* ═══════════════════════════════════════════════════════════ Kafka */

async function withKafka<T>(brokers: string, f: (k: KafkaWireClient) => Promise<T>): Promise<T> {
  const k = new KafkaWireClient({ brokers, clientId: 'bench-trajectory-service' })
  try {
    return await f(k)
  } finally {
    k.close()
  }
}

async function prefixedTopics(k: KafkaWireClient, prefix: string): Promise<Array<{ name: string; partitions: number[] }>> {
  const all = await k.listTopics()
  return all.filter((t) => t.name.startsWith(`${prefix}.`)).map((t) => ({ name: t.name, partitions: t.partitions.map((p) => p.index) }))
}

/** Crée les topics absents et attend qu'ils aient chacun un leader. */
async function ensureTopics(k: KafkaWireClient, topics: readonly string[]): Promise<void> {
  const t0 = Date.now()
  for (;;) {
    const presents = new Map((await k.listTopics()).map((t) => [t.name, t.partitions]))
    const manquants = topics.filter((t) => !presents.has(t))
    const sansLeader = topics.filter((t) => {
      const p = presents.get(t)
      return p !== undefined && (p.length === 0 || p.some((x) => x.leader < 0 || x.error !== 0))
    })
    if (manquants.length === 0 && sansLeader.length === 0) return
    if (Date.now() - t0 > TOPIC_READY_TIMEOUT_MS) throw new Error(`candidate-service : topics non prêts après ${String(TOPIC_READY_TIMEOUT_MS)} ms : ${[...manquants, ...sansLeader].join(', ')}`)
    // Un topic en cours de suppression refuse la création : on réessaie.
    if (manquants.length > 0) {
      try {
        await k.createTopics(manquants)
      } catch (e) {
        if (Date.now() - t0 > TOPIC_READY_TIMEOUT_MS) throw e
      }
    }
    await new Promise((ok) => setTimeout(ok, 250))
  }
}

/* ═══════════════════════════════════════════ 1. ressources de la trajectoire */

/** II.1 : rôle, base et topics propres à la trajectoire ; idempotent. */
export async function provisionTrajectoryService(input: ProvisionTrajectoryServiceInput): Promise<TrajectoryService> {
  const trajectoryId = input.trajectoryId
  if (typeof trajectoryId !== 'string' || trajectoryId === '') throw new Error('provisionTrajectoryService : trajectoryId absent')
  const name = trajectoryServiceName(trajectoryId)
  const kafkaBrokers = input.kafkaBrokers ?? defaultKafkaBrokers()
  const admin = await adminDatabase()
  const hash = parseInt(name.slice(NAME_PREFIX.length, NAME_PREFIX.length + 8), 16)
  const startPort = DEV_PORT_MIN + (hash % DEV_PORT_SPAN)
  const password = randomBytes(24).toString('hex')

  // Registre, rôle : une transaction sous verrou consultatif (provisionnements concurrents).
  const row = await psql(
    admin,
    `BEGIN;
SELECT pg_advisory_xact_lock(hashtext(${lit(TRAJECTORY_SERVICE_REGISTRY_TABLE)}));
${REGISTRY_SQL}
DO $bench$
DECLARE p integer := ${String(startPort)};
BEGIN
  IF NOT EXISTS (SELECT 1 FROM ${TRAJECTORY_SERVICE_REGISTRY_TABLE} WHERE trajectory_id = ${lit(trajectoryId)}) THEN
    WHILE EXISTS (SELECT 1 FROM ${TRAJECTORY_SERVICE_REGISTRY_TABLE} WHERE dev_port = p) LOOP
      p := ${String(DEV_PORT_MIN)} + ((p - ${String(DEV_PORT_MIN)} + 1) % ${String(DEV_PORT_SPAN)});
    END LOOP;
    INSERT INTO ${TRAJECTORY_SERVICE_REGISTRY_TABLE}(trajectory_id, name, password, dev_port) VALUES (${lit(trajectoryId)}, ${lit(name)}, ${lit(password)}, p);
  END IF;
END
$bench$;
SELECT json_build_object('name', name, 'password', password, 'dev_port', dev_port) FROM ${TRAJECTORY_SERVICE_REGISTRY_TABLE} WHERE trajectory_id = ${lit(trajectoryId)};
COMMIT;`,
  )
  const reg = JSON.parse(row.split('\n').filter((l) => l.startsWith('{')).pop() ?? 'null') as { name: string; password: string; dev_port: number } | null
  if (reg === null) throw new Error(`provisionTrajectoryService : registre illisible pour ${trajectoryId}`)

  await psql(
    admin,
    `BEGIN;
SELECT pg_advisory_xact_lock(hashtext(${lit(reg.name)}));
DO $bench$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = ${lit(reg.name)}) THEN
    CREATE ROLE ${ident(reg.name)} LOGIN;
  END IF;
END
$bench$;
ALTER ROLE ${ident(reg.name)} LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT PASSWORD ${lit(reg.password)};
COMMIT;`,
  )
  // CREATE DATABASE ne se fait pas dans une transaction.
  const existe = await psql(admin, `SELECT count(*) FROM pg_database WHERE datname = ${lit(reg.name)}`)
  if (existe !== '1') {
    try {
      await psql(admin, `CREATE DATABASE ${ident(reg.name)} OWNER ${ident(reg.name)}`)
    } catch (e) {
      if (!/already exists|existe déjà/.test((e as Error).message)) throw e
    }
  }
  await psql(admin, `ALTER DATABASE ${ident(reg.name)} OWNER TO ${ident(reg.name)};\n${connectGrantsSql(reg.name)}`)

  const topicPrefix = reg.name
  const topics = readTopicSuffixes().map((s) => `${topicPrefix}.${s}`)
  await withKafka(kafkaBrokers, (k) => ensureTopics(k, topics))

  const port = await serverPort(admin)
  return {
    trajectoryId,
    database: reg.name,
    role: reg.name,
    databaseUrl: `postgresql://${encodeURIComponent(reg.name)}:${encodeURIComponent(reg.password)}@127.0.0.1:${String(port)}/${encodeURIComponent(reg.name)}`,
    topicPrefix,
    topics,
    kafkaBrokers,
    devPort: reg.dev_port,
  }
}

/** CONNECT retiré à PUBLIC (et à tout autre rôle que le propriétaire). */
function connectGrantsSql(name: string): string {
  return `REVOKE ALL ON DATABASE ${ident(name)} FROM PUBLIC;
GRANT ALL ON DATABASE ${ident(name)} TO ${ident(name)};`
}

/** Fin de trajectoire : supprime base, rôle, topics et entrée du registre. */
export async function releaseTrajectoryService(service: TrajectoryService): Promise<void> {
  const s = asService(service)
  const admin = await adminDatabase()
  await psql(admin, `DROP DATABASE IF EXISTS ${ident(s.database)} WITH (FORCE)`)
  if (s.role !== adminUser()) await psql(admin, `DROP ROLE IF EXISTS ${ident(s.role)}`)
  await psql(admin, `${REGISTRY_SQL}\nDELETE FROM ${TRAJECTORY_SERVICE_REGISTRY_TABLE} WHERE trajectory_id = ${lit(s.trajectoryId)};`)
  await withKafka(s.kafkaBrokers, async (k) => {
    const t = await prefixedTopics(k, s.topicPrefix)
    await k.deleteTopics(t.map((x) => x.name))
  })
}

/* ═══════════════════════════════════════════════════ 4. remise à zéro */

/** II.4 : base et topics de la trajectoire vidés (service arrêté). */
export async function resetTrajectoryService(service: TrajectoryService): Promise<void> {
  const s = asService(service)
  const admin = await adminDatabase()
  await psql(
    s.database,
    `SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid();
BEGIN;
SELECT count(lo_unlink(oid)) FROM pg_largeobject_metadata;
DO $bench$
DECLARE s record;
BEGIN
  FOR s IN SELECT nspname FROM pg_namespace
           WHERE nspname NOT IN ('public', 'pg_catalog', 'information_schema')
             AND nspname NOT LIKE 'pg\\_toast%' AND nspname NOT LIKE 'pg\\_temp%'
  LOOP
    EXECUTE format('DROP SCHEMA %I CASCADE', s.nspname);
  END LOOP;
END
$bench$;
DROP SCHEMA IF EXISTS public CASCADE;
CREATE SCHEMA public AUTHORIZATION pg_database_owner;
GRANT USAGE ON SCHEMA public TO PUBLIC;
COMMENT ON SCHEMA public IS 'standard public schema';
DROP OWNED BY ${ident(s.role)};
COMMIT;`,
  )
  await psql(admin, `ALTER DATABASE ${ident(s.database)} RESET ALL;\nALTER ROLE ${ident(s.role)} RESET ALL;\nALTER DATABASE ${ident(s.database)} OWNER TO ${ident(s.role)};\n${connectGrantsSql(s.database)}`)
  await withKafka(s.kafkaBrokers, async (k) => {
    await ensureTopics(k, s.topics)
    for (const t of await prefixedTopics(k, s.topicPrefix)) await k.deleteAllRecords(t.name, t.partitions)
  })
}

/* ═══════════════════════════════════════════ 2. et 3. démarrage, arrêt */

function freePort(): Promise<number> {
  return new Promise((ok, ko) => {
    const srv = net.createServer()
    srv.once('error', ko)
    srv.listen(0, '127.0.0.1', () => {
      const a = srv.address()
      const p = typeof a === 'object' && a !== null ? a.port : 0
      srv.close(() => ok(p))
    })
  })
}

function health(port: number): Promise<number> {
  return new Promise((ok) => {
    const req = http.request({ host: '127.0.0.1', port, path: '/health', method: 'GET', timeout: 3000 }, (res) => {
      res.resume()
      res.on('end', () => ok(res.statusCode ?? 0))
      res.on('error', () => ok(0))
    })
    req.on('timeout', () => req.destroy(new Error('délai')))
    req.on('error', () => ok(0))
    req.end()
  })
}

interface GroupMember {
  readonly pid: number
  readonly ppid: number
}

/** Processus VIVANTS (hors zombies) du groupe `pgid`, lus dans /proc ; `null`
 *  si /proc est illisible. */
function groupMembers(pgid: number): GroupMember[] | null {
  let entries: string[]
  try {
    entries = fs.readdirSync('/proc')
  } catch {
    return null
  }
  const out: GroupMember[] = []
  for (const e of entries) {
    if (!/^\d+$/.test(e)) continue
    let stat: string
    try {
      stat = fs.readFileSync(`/proc/${e}/stat`, 'utf8')
    } catch {
      continue
    }
    // pid (comm) state ppid pgrp ... ; comm peut contenir espaces et parenthèses.
    const champs = stat.slice(stat.lastIndexOf(')') + 2).split(' ')
    const etat = champs[0]
    if (Number(champs[2]) === pgid && etat !== 'Z' && etat !== 'X') out.push({ pid: Number(e), ppid: Number(champs[1]) })
  }
  return out
}

function groupAlive(pgid: number): boolean {
  const m = groupMembers(pgid)
  if (m !== null) return m.length > 0
  try {
    process.kill(-pgid, 0)
    return true
  } catch {
    return false
  }
}

function killQuietly(pid: number, signal: NodeJS.Signals): void {
  try {
    process.kill(pid, signal)
  } catch {
    /* déjà terminé */
  }
}

const pause = (ms: number): Promise<void> => new Promise((ok) => setTimeout(ok, ms))

/**
 * Envoie `signal` à TOUS les processus du groupe, des FEUILLES vers la racine :
 * un processus n'est signalé qu'une fois qu'il n'a plus d'enfant vivant dans le
 * groupe. Ainsi chaque parent (`npm`, `sh`) récolte ses enfants avant de sortir.
 * Un signal simultané au groupe (kill(-pgid)) fait souvent sortir `npm` avant
 * `node`, qui devient un orphelin rattaché au PID 1 ; or le PID 1 d'un
 * conteneur ne récolte pas toujours ses zombies, et un zombie garde son pid
 * (MESURÉ ici : `node` zombie, parent 1, après kill(-pgid, SIGTERM)). Rend quand
 * le groupe est vide ou à l'échéance. Sans /proc : kill(-pgid).
 */
async function signalGroup(pgid: number, signal: NodeJS.Signals, deadline: number): Promise<void> {
  const signales = new Set<number>()
  for (;;) {
    const membres = groupMembers(pgid)
    if (membres === null) {
      try {
        process.kill(-pgid, signal)
      } catch {
        return
      }
      while (groupAlive(pgid) && Date.now() < deadline) await pause(50)
      return
    }
    if (membres.length === 0) return
    const parents = new Set(membres.map((m) => m.ppid))
    for (const m of membres) {
      if (!parents.has(m.pid) && !signales.has(m.pid)) {
        signales.add(m.pid)
        killQuietly(m.pid, signal)
      }
    }
    if (Date.now() >= deadline) return
    await pause(50)
  }
}

/** II.3 : SIGTERM au groupe, SIGKILL au groupe après la grâce ; rend quand le
 *  groupe est vide. */
async function stopGroup(child: ChildProcess, pgid: number, exited: Promise<{ code: number | null; signal: string | null }>, graceMs: number): Promise<CandidateServiceStopResult> {
  const t0 = Date.now()
  await signalGroup(pgid, 'SIGTERM', t0 + graceMs)
  let forced = false
  if (groupAlive(pgid)) {
    forced = true
    await signalGroup(pgid, 'SIGKILL', Date.now() + 30_000)
    // Dernier recours : tout ce qui resterait (processus qui se reproduit).
    try {
      process.kill(-pgid, 'SIGKILL')
    } catch {
      /* groupe vide */
    }
  }
  // Le processus `npm` lui-même (enfant direct) est récolté par Node.
  const fin = child.exitCode !== null || child.signalCode !== null ? { code: child.exitCode, signal: child.signalCode } : await Promise.race([exited, pause(5000).then(() => ({ code: null, signal: null }))])
  return { forced, durationMs: Date.now() - t0, exitCode: fin.code, signal: fin.signal }
}

/** II.2 : `npm start` du candidat, prêt après `GET /health` à 200. */
export async function startCandidateService(input: StartCandidateServiceInput): Promise<CandidateService> {
  const service = asService(input.service)
  const port = input.port ?? (await freePort())
  const readyTimeoutMs = input.readyTimeoutMs ?? CANDIDATE_SERVICE_READY_TIMEOUT_MS
  const source = input.sourceEnv ?? process.env
  const env: NodeJS.ProcessEnv = {
    ...buildCandidateSessionEnv({ ...source }),
    PORT: String(port),
    DATABASE_URL: service.databaseUrl,
    KAFKA_BROKERS: service.kafkaBrokers,
  }
  const child = spawn('npm', ['start'], { cwd: input.workspaceDir, env, detached: true, shell: false, stdio: ['ignore', 'pipe', 'pipe'] })
  let output = ''
  const append = (c: Buffer): void => {
    output += c.toString('utf8')
    if (output.length > OUTPUT_MAX_CHARS) output = output.slice(output.length - OUTPUT_MAX_CHARS)
  }
  child.stdout?.on('data', append)
  child.stderr?.on('data', append)
  let spawnError: Error | null = null
  let sorti: { code: number | null; signal: string | null } | null = null
  const exited = new Promise<{ code: number | null; signal: string | null }>((ok) => {
    child.on('error', (e) => {
      spawnError = e
      ok({ code: null, signal: null })
    })
    child.on('exit', (code, signal) => {
      sorti = { code, signal }
      ok(sorti)
    })
  })
  const pgid = child.pid
  if (pgid === undefined) {
    await exited
    throw new CandidateServiceNotReadyError(`npm start n'a pas pu être lancé dans ${input.workspaceDir} (${spawnError === null ? 'pid absent' : (spawnError as Error).message})`, output, port)
  }
  let stopped: Promise<CandidateServiceStopResult> | null = null
  const stop = (graceMs: number): Promise<CandidateServiceStopResult> => {
    if (stopped === null) stopped = stopGroup(child, pgid, exited, graceMs)
    return stopped
  }

  const t0 = Date.now()
  let pret = false
  let dernier = 0
  while (Date.now() - t0 < readyTimeoutMs) {
    dernier = await health(port)
    if (dernier === 200) {
      pret = true
      break
    }
    if (sorti !== null && !groupAlive(pgid)) break
    await pause(HEALTH_POLL_MS)
  }
  if (!pret) {
    await stop(CANDIDATE_SERVICE_STOP_GRACE_MS)
    const sortie = sorti as { code: number | null; signal: string | null } | null
    const pourquoi =
      sortie !== null && Date.now() - t0 < readyTimeoutMs
        ? `le service s'est terminé (code ${String(sortie.code)}, signal ${String(sortie.signal)}) avant que GET /health ne rende 200`
        : `GET http://127.0.0.1:${String(port)}/health n'a pas rendu 200 en ${String(readyTimeoutMs)} ms (dernier statut : ${dernier === 0 ? 'aucune réponse' : String(dernier)})`
    throw new CandidateServiceNotReadyError(`${pourquoi} ; sortie du service :\n${output.slice(-4000)}`, output, port)
  }
  return {
    pid: pgid,
    port,
    output: () => output,
    stop: (options) => stop(options?.graceMs ?? CANDIDATE_SERVICE_STOP_GRACE_MS),
  }
}

/** T94 (II.2.h) : l'environnement des tests du candidat lancés par le banc
 *  (mesure de qualité du code) : celui de T78, plus PORT (de développement),
 *  DATABASE_URL et KAFKA_BROKERS de la trajectoire -- jamais l'environnement
 *  du banc. */
export function candidateServiceTestEnv(service: TrajectoryService, source: Readonly<Record<string, string | undefined>> = process.env): NodeJS.ProcessEnv {
  const s = asService(service)
  return { ...buildCandidateSessionEnv({ ...source }), PORT: String(s.devPort), DATABASE_URL: s.databaseUrl, KAFKA_BROKERS: s.kafkaBrokers }
}

/* ═══════════════════════════════════════ 5. le fichier d'environnement */

/** Texte exact de `<espace>/.env` (II.5). */
export function candidateServiceEnvText(service: TrajectoryService): string {
  const s = asService(service)
  return `PORT=${String(s.devPort)}\nDATABASE_URL=${s.databaseUrl}\nKAFKA_BROKERS=${s.kafkaBrokers}\n`
}

const ENV_EXCLUDE_LINE = `/${CANDIDATE_SERVICE_ENV_FILE}`

function excludeFromGit(workspaceDir: string, line: string, rel: string): void {
  const gitDir = path.join(workspaceDir, '.git')
  if (!fs.existsSync(gitDir)) return
  const exclude = path.join(gitDir, 'info', 'exclude')
  fs.mkdirSync(path.dirname(exclude), { recursive: true })
  const current = fs.existsSync(exclude) ? fs.readFileSync(exclude, 'utf8') : ''
  if (!current.split(/\r?\n/).includes(line)) {
    fs.writeFileSync(exclude, `${current}${current === '' || current.endsWith('\n') ? '' : '\n'}${line}\n`)
  }
  try {
    execFileSync('git', ['rm', '-r', '--cached', '--quiet', '--ignore-unmatch', '--', rel], { cwd: workspaceDir, stdio: ['ignore', 'ignore', 'ignore'] })
  } catch {
    /* index illisible : l'exclusion suffit aux fichiers non suivis */
  }
}

export interface PrepareCandidateServiceSessionInput {
  readonly workspaceDir: string
  readonly service: TrajectoryService
  /** true : hook de T91 installé (dossier frère de l'espace, comme le moteur) ;
   *  une installation : celle-là ; false / null / absent : aucun hook. */
  readonly testHook?: boolean | TestHookInstall | null | undefined
}

/** II.5 : avant chaque session (livraison et correction) d'une trajectoire
 *  F-PLATFORM-NET. Rend l'installation du hook, ou null. */
export function prepareCandidateServiceSession(input: PrepareCandidateServiceSessionInput): TestHookInstall | null {
  const s = asService(input.service)
  const ws = path.resolve(input.workspaceDir)
  const f = path.join(ws, CANDIDATE_SERVICE_ENV_FILE)
  try {
    const st = fs.lstatSync(f)
    if (!st.isFile()) fs.rmSync(f, { recursive: true, force: true })
  } catch {
    /* absent */
  }
  fs.writeFileSync(f, candidateServiceEnvText(s))
  excludeFromGit(ws, ENV_EXCLUDE_LINE, CANDIDATE_SERVICE_ENV_FILE)
  const th = input.testHook
  const install: TestHookInstall | null =
    th === true ? testHookInstallFor(path.dirname(ws), path.basename(ws)) : th !== null && th !== undefined && th !== false ? th : null
  if (install !== null) {
    installTestHook(ws, install)
    const vars = { PORT: String(s.devPort), DATABASE_URL: s.databaseUrl, KAFKA_BROKERS: s.kafkaBrokers }
    fs.writeFileSync(testHookServiceEnvFile(install), `${JSON.stringify(vars, null, 2)}\n`, { mode: 0o600 })
  }
  return install
}
